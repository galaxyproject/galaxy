import json

import pytest
from sqlalchemy import (
    event,
    inspect,
)

from galaxy import exceptions
from galaxy.managers.chat import ChatManager
from .base import BaseTestCase


class TestChatManagerDocument(BaseTestCase):
    def test_history_does_not_load_documents(self):
        chat_manager = ChatManager()
        saved = chat_manager.save_document_chat(self.trans, "olit", [("question", "answer")], {"entries": ["turn"]})
        saved_id = saved.id
        self.trans.sa_session.expunge(saved)

        history = chat_manager.get_user_chat_history(self.trans)

        assert [exchange.id for exchange in history] == [saved_id]
        assert "document" in inspect(history[0]).unloaded
        assert chat_manager.get_document_chat(self.trans, saved_id).document == {"entries": ["turn"]}

    def test_document_checks_do_not_load_documents(self):
        chat_manager = ChatManager()
        saved = chat_manager.save_document_chat(self.trans, "olit", [("question", "answer")], {"entries": ["turn"]})
        saved_id = saved.id
        self.trans.sa_session.expunge(saved)
        statements: list[str] = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        engine = self.trans.sa_session.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            assert chat_manager.has_document(self.trans, saved_id)
            chat_manager.save_document_chat(
                self.trans, "olit", [("question", "answer")], {"entries": ["turn", "next"]}, exchange_id=saved_id
            )
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert not any("AS chat_exchange_document" in statement for statement in statements)
        assert chat_manager.get_document_chat(self.trans, saved_id).document == {"entries": ["turn", "next"]}

    def test_saving_again_replaces_turns_and_document(self):
        chat_manager = ChatManager()
        saved = chat_manager.save_document_chat(self.trans, "olit", [("Hi", "Hello")], {"entries": []})
        chat_manager.save_document_chat(self.trans, "olit", [("Again", "Sure")], {"entries": [1]}, exchange_id=saved.id)
        self.trans.sa_session.expire_all()
        exchange = chat_manager.get_document_chat(self.trans, saved.id)
        assert exchange.document == {"entries": [1]}
        assert [json.loads(message.message)["query"] for message in exchange.messages] == ["Again"]

    def test_does_not_replace_a_galaxyai_chat_another_plugins_chat_or_a_missing_chat(self):
        chat_manager = ChatManager()
        galaxyai = chat_manager.create_general_chat(self.trans, "Hi", {"response": "Hello"}, "auto")
        saved = chat_manager.save_document_chat(self.trans, "olit", [("Hi", "Hello")], {"entries": [1]})
        for exchange_id, agent_type in ((galaxyai.id, "olit"), (saved.id, "other"), (saved.id + 1000, "olit")):
            with pytest.raises(exceptions.ObjectNotFound):
                chat_manager.save_document_chat(self.trans, agent_type, [("q", "r")], {}, exchange_id=exchange_id)
        self.trans.sa_session.expire_all()
        assert chat_manager.get_document_chat(self.trans, saved.id).document == {"entries": [1]}
        assert len(chat_manager.get_document_chat(self.trans, saved.id).messages) == 1
        assert chat_manager.get_document_chat(self.trans, galaxyai.id).document is None
        assert len(chat_manager.get_document_chat(self.trans, galaxyai.id).messages) == 1
