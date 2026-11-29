"""Entry point of the process that sets metadata on the outputs of a job.

The ``metadata/set.py`` script of a job and the ``galaxy-set-metadata`` console
script both start here. The process runs once per job and most of its wall time
is importing Galaxy and tearing the interpreter down again, not setting
metadata, so this module tunes the process before Galaxy is imported.

Importing this module changes the interpreter it is imported into. Import it
only as the entry point of a metadata process; everything else should import
:mod:`galaxy.metadata.set_metadata`.
"""

import gc
import os
import sys

LAZY_IMPORTS_ENV = "GALAXY_SET_METADATA_LAZY_IMPORTS"

# Pydantic loads its plugins (logfire and with it opentelemetry) when the first
# model class is built. The metadata process does not use that instrumentation.
os.environ.setdefault("PYDANTIC_DISABLE_PLUGINS", "__all__")


def _defer_galaxy_imports(importing_module: str | None, imported_module: str, fromlist: tuple[str, ...] | None) -> bool:
    # Only imports written in Galaxy's own modules are deferred. Third-party
    # packages keep importing their internals eagerly, so a dependency that
    # relies on import side effects cannot break the metadata process.
    return importing_module is not None and importing_module.partition(".")[0] in ("galaxy", "galaxy_ext")


if sys.version_info >= (3, 15):
    # Lazy imports (PEP 810): galaxy.model pulls in the API schema, tool models,
    # file source plugins and CWL support. Setting metadata uses almost none of
    # them. Set GALAXY_SET_METADATA_LAZY_IMPORTS=normal in the job environment
    # to import eagerly again.
    sys.set_lazy_imports_filter(_defer_galaxy_imports)
    sys.set_lazy_imports(os.environ.get(LAZY_IMPORTS_ENV, "all"))

from galaxy.metadata.set_metadata import set_metadata as _set_metadata  # noqa: E402


def set_metadata() -> None:
    _set_metadata()
    # Without this the interpreter spends most of a second collecting the
    # Galaxy model graph on shutdown. The OS reclaims the memory anyway.
    gc.freeze()


__all__ = ("set_metadata",)
