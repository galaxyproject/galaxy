import json
import logging
import math
import time
from datetime import (
    datetime,
    timezone,
)
from email.utils import parsedate_to_datetime
from typing import (
    Any,
    Optional,
)
from urllib.parse import quote

from requests import Session as RequestsSession

from galaxy import exceptions
from galaxy.files import FileSourcesUserContext
from galaxy.files.models import (
    FilesSourceOptions,
    PartialFilesSourceProperties,
    RealizedSourceMetadata,
)
from galaxy.files.uris import (
    ensure_file_sources,
    stream_url_to_file,
    ValidatingSession,
)
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    requests,
)
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.path import StrPath
from galaxy.util.user_agent import get_default_headers

log = logging.getLogger(__name__)

# Constants
CHUNK_SIZE = 8192

# POSIX NAME_MAX is 255 *bytes*, and dataset names are stored as TrimmedString(255)
# characters, so a 255-byte cap satisfies both limits at once.
MAX_DRS_NAME_BYTES = 255


def sanitize_drs_name(name: Any) -> Optional[str]:
    """Reduce an untrusted DRS object ``name`` to something safe to use as a dataset name.

    A DRS server can put anything in this field, and it ends up both as a dataset name and
    as an input to downstream filename construction, so strip it down to a single path
    component with no control characters. Returns None if nothing usable is left.

    Not :func:`galaxy.util.sanitize_for_filename` - that mangles legitimate Unicode and
    substitutes a random id rather than reporting failure.
    """
    if not isinstance(name, str):
        return None
    # Keep only the last path component so a name like "../../etc/passwd" cannot steer
    # anything downstream out of its intended directory.
    candidate = name.replace("\\", "/").split("/")[-1]
    candidate = "".join(c for c in candidate if c.isprintable()).strip()
    candidate = _truncate_to_bytes(candidate, MAX_DRS_NAME_BYTES).strip()
    if candidate in ("", ".", ".."):
        return None
    return candidate


def _truncate_to_bytes(value: str, max_bytes: int) -> str:
    """Trim ``value`` to at most ``max_bytes`` UTF-8 bytes without splitting a character.

    Counting characters isn't enough: 255 emoji are 255 characters but 1020 bytes, which
    overruns NAME_MAX the moment the name is used to build a path.
    """
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    # errors="ignore" drops the partial character the byte-wise cut may have left behind.
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _not_implemented(drs_uri: str, desc: str) -> NotImplementedError:
    missing_client_func = f"Galaxy client cannot currently fetch URIs {desc}."
    header = f"Missing client functionality required to fetch DRS URI {drs_uri}."

    # Provide specific help for S3 access methods
    if "s3" in desc.lower():
        rest_of_message = """For S3 access methods, this DRS resource uses AWS S3 storage.

        Most research data repositories require AWS credentials for S3 access:
        - Public datasets: May allow anonymous access via configured S3 file source
        - Controlled access: Requires specific AWS credentials/permissions
        - SPARC datasets: Use "Requester Pays" model (user pays ~$0.09/GB)

        To enable S3 support in Galaxy, configure an S3 file source:

        file_sources:
          - type: s3fs
            anon: true              # For public buckets
            # OR with credentials:
            key: YOUR_AWS_ACCESS_KEY
            secret: YOUR_AWS_SECRET_KEY
            id: s3_research_data

        Note: Some datasets (like SPARC) require RequestPayer='requester' parameter
        which is not currently supported by Galaxy's S3 file source.
        """
    else:
        rest_of_message = """Currently Galaxy client only works with HTTP/HTTPS targets but extensions for
        other types would be gladly welcomed by the Galaxy team. Please
        report use cases not covered by this function to our issue tracker
        at https://github.com/galaxyproject/galaxy/issues/new.
        """
    return NotImplementedError(f"{header} {missing_client_func} {rest_of_message}")


class RetryOptions:
    retry_times: int = 5
    override_retry_after: Optional[float] = None


# The longest wait before a DRS request is repeated, whatever the server asks for.
MAX_RETRY_AFTER_SECONDS = 30.0


def _retry_after_seconds(retry_after: str) -> float:
    """Return the wait a Retry-After header asks for, between 0 and ``MAX_RETRY_AFTER_SECONDS``.

    The header holds a number of seconds or an HTTP date. Anything else gives the longest wait.
    """
    try:
        seconds = float(retry_after)
        if math.isnan(seconds) or seconds < 0:
            return MAX_RETRY_AFTER_SECONDS
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(retry_after)
        except (TypeError, ValueError):
            return MAX_RETRY_AFTER_SECONDS
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        try:
            seconds = (retry_at - datetime.now(timezone.utc)).total_seconds()
        except OverflowError:
            return MAX_RETRY_AFTER_SECONDS
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


def retry_and_get(
    session: RequestsSession, get_url: str, retry_options: RetryOptions, headers: Optional[dict] = None
) -> requests.Response:
    response = session.get(get_url, timeout=DEFAULT_SOCKET_TIMEOUT, headers=headers)
    response.raise_for_status()
    if response.status_code == 202:
        if retry_options.retry_times == 0:
            raise Exception("Timeout waiting on DRS URI response")
        if "Retry-After" not in response.headers:
            raise ValueError("Remote DRS URI response invalid (Retry-After must be specified for 202 statuses)")
        retry_after = retry_options.override_retry_after or _retry_after_seconds(response.headers["Retry-After"])
        time.sleep(retry_after)
        retry_options.retry_times -= 1
        return retry_and_get(session, get_url, retry_options, headers=headers)
    else:
        return response


def _get_access_info(
    session: RequestsSession, obj_url: str, access_method: dict, headers: Optional[dict] = None
) -> tuple[str, dict]:
    # Prefer access_id resolution to get signed/authenticated URLs
    if access_method.get("access_id"):
        access_id = access_method["access_id"]
        access_get_url = f"{obj_url}/access/{access_id}"
        access_response = session.get(access_get_url, timeout=DEFAULT_SOCKET_TIMEOUT, headers=headers)
        access_response.raise_for_status()
        access_response_object = access_response.json()
        access_url = access_response_object
    elif access_method.get("access_url"):
        access_url = access_method["access_url"]
    else:
        raise ValueError("Access method must contain either 'access_id' or 'access_url'")

    url = access_url["url"]
    headers_list = access_url.get("headers") or []
    headers_as_dict = {}
    for header_str in headers_list:
        key, value = header_str.split(": ", 1)
        headers_as_dict[key] = value

    return url, headers_as_dict


def _download_s3_file(s3_url: str, target_path: StrPath, headers: Optional[dict] = None) -> None:
    """Download file from S3 URL directly using s3fs or requests (for signed URLs)."""
    try:
        # If the URL has query parameters (signed URL), use requests directly
        if "?" in s3_url and ("X-Amz-Algorithm" in s3_url or "Signature" in s3_url):
            log.debug("Using requests for signed S3 URL")
            response = requests.get(s3_url, headers=headers or {}, timeout=DEFAULT_SOCKET_TIMEOUT, stream=True)
            response.raise_for_status()

            with open(target_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                    f.write(chunk)
            return

        # For raw S3 URLs, try s3fs with different access patterns
        log.debug(f"Using s3fs for S3 URL: {s3_url}")
        import s3fs

        s3_path = s3_url[5:]  # Remove 's3://' prefix

        # Try different S3 access methods in order of preference
        access_methods = [
            ("anonymous", lambda: s3fs.S3FileSystem(anon=True)),
            ("authenticated", lambda: s3fs.S3FileSystem()),
            ("requester_pays", lambda: s3fs.S3FileSystem(requester_pays=True)),
        ]

        last_error = None
        for method_name, fs_factory in access_methods:
            try:
                fs = fs_factory()
                with fs.open(s3_path, "rb") as s3_file:
                    with open(target_path, "wb") as local_file:
                        while True:
                            chunk = s3_file.read(CHUNK_SIZE)
                            if not chunk:
                                break
                            local_file.write(chunk)
                log.debug(f"S3 download successful using {method_name} access")
                return
            except Exception as e:
                log.debug(f"S3 {method_name} access failed: {e}")
                last_error = e
                continue

        # If all methods failed, raise the last error
        if last_error:
            raise last_error

    except ImportError as e:
        raise ImportError("s3fs package is required for S3 URL support") from e
    except requests.exceptions.RequestException as e:
        log.debug(f"S3 HTTP download failed: {e}")
        raise
    except Exception as e:
        log.debug(f"S3 download failed: {e}")
        raise


class CompactIdentifierResolver:
    _instance: Optional["CompactIdentifierResolver"] = None
    _initialized: bool = False

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, cache_ttl: int = 86400):
        # Prevent re-initialization of singleton
        if not self._initialized:
            self._cache: dict[str, dict] = {}
            self._cache_ttl = cache_ttl
            self._initialized = True

    @classmethod
    def _reset_singleton(cls):
        """Reset the singleton instance - for testing only."""
        cls._instance = None
        cls._initialized = False

    def _is_cached(self, prefix: str) -> bool:
        if prefix not in self._cache:
            return False
        cached_time = self._cache[prefix].get("timestamp", 0)
        return (time.time() - cached_time) < self._cache_ttl

    def _cache_result(self, prefix: str, url_pattern: str):
        self._cache[prefix] = {"url_pattern": url_pattern, "timestamp": time.time()}

    def _query_identifiers_org(self, prefix: str) -> Optional[str]:
        try:
            namespace_url = (
                f"https://registry.api.identifiers.org/restApi/namespaces/search/findByPrefix?prefix={prefix}"
            )
            response = requests.get(namespace_url, timeout=DEFAULT_SOCKET_TIMEOUT)
            response.raise_for_status()

            namespace_data = response.json()
            if not namespace_data or "_links" not in namespace_data:
                return None

            if "resources" in namespace_data["_links"]:
                resources_url = namespace_data["_links"]["resources"]["href"]
            else:
                return None
            response = requests.get(resources_url, timeout=DEFAULT_SOCKET_TIMEOUT)
            response.raise_for_status()

            resources = response.json()
            if "_embedded" in resources and "resources" in resources["_embedded"]:
                official_resource = None
                fallback_resource = None

                for resource in resources["_embedded"]["resources"]:
                    if "urlPattern" in resource:
                        if resource.get("official", False):
                            official_resource = resource
                            break
                        elif fallback_resource is None:
                            fallback_resource = resource

                best_resource = official_resource or fallback_resource
                if best_resource:
                    return best_resource["urlPattern"]

        except requests.exceptions.RequestException as e:
            log.warning(f"Failed to query identifiers.org for prefix {prefix}: {e}")
        except (KeyError, json.JSONDecodeError) as e:
            log.warning(f"Invalid response from identifiers.org for prefix {prefix}: {e}")

        return None

    def resolve_prefix(self, prefix: str) -> Optional[str]:
        if self._is_cached(prefix):
            return self._cache[prefix]["url_pattern"]

        url_pattern = self._query_identifiers_org(prefix)

        if url_pattern:
            self._cache_result(prefix, url_pattern)
            log.info(f"Resolved DRS prefix '{prefix}' to URL pattern: {url_pattern}")
        else:
            log.warning(f"Could not resolve DRS prefix '{prefix}' via identifiers.org")

        return url_pattern


def parse_compact_identifier(drs_uri: str) -> tuple[str, str]:
    if not drs_uri.startswith("drs://"):
        raise ValueError(f"Not a valid DRS URI: {drs_uri}")

    rest_of_uri = drs_uri[len("drs://") :]

    colon_idx = rest_of_uri.find(":")
    if colon_idx == -1:
        raise ValueError(f"Invalid compact identifier format (missing colon): {drs_uri}")

    prefix = rest_of_uri[:colon_idx]
    accession = rest_of_uri[colon_idx + 1 :]

    if not all(c.islower() or c.isdigit() or c in "._" for c in prefix):
        raise ValueError(
            f"Invalid prefix format '{prefix}': must contain only lowercase letters, numbers, dots, and underscores"
        )

    if not prefix or not accession:
        raise ValueError(f"Empty prefix or accession in compact identifier: {drs_uri}")

    return prefix, accession


def resolve_compact_identifier_to_url(drs_uri: str, resolver: Optional[CompactIdentifierResolver] = None) -> str:
    prefix, accession = parse_compact_identifier(drs_uri)

    if resolver is None:
        resolver = CompactIdentifierResolver()

    url_pattern = resolver.resolve_prefix(prefix)
    if not url_pattern:
        raise ValueError(f"Could not resolve prefix '{prefix}' via identifiers.org")

    # Special handling for DRS providers with inconsistent identifiers.org registrations.
    # Some providers register URL patterns that include resource types (e.g., "/package/{$id}")
    # but their sample IDs also include the resource type (e.g., "package/uuid"),
    # creating duplication during pattern substitution. This affects multiple providers:
    # - SPARC DRS: drs://sparc.drs:package/uuid → URL pattern has "/package/{$id}"
    # - GTEx on AnVIL: drs://dg.ANV0:dg.ANV0/uuid → prefix appears twice
    # See: https://github.com/ga4gh/data-repository-service-schemas/issues/340
    if prefix == "sparc.drs" and accession.startswith("package/") and "/package/{$id}" in url_pattern:
        # Remove "package/" from the accession to avoid duplication
        accession = accession[8:]  # len("package/") = 8
        log.debug(f"Adjusted SPARC DRS accession to avoid duplication: {accession}")

    encoded_accession = quote(accession, safe="")
    resolved_url = url_pattern.replace("{$id}", encoded_accession)

    if not resolved_url.startswith(("http://", "https://")):
        raise ValueError(f"Resolved URL is not HTTP(S): {resolved_url}")

    # Additional validation to prevent URL injection
    if "\n" in resolved_url or "\r" in resolved_url:
        raise ValueError(f"Invalid characters in resolved URL: {resolved_url}")

    return resolved_url


def fetch_drs_to_file(
    drs_uri: str,
    target_path: StrPath,
    user_context: Optional[FileSourcesUserContext],
    force_http=False,
    retry_options: Optional[RetryOptions] = None,
    headers: Optional[dict] = None,
    fetch_url_allowlist: Optional[list[IpAllowedListEntryT]] = None,
    metadata_out: Optional[RealizedSourceMetadata] = None,
):
    """Fetch contents of drs:// URI to a target path.

    If ``metadata_out`` is supplied and the DRS object declares a usable ``name``, it is
    reported back under the ``name`` key so callers can name the dataset something better
    than the opaque identifier in the URI. It is populated on a best-effort basis and is
    never cleared, so callers should pass a dict scoped to a single fetch rather than
    reusing one and assuming a missing key means this call reported nothing.
    """
    if not drs_uri.startswith("drs://"):
        raise ValueError(f"Unknown scheme for drs_uri {drs_uri}")

    rest_of_drs_uri = drs_uri[len("drs://") :]

    # Try compact identifier first (prefix:accession format)
    get_url = None
    if ":" in rest_of_drs_uri:
        try:
            get_url = resolve_compact_identifier_to_url(drs_uri)
            log.info(f"Resolved compact identifier DRS URI {drs_uri} to {get_url}")
        except ValueError as e:
            # If compact identifier resolution fails and we have "/", try legacy format
            if "/" in rest_of_drs_uri:
                log.debug(f"Compact identifier resolution failed for {drs_uri}, trying legacy format: {e}")
                get_url = None
            else:
                raise ValueError(f"Failed to resolve compact identifier DRS URI {drs_uri}: {str(e)}")

    # Fall back to legacy format if compact identifier failed
    if get_url is None:
        if "/" in rest_of_drs_uri:
            netspec, object_id = rest_of_drs_uri.split("/", 1)
            scheme = "https"
            if force_http:
                scheme = "http"
            get_url = f"{scheme}://{netspec}/ga4gh/drs/v1/objects/{object_id}"
        else:
            raise ValueError(f"Invalid DRS URI format: {drs_uri}")
    headers = {**(headers or {}), **get_default_headers()}
    with ValidatingSession(fetch_url_allowlist or []) as session:
        response = retry_and_get(session, get_url, retry_options or RetryOptions(), headers=headers)
        response.raise_for_status()
        response_object = response.json()
        access_methods = response_object.get("access_methods", [])
        if len(access_methods) == 0:
            raise ValueError(f"No access methods found in DRS response for {drs_uri}")

        if metadata_out is not None:
            drs_name = sanitize_drs_name(response_object.get("name"))
            if drs_name:
                metadata_out["name"] = drs_name

        downloaded = False
        for access_method in access_methods:
            access_url, access_headers = _get_access_info(session, get_url, access_method, headers=headers)
            opts = FilesSourceOptions()
            if access_method["type"] in ("https", "ftp"):
                extra_props = {
                    "http_headers": access_headers or {},
                    "fetch_url_allowlist": fetch_url_allowlist or [],
                }
                opts.extra_props = PartialFilesSourceProperties(**extra_props)
            elif access_method["type"] == "s3":
                # S3 access method - requires S3 file source configuration
                # Note: SPARC datasets use "Requester Pays" buckets which require
                # RequestPayer='requester' parameter (not currently supported by Galaxy S3 file source)
                log.debug(f"Processing S3 access method: {access_url}")
                extra_props = {
                    "fetch_url_allowlist": fetch_url_allowlist or [],
                }
                opts.extra_props = PartialFilesSourceProperties(**extra_props)

            # Handle S3 URLs directly using s3fs instead of going through file sources
            if access_url.startswith("s3://"):
                try:
                    log.debug(f"Handling S3 URL directly: {access_url}")
                    _download_s3_file(access_url, target_path, access_headers)
                    downloaded = True
                    break
                except Exception as e:
                    log.debug(f"Failed to fetch via {access_method['type']} access method: {e}")
                    continue

            file_sources = ensure_file_sources(user_context.file_sources if user_context else None)
            try:
                file_sources.get_file_source_path(access_url)
            except exceptions.RequestParameterInvalidException:
                # No file source handles this access method, try the next one.
                continue
            try:
                stream_url_to_file(
                    access_url,
                    target_path=str(target_path),
                    file_sources=file_sources,
                    user_context=user_context,
                    file_source_opts=opts,
                )
                downloaded = True
                break
            except exceptions.MessageException:
                # Verification and configuration refusals stop the lookup.
                raise
            except Exception as e:
                log.debug(f"Unexpected error with {access_method['type']} access method: {e}")
                continue

    if not downloaded:
        unimplemented_access_types = [m["type"] for m in access_methods]
        raise _not_implemented(drs_uri, f"that are fetched via unimplemented types ({unimplemented_access_types})")
