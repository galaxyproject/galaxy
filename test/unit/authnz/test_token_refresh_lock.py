import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import (
    MagicMock,
    patch,
)

import pytest
from requests import (
    HTTPError,
    Response,
)
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import (
    scoped_session,
    Session,
    sessionmaker,
)

from galaxy import model
from .test_psa_authnz import (  # noqa: F401 - fixtures have to be imported explicitly
    make_psa_authnz,
    mock_oidc_backend_config_file,
    mock_oidc_config_file,
)

DATABASE_URL = os.environ.get("GALAXY_TEST_OIDC_DATABASE_URL")


@pytest.fixture
def psa_authnz(mock_oidc_config_file, mock_oidc_backend_config_file):  # noqa: F811
    return make_psa_authnz(mock_oidc_config_file, mock_oidc_backend_config_file)


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    engine = create_engine(DATABASE_URL or f"sqlite:///{tmp_path_factory.mktemp('refresh') / 'refresh.sqlite'}")
    model.mapper_registry.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def sa_session(engine):
    sa_session = scoped_session(sessionmaker(engine, autoflush=False))
    yield sa_session
    sa_session.remove()


@pytest.fixture
def token_id(engine):
    with Session(engine) as session:
        user = model.User(email=f"{uuid.uuid4()}@example.com", password="secret")
        session.add(user)
        session.flush()
        extra_data = {"auth_time": 0, "expires": 3600, "refresh_token": "old"}
        token = model.UserAuthnzToken("oidc", str(uuid.uuid4()), extra_data=extra_data, user=user)
        session.add(token)
        session.commit()
        return token.id


def make_trans(sa_session):
    return SimpleNamespace(sa_session=sa_session, request=MagicMock(), session={})


def renew(token, strategy):
    token.set_extra_data({"auth_time": int(time.time()), "refresh_token": "new"})


def assert_row_unlocked(engine, token_id):
    with Session(engine) as session:
        assert session.get(model.UserAuthnzToken, token_id, with_for_update={"nowait": True})


def test_refresh_reloads_token_refreshed_by_another_request(psa_authnz, engine, sa_session, token_id):
    token = sa_session.get(model.UserAuthnzToken, token_id)
    with Session(engine) as other:
        refreshed = other.get_one(model.UserAuthnzToken, token_id)
        assert refreshed.extra_data
        refreshed.extra_data = {**refreshed.extra_data, "auth_time": int(time.time())}
        other.commit()
    with patch.object(model.UserAuthnzToken, "refresh_token", autospec=True) as refresh_token:
        assert psa_authnz.refresh(make_trans(sa_session), token) is False
    refresh_token.assert_not_called()
    assert not sa_session().in_transaction()
    assert_row_unlocked(engine, token_id)


def test_refresh_releases_row_after_refresh(psa_authnz, engine, sa_session, token_id):
    token = sa_session.get(model.UserAuthnzToken, token_id)
    with patch.object(model.UserAuthnzToken, "refresh_token", autospec=True, side_effect=renew):
        assert psa_authnz.refresh(make_trans(sa_session), token) is True
    assert not sa_session().in_transaction()
    assert_row_unlocked(engine, token_id)
    with Session(engine) as session:
        extra_data = session.get_one(model.UserAuthnzToken, token_id).extra_data
        assert extra_data and extra_data["refresh_token"] == "new"


def test_refresh_releases_row_after_provider_failure(psa_authnz, engine, sa_session, token_id):
    response = Response()
    response.status_code = 503
    token = sa_session.get(model.UserAuthnzToken, token_id)
    token.user.username = f"kept-{token_id}"
    with patch.object(model.UserAuthnzToken, "refresh_token", autospec=True, side_effect=HTTPError(response=response)):
        with pytest.raises(HTTPError):
            psa_authnz.refresh(make_trans(sa_session), token)
    assert not sa_session().in_transaction()
    assert_row_unlocked(engine, token_id)
    with Session(engine) as session:
        user = session.get_one(model.UserAuthnzToken, token_id).user
        assert user and user.username == f"kept-{token_id}"


@pytest.mark.parametrize("provider_error", [None, HTTPError("unavailable")])
def test_refresh_rolls_back_when_commit_fails(psa_authnz, engine, sa_session, token_id, provider_error):
    token = sa_session.get(model.UserAuthnzToken, token_id)
    with patch.object(model.UserAuthnzToken, "refresh_token", autospec=True, side_effect=provider_error):
        with patch.object(sa_session(), "commit", side_effect=SQLAlchemyError("commit failed")):
            with pytest.raises(SQLAlchemyError):
                psa_authnz.refresh(make_trans(sa_session), token)
    assert not sa_session().in_transaction()
    assert_row_unlocked(engine, token_id)


@pytest.mark.skipif(
    not (DATABASE_URL or "").startswith("postgres"),
    reason="needs row locks, set GALAXY_TEST_OIDC_DATABASE_URL to a PostgreSQL URL",
)
def test_concurrent_refreshes_call_the_provider_once(psa_authnz, sa_session, token_id):
    barrier = threading.Barrier(2)

    def refresh(_):
        try:
            token = sa_session.get(model.UserAuthnzToken, token_id)
            barrier.wait(timeout=10)
            return psa_authnz.refresh(make_trans(sa_session), token)
        finally:
            sa_session.remove()

    with patch.object(model.UserAuthnzToken, "refresh_token", autospec=True, side_effect=renew) as refresh_token:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(refresh, range(2)))
    assert sorted(results) == [False, True]
    assert refresh_token.call_count == 1
