"""pytest fixtures configuring the celery app and worker that Galaxy test instances share.

Loaded after ``celery.contrib.pytest`` (see ``pytest_plugins`` in ``galaxy_test.conftest``), so
these fixtures replace that plugin's defaults.
"""

from typing import Any

import pytest

# celery.contrib.testing's in-memory broker polls its queues once a second, so every task a test
# waits on (job metadata, uploads, exports) sat in the queue for 0.5 s on average before the
# worker picked it up.
CELERY_TEST_CONFIG: dict[str, Any] = {
    "broker_transport_options": {"polling_interval": 0.01},
}


@pytest.fixture(scope="session")
def celery_config() -> dict[str, Any]:
    return CELERY_TEST_CONFIG
