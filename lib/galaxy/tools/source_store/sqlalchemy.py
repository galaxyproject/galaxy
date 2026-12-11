"""
SQLAlchemy-backed tool source store.

A self-contained store that owns its own engine + metadata, decoupled
from ``galaxy.model``. Works with any SQLAlchemy URL (sqlite, postgres,
mysql, …); the SQLite single-file path is the typical use case
(shippable on CVMFS) but nothing about the schema is sqlite-specific.
"""

import functools
import gzip
import json
import logging
import os
import threading
from collections.abc import (
    Callable,
    Iterator,
)
from contextlib import nullcontext
from datetime import (
    datetime,
    timedelta,
)
from typing import (
    Any,
    Concatenate,
    ParamSpec,
    TypeVar,
)

from sqlalchemy import (
    create_engine,
    inspect,
    LargeBinary,
    MetaData,
    or_,
    select,
    String,
    Text,
    update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import (
    IntegrityError,
    OperationalError,
    SQLAlchemyError,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    Session,
    sessionmaker,
)

from galaxy.util import now
from .index import (
    index_stamp,
    index_stamp_errors,
    ToolIndex,
    ToolIndexEntry,
)
from .interface import (
    PopulateLease,
    PopulateLeaseBusy,
    PopulateLeaseError,
    ReadOnlyStoreError,
    StoredToolSource,
    ToolSourceStore,
)
from .manifest import sqlite_database_path

log = logging.getLogger(__name__)

# (inode, size, mtime_ns) of a database file.
_FileSignature = tuple[int, int, int]

# pysqlite's 5s default is too short for slow commits (network/FUSE
# filesystems) when several processes write one store.
SQLITE_BUSY_TIMEOUT_SECONDS = 60


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _serialized_write(
    method: "Callable[Concatenate[SqlAlchemyToolSourceStore, _P], _R]",
) -> "Callable[Concatenate[SqlAlchemyToolSourceStore, _P], _R]":
    """Hold the store's write lock, so threads queue here instead of failing
    inside SQLite once its busy timeout expires."""

    @functools.wraps(method)
    def wrapper(self: "SqlAlchemyToolSourceStore", *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with self._write_lock:
            return method(self, *args, **kwargs)

    return wrapper


# Independent SQLAlchemy metadata — a tool source bundle has nothing to
# do with the Galaxy ORM and must be openable without booting Galaxy.
_metadata = MetaData()


class _Base(DeclarativeBase):
    metadata = _metadata


class _ToolSourceRow(_Base):
    __tablename__ = "tool_source"

    # One row per source path; ``hash`` fingerprints the expanded content
    # and is non-unique — distinct files can expand to identical content
    # yet each path must resolve through ``get_by_source_path``.
    id: Mapped[int] = mapped_column(primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), index=True)
    tool_source_class: Mapped[str] = mapped_column(String(64))
    raw_source: Mapped[str] = mapped_column(Text)
    tool_id: Mapped[str | None] = mapped_column(String(255), index=True)
    tool_version: Mapped[str | None] = mapped_column(String(64))
    tool_dir: Mapped[str | None] = mapped_column(Text)
    source_path: Mapped[str | None] = mapped_column(String(1024), index=True)
    stored_at: Mapped[datetime | None] = mapped_column()
    extra_metadata: Mapped[str | None] = mapped_column(Text)  # JSON


class _ToolIndexRow(_Base):
    __tablename__ = "tool_index"

    id: Mapped[int] = mapped_column(primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)  # gzip-compressed JSON
    built_at: Mapped[datetime | None] = mapped_column()


class _PopulateLeaseRow(_Base):
    __tablename__ = "tool_source_populate_lease"

    # Singleton row (id 1). Times are naive UTC.
    id: Mapped[int] = mapped_column(primary_key=True)
    holder: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime | None] = mapped_column()
    populated_at: Mapped[datetime | None] = mapped_column()


_LEASE_ROW_ID = 1


def _lease_errors(method: Callable[_P, _R]) -> Callable[_P, _R]:
    """Raise database errors as :class:`PopulateLeaseError`."""

    @functools.wraps(method)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return method(*args, **kwargs)
        except OperationalError as e:
            raise PopulateLeaseBusy(str(e)) from e
        except SQLAlchemyError as e:
            raise PopulateLeaseError(str(e)) from e

    return wrapper


class _SqlAlchemyPopulateLease(PopulateLease):
    """Populate lease kept in a row of the store's own database.

    Each operation is one short transaction, so waiting for a populate never
    depends on the SQLite busy timeout. Expiry compares clocks of the hosts
    sharing the store; the lease TTL must exceed their clock skew.
    """

    def __init__(self, store: "SqlAlchemyToolSourceStore") -> None:
        self._store = store

    @_lease_errors
    def last_populated_at(self) -> datetime | None:
        with self._store._session() as session:
            return session.execute(
                select(_PopulateLeaseRow.populated_at).where(_PopulateLeaseRow.id == _LEASE_ROW_ID)
            ).scalar_one_or_none()

    @_lease_errors
    def try_acquire(self, holder: str, ttl: timedelta) -> bool:
        current_time = now()
        with self._store._session() as session:
            # Read first so that waiters polling a held lease do not take the
            # write lock on every poll.
            current = session.execute(
                select(_PopulateLeaseRow.holder, _PopulateLeaseRow.expires_at).where(
                    _PopulateLeaseRow.id == _LEASE_ROW_ID
                )
            ).first()
        if (
            current is not None
            and current.holder not in (None, holder)
            and current.expires_at is not None
            and current.expires_at >= current_time
        ):
            return False
        with self._store._write_lock, self._store._session() as session:
            result = session.execute(
                update(_PopulateLeaseRow)
                .where(
                    _PopulateLeaseRow.id == _LEASE_ROW_ID,
                    or_(
                        _PopulateLeaseRow.holder.is_(None),
                        _PopulateLeaseRow.holder == holder,
                        _PopulateLeaseRow.expires_at < current_time,
                    ),
                )
                .values(holder=holder, expires_at=current_time + ttl)
            )
            if result.rowcount:  # type: ignore[attr-defined]
                session.commit()
                return True
            # Either another process holds the lease or the row does not
            # exist yet; inserting it fails on the primary key in the first case.
            session.add(_PopulateLeaseRow(id=_LEASE_ROW_ID, holder=holder, expires_at=current_time + ttl))
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                return False
            return True

    @_lease_errors
    def renew(self, holder: str, ttl: timedelta) -> bool:
        with self._store._write_lock, self._store._session() as session:
            result = session.execute(
                update(_PopulateLeaseRow)
                .where(_PopulateLeaseRow.id == _LEASE_ROW_ID, _PopulateLeaseRow.holder == holder)
                .values(expires_at=now() + ttl)
            )
            session.commit()
            return bool(result.rowcount)  # type: ignore[attr-defined]

    @_lease_errors
    def release(self, holder: str, populated: bool) -> None:
        values: dict[str, Any] = {"holder": None, "expires_at": None}
        if populated:
            values["populated_at"] = now()
        with self._store._write_lock, self._store._session() as session:
            session.execute(
                update(_PopulateLeaseRow)
                .where(_PopulateLeaseRow.id == _LEASE_ROW_ID, _PopulateLeaseRow.holder == holder)
                .values(**values)
            )
            session.commit()


class SqlAlchemyToolSourceStore(ToolSourceStore):
    """A tool source store backed by any SQLAlchemy-compatible database.

    Each instance owns a private engine + metadata, separate from the
    Galaxy ORM, so the schema travels with the data and the store is
    openable without booting Galaxy.

    Args:
        url: SQLAlchemy URL.
        read_only: If True, refuse all mutating operations with
            :class:`ReadOnlyStoreError`. This is enforced at the Python
            level only - make sure the connection user lacks write
            privileges if that matters. For SQLite connection-level
            read-only, use a URI such as
            ``sqlite:///file:/path/to/store.sqlite?mode=ro&uri=true``.
    """

    def __init__(
        self,
        url: str,
        read_only: bool = False,
        freshness_probe: Callable[[], str] | None = None,
    ) -> None:
        self.url = url
        self.manifest_url = url
        self.read_only = read_only
        self._freshness_probe = freshness_probe
        self._cached_index: ToolIndex | None = None
        self._database_path = sqlite_database_path(url) if read_only else None
        # Database file signature taken before the cached index was read.
        self._cached_index_signature: tuple[_FileSignature, _FileSignature | None] | None = None

        self._ensure_sqlite_parent_directory(url)

        is_sqlite = make_url(url).drivername.split("+")[0] == "sqlite"
        # Re-entrant: update_index_entry calls store_index while holding it.
        # Covers this instance only; other instances writing the same file
        # rely on the busy timeout. Server databases handle concurrent writers.
        self._write_lock: threading.RLock | nullcontext[None] = threading.RLock() if is_sqlite else nullcontext()
        connect_args = {"timeout": SQLITE_BUSY_TIMEOUT_SECONDS} if is_sqlite else {}
        self._engine = create_engine(url, future=True, connect_args=connect_args)
        if not read_only and not self._is_remote_engine():
            self._create_sqlite_schema()
        elif not read_only:
            # Best-effort create_all on remote backends - harmless if
            # tables already exist.
            try:
                _metadata.create_all(self._engine)
            except Exception as e:
                log.error(f"could not auto-create tool source tables on {self._engine.url.drivername!r}: {e}")
        self._Session = sessionmaker(bind=self._engine, future=True)

    def _create_sqlite_schema(self) -> None:
        """Create missing tables and indexes as one transaction.

        ``create_all`` checks for each table and then creates it in separate
        statements, so processes opening a new database at the same time
        can all see the table missing and all try to create it. Taking the
        database write lock first makes the check and the DDL atomic across
        processes; the lock is held only for the DDL. A store that already
        has every table is opened without taking the lock.
        """
        if set(_metadata.tables) <= set(inspect(self._engine).get_table_names()):
            return
        with self._engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            _metadata.create_all(connection)
            connection.commit()

    def _is_remote_engine(self) -> bool:
        return self._engine.url.drivername.split("+")[0] not in {"sqlite"}

    def _ensure_sqlite_parent_directory(self, url: str) -> None:
        parsed_url = make_url(url)
        if parsed_url.drivername.split("+")[0] != "sqlite":
            return
        if str(parsed_url.query.get("uri", "")).lower() in {"true", "1", "yes"}:
            return
        database = parsed_url.database
        if not database or database == ":memory:":
            return
        os.makedirs(os.path.dirname(os.path.abspath(database)) or ".", exist_ok=True)

    # --- helpers --------------------------------------------------------

    def _session(self) -> Session:
        return self._Session()

    def _database_signature(self) -> tuple[_FileSignature, _FileSignature | None] | None:
        if self._database_path is None:
            return None
        try:
            st = os.stat(self._database_path)
        except OSError:
            return None
        # A database in WAL mode commits into the -wal file and leaves the
        # main file untouched until a checkpoint.
        try:
            wal = os.stat(f"{self._database_path}-wal")
            wal_signature: _FileSignature | None = (wal.st_ino, wal.st_size, wal.st_mtime_ns)
        except OSError:
            wal_signature = None
        return ((st.st_ino, st.st_size, st.st_mtime_ns), wal_signature)

    def _ensure_writable(self) -> None:
        if self.read_only:
            raise ReadOnlyStoreError(f"tool source store at {self.url} is read-only")

    # --- ToolSourceStore: per-source ops --------------------------------

    @_serialized_write
    def store(self, tool_source: StoredToolSource) -> str:
        """Store a source; one row per ``source_path``, path-less sources
        deduplicate on content hash (see :class:`_ToolSourceRow`)."""
        self._ensure_writable()
        with self._session() as session:
            if tool_source.source_path:
                existing = (
                    session.execute(
                        select(_ToolSourceRow).where(_ToolSourceRow.source_path == tool_source.source_path).limit(1)
                    )
                    .scalars()
                    .first()
                )
                if existing is not None:
                    existing.hash = tool_source.hash
                    existing.tool_source_class = tool_source.tool_source_class
                    existing.raw_source = tool_source.raw_source
                    existing.tool_id = tool_source.tool_id
                    existing.tool_version = tool_source.tool_version
                    existing.tool_dir = tool_source.tool_dir
                    existing.stored_at = tool_source.stored_at
                    existing.extra_metadata = json.dumps(tool_source.metadata) if tool_source.metadata else None
                    session.commit()
                    return tool_source.hash
            else:
                existing = (
                    session.execute(select(_ToolSourceRow).where(_ToolSourceRow.hash == tool_source.hash).limit(1))
                    .scalars()
                    .first()
                )
                if existing is not None:
                    return tool_source.hash
            row = _ToolSourceRow(
                hash=tool_source.hash,
                tool_source_class=tool_source.tool_source_class,
                raw_source=tool_source.raw_source,
                tool_id=tool_source.tool_id,
                tool_version=tool_source.tool_version,
                tool_dir=tool_source.tool_dir,
                source_path=tool_source.source_path,
                stored_at=tool_source.stored_at,
                extra_metadata=json.dumps(tool_source.metadata) if tool_source.metadata else None,
            )
            session.add(row)
            session.commit()
        return tool_source.hash

    def get(self, hash: str) -> StoredToolSource | None:
        with self._session() as session:
            row = session.execute(select(_ToolSourceRow).where(_ToolSourceRow.hash == hash).limit(1)).scalars().first()
            if row is None:
                return None
            return self._row_to_stored(row)

    def exists(self, hash: str) -> bool:
        with self._session() as session:
            row = (
                session.execute(select(_ToolSourceRow.id).where(_ToolSourceRow.hash == hash).limit(1)).scalars().first()
            )
            return row is not None

    @_serialized_write
    def delete(self, hash: str) -> bool:
        """Delete all rows carrying this hash (one per source path)."""
        self._ensure_writable()
        with self._session() as session:
            rows = session.execute(select(_ToolSourceRow).where(_ToolSourceRow.hash == hash)).scalars().all()
            if not rows:
                return False
            for row in rows:
                session.delete(row)
            session.commit()
        return True

    def list_all(self) -> Iterator[str]:
        # Materialize so the session can close before the caller iterates.
        with self._session() as session:
            hashes = [h for (h,) in session.execute(select(_ToolSourceRow.hash)).all()]
        yield from hashes

    def get_by_tool_id(self, tool_id: str, version: str | None = None) -> list[StoredToolSource]:
        with self._session() as session:
            stmt = select(_ToolSourceRow).where(_ToolSourceRow.tool_id == tool_id)
            if version is not None:
                stmt = stmt.where(_ToolSourceRow.tool_version == version)
            rows = session.execute(stmt).scalars().all()
            return [self._row_to_stored(r) for r in rows]

    def get_by_source_path(self, source_path: str) -> StoredToolSource | None:
        with self._session() as session:
            row = (
                session.execute(select(_ToolSourceRow).where(_ToolSourceRow.source_path == source_path).limit(1))
                .scalars()
                .first()
            )
            return self._row_to_stored(row) if row is not None else None

    def list_source_paths(self) -> set[str]:
        with self._session() as session:
            return {
                path
                for (path,) in session.execute(
                    select(_ToolSourceRow.source_path).where(_ToolSourceRow.source_path.is_not(None))
                ).all()
            }

    def count(self) -> int:
        with self._session() as session:
            return session.query(_ToolSourceRow).count()

    def get_stats(self) -> dict[str, Any]:
        return {
            "count": self.count(),
            "backend": "sqlalchemy",
            "url": str(self._engine.url),
            "read_only": self.read_only,
        }

    # --- ToolSourceStore: index ops -------------------------------------

    @_serialized_write
    def store_index(self, index: ToolIndex) -> None:
        self._ensure_writable()
        payload = {**index_stamp(), "index": index.model_dump(mode="json")}
        compressed = gzip.compress(json.dumps(payload).encode("utf-8"))
        with self._session() as session:
            # Singleton row, updated in place.
            row = session.execute(select(_ToolIndexRow).order_by(_ToolIndexRow.id)).scalar_one_or_none()
            if row is None:
                row = _ToolIndexRow(data=compressed, built_at=index.built_at)
                session.add(row)
            else:
                row.data = compressed
                row.built_at = index.built_at
            session.commit()
        self._cached_index = index

    def load_index(self) -> ToolIndex | None:
        if self._cached_index is not None:
            return self._cached_index
        signature = self._database_signature()
        with self._session() as session:
            row = session.execute(select(_ToolIndexRow).order_by(_ToolIndexRow.id.desc())).scalar_one_or_none()
        if row is None or not row.data:
            return None
        try:
            payload = json.loads(gzip.decompress(row.data).decode("utf-8"))
            if errors := index_stamp_errors(payload):
                # Written by a Galaxy whose index this one would misread, or
                # without data this one relies on: discard rather than load
                # stale/defaulted fields — the populator rebuilds from source.
                log.info("Persisted tool index in %s is not readable (%s); discarding", self.url, "; ".join(errors))
                return None
            self._cached_index = ToolIndex.model_validate(payload["index"])
            self._cached_index_signature = signature
            return self._cached_index
        except Exception as e:
            log.error(f"Failed to decode tool index from store {self.url}: {e}")
            return None

    def update_index_entry(self, entry: ToolIndexEntry) -> None:
        self.update_index_entries([entry])

    @_serialized_write
    def update_index_entries(self, entries: list[ToolIndexEntry]) -> None:
        self._ensure_writable()
        index = self.load_index() or ToolIndex()
        # add_entry keeps every index projection in step. Entry writes are runtime
        # additions (a shed install, a self-heal), so a new placement goes
        # to the head of its section like the eager runtime insert does, and
        # the written entry replaces whatever its id/version slot held.
        for entry in entries:
            index.add_entry(entry, new_placements_first=True, supersede=True)
        self.store_index(index)

    def invalidate_index_cache(self) -> None:
        """Drop the cached index so the next ``load_index`` re-reads it.

        A read-only SQLite store keeps its cached index while its database
        file is unchanged: re-reading a large published index costs seconds
        and hundreds of MiB per process. When the file was republished, the
        engine is disposed too, because connections opened before the publish
        keep reading the old file on CVMFS. Read-only stores on other
        backends are always re-read.
        """
        if self.read_only:
            signature = self._database_signature()
            if signature is not None and signature == self._cached_index_signature:
                return
            self._engine.dispose()
        self._cached_index = None

    def populate_lease(self) -> PopulateLease | None:
        if self.read_only:
            return None
        return _SqlAlchemyPopulateLease(self)

    def dispose(self) -> None:
        self._engine.dispose()
        self._cached_index = None

    def close(self) -> None:
        self.dispose()

    @property
    def has_freshness_probe(self) -> bool:
        return self._freshness_probe is not None

    def compute_freshness_token(self) -> str | None:
        if self._freshness_probe is None:
            return None
        try:
            return self._freshness_probe()
        except Exception as e:
            log.error("Freshness probe for tool source store %s failed: %s", self.url, e)
            return None

    def index_is_fresh(self) -> bool | None:
        if self.read_only:
            # Trust by construction: a read-only store is published together
            # with the tools it indexes (the CVMFS model), so a schema-valid
            # index is authoritative — ``load_index`` already discards an
            # index of another revision or without a required capability. Comparing a stamped repository revision
            # instead would be unsound: the publisher populates *inside* the
            # publish transaction at revision N, clients then see N+1, so
            # the stamp could never match. The probe, if configured, serves
            # the watcher's change detection only.
            try:
                return self.load_index() is not None
            except Exception as e:
                # e.g. the sqlite exists but was never populated (no
                # tables) — same verdict as "no index": not loadable.
                log.error("Loading index from read-only store %s failed: %s", self.url, e)
                return False
        if self._freshness_probe is None:
            return None
        current = self.compute_freshness_token()
        if current is None:
            # Probe configured but unreadable — never report fresh.
            return False
        index = self.load_index()
        if index is None or index.freshness_token is None:
            return False
        return index.freshness_token == current

    # --- internals ------------------------------------------------------

    def _row_to_stored(self, row: _ToolSourceRow) -> StoredToolSource:
        metadata = json.loads(row.extra_metadata) if row.extra_metadata else {}
        return StoredToolSource(
            hash=row.hash,
            tool_source_class=row.tool_source_class,
            raw_source=row.raw_source,
            tool_id=row.tool_id,
            tool_version=row.tool_version,
            tool_dir=row.tool_dir,
            source_path=row.source_path,
            stored_at=row.stored_at,
            metadata=metadata,
        )
