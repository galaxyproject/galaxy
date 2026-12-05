from typing import cast
from unittest import mock

import pytest
from sqlalchemy import (
    func,
    select,
)

from galaxy import model
from galaxy.app_unittest_utils import galaxy_mock
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.managers.histories import HistoryManager
from galaxy.managers.users import UserManager
from galaxy.schema import SerializationParams
from galaxy.schema.fields import Security
from galaxy.schema.schema import CreateHistoryPayload
from galaxy.webapps.galaxy.services.histories import HistoriesService


class TestHistoriesServiceCreate:
    def setup_method(self):
        mock_trans = galaxy_mock.MockTrans(admin_users="", admin_users_list=[])
        self.trans = cast(ProvidesHistoryContext, mock_trans)
        self.app = self.trans.app
        Security.security = self.app.security
        mock_trans.init_user_in_database()
        self.user = self.trans.user
        self.history_manager = self.app[HistoryManager]
        # Creating a history uses none of the others.
        self.service = HistoriesService(
            self.app.security,
            self.history_manager,
            self.app[UserManager],
            *(mock.MagicMock() for _ in range(8)),
        )

    def create(self, **payload):
        return self.service.create(self.trans, CreateHistoryPayload(**payload), SerializationParams())

    def history_count(self):
        return self.trans.sa_session.scalar(select(func.count(model.History.id)))

    def annotations_of(self, history):
        return self.trans.sa_session.scalars(
            select(model.HistoryAnnotationAssociation.annotation).where(
                model.HistoryAnnotationAssociation.history_id == history.id
            )
        ).all()

    def test_a_history_whose_annotation_fails_is_not_created(self):
        before = self.history_count()
        with mock.patch.object(self.history_manager, "annotate", side_effect=RuntimeError("no annotation")):
            with pytest.raises(RuntimeError):
                self.create(name="new", annotation="what this history is for")
        self.trans.sa_session.rollback()

        assert self.history_count() == before

    def test_a_copy_whose_annotation_fails_is_not_created(self):
        source = self.history_manager.create(name="source", user=self.user)
        before = self.history_count()
        with mock.patch.object(self.history_manager, "annotate", side_effect=RuntimeError("no annotation")):
            with pytest.raises(RuntimeError):
                self.create(history_id=self.app.security.encode_id(source.id), annotation="what the copy is for")
        self.trans.sa_session.rollback()

        assert self.history_count() == before

    def test_the_annotation_replaces_the_one_copied(self):
        source = self.history_manager.create(name="source", user=self.user)
        self.history_manager.annotate(source, "what the source is for", user=self.user)

        self.create(history_id=self.app.security.encode_id(source.id), annotation="what the copy is for")
        # Only what was committed is left.
        self.trans.sa_session.rollback()

        copy = self.trans.sa_session.scalars(select(model.History).order_by(model.History.id.desc())).first()
        assert self.annotations_of(copy) == ["what the copy is for"]

    def test_an_empty_annotation_removes_the_one_copied(self):
        source = self.history_manager.create(name="source", user=self.user)
        self.history_manager.annotate(source, "what the source is for", user=self.user)

        self.create(history_id=self.app.security.encode_id(source.id), annotation="")
        # Only what was committed is left.
        self.trans.sa_session.rollback()

        copy = self.trans.sa_session.scalars(select(model.History).order_by(model.History.id.desc())).first()
        assert self.annotations_of(copy) == []
