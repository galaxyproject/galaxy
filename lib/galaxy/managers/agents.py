"""Agent service layer for AI agent management."""

import logging
from functools import partial
from typing import (
    Any,
)

import anyio

from galaxy.agents import (
    AgentType,
    CustomToolAgent,
    GalaxyAgentDependencies,
)
from galaxy.agents.registry import AgentRegistry
from galaxy.agents.router import QueryRouterAgent
from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.managers.jobs import JobManager
from galaxy.model import User
from galaxy.schema.agents import (
    AgentResponse,
    CustomToolEditRequest,
    CustomToolEditResponse,
)
from galaxy.work.context import SessionRequestContext

log = logging.getLogger(__name__)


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
            container_allowlist=trans.app.dynamic_tool_manager.container_allowlist,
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
            response = await agent.process(query, context)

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
            response = await router.process(query, context)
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

    async def edit_custom_tool(
        self, request: CustomToolEditRequest, trans: SessionRequestContext, user: User
    ) -> CustomToolEditResponse:
        """Have the custom tool agent edit the tool source in ``request``.

        Refused when this server has no custom tool agent that can edit. Nothing from the request is logged.
        """
        unavailable = "Editing custom tools with AI is not available on this Galaxy server."
        deps = self.create_dependencies(trans, user)
        # A disabled agent is never registered, and asking for it would raise the ValueError that a
        # misconfigured model raises too. That one is the server's fault and is left to surface.
        if not self.registry.is_registered(AgentType.CUSTOM_TOOL):
            raise ConfigDoesNotAllowException(unavailable)
        # Agent setup reads prompts/capabilities and initializes provider
        # clients. Only inference belongs on the event loop.
        agent = await anyio.to_thread.run_sync(partial(self.registry.get_agent, AgentType.CUSTOM_TOOL, deps))
        # A registry of canned answers hands out an agent that cannot edit.
        if not isinstance(agent, CustomToolAgent):
            raise ConfigDoesNotAllowException(unavailable)
        return await agent.edit(request)

    def list_agents(self) -> list[str]:
        return self.registry.list_agents()

    def get_agent_info(self, agent_type: str) -> dict:
        return self.registry.get_agent_info(agent_type)
