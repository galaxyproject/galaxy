"""Server-Sent Events (SSE) connection manager for real-time notifications.

Manages per-worker in-memory mapping of user IDs to asyncio.Queue instances,
enabling push of events from any thread (e.g. Kombu control queue worker)
to async SSE endpoint handlers running in the uvicorn event loop.
"""

import asyncio
import logging
import threading
from collections import defaultdict
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
)
from dataclasses import dataclass
from datetime import datetime

from cachetools import LRUCache

from galaxy.util import now
from galaxy.web.statsd_client import VanillaGalaxyStatsdClient

log = logging.getLogger(__name__)


def make_event_id() -> str:
    """Return an SSE ``id`` string for Last-Event-ID replay.

    Uses ``galaxy.util.now`` so the timestamp format matches the rest of
    Galaxy's database-backed timestamps (timezone-naive UTC). Kept in one place
    so producers and the parse path cannot drift.
    """
    return now().isoformat()


def parse_event_id(event_id: str) -> datetime | None:
    """Inverse of :func:`make_event_id`. Returns ``None`` if unparseable."""
    try:
        return datetime.fromisoformat(event_id)
    except (ValueError, TypeError):
        return None


#: Async callable returning True when the client has disconnected. The SSE
#: stream loop polls this each iteration so managers don't depend on starlette.
IsDisconnected = Callable[[], Awaitable[bool]]

#: Queued by :meth:`SSEConnectionManager.begin_shutdown` to wake a stream waiting
#: on an empty queue. Never sent to a client.
_SHUTDOWN_WAKEUP = object()


@dataclass
class SSEEvent:
    """An event to be sent to an SSE client."""

    event: str  # e.g. "notification_update", "broadcast_update", "notification_status"
    data: str  # JSON payload
    id: str | None = None  # ISO timestamp, used by EventSource as Last-Event-ID on reconnect

    def to_wire(self) -> str:
        """Serialize this event to the SSE wire format (``event:…\\ndata:…\\n[id:…\\n]\\n``)."""
        frame = f"event: {self.event}\ndata: {self.data}\n"
        if self.id:
            frame += f"id: {self.id}\n"
        return frame + "\n"


class LatestStates:
    """The newest state each worker has pushed per entity, so a late update never takes it back.

    Each Galaxy process sends the events of its own commits after committing, so the control queue
    can deliver them out of commit order: the ``cancelled`` event of a workflow handler can arrive
    before the ``cancelling`` event of the web request that cancelled the invocation. Updates are
    ordered by the entity's ``update_time`` in the committing transaction, set by the committing
    process; like history polling, this relies on Galaxy hosts' clocks agreeing. An update older than one
    already pushed still wakes its recipients, since its other changes (steps, messages) may be new
    to them, but carries the newer state.
    """

    def __init__(self, maxsize: int = 10000) -> None:
        # Bounded: an entity evicted after ``maxsize`` others changed is no longer protected.
        self._latest: LRUCache[int, tuple[datetime, str]] = LRUCache(maxsize=maxsize)
        self._lock = threading.Lock()

    def resolve(self, entity_id: int, update_time: str | None, state: str) -> str:
        """Return the state to push for an update of ``entity_id`` made at ``update_time``."""
        if update_time is None:
            return state
        changed = datetime.fromisoformat(update_time)
        with self._lock:
            latest = self._latest.get(entity_id)
            if latest is not None and latest[0] > changed:
                return latest[1]
            self._latest[entity_id] = (changed, state)
            return state


class SSEConnectionManager:
    """Per-worker manager for SSE connections.

    Maps user_ids to sets of asyncio.Queue instances. Each SSE connection
    gets its own queue. The manager is thread-safe for push operations
    via ``loop.call_soon_threadsafe``.

    Lifecycle:
    - Instantiated once per Galaxy worker process (on app object).
    - ``connect()`` is called from the SSE async endpoint (event loop thread).
    - ``disconnect()`` is called from the SSE endpoint's ``finally`` block.
    - ``push_to_user()`` / ``push_broadcast()`` are called from ANY thread
      (typically the Kombu daemon thread via control task handlers).
    - ``begin_shutdown()`` is called from the event loop when the worker starts
      draining, and ends every stream.
    """

    def __init__(self, statsd_client: VanillaGalaxyStatsdClient | None = None) -> None:
        self._connections: dict[int, set[asyncio.Queue]] = defaultdict(set)
        self._session_connections: dict[int, set[asyncio.Queue]] = defaultdict(set)
        self._broadcast_connections: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._statsd_client = statsd_client
        # Viewer subscriptions for non-owned histories. Each worker keeps its
        # own copy; the producer fans out subscribe/unsubscribe via Kombu so
        # every webapp process learns about it. Maps encoded history_id (str)
        # to the set of user_ids / session_ids that have asked for events.
        self._history_viewers_user: dict[str, set[int]] = defaultdict(set)
        self._history_viewers_session: dict[str, set[int]] = defaultdict(set)
        # The newest invocation states this worker pushed; see ``LatestStates``.
        self.invocation_states = LatestStates()
        self._shutting_down = False

    def _ensure_loop(self) -> None:
        """Capture the running asyncio event loop. Must be called from async context."""
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.get_running_loop()

    # -- Called from ASYNC context (uvicorn event loop thread) --

    def connect(self, user_id: int | None, galaxy_session_id: int | None = None) -> asyncio.Queue:
        """Register a new SSE connection. Returns a queue to await events from.

        Called from the SSE endpoint handler (async context). A ``ready`` event is
        enqueued immediately so that clients (and tests) can synchronize on the
        server-side subscription rather than the underlying socket open event.

        ``galaxy_session_id`` is the dispatch key for events that target a
        specific browser session (e.g. history updates for anonymous users,
        whose ``user_id`` is ``None``).
        """
        self._ensure_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        if user_id is not None:
            self._connections[user_id].add(queue)
        if galaxy_session_id is not None:
            self._session_connections[galaxy_session_id].add(queue)
        self._broadcast_connections.add(queue)
        queue.put_nowait(SSEEvent(event="ready", data=""))
        log.debug(
            "SSE connection opened for user_id=%s session_id=%s (total=%d)",
            user_id,
            galaxy_session_id,
            len(self._broadcast_connections),
        )
        return queue

    def disconnect(
        self,
        user_id: int | None,
        queue: asyncio.Queue,
        galaxy_session_id: int | None = None,
    ) -> None:
        """Unregister an SSE connection.

        Called from the SSE endpoint's ``finally`` block (async context).
        """
        if user_id is not None:
            self._connections[user_id].discard(queue)
            if not self._connections[user_id]:
                del self._connections[user_id]
                # Last connection for this user on this worker — drop their
                # viewer subscriptions so the maps don't grow unbounded over
                # long-lived processes. The client re-asserts subscriptions
                # on every ``onopen`` so the next reconnect restores them.
                self._purge_user_viewer_subscriptions(user_id)
        if galaxy_session_id is not None:
            self._session_connections[galaxy_session_id].discard(queue)
            if not self._session_connections[galaxy_session_id]:
                del self._session_connections[galaxy_session_id]
                self._purge_session_viewer_subscriptions(galaxy_session_id)
        self._broadcast_connections.discard(queue)
        log.debug(
            "SSE connection closed for user_id=%s session_id=%s (total=%d)",
            user_id,
            galaxy_session_id,
            len(self._broadcast_connections),
        )

    def begin_shutdown(self) -> None:
        """End every open stream, and any opened from now on, straight away.

        Called on the event loop when the web worker starts a graceful shutdown.
        A stream never finishes by itself, so without this each one holds the
        drain open until its deadline and is then cancelled. The browser's
        ``EventSource`` reconnects on its own, to another worker since this one
        has stopped accepting connections.
        """
        self._shutting_down = True
        log.info("Ending %d SSE stream(s) for worker shutdown", len(self._broadcast_connections))
        for queue in list(self._broadcast_connections):
            try:
                queue.put_nowait(_SHUTDOWN_WAKEUP)
            except asyncio.QueueFull:
                # A stream is only blocked in ``get()`` on an empty queue; this one
                # checks the flag before it next reads.
                pass

    # -- Called from ANY thread (Kombu thread or async) --

    def push_to_user(self, user_id: int, event: SSEEvent) -> None:
        """Thread-safe. Push an event to all SSE connections for a specific user."""
        for queue in list(self._connections.get(user_id, [])):
            self._safe_put(queue, event)

    def push_to_session(self, galaxy_session_id: int, event: SSEEvent) -> None:
        """Thread-safe. Push an event to all SSE connections for a specific galaxy_session.

        Used to route per-browser events (e.g. history updates for anonymous
        histories) when there is no registered ``user_id`` to key on.
        """
        for queue in list(self._session_connections.get(galaxy_session_id, [])):
            self._safe_put(queue, event)

    def push_broadcast(self, event: SSEEvent) -> None:
        """Thread-safe. Push an event to ALL connected SSE clients."""
        for queue in list(self._broadcast_connections):
            self._safe_put(queue, event)

    def push_to_history_viewers(self, history_id: str, event: SSEEvent, exclude_user_ids: Collection[int] = ()) -> None:
        """Thread-safe. Push an event to every user/session that has subscribed
        to ``history_id`` as a viewer (i.e. is watching a history they don't
        own). Owner routing remains a separate path so the common "user changes
        their own history" case never depends on a subscribe round trip;
        ``exclude_user_ids`` skips users who already got the event that way.
        """
        for user_id in list(self._history_viewers_user.get(history_id, ())):
            if user_id in exclude_user_ids:
                continue
            self.push_to_user(user_id, event)
        for session_id in list(self._history_viewers_session.get(history_id, ())):
            self.push_to_session(session_id, event)

    # -- Viewer subscription bookkeeping --
    # These mutate per-worker state and are called from the Kombu task thread
    # via the ``subscribe_history_viewer`` / ``unsubscribe_history_viewer``
    # control tasks. They are not thread-safe with each other (defaultdict
    # mutations are not atomic), but Kombu drains the control queue serially
    # so concurrent calls into a single manager don't happen in practice.

    def subscribe_user_viewer(self, user_id: int, history_id: str) -> None:
        self._history_viewers_user[history_id].add(user_id)

    def unsubscribe_user_viewer(self, user_id: int, history_id: str) -> None:
        viewers = self._history_viewers_user.get(history_id)
        if viewers is None:
            return
        viewers.discard(user_id)
        if not viewers:
            del self._history_viewers_user[history_id]

    def subscribe_session_viewer(self, session_id: int, history_id: str) -> None:
        self._history_viewers_session[history_id].add(session_id)

    def unsubscribe_session_viewer(self, session_id: int, history_id: str) -> None:
        viewers = self._history_viewers_session.get(history_id)
        if viewers is None:
            return
        viewers.discard(session_id)
        if not viewers:
            del self._history_viewers_session[history_id]

    def _purge_user_viewer_subscriptions(self, user_id: int) -> None:
        """Drop every viewer subscription this user holds on this worker.

        Called after their last connection on this worker closes. The map of
        ``history_id → user_ids`` is small enough that a full scan is fine —
        the inverse index isn't worth maintaining at this scale.
        """
        for history_id in list(self._history_viewers_user.keys()):
            self.unsubscribe_user_viewer(user_id, history_id)

    def _purge_session_viewer_subscriptions(self, session_id: int) -> None:
        for history_id in list(self._history_viewers_session.keys()):
            self.unsubscribe_session_viewer(session_id, history_id)

    def _safe_put(self, queue: asyncio.Queue, event: SSEEvent) -> None:
        """Cross the thread boundary safely using ``call_soon_threadsafe``."""
        if self._loop is None or self._loop.is_closed():
            return
        try:
            self._loop.call_soon_threadsafe(self._do_put, queue, event)
        except RuntimeError:
            # Event loop is closed or shutting down
            pass

    def _do_put(self, queue: asyncio.Queue, event: SSEEvent) -> None:
        """Runs ON the event loop thread. Safe to touch asyncio.Queue here."""
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            log.warning("SSE queue full, dropping event: %s", event.event)
            if self._statsd_client is not None:
                self._statsd_client.incr("galaxy.sse.connections.dropped")

    @property
    def connected_user_ids(self) -> set[int]:
        return set(self._connections.keys())

    @property
    def total_connections(self) -> int:
        return len(self._broadcast_connections)

    @property
    def total_broadcast_connections(self) -> int:
        """Number of all active SSE connections (includes anonymous).

        Every connection is added to ``_broadcast_connections``; this is the
        most accurate "SSE clients currently connected" gauge.
        """
        return len(self._broadcast_connections)

    @property
    def total_per_user_connections(self) -> int:
        """Number of active SSE connections bound to a specific user_id."""
        return sum(len(queues) for queues in self._connections.values())

    def emit_connection_gauges(self, server_name: str) -> None:
        """Publish this worker's SSE connection counts as statsd gauges.

        No-ops when statsd isn't configured. The counts are per-process — only
        the worker holding a connection knows about it — so this must be called
        from the web worker that owns the manager, and each worker tags its
        sample with ``server_name`` so the per-worker series don't collide
        (statsd gauges are last-write-wins per metric+tag set). Sum across
        workers for a cluster total.
        """
        if self._statsd_client is None:
            return
        self._statsd_client.gauge(
            "galaxy.sse.connections.active",
            self.total_broadcast_connections,
            tags={"kind": "broadcast", "server_name": server_name},
        )
        self._statsd_client.gauge(
            "galaxy.sse.connections.active",
            self.total_per_user_connections,
            tags={"kind": "per_user", "server_name": server_name},
        )

    # -- High-level streaming helper --

    async def stream(
        self,
        is_disconnected: IsDisconnected,
        user_id: int | None,
        catch_up: SSEEvent | None = None,
        keepalive: float = 30.0,
        galaxy_session_id: int | None = None,
    ) -> AsyncIterator[str]:
        """Yield SSE-framed strings for one connected client.

        Handles ``connect``, optional catch-up event priming, the main event
        loop with a keepalive comment on timeout, disconnect detection, and
        ``disconnect`` in ``finally``. The ``is_disconnected`` callable is
        what the service passes in (typically ``request.is_disconnected`` from
        starlette) so the manager stays framework-agnostic.

        The request-scoped DB connection is released before this loop runs by
        :class:`galaxy.webapps.base.api.GalaxyStreamingResponse`, which wraps
        this generator — see that class for why long-lived streams must not
        pin a pooled connection.
        """
        if self._shutting_down:
            return
        queue = self.connect(user_id, galaxy_session_id)
        if catch_up is not None:
            await queue.put(catch_up)
        try:
            while not self._shutting_down:
                if await is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=keepalive)
                    if event is _SHUTDOWN_WAKEUP:
                        break
                    yield event.to_wire()
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            self.disconnect(user_id, queue, galaxy_session_id)


class SSEConnectionGaugeEmitter(threading.Thread):
    """Periodically publish a web worker's SSE connection-count gauges.

    Runs as a daemon thread inside each web worker — the only process that
    knows how many SSE connections it holds. Sampling these counts from the
    Celery beat task instead would always report zero, since that process has
    no live connections. Reads are plain ``len()`` over the manager's
    in-memory sets; a transient race with connect/disconnect is acceptable for
    a monitoring gauge.
    """

    def __init__(self, manager: SSEConnectionManager, server_name: str, interval: int = 15) -> None:
        super().__init__(name=f"sse_connection_gauge.{server_name}", daemon=True)
        self._manager = manager
        self._server_name = server_name
        self._interval = interval
        self._exit = threading.Event()

    def run(self) -> None:
        while not self._exit.is_set():
            try:
                self._manager.emit_connection_gauges(self._server_name)
            except Exception:
                log.warning("Failed to emit SSE connection gauges", exc_info=True)
            self._exit.wait(self._interval)

    def shutdown(self) -> None:
        self._exit.set()
