"""Tests for purges that Galaxy makes on its own behalf, for a recorded cleanup event."""

from unittest import mock

import pytest
from sqlalchemy import select

from galaxy import (
    exceptions,
    model,
)
from galaxy.managers.cleanup_events import (
    create_cleanup_event,
    record_datasets,
    record_histories,
)
from galaxy.schema.tasks import PurgeDatasetsTaskRequest
from .test_HDAManager import HDATestCase

USER_STORE = "user_objects://1"
SERVER_STORE = "default"
MISSING_EVENT_ID = 12345


class TestSystemPurge(HDATestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.trans.app.config.allow_user_dataset_purge = False

    @pytest.fixture(autouse=True)
    def delete_file(self):
        """Stands in for the object store's delete, and tells which files a purge removed."""
        with mock.patch.object(model.Dataset.object_store, "delete", return_value=True) as delete_file:
            yield delete_file

    def _create_hda(self, object_store_id: str = SERVER_STORE):
        _, hda = self._create_charged_hda(size=10)
        hda.dataset.object_store_id = object_store_id
        metadata_file = model.MetadataFile(dataset=hda, name="bam_index")
        self.trans.sa_session.add(metadata_file)
        self.trans.sa_session.commit()
        return hda, metadata_file

    def _create_event(self) -> int:
        return create_cleanup_event(self.trans.sa_session, "testing").id

    def _recorded_datasets(self, event_id: int) -> list[int]:
        Association = model.CleanupEventDatasetAssociation
        stmt = select(Association.dataset_id).where(Association.cleanup_event_id == event_id)
        return list(self.trans.sa_session.scalars(stmt))

    def _recorded_histories(self, event_id: int) -> list[int]:
        Association = model.CleanupEventHistoryAssociation
        stmt = select(Association.history_id).where(Association.cleanup_event_id == event_id)
        return list(self.trans.sa_session.scalars(stmt))

    def _purge(self, how: str, hda, cleanup_event_id: int | None):
        """Purge through one of the entry points that remove dataset files."""
        if how == "history":
            self.history_manager.purge(hda.history, cleanup_event_id=cleanup_event_id)
        elif how == "hda":
            self.hda_manager.purge(hda, cleanup_event_id=cleanup_event_id)
        else:
            # As the Celery task does, after marking the HDAs purged.
            hda.purged = True
            self.trans.sa_session.commit()
            request = PurgeDatasetsTaskRequest(dataset_ids=[hda.dataset.id], cleanup_event_id=cleanup_event_id)
            self.dataset_manager.purge_datasets(request)

    @pytest.mark.parametrize("how", ["history", "hda", "datasets"])
    def test_system_purge_is_allowed_and_recorded(self, delete_file, how):
        hda, metadata_file = self._create_hda()
        event_id = self._create_event()

        self._purge(how, hda, event_id)

        assert hda.dataset.purged
        assert metadata_file.purged
        deleted = [call.args[0] for call in delete_file.call_args_list]
        assert hda.dataset in deleted
        assert metadata_file in deleted
        assert self._recorded_datasets(event_id) == [hda.dataset.id]
        assert self._recorded_histories(event_id) == ([hda.history.id] if how == "history" else [])

    @pytest.mark.parametrize("how", ["history", "hda", "datasets"])
    def test_purge_without_event_is_refused(self, delete_file, how):
        hda, _ = self._create_hda()
        with pytest.raises(exceptions.ConfigDoesNotAllowException):
            self._purge(how, hda, None)
        assert not hda.dataset.purged
        delete_file.assert_not_called()

    @pytest.mark.parametrize("how", ["history", "hda", "datasets"])
    def test_purge_for_unknown_event_is_refused(self, delete_file, how):
        hda, _ = self._create_hda()
        with pytest.raises(exceptions.ObjectNotFound):
            self._purge(how, hda, MISSING_EVENT_ID)
        assert not hda.dataset.purged
        delete_file.assert_not_called()

    @pytest.mark.parametrize("how", ["history", "hda", "datasets"])
    def test_system_purge_leaves_files_in_user_object_store(self, delete_file, how):
        hda, metadata_file = self._create_hda(object_store_id=USER_STORE)
        event_id = self._create_event()

        self._purge(how, hda, event_id)

        assert hda.dataset.deleted
        assert hda.dataset.purged
        assert metadata_file.purged
        delete_file.assert_not_called()
        assert self._recorded_datasets(event_id) == [hda.dataset.id]

    @pytest.mark.parametrize("how", ["history", "hda", "datasets"])
    def test_user_purge_removes_files_in_user_object_store(self, delete_file, how):
        self.trans.app.config.allow_user_dataset_purge = True
        hda, metadata_file = self._create_hda(object_store_id=USER_STORE)

        self._purge(how, hda, None)

        assert hda.dataset.purged
        deleted = [call.args[0] for call in delete_file.call_args_list]
        assert hda.dataset in deleted
        assert metadata_file in deleted

    def test_dataset_still_in_use_is_neither_purged_nor_recorded(self, delete_file):
        hda, _ = self._create_hda()
        other_history = self.history_manager.create(name="other", user=hda.history.user)
        self.hda_manager.copy(hda, history=other_history)
        event_id = self._create_event()

        self.history_manager.purge(hda.history, cleanup_event_id=event_id)

        assert hda.purged
        assert not hda.dataset.purged
        delete_file.assert_not_called()
        assert self._recorded_datasets(event_id) == []
        assert self._recorded_histories(event_id) == [hda.history.id]

    def test_event_is_passed_to_celery_tasks(self):
        self.trans.app.config.enable_celery_tasks = True
        hda, _ = self._create_hda()
        event_id = self._create_event()

        with mock.patch("galaxy.celery.tasks.purge_hda.apply_async") as purge_hda:
            self.hda_manager.purge(hda, cleanup_event_id=event_id)
        assert purge_hda.call_args.kwargs["kwargs"]["cleanup_event_id"] == event_id

        with mock.patch("galaxy.celery.tasks.purge_history_datasets.delay") as purge_history_datasets:
            self.history_manager.purge(hda.history, cleanup_event_id=event_id)
        assert purge_history_datasets.call_args.kwargs["request"].cleanup_event_id == event_id

    def test_record_several_items(self):
        hda, _ = self._create_hda()
        other_dataset = self.dataset_manager.create()
        other_history = self.history_manager.create(name="other", user=hda.history.user)
        event_id = self._create_event()
        session = self.trans.sa_session

        record_datasets(session, event_id, [hda.dataset.id, other_dataset.id])
        record_histories(session, event_id, [hda.history.id, other_history.id])
        session.commit()

        assert self._recorded_datasets(event_id) == [hda.dataset.id, other_dataset.id]
        assert self._recorded_histories(event_id) == [hda.history.id, other_history.id]
