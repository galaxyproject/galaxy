import logging

from galaxy import exceptions
from galaxy.files.models import FilesSourceRuntimeContext
from galaxy.files.sources._fsspec import (
    CacheOptionsDictType,
    FsspecBaseFileSourceConfiguration,
    FsspecBaseFileSourceTemplateConfiguration,
    FsspecFilesSource,
)
from galaxy.files.templates.models import (
    S3AddressingStyle,
    S3FSConfigMixin,
)
from galaxy.util.config_templates import TemplateExpansion
from galaxy.util.s3_checksum import (
    s3_checksum_config_kwargs,
    S3ChecksumConfigKwargs,
)

try:
    from s3fs import S3FileSystem
except ImportError:
    S3FileSystem = None


DEFAULT_ENFORCE_SYMLINK_SECURITY = True
DEFAULT_DELETE_ON_REALIZE = False
REQUIRED_PACKAGE = FS_PLUGIN_TYPE = "s3fs"

log = logging.getLogger(__name__)


class S3FsConfigKwargs(S3ChecksumConfigKwargs, total=False):
    s3: dict[str, S3AddressingStyle]


class S3FSFileSourceTemplateConfiguration(S3FSConfigMixin, FsspecBaseFileSourceTemplateConfiguration):
    anon: bool | TemplateExpansion = False
    endpoint_url: str | TemplateExpansion | None = None
    bucket: str | TemplateExpansion | None = None
    secret: str | TemplateExpansion | None = None
    key: str | TemplateExpansion | None = None
    addressing_style: S3AddressingStyle | None = None


class S3FSFileSourceConfiguration(S3FSConfigMixin, FsspecBaseFileSourceConfiguration):
    anon: bool = False
    endpoint_url: str | None = None
    bucket: str | None = None
    secret: str | None = None
    key: str | None = None
    addressing_style: S3AddressingStyle | None = None


class S3FsFilesSource(FsspecFilesSource[S3FSFileSourceTemplateConfiguration, S3FSFileSourceConfiguration]):
    plugin_type = FS_PLUGIN_TYPE
    required_module = S3FileSystem
    required_package = REQUIRED_PACKAGE

    template_config_class = S3FSFileSourceTemplateConfiguration
    resolved_config_class = S3FSFileSourceConfiguration

    def _open_fs(
        self,
        context: FilesSourceRuntimeContext[S3FSFileSourceConfiguration],
        cache_options: CacheOptionsDictType,
    ):
        if S3FileSystem is None:
            raise self.required_package_exception

        config = context.config
        client_kwargs = {"endpoint_url": config.endpoint_url} if config.endpoint_url else None
        config_kwargs = self._config_kwargs(config)
        fs = S3FileSystem(
            anon=config.anon,
            key=config.key,
            secret=config.secret,
            client_kwargs=client_kwargs,
            config_kwargs=config_kwargs,
            **cache_options,
        )
        return fs

    @staticmethod
    def _config_kwargs(config: S3FSFileSourceConfiguration) -> S3FsConfigKwargs | None:
        """botocore Config kwargs (forwarded to S3FileSystem) for checksum behavior and addressing style."""
        kwargs = S3FsConfigKwargs(**s3_checksum_config_kwargs(config.endpoint_url))
        if config.addressing_style:
            kwargs["s3"] = {"addressing_style": config.addressing_style}
        return kwargs or None

    def _to_filesystem_path(self, path: str, config: S3FSFileSourceConfiguration) -> str:
        """Convert an entry path to the S3 filesystem path format."""
        if path.startswith("s3://"):
            return path.replace("s3://", "")
        bucket = config.bucket
        if not bucket:
            raise exceptions.MessageException("Bucket name is required for S3FsFilesSource.")
        if not path.startswith("/"):
            path = f"/{path}"
        return f"{bucket}{path}"

    def _adapt_entry_path(self, filesystem_path: str, config: S3FSFileSourceConfiguration) -> str:
        """Remove the S3 bucket name from the filesystem path."""
        if config.bucket:
            bucket_prefix = f"{config.bucket}/"
            return filesystem_path.replace(bucket_prefix, "", 1)
        return filesystem_path

    def score_url_match(self, url: str):
        # We need to use template_config here because this is called before the template is expanded.
        bucket_name = self.template_config.bucket
        # For security, we need to ensure that a partial match doesn't work. e.g. s3://{bucket}something/myfiles
        if bucket_name and (url.startswith(f"s3://{bucket_name}/") or url == f"s3://{bucket_name}"):
            return len(f"s3://{bucket_name}")
        elif not bucket_name and url.startswith("s3://"):
            return len("s3://")
        else:
            return super().score_url_match(url)


__all__ = ("S3FsFilesSource",)
