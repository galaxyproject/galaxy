import pytest

from galaxy.schema.fields import Security
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.util.unittest_utils.local_hosts import (  # noqa: F401
    fake_dns,
    local_http_server,
)
from galaxy.util.unittest_utils.local_https import local_https_server  # noqa: F401


@pytest.fixture(scope="session", autouse=True)
def security() -> IdEncodingHelper:
    Security.security = IdEncodingHelper(id_secret="testing")
    return Security.security
