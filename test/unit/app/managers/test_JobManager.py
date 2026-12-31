import pytest

from galaxy.exceptions import ItemOwnershipException
from galaxy.managers.histories import HistoryManager
from galaxy.managers.jobs import JobManager
from galaxy.model import (
    GalaxySession,
    HistoryDatasetAssociation,
    Job,
)
from .base import BaseTestCase


class TestJobManagerOwnership(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.job_manager = self.app[JobManager]
        self.history_manager = self.app[HistoryManager]

    def set_up_trans(self):
        super().set_up_trans()
        self.mock_trans.user_is_admin = False
        self.owner = self.user_manager.create(email="owner@example.org", username="owner", password="123456")
        self.other = self.user_manager.create(email="other@example.org", username="other", password="123456")

    def _job_with_public_output(self, history, user=None, galaxy_session=None) -> Job:
        sa_session = self.trans.sa_session
        output = HistoryDatasetAssociation(history=history, sa_session=sa_session, create_dataset=True)
        job = Job()
        job.history = history
        job.user = user
        job.galaxy_session = galaxy_session
        job.add_output_dataset("out_file1", output)
        sa_session.add_all([output, job])
        sa_session.commit()
        return job

    def _anonymous_job_in_history_taken_over_by(self, user) -> Job:
        anonymous_session = GalaxySession()
        history = self.history_manager.create(name="anonymous", user=None)
        job = self._job_with_public_output(history, galaxy_session=anonymous_session)
        history.user = user
        self.trans.sa_session.commit()
        return job

    def test_owner_gets_job_and_other_user_is_refused(self):
        history = self.history_manager.create(name="owned", user=self.owner)
        job = self._job_with_public_output(history, user=self.owner)
        self.trans.set_user(self.owner)
        assert self.job_manager.get_owned_job(self.trans, job.id) is job
        self.trans.set_user(self.other)
        assert self.job_manager.get_accessible_job(self.trans, job.id) is job
        with pytest.raises(ItemOwnershipException):
            self.job_manager.get_owned_job(self.trans, job.id)

    def test_user_owns_anonymous_job_after_login(self):
        job = self._anonymous_job_in_history_taken_over_by(self.owner)
        assert job.user_id is None
        self.trans.set_user(self.owner)
        assert self.job_manager.get_owned_job(self.trans, job.id) is job
        self.trans.set_user(self.other)
        assert self.job_manager.get_accessible_job(self.trans, job.id) is job
        with pytest.raises(ItemOwnershipException):
            self.job_manager.get_owned_job(self.trans, job.id)

    def test_admin_gets_any_job(self):
        history = self.history_manager.create(name="owned", user=self.owner)
        job = self._job_with_public_output(history, user=self.owner)
        self.mock_trans.user_is_admin = True
        self.trans.set_user(self.admin_user)
        assert self.job_manager.get_owned_job(self.trans, job.id) is job
