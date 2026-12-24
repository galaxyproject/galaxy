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
    Request,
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
from galaxy.model import (
    HistoryDatasetAssociation,
    User,
)
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.visualization import VisualizationPluginResponse
from galaxy.structured_app import StructuredApp
from galaxy.visualization.plugins.plugin import VisualizationPlugin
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
from galaxy.webapps.galaxy.fast_app import limiter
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
REASONING_FIELDS = ("reasoning", "reasoning_content", "reasoning_details", "reasoning_opaque", "reasoning_text")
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


def _message(message: dict[str, Any], registered_tools: dict[str, Any], tool_calls: dict[str, str]) -> dict[str, Any]:
    """Rebuilds a message from its role, text, reasoning, tool calls and the id of a tool call it answers.

    Keeps the unanswered tool calls of the latest assistant message by id in ``tool_calls``. A call to an unregistered
    tool keeps its name but gets empty arguments, and a tool message that answers it gets a fixed text in place of the
    client's content.
    """
    rebuilt: dict[str, Any] = {"role": message["role"]}
    content = message.get("content")
    if isinstance(content, list):
        content = [{"type": "text", "text": part["text"]} for part in content]
    if content is not None:
        rebuilt["content"] = content
    if message["role"] == "assistant":
        rebuilt.update({key: message[key] for key in REASONING_FIELDS if isinstance(message.get(key), (list, str))})
        tool_calls.clear()
        rebuilt_calls = []
        for tool_call in message.get("tool_calls") or []:
            function = tool_call.get("function") if isinstance(tool_call, dict) else None
            name = function.get("name") if isinstance(function, dict) else None
            arguments = function.get("arguments") if isinstance(function, dict) else None
            tool_call_id = tool_call.get("id") if isinstance(tool_call, dict) else None
            if not (isinstance(name, str) and isinstance(arguments, str) and isinstance(tool_call_id, str)):
                raise ValueError(f"Tool call is not well formed: {name}.")
            if tool_call_id in tool_calls:
                raise ValueError(f"Tool call id is not unique: {tool_call_id}.")
            tool_calls[tool_call_id] = name
            if name not in registered_tools:
                arguments = "{}"
            rebuilt_calls.append(
                {"id": tool_call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
            )
        if rebuilt_calls:
            rebuilt["tool_calls"] = rebuilt_calls
    if message["role"] == "tool":
        tool_call_id = message.get("tool_call_id")
        name = tool_calls.pop(tool_call_id, None) if isinstance(tool_call_id, str) else None
        if name is None:
            raise ValueError("Tool message does not answer an open tool call.")
        if name not in registered_tools:
            rebuilt["content"] = f"Tool {name} is not available."
        rebuilt["tool_call_id"] = tool_call_id
    return rebuilt


class ChatCompletionRequest(BaseModel):
    messages: list[ChatMessage]
    tools: list[ChatTool] | None = None
    stream: bool | None = False
    stream_options: ChatCompletionStreamOptionsParam | None = None
    max_tokens: int | None = None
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

    @router.post("/api/plugins/{plugin_name}/chat/completions", unstable=True)
    @limiter.limit("30/minute")
    async def plugins_chat_adapter(
        self,
        request: Request,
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
                return await self._open_ai_adapter(trans, payload, plugin, plugin_name)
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
        plugin: VisualizationPlugin,
        plugin_name: str,
    ):
        """Galaxy managed chat completion adapter with prompt injection"""
        specs = plugin.config["specs"]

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

        # Limit max tokens
        max_tokens = min(payload.max_tokens or TOKENS_DEFAULT, tokens_max)

        # Validate messages
        messages: list[ChatCompletionMessageParam] = cast(
            list[ChatCompletionMessageParam],
            [
                dict(role="system", content=GALAXY_PROMPT),
                dict(role="system", content=specs["ai_prompt"]),
            ],
        )
        registered_tools = plugin.ai_tools()
        tool_calls: dict[str, str] = {}
        for msg in payload.messages:
            if msg.role == "system":
                continue
            try:
                msg_dict = _message(msg.model_dump(exclude_none=True), registered_tools, tool_calls)
            except ValueError as e:
                return self._create_error(str(e))
            if msg.role == "assistant" and not ({"content", "tool_calls"} & msg_dict.keys()):
                continue
            if msg.role in ("user", "tool") and "content" not in msg_dict:
                continue
            messages.append(cast(ChatCompletionMessageParam, msg_dict))
            if len(messages) >= MAX_MESSAGES:
                return self._create_error("You have exceeded the number of maximum messages.")

        # Detect streaming flag
        stream = payload.stream is True

        # Use the registered definitions of the tools the client names
        tools: list[ChatCompletionToolParam] = []
        offered = list(dict.fromkeys(tool.function.name for tool in payload.tools or []))
        for name in offered:
            if name not in registered_tools:
                return self._create_error(f"Tool is not registered for {plugin_name}: {name}.")
            tools.append(cast(ChatCompletionToolParam, registered_tools[name]))
        tool_choice = payload.tool_choice or omit
        if isinstance(tool_choice, dict):
            function = tool_choice.get("function")
            if not (isinstance(function, dict) and function.get("name") in offered):
                return self._create_error("Tool choice names no offered tool.")
        reasoning_effort = self._get_plugin_config(plugin_name, "reasoning_effort") or omit
        parallel_tool_calls = self._get_plugin_config(plugin_name, "parallel_tool_calls", omit)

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
                parallel_tool_calls=parallel_tool_calls,
                reasoning_effort=reasoning_effort,
                stream=stream,
                stream_options=payload.stream_options if stream and payload.stream_options else omit,
                temperature=temperature,
                tool_choice=tool_choice,
                tools=tools or omit,
                top_p=top_p,
            )
        except APIError as e:
            log.debug("Failed to complete OpenAI request.", exc_info=e)
            status_code = getattr(e, "status_code", 500)
            if hasattr(e, "body") and isinstance(e.body, dict):
                return JSONResponse(content=dict(error=e.body), status_code=status_code)
            return self._create_error("Failed to complete OpenAI request.", status_code)

        # Parse response
        if stream:
            stream_response: AsyncStream[ChatCompletionChunk] = cast(AsyncStream[ChatCompletionChunk], response)

            async def generate():
                try:
                    async for chunk in stream_response:
                        yield f"data: {json.dumps(chunk.model_dump())}\n\n"
                    yield "data: [DONE]\n\n"
                finally:
                    await client.close()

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
            return JSONResponse(content=completion_response.model_dump())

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
