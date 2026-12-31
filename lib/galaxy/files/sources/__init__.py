import abc
import builtins
import os
import posixpath
from datetime import (
    datetime,
    UTC,
)
from enum import StrEnum
from typing import (
    Any,
    ClassVar,
    Generic,
    TYPE_CHECKING,
)

from galaxy.exceptions import (
    ConfigurationError,
    ItemAccessibilityException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.files.models import (
    AnyRemoteEntry,
    BaseFileSourceConfiguration,
    BaseFileSourceTemplateConfiguration,
    COMMON_FILE_SOURCE_PROP_NAMES,
    Entry,
    EntryData,
    FilesSourceOptions,
    FilesSourceProperties,
    FilesSourceRuntimeContext,
    FilesSourceTemplateContext,
    RealizedSourceMetadata,
    resolve_file_source_template,
    TResolvedConfig,
    TTemplateConfig,
    UserData,
)
from galaxy.util.bool_expressions import (
    BooleanExpressionEvaluator,
    TokenContainedEvaluator,
)

DEFAULT_PAGE_LIMIT = 25

if TYPE_CHECKING:
    from galaxy.files import (
        FileSourcesUserContext,
        OptionalUserContext,
    )


# USER_FILE_SOURCES_SCHEME in galaxy.managers.file_source_instances; importing it here would be circular
USER_TEMPLATE_SCHEME = "gxuserfiles"
# configuration fields through which a user template can name the server a file source connects to
ADDRESS_FIELDS = (
    "host",
    "url",
    "base_url",
    "endpoint",
    "endpoint_url",
    "api_url",
    "hostid",
    "onezone_domain",
    "drive_api_base",
    "manifest_url",
    "datahub_url",
    "gateway_url",
)


class PluginKind(StrEnum):
    """Enum to distinguish between different kinds or categories of plugins."""

    rfs = "rfs"
    """Remote File System

    A remote file system is a file source that is backed by a remote file system
    that is accessible via a URI. Examples include FTP, SFTP, S3, etc.
    """

    drs = "drs"
    """Data Repository Service

    A data repository service is a file source that is backed by a remote data
    repository service implementing the (DRS) API which provides a generic interface
    to data repositories so data consumers, including workflow systems,
    can access data in a single, standard way regardless of where it's stored and how it's managed.
    """

    rdm = "rdm"
    """Research Data Management

    A research data management file source is a file source that is backed by a remote
    research data management system that can provide DOIs. Examples include InvenioRDM, Zenodo, etc.
    """

    stock = "stock"
    """Stock Plugin

    A stock plugin is a file source that is shipped with Galaxy and covers common
    use cases. Examples include the UserFTP, LibraryImport, UserLibraryImport, etc.
    """


class SingleFileSource(metaclass=abc.ABCMeta):
    """
    Represents a protocol handler for a single remote file that can be read by or written to by Galaxy.
    A remote file source can typically handle a url like `https://galaxyproject.org/myfile.txt` or
    `drs://myserver/123456`. The filesource abstraction allows programmatic control over the specific source
    to access, injection of credentials and access control. File sources are typically listed and configured
    through `file_sources_conf.yml` or programmatically, as required.

    File sources can be contextualized with a `user_context`, which contains information related to the current
    user attempting to access that filesource such as the username, preferences, roles etc., which can then
    be used by the filesource to make authorization decisions or inject credentials.

    File sources are loaded through Galaxy's plugin system in `galaxy.util.plugin_config`.
    """

    @abc.abstractmethod
    def get_writable(self) -> bool:
        """Return a boolean indicating whether this target is writable."""

    @abc.abstractmethod
    def user_has_access(self, user_context: "OptionalUserContext") -> bool:
        """Return a boolean indicating whether the user can access the FileSource."""

    @abc.abstractmethod
    def realize_to(
        self,
        source_path: str,
        native_path: str,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
        metadata_out: RealizedSourceMetadata | None = None,
    ):
        """Realize source path (relative to uri root) to local file system path.

        :param source_path: url of the source file to copy from. e.g. `https://galaxyproject.org/myfile.txt`
        :type source_path: str
        :param native_path: local path to write to. e.g. `/tmp/myfile.txt`
        :type native_path: str
        :param user_context: A user context , defaults to None
        :type user_context: OptionalUserContext, optional
        :param opts: A set of options to exercise additional control over the realize_to method. Filesource specific, defaults to None
        :type opts: Optional[FilesSourceOptions], optional
        :param metadata_out: An optional dict the file source may populate with metadata about the
            realized source that isn't derivable from the URI - currently only a ``name`` key
            reported by the DRS file source. Filesource specific, defaults to None
        :type metadata_out: Optional[RealizedSourceMetadata], optional
        """

    @abc.abstractmethod
    def exists(
        self,
        path: str,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
    ) -> bool:
        """Return whether a file or directory exists at path (relative to uri root).

        Only "not found" counts as missing; any other problem raises, so callers don't overwrite by mistake.
        """

    @abc.abstractmethod
    def write_from(
        self,
        target_path: str,
        native_path: str,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
    ) -> str:
        """Write file at native path to target_path (relative to uri root).

        :param target_path: url of the target file to write to within the filesource. e.g. `gxfiles://myftp1/myfile.txt`
        :type target_path: str
        :param native_path: The local file to read. e.g. `/tmp/myfile.txt`
        :type native_path: str
        :param user_context: A user context , defaults to None
        :type user_context: _type_, optional
        :param opts: A set of options to exercise additional control over the write_from method. Filesource specific, defaults to None
        :type opts: Optional[FilesSourceOptions], optional
        :return: Actual url of the written file, fixed by the service backing the FileSource. May differ from the target
            path.
        :rtype: str
        """

    @abc.abstractmethod
    def score_url_match(self, url: str) -> int:
        """Return how well a given url matches this filesource. A score greater than zero indicates that
        this filesource is capable of processing the given url.

        Scoring is based on the following rules:
        a. The maximum score will be the length of the url.
        b. The minimum score will be the length of the scheme if the filesource can handle the file.
        c. The score will be zero if the filesource cannot handle the file.

        For example, given the following file source config:
        - type: webdav
          id: cloudstor
          url: "https://cloudstor.aarnet.edu.au"
          root: "/plus/remote.php/webdav"
        - type: http
          id: generic_http

        the generic http handler may return a score of 8 for the url
        https://cloudstor.aarnet.edu.au/plus/remote.php/webdav/myfolder/myfile.txt,
        as it can handle only the scheme part of the url. A webdav handler may return a score of
        55 for the same url, as both the webdav url and root combined are a specific match.

        :param url: The url to score for a match against this filesource.
        :type url: str
        :return: A score based on the aforementioned rules.
        :rtype: int
        """

    @abc.abstractmethod
    def to_relative_path(self, url: str) -> str:
        """Convert this url to a filesource relative path. For example, given the url
        `gxfiles://mysource1/myfile.txt` it will return `/myfile.txt`. Protocols directly understood
        by the handler need not be relativized. For example, the url `s3://bucket/myfile.txt` can be
        returned unchanged."""

    @abc.abstractmethod
    def to_dict(self, for_serialization=False, user_context: "OptionalUserContext" = None) -> dict[str, Any]:
        """Return a dictified representation of this FileSource instance.

        If ``user_context`` is supplied, properties should be written so user
        context doesn't need to be present after the plugin is re-hydrated.
        """

    @abc.abstractmethod
    def prefer_links(self) -> bool:
        """Prefer linking to files."""


class SupportsBrowsing(metaclass=abc.ABCMeta):
    """An interface indicating that this filesource is browsable.

    Browsable file sources will typically have a root uri from which to start browsing.
    e.g. In an s3 bucket, the root uri may be gxfiles://bucket1/

    They will also have a list method to list files in a specific path within the filesource.
    """

    @abc.abstractmethod
    def get_uri_root(self) -> str:
        """Return a prefix for the root (e.g. gxfiles://prefix/)."""

    @abc.abstractmethod
    def list(
        self,
        path="/",
        recursive=False,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
        limit: int | None = None,
        offset: int | None = None,
        query: str | None = None,
        sort_by: str | None = None,
    ) -> tuple[list[AnyRemoteEntry], int]:
        """Return a list of 'Directory's and 'File's and the total count in a tuple."""


class FilesSource(SingleFileSource, SupportsBrowsing):
    """Represents a combined interface for single or browsable file sources.
    The `get_browsable` method can be used to determine whether the filesource is browsable and
    implements the `SupportsBrowsing` interface.
    """

    plugin_type: ClassVar[str]

    @abc.abstractmethod
    def get_browsable(self) -> bool:
        """Return true if the filesource implements the SupportsBrowsing interface."""


def file_source_type_is_browsable(target_type: type["BaseFilesSource"]) -> bool:
    # Check whether the list method has been overridden
    return target_type.list != BaseFilesSource.list or target_type._list != BaseFilesSource._list


class BaseFilesSource(FilesSource, Generic[TTemplateConfig, TResolvedConfig]):
    """A base class for file sources that can resolve a template configuration to a specific configuration.

    Implementations of this class should define 2 configuration models and assign them to the
    `template_config_class` and `resolved_config_class` class variables.

    The `template_config_class` should be a subclass of `BaseFileSourceTemplateConfiguration` and
    the `resolved_config_class` should be a subclass of `BaseFileSourceConfiguration`.

    Assuming a File Source named `MyFileSource`:
    - `MyFileSourceTemplateConfiguration`: A template configuration class that defines the template variables.
    - `MyFileSourceConfiguration`: A resolved configuration class that defines the final configuration after template resolution.

    Server addresses
    ----------------

    Treat the address of the server a file source talks to (a URL, endpoint or host in its configuration) as
    written by a user: administrators offer file source templates whose variables users fill in. Such an
    address has to be checked against the `fetch_url_allowlist` of the Galaxy configuration, available as
    `self._file_sources_config.fetch_url_allowlist`, so that a file source reaches a server on a private
    network only if the administrator listed its address.

    - Send HTTP requests with the clients of `galaxy.files.checked_http`: `checked_request` and
      `checked_session` (requests), `checked_urlopen` (urllib) and `checked_aiohttp_session` (aiohttp).
      They check every URL, redirect hops included, and connect only to an address that was checked.
      Use them for URLs that a server names in its responses as well.
    - Do not call `requests`, `urllib.request.urlopen`, `aiohttp` or `httpx` with such an address.
      `test/unit/files/test_sources_use_checked_http.py` fails when a plugin module does.
    - When a third-party client sends the requests (a PyFilesystem2 or fsspec filesystem, an SDK), call
      `galaxy.files.checked_http.check_server_address` with the configured address each time before
      creating the client, in `_open_fs` for example. This checks the address as configured, once: the
      client resolves the host again when it connects, and the redirects it follows are not checked. If
      the client accepts a `requests` session or an HTTP transport per instance, pass it one of the
      checking clients instead. Do not patch the client. State what is left unchecked in a comment.
    - For a file source created from a user template, this class checks the configuration fields named in
      `ADDRESS_FIELDS` before each operation, whatever protocol the plugin speaks. Give the server address
      of a new plugin one of these names, or add its name to `ADDRESS_FIELDS`. Override
      `_refuse_private_addresses` when the address is built from other fields, as the Azure plugin does.
    """

    plugin_kind: ClassVar[PluginKind] = PluginKind.rfs  # Remote File Source by default, override in subclasses
    supports_pagination: ClassVar[bool] = False
    supports_search: ClassVar[bool] = False
    supports_sorting: ClassVar[bool] = False
    # a recursive walk of a remote source can be slow, capped or partial, so folders are opened instead
    supports_recursive: ClassVar[bool] = False

    # Implementations must define these classes with their specific configuration models.
    template_config_class: type[TTemplateConfig]
    resolved_config_class: type[TResolvedConfig]

    def __init__(self, template_config: TTemplateConfig):
        self.template_config = template_config
        self._parse_common_props(self.template_config)

    @classmethod
    def build_template_config(cls, **kwargs) -> TTemplateConfig:
        """Build a template configuration instance from the provided keyword arguments."""
        cls._ensure_config_models_defined()
        return cls.template_config_class(**kwargs)

    @classmethod
    def _ensure_config_models_defined(cls):
        try:
            _ = cls.resolved_config_class
        except AttributeError:
            raise NotImplementedError(
                f"Resolved configuration class not defined for plugin type '{cls.plugin_type}'. "
                "Subclasses of BaseFilesSource must set 'resolved_config_class'."
            )

        try:
            _ = cls.template_config_class
        except AttributeError:
            raise NotImplementedError(
                f"Template configuration class not defined for plugin type '{cls.plugin_type}'. "
                "Subclasses of BaseFilesSource must set 'template_config_class'."
            )

    def get_browsable(self) -> bool:
        return file_source_type_is_browsable(type(self))

    def get_prefix(self) -> str | None:
        return self.id

    def get_scheme(self) -> str:
        return self.scheme or "gxfiles"

    def get_writable(self) -> bool:
        return self.writable

    def user_has_access(self, user_context: "OptionalUserContext") -> bool:
        if user_context is None and self.user_context_required:
            return False
        return (
            user_context is None
            or user_context.is_admin
            or (self._user_has_required_roles(user_context) and self._user_has_required_groups(user_context))
        )

    def prefer_links(self) -> bool:
        return False

    @property
    def user_context_required(self) -> bool:
        return self.requires_roles is not None or self.requires_groups is not None

    def get_uri_root(self) -> str:
        prefix = self.get_prefix()
        scheme = self.get_scheme()
        root = f"{scheme}://"
        if prefix:
            root = uri_join(root, prefix)
        return root

    def get_url(self) -> str | None:
        """Returns a URL that can be used to link to the remote source."""
        return None

    def to_relative_path(self, url: str) -> str:
        return url.replace(self.get_uri_root(), "") or "/"

    def score_url_match(self, url: str) -> int:
        root = self.get_uri_root()
        if url.startswith(root):
            rest = url[len(root) :]
            # For roots with a prefix (e.g. gxfiles://test1), ensure match is
            # at a boundary so gxfiles://test1http://evil doesn't match test1.
            # Roots ending with :// (e.g. gxftp://) don't need this check.
            if root.endswith("://") or not rest or rest.startswith("/"):
                return len(root)
        return 0

    def uri_from_path(self, path: str) -> str:
        uri_root = self.get_uri_root()
        return uri_join(uri_root, path)

    def uri_from_write_result(self, path_or_uri: str) -> str:
        """Normalize a write result without prefixing a service-assigned absolute URI."""
        if "://" in path_or_uri:
            return path_or_uri
        return self.uri_from_path(path_or_uri)

    def _parse_common_props(self, config: FilesSourceProperties):
        self._file_sources_config = config.file_sources_config
        self.id = config.id
        self.label = config.label or f"Unlabeled {self.plugin_kind.value.capitalize()} File Source [{self.id}]"
        self.doc = config.doc
        self.scheme = config.scheme
        self.writable = config.writable
        self.requires_roles = config.requires_roles
        self.requires_groups = config.requires_groups
        self.disable_templating = config.disable_templating
        self._validate_security_rules()
        self._auth_expires_at: datetime | None = (
            datetime.fromisoformat(config.auth_expires_at) if config.auth_expires_at else None
        )

    def _check_credentials_fresh(self) -> None:
        if self._auth_expires_at and datetime.now(UTC) > self._auth_expires_at:
            from galaxy.exceptions import FileSourceCredentialExpired

            raise FileSourceCredentialExpired()

    def _compute_auth_expires_at(self, user_context: "OptionalUserContext") -> datetime | None:
        if user_context is None:
            return None
        provider = self.template_config.oidc_auth_provider
        if not provider:
            return None
        expirations = getattr(user_context, "oidc_access_token_expirations", {})
        return expirations.get(provider)

    def _inject_oidc_bearer_token(
        self,
        http_headers: dict[str, str],
        user_context: "OptionalUserContext",
    ) -> dict[str, str] | None:
        """Return a copy of http_headers with a Bearer token added for the configured OIDC provider.

        Returns None if no provider is configured, no user context is available, or the user has
        no token for that provider. Explicitly configured Authorization headers take precedence.
        """
        provider = self.template_config.oidc_auth_provider
        if not provider or not user_context:
            return None
        token = (getattr(user_context, "oidc_access_tokens", None) or {}).get(provider)
        if not token:
            return None
        headers = dict(http_headers)
        headers.setdefault("Authorization", f"Bearer {token}")
        return headers

    def to_dict(self, for_serialization=False, user_context: "OptionalUserContext" = None) -> dict[str, Any]:
        rval: dict[str, Any] = {
            "id": self.id,
            "type": self.plugin_type,
            "label": self.label,
            "doc": self.doc,
            "writable": self.get_writable(),
            "browsable": self.get_browsable(),
            "requires_roles": self.requires_roles,
            "requires_groups": self.requires_groups,
            "disable_templating": self.disable_templating,
            "scheme": self.get_scheme(),
            "supports": {
                "pagination": self.supports_pagination,
                "search": self.supports_search,
                "sorting": self.supports_sorting,
                "recursive": self.supports_recursive,
            },
        }
        if self.get_browsable():
            rval["uri_root"] = self.get_uri_root()
        if self.get_url() is not None:
            rval["url"] = self.get_url()
        if for_serialization:
            context = self._get_runtime_context(user_context=user_context)
            serialized_config = self._serialize_config(context.config)
            rval.update(serialized_config)
            if self.template_config.oidc_auth_provider is not None and user_context is not None:
                updated_headers = self._inject_oidc_bearer_token(dict(rval.get("http_headers") or {}), user_context)
                if updated_headers is not None:
                    rval["http_headers"] = updated_headers
            expires_at = self._compute_auth_expires_at(user_context)
            if expires_at is not None:
                rval["auth_expires_at"] = expires_at.isoformat()
        return rval

    def _serialize_config(self, config: TResolvedConfig) -> dict[str, Any]:
        """Serialize properties needed to recover plugin configuration.
        Used in to_dict method if for_serialization is True.

        Override this method in subclasses to customize serialization of the configuration.
        """
        return config.model_dump(
            exclude_unset=True,
            exclude_none=True,
            exclude=COMMON_FILE_SOURCE_PROP_NAMES,
        )

    def _get_runtime_context(
        self,
        opts: FilesSourceOptions | None = None,
        user_context: "OptionalUserContext" = None,
        metadata_out: RealizedSourceMetadata | None = None,
    ) -> FilesSourceRuntimeContext:
        """
        Get the runtime context for this file source, resolving the template configuration
        with the provided user context and options.
        """
        user_data = UserData(context=user_context)

        resolved_config = self._evaluate_template_config(user_data)

        # extra_props come from request-time callers (fetch headers, DRS access_url headers) and are
        # untrusted: apply them after templating so they are never evaluated, and only to this
        # call's copy so they can't persist on the shared plugin into other users' requests.
        if opts and opts.extra_props:
            extra_props = opts.extra_props.model_dump(exclude_unset=True)
            resolved_config = self.resolved_config_class.model_validate({**resolved_config.model_dump(), **extra_props})
        if self.template_config.oidc_auth_provider and user_context and hasattr(resolved_config, "http_headers"):
            updated_headers = self._inject_oidc_bearer_token(dict(resolved_config.http_headers or {}), user_context)
            if updated_headers is not None:
                resolved_config = resolved_config.model_copy(update={"http_headers": updated_headers})
        return FilesSourceRuntimeContext(user_data=user_data, config=resolved_config, metadata_out=metadata_out)

    def _apply_defaults_to_template(
        self, defaults: dict[str, Any], template_config: TTemplateConfig
    ) -> TTemplateConfig:
        """
        Merge default values into the template config.

        Values set in the template config take precedence over defaults.
        Returns a new template config instance with all required fields set.
        """
        template_updates = template_config.model_dump(exclude_none=True, exclude_defaults=True)
        defaults.update(template_updates)
        return self.template_config_class(**defaults)

    def _evaluate_template_config(self, user_data: UserData | None = None) -> TResolvedConfig:
        if self.disable_templating:
            # Convert template config to resolved config without template evaluation
            config_dict = self.template_config.model_dump(exclude_unset=True, exclude_none=True)
            return self.resolved_config_class(**config_dict)

        runtime_context = FilesSourceTemplateContext(
            user_data=user_data,
            environment=dict(os.environ),
            file_sources_config=self._file_sources_config,
        )
        return resolve_file_source_template(self.template_config, self.resolved_config_class, runtime_context)

    def list(
        self,
        path="/",
        recursive=False,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
        limit: int | None = None,
        offset: int | None = None,
        query: str | None = None,
        sort_by: str | None = None,
    ) -> tuple[list[AnyRemoteEntry], int]:
        self._check_user_access(user_context)
        self._check_credentials_fresh()
        if not self.supports_pagination and (limit is not None or offset is not None):
            raise RequestParameterInvalidException("Pagination is not supported by this file source.")
        if not self.supports_search and query:
            raise RequestParameterInvalidException("Server-side search is not supported by this file source.")
        if not self.supports_sorting and sort_by:
            raise RequestParameterInvalidException("Server-side sorting is not supported by this file source.")
        if self.supports_pagination:
            if limit is not None and limit < 1:
                raise RequestParameterInvalidException("Limit must be greater than 0.")
            if offset is not None and offset < 0:
                raise RequestParameterInvalidException("Offset must be greater than or equal to 0.")

        resolved_config = self._get_runtime_context(opts, user_context)
        self._refuse_private_addresses(resolved_config)
        write_intent = opts.write_intent if opts else False
        return self._list(resolved_config, path, recursive, write_intent, limit, offset, query, sort_by)

    def _list(
        self,
        context: FilesSourceRuntimeContext[TResolvedConfig],
        path="/",
        recursive=False,
        write_intent: bool = False,
        limit: int | None = None,
        offset: int | None = None,
        query: str | None = None,
        sort_by: str | None = None,
    ) -> tuple[builtins.list[AnyRemoteEntry], int]:
        raise NotImplementedError()

    def create_entry(
        self,
        entry_data: EntryData,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
    ) -> Entry:
        self._ensure_writeable()
        self._check_user_access(user_context)
        context = self._get_runtime_context(opts, user_context)
        self._refuse_private_addresses(context)
        return self._create_entry(entry_data, context)

    def _create_entry(self, entry_data: EntryData, context: FilesSourceRuntimeContext[TResolvedConfig]) -> Entry:
        """Create a new entry (directory) in the file source.

        The file source must be writeable.
        This function can be overridden by subclasses to provide a way of creating entries in the file source.
        """
        raise NotImplementedError()

    def exists(
        self,
        path: str,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
    ) -> bool:
        self._check_user_access(user_context)
        self._check_credentials_fresh()
        context = self._get_runtime_context(opts, user_context)
        self._refuse_private_addresses(context)
        return self._exists(path, context)

    def _exists(self, path: str, context: FilesSourceRuntimeContext[TResolvedConfig]) -> bool:
        """List the parent directory and look for path. Override where the backend has a direct lookup."""
        target = _normalize_path(path)
        try:
            entries, _ = self._list(context, posixpath.dirname(target), write_intent=True)
        except ObjectNotFound:
            return False
        return any(_normalize_path(entry.path) == target for entry in entries)

    def write_from(
        self,
        target_path: str,
        native_path: str,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
    ) -> str:
        self._ensure_writeable()
        self._check_user_access(user_context)
        self._check_credentials_fresh()
        resolved_config = self._get_runtime_context(opts, user_context)
        self._refuse_private_addresses(resolved_config)
        return self._write_from(target_path, native_path, resolved_config) or target_path

    @abc.abstractmethod
    def _write_from(
        self,
        target_path: str,
        native_path: str,
        context: FilesSourceRuntimeContext[TResolvedConfig],
    ) -> str | None:
        pass

    def realize_to(
        self,
        source_path: str,
        native_path: str,
        user_context: "OptionalUserContext" = None,
        opts: FilesSourceOptions | None = None,
        metadata_out: RealizedSourceMetadata | None = None,
    ):
        self._check_user_access(user_context)
        self._check_credentials_fresh()
        resolved_config = self._get_runtime_context(opts, user_context, metadata_out=metadata_out)
        self._refuse_private_addresses(resolved_config)
        self._realize_to(source_path, native_path, resolved_config)

    @abc.abstractmethod
    def _realize_to(
        self,
        source_path: str,
        native_path: str,
        context: FilesSourceRuntimeContext[TResolvedConfig],
    ):
        pass

    def _ensure_writeable(self):
        if not self.get_writable():
            raise Exception("Cannot write to a non-writable file source.")

    @property
    def _from_user_template(self) -> bool:
        return self.get_scheme() == USER_TEMPLATE_SCHEME

    def _refuse_private_addresses(self, context: FilesSourceRuntimeContext[TResolvedConfig]) -> None:
        # a source in the file sources configuration is trusted here; every source made from a user template
        # is checked, because its address can come from the user. Plugins that use galaxy.files.checked_http
        # check their requests in both cases.
        if not self._from_user_template:
            return
        config = context.config
        addresses = [getattr(config, name) for name in ADDRESS_FIELDS if isinstance(getattr(config, name, None), str)]
        # galaxy.files.uris imports galaxy.files, which imports this module
        from galaxy.files.uris import refuse_private_addresses

        refuse_private_addresses(addresses, self._file_sources_config.fetch_url_allowlist or [], self.label)

    def _check_user_access(self, user_context):
        """Raises an exception if the given user doesn't have the rights to access this file source.

        Warning: if the user_context is None, then the check is skipped. This is due to tool executions context
        not having access to the user_context. The validation will be done when checking the tool parameters.
        """
        if user_context is not None and not self.user_has_access(user_context):
            raise ItemAccessibilityException(f"User {user_context.username} has no access to file source.")

    def _user_has_required_roles(self, user_context: "FileSourcesUserContext") -> bool:
        if self.requires_roles:
            return self._evaluate_security_rules(self.requires_roles, user_context.role_names)
        return True

    def _user_has_required_groups(self, user_context: "FileSourcesUserContext") -> bool:
        if self.requires_groups:
            return self._evaluate_security_rules(self.requires_groups, user_context.group_names)
        return True

    def _evaluate_security_rules(self, rule_expression: str, user_credentials: set[str]) -> bool:
        token_evaluator = TokenContainedEvaluator(user_credentials)
        evaluator = BooleanExpressionEvaluator(token_evaluator)
        return evaluator.evaluate_expression(rule_expression)

    def _validate_security_rules(self) -> None:
        """Checks if the security rules defined in the plugin configuration are valid boolean expressions or raises
        a ConfigurationError exception otherwise."""

        def _get_error_msg_for(rule_name: str) -> str:
            return f"Invalid boolean expression for '{rule_name}' in {self.label} file source plugin configuration."

        if self.requires_roles and not BooleanExpressionEvaluator.is_valid_expression(self.requires_roles):
            raise ConfigurationError(_get_error_msg_for("requires_roles"))
        if self.requires_groups and not BooleanExpressionEvaluator.is_valid_expression(self.requires_groups):
            raise ConfigurationError(_get_error_msg_for("requires_groups"))


def uri_join(*args: str) -> str:
    # url_join doesn't work with non-standard scheme
    if "://" in (arg0 := args[0]):
        scheme, path = arg0.split("://", 1)
        rval = f"{scheme}://{slash_join(path, *args[1:]) if path else slash_join(*args[1:])}"
    else:
        rval = slash_join(*args)
    return rval


def slash_join(*args: str) -> str:
    # https://codereview.stackexchange.com/questions/175421/joining-strings-to-form-a-url
    return "/".join(arg.strip("/") for arg in args)


def _normalize_path(path: str) -> str:
    # one leading slash: posixpath.normpath keeps a leading "//"
    return posixpath.normpath("/" + path.lstrip("/"))


class DefaultBaseFilesSource(BaseFilesSource[BaseFileSourceTemplateConfiguration, BaseFileSourceConfiguration]):
    """A default implementation of BaseFilesSource that uses the base configuration models without any custom configuration."""

    template_config_class = BaseFileSourceTemplateConfiguration
    resolved_config_class = BaseFileSourceConfiguration
