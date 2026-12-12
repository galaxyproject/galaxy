"""
Query router agent that answers directly or hands off to specialists.

Uses pydantic-ai output functions to either:
- Answer general Galaxy questions directly (returns str)
- Hand off to error_analysis for job debugging
- Hand off to custom_tool for explicit tool creation requests
- Hand off to tool_recommendation for tool and IWC workflow discovery
- Hand off to gtn_training for tutorial and learning requests

Also exposes a small set of @agent.tool fast-path tools for read-only browsing
queries (list histories/workflows, get user info, get a history summary) so the
router can answer those directly without round-tripping through a specialist.
"""

import json
import logging
import re
import secrets
from functools import partial
from pathlib import Path
from typing import (
    Any,
)

import anyio
from pydantic import ValidationError
from pydantic_ai import (
    Agent,
    ModelRetry,
    RunContext,
    TextOutput,
    UnexpectedModelBehavior,
)

from galaxy.agents.operations import AgentOperationsManager
from galaxy.exceptions import (
    MalformedId,
    TooManyRequestsException,
)
from galaxy.schema.agents import ConfidenceLevel
from .base import (
    AgentResponse,
    AgentType,
    BaseGalaxyAgent,
    extract_result_content,
    GalaxyAgentDependencies,
    SourceCitation,
)

log = logging.getLogger(__name__)

_CODE_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def _is_written_out_handoff(text: str) -> bool:
    """A direct answer that is really a hand-off call the model wrote as JSON text."""
    stripped = text.strip()
    fenced = _CODE_FENCE.match(stripped)
    if fenced:
        stripped = fenced.group(1)
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    if set(parsed) == {"task"}:
        return True
    function = parsed.get("function")
    if isinstance(function, dict):
        function = function.get("name")
    called = parsed.get("tool") or parsed.get("name") or function or ""
    return isinstance(called, str) and ("hand_off_to_" in called or called.startswith("final_result"))


def _direct_answer(ctx: RunContext[GalaxyAgentDependencies], text: str) -> str:
    if _is_written_out_handoff(text):
        if ctx.retry >= ctx.max_retries:
            # Out of retries, pydantic-ai would fail the run and the user would be told the AI
            # service is down. Asking keeps the JSON from them and widens the next routing window.
            return json.dumps(
                {
                    "__clarification__": True,
                    "question": "I couldn't tell which specialist should take this. "
                    "Could you say a bit more about what you need?",
                    "options": [],
                }
            )
        raise ModelRetry(
            "You wrote a hand-off out as text. Call the hand_off_to_* function instead, "
            "or answer the user in plain prose."
        )
    return text


class QueryRouterAgent(BaseGalaxyAgent):
    """Router that answers queries directly or delegates to specialist agents."""

    agent_type = AgentType.ROUTER
    _handoff_context: dict[str, Any] | None = None

    # The current message drives routing, plus the most recent conversation turn(s) so an
    # elliptical follow-up ("what about a workflow for this?", or the answer to a clarifying
    # question -- "the second one") keeps its referent. Capped at ROUTING_HISTORY_TURNS:
    # forwarding the whole deep conversation degrades routing -- it biases the model toward
    # answering directly (the #22791 finding) -- but forwarding the last turn does not. It's
    # the whole turn, request and reply: a bare user message with no assistant reply reads as
    # a dangling/compound request and mis-routes. After a clarifying question the last turn is
    # just that question, so _routing_history widens to the clarification run and the turn
    # before it, which is where the subject was named. Specialists receive the (truncated)
    # conversation_history via the handoff context.
    ROUTING_HISTORY_TURNS = 1
    MAX_CLARIFICATION_TURNS = 3

    def __init__(self, deps: GalaxyAgentDependencies):
        # Marks handoffs this router actually serialized. The model can write
        # handoff-shaped JSON itself, and those must not carry "verified" sources.
        self._handoff_token = secrets.token_hex(16)
        super().__init__(deps)

    def _create_agent(self) -> Agent[GalaxyAgentDependencies, str]:
        # ``instructions`` rather than ``system_prompt``: pydantic-ai drops ``system_prompt`` from
        # any run given message_history, and every follow-up routes with some.
        model_name = self._get_agent_config("model", "")

        if "deepseek" in model_name.lower():
            return Agent(
                self._get_model(),
                deps_type=GalaxyAgentDependencies,
                instructions=self._get_simple_system_prompt(),
                retries=self._get_retries(),
            )

        error_handoff = self._create_error_analysis_handoff()
        tool_handoff = self._create_custom_tool_handoff()
        tool_rec_handoff = self._create_tool_recommendation_handoff()
        history_handoff = self._create_history_handoff()
        next_step_handoff = self._create_next_step_advisor_handoff()
        orchestrator_handoff = self._create_orchestrator_handoff()
        gtn_handoff = self._create_gtn_training_handoff()
        clarification_output = self._create_clarification_output()

        agent: Agent[GalaxyAgentDependencies, str] = Agent(
            self._get_model(),
            deps_type=GalaxyAgentDependencies,
            output_type=[
                error_handoff,
                tool_handoff,
                tool_rec_handoff,
                history_handoff,
                next_step_handoff,
                orchestrator_handoff,
                gtn_handoff,
                clarification_output,
                # Default: answer directly. gpt-oss sometimes writes a hand-off out as JSON
                # text instead of calling it; that gets retried rather than shown to the user.
                TextOutput(_direct_answer),
            ],
            instructions=self.get_system_prompt(),
            retries=self._get_retries(),
        )

        self._register_fast_path_tools(agent)
        return agent

    def _register_fast_path_tools(self, agent: Agent[GalaxyAgentDependencies, str]) -> None:
        """Register stateless read-only tools that the router can use directly.

        These are only for low-cost browsing queries that map to a single
        AgentOperationsManager call. Anything that needs domain reasoning,
        multi-step context building, or structured output should still hand
        off to the appropriate specialist.
        """

        def _ops(ctx: RunContext[GalaxyAgentDependencies]) -> AgentOperationsManager:
            return AgentOperationsManager(app=ctx.deps.trans.app, trans=ctx.deps.trans)

        @agent.tool
        async def list_histories(ctx: RunContext[GalaxyAgentDependencies], limit: int = 10) -> dict[str, Any]:
            """List the user's Galaxy histories (most recently updated first).

            Use this for browsing questions like "what histories do I have?" or
            "list my recent histories". Returns id, name, and summary metadata.
            For deeper analysis of a specific history, hand off to the history
            specialist instead.
            """
            ops = _ops(ctx)
            return await anyio.to_thread.run_sync(partial(ops.list_histories, limit=limit))

        @agent.tool
        async def get_history_summary(ctx: RunContext[GalaxyAgentDependencies], history_id: str) -> dict[str, Any]:
            """Get summary metadata for a single history (name, annotation, tags, counts).

            Use this for direct lookups when the user already has a history id.
            For interpretation of contents, methods sections, or workflow
            reconstruction, hand off to the history specialist.
            """
            ops = _ops(ctx)
            try:
                return await anyio.to_thread.run_sync(partial(ops.get_history_details, history_id))
            except MalformedId:
                return {"error": f"Invalid history_id '{history_id}'. Use list_histories to find a valid id."}

        @agent.tool
        async def list_workflows(ctx: RunContext[GalaxyAgentDependencies], filter: str = "") -> dict[str, Any]:
            """List the user's stored workflows, optionally filtered by a search string.

            Use this for "what workflows do I have?" style questions. The
            ``filter`` argument is passed to the workflow index search.
            """
            ops = _ops(ctx)
            search = filter or None
            return await anyio.to_thread.run_sync(partial(ops.list_workflows, search=search))

        @agent.tool
        async def search_workflows(
            ctx: RunContext[GalaxyAgentDependencies], query: str, limit: int = 10
        ) -> dict[str, Any]:
            """Search the user's local/shared Galaxy workflows by name or description.

            Use this for availability questions like "do I have an RNA-seq
            workflow?" or "find workflows for variant calling". Searches only
            local/shared workflows, not the public IWC catalog. For
            recommendations ("which workflow should I use?"), hand off to the
            tool/recommendation specialist instead.
            """
            ops = _ops(ctx)
            return await anyio.to_thread.run_sync(partial(ops.list_workflows, search=query, limit=limit))

        @agent.tool
        async def search_tools(ctx: RunContext[GalaxyAgentDependencies], query: str, limit: int = 10) -> dict[str, Any]:
            """Search the installed Galaxy toolbox by name/description for availability.

            Use this for "is FastQC installed?", "do we have BWA?", or "show me
            tools matching 'trim adapters'". Returns matching tools as id, name,
            description, version. For recommendations ("what tool should I use
            for my analysis?"), hand off to the tool_recommendation specialist
            instead.
            """
            ops = _ops(ctx)
            result = await anyio.to_thread.run_sync(partial(ops.search_tools, query))
            tools = result.get("tools", [])
            effective_limit = max(1, min(limit, 50)) if limit and limit > 0 else 10
            if len(tools) > effective_limit:
                result = {
                    **result,
                    "tools": tools[:effective_limit],
                    "count": effective_limit,
                    "truncated": True,
                }
            return result

        @agent.tool
        async def get_user_info(ctx: RunContext[GalaxyAgentDependencies]) -> dict[str, Any]:
            """Return the current authenticated user (id, email, username, admin flag).

            Use this when the user asks "who am I?", "what's my username?", or
            similar account-identity questions.
            """
            ops = _ops(ctx)
            return await anyio.to_thread.run_sync(ops.get_user)

        @agent.tool
        async def get_server_info(ctx: RunContext[GalaxyAgentDependencies]) -> dict[str, Any]:
            """Return Galaxy server metadata (version, brand, URL, capability flags).

            Use this when the user asks "what version of Galaxy is this?",
            "what's the server URL?", or about server-level capabilities like
            quotas / user creation / dataset purging.
            """
            ops = _ops(ctx)
            return await anyio.to_thread.run_sync(ops.get_server_info)

        @agent.tool
        async def list_file_source_templates(ctx: RunContext[GalaxyAgentDependencies]) -> dict[str, Any]:
            """List the catalog of remote data repository plugins Galaxy supports.

            Use this when the user asks about uploading to, exporting to, or
            connecting a remote repository (Omero, Dropbox, S3, Zenodo,
            Invenio, Google Drive, etc.) -- the result confirms whether that
            target is supported and surfaces its template id for the
            configure-then-export flow. Returns plugin templates only; for
            the user's already-configured connections use
            ``list_user_file_sources``.
            """
            ops = _ops(ctx)
            return await anyio.to_thread.run_sync(ops.list_file_source_templates)

        @agent.tool
        async def list_user_file_sources(ctx: RunContext[GalaxyAgentDependencies]) -> dict[str, Any]:
            """List the remote-repository file source instances the user has configured.

            Use this when the user asks "what file sources do I have set up?"
            or needs to reference a specific configured connection (by name or
            uuid) -- e.g. when picking an Omero instance to export to. Returns
            only this user's instances. For the catalog of plugin templates
            available to configure, use ``list_file_source_templates``.
            """
            ops = _ops(ctx)
            return await anyio.to_thread.run_sync(ops.list_user_file_sources)

    # Display order for the "what can you do" capability list. Only agents enabled in
    # this deployment (and that define a capability_blurb) are listed -- so the answer
    # never advertises a specialist that's turned off and would error on handoff.
    # ROUTER, PAGE_ASSISTANT, and WORKFLOW_REPORT are intentionally absent: they define
    # no user-facing capability_blurb (the router isn't a specialist; the others aren't
    # reachable from this surface), so they never belong in this answer.
    _CAPABILITY_DISPLAY_ORDER = (
        AgentType.TOOL_RECOMMENDATION,
        AgentType.HISTORY,
        AgentType.GTN_TRAINING,
        AgentType.ERROR_ANALYSIS,
        AgentType.ORCHESTRATOR,
        AgentType.CUSTOM_TOOL,
    )

    def _capabilities_section(self) -> str:
        """Render markdown bullets for the specialist capabilities enabled here."""
        get_blurb = self.deps.get_capability_blurb
        if get_blurb is None:
            return ""
        bullets = []
        for agent_type in self._CAPABILITY_DISPLAY_ORDER:
            blurb = get_blurb(agent_type)
            if blurb:
                bullets.append(f"- {blurb}")
        return "\n".join(bullets)

    def get_system_prompt(self) -> str:
        prompt_path = Path(__file__).parent / "prompts" / "router.md"
        # Strip any leading whitespace a markdown formatter may have added before the
        # placeholder (prettier indents it under the preceding list item) so the injected
        # bullets align at the list's top level. lambda replacement avoids backslash escapes.
        section = self._capabilities_section()
        return re.sub(r"[ \t]*\{\{CAPABILITIES\}\}", lambda _m: section, prompt_path.read_text())

    def _serialize_handoff(self, response: AgentResponse, target_agent: str) -> str:
        """Wrap a delegated agent's response in JSON to pass through the router's output function."""
        return json.dumps(
            {
                "__handoff__": True,
                "content": response.content,
                "agent_type": response.agent_type,
                "confidence": (
                    response.confidence.value if hasattr(response.confidence, "value") else response.confidence
                ),
                "metadata": response.metadata,
                "suggestions": [
                    s.model_dump() if hasattr(s, "model_dump") else s for s in (response.suggestions or [])
                ],
                "sources": [s.model_dump() for s in response.sources],
                "handoff_token": self._handoff_token,
                "handoff_info": {
                    "source_agent": self.agent_type,
                    "target_agent": target_agent,
                },
            }
        )

    async def _execute_handoff(
        self,
        ctx: RunContext[GalaxyAgentDependencies],
        agent_type: str,
        input_text: str,
        target_agent: str | None = None,
    ) -> str:
        """Execute a handoff to a specialist agent."""
        handoff_target = target_agent or agent_type
        log.info(f"Router handing off to {handoff_target}: '{input_text[:100]}...'")
        try:
            agent = await anyio.to_thread.run_sync(partial(ctx.deps.get_agent, agent_type, ctx.deps))
            handoff_context = self._handoff_context.copy() if self._handoff_context else {}
            response = await agent.process(input_text, handoff_context)
            return self._serialize_handoff(response, handoff_target)
        except ValueError as e:
            log.warning(f"{handoff_target} handoff unavailable: {e}")
            return (
                f"The '{handoff_target}' agent is not available in this Galaxy configuration. "
                "Please try a different request or contact your administrator."
            )
        except TooManyRequestsException as e:
            log.info(f"{handoff_target} handoff refused: {e}")
            return f"The '{handoff_target}' agent cannot run now: {e}"
        except OSError as e:
            log.error(f"{handoff_target} handoff failed: {e}")
            return f"I encountered an issue ({type(e).__name__}). Please try again or contact support."

    def _create_error_analysis_handoff(self):
        async def hand_off_to_error_analysis(
            ctx: RunContext[GalaxyAgentDependencies],
            task: str,
        ) -> str:
            """Route to error analysis agent for debugging job failures, tool errors, and crash analysis.

            Use this when the user:
            - Has a failed job with error messages or exit codes
            - Is asking about stderr/stdout from a tool run
            - Needs help understanding why a tool crashed
            - Shows error logs they want explained

            Args:
                task: Description of the error or debugging task to analyze
            """
            return await self._execute_handoff(ctx, AgentType.ERROR_ANALYSIS, task)

        return hand_off_to_error_analysis

    def _create_custom_tool_handoff(self):
        async def hand_off_to_custom_tool(
            ctx: RunContext[GalaxyAgentDependencies],
            request: str,
        ) -> str:
            """Route to custom tool agent for explicit Galaxy tool creation requests.

            Use this ONLY when the user explicitly:
            - Asks to CREATE, BUILD, or MAKE a new Galaxy tool
            - Wants to WRAP a command-line tool for Galaxy
            - Requests generating a tool definition (XML/YAML)

            Do NOT use for:
            - Tool discovery ("what tool does X?")
            - Tool usage help ("how do I run BWA?")

            Args:
                request: Description of the tool to create
            """
            return await self._execute_handoff(ctx, AgentType.CUSTOM_TOOL, request)

        return hand_off_to_custom_tool

    def _create_tool_recommendation_handoff(self):
        async def hand_off_to_tool_recommendation(
            ctx: RunContext[GalaxyAgentDependencies],
            query: str,
        ) -> str:
            """Route to tool recommendation agent for finding Galaxy tools and IWC workflows.

            Use this when the user:
            - Asks what tool to use for a task ("what tool aligns reads?")
            - Wants to find tools for a specific analysis type
            - Needs help discovering available tools
            - Asks "is there a tool that does X?"
            - Asks to import or find a workflow from IWC for an analysis (it searches IWC and surfaces an import action)

            Do NOT use for:
            - How to USE a specific tool (answer directly)
            - Creating NEW tools (use hand_off_to_custom_tool)
            - Job errors (use hand_off_to_error_analysis)

            Args:
                query: The tool or workflow discovery question
            """
            return await self._execute_handoff(ctx, AgentType.TOOL_RECOMMENDATION, query)

        return hand_off_to_tool_recommendation

    def _create_history_handoff(self):
        async def hand_off_to_history_agent(
            ctx: RunContext[GalaxyAgentDependencies],
            request: str,
        ) -> str:
            """Route to history agent for questions about Galaxy histories, datasets, and results.

            Use this when the user:
            - Asks to summarize or describe their history or analysis
            - Wants to know what they did in their analysis
            - Asks for a methods section for publication
            - Wants to understand the workflow or steps in a history
            - Asks about tools used, inputs, or outputs in their analysis
            - Mentions "my history", "my analysis", or similar
            - Asks about specific datasets or outputs ("is this result good?", "what does this dataset mean?")
            - Wants to know what's in their history
            - Asks about data quality or result interpretation

            Examples:
            - "Summarize my history"
            - "What analysis did I do?"
            - "Generate a methods section"
            - "What tools did I use?"
            - "Describe my RNA-seq analysis"
            - "Is the last dataset in my history a good result?"
            - "What does this output mean?"
            - "What's in my history?"

            Args:
                request: The user's request about their history/analysis
            """
            return await self._execute_handoff(ctx, AgentType.HISTORY, request)

        return hand_off_to_history_agent

    def _create_next_step_advisor_handoff(self):
        async def hand_off_to_next_step_advisor(
            ctx: RunContext[GalaxyAgentDependencies],
            request: str,
        ) -> str:
            """Orchestrate multiple agents to provide next-step advice and recommendations.

            Use this when the user:
            - Asks "what should I do next?" or "what's a good next step?"
            - Says "given my history/analysis, what should I..."
            - Wants suggestions or recommendations based on their current work
            - Asks for tutorials or learning resources related to their analysis
            - Needs guidance on continuing their workflow

            Args:
                request: The user's request about next steps or recommendations
            """
            return await self._execute_handoff(ctx, AgentType.ORCHESTRATOR, request, "next_step_advisor")

        return hand_off_to_next_step_advisor

    def _create_orchestrator_handoff(self):
        async def hand_off_to_orchestrator(
            ctx: RunContext[GalaxyAgentDependencies],
            request: str,
        ) -> str:
            """Route to orchestrator for queries requiring multiple agents to work together.

            Use this when the user's query explicitly requires multiple capabilities:
            - "Summarize my history AND suggest what tool to use next" (history + tool_recommendation)
            - "Debug this error AND suggest what to try next" (error_analysis + history)
            - "Analyze my workflow AND suggest improvements" (multiple agents)
            - Any request with "and" connecting distinct capabilities

            Do NOT use for single-capability queries - use the specific handoff instead.

            Args:
                request: The user's multi-faceted request
            """
            return await self._execute_handoff(ctx, AgentType.ORCHESTRATOR, request)

        return hand_off_to_orchestrator

    def _create_gtn_training_handoff(self):
        async def hand_off_to_gtn_training(
            ctx: RunContext[GalaxyAgentDependencies],
            query: str,
        ) -> str:
            """Route to GTN training agent for tutorial searches and learning guidance.

            Use this when the user:
            - Asks how to perform a specific type of analysis (RNA-seq, variant calling, etc.)
            - Wants to learn how to use Galaxy or specific tools
            - Is looking for tutorials, training materials, or learning resources
            - Asks about best practices for an analysis workflow
            - Wants step-by-step guidance for a bioinformatics task

            Args:
                query: The user's question about training, tutorials, or how to do analysis
            """
            return await self._execute_handoff(ctx, AgentType.GTN_TRAINING, query)

        return hand_off_to_gtn_training

    def _create_clarification_output(self):
        async def ask_for_clarification(
            ctx: RunContext[GalaxyAgentDependencies],
            question: str,
            options: list[str] | None = None,
        ) -> str:
            """Ask the user ONE concise clarifying question when the request is too ambiguous
            or underspecified to route or answer confidently.

            Use this ONLY when you are genuinely uncertain, e.g.:
            - The message names no analysis, tool, dataset, or goal ("Can you help with my data?")
            - A failure is reported with no error text, exit code, or tool name ("It keeps failing"),
              and no earlier turn you were given names the failed job or tool
            - The intent could plausibly mean several different things -- a tool, a tutorial,
              usage help, or debugging ("I need help with variant calling")
            - A follow-up's referent cannot be resolved even from the recent turn provided, and
              you'd be answering it yourself -- a specialist's task (diagnosing a failed job,
              looking through the history) gets handed off, since specialists see more of the
              conversation than you do

            Do NOT use this when the current message is clear enough to route or answer on its
            own -- a confident route or answer is always better than an unnecessary question.

            Args:
                question: the single concise clarifying question to ask the user
                options: optional 2-4 short answers the user can pick from (e.g.
                    ["Tool recommendation", "Tutorial"]); rendered as quick-reply buttons
            """
            return json.dumps({"__clarification__": True, "question": question, "options": options or []})

        return ask_for_clarification

    @staticmethod
    def _turn_start_indices(full_history: list) -> list[int]:
        """Indices in ``full_history`` where a new user turn begins (a user-prompt part)."""

        def _is_turn_start(message: Any) -> bool:
            return any(getattr(part, "part_kind", "") == "user-prompt" for part in getattr(message, "parts", ()))

        return [i for i, message in enumerate(full_history) if _is_turn_start(message)]

    def _routing_history(self, full_history: list | None, clarification_turns: int = 0) -> list | None:
        """The most recent ``ROUTING_HISTORY_TURNS`` turn(s) of ``full_history``, or None when
        capped to 0 or there's no history. See ``ROUTING_HISTORY_TURNS`` for the rationale.

        When the last ``clarification_turns`` turns were clarifying questions, the window widens
        to the whole run plus the turn before it: the subject may be named there or in the
        request that started the run, and each answer narrows it. Only the last
        ``MAX_CLARIFICATION_TURNS`` of a longer run are kept (alongside the request that started it
        and the turn before it) so it can't turn back into full-history routing.
        """
        if not full_history or self.ROUTING_HISTORY_TURNS <= 0:
            return None
        turn_starts = self._turn_start_indices(full_history)
        if not turn_starts:
            return None
        if clarification_turns > self.MAX_CLARIFICATION_TURNS and len(turn_starts) >= clarification_turns:
            # Past the cap, keep where the subject gets named -- the turn the run followed, if any,
            # and the request that started the run -- and only the most recent clarifications, so
            # the subject stays in view without the window growing with the run.
            run_start = len(turn_starts) - clarification_turns
            opening = full_history[turn_starts[max(run_start - 1, 0)] : turn_starts[run_start + 1]]
            return opening + full_history[turn_starts[-self.MAX_CLARIFICATION_TURNS] :]
        window_turns = self.ROUTING_HISTORY_TURNS
        if clarification_turns > 0:
            window_turns = max(window_turns, min(clarification_turns, self.MAX_CLARIFICATION_TURNS) + 1)
        if len(turn_starts) <= window_turns:
            return full_history
        return full_history[turn_starts[-window_turns] :]

    async def process(self, query: str, context: dict[str, Any] | None = None) -> AgentResponse:
        validation_error = self._validate_query(query)
        if validation_error:
            return self._validation_error_response(validation_error)

        try:
            full_history = self._extract_message_history(context)
            # Route on the current message plus the most recent turn(s) (see ROUTING_HISTORY_TURNS),
            # widened over any run of clarifying questions.
            clarification_turns = (context or {}).get("clarification_turns") or 0
            message_history = self._routing_history(full_history, clarification_turns)
            if message_history:
                log.info(f"Router: routing on the current message plus recent turns ({len(message_history)} msgs)")
            elif full_history:
                log.info(f"Router: routing on the current message, withholding {len(full_history)} history messages")
            else:
                log.info("Router: processing query with no conversation history")

            previous_handoff_context = self._handoff_context
            self._handoff_context = context.copy() if context else {}
            try:
                # Fold the active interface context (the tool/dataset/etc. the user is
                # viewing) into the prompt for queries the router answers directly --
                # history rides the separate message_history channel, so strip it here.
                prompt = self._prepare_prompt(query, self._strip_history_from_context(context or {}))
                result = await self._run_with_retry(prompt, message_history=message_history)
            finally:
                self._handoff_context = previous_handoff_context
            content = extract_result_content(result)

            try:
                parsed = json.loads(content)
                if parsed.get("__clarification__"):
                    return AgentResponse(
                        content=parsed.get("question", content),
                        confidence=ConfidenceLevel.MEDIUM,
                        agent_type="clarification",
                        metadata={"method": "clarification", "options": parsed.get("options", [])},
                    )
                if parsed.get("__handoff__"):
                    metadata = parsed.get("metadata", {})
                    if parsed.get("handoff_info"):
                        metadata["handoff_info"] = parsed["handoff_info"]
                    return AgentResponse(
                        content=parsed["content"],
                        confidence=ConfidenceLevel(parsed.get("confidence", "medium")),
                        agent_type=parsed.get("agent_type", self.agent_type),
                        suggestions=parsed.get("suggestions", []),
                        sources=(
                            [SourceCitation(**s) for s in parsed.get("sources", [])]
                            if parsed.get("handoff_token") == self._handoff_token
                            else []
                        ),
                        metadata=metadata,
                    )
            except (json.JSONDecodeError, TypeError, KeyError, ValidationError) as e:
                log.debug(f"Router: Response not a handoff/clarification (parse failed: {e}), treating as direct")

            return self._build_response(
                content=content,
                confidence=ConfidenceLevel.HIGH,
                method="output_function",
                result=result,
                query=query,
            )

        except (UnexpectedModelBehavior, OSError, ValueError) as e:
            log.warning(f"Router agent error, using fallback: {e}")
            return self._handle_fallback(query, context, str(e))

    def _handle_fallback(self, query: str, context: dict[str, Any] | None, error_msg: str) -> AgentResponse:
        query_lower = query.lower()

        # Citation requests can be answered without AI
        if any(phrase in query_lower for phrase in ["cite galaxy", "citation", "reference"]):
            return self._build_response(
                content="""To cite Galaxy, please use: Nekrutenko, A., et al. (2024). The Galaxy platform for accessible, reproducible, and collaborative data analyses: 2024 update. Nucleic Acids Research. https://doi.org/10.1093/nar/gkae410

For specific tools, please also cite the individual tool publications.""",
                confidence=ConfidenceLevel.HIGH,
                method="fallback",
                query=query,
                fallback=True,
                agent_data={"reason": "citation_request"},
            )

        return self._build_response(
            content="The AI service is currently unavailable. Please try again in a moment. "
            "In the meantime, you can browse the Galaxy Training Network "
            "(https://training.galaxyproject.org/) for tutorials and documentation.",
            confidence=ConfidenceLevel.LOW,
            method="fallback",
            query=query,
            fallback=True,
            error=error_msg,
        )

    def _get_simple_system_prompt(self) -> str:
        # Fallback prompt for models that can't do tool calling (e.g. DeepSeek): this
        # router has no handoffs and no read-only lookup tools, so it can ONLY hold a
        # conversation. Keep the prompt honest about that -- it must not imply it can
        # inspect the user's Galaxy or perform actions, since it genuinely cannot.
        return """You are Galaxy's AI assistant. You ONLY answer questions about the Galaxy platform, Galaxy tools, and scientific data analysis (genomics, proteomics, bioinformatics, etc.).

On this connection you can only hold a conversation: you answer questions and guide the user from your own knowledge -- explaining how Galaxy and its tools work, interpreting error messages they paste in, and recommending analysis approaches. You cannot look anything up in their Galaxy (you can't list or read their histories, workflows, datasets, or installed tools), you cannot run tools, jobs, or workflows, you cannot upload data, and you cannot change any settings. When something needs their data or an action, explain how they can do it themselves in Galaxy or point them to the Galaxy Training Network (https://training.galaxyproject.org/).

CRITICAL: Never guess or make up information. Never fabricate tool names, parameters, or scientific claims. If you don't know something, say so -- it is better to admit uncertainty than to provide incorrect information.

If asked what you can do, describe only this: answering questions about Galaxy, tool usage, and bioinformatics, and guiding the user through how to do things themselves. Do not claim to inspect their data, run anything, or build tools for them.

For off-topic questions (general coding, non-scientific topics), politely explain that you can only help with Galaxy and scientific analysis."""

    def _get_fallback_content(self) -> str:
        return (
            "I'm having trouble processing your request. Please try again or check the Galaxy documentation for help."
        )
