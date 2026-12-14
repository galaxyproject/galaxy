"""Unit tests for ChatManager page-scoped methods."""

import json
from typing import Any
from unittest import mock

import pytest

from galaxy import exceptions
from galaxy.managers.chat import (
    ChatManager,
    MAX_PLUGIN_CHAT_SIZE,
)
from galaxy.model import (
    ChatExchange,
    ChatExchangeMessage,
)


def _make_trans(user_id=1):
    """Create a mock ProvidesUserContext."""
    trans = mock.Mock()
    trans.user = mock.Mock()
    trans.user.id = user_id
    trans.sa_session = mock.Mock()
    return trans


class _FakeChatExchange:
    """Lightweight stand-in that avoids SQLAlchemy instrumentation."""

    user_id = mock.Mock()
    job_id = mock.Mock()
    page_id = mock.Mock()
    id = mock.Mock()

    def __init__(self, user=None, job_id=None, page_id=None, message=None, **kw):
        self.user = user
        self.job_id = job_id
        self.page_id = page_id
        self.document = None
        self.messages = []
        if message:
            self.add_message(message)

    def add_message(self, message):
        self.messages.append(_FakeChatExchangeMessage(message=message))


class _FakeChatExchangeMessage:
    def __init__(self, message, feedback=None):
        self.message = message
        self.feedback = feedback


def _chainable_select(*args, **kwargs):
    """Return a mock that supports chained .where().order_by().limit()."""
    m = mock.Mock()
    m.where.return_value = m
    m.order_by.return_value = m
    m.limit.return_value = m
    return m


@pytest.fixture(autouse=True)
def _patch_models(monkeypatch):
    """Replace real SQLAlchemy models with lightweight fakes."""
    monkeypatch.setattr("galaxy.managers.chat.ChatExchange", _FakeChatExchange)
    monkeypatch.setattr("galaxy.managers.chat.ChatExchangeMessage", _FakeChatExchangeMessage)
    monkeypatch.setattr("galaxy.managers.chat.select", _chainable_select)


class TestCreatePageChat:
    def test_creates_exchange_with_page_id(self):
        mgr = ChatManager()
        trans = _make_trans()

        exchange = mgr.create_page_chat(trans, page_id=42, query="Describe the datasets", response_data="OK")

        assert exchange.page_id == 42
        assert exchange.job_id is None
        assert len(exchange.messages) == 1

        msg_data = json.loads(exchange.messages[0].message)
        assert msg_data["query"] == "Describe the datasets"
        assert msg_data["response"] == "OK"
        assert msg_data["agent_type"] == "page_assistant"

        trans.sa_session.add.assert_called()
        trans.sa_session.commit.assert_called_once()

    def test_creates_with_dict_response(self):
        mgr = ChatManager()
        trans = _make_trans()

        response = {"response": "I see 3 datasets", "agent_response": {"edit_mode": "section_patch"}}
        exchange = mgr.create_page_chat(trans, page_id=7, query="What's here?", response_data=response)

        msg_data = json.loads(exchange.messages[0].message)
        assert msg_data["response"] == "I see 3 datasets"
        assert msg_data["agent_response"] == {"edit_mode": "section_patch"}

    def test_default_agent_type(self):
        mgr = ChatManager()
        trans = _make_trans()

        exchange = mgr.create_page_chat(trans, page_id=1, query="hi", response_data="hello")
        msg_data = json.loads(exchange.messages[0].message)
        assert msg_data["agent_type"] == "page_assistant"

    def test_custom_agent_type(self):
        mgr = ChatManager()
        trans = _make_trans()

        exchange = mgr.create_page_chat(trans, page_id=1, query="hi", response_data="hello", agent_type="custom")
        msg_data = json.loads(exchange.messages[0].message)
        assert msg_data["agent_type"] == "custom"


class TestGetPageChatHistory:
    def test_queries_by_page_id(self):
        mgr = ChatManager()
        trans = _make_trans()

        mock_exchange = mock.Mock()
        trans.sa_session.execute.return_value.scalars.return_value.all.return_value = [mock_exchange]

        result = mgr.get_page_chat_history(trans, page_id=42)

        assert result == [mock_exchange]
        trans.sa_session.execute.assert_called_once()

    def test_empty_result(self):
        mgr = ChatManager()
        trans = _make_trans()
        trans.sa_session.execute.return_value.scalars.return_value.all.return_value = []

        result = mgr.get_page_chat_history(trans, page_id=99)
        assert result == []


class TestGetUserChatHistoryExcludesPage:
    def test_excludes_page_chats_by_default(self):
        mgr = ChatManager()
        trans = _make_trans()
        trans.sa_session.execute.return_value.scalars.return_value.all.return_value = []

        mgr.get_user_chat_history(trans)

        trans.sa_session.execute.assert_called_once()

    def test_includes_page_chats_when_asked(self):
        mgr = ChatManager()
        trans = _make_trans()
        trans.sa_session.execute.return_value.scalars.return_value.all.return_value = []

        mgr.get_user_chat_history(trans, include_page_chats=True)

        trans.sa_session.execute.assert_called_once()


class TestGetRoutingHistory:
    """get_routing_history returns the pydantic-ai history plus how many turns at its end were
    clarifying questions -- both from one fetch. The router uses the count to keep the turn
    those clarifications followed in its routing window."""

    @staticmethod
    def _exchange_with(*messages):
        exchange = _FakeChatExchange()
        for message in messages:
            exchange.add_message(message if isinstance(message, str) else json.dumps(message))
        return exchange

    def _routing_history(self, mgr, trans, exchange):
        with mock.patch.object(mgr, "get_exchange_by_id", return_value=exchange):
            return mgr.get_routing_history(trans, 1)

    def test_one_when_last_response_is_clarification(self):
        mgr = ChatManager()
        trans = _make_trans()
        exchange = self._exchange_with(
            {"query": "help me", "response": "Tool or tutorial?", "agent_response": {"agent_type": "clarification"}},
        )
        history, clarification_turns = self._routing_history(mgr, trans, exchange)
        assert clarification_turns == 1
        # The turn is reconstructed for routing context (user query + assistant response).
        assert len(history) == 2

    def test_zero_for_normal_last_message(self):
        mgr = ChatManager()
        trans = _make_trans()
        exchange = self._exchange_with(
            {"query": "align reads", "response": "Use BWA", "agent_response": {"agent_type": "tool_recommendation"}},
        )
        _, clarification_turns = self._routing_history(mgr, trans, exchange)
        assert clarification_turns == 0

    def test_an_earlier_clarification_does_not_count(self):
        mgr = ChatManager()
        trans = _make_trans()
        # Earlier clarification, last is normal -> 0
        stale = self._exchange_with(
            {"agent_response": {"agent_type": "clarification"}},
            {"agent_response": {"agent_type": "router"}},
        )
        assert self._routing_history(mgr, trans, stale)[1] == 0
        # Earlier normal, last is clarification -> 1
        fresh = self._exchange_with(
            {"agent_response": {"agent_type": "router"}},
            {"agent_response": {"agent_type": "clarification"}},
        )
        assert self._routing_history(mgr, trans, fresh)[1] == 1

    def test_counts_the_trailing_run_of_clarifications(self):
        """A user can answer several clarifying questions in a row without satisfying the
        router; the router needs to know how far back the last substantive turn is."""
        mgr = ChatManager()
        trans = _make_trans()
        exchange = self._exchange_with(
            {"query": "q1", "response": "a1", "agent_response": {"agent_type": "clarification"}},
            {"query": "q2", "response": "a2", "agent_response": {"agent_type": "history"}},
            {"query": "q3", "response": "a3", "agent_response": {"agent_type": "clarification"}},
            {"query": "q4", "response": "a4", "agent_response": {"agent_type": "clarification"}},
            {"query": "q5", "response": "a5", "agent_response": {"agent_type": "clarification"}},
        )
        assert self._routing_history(mgr, trans, exchange)[1] == 3

    def test_empty_when_no_exchange(self):
        mgr = ChatManager()
        trans = _make_trans()
        with mock.patch.object(mgr, "get_exchange_by_id", return_value=None):
            assert mgr.get_routing_history(trans, 999) == ([], 0)

    def test_empty_for_no_messages(self):
        mgr = ChatManager()
        trans = _make_trans()
        with mock.patch.object(mgr, "get_exchange_by_id", return_value=_FakeChatExchange()):
            assert mgr.get_routing_history(trans, 1) == ([], 0)

    def test_not_clarification_for_malformed_json(self):
        mgr = ChatManager()
        trans = _make_trans()
        exchange = self._exchange_with("not valid json{{{")
        _, clarification_turns = self._routing_history(mgr, trans, exchange)
        assert clarification_turns == 0


class TestResolvePageFromInterfaceContext:
    """resolve_page_from_interface_context extracts and validates a page from
    an interface_context notebook payload, delegating access-check to
    get_accessible_page."""

    def _trans(self, decoded_id=99):
        trans = _make_trans()
        trans.security = mock.Mock()
        trans.security.decode_id.return_value = decoded_id
        return trans

    def test_returns_none_none_when_query_context_is_none(self):
        mgr = ChatManager()
        assert mgr.resolve_page_from_interface_context(_make_trans(), None) == (None, None)

    def test_returns_none_none_when_interface_context_absent(self):
        mgr = ChatManager()
        assert mgr.resolve_page_from_interface_context(_make_trans(), {"other_key": "value"}) == (None, None)

    def test_returns_none_none_when_context_type_is_not_notebook(self):
        mgr = ChatManager()
        trans = self._trans()
        ctx = {"interface_context": {"contextType": "tool", "pageId": "abc"}}
        assert mgr.resolve_page_from_interface_context(trans, ctx) == (None, None)

    def test_returns_none_none_when_page_id_missing(self):
        mgr = ChatManager()
        trans = self._trans()
        ctx = {"interface_context": {"contextType": "notebook"}}
        assert mgr.resolve_page_from_interface_context(trans, ctx) == (None, None)

    def test_returns_none_none_when_decode_raises(self):
        mgr = ChatManager()
        trans = self._trans()
        trans.security.decode_id.side_effect = Exception("bad id")
        ctx = {"interface_context": {"contextType": "notebook", "pageId": "invalid"}}
        assert mgr.resolve_page_from_interface_context(trans, ctx) == (None, None)

    def test_returns_page_id_and_page_obj_on_success(self):
        mgr = ChatManager()
        trans = self._trans(decoded_id=42)
        fake_page = mock.Mock()
        with mock.patch.object(mgr, "get_accessible_page", return_value=fake_page) as mock_get:
            ctx = {"interface_context": {"contextType": "notebook", "pageId": "encodedAbc"}}
            page_id, page_obj = mgr.resolve_page_from_interface_context(trans, ctx)

        assert page_id == 42
        assert page_obj is fake_page
        mock_get.assert_called_once_with(trans, 42)


class TestResponderAgentType:
    """The displayed agent_type should be the agent that actually answered (the nested
    agent_response), not the request type stored at the top level ("auto")."""

    def test_prefers_nested_response_agent_type(self):
        data = {"agent_type": "auto", "agent_response": {"agent_type": "error_analysis"}}
        assert ChatManager.responder_agent_type(data) == "error_analysis"

    def test_falls_back_to_top_level_when_no_response(self):
        data = {"agent_type": "gtn_training", "agent_response": None}
        assert ChatManager.responder_agent_type(data) == "gtn_training"

    def test_unknown_when_nothing_present(self):
        assert ChatManager.responder_agent_type({}) == "unknown"


class TestGetExchangeMessagesAttribution:
    """Reopening a conversation should badge each turn with the real responder, so a
    router handoff turn (persisted with top-level agent_type "auto") reloads as the
    specialist that actually answered."""

    @staticmethod
    def _exchange_for(message):
        msg = mock.Mock()
        msg.message = message
        msg.feedback = None
        msg.create_time = None
        exchange = _FakeChatExchange()
        exchange.messages = [msg]
        return exchange

    def _assistant_turn(self, message):
        mgr = ChatManager()
        exchange = self._exchange_for(message)
        with mock.patch.object(mgr, "get_exchange_by_id", return_value=exchange):
            messages = mgr.get_exchange_messages(_make_trans(), exchange_id=1)
        assistant = [m for m in messages if m["role"] == "assistant"]
        assert len(assistant) == 1
        return assistant[0]

    def test_handoff_turn_reloads_as_specialist(self):
        message = json.dumps(
            {
                "query": "why did my job fail?",
                "response": "Your tool hit an out-of-memory error.",
                "agent_type": "auto",
                "agent_response": {"agent_type": "error_analysis"},
            }
        )
        assert self._assistant_turn(message)["agent_type"] == "error_analysis"

    def test_falls_back_to_stored_type_without_response(self):
        message = json.dumps(
            {
                "query": "find me a tutorial",
                "response": "Here are some tutorials.",
                "agent_type": "gtn_training",
            }
        )
        assert self._assistant_turn(message)["agent_type"] == "gtn_training"


def test_exchange_messages_load_in_insertion_order():
    """Routing reads "the last turn" off ``exchange.messages``; without an ORDER BY the database
    may hand the rows back in any order (a feedback update on the first message can move it)."""
    order_by = ChatExchange.messages.property.order_by
    assert order_by, "ChatExchange.messages has no order_by"
    # Accept a bare column or asc(column); both order by id ascending.
    columns = [getattr(clause, "element", clause) for clause in order_by]
    assert columns == [ChatExchangeMessage.__table__.c.id]
    assert "DESC" not in " ".join(str(clause) for clause in order_by)


class TestDocumentChats:
    def test_saves_a_new_plugin_chat_with_one_message_per_turn(self):
        mgr = ChatManager()
        trans = _make_trans()
        document = {"olit_session": 1, "entries": [{"tool": "run_python"}]}

        exchange = mgr.save_document_chat(trans, "olit", [("Hi", "Hello"), ("Plot it", "Done")], document)

        assert exchange.document == document
        assert exchange.job_id is None and exchange.page_id is None
        assert [json.loads(m.message) for m in exchange.messages] == [
            {"query": "Hi", "response": "Hello", "agent_type": "olit"},
            {"query": "Plot it", "response": "Done", "agent_type": "olit"},
        ]
        trans.sa_session.add.assert_called_once_with(exchange)
        trans.sa_session.commit.assert_called_once()

    def test_saving_again_replaces_turns_and_document(self):
        mgr = ChatManager()
        trans = _make_trans()
        existing: Any = _FakeChatExchange(
            message=json.dumps({"query": "Hi", "response": "Hello", "agent_type": "olit"})
        )
        existing.document = {"entries": []}
        old_message = existing.messages[0]

        with (
            mock.patch.object(mgr, "get_exchange_by_id", return_value=existing),
            mock.patch.object(mgr, "has_document", return_value=True),
        ):
            exchange = mgr.save_document_chat(trans, "olit", [("Again", "Sure")], {"entries": [1]}, exchange_id=7)

        assert exchange is existing
        assert exchange.document == {"entries": [1]}
        assert [json.loads(m.message)["query"] for m in exchange.messages] == ["Again"]
        trans.sa_session.delete.assert_called_once_with(old_message)

    def test_does_not_replace_a_galaxyai_chat(self):
        mgr = ChatManager()
        galaxyai_chat = _FakeChatExchange(message=json.dumps({"query": "Hi", "response": "Hello"}))

        with (
            mock.patch.object(mgr, "get_exchange_by_id", return_value=galaxyai_chat),
            mock.patch.object(mgr, "has_document", return_value=False),
        ):
            with pytest.raises(exceptions.ObjectNotFound):
                mgr.save_document_chat(_make_trans(), "olit", [("q", "r")], {}, exchange_id=7)
        assert len(galaxyai_chat.messages) == 1

    def test_does_not_replace_another_plugins_chat(self):
        mgr = ChatManager()
        saved = _FakeChatExchange(message=json.dumps({"query": "Hi", "response": "Hello", "agent_type": "olit"}))
        saved.document = {"entries": [1]}

        with (
            mock.patch.object(mgr, "get_exchange_by_id", return_value=saved),
            mock.patch.object(mgr, "has_document", return_value=True),
        ):
            with pytest.raises(exceptions.ObjectNotFound):
                mgr.save_document_chat(_make_trans(), "other", [("q", "r")], {}, exchange_id=7)
        assert saved.document == {"entries": [1]}
        assert len(saved.messages) == 1

    def test_does_not_replace_a_chat_it_cannot_find(self):
        mgr = ChatManager()
        with mock.patch.object(mgr, "get_exchange_by_id", return_value=None):
            with pytest.raises(exceptions.ObjectNotFound):
                mgr.save_document_chat(_make_trans(), "olit", [("q", "r")], {}, exchange_id=7)

    def test_reads_back_the_document(self):
        mgr = ChatManager()
        saved = _FakeChatExchange(message=json.dumps({"query": "Hi", "response": "Hello", "agent_type": "olit"}))
        saved.document = {"entries": [1]}

        with mock.patch.object(mgr, "get_exchange_by_id", return_value=saved):
            exchange = mgr.get_document_chat(_make_trans(), 7)

        assert exchange.document == {"entries": [1]}

    def test_reads_a_galaxyai_chat_without_a_document(self):
        mgr = ChatManager()
        held = _FakeChatExchange(
            message=json.dumps(
                {"query": "Hi", "response": "Hello", "agent_type": "auto", "agent_response": {"agent_type": "router"}}
            )
        )

        with mock.patch.object(mgr, "get_exchange_by_id", return_value=held):
            exchange = mgr.get_document_chat(_make_trans(), 7)

        assert exchange.document is None

    def test_does_not_read_a_chat_it_cannot_find(self):
        mgr = ChatManager()
        with mock.patch.object(mgr, "get_exchange_by_id", return_value=None):
            with pytest.raises(exceptions.ObjectNotFound):
                mgr.get_document_chat(_make_trans(), 7)

    def test_saves_a_document_at_the_size_limit(self):
        mgr = ChatManager()
        filler = MAX_PLUGIN_CHAT_SIZE - len('[{"text":""},[["q","r"]]]')
        exchange = mgr.save_document_chat(_make_trans(), "olit", [("q", "r")], {"text": "x" * filler})
        assert exchange.document == {"text": "x" * filler}

    def test_counts_the_turns_toward_the_size_limit(self):
        mgr = ChatManager()
        trans = _make_trans()
        with pytest.raises(exceptions.RequestParameterInvalidException, match="too large"):
            mgr.save_document_chat(trans, "olit", [("q", "x" * MAX_PLUGIN_CHAT_SIZE)], {})
        trans.sa_session.commit.assert_not_called()

    def test_refuses_a_document_over_the_size_limit(self):
        mgr = ChatManager()
        trans = _make_trans()
        filler = MAX_PLUGIN_CHAT_SIZE - len('[{"text":""},[["q","r"]]]') + 1
        with pytest.raises(exceptions.RequestParameterInvalidException, match="too large"):
            mgr.save_document_chat(trans, "olit", [("q", "r")], {"text": "x" * filler})
        trans.sa_session.add.assert_not_called()
        trans.sa_session.commit.assert_not_called()
