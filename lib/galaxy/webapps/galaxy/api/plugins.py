"""
Plugins resource control over the API.
"""

import json
import logging
from functools import partial
from typing import (
    Any,
    cast,
    Literal,
)

import anyio
from fastapi import (
    Body,
    Path,
    Query,
)
from fastapi.responses import JSONResponse
from openai import (
    APIError,
    AsyncOpenAI,
    omit,
)
from openai._streaming import AsyncStream
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessageParam,
    ChatCompletionStreamOptionsParam,
    ChatCompletionToolChoiceOptionParam,
    ChatCompletionToolParam,
)
from openai.types.shared_params import ReasoningEffort
from pydantic import BaseModel

from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import (
    MessageException,
    ObjectNotFound,
)
from galaxy.managers import (
    hdas,
    histories,
)
from galaxy.managers.inference import (
    InferenceGovernance,
    PLUGIN,
)
from galaxy.model import (
    HistoryDatasetAssociation,
    User,
)
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.visualization import VisualizationPluginResponse
from galaxy.structured_app import StructuredApp
from galaxy.webapps.base.api import (
    GalaxyStreamingResponse,
    release_request_sessions,
)
from galaxy.webapps.galaxy.api import (
    depends,
    DependsOnApp,
    DependsOnTrans,
    DependsOnUser,
    Router,
)
from galaxy.work.context import SessionRequestContext

log = logging.getLogger(__name__)

router = Router(tags=["plugins"])

GALAXY_PROMPT = """
You are a Galaxy agent.
You assist users with scientific data analysis and research workflows.
Respond only to scientific, computational, or data analysis related questions.
"""

# Set constants
MAX_MESSAGES = 1024
MAX_TOOLS = 128
MAX_TOOL_BYTES = 16384
TEMPERATURE = 0.3
TIMEOUT = 120.0
TOKENS_DEFAULT = 1024
TOKENS_MAX = 8192
TOP_P = 0.9


class ChatTextPart(BaseModel):
    type: Literal["text"]
    text: str
    model_config = dict(extra="allow")


class ChatMessage(BaseModel):
    role: Literal["assistant", "system", "tool", "user"]
    content: str | list[ChatTextPart] | None = None
    tool_calls: list[dict[str, Any]] | None = None
    model_config = dict(extra="allow")


class ChatToolFunction(BaseModel):
    name: str
    model_config = dict(extra="allow")


class ChatTool(BaseModel):
    type: Literal["function"]
    function: ChatToolFunction
    model_config = dict(extra="allow")


def _streamed_characters(chunk: dict[str, Any]) -> int:
    """Counts the generated characters in a streamed chunk: content, reasoning and tool call arguments."""
    characters = 0
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        for key in ("content", "reasoning", "reasoning_content"):
            if isinstance(delta.get(key), str):
                characters += len(delta[key])
        for tool_call in delta.get("tool_calls") or []:
            arguments = (tool_call.get("function") or {}).get("arguments")
            if isinstance(arguments, str):
                characters += len(arguments)
    return characters


class ChatCompletionRequest(BaseModel):
    messages: list[ChatMessage]
    tools: list[ChatTool] | None = None
    stream: bool | None = False
    stream_options: ChatCompletionStreamOptionsParam | None = None
    max_tokens: int | None = None
    parallel_tool_calls: bool | None = None
    reasoning_effort: ReasoningEffort | None = None
    tool_choice: ChatCompletionToolChoiceOptionParam | None = None
    model_config = dict(extra="allow")


class PluginDatasetEntry(BaseModel):
    id: str
    hid: int
    name: str


class PluginDatasetsResponse(BaseModel):
    hdas: list[PluginDatasetEntry]


@router.cbv
class FastAPIPlugins:
    """RESTful controller for interactions with visualization plugins."""

    app: StructuredApp = DependsOnApp
    config: GalaxyAppConfiguration = depends(GalaxyAppConfiguration)
    hda_manager: hdas.HDAManager = depends(hdas.HDAManager)
    history_manager: histories.HistoryManager = depends(histories.HistoryManager)
    inference_governance: InferenceGovernance = depends(InferenceGovernance)

    @router.post("/api/plugins/{plugin_name}/chat/completions", unstable=True)
    async def plugins_chat_adapter(
        self,
        payload: ChatCompletionRequest = Body(...),
        user: User = DependsOnUser,
        trans: SessionRequestContext = DependsOnTrans,
        plugin_name: str = Path(
            ...,
            title="Plugin Name",
            description="Visualization plugin name used to resolve the AI prompt.",
            examples=["jupyterlite"],
        ),
    ):
        registry = self.app.visualizations_registry
        if registry:
            try:
                plugin = registry.get_plugin(plugin_name)
            except ObjectNotFound:
                return self._create_error(f"Plugin does not exist: {plugin_name}.")
            plugin_specs = plugin and plugin.config.get("specs")
            plugin_ai_prompt = plugin_specs and plugin_specs.get("ai_prompt")
            if plugin_ai_prompt:
                await self.inference_governance.admit(
                    user, PLUGIN, plugin_name, self.inference_governance.model_name(plugin_name)
                )
                return await self._open_ai_adapter(trans, payload, plugin_ai_prompt, plugin_name)
            else:
                return self._create_error("Selected plugin has no AI prompt.")
        else:
            return self._create_error("Visualization registry is not available.")

    def _get_plugin_config(self, plugin_name: str, key: str, default: Any = None) -> Any:
        """Get config for a plugin with fallback through inference_services.

        Precedence:
        1. Plugin-specific: inference_services.<plugin_name>.<key>
        2. Default inference: inference_services.default.<key>
        3. Global config: ai_model / ai_api_key / ai_api_base_url
        4. The given default
        """
        inference_config = getattr(self.config, "inference_services", None)
        if isinstance(inference_config, dict):
            plugin_specific = inference_config.get(plugin_name)
            if isinstance(plugin_specific, dict) and key in plugin_specific:
                return plugin_specific[key]
            default_config = inference_config.get("default")
            if isinstance(default_config, dict) and key in default_config:
                return default_config[key]

        if key == "model":
            return self.config.ai_model
        elif key == "api_key":
            return self.config.ai_api_key
        elif key == "api_base_url":
            return self.config.ai_api_base_url
        return default

    async def _open_ai_adapter(
        self,
        trans: SessionRequestContext,
        payload: ChatCompletionRequest,
        prompt: str,
        plugin_name: str,
    ):
        """Galaxy managed chat completion adapter with prompt injection"""

        # Collect configuration via inference_services fallback chain
        ai_api_key = self._get_plugin_config(plugin_name, "api_key")
        ai_api_base_url = self._get_plugin_config(plugin_name, "api_base_url")
        ai_model = self._get_plugin_config(plugin_name, "model")
        if ai_api_key is None:
            return self._create_error("AI service not configured: API key is required.")
        if ai_model is None:
            return self._create_error("AI service not configured: Model is required.")

        # Collect inference settings via the same fallback chain
        temperature = float(self._get_plugin_config(plugin_name, "temperature", TEMPERATURE))
        timeout = float(self._get_plugin_config(plugin_name, "timeout", TIMEOUT))
        tokens_max = int(self._get_plugin_config(plugin_name, "max_tokens", TOKENS_MAX))
        top_p = float(self._get_plugin_config(plugin_name, "top_p", TOP_P))
        user_attribution = self._get_plugin_config(plugin_name, "user_attribution_enabled", False)
        upstream_user = trans.security.encode_id(trans.user.id) if user_attribution and trans.user else omit

        # Limit max tokens
        max_tokens = min(payload.max_tokens or TOKENS_DEFAULT, tokens_max)

        # Validate messages
        messages: list[ChatCompletionMessageParam] = cast(
            list[ChatCompletionMessageParam],
            [
                dict(role="system", content=GALAXY_PROMPT),
                dict(role="system", content=prompt),
            ],
        )
        for msg in payload.messages:
            if msg.role == "system":
                continue
            msg_dict = msg.model_dump(exclude_none=True)
            if msg.role == "assistant" and not ({"content", "tool_calls"} & msg_dict.keys()):
                continue
            if msg.role in ("user", "tool") and "content" not in msg_dict:
                continue
            messages.append(cast(ChatCompletionMessageParam, msg_dict))
            if len(messages) >= MAX_MESSAGES:
                return self._create_error("You have exceeded the number of maximum messages.")

        # Detect streaming flag
        stream = payload.stream is True

        # Limit number and size of tools
        tools: list[ChatCompletionToolParam] = []
        original_tools = payload.tools or []
        if len(original_tools) <= MAX_TOOLS:
            for tool in original_tools:
                tool_dict = tool.model_dump()
                func = tool_dict.get("function", {})
                if func.get("parameters") is None:
                    func["parameters"] = {"type": "object", "properties": {}}
                size = len(json.dumps(tool_dict, separators=(",", ":")).encode("utf-8"))
                if size > MAX_TOOL_BYTES:
                    return self._create_error("Tool schema too large.")
                tools.append(cast(ChatCompletionToolParam, tool_dict))
        else:
            return self._create_error("Number of tools exceeded or invalid tools list.")

        # Build openai client with timeout
        try:
            # Client setup and lazy resource imports can read files (including
            # TLS certificates); keep them off the request's event loop.
            client = await anyio.to_thread.run_sync(
                partial(AsyncOpenAI, api_key=ai_api_key, timeout=timeout, base_url=ai_api_base_url or None)
            )
            completions = await anyio.to_thread.run_sync(lambda: client.chat.completions)
        except Exception as e:
            log.debug("Failed to initialize OpenAI client.", exc_info=e)
            return self._create_error("Failed to initialize OpenAI client.", 500)

        input_estimate = len(json.dumps([messages, tools]).encode("utf-8")) // 4
        record = partial(
            self.inference_governance.record,
            trans.user.id,
            PLUGIN,
            "session" if trans.galaxy_session else "api_key",
            plugin_name,
            self.inference_governance.model_name(plugin_name),
        )
        client_requested_usage = bool(stream and payload.stream_options and payload.stream_options.get("include_usage"))

        # Release the request-scoped DB session and its session slot before the
        # (potentially long) upstream call. All DB work for this request is done;
        # proxying to the AI provider and streaming its response back never touches
        # the database, so holding them for the whole exchange would needlessly
        # pin a connection and a slot per in-flight chat request. This covers the
        # upstream call itself, which happens here in the handler before
        # GalaxyStreamingResponse gets a chance to release at stream start.
        release_request_sessions()

        # Connect to ai provider
        log.info(f"Proxying to {ai_model}, tokens: {max_tokens}.")
        try:
            response = await completions.create(
                max_tokens=max_tokens,
                messages=messages,
                model=ai_model,
                parallel_tool_calls=omit if payload.parallel_tool_calls is None else payload.parallel_tool_calls,
                reasoning_effort=payload.reasoning_effort or omit,
                stream=stream,
                stream_options=(
                    ChatCompletionStreamOptionsParam(**{**(payload.stream_options or {}), "include_usage": True})
                    if stream
                    else omit
                ),
                temperature=temperature,
                tool_choice=payload.tool_choice or omit,
                tools=tools or omit,
                top_p=top_p,
                user=upstream_user,
            )
        except APIError as e:
            await record(0, 0)
            log.debug("Failed to complete OpenAI request.", exc_info=e)
            status_code = getattr(e, "status_code", 500)
            if hasattr(e, "body") and isinstance(e.body, dict):
                return JSONResponse(content=dict(error=e.body), status_code=status_code)
            return self._create_error("Failed to complete OpenAI request.", status_code)

        # Parse response
        if stream:
            stream_response: AsyncStream[ChatCompletionChunk] = cast(AsyncStream[ChatCompletionChunk], response)

            async def generate():
                usage = None
                output_characters = 0
                try:
                    async for chunk in stream_response:
                        data = chunk.model_dump()
                        if chunk.usage:
                            usage = chunk.usage
                            if not client_requested_usage:
                                data["usage"] = None
                        output_characters += _streamed_characters(data)
                        if data["choices"] or not chunk.usage or client_requested_usage:
                            yield f"data: {json.dumps(data)}\n\n"
                    yield "data: [DONE]\n\n"
                finally:
                    with anyio.CancelScope(shield=True):
                        await client.close()
                        if usage:
                            await record(usage.prompt_tokens, usage.completion_tokens)
                        else:
                            await record(input_estimate, output_characters // 4, estimated=True)

            return GalaxyStreamingResponse(
                generate(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )
        else:
            completion_response: ChatCompletion = cast(ChatCompletion, response)
            content = completion_response.model_dump()
            if completion_response.usage:
                await record(completion_response.usage.prompt_tokens, completion_response.usage.completion_tokens)
            else:
                await record(input_estimate, len(json.dumps(content["choices"])) // 4, estimated=True)
            return JSONResponse(content=content)

    def _create_error(self, message: str, status_code=400):
        """Error handling helper."""
        log.debug(message)
        return JSONResponse(content=dict(error=dict(message=message)), status_code=status_code)

    @router.get("/api/plugins")
    def index(
        self,
        trans: SessionRequestContext = DependsOnTrans,
        dataset_id: DecodedDatabaseIdField | None = Query(
            default=None,
            title="Dataset ID",
            description="Filter to visualizations compatible with this dataset.",
        ),
        embeddable: bool | None = Query(
            default=None,
            title="Embeddable",
            description="Filter to embeddable visualizations only.",
        ),
    ) -> list[dict[str, Any]]:
        """List available visualization plugins."""
        registry = self._get_registry()
        target_object = None
        if dataset_id is not None:
            target_object = self.hda_manager.get_accessible(dataset_id, trans.user)
        return registry.get_visualizations(trans, target_object=target_object, embeddable=embeddable or False)

    @router.get("/api/plugins/{id}")
    def show(
        self,
        trans: SessionRequestContext = DependsOnTrans,
        id: str = Path(
            ...,
            title="Plugin ID",
            description="The visualization plugin identifier.",
        ),
        history_id: DecodedDatabaseIdField | None = Query(
            default=None,
            title="History ID",
            description="Filter datasets compatible with this plugin from the specified history.",
        ),
    ) -> PluginDatasetsResponse | VisualizationPluginResponse:
        """Get details of a specific visualization plugin."""
        registry = self._get_registry()
        if history_id is not None:
            history = self.history_manager.get_owned(history_id, trans.user, current_history=trans.history)
            hdas: list[PluginDatasetEntry] = []
            for item in history.contents_iter(types=["dataset"], deleted=False, visible=True):
                hda = cast(HistoryDatasetAssociation, item)
                if hda.hid is not None and registry.get_visualization(trans, id, hda):
                    hdas.append(
                        PluginDatasetEntry(
                            id=trans.security.encode_id(hda.id),
                            hid=hda.hid,
                            name=hda.name,
                        )
                    )
            hdas.sort(key=lambda h: h.hid, reverse=True)
            return PluginDatasetsResponse(hdas=hdas)
        else:
            return VisualizationPluginResponse(**registry.get_plugin(id).to_dict())

    def _get_registry(self):
        """Get the visualizations registry or raise an error if not configured."""
        if not self.app.visualizations_registry:
            raise MessageException("The visualization registry has not been configured.")
        return self.app.visualizations_registry
