from galaxy import model
from galaxy.managers.session import GalaxySessionManager
from .base import BaseTestCase


class TestGalaxySessionManager(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.session_manager = GalaxySessionManager(self.app.model)

    def _valid_session(self, user):
        galaxy_session = model.GalaxySession(user=user, is_valid=True)
        self.trans.sa_session.add(galaxy_session)
        self.trans.sa_session.commit()
        return galaxy_session

    def test_get_api_session(self):
        user = self.user_manager.create(email="user2@user2.user2", username="user2", password="123456")
        galaxy_session = self._valid_session(user)

        assert self.session_manager.get_api_session(galaxy_session.session_key) == galaxy_session

    def test_get_api_session_invalidates_session_of_deleted_user(self):
        user = self.user_manager.create(email="user2@user2.user2", username="user2", password="123456")
        galaxy_session = self._valid_session(user)
        # Set the flag directly, as for a session that outlived the deletion.
        user.deleted = True
        self.trans.sa_session.commit()

        assert self.session_manager.get_api_session(galaxy_session.session_key) is None

        self.trans.sa_session.expire_all()
        assert galaxy_session.is_valid is False
        user.deleted = False
        self.trans.sa_session.commit()
        assert self.session_manager.get_api_session(galaxy_session.session_key) is None
