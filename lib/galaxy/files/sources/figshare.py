import hashlib
import html
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import (
    Annotated,
    Any,
    cast,
    Literal,
)

import requests
from pydantic import (
    Field,
    field_validator,
)

from galaxy.exceptions import (
    AuthenticationRequired,
    ItemAccessibilityException,
    MessageException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.files.models import (
    AnyRemoteEntry,
    BaseFileSourceConfiguration,
    BaseFileSourceTemplateConfiguration,
    FilesSourceRuntimeContext,
    RemoteDirectory,
    RemoteFile,
    RemoteFileHash,
)
from galaxy.files.uris import (
    open_checking_every_redirect,
    refuse_a_private_address,
    url_origin,
)
from galaxy.util.config_templates import TemplateExpansion
from . import BaseFilesSource

API_URL = "https://api.figshare.com/v3"
PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
# figshare refuses a page number above 5000
MAX_PAGE = 5000
MAX_REDIRECTS = 5
FIGSHARE_ID = re.compile(r"[1-9][0-9]{0,15}")
TAG = re.compile(r"</?[A-Za-z][^>]*>")
MINE, PUBLIC = "mine", "public"


class FigshareFileSourceTemplateConfiguration(BaseFileSourceTemplateConfiguration):
    api_url: str | TemplateExpansion = API_URL
    token: str | TemplateExpansion | None = None
    writable: Literal[False] = False


class FigshareFileSourceConfiguration(BaseFileSourceConfiguration):
    api_url: Annotated[
        str,
        Field(
            title="figshare API URL",
            description=f"The figshare API, {API_URL}. Institutional portals that have not moved to v3 yet need "
            "https://api.figshare.com/v2.",
        ),
    ] = API_URL
    token: Annotated[
        str | None,
        Field(
            title="figshare personal token",
            description="Optional, sent only to the api_url server and its ndownloader download server. With it, "
            "My items lists your own items, including private and draft ones.",
        ),
    ] = None
    writable: Literal[False] = False

    @field_validator("token")
    @classmethod
    def strip_token(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("api_url")
    @classmethod
    def strip_api_url(cls, value: str) -> str:
        return value.strip().rstrip("/")


class FigshareFilesSource(BaseFilesSource[FigshareFileSourceTemplateConfiguration, FigshareFileSourceConfiguration]):
    """figshare items and their files. The top level has two folders: "My items" lists the user's own items and
    needs a token, "Public items" lists public items.

    API v3 calls items what v2 calls articles; the paths and fields used here are otherwise the same in both.
    Items are at ``/<item id>``, ``/<item id>/folders/<folder>`` and ``/<item id>/files/<file id>/<name>`` from
    either folder. figshare gives a changed file a new id, so the file id pins the bytes in every version and in
    drafts.
    """

    plugin_type = "figshare"
    supports_pagination = True
    supports_search = True
    supports_recursive = True

    template_config_class = FigshareFileSourceTemplateConfiguration
    resolved_config_class = FigshareFileSourceConfiguration

    def _list(
        self,
        context: FilesSourceRuntimeContext[FigshareFileSourceConfiguration],
        path: str = "/",
        recursive: bool = False,
        write_intent: bool = False,
        limit: int | None = None,
        offset: int | None = None,
        query: str | None = None,
        sort_by: str | None = None,
    ) -> tuple[list[AnyRemoteEntry], int]:
        config = context.config
        query = query.strip() if query else None
        stripped = (path or "").strip("/")
        parts = stripped.split("/") if stripped else []
        if parts in ([], [MINE], [PUBLIC]):
            if recursive:
                raise RequestParameterInvalidException("figshare file sources cannot list every item at once.")
            if not parts:
                folders = [("My items", f"/{MINE}"), ("Public items", f"/{PUBLIC}")]
                top: list[AnyRemoteEntry] = [
                    RemoteDirectory(name=name, uri=self.uri_from_path(folder), path=folder)
                    for name, folder in folders
                    if not query or query.lower() in name.lower()
                ]
                return top, len(top)
            if parts == [MINE] and not config.token:
                raise AuthenticationRequired(f"My items needs a figshare personal token, and {self.label} has none.")
            return self._items(config, parts == [MINE], limit, offset, query)
        item_id = self._id(parts[0], path)
        if len(parts) == 1:
            folder = ""
        elif len(parts) > 2 and parts[1] == "folders":
            folder = "/".join(parts[2:])
        else:
            raise ObjectNotFound(f"The specified figshare path is not a directory [{path}].")
        entries = self._folder(item_id, self._item(config, item_id), folder, recursive)
        if not entries and folder:
            raise ObjectNotFound(f"The specified figshare path is not a directory [{path}].")
        if recursive:
            # an item's files come in one answer, so the whole item is returned unpaged
            return entries, len(entries)
        if query:
            entries = [entry for entry in entries if query.lower() in entry.name.lower()]
        start = offset or 0
        return entries[start : start + limit if limit is not None else None], len(entries)

    def _realize_to(
        self,
        source_path: str,
        native_path: str,
        context: FilesSourceRuntimeContext[FigshareFileSourceConfiguration],
    ) -> None:
        # the name at the end only names the dataset, so it is not normalized
        parts = (source_path or "").strip("/").split("/", 3)
        if len(parts) != 4 or parts[1] != "files":
            raise ObjectNotFound(f"The specified figshare path is not a file [{source_path}].")
        item_id, file_id = self._id(parts[0], source_path), self._id(parts[2], source_path)
        config = context.config
        file = self._file(config, item_id, file_id)
        size, md5, url = file.get("size"), file.get("computed_md5"), file.get("download_url")
        if file.get("is_link_only"):
            raise MessageException(f"figshare does not host {source_path} itself, so it cannot be imported.")
        if not isinstance(size, int) or not isinstance(url, str):
            raise MessageException(f"figshare has no downloadable copy of {source_path} yet.")
        # the file endpoints do not say whether the item's owner turned downloads off
        if self._item(config, item_id).get("download_disabled"):
            raise MessageException(f"figshare does not allow downloads of item {item_id}.")
        hasher = hashlib.md5(usedforsecurity=False)
        written = 0
        with self._open(config, url, accept="*/*", decode=False) as response, open(native_path, "wb") as out:
            while chunk := response.raw.read(1024 * 1024):
                hasher.update(chunk)
                written += out.write(chunk)
                if written > size:
                    break
        # an error page that answers 200 would otherwise become the dataset
        if written != size or (md5 and hasher.hexdigest() != md5):
            raise MessageException(f"The download of {source_path} from figshare does not match its size or MD5.")

    def _write_from(
        self,
        target_path: str,
        native_path: str,
        context: FilesSourceRuntimeContext[FigshareFileSourceConfiguration],
    ) -> str | None:
        raise MessageException("figshare file sources are read-only.")

    def _items(
        self,
        config: FigshareFileSourceConfiguration,
        mine: bool,
        limit: int | None,
        offset: int | None,
        query: str | None,
    ) -> tuple[list[AnyRemoteEntry], int]:
        # shortcut: unpaged listings (the file set wizards) get the first PAGE_SIZE items, and an offset that is not
        # a multiple of limit is rounded down to figshare's page; page through here if a client ever needs more.
        limit = min(limit or PAGE_SIZE, MAX_PAGE_SIZE)
        page = (offset or 0) // limit + 1
        if page > MAX_PAGE:
            return [], (offset or 0)
        endpoint = f"{'account/' if mine else ''}{self._kind(config)}"
        if query:
            items = self._search(config, endpoint, {"search_for": query, "page": page, "page_size": limit})
        else:
            items = self._get_json(config, endpoint, {"page": str(page), "page_size": str(limit)}, list)
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise MessageException(f"{config.api_url} did not answer like the figshare API.")
        entries: list[AnyRemoteEntry] = [
            RemoteDirectory(
                name=" ".join(html.unescape(TAG.sub("", item.get("title") or "")).split()) or str(item["id"]),
                uri=self.uri_from_path(f"/{item['id']}"),
                path=f"/{item['id']}",
            )
            for item in items
            if FIGSHARE_ID.fullmatch(str(item.get("id")))
        ]
        # figshare does not count the matches, so a full page stands for at least one more
        more = 1 if len(items) == limit and page < MAX_PAGE else 0
        return entries, (page - 1) * limit + len(items) + more

    def _folder(self, item_id: str, item: dict[str, Any], folder: str, recursive: bool = False) -> list[AnyRemoteEntry]:
        folders = item.get("folder_structure") or {}
        prefix = f"{folder}/" if folder else ""
        directories: set[str] = set()
        entries: list[AnyRemoteEntry] = []
        if item.get("download_disabled"):
            raise MessageException(f"figshare does not allow downloads of item {item_id}.")
        for file in self._files(item_id, item):
            location = str(folders.get(str(file["id"])) or "").strip("/")
            if location == folder or (recursive and location.startswith(prefix)):
                path = f"/{item_id}/files/{file['id']}/{file['name']}"
                md5 = file.get("computed_md5")
                entries.append(
                    RemoteFile(
                        name=file["name"],
                        size=file.get("size"),
                        uri=self.uri_from_path(path),
                        path=path,
                        hashes=[RemoteFileHash(hash_function="MD5", hash_value=md5)] if md5 else None,
                    )
                )
            elif location.startswith(prefix):
                directories.add(location[len(prefix) :].split("/")[0])
        return [
            RemoteDirectory(name=name, uri=self.uri_from_path(path), path=path)
            for name in sorted(directories)
            for path in [f"/{item_id}/folders/{prefix}{name}"]
        ] + entries

    def _files(self, item_id: str, item: dict[str, Any]) -> list[dict[str, Any]]:
        # a link-only file is hosted elsewhere, with no size or MD5 to check
        return [
            file
            for file in item.get("files") or []
            if FIGSHARE_ID.fullmatch(str(file.get("id"))) and file.get("name") and not file.get("is_link_only")
        ]

    def _item(self, config: FigshareFileSourceConfiguration, item_id: str) -> dict[str, Any]:
        """One of the user's own items, or a public one."""
        if config.token:
            try:
                return self._get_dict(config, f"account/{self._kind(config)}/{item_id}")
            except (ObjectNotFound, ItemAccessibilityException):
                pass
        return self._get_dict(config, f"{self._kind(config)}/{item_id}")

    def _file(self, config: FigshareFileSourceConfiguration, item_id: str, file_id: str) -> dict[str, Any]:
        """The file from the user's own items, the latest public version, or an older public version."""
        if config.token:
            try:
                return self._get_dict(config, f"account/{self._kind(config)}/{item_id}/files/{file_id}")
            # not one of the user's items, but it may be public
            except (ObjectNotFound, ItemAccessibilityException):
                pass
        try:
            return self._get_dict(config, f"{self._kind(config)}/{item_id}/files/{file_id}")
        except ObjectNotFound:
            pass
        # a new version can leave out a file that figshare still serves for older versions
        versions = self._get_json(config, f"{self._kind(config)}/{item_id}/versions", expect=list)
        numbers = sorted(
            (v["version"] for v in versions if isinstance(v, dict) and isinstance(v.get("version"), int)), reverse=True
        )
        for number in numbers:
            item = self._get_dict(config, f"{self._kind(config)}/{item_id}/versions/{number}")
            for file in self._files(item_id, item):
                if str(file["id"]) == file_id:
                    return file
        raise ObjectNotFound(f"figshare item {item_id} has no file {file_id}.")

    def _search(self, config: FigshareFileSourceConfiguration, endpoint: str, body: dict[str, Any]) -> Any:
        url = self._url(config, f"{endpoint}/search")
        try:
            with self._open(config, url, json=body) as response:
                return self._json(response, url)
        except RequestParameterInvalidException as e:
            raise RequestParameterInvalidException(f"figshare could not search for {body['search_for']}.") from e

    def _get_json(
        self,
        config: FigshareFileSourceConfiguration,
        endpoint: str,
        params: dict[str, str] | None = None,
        expect: type = dict,
    ) -> Any:
        url = self._url(config, endpoint)
        with self._open(config, url, params) as response:
            data = self._json(response, url)
        if not isinstance(data, expect):
            raise MessageException(f"{url} did not answer like the figshare API.")
        return data

    def _get_dict(self, config: FigshareFileSourceConfiguration, endpoint: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._get_json(config, endpoint))

    def _json(self, response: requests.Response, url: str) -> Any:
        try:
            return json.loads(response.content)
        except ValueError as e:
            raise MessageException(f"{url} did not answer like the figshare API.") from e

    @contextmanager
    def _open(
        self,
        config: FigshareFileSourceConfiguration,
        url: str,
        params: dict[str, str] | None = None,
        accept: str = "application/json",
        decode: bool = True,
        json: dict[str, Any] | None = None,
    ) -> Iterator[requests.Response]:
        with open_checking_every_redirect(
            url,
            "figshare",
            self._check_url,
            # storage gzips some files for clients that accept it, and the raw download would keep that encoding
            lambda hop: {**self._headers(config, hop, accept), **({} if decode else {"Accept-Encoding": "identity"})},
            params,
            # a search body is never sent on to a redirect target
            0 if json is not None else MAX_REDIRECTS,
            lambda response: self._check_status(config, response),
            "POST" if json is not None else "GET",
            json,
        ) as response:
            response.raw.decode_content = decode
            yield response

    def _check_status(self, config: FigshareFileSourceConfiguration, response: requests.Response) -> None:
        if response.status_code not in (401, 403):
            return
        try:
            code = response.json().get("code")
        except (ValueError, AttributeError):
            code = None
        # figshare answers 403 both to a bad token and to an item the token cannot see, and names them apart
        if code == "OAuthInvalidToken" or (response.status_code == 401 and "Authorization" in response.request.headers):
            raise AuthenticationRequired(
                f"figshare did not accept the token of {self.label}; it may have expired or been deleted. "
                "Create a new personal token in figshare and update it."
            )
        portal = (
            ", or from an institutional portal that is still on figshare API v2"
            if self._kind(config) == "items"
            else ""
        )
        raise ItemAccessibilityException(f"figshare refused access to {response.url}. The item may be private{portal}.")

    def _check_url(self, url: str) -> None:
        refuse_a_private_address(url, self._file_sources_config.fetch_url_allowlist or [], self.label, API_URL)

    def _headers(self, config: FigshareFileSourceConfiguration, url: str, accept: str) -> dict[str, str]:
        headers = {"Accept": accept, "User-Agent": "Galaxy figshare file source"}
        if config.token and url_origin(url) in self._token_origins(config):
            headers["Authorization"] = f"token {config.token}"
        return headers

    def _token_origins(
        self, config: FigshareFileSourceConfiguration
    ) -> list[tuple[str | None, str | None, int | None]]:
        # private files download from ndownloader.<domain> only with the token; the storage it redirects to gets none
        scheme, host, port = url_origin(config.api_url)
        return [(scheme, host, port), (scheme, f"ndownloader.{(host or '').removeprefix('api.')}", port)]

    def _kind(self, config: FigshareFileSourceConfiguration) -> str:
        if not config.api_url.endswith(("/v2", "/v3")):
            raise MessageException(f"{self.label} needs a figshare API URL ending in /v2 or /v3, like {API_URL}.")
        return "items" if config.api_url.endswith("/v3") else "articles"

    def _url(self, config: FigshareFileSourceConfiguration, endpoint: str) -> str:
        return f"{config.api_url}/{endpoint}"

    def _id(self, value: str, path: str) -> str:
        if not FIGSHARE_ID.fullmatch(value):
            raise ObjectNotFound(f"The specified figshare path has no valid figshare id [{path}].")
        return value


__all__ = ("FigshareFilesSource",)
