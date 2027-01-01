import logging
import os
import shutil
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
)
from contextlib import (
    AbstractContextManager,
    contextmanager,
)
from datetime import datetime
from typing import Any
from uuid import uuid4

from galaxy.exceptions import (
    ObjectInvalid,
    ObjectNotFound,
)
from galaxy.objectstore import (
    ConcreteObjectStore,
    DataStream,
    DiskPath,
)
from galaxy.util import (
    directory_hash_id,
    unlink,
)
from galaxy.util.path import safe_relpath
from ._util import fix_permissions
from .caching import (
    CacheShardManager,
    CacheTarget,
    InProcessCacheMonitor,
    ObjectId,
)

log = logging.getLogger(__name__)

# Size of the chunks pulled from the backing store when tee-streaming an object to a client.
STREAM_CHUNK_SIZE = 1024 * 1024


class RemoteDataStream(AbstractContextManager[Iterator[bytes]]):
    """Pair an open read of a remote object with the call that releases it.

    Backends hand back the SDK's own close rather than leaving it to the chunk iterator, because
    closing the iterator is not the same thing: botocore's ``iter_chunks`` is a plain generator over
    ``StreamingBody.read``, so closing it ends the loop but leaves the HTTP response open and its
    connection out of the pool. Abandoning a read part way is the normal case on this path, not the
    rare one -- it exists for large downloads, which are the ones clients cancel.
    """

    def __init__(self, chunks: Iterator[bytes], close: Callable[[], None]) -> None:
        self.chunks = chunks
        self._close = close
        self._closed = False

    def __enter__(self) -> Iterator[bytes]:
        if self._closed:
            raise RuntimeError("Cannot consume a closed remote data stream")
        return self.chunks

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def close(self) -> None:
        """Release the read even if its chunks were never consumed."""
        if not self._closed:
            self._closed = True
            self._close()


def _checked_size(chunks: Iterable[bytes], expected_size: int, cache_path: str) -> Iterator[bytes]:
    """Yield ``chunks``, raising once they end unless they came to ``expected_size`` bytes.

    A stream that ends early without an error would otherwise pass for the whole object.
    """
    streamed_size = 0
    for chunk in chunks:
        streamed_size += len(chunk)
        yield chunk
    if streamed_size != expected_size:
        raise OSError(
            f"Streaming '{cache_path}' from the object store returned {streamed_size} bytes, expected {expected_size}"
        )


class _ClosingIterator(Iterator[bytes]):
    """An iterator whose owner can release resources before the first ``next`` call."""

    def __init__(self, iterator: Generator[bytes, None, None], close: Callable[[], None]) -> None:
        self.iterator = iterator
        self._close = close
        self._closed = False

    def __next__(self) -> bytes:
        if self._closed:
            raise StopIteration
        try:
            return next(self.iterator)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                # Unwinds the tee: whatever the generator was part way through -- a temp file, the
                # ``with`` around the remote read -- gets its cleanup run.
                self.iterator.close()
            finally:
                self._close()


class CachingConcreteObjectStore(ConcreteObjectStore):
    extra_dirs: dict[str, str]
    config: Any
    cache_updated_data: bool
    enable_cache_monitor: bool
    cache_monitor: InProcessCacheMonitor | None = None
    cache_monitor_interval: int
    _cache_shards: CacheShardManager

    def _ensure_staging_path_writable(self):
        for path in self._cache_shards.paths:
            if not os.path.exists(path):
                os.makedirs(path, exist_ok=True)
                if not os.path.exists(path):
                    raise Exception(f"Caching object store created with path '{path}' that does not exist")
            if not os.access(path, os.R_OK):
                raise Exception(f"Caching object store created with path '{path}' that does not readable")
            if not os.access(path, os.W_OK):
                raise Exception(f"Caching object store created with path '{path}' that does not writable")

    def _construct_path(
        self,
        obj,
        base_dir=None,
        dir_only=None,
        extra_dir=None,
        extra_dir_at_root=False,
        alt_name=None,
        obj_dir: bool = False,
        in_cache: bool = False,
        **_kwargs,
    ) -> str:
        # extra_dir should never be constructed from provided data but just
        # make sure there are no shenannigans afoot
        if extra_dir and extra_dir != os.path.normpath(extra_dir):
            log.warning("extra_dir is not normalized: %s", extra_dir)
            raise ObjectInvalid("The requested object is invalid")
        # ensure that any parent directory references in alt_name would not
        # result in a path not contained in the directory path constructed here
        if alt_name:
            if not safe_relpath(alt_name):
                log.warning("alt_name would locate path outside dir: %s", alt_name)
                raise ObjectInvalid("The requested object is invalid")
            # alt_name can contain parent directory references, but S3 will not
            # follow them, so if they are valid we normalize them out
            alt_name = os.path.normpath(alt_name)

        object_id = self._get_object_id(obj)
        rel_path = os.path.join(*directory_hash_id(object_id))

        if extra_dir is not None:
            if extra_dir_at_root:
                rel_path = os.path.join(extra_dir, rel_path)
            else:
                rel_path = os.path.join(rel_path, extra_dir)

        # for JOB_WORK directory
        if obj_dir:
            rel_path = os.path.join(rel_path, str(object_id))
        if base_dir:
            base = self.extra_dirs.get(base_dir)
            assert base
            return os.path.join(base, rel_path)

        # This is how the remote file stores represent folders
        rel_path = f"{rel_path}/"

        if not dir_only:
            rel_path = os.path.join(rel_path, alt_name if alt_name else f"dataset_{object_id}.dat")

        if in_cache:
            return self._cache_shards.get_cache_path(object_id, rel_path)

        return rel_path

    def _get_cache_path(self, rel_path: str, object_id: ObjectId) -> str:
        return self._cache_shards.get_cache_path(object_id, rel_path)

    def _in_cache(self, cache_path: str) -> bool:
        """Check if the given dataset is in the local cache and return True if so."""
        return os.path.exists(cache_path)

    def _pull_into_cache(self, rel_path, *, object_id: ObjectId, **kwargs) -> bool:
        # Ensure the cache directory structure exists (e.g., dataset_#_files/)
        rel_path_dir = os.path.dirname(rel_path)
        cache_dir = self._get_cache_path(rel_path_dir, object_id)
        if not os.path.exists(cache_dir):
            os.makedirs(cache_dir, exist_ok=True)
        # Now pull in the file
        cache_path = self._get_cache_path(rel_path, object_id)
        cache_target = self._cache_shards.get_cache_target(object_id)
        file_ok = self._download(rel_path, cache_path=cache_path, cache_target=cache_target)
        if file_ok:
            fix_permissions(self.config, cache_dir)
        return file_ok

    def _get_data(self, obj, start=0, count=-1, **kwargs):
        rel_path = self._construct_path(obj, **kwargs)
        object_id = self._get_object_id(obj)
        cache_path = self._get_cache_path(rel_path, object_id)
        # Check cache first and get file if not there
        if not self._in_cache(cache_path):
            self._pull_into_cache(rel_path, object_id=object_id, **kwargs)
        # Read the file content from cache
        data_file = open(cache_path)
        data_file.seek(start)
        content = data_file.read(count)
        data_file.close()
        return content

    def _get_data_stream(self, obj, write_cache: bool = True, **kwargs) -> DataStream | None:
        rel_path = self._construct_path(obj, **kwargs)
        object_id = self._get_object_id(obj)
        cache_path = self._get_cache_path(rel_path, object_id)
        if self._in_cache(cache_path):
            # Serve the cached copy instead: it supports range requests and X-Accel offload.
            return None
        try:
            remote_size = self._get_remote_size(rel_path)
            if remote_size < 0:
                # Backends report an unknown size as a negative number. Without it a stream cannot be
                # checked for truncation, so leave this download to the pull path.
                return None
            cache_target = self._cache_shards.get_cache_target(object_id)
            write_cache = write_cache and cache_target.fits_in_cache(remote_size)
            # Opening the remote read comes last: everything that can decide against streaming has
            # already decided, so no bail-out below leaves an open connection with no owner.
            stream = self._stream_remote(rel_path)
            if stream is None:
                return None
        except Exception:
            log.exception("Failed to open a remote stream for '%s', falling back to pulling into cache", rel_path)
            return None
        iterator = self._tee_to_cache(stream, cache_path, expected_size=remote_size, write_cache=write_cache)
        # The generator above does not enter ``stream`` until its first next() call. Give the
        # response an explicit close that owns the already-open remote read even if the client goes
        # away while response headers are being sent and the generator is never started.
        return _ClosingIterator(iterator, stream.close)

    def _get_data_head(self, obj, size: int, **kwargs) -> bytes:
        rel_path = self._construct_path(obj, **kwargs)
        try:
            head = self._read_remote_head(rel_path, size)
        except ObjectNotFound:
            # A failed push leaves the object only in the cache. An empty cached copy proves nothing:
            # it is created along with the object, before any data is written to it.
            cache_path = self._get_cache_path(rel_path, self._get_object_id(obj))
            if not (self._in_cache(cache_path) and os.path.getsize(cache_path) > 0):
                raise
            with open(cache_path, "rb") as f:
                return f.read(size)
        if head is not None:
            return head
        # This backend can't read part of the object: read the cached copy, which `_get_filename`
        # pulls again when it is missing or empty.
        with open(self._get_filename(obj, **kwargs), "rb") as f:
            return f.read(size)

    def _read_remote_head(self, rel_path: str, size: int) -> bytes | None:
        """Read the first `size` bytes of the remote object, or None if this backend cannot read part of it.

        Streams the object and stops reading once it has enough bytes; backends able to ask for a byte
        range read only those.
        """
        stream = self._stream_remote(rel_path)
        if stream is None:
            return None
        head = bytearray()
        with stream as chunks:
            for chunk in chunks:
                head.extend(chunk[: size - len(head)])
                if len(head) >= size:
                    break
        return bytes(head)

    def _stream_remote(self, rel_path: str) -> RemoteDataStream | None:
        """Open a read of the remote object, or None if this backend cannot stream it.

        The context manager owns the read: leaving it releases the connection whether the client took
        every byte, hung up part way, or the stream errored: build one from a chunk iterator and the
        SDK call that releases it.
        """
        return None

    def _tee_to_cache(
        self,
        stream: RemoteDataStream,
        cache_path: str,
        *,
        expected_size: int,
        write_cache: bool,
    ) -> Generator[bytes, None, None]:
        """Yield the remote object's bytes, writing them into the cache on the way past.

        The cache copy is published atomically once the whole object has been streamed, so a client
        that disconnects (or a stream that errors) never leaves a truncated file behind to be served
        as if it were complete -- and a stream that ends early is rejected rather than cached, since
        a short read that raised nothing would otherwise poison the cache. Objects that do not fit
        in the cache are streamed straight through.
        """
        with stream as chunks:
            checked_chunks = _checked_size(chunks, expected_size, cache_path)
            if not write_cache:
                yield from checked_chunks
                return
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with self._atomic_download(cache_path) as tmp_path:
                with open(tmp_path, "wb") as tmp_file:
                    for chunk in checked_chunks:
                        tmp_file.write(chunk)
                        yield chunk
            fix_permissions(self.config, os.path.dirname(cache_path))

    def _exists(self, obj, **kwargs) -> bool:
        in_cache = exists_remotely = False
        rel_path = self._construct_path(obj, **kwargs)
        object_id = self._get_object_id(obj)
        cache_path = self._get_cache_path(rel_path, object_id)
        dir_only = kwargs.get("dir_only", False)
        base_dir = kwargs.get("base_dir", None)

        # check job work directory stuff early to skip API hits.
        if dir_only and base_dir:
            if not os.path.exists(rel_path):
                os.makedirs(rel_path, exist_ok=True)
            return True

        in_cache = self._in_cache(cache_path)
        exists_remotely = self._exists_remotely(rel_path)
        if dir_only:
            if in_cache or exists_remotely:
                return True
            else:
                return False

        # TODO: Sync should probably not be done here. Add this to an async upload stack?
        if in_cache and not exists_remotely:
            self._push_to_storage(rel_path, cache_path=cache_path)
            return True
        elif exists_remotely:
            return True
        else:
            return False

    def _create(self, obj, **kwargs):
        if not self._exists(obj, **kwargs):
            # Pull out locally used fields
            extra_dir = kwargs.get("extra_dir", None)
            extra_dir_at_root = kwargs.get("extra_dir_at_root", False)
            dir_only = kwargs.get("dir_only", False)
            alt_name = kwargs.get("alt_name", None)

            object_id = self._get_object_id(obj)

            # Construct hashed path
            rel_path = os.path.join(*directory_hash_id(object_id))

            # Optionally append extra_dir
            if extra_dir is not None:
                if extra_dir_at_root:
                    rel_path = os.path.join(extra_dir, rel_path)
                else:
                    rel_path = os.path.join(rel_path, extra_dir)

            # Create given directory in cache
            cache_dir = self._get_cache_path(rel_path, object_id)
            if not os.path.exists(cache_dir):
                os.makedirs(cache_dir, exist_ok=True)

            # If instructed, create the dataset in cache & in S3
            if not dir_only:
                rel_path = os.path.join(rel_path, alt_name if alt_name else f"dataset_{object_id}.dat")
                cache_path = self._get_cache_path(rel_path, object_id)
                open(cache_path, "w").close()
                self._push_to_storage(rel_path, from_string="", cache_path=cache_path)
        return self

    def _caching_allowed(self, rel_path: str, *, cache_target: CacheTarget, remote_size: int | None = None) -> bool:
        if remote_size is None:
            remote_size = self._get_remote_size(rel_path)
        if not cache_target.fits_in_cache(remote_size):
            log.critical(
                "File %s is larger (%s bytes) than the configured cache allows (%s). Cannot download.",
                rel_path,
                remote_size,
                cache_target.log_description,
            )
            return False
        return True

    def _push_to_storage(self, rel_path, source_file=None, from_string=None, *, cache_path: str):
        source_file = source_file or cache_path
        if from_string is None and not os.path.exists(source_file):
            log.error(
                "Tried updating remote path '%s' from source file '%s', but source file does not exist.",
                rel_path,
                source_file,
            )
            return False

        if from_string is None and os.path.getsize(source_file) == 0:
            log.debug(
                "Wanted to push file '%s' to remote path '%s' but its size is 0; skipping.", source_file, rel_path
            )
            return True

        if from_string is not None:
            return self._push_string_to_path(rel_path, from_string)
        else:
            start_time = datetime.now()
            log.debug(
                "Pushing cache file '%s' of size %s bytes to '%s'",
                source_file,
                os.path.getsize(source_file),
                rel_path,
            )
            success = self._push_file_to_path(rel_path, source_file)
            end_time = datetime.now()
            log.debug(
                "Pushed cache file '%s' to blob '%s' (%s bytes transferred in %s sec)",
                source_file,
                rel_path,
                os.path.getsize(source_file),
                end_time - start_time,
            )
            return success

    def _empty(self, obj, **kwargs) -> bool:
        if self._exists(obj, **kwargs):
            return self._size(obj, **kwargs) == 0
        else:
            raise ObjectNotFound(f"objectstore.empty, object does not exist: {obj}, kwargs: {kwargs}")

    def _get_size_in_cache(self, cache_path: str):
        return os.path.getsize(cache_path)

    def _size(self, obj, **kwargs) -> int:
        rel_path = self._construct_path(obj, **kwargs)
        object_id = self._get_object_id(obj)
        cache_path = self._get_cache_path(rel_path, object_id)
        if self._in_cache(cache_path):
            try:
                return self._get_size_in_cache(cache_path)
            except OSError as ex:
                log.info("Could not get size of file '%s' in local cache, will try Azure. Error: %s", rel_path, ex)
        elif self._exists_remotely(rel_path):
            return self._get_remote_size(rel_path)
        log.warning("Did not find dataset '%s', returning 0 for size", rel_path)
        return 0

    def _get_filename(self, obj, sync_cache: bool = True, **kwargs) -> str:
        base_dir = kwargs.get("base_dir", None)
        dir_only = kwargs.get("dir_only", False)
        obj_dir = kwargs.get("obj_dir", False)

        rel_path = self._construct_path(obj, **kwargs)
        object_id = self._get_object_id(obj)

        # for JOB_WORK directory
        if base_dir and dir_only and obj_dir:
            return os.path.abspath(rel_path)

        cache_path = self._get_cache_path(rel_path, object_id)
        if not sync_cache:
            return cache_path

        # Check if the file exists in the cache first, always pull if file size in cache is zero
        if not dir_only and self._in_cache(cache_path) and os.path.getsize(cache_path) > 0:
            return cache_path

        # For directories: trust cache if it has files. Individual file accesses
        # handle cache misses via _pull_into_cache, so a full re-download is only
        # needed when the directory is empty (e.g. after cache cleaning removed
        # all files but left the empty directory).
        if dir_only and os.path.isdir(cache_path) and any(files for _, _, files in os.walk(cache_path)):
            return cache_path

        # Check if the file exists in persistent storage and, if it does, pull it into cache
        if self._exists(obj, **kwargs):
            if dir_only:
                self._download_directory_into_cache(rel_path, cache_path)
                return cache_path
            else:
                if self._pull_into_cache(rel_path, object_id=object_id, **kwargs):
                    return cache_path
        raise ObjectNotFound(f"objectstore.get_filename, no cache_path: {obj}, kwargs: {kwargs}")

    def _download_directory_into_cache(self, rel_path, cache_path):
        # pithos & irods never did this prior to refactoring so I am assuming
        # there is just operations that fail with these object stores.
        # As part of the refactoring that resulted in this method
        # https://github.com/galaxyproject/galaxy/pull/18117 I wrote test
        # cases and I verified the other object stores that didn't implement
        # this had issues - I implemented this new functionality in the
        # Azure and Cloud object stores to fix those object stores. New
        # object stores should definitely override this.
        pass

    def _list_files(self, obj, extra_dir: str, **kwargs) -> list[str]:
        # Ends with "/", so a neighbouring directory sharing this one's name as a prefix is excluded.
        rel_path = self._construct_path(obj, dir_only=True, extra_dir=extra_dir)
        return sorted(
            key[len(rel_path) :]
            for key in self._list_remote_keys(rel_path)
            # A key ending with "/" marks a directory rather than holding a file.
            if key.startswith(rel_path) and not key.endswith("/")
        )

    def _list_remote_keys(self, rel_path: str) -> Iterable[str]:
        """Keys of the remote objects whose key starts with ``rel_path``."""
        raise NotImplementedError(f"{type(self).__name__} cannot list the files in a directory")

    def _delete(self, obj, entire_dir: bool = False, **kwargs) -> bool:
        rel_path = self._construct_path(obj, **kwargs)
        object_id = self._get_object_id(obj)
        cache_path = self._get_cache_path(rel_path, object_id)
        extra_dir = kwargs.get("extra_dir", None)
        base_dir = kwargs.get("base_dir", None)
        dir_only = kwargs.get("dir_only", False)
        obj_dir = kwargs.get("obj_dir", False)
        try:
            # Remove temporary data in JOB_WORK directory
            if base_dir and dir_only and obj_dir:
                shutil.rmtree(os.path.abspath(rel_path))
                return True

            # For the case of extra_files, because we don't have a reference to
            # individual files/keys we need to remove the entire directory structure
            # with all the files in it. This is easy for the local file system,
            # but requires iterating through each individual key in S3 and deleing it.
            if entire_dir and extra_dir:
                shutil.rmtree(cache_path, ignore_errors=True)
                return self._delete_remote_all(rel_path)
            else:
                # Delete from cache first
                unlink(cache_path, ignore_errors=True)
                # Delete from S3 as well
                if self._exists_remotely(rel_path):
                    return self._delete_existing_remote(rel_path)
        except OSError:
            log.exception("%s delete error", self._get_filename(obj, **kwargs))
        return False

    def _update_from_file(
        self, obj, file_name=None, create: bool = False, preserve_symlinks: bool = False, **kwargs
    ) -> None:
        if create:
            self._create(obj, **kwargs)

        # An update without create only writes to an object that already exists. _create() makes the object
        # when it is missing, so after it the object is known to exist, and _exists() would spend another
        # request to the remote store to confirm that.
        if create or self._exists(obj, **kwargs):
            rel_path = self._construct_path(obj, **kwargs)
            object_id = self._get_object_id(obj)
            cache_path = self._get_cache_path(rel_path, object_id)
            # Chose whether to use the dataset file itself or an alternate file
            if file_name:
                source_file = os.path.abspath(file_name)
                # Copy into cache
                try:
                    if source_file != cache_path and self.cache_updated_data:
                        # Callers may not have synced this object into the cache, so its directory may be missing.
                        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                        # FIXME? Should this be a `move`?
                        shutil.copy(source_file, cache_path)
                    fix_permissions(self.config, cache_path)
                except OSError:
                    log.exception("Trouble copying source file '%s' to cache '%s'", source_file, cache_path)
            else:
                source_file = cache_path

            self._push_to_storage(rel_path, source_file, cache_path=cache_path)

        else:
            raise ObjectNotFound(
                f"objectstore.update_from_file, object does not exist: {str(obj)}, kwargs: {str(kwargs)}"
            )

    @property
    def staging_path(self) -> str:
        """First shard's cache path. For shard-aware operations, use ``_cache_shards``."""
        return self._cache_shards.paths[0]

    def get_disk_paths(self) -> DiskPath:
        # Every cache shard is a real on-disk directory a job container needs mounted,
        # not just ``staging_path`` (which is only the first shard).
        return DiskPath(object_store_cache_paths=list(self._cache_shards.paths), extra_dirs=self.extra_dirs)

    @property
    def cache_size(self) -> float:
        """First shard's cache size. For shard-aware operations, use ``_cache_shards``."""
        return self._cache_shards.cache_targets[0].size

    @property
    def cache_target(self) -> CacheTarget:
        """First shard's cache target. For all targets, use ``cache_targets()``."""
        return self._cache_shards.cache_targets[0]

    def cache_targets(self) -> list[CacheTarget]:
        return self._cache_shards.cache_targets

    def _cache_config_to_dict(self) -> dict:
        """Serialize cache config for ``to_dict``. Preserves multi-shard config."""
        result = self._cache_shards.to_config_dict()
        result["cache_updated_data"] = self.cache_updated_data
        return result

    def _shutdown_cache_monitor(self) -> None:
        self.cache_monitor and self.cache_monitor.shutdown()

    def _start_cache_monitor_if_needed(self):
        if self.enable_cache_monitor:
            self.cache_monitor = InProcessCacheMonitor(self.cache_targets(), self.cache_monitor_interval)

    def _get_remote_size(self, rel_path: str) -> int:
        raise NotImplementedError()

    def _exists_remotely(self, rel_path: str) -> bool:
        raise NotImplementedError()

    @contextmanager
    def _atomic_download(self, cache_path: str, expected_size: int | None = None) -> Iterator[str]:
        """Download to a unique temp file, optionally validate its size, then publish atomically.

        Usage::

            with self._atomic_download(local_destination) as tmp_path:
                do_download(tmp_path)

        The temp file is unique per download because several downloads of the same object can be in
        flight at once -- two clients downloading an uncached object, or a pull racing a stream. A
        shared temp name lets one truncate what another is still writing and then publish the result
        as a complete object; with one temp file each they cannot interfere, and whichever finishes
        last publishes a complete copy.
        """
        tmp_path = f"{cache_path}.{uuid4().hex}.tmp"
        try:
            yield tmp_path
            downloaded_size = os.path.getsize(tmp_path)
            if expected_size is not None and expected_size >= 0 and downloaded_size != expected_size:
                raise OSError(
                    f"downloaded object size does not match remote size for {cache_path}: "
                    f"expected {expected_size}, got {downloaded_size}"
                )
            os.replace(tmp_path, cache_path)
        finally:
            unlink(tmp_path, ignore_errors=True)

    def _download(self, rel_path: str, *, cache_path: str, cache_target: CacheTarget) -> bool:
        raise NotImplementedError()

    # Do not need to override these if instead replacing _delete
    def _delete_existing_remote(self, rel_path) -> bool:
        raise NotImplementedError()

    def _delete_remote_all(self, rel_path) -> bool:
        raise NotImplementedError()

    # Do not need to override these if instead replacing _push_to_storage
    def _push_string_to_path(self, rel_path: str, from_string: str) -> bool:
        raise NotImplementedError()

    def _push_file_to_path(self, rel_path: str, target_file: str) -> bool:
        raise NotImplementedError()
