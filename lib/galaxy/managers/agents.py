"""Agent service layer for AI agent management."""

import logging
import math
from functools import partial
from typing import (
    Any,
)

import anyio
from pydantic_ai.exceptions import ModelHTTPError

from galaxy.agents import GalaxyAgentDependencies
from galaxy.agents.base import (
    AgentResponse as AgentResult,
    BaseGalaxyAgent,
)
from galaxy.agents.registry import AgentRegistry
from galaxy.agents.router import QueryRouterAgent
from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import TooManyRequestsException
from galaxy.managers.jobs import JobManager
from galaxy.model import User
from galaxy.schema.agents import AgentResponse
from galaxy.work.context import SessionRequestContext

log = logging.getLogger(__name__)


def provider_rate_limit(e: ModelHTTPError) -> TooManyRequestsException:
    """Galaxy's 429 for an inference provider's 429, keeping the provider's Retry-After."""
    error = TooManyRequestsException("The AI service is busy. Please try again in a minute.")
    error.retry_after = math.ceil(e.retry_after) if e.retry_after else None
    return error


async def _process(agent: BaseGalaxyAgent, query: str, context: dict[str, Any]) -> AgentResult:
    try:
        return await agent.process(query, context)
    except ModelHTTPError as e:
        if e.status_code != 429:
            raise
        log.warning(f"Inference provider rate-limited agent {agent.agent_type}: {e}")
        raise provider_rate_limit(e) from e


class AgentService:
    """Service layer for AI agent execution and routing."""

    def __init__(
        self,
        config: GalaxyAppConfiguration,
        job_manager: JobManager,
        registry: AgentRegistry,
    ):
        self.config = config
        self.job_manager = job_manager
        self.registry = registry

    def create_dependencies(self, trans: SessionRequestContext, user: User) -> GalaxyAgentDependencies:
        """Create agent dependencies for dependency injection."""
        toolbox = trans.app.toolbox if hasattr(trans, "app") and hasattr(trans.app, "toolbox") else None
        return GalaxyAgentDependencies(
            trans=trans,
            user=user,
            config=self.config,
            job_manager=self.job_manager,
            toolbox=toolbox,
            get_agent=self.registry.get_agent,
            get_capability_blurb=self.registry.get_capability_blurb,
        )

    async def execute_agent(
        self,
        agent_type: str,
        query: str,
        trans: SessionRequestContext,
        user: User,
        context: dict[str, Any] | None = None,
    ) -> AgentResponse:
        """Execute a specific agent and return response."""
        deps = self.create_dependencies(trans, user)

        if context is None:
            context = {}

        try:
            log.info(f"Executing {agent_type} agent for query: '{query[:100]}...'")
            # Agent setup reads prompts/capabilities and initializes provider
            # clients. Only inference belongs on the event loop.
            agent = await anyio.to_thread.run_sync(partial(self.registry.get_agent, agent_type, deps))
            response = await _process(agent, query, context)

            return AgentResponse(
                content=response.content,
                agent_type=response.agent_type,
                confidence=response.confidence,
                suggestions=response.suggestions,
                sources=response.sources,
                metadata=response.metadata,
                reasoning=response.reasoning,
            )
        except ValueError as e:
            log.warning(f"Unknown agent type {agent_type}, falling back to router: {e}")
            # Fallback to router for unknown agents - it handles general queries
            router = await anyio.to_thread.run_sync(partial(QueryRouterAgent, deps))
            response = await _process(router, query, context)
            metadata = response.metadata.copy()
            metadata["fallback"] = True
            metadata["original_agent_type"] = agent_type
            return AgentResponse(
                content=response.content,
                agent_type=response.agent_type,
                confidence=response.confidence,
                suggestions=response.suggestions,
                sources=response.sources,
                metadata=metadata,
                reasoning=response.reasoning,
            )
        except OSError as e:
            log.error(f"Network error executing agent {agent_type}: {e}")
            raise
        except RuntimeError as e:
            log.exception(f"Runtime error executing agent {agent_type}: {e}")
            raise

    async def route_and_execute(
        self,
        query: str,
        trans: SessionRequestContext,
        user: User,
        context: dict[str, Any] | None = None,
        agent_type: str = "auto",
    ) -> AgentResponse:
        """
        Execute query with automatic routing or specific agent.

        When agent_type is 'auto', the router agent handles the query directly,
        either answering it or using output functions to hand off to specialists.
        """
        if agent_type == "auto" and isinstance(context, dict) and context.get("page_id"):
            log.info("Routing to page_assistant for notebook context")
            return await self.execute_agent("page_assistant", query, trans, user, context)
        elif agent_type == "auto":
            # Router handles everything via output functions:
            # - Answers general questions directly
            # - Hands off to error_analysis for debugging
            # - Hands off to custom_tool for tool creation
            log.info(f"Processing query via router: '{query[:100]}...'")
            return await self.execute_agent("router", query, trans, user, context)
        else:
            # Explicit agent request - execute directly
            log.info(f"User explicitly requested agent: {agent_type}")
            return await self.execute_agent(agent_type, query, trans, user, context)

    def list_agents(self) -> list[str]:
        return self.registry.list_agents()

    def get_agent_info(self, agent_type: str) -> dict:
        return self.registry.get_agent_info(agent_type)
