import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)

import pytest
import responses
from beaker.cache import CacheManager
from beaker.util import parse_cache_config_options
from requests.exceptions import (
    HTTPError,
    ReadTimeout,
    RequestException,
)

from galaxy.tool_util.deps.conda_util import CondaTarget
from galaxy.tool_util.deps.container_resolvers import ResolutionCache
from galaxy.tool_util.deps.container_resolvers.mulled import targets_to_mulled_name
from galaxy.tool_util.deps.mulled.util import (
    _namespace_may_have_repo_name,
    mulled_tags_for,
    NAMESPACE_HAS_REPO_NAME_KEY,
    QUAY_REPOSITORY_API_ENDPOINT,
    QUAY_REPOSITORY_RETRIES,
    quay_versions,
    QUAY_VERSIONS_CACHE_EXPIRY,
    TAG_CACHE_KEY,
)


def _resolution_cache(tmpdir, expire=None):
    resolution_cache = ResolutionCache()
    cache_opts = {
        "cache.type": "file",
        "cache.data_dir": str(tmpdir / "data"),
        "cache.lock_dir": str(tmpdir / "lock"),
    }
    if expire is not None:
        cache_opts["cache.expire"] = expire
    cm = CacheManager(**parse_cache_config_options(cache_opts)).get_cache("mulled_resolution")
    resolution_cache.mulled_resolution_cache = cm
    return resolution_cache


@pytest.fixture()
def resolution_cache(tmpdir):
    return _resolution_cache(tmpdir)


@pytest.fixture(autouse=True)
def no_quay_requests(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("resolution cache miss triggered a Quay request")

    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_repositories", fail)
    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_versions", fail)


def test_resolution_cache_namespace_missing(monkeypatch, resolution_cache):
    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_repositories", lambda *args, **kwargs: ["othertool"])
    assert not _namespace_may_have_repo_name("bioconda", "mytool3000", resolution_cache=resolution_cache)


def test_resolution_cache_namepace_has_repo_name(resolution_cache):
    resolution_cache.mulled_resolution_cache[NAMESPACE_HAS_REPO_NAME_KEY] = ["mytool3000"]
    assert _namespace_may_have_repo_name("bioconda", "mytool3000", resolution_cache=resolution_cache)


def test_resolution_cache_expires(tmpdir):
    resolution_cache = _resolution_cache(tmpdir, expire="1")
    resolution_cache.mulled_resolution_cache[NAMESPACE_HAS_REPO_NAME_KEY] = ["mytool3000"]
    assert NAMESPACE_HAS_REPO_NAME_KEY in resolution_cache.mulled_resolution_cache
    time.sleep(1.2)
    assert NAMESPACE_HAS_REPO_NAME_KEY not in resolution_cache.mulled_resolution_cache


def test_targets_to_mulled_name(resolution_cache):
    resolution_cache.mulled_resolution_cache[NAMESPACE_HAS_REPO_NAME_KEY] = ["mytool3000"]
    cache = resolution_cache.mulled_resolution_cache._get_cache(
        "mulled_tag_cache", {"expire": QUAY_VERSIONS_CACHE_EXPIRY}
    )
    cache[TAG_CACHE_KEY] = {"bioconda": {"mytool3000": ["1.0", "1.1"]}}
    tags = mulled_tags_for(namespace="bioconda", image="mytool3000", resolution_cache=resolution_cache)
    assert tags == ["1.1", "1.0"]


def test_targets_to_mulled_name_uses_persistent_cache(resolution_cache):
    cache_key = "ns[biocontainers]__single__bwa__@__0.7.17"
    resolution_cache.mulled_resolution_cache[cache_key] = "bwa:0.7.17--h7132678_9"

    name = targets_to_mulled_name(
        [CondaTarget("bwa", "0.7.17")],
        hash_func="v2",
        namespace="biocontainers",
        resolution_cache=resolution_cache,
    )

    assert name == "bwa:0.7.17--h7132678_9"


def test_mulled_tags_are_written_back_to_persistent_cache(resolution_cache, monkeypatch):
    resolution_cache.mulled_resolution_cache[NAMESPACE_HAS_REPO_NAME_KEY] = ["mytool3000"]
    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_versions", lambda *args, **kwargs: ["1.0"])
    assert mulled_tags_for("biocontainers", "mytool3000", resolution_cache=resolution_cache) == ["1.0"]

    fresh_request_cache = ResolutionCache()
    fresh_request_cache.mulled_resolution_cache = resolution_cache.mulled_resolution_cache
    monkeypatch.setattr(
        "galaxy.tool_util.deps.mulled.util.quay_versions",
        lambda *args, **kwargs: pytest.fail("cached tags should prevent a second Quay request"),
    )
    assert mulled_tags_for("biocontainers", "mytool3000", resolution_cache=fresh_request_cache) == ["1.0"]


def test_concurrent_lookups_list_namespace_once(resolution_cache, monkeypatch):
    listings = []
    thread_count = 8
    all_started = threading.Barrier(thread_count)

    def slow_listing(namespace):
        listings.append(namespace)
        time.sleep(0.3)
        return ["mytool3000"]

    def lookup(_):
        # Each job uses its own request cache on top of the shared persistent cache.
        request_cache = ResolutionCache()
        request_cache.mulled_resolution_cache = resolution_cache.mulled_resolution_cache
        all_started.wait(10)
        return _namespace_may_have_repo_name("biocontainers", "mytool3000", resolution_cache=request_cache)

    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_repositories", slow_listing)
    with ThreadPoolExecutor(thread_count) as executor:
        assert all(executor.map(lookup, range(thread_count)))
    assert listings == ["biocontainers"]


def test_expired_listing_used_while_another_thread_refreshes_it(tmpdir, monkeypatch):
    resolution_cache = _resolution_cache(tmpdir, expire="1")
    resolution_cache.mulled_resolution_cache[NAMESPACE_HAS_REPO_NAME_KEY] = ["oldtool"]
    time.sleep(1.2)
    refresh_started = threading.Event()
    finish_refresh = threading.Event()

    def blocked_listing(namespace):
        refresh_started.set()
        assert finish_refresh.wait(10)
        return ["newtool"]

    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_repositories", blocked_listing)
    with ThreadPoolExecutor(1) as executor:
        refresh = executor.submit(_namespace_may_have_repo_name, "biocontainers", "newtool", resolution_cache)
        try:
            assert refresh_started.wait(10)
            assert _namespace_may_have_repo_name("biocontainers", "oldtool", resolution_cache)
            assert not _namespace_may_have_repo_name("biocontainers", "newtool", resolution_cache)
        finally:
            finish_refresh.set()
        assert refresh.result()
    assert not _namespace_may_have_repo_name("biocontainers", "oldtool", resolution_cache)


@pytest.mark.parametrize("persistent", [True, False])
def test_tags_resolved_when_namespace_listing_fails(resolution_cache, monkeypatch, persistent):
    listings = []

    def failing_listing(namespace):
        listings.append(namespace)
        raise ReadTimeout("quay.io read timed out")

    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_repositories", failing_listing)
    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.quay_versions", lambda *args, **kwargs: ["1.0"])
    if not persistent:
        resolution_cache = ResolutionCache()
    for image in ("mytool3000", "othertool"):
        assert mulled_tags_for("biocontainers", image, resolution_cache=resolution_cache) == ["1.0"]
    assert listings == ["biocontainers"], "failed listing should not be repeated for every lookup"


@responses.activate
def test_missing_quay_repository_has_no_versions():
    responses.get(
        f"{QUAY_REPOSITORY_API_ENDPOINT}/biocontainers/missing",
        status=401,
        json={"error_message": "Requires authentication", "error_type": "invalid_token", "status": 401},
    )
    assert quay_versions("biocontainers", "missing") == []


@responses.activate
@pytest.mark.parametrize("status,body", [(502, "{}"), (401, '{"error_type": "insufficient_scope"}'), (401, "<html/>")])
def test_other_quay_errors_are_not_a_missing_repository(status, body):
    responses.get(f"{QUAY_REPOSITORY_API_ENDPOINT}/biocontainers/samtools", status=status, body=body)
    with pytest.raises(HTTPError):
        quay_versions("biocontainers", "samtools")


@pytest.fixture()
def slow_quay(monkeypatch):
    """Local stand-in for the Quay API that leaves the first ``slow_responses`` requests unanswered."""
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            server.request_count += 1
            if server.request_count <= server.slow_responses:
                release.wait(10)
                return
            body = b'{"tags": {"latest": {}, "1.0": {}}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class QuayServer(ThreadingHTTPServer):
        request_count = 0
        slow_responses = 0

    server = QuayServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    monkeypatch.setattr(
        "galaxy.tool_util.deps.mulled.util.QUAY_REPOSITORY_API_ENDPOINT", f"http://127.0.0.1:{server.server_port}"
    )
    monkeypatch.setattr("galaxy.tool_util.deps.mulled.util.MULLED_SOCKET_TIMEOUT", 0.5)
    yield server
    release.set()
    server.shutdown()
    thread.join()
    server.server_close()


def test_tags_request_retried_after_timeout(slow_quay):
    slow_quay.slow_responses = 1
    assert quay_versions("biocontainers", "samtools") == ["1.0"]
    assert slow_quay.request_count == 2


def test_tags_request_gives_up_when_quay_does_not_respond(slow_quay):
    slow_quay.slow_responses = 100
    with pytest.raises(RequestException):
        quay_versions("biocontainers", "samtools")
    assert slow_quay.request_count == QUAY_REPOSITORY_RETRIES + 1
