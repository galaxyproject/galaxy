import base64
import hashlib
import re
import socket
from dataclasses import dataclass
from io import StringIO
from typing import (
    TYPE_CHECKING,
)

try:
    from fsspec.implementations.sftp import SFTPFileSystem
    from paramiko import (
        MissingHostKeyPolicy,
        PKey,
        SSHClient,
        SSHException,
    )
    from paramiko.ecdsakey import ECDSAKey
    from paramiko.ed25519key import Ed25519Key
    from paramiko.rsakey import RSAKey
except ImportError:
    SFTPFileSystem = None
    MissingHostKeyPolicy = object  # type: ignore[assignment, misc]
    if TYPE_CHECKING:
        from paramiko import (
            PKey,
            SSHClient,
            SSHException,
        )
        from paramiko.ecdsakey import ECDSAKey
        from paramiko.ed25519key import Ed25519Key
        from paramiko.rsakey import RSAKey

from galaxy.exceptions import (
    AuthenticationFailed,
    MessageException,
)
from galaxy.files import USER_FILE_SOURCES_SCHEME
from galaxy.files.models import FilesSourceRuntimeContext
from galaxy.files.sources._fsspec import (
    CacheOptionsDictType,
    FsspecBaseFileSourceConfiguration,
    FsspecBaseFileSourceTemplateConfiguration,
    FsspecFilesSource,
)
from galaxy.files.uris import refuse_a_private_address
from galaxy.util.config_templates import TemplateExpansion

# as printed by ssh-keygen -l and by ssh when it meets a new host
FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")


def _parse_private_key(private_key: str, password: str | None):
    # Paramiko cannot autodetect the key type, so try the supported key classes.
    for pkey_class in (RSAKey, ECDSAKey, Ed25519Key):
        try:
            with StringIO(private_key) as pkey_file:
                return pkey_class.from_private_key(pkey_file, password=password)
        except Exception:
            continue

    return None


def _fingerprint(key: "PKey") -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


@dataclass(frozen=True)
class ExpectedHostKeys(MissingHostKeyPolicy):
    """Accept the server only if its key has one of the given fingerprints; a dataclass, so fsspec caches by them."""

    fingerprints: tuple[str, ...]

    def missing_host_key(self, client: "SSHClient", hostname: str, key: "PKey") -> None:
        fingerprint = _fingerprint(key)
        if fingerprint not in self.fingerprints:
            raise SSHException(
                f"The SSH server {hostname} sent a {key.get_name()} host key with fingerprint {fingerprint}, "
                "which is not the host key given for this file source."
            )


class SshFileSourceTemplateConfiguration(FsspecBaseFileSourceTemplateConfiguration):
    host: str | TemplateExpansion
    user: str | TemplateExpansion | None = None
    passwd: str | TemplateExpansion | None = None
    pkey: str | TemplateExpansion | None = None
    timeout: int | TemplateExpansion = 10
    port: int | TemplateExpansion = 22
    compress: bool | TemplateExpansion = False
    path: str | TemplateExpansion
    host_key: str | TemplateExpansion | None = None


class SshFileSourceConfiguration(FsspecBaseFileSourceConfiguration):
    host: str
    user: str | None = None
    passwd: str | None = None
    pkey: str | None = None
    timeout: int = 10
    port: int = 22
    compress: bool = False
    path: str
    host_key: str | None = None


class SshFilesSource(FsspecFilesSource[SshFileSourceTemplateConfiguration, SshFileSourceConfiguration]):
    plugin_type = "ssh"
    required_module = SFTPFileSystem
    required_package = "fsspec"

    template_config_class = SshFileSourceTemplateConfiguration
    resolved_config_class = SshFileSourceConfiguration

    def _open_fs(
        self,
        context: FilesSourceRuntimeContext[SshFileSourceConfiguration],
        cache_options: CacheOptionsDictType,  # Ignored because fsspec's SFTPFileSystem does not support caching options.
    ):
        if SFTPFileSystem is None:
            raise self.required_package_exception

        config = context.config
        pkey = None
        password = config.passwd
        if config.pkey:
            pkey = _parse_private_key(config.pkey, config.passwd)
            if pkey is None:
                raise AuthenticationFailed("Invalid or unsupported SSH private key provided.")
            password = None

        host = config.host.strip()
        if self.get_scheme() == USER_FILE_SOURCES_SCHEME:
            # an admin-configured server is trusted; one a user typed into a template is checked
            host = self._checked_address(host, config.port)
        host_key_policy = None
        if config.host_key:
            fingerprints = tuple(FINGERPRINT.findall(config.host_key))
            if not fingerprints:
                raise MessageException(
                    "The SSH host key must be a fingerprint like SHA256:..., as ssh-keygen -l prints."
                )
            host_key_policy = ExpectedHostKeys(fingerprints)

        fs = SFTPFileSystem(
            host=host,
            username=config.user,
            password=password,
            pkey=pkey,
            port=config.port,
            timeout=config.timeout,
            allow_agent=False,
            look_for_keys=False,
            compress=config.compress,
            host_key_policy=host_key_policy,
        )
        return fs

    def _checked_address(self, host: str, port: int) -> str:
        """Resolve ``host`` once, refuse it if any address is on this server's network, and return one to connect to.

        Connecting to the checked address, not the name, keeps a second DNS answer from pointing elsewhere.
        """
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
            raise MessageException(f"Could not find {host}, the address of {self.label}.")
        addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
        for address in addresses:
            url = f"https://[{address}]" if ":" in address else f"https://{address}"
            refuse_a_private_address(url, self._file_sources_config.fetch_url_allowlist or [], self.label, url)
        return addresses[0]

    def _to_filesystem_path(self, path: str, config: SshFileSourceConfiguration) -> str:
        base = config.path.rstrip("/")
        relative = path.lstrip("/")
        if not relative:
            return base or "/"
        return f"{base}/{relative}"

    def _adapt_entry_path(self, filesystem_path: str, config: SshFileSourceConfiguration) -> str:
        base = config.path.rstrip("/")
        if base and filesystem_path.startswith(base):
            virtual_path = filesystem_path[len(base) :]
            if not virtual_path:
                return "/"
            if not virtual_path.startswith("/"):
                virtual_path = f"/{virtual_path}"
            return virtual_path
        return filesystem_path


__all__ = ("SshFilesSource",)
