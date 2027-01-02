import logging

from sqlalchemy import (
    false,
    select,
    true,
)
from sqlalchemy.orm import joinedload

from galaxy.model.base import SharedModelMapping

log = logging.getLogger(__name__)


class GalaxySessionManager:
    """Manages GalaxySession."""

    def __init__(self, model: SharedModelMapping):
        self.model = model
        self.sa_session = model.context

    def get_session_from_session_key(self, session_key: str):
        """Returns GalaxySession if session_key is valid."""
        # going through self.model since this can be used by Galaxy or Toolshed despite
        # type annotations
        stmt = (
            select(self.model.GalaxySession)
            .where(self.model.GalaxySession.session_key == session_key)
            .where(self.model.GalaxySession.is_valid == true())
            .options(joinedload(self.model.GalaxySession.user))
            .limit(1)
        )
        return self.sa_session.scalars(stmt).first()

    def is_invalidated(self, session_key: str) -> bool:
        """Return whether ``session_key`` names a session that existed but is no longer valid."""
        stmt = (
            select(self.model.GalaxySession.id)
            .where(self.model.GalaxySession.session_key == session_key)
            .where(self.model.GalaxySession.is_valid == false())
        )
        return self.sa_session.scalars(stmt).first() is not None

    def get_api_session(self, session_key: str):
        """Return the valid session for ``session_key``, or None if it belongs to a deleted user.

        A deleted user's session is invalidated, as the WSGI layer does, so it stays
        invalid if the user is undeleted outside ``UserManager.undelete``.
        """
        galaxy_session = self.get_session_from_session_key(session_key)
        if galaxy_session and galaxy_session.user and galaxy_session.user.deleted:
            log.warning("User %s is marked deleted, invalidating session", galaxy_session.user.id)
            galaxy_session.is_valid = False
            self.sa_session.commit()
            return None
        return galaxy_session
