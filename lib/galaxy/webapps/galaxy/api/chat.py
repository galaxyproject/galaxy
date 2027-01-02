"""
API Controller providing Chat functionality
"""

import json
import logging
import time
from functools import partial
from typing import (
    Annotated,
    Any,
)

import anyio
from fastapi import (
    Body,
    Path,
    Query,
    Request,
)
from pydantic import Field

from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    ConfigurationError,
    MessageException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.managers.agents import AgentService
from galaxy.managers.chat import ChatManager
from galaxy.managers.configuration import ensure_llm_api_configured
from galaxy.managers.context import (
    ProvidesUserContext,
)
from galaxy.managers.jobs import JobManager
from galaxy.managers.markdown_util import ready_galaxy_markdown_for_export
from galaxy.managers.workflows import WorkflowsManager
from galaxy.model import User
from galaxy.schema.agents import (
    AgentResponse,
    WorkflowReportResponse,
)
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.schema import (
    ChatExchangeBatchDeletePayload,
    ChatExchangeDocumentResponse,
    ChatExchangeSavePayload,
    ChatExchangeSaveResponse,
    ChatHistoryItemResponse,
    ChatPayload,
    ChatResponse,
)
from galaxy.util.json import safe_loads
from galaxy.webapps.galaxy.api import (
    depends,
    DependsOnTrans,
    DependsOnUser,
    LongRequest,
    Router,
)
from galaxy.webapps.galaxy.fast_app import limiter
from galaxy.work.context import SessionRequestContext

# Import agent system
try:
    from galaxy.agents import (
        AgentType,
        GalaxyAgentDependencies,
        WorkflowReportAgent,
    )

    HAS_AGENTS = True
except ImportError:
    HAS_AGENTS = False
    AgentType = None  # type: ignore[assignment,misc,unused-ignore]
    GalaxyAgentDependencies = None  # type: ignore[assignment,misc,unused-ignore]
    WorkflowReportAgent = None  # type: ignore[assignment,misc,unused-ignore]

# Import pydantic-ai components (required dependency)
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelHTTPError,
    UnexpectedModelBehavior,
)

# Keep OpenAI as a fallback option
try:
    import openai
    from openai import AsyncOpenAI
except ImportError:
    openai = None  # type: ignore[assignment]
    AsyncOpenAI = None  # type: ignore[assignment,misc]

log = logging.getLogger(__name__)


router = Router(tags=["chat"])

PLUGIN_CHAT_SAVE_RATE_LIMIT = "30/minute"
MAX_CHAT_HISTORY = 100
CHAT_PREVIEW_LENGTH = 500

DEFAULT_PROMPT = """
Please only say that something went wrong when configuring the ai prompt in your response.
"""

JobIdQueryParam = Annotated[
    DecodedDatabaseIdField | None,
    Field(
        default=None,
        title="Job ID",
        description="The Job ID the chat exchange is linked to.",
    ),
]
JobIdPathParam = Annotated[
    DecodedDatabaseIdField,
    Path(title="Job ID", description="The Job ID the chat exchange is linked to."),
]


@router.cbv
class ChatAPI:
    """Chat interface for AI agents.

    **BETA**: This API is experimental and may change without notice.
    """

    config: GalaxyAppConfiguration = depends(GalaxyAppConfiguration)
    chat_manager: ChatManager = depends(ChatManager)
    job_manager: JobManager = depends(JobManager)
    agent_service: AgentService = depends(AgentService)
    workflow_manager: WorkflowsManager = depends(WorkflowsManager)

    @router.post("/api/chat", unstable=True, dependencies=[LongRequest])
    async def query(
        self,
        job_id: (
            Annotated[
                DecodedDatabaseIdField, Query(title="Job ID", description="The Job ID for backwards compatibility")
            ]
            | None
        ) = None,
        payload: ChatPayload | None = None,
        query: str | None = Query(default=None, description="Query string for general chat"),
        agent_type: str = Query(default="auto", description="Agent type to use for the query"),
        trans: SessionRequestContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> ChatResponse:
        """GalaxyAI endpoint - handles both job-based and general chat queries

        Backwards compatible with both formats:
        1. Old format: job_id in query params + payload body with query/context
        2. New format: query and agent_type in query params for general chat

        Returns enhanced response with agent metadata and action suggestions.
        """
        start_time = time.time()

        result: dict[str, Any] = {
            "response": "",
            "error_code": 0,
            "error_message": "",
            "agent_response": None,
            "processing_time": None,
        }

        regenerate = False
        if payload and payload.query:
            query_text = payload.query
            context_str = payload.context if hasattr(payload, "context") else None
            query_context: dict[str, Any] = {}
            if context_str:
                parsed = safe_loads(context_str)
                if isinstance(parsed, dict):
                    query_context = {"interface_context": parsed}
                else:
                    query_context = {"context_type": context_str}
            regenerate = bool(payload.regenerate) if hasattr(payload, "regenerate") else False
        elif query:
            query_text = query
            query_context = {}
        else:
            result["error_code"] = 400
            result["error_message"] = "No query provided"
            return ChatResponse(**result)

        job = None
        if job_id:
            job = await anyio.to_thread.run_sync(partial(self.job_manager.get_accessible_job, trans, job_id))
            if job and not regenerate:
                existing_response = await anyio.to_thread.run_sync(partial(self.chat_manager.get, trans, job.id))
                if existing_response and existing_response.messages[0]:
                    return ChatResponse(
                        response=existing_response.messages[0].message,
                        error_code=0,
                        error_message="",
                        exchange_id=existing_response.id,
                    )

        exchange_id = None
        if payload is not None and hasattr(payload, "exchange_id") and payload.exchange_id:
            exchange_id = payload.exchange_id
            if await anyio.to_thread.run_sync(partial(self.chat_manager.has_document, trans, exchange_id)):
                raise RequestParameterInvalidException("This chat was saved by a chat plugin and continues there.")

        page_id = None
        page_obj = None
        if payload is not None and hasattr(payload, "page_id") and payload.page_id:
            page_id = payload.page_id
            # Access-check outside the try below so 403s propagate instead of
            # being masked as 500.
            page_obj = self.chat_manager.get_accessible_page(trans, page_id)

        if page_id is None:
            page_id, page_obj = self.chat_manager.resolve_page_from_interface_context(trans, query_context)

        try:
            if HAS_AGENTS:
                full_context: dict[str, Any] = query_context.copy() if query_context else {}

                # Export page content (encodes IDs) so the agent sees the same
                # text the editor has -- hashes and proposals match the client.
                if page_id:
                    full_context["page_id"] = page_id
                    if page_obj:
                        full_context["history_id"] = page_obj.history_id
                        if not full_context.get("history_id"):
                            session_history = getattr(trans, "history", None)
                            if session_history:
                                full_context["history_id"] = session_history.id
                                full_context["history_is_session"] = True
                        if page_obj.latest_revision_id:
                            rev = page_obj.latest_revision
                            if rev and rev.content:
                                exported, _, _ = ready_galaxy_markdown_for_export(trans, rev.content)
                                full_context["page_content"] = exported
                            else:
                                full_context["page_content"] = ""
                        else:
                            full_context["page_content"] = ""

                # DB is the source of truth for history; use structured pydantic-ai
                # format so the router passes it as ``message_history`` rather than
                # flattening into a text blob.
                if exchange_id:
                    # One fetch yields both the history and how many clarifying questions were just
                    # asked in a row -- the router uses that to keep the subject in its routing window.
                    db_history, clarification_turns = await anyio.to_thread.run_sync(
                        partial(self.chat_manager.get_routing_history, trans, exchange_id)
                    )
                    full_context["conversation_history"] = db_history or []
                    full_context["clarification_turns"] = clarification_turns
                else:
                    full_context["conversation_history"] = []

                if payload and payload.entity_context:
                    full_context["entities"] = payload.entity_context.model_dump(exclude_none=True)

                agent_response = await self._get_agent_response_full(
                    query_text, agent_type, trans, user, job, full_context
                )
                result["response"] = agent_response.content
                result["agent_response"] = agent_response
            else:
                self._ensure_ai_configured()
                context_type = query_context.get("context_type") if isinstance(query_context, dict) else None
                answer = await self._get_ai_response(query_text, trans, context_type)
                result["response"] = answer

            if job:
                exchange = await anyio.to_thread.run_sync(
                    partial(self.chat_manager.create, trans, job.id, str(result["response"]))
                )
                result["exchange_id"] = exchange.id
            elif trans.user:
                if exchange_id:
                    agent_resp = result.get("agent_response")
                    conversation_data = {
                        "query": query_text,
                        "response": result.get("response", ""),
                        "agent_type": agent_resp.agent_type if agent_resp else agent_type,
                        "agent_response": agent_resp.model_dump() if agent_resp else None,
                    }
                    message_content = json.dumps(conversation_data)
                    await anyio.to_thread.run_sync(
                        partial(self.chat_manager.add_message, trans, exchange_id, message_content)
                    )
                    result["exchange_id"] = exchange_id
                elif page_id:
                    agent_resp = result.get("agent_response")
                    storable_result = {
                        "response": result.get("response", ""),
                        "agent_response": agent_resp.model_dump() if agent_resp else None,
                    }
                    exchange = self.chat_manager.create_page_chat(
                        trans, page_id, query_text, storable_result, agent_resp.agent_type if agent_resp else agent_type
                    )
                    result["exchange_id"] = exchange.id
                else:
                    agent_resp = result.get("agent_response")
                    storable_result = {
                        "response": result.get("response", ""),
                        "agent_response": agent_resp.model_dump() if agent_resp else None,
                    }
                    exchange = await anyio.to_thread.run_sync(
                        partial(
                            self.chat_manager.create_general_chat,
                            trans,
                            query_text,
                            storable_result,
                            agent_resp.agent_type if agent_resp else agent_type,
                        )
                    )
                    result["exchange_id"] = exchange.id

            result["processing_time"] = time.time() - start_time

        except Exception as e:
            log.error(f"Error getting AI response: {e}")
            result["response"] = "Sorry, there was an error processing your query. Please try again later."
            result["error_code"] = 500
            result["error_message"] = "Internal error"
            result["processing_time"] = time.time() - start_time

        # Return the enhanced response structure
        return ChatResponse(**result)

    @router.get("/api/chat/history", unstable=True)
    def get_chat_history(
        self,
        limit: int = Query(default=50, ge=1, le=MAX_CHAT_HISTORY, description="Maximum number of chats to return"),
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> list[ChatHistoryItemResponse]:
        """Get user's chat history."""
        exchanges = self.chat_manager.get_user_chat_history(trans, limit=limit, include_job_chats=False)
        return self._format_exchange_history(exchanges)

    @router.get("/api/chat/page/{page_id}/history", unstable=True)
    def get_page_chat_history(
        self,
        page_id: DecodedDatabaseIdField,
        limit: int = Query(default=50, ge=1, le=MAX_CHAT_HISTORY, description="Maximum number of chats to return"),
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> list[ChatHistoryItemResponse]:
        """Get chat history scoped to a page."""
        if not user:
            return []

        exchanges = self.chat_manager.get_page_chat_history(trans, page_id, limit=limit)
        return self._format_exchange_history(exchanges)

    @router.delete("/api/chat/history", unstable=True)
    def clear_chat_history(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> dict[str, str]:
        """Clear user's chat history (non-job chats only)."""
        try:
            # Get all non-job chat exchanges for user
            exchanges = self.chat_manager.get_user_chat_history(trans, limit=1000, include_job_chats=False)

            # Delete them and their messages
            count = 0
            message_count = 0
            for exchange in exchanges:
                # First delete all messages associated with this exchange
                for message in exchange.messages:
                    trans.sa_session.delete(message)
                    message_count += 1
                # Then delete the exchange itself
                trans.sa_session.delete(exchange)
                count += 1

            # Force the commit
            trans.sa_session.commit()
            log.info(f"Successfully deleted {count} exchanges with {message_count} messages for user {user.id}")
            return {"message": f"Cleared {count} chat exchanges with {message_count} messages"}
        except Exception:
            trans.sa_session.rollback()
            log.exception("Error clearing chat history")
            return {"message": "Error clearing history"}

    @router.delete("/api/chat/exchange/{exchange_id}", unstable=True)
    def delete_exchange(
        self,
        exchange_id: DecodedDatabaseIdField,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> dict[str, str]:
        """Delete a single chat exchange."""
        self.chat_manager.delete_exchange(trans, exchange_id)
        return {"message": "Deleted"}

    @router.put("/api/chat/exchanges/batch/delete", unstable=True)
    def batch_delete_exchanges(
        self,
        payload: ChatExchangeBatchDeletePayload,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> dict[str, str]:
        """Delete multiple chat exchanges."""
        count = self.chat_manager.delete_exchanges(trans, payload.ids)
        return {"message": f"Deleted {count} exchanges"}

    @router.put("/api/chat/{job_id}/feedback", unstable=True)
    def feedback(
        self,
        job_id: JobIdPathParam,
        feedback: int,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> int | None:
        """Provide feedback on the chatbot response."""
        job = self.job_manager.get_accessible_job(trans, job_id)
        chat_response = self.chat_manager.set_feedback_for_job(trans, job.id, feedback)
        return chat_response.messages[0].feedback

    @router.get("/api/chat/{workflow_id}/generate_report", unstable=True, dependencies=[LongRequest])
    async def generate_report(
        self,
        workflow_id: str = Path(..., description="Workflow ID to generate the report for"),
        version: int | None = Query(None, description="Version of the workflow"),
        instance: bool = Query(False, description="Whether the workflow_id is an instance ID"),
        trans: SessionRequestContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> WorkflowReportResponse:
        """Generate a report for the specified workflow."""
        ensure_llm_api_configured(self.config)
        if not HAS_AGENTS:
            raise ConfigurationError("AI agent system is not available.")
        assert WorkflowReportAgent is not None

        stored = self.workflow_manager.get_stored_accessible_workflow(trans, workflow_id, by_stored_id=not instance)
        if not stored:
            raise ObjectNotFound("Workflow not found.")

        workflow = stored.get_internal_version(version) if version is not None else stored.latest_workflow

        deps = self.agent_service.create_dependencies(trans, user)
        agent = WorkflowReportAgent(deps)

        try:
            response = await agent.generate_workflow_report(workflow)
        except ModelHTTPError as e:
            body_msg = e.body.get("message", str(e)) if isinstance(e.body, dict) else str(e)
            raise MessageException(f"AI model error ({e.status_code}): {body_msg}")
        except UnexpectedModelBehavior as e:
            raise MessageException(f"AI model returned an unexpected response: {e}")
        except Exception as e:
            raise MessageException(f"Failed to generate workflow report: {e}")

        if response.metadata.get("validation_error"):
            raise MessageException(response.content)
        if response.metadata.get("error"):
            raise MessageException(response.metadata.get("error"))
        return WorkflowReportResponse(
            report=response.content,
            total_tokens=response.metadata.get("total_tokens"),
            model=response.metadata.get("model"),
        )

    @router.put("/api/chat/exchange/{exchange_id}/feedback", unstable=True)
    def set_exchange_feedback(
        self,
        exchange_id: DecodedDatabaseIdField,
        feedback: int = Body(..., description="Feedback value: 0 for negative, 1 for positive"),
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> dict[str, Any]:
        """Set feedback for a general chat exchange."""
        chat_exchange = self.chat_manager.set_feedback_for_exchange(trans, exchange_id, feedback)
        return {
            "message": "Feedback saved",
            "feedback": chat_exchange.messages[0].feedback,
        }

    @router.get("/api/chat/exchange/{exchange_id}/messages", unstable=True)
    def get_exchange_messages(
        self,
        exchange_id: DecodedDatabaseIdField,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> list[dict[str, Any]]:
        """Get all messages for a specific chat exchange."""
        return self.chat_manager.get_exchange_messages(trans, exchange_id)

    @router.post("/api/chat/exchange", unstable=True)
    @limiter.limit(PLUGIN_CHAT_SAVE_RATE_LIMIT)
    def create_document_exchange(
        self,
        request: Request,
        payload: ChatExchangeSavePayload,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> ChatExchangeSaveResponse:
        """Save a chat plugin's conversation."""
        self._check_chat_plugin()
        exchange = self.chat_manager.save_document_chat(
            trans, payload.agent_type, [(turn.query, turn.response) for turn in payload.messages], payload.document
        )
        return ChatExchangeSaveResponse(id=exchange.id)

    @router.put("/api/chat/exchange/{exchange_id}", unstable=True)
    @limiter.limit(PLUGIN_CHAT_SAVE_RATE_LIMIT)
    def update_document_exchange(
        self,
        request: Request,
        exchange_id: DecodedDatabaseIdField,
        payload: ChatExchangeSavePayload,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> ChatExchangeSaveResponse:
        """Replace a chat plugin's conversation."""
        self._check_chat_plugin()
        exchange = self.chat_manager.save_document_chat(
            trans,
            payload.agent_type,
            [(turn.query, turn.response) for turn in payload.messages],
            payload.document,
            exchange_id=exchange_id,
        )
        return ChatExchangeSaveResponse(id=exchange.id)

    @router.get("/api/chat/exchange/{exchange_id}/document", unstable=True)
    def get_exchange_document(
        self,
        exchange_id: DecodedDatabaseIdField,
        trans: ProvidesUserContext = DependsOnTrans,
        user: User = DependsOnUser,
    ) -> ChatExchangeDocumentResponse:
        """Get a chat's plugin document."""
        exchange = self.chat_manager.get_document_chat(trans, exchange_id)
        return ChatExchangeDocumentResponse(id=exchange.id, document=exchange.document)

    def _check_chat_plugin(self) -> None:
        if not self.config.ai_chat_plugin:
            raise ConfigDoesNotAllowException("This Galaxy has no chat plugin to save chats for.")

    def _format_exchange_history(self, exchanges) -> list[ChatHistoryItemResponse]:
        """Convert a list of ChatExchange ORM objects into API response models."""
        history: list[ChatHistoryItemResponse] = []
        for exchange in exchanges:
            if not exchange.messages:
                continue
            message = exchange.messages[0]
            try:
                data = json.loads(message.message)
                agent_response_raw = data.get("agent_response")
                agent_response = AgentResponse(**agent_response_raw) if agent_response_raw else None
                history.append(
                    ChatHistoryItemResponse(
                        id=exchange.id,
                        query=data.get("query", "")[:CHAT_PREVIEW_LENGTH],
                        response=data.get("response", "")[:CHAT_PREVIEW_LENGTH],
                        agent_type=self.chat_manager.responder_agent_type(data),
                        agent_response=agent_response,
                        timestamp=message.create_time.isoformat() if message.create_time else None,
                        feedback=message.feedback,
                        message_count=len(exchange.messages),
                    )
                )
            except (json.JSONDecodeError, AttributeError):
                log.debug("Skipping malformed chat exchange %s", exchange.id)
        return history

    def _ensure_ai_configured(self):
        """Ensure AI is configured"""
        if self.config.ai_api_key is None:
            raise ConfigurationError("AI API key is not configured for this instance.")

    async def _get_ai_response(self, query: str, trans: ProvidesUserContext, context_type: str | None = None) -> str:
        """Get response from AI using pydantic-ai Agent"""
        system_prompt = self._get_system_prompt()
        username = trans.user.username if trans.user else "Anonymous User"

        try:
            # Use pydantic-ai Agent for the response
            model_name = f"openai:{self.config.ai_model}"
            full_system_prompt = f"{system_prompt}\n\nYou will address the user as {username}"
            agent: Agent[None, str] = Agent(model_name, system_prompt=full_system_prompt)

            # Get response from the agent (async)
            result = await agent.run(query)
            return result.output
        except UnexpectedModelBehavior as e:
            log.error(f"Unexpected model behavior: {e}")
            return "Sorry, there was an unexpected response from the AI model. Please try again."
        except Exception as e:
            log.error(f"Error using pydantic-ai Agent: {e}")
            # Try fallback to direct OpenAI if available
            if openai is not None:
                return await self._call_openai_directly(query, system_prompt, username)
            raise

    async def _call_openai_directly(self, query: str, system_prompt: str, username: str) -> str:
        """Direct OpenAI API call as fallback"""
        try:
            messages: list[dict[str, str]] = [
                {"role": "system", "content": system_prompt},
                {
                    "role": "system",
                    "content": f"You will address the user as {username}",
                },
                {"role": "user", "content": query},
            ]
            client = AsyncOpenAI()
            response = await client.chat.completions.create(
                model=self.config.ai_model,
                messages=messages,  # type: ignore[arg-type]
            )
            return response.choices[0].message.content or ""
        except openai.APIConnectionError:
            log.exception("OpenAI API Connection Error")
            raise ConfigurationError("An error occurred while connecting to OpenAI.")
        except openai.RateLimitError as e:
            # Rate limit exceeded
            log.exception(f"A 429 status code was received; OpenAI rate limit exceeded.: {e}")
            raise
        except Exception as e:
            log.error(f"Error calling OpenAI: {e}")
            raise ConfigurationError("An error occurred while communicating with the AI service.")

    def _get_system_prompt(self) -> str:
        """Get the system prompt for the AI"""
        return self.config.chat_prompts.get("tool_error", DEFAULT_PROMPT)

    async def _get_agent_response(
        self,
        query: str,
        agent_type: str,
        trans: SessionRequestContext,
        user: User,
        job=None,
        context: dict[str, Any] | None = None,
    ) -> str:
        """Get response using the new agent system (legacy method for compatibility)."""
        result = await self._get_agent_response_full(query, agent_type, trans, user, job, context)
        return result.content

    async def _get_agent_response_full(
        self,
        query: str,
        agent_type: str,
        trans: SessionRequestContext,
        user: User,
        job=None,
        context: dict[str, Any] | None = None,
    ) -> AgentResponse:
        """Get full agent response with metadata and suggestions."""
        # Prepare context - merge passed context with job context
        if context is None:
            context = {}
        if job:
            context["job_id"] = job.id
            context["tool_id"] = job.tool_id
            context["state"] = job.state

        # Use agent service for routing and execution
        return await self.agent_service.route_and_execute(
            query=query,
            trans=trans,
            user=user,
            context=context,
            agent_type=agent_type,
        )
