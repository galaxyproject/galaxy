"""
Tool recommendation agent for suggesting appropriate Galaxy tools.

Despite the historical name, this agent recommends both atomic Galaxy tools
and end-to-end IWC workflows. Atomic asks ("which tool sorts a BAM?") still
get a tool back; analysis-shaped asks ("RNA-seq from FASTQ to differential
expression") get a workflow back.
"""

import asyncio
import logging
import re
from pathlib import Path
from typing import (
    Any,
)

from pydantic import (
    BaseModel,
)
from pydantic_ai import Agent
from pydantic_ai.tools import RunContext

from galaxy.schema.agents import ConfidenceLevel
from galaxy.workflow import iwc
from .base import (
    ActionSuggestion,
    ActionType,
    AgentResponse,
    AgentType,
    BaseGalaxyAgent,
    ConfidenceLiteral,
    extract_result_content,
    extract_structured_output,
    GalaxyAgentDependencies,
    normalize_llm_text,
)

log = logging.getLogger(__name__)


def _iwc_search(query: str, limit: int) -> list[dict[str, Any]]:
    workflows = iwc.all_workflows(iwc.fetch_manifest())
    return iwc.search_workflows(workflows, query, limit=limit)


def _iwc_details(trs_id: str) -> dict[str, Any] | None:
    workflows = iwc.all_workflows(iwc.fetch_manifest())
    for wf in workflows:
        if wf.get("trsID") == trs_id:
            return iwc.enrich_workflow(wf, include_full_readme=False)
    return None


class SimplifiedToolRecommendationResult(BaseModel):
    """Tool recommendation result using simple types for local LLM compatibility."""

    primary_tools: list[dict[str, Any]] = []
    alternative_tools: list[dict[str, Any]] = []
    recommended_workflows: list[dict[str, Any]] = []
    workflow_suggestion: str | None = None
    parameter_guidance: dict[str, Any] = {}
    confidence: ConfidenceLiteral
    reasoning: str
    search_keywords: list[str] = []


class ToolRecommendationAgent(BaseGalaxyAgent):
    """Agent for recommending Galaxy tools based on user requirements."""

    agent_type = AgentType.TOOL_RECOMMENDATION
    capability_blurb = "Find Galaxy tools or IWC workflows that fit a task you describe."

    # The model can keep re-searching tools and workflows long after it has
    # enough to recommend from. Left unbounded it eventually trips pydantic-ai's
    # default request_limit (50) and the whole turn errors out. Cap the number of
    # data-gathering tool calls and, once spent, hand back a terminal instruction
    # so the model produces its recommendation from what it already found.
    MAX_TOOL_CALLS = 8
    # Name the search tools to avoid rather than saying "no tools" -- the
    # structured recommendation is itself delivered via an output tool call, so a
    # blanket "no tools" instruction makes the model emit prose that fails
    # structured-output validation.
    _TOOL_BUDGET_MESSAGE = (
        "SEARCH BUDGET REACHED. You already have enough information to recommend. "
        "Do NOT call search_galaxy_tools, get_galaxy_tool_details, "
        "get_galaxy_tool_categories, search_iwc_workflows, or "
        "get_iwc_workflow_details again. Produce your final structured "
        "recommendation now from the tools and workflows already found above. If "
        "nothing is a strong match, say so and recommend the closest option."
    )

    def __init__(self, deps: GalaxyAgentDependencies):
        super().__init__(deps)
        self._tool_calls = 0

    def _charge_tool_budget(self) -> str | None:
        """Count a data-gathering tool call; once over budget return a stop
        message instead of more data so the model recommends from what it has."""
        self._tool_calls += 1
        if self._tool_calls > self.MAX_TOOL_CALLS:
            return self._TOOL_BUDGET_MESSAGE
        return None

    def _create_agent(self) -> Agent[GalaxyAgentDependencies, Any]:
        if self._supports_structured_output():
            agent = Agent(
                self._get_model(),
                deps_type=GalaxyAgentDependencies,
                output_type=SimplifiedToolRecommendationResult,
                system_prompt=self.get_system_prompt(),
                retries=self._get_retries(),
            )
        else:
            agent = Agent(
                self._get_model(),
                deps_type=GalaxyAgentDependencies,
                system_prompt=self._get_simple_system_prompt(),
                retries=self._get_retries(),
            )

        @agent.tool
        async def search_galaxy_tools(ctx: RunContext[GalaxyAgentDependencies], query: str) -> str:
            """Search Galaxy's toolbox for tools matching a query.

            Use this to find real tool IDs for tools you want to recommend.
            Returns tool id, name, description, and category for matching tools.
            """
            over_budget = self._charge_tool_budget()
            if over_budget:
                return over_budget
            results = await self.search_tools(query)
            if not results:
                return f"No tools found matching '{query}'"

            formatted = []
            for tool in results[:10]:
                formatted.append(
                    f"- ID: {tool['id']}, Name: {tool['name']}, Description: {tool['description'][:100]}..."
                )
            return f"Found {len(results)} tools:\n" + "\n".join(formatted)

        @agent.tool
        async def get_galaxy_tool_details(ctx: RunContext[GalaxyAgentDependencies], tool_id: str) -> str:
            """Get detailed information about a specific Galaxy tool.

            Use this after searching to get more details about a tool you want to recommend,
            including input/output formats, version, and requirements.
            """
            over_budget = self._charge_tool_budget()
            if over_budget:
                return over_budget
            details = await self.get_tool_details(tool_id)
            if "error" in details:
                return f"Error: {details['error']}"

            lines = [
                f"Tool: {details['name']} (ID: {details['id']})",
                f"Version: {details.get('version', 'unknown')}",
                f"Description: {details.get('description', 'No description')}",
                f"Category: {details.get('category', 'Uncategorized')}",
            ]
            if details.get("requirements"):
                lines.append(f"Requirements: {', '.join(details['requirements'])}")
            if details.get("inputs"):
                input_strs = [f"{i['name']} ({i['type']})" for i in details["inputs"][:5]]
                lines.append(f"Inputs: {', '.join(input_strs)}")
            if details.get("outputs"):
                output_strs = [f"{o['name']} ({o['format']})" for o in details["outputs"][:5]]
                lines.append(f"Outputs: {', '.join(output_strs)}")
            return "\n".join(lines)

        @agent.tool
        async def get_galaxy_tool_categories(ctx: RunContext[GalaxyAgentDependencies]) -> str:
            """Get list of tool categories available on this Galaxy server.

            Use this to understand what kinds of tools are available before searching.
            """
            over_budget = self._charge_tool_budget()
            if over_budget:
                return over_budget
            categories = await self.get_tool_categories()
            if not categories:
                return "No tool categories found"
            return "Available tool categories:\n" + "\n".join(f"- {cat}" for cat in categories)

        @agent.tool
        async def search_iwc_workflows(ctx: RunContext[GalaxyAgentDependencies], query: str, limit: int = 5) -> str:
            """Search the IWC (Intergalactic Workflows Commission) catalog for workflows.

            Use this when the user is asking for a multi-step analysis (e.g. "run
            an RNA-seq pipeline", "variant calling from FASTQ") rather than a
            single tool. Returns ranked workflow entries with trsID, name,
            description, step count, and the tools each workflow uses.
            """
            over_budget = self._charge_tool_budget()
            if over_budget:
                return over_budget
            results = await self.search_iwc_workflows(query, limit=limit)
            if not results:
                return f"No IWC workflows found matching '{query}'"
            lines = [f"Found {len(results)} IWC workflows for '{query}':"]
            for wf in results:
                lines.append(
                    f"- trsID: {wf['trsID']}, name: {wf['name']}, steps: {wf['step_count']}, "
                    f"tools: {', '.join(wf.get('tools_used', [])[:6])}, "
                    f"description: {(wf.get('description') or '')[:160]}"
                )
            return "\n".join(lines)

        @agent.tool
        async def get_iwc_workflow_details(ctx: RunContext[GalaxyAgentDependencies], trs_id: str) -> str:
            """Fetch the full enriched IWC entry for a single workflow.

            Use after search_iwc_workflows to get the complete tool list,
            authors, categories, and readme summary before recommending.
            """
            over_budget = self._charge_tool_budget()
            if over_budget:
                return over_budget
            details = await self.get_iwc_workflow_details(trs_id)
            if details is None:
                return f"No IWC workflow found with trsID {trs_id}"
            lines = [
                f"Name: {details.get('name')}",
                f"trsID: {details.get('trsID')}",
                f"Steps: {details.get('step_count')}",
                f"Tags: {', '.join(details.get('tags', []))}",
                f"Categories: {', '.join(details.get('categories', []))}",
                f"Tools used: {', '.join(details.get('tools_used', []))}",
                f"Description: {details.get('description', '')}",
                f"Readme: {details.get('readme_summary', '')}",
            ]
            return "\n".join(lines)

        return agent

    def get_system_prompt(self) -> str:
        prompt_path = Path(__file__).parent / "prompts" / "tool_recommendation.md"
        return prompt_path.read_text()

    async def search_tools(self, query: str) -> list[dict[str, Any]]:
        if not self.deps.toolbox:
            log.warning("Toolbox not available in agent dependencies")
            return []

        try:
            panel_view = self.deps.config.default_panel_view or "default"
            toolbox_search = self.deps.trans.app.toolbox_search
            tool_ids = toolbox_search.search(query, panel_view, self.deps.config)

            tools = []
            for tool_id in tool_ids[:20]:
                tool = self.deps.toolbox.get_tool(tool_id)
                if tool and not tool.hidden and tool.allow_user_access(self.deps.user, attempting_access=False):
                    tools.append(
                        {
                            "id": tool.id,
                            "name": tool.name,
                            "description": tool.description or "",
                            "category": tool.get_panel_section()[1] or "",
                        }
                    )

            return tools

        except (AttributeError, KeyError, TypeError) as e:
            log.warning(f"Error searching tools: {e}")
            return []

    async def get_tool_details(self, tool_id: str) -> dict[str, Any]:
        if not self.deps.toolbox:
            return {"id": tool_id, "error": "Toolbox not available"}

        try:
            tool = self.deps.toolbox.get_tool(tool_id)
            if not tool or not tool.allow_user_access(self.deps.user, attempting_access=False):
                return {"id": tool_id, "error": "Tool not found"}
            tool = self.deps.toolbox.materialize_tool(tool, reason="detail")

            details: dict[str, Any] = {
                "id": tool.id,
                "name": tool.name,
                "version": tool.version,
                "description": tool.description or "",
                "category": tool.get_panel_section()[1] or "",
                "requirements": [str(r) for r in tool.requirements] if hasattr(tool, "requirements") else [],
            }

            if hasattr(tool, "inputs"):
                details["inputs"] = []
                for input_name, input_param in tool.inputs.items():
                    if hasattr(input_param, "type"):
                        details["inputs"].append(
                            {
                                "name": input_name,
                                "type": input_param.type,
                                "label": getattr(input_param, "label", input_name),
                            }
                        )

            if hasattr(tool, "outputs"):
                details["outputs"] = []
                for output_name, output_param in tool.outputs.items():
                    details["outputs"].append(
                        {
                            "name": output_name,
                            "format": getattr(output_param, "format", "unknown"),
                        }
                    )

            return details

        except (AttributeError, KeyError, TypeError) as e:
            log.warning(f"Error getting tool details for {tool_id}: {e}")
            return {"id": tool_id, "error": str(e)}

    async def search_iwc_workflows(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Search the IWC manifest. Network-bound on cache miss; runs in a thread."""
        try:
            return await asyncio.to_thread(_iwc_search, query, limit)
        except (OSError, ValueError) as e:
            log.warning(f"IWC search failed for query={query!r}: {e}")
            return []

    async def get_iwc_workflow_details(self, trs_id: str) -> dict[str, Any] | None:
        """Fetch one workflow from the IWC manifest, fully enriched."""
        try:
            return await asyncio.to_thread(_iwc_details, trs_id)
        except (OSError, ValueError) as e:
            log.warning(f"IWC details lookup failed for {trs_id!r}: {e}")
            return None

    async def get_tool_categories(self) -> list[str]:
        if not self.deps.toolbox:
            log.warning("Toolbox not available in agent dependencies")
            return []

        try:
            categories: set[str] = set()
            for _tool_id, tool in self.deps.toolbox.tools():
                if tool and not tool.hidden and tool.allow_user_access(self.deps.user, attempting_access=False):
                    section_name = tool.get_panel_section()[1]
                    if section_name:
                        categories.add(section_name)
            return sorted(categories)
        except (AttributeError, KeyError, TypeError) as e:
            log.warning(f"Error getting tool categories: {e}")
            return []

    async def process(self, query: str, context: dict[str, Any] | None = None) -> AgentResponse:
        validation_error = self._validate_query(query)
        if validation_error:
            return self._validation_error_response(validation_error)

        # Fast path: bypass LLM for exact tool name matches
        try:
            trimmed_query = query.strip()
            search_results = await self.search_tools(trimmed_query)
            exact_match = None
            for tool in search_results:
                if tool.get("name", "").lower() == trimmed_query.lower():
                    exact_match = tool
                    break

            if exact_match:
                log.info(f"Found exact tool match for query '{trimmed_query}', bypassing LLM.")

                recommendation = SimplifiedToolRecommendationResult(
                    primary_tools=[exact_match],
                    confidence=ConfidenceLevel.HIGH,
                    reasoning="This is the tool with the exact name you requested.",
                    search_keywords=[trimmed_query],
                )

                content = self._format_recommendation_response(recommendation)
                suggestions = self._create_suggestions(recommendation)

                return self._build_response(
                    content=content,
                    confidence=ConfidenceLevel.HIGH,
                    method="fast_path_exact_match",
                    query=query,
                    suggestions=suggestions,
                    reasoning=f"Directly matched tool name '{exact_match['name']}'.",
                )
        except (AttributeError, KeyError, TypeError) as e:
            log.warning(f"Fast path tool search failed: {e}. Proceeding with LLM.")

        try:
            enhanced_query = query
            if context:
                if context.get("input_format"):
                    enhanced_query += f"\nInput format: {context['input_format']}"
                if context.get("output_format"):
                    enhanced_query += f"\nDesired output: {context['output_format']}"
                if context.get("task_type"):
                    enhanced_query += f"\nTask type: {context['task_type']}"

            result = await self._run_with_retry(enhanced_query)

            if self._supports_structured_output():
                recommendation = extract_structured_output(result, SimplifiedToolRecommendationResult, log)

                if recommendation is None:
                    content = extract_result_content(result)
                    return self._build_response(
                        content=content,
                        confidence=ConfidenceLevel.MEDIUM,
                        method="text_fallback",
                        result=result,
                        query=query,
                    )

                log.info(f"Tool recommendation result: primary_tools={recommendation.primary_tools}")
                content = self._format_recommendation_response(recommendation)
                suggestions = self._create_suggestions(recommendation)

                confidence = ConfidenceLevel(
                    recommendation.confidence.lower() if recommendation.confidence else "medium"
                )

                return self._build_response(
                    content=content,
                    confidence=confidence,
                    method="structured",
                    result=result,
                    query=query,
                    suggestions=suggestions,
                    agent_data={
                        "num_tools_found": len(recommendation.primary_tools),
                        "num_workflows_found": len(recommendation.recommended_workflows),
                        "has_alternatives": bool(recommendation.alternative_tools),
                        "has_workflow": bool(
                            recommendation.recommended_workflows or recommendation.workflow_suggestion
                        ),
                        "search_keywords": recommendation.search_keywords,
                    },
                    reasoning=recommendation.reasoning,
                )
            else:
                response_text = extract_result_content(result)
                parsed_result = self._parse_simple_response(response_text)

                return self._build_response(
                    content=parsed_result.get("content", response_text),
                    confidence=parsed_result.get("confidence", ConfidenceLevel.MEDIUM),
                    method="simple_text",
                    result=result,
                    query=query,
                    suggestions=parsed_result.get("suggestions", []),
                    agent_data={
                        "has_alternatives": parsed_result.get("has_alternatives", False),
                    },
                )

        except (OSError, ValueError) as e:
            log.warning(f"Tool recommendation failed: {e}")
            return self._get_fallback_response(query, str(e))

    def _format_recommendation_response(self, recommendation: SimplifiedToolRecommendationResult) -> str:
        parts = []

        if recommendation.primary_tools:
            parts.append("**Recommended Tools:**")
            for i, tool in enumerate(recommendation.primary_tools[:3], 1):
                tool_name = self._resolve_tool_name(tool)
                tool_id = tool.get("id", tool.get("tool_id", "unknown"))

                is_installed = self._verify_tool_exists(tool_id)

                parts.append(f"\n{i}. **{tool_name}** (ID: `{tool_id}`)")
                if not is_installed:
                    parts.append(
                        "   - *This tool does not appear to be installed on this Galaxy server. "
                        "Contact your administrator to request installation.*"
                    )
                parts.append(f"   - {tool.get('description', 'No description available')}")
                if "relevance_score" in tool:
                    parts.append(f"   - Relevance: {tool['relevance_score']:.0%}")
                if tool.get("input_formats"):
                    parts.append(f"   - Accepts: {', '.join(tool['input_formats'])}")
                if tool.get("output_formats"):
                    parts.append(f"   - Produces: {', '.join(tool['output_formats'])}")

        if recommendation.alternative_tools:
            parts.append("\n**Alternative Options:**")
            for tool in recommendation.alternative_tools[:2]:
                tool_name = self._resolve_tool_name(tool)
                parts.append(f"- **{tool_name}**: {tool.get('description', 'No description')}")

        if recommendation.recommended_workflows:
            parts.append("\n**Recommended IWC Workflows:**")
            for i, wf in enumerate(recommendation.recommended_workflows[:3], 1):
                wf_name = wf.get("name") or wf.get("trsID") or wf.get("trs_id") or "IWC workflow"
                trs_id = wf.get("trsID") or wf.get("trs_id") or ""
                parts.append(f"\n{i}. **{wf_name}**")
                if trs_id:
                    parts.append(f"   - trsID: `{trs_id}`")
                if wf.get("description"):
                    parts.append(f"   - {wf['description']}")
                if wf.get("step_count"):
                    parts.append(f"   - Steps: {wf['step_count']}")
                if wf.get("tools_used"):
                    parts.append(f"   - Tools: {', '.join(wf['tools_used'][:6])}")
                if wf.get("categories"):
                    parts.append(f"   - Categories: {', '.join(wf['categories'])}")

        if recommendation.workflow_suggestion:
            parts.append(f"\n**Workflow Suggestion:**\n{recommendation.workflow_suggestion}")

        if recommendation.parameter_guidance:
            parts.append("\n**Parameter Recommendations:**")
            for param, value in recommendation.parameter_guidance.items():
                parts.append(f"- {param}: {value}")

        if recommendation.reasoning:
            parts.append(f"\n**Why this recommendation?**\n{recommendation.reasoning}")

        return "\n".join(parts)

    def _create_suggestions(self, recommendation: SimplifiedToolRecommendationResult) -> list[ActionSuggestion]:
        suggestions = []
        action_confidence = ConfidenceLevel(recommendation.confidence.lower())

        if recommendation.primary_tools:
            top_tool = recommendation.primary_tools[0]
            log.debug(f"Creating suggestion for top_tool: {top_tool}")
            tool_name = self._resolve_tool_name(top_tool)
            tool_id = top_tool.get("id", top_tool.get("tool_id", ""))
            log.debug(f"Extracted tool_name={tool_name}, tool_id={tool_id}")

            if tool_id and self._verify_tool_exists(tool_id):
                suggestions.append(
                    ActionSuggestion(
                        action_type=ActionType.TOOL_RUN,
                        description=f"Open {tool_name}",
                        parameters={"tool_id": tool_id, "tool_name": tool_name},
                        confidence=action_confidence,
                        priority=1,
                    )
                )
            elif tool_id:
                log.warning(f"Tool '{tool_id}' recommended but not found in toolbox - skipping suggestion")

        if recommendation.recommended_workflows:
            top_wf = recommendation.recommended_workflows[0]
            trs_id = top_wf.get("trsID") or top_wf.get("trs_id")
            wf_name = top_wf.get("name") or top_wf.get("trsID") or top_wf.get("trs_id") or "IWC workflow"
            if trs_id:
                suggestions.append(
                    ActionSuggestion(
                        action_type=ActionType.WORKFLOW_IMPORT,
                        description=f"Import {wf_name} from IWC",
                        parameters={"trs_id": trs_id, "name": wf_name},
                        confidence=action_confidence,
                        priority=1 if not recommendation.primary_tools else 2,
                    )
                )

        return suggestions

    def _resolve_tool_name(self, tool: dict) -> str:
        """Human-readable name for a recommended tool.

        The model's structured recommendation frequently carries only the
        tool_id (no explicit name). Resolve the name from the toolbox by id,
        and fall back to the id itself -- never render the literal "Unknown"
        for a tool that is actually installed.
        """
        tool_id = tool.get("id") or tool.get("tool_id") or ""
        if not (tool.get("name") or tool.get("tool_name")) and tool_id and self.deps.toolbox:
            try:
                resolved = self.deps.toolbox.get_tool(tool_id)
                # A tool the user may not access is named by its id, like one that is not installed.
                if resolved is not None and resolved.allow_user_access(self.deps.user, attempting_access=False):
                    return resolved.name
            except (AttributeError, KeyError, TypeError) as e:
                log.debug(f"Error resolving name for tool {tool_id}: {e}")
        return tool.get("name") or tool.get("tool_name") or tool_id or "Unknown"

    def _verify_tool_exists(self, tool_id: str) -> bool:
        if not self.deps.toolbox:
            log.warning("Toolbox not available for tool verification")
            return False

        try:
            tool = self.deps.toolbox.get_tool(tool_id)
            return (
                tool is not None and not tool.hidden and tool.allow_user_access(self.deps.user, attempting_access=False)
            )
        except (AttributeError, KeyError, TypeError) as e:
            log.debug(f"Error verifying tool {tool_id}: {e}")
            return False

    def _get_fallback_content(self) -> str:
        return "Unable to generate tool recommendations at this time."

    def _get_simple_system_prompt(self) -> str:
        return """
        You are a Galaxy tool recommendation expert. Analyze the user's request and recommend tools.

        Respond in this exact format:
        TOOL: [primary tool name]
        TOOL_ID: [tool identifier]
        REASON: [why this tool is recommended]
        ALTERNATIVES: [alternative tools, comma-separated]
        CONFIDENCE: [high/medium/low]

        Example:
        TOOL: BWA-MEM
        TOOL_ID: bwa_mem
        REASON: Best for mapping paired-end reads to reference genome
        ALTERNATIVES: Bowtie2, HISAT2
        CONFIDENCE: high
        """

    def _parse_simple_response(self, response_text: str) -> dict[str, Any]:
        normalized_text = normalize_llm_text(response_text)

        tool = re.search(r"TOOL:\s*([^\n]+)", normalized_text, re.IGNORECASE)
        tool_id = re.search(r"TOOL_ID:\s*([^\n]+)", normalized_text, re.IGNORECASE)
        reason = re.search(r"REASON:\s*([^\n]+)", normalized_text, re.IGNORECASE)
        alternatives = re.search(r"ALTERNATIVES:\s*([^\n]+)", normalized_text, re.IGNORECASE)
        confidence_match = re.search(r"CONFIDENCE:\s*(\w+)", normalized_text, re.IGNORECASE)

        confidence_level = ConfidenceLevel.MEDIUM
        if confidence_match:
            conf_str = confidence_match.group(1).lower()
            if conf_str == "high":
                confidence_level = ConfidenceLevel.HIGH
            elif conf_str == "low":
                confidence_level = ConfidenceLevel.LOW

        content_parts = []
        if tool and tool.group(1).strip():
            tool_name = tool.group(1).strip()
            tool_id_value = tool_id.group(1).strip() if tool_id else tool_name.lower().replace(" ", "_")
            content_parts.append(f"**Recommended Tool:** {tool_name}")
            content_parts.append(f"Tool ID: `{tool_id_value}`")

        if reason and reason.group(1).strip():
            content_parts.append(f"**Why:** {reason.group(1).strip()}")

        if alternatives and alternatives.group(1).strip():
            alt_list = alternatives.group(1).strip()
            content_parts.append(f"**Alternatives:** {alt_list}")

        if not content_parts:
            content_parts = [normalized_text]

        suggestions = []
        if tool and tool.group(1).strip():
            tool_name = tool.group(1).strip()
            tool_id_value = tool_id.group(1).strip() if tool_id else tool_name.lower().replace(" ", "_")
            if self._verify_tool_exists(tool_id_value):
                suggestions.append(
                    ActionSuggestion(
                        action_type=ActionType.TOOL_RUN,
                        description=f"Run {tool_name}",
                        parameters={"tool_id": tool_id_value, "tool_name": tool_name},
                        confidence=confidence_level,
                        priority=1,
                    )
                )
            else:
                log.warning(f"Tool '{tool_id_value}' from simple response not found in toolbox - skipping suggestion")

        return {
            "content": "\n\n".join(content_parts),
            "confidence": confidence_level,
            "has_alternatives": bool(alternatives and alternatives.group(1).strip()),
            "suggestions": suggestions,
        }
