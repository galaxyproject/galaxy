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
from typing import (
    Any,
    Literal,
    TypeAlias,
    TypeGuard,
)

LAZY_IMPORTS_ENV = "GALAXY_SET_METADATA_LAZY_IMPORTS"
CONFIGURE_ALL_MAPPERS_ENV = "GALAXY_SET_METADATA_CONFIGURE_ALL_MAPPERS"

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
    LazyImportMode: TypeAlias = Literal["all", "normal"]

    def is_valid_lazy_import_mode(mode: str) -> TypeGuard[LazyImportMode]:
        return mode in ("all", "normal")

    sys.set_lazy_imports_filter(_defer_galaxy_imports)
    mode = os.environ.get(LAZY_IMPORTS_ENV, "all")
    if not is_valid_lazy_import_mode(mode):
        raise ValueError(f"Invalid lazy import mode: {mode}")
    sys.set_lazy_imports(mode)

from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import (  # noqa: E402
    ClassManager,
    Mapper,
)
from sqlalchemy.orm.interfaces import EXT_SKIP  # noqa: E402

from galaxy.metadata.set_metadata import set_metadata as _set_metadata  # noqa: E402
from galaxy.model import mapper_registry  # noqa: E402


def _configure_mappers_on_first_use() -> None:
    """Configure the mapper of a model class when the class is first instantiated.

    SQLAlchemy configures every mapper when the first model object is created.
    That takes about half a second, nearly all of it for relationships of
    classes the metadata process never instantiates. The process runs no
    queries, so it only needs the mappers of the objects it builds.
    Set GALAXY_SET_METADATA_CONFIGURE_ALL_MAPPERS=1 in the job environment to
    configure all mappers again.
    """
    if not hasattr(mapper_registry, "_new_mappers"):
        # The flag is private to SQLAlchemy. Without it, configure all mappers.
        return
    instantiated: set[type] = set()

    def first_init(manager: ClassManager[Any], class_: type) -> None:
        instantiated.update(mapper.class_ for mapper in manager.mapper.iterate_to_root())
        mapper_registry._new_mappers = True

    def before_mapper_configured(mapper: Mapper[Any], class_: type) -> Any:
        return None if class_ in instantiated else EXT_SKIP

    def after_configured() -> None:
        # While mappers are skipped SQLAlchemy keeps the flag set and walks
        # all of them again for every object that is created.
        mapper_registry._new_mappers = False

    # Listening on the declarative base does not reach classes such as
    # HistoryDatasetAssociation, whose direct bases are unmapped mixins.
    for mapper in mapper_registry.mappers:
        event.listen(mapper.class_, "first_init", first_init, raw=True)
    event.listen(Mapper, "before_mapper_configured", before_mapper_configured, retval=True)
    event.listen(Mapper, "after_configured", after_configured)


def set_metadata() -> None:
    if os.environ.get(CONFIGURE_ALL_MAPPERS_ENV) != "1":
        _configure_mappers_on_first_use()
    _set_metadata()
    # Without this the interpreter spends most of a second collecting the
    # Galaxy model graph on shutdown. The OS reclaims the memory anyway.
    gc.freeze()


__all__ = ("set_metadata",)
