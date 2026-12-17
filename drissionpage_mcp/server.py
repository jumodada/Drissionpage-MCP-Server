"""MCP Server implementation for DrissionPage."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any

from mcp.server import Server
from mcp.server.lowlevel import NotificationOptions
from mcp.server.models import InitializationOptions
from mcp.types import (
    CallToolRequest,
    CallToolResult,
    ListResourcesRequest,
    ListResourcesResult,
    ListToolsResult,
    ReadResourceRequest,
    ReadResourceResult,
    Resource,
    TextResourceContents,
    Tool,
    ToolAnnotations,
)
from pydantic import ValidationError

from . import __version__
from .context import DrissionPageContext
from .guidance import server_instructions
from .mcp_compat import (
    CALLBACKS,
    assert_server_shape,
    ensure_supported_mcp_sdk,
    install_request_handler_view,
    registered_mcp_methods,
    server_api_style,
    wrap_server_result,
)
from .policy import PolicyDeniedError, validate_navigation
from .resources import list_resources as list_resource_definitions
from .resources import read_resource as read_resource_definition
from .response_errors import ErrorCode, classify_error, public_failure_message
from .tools import ToolSpec as DrissionTool
from .tools import get_all_tools
from .tools.base import ToolExecutionMode, ToolOutcome, ToolTargetScope, ToolType

logger = logging.getLogger(__name__)


class DrissionPageMCPServer:
    """MCP Server for DrissionPage automation."""

    def __init__(self, name: str = "DrissionPage MCP", version: str = __version__):
        self.mcp_sdk_version = ensure_supported_mcp_sdk()
        self.api_style = server_api_style()
        self.name = name
        self.version = version
        self.context: DrissionPageContext | None = None
        self.tools: dict[str, DrissionTool] = {}
        self._execution_lock = asyncio.Lock()
        self._lifecycle_condition = asyncio.Condition()
        self._active_tool_calls = 0
        self._cleanup_active = False
        self._mcp_callback_methods: frozenset[str] = frozenset()

        # Load tools before registering callbacks that reference them.
        self._load_tools()

        instructions = server_instructions(version)
        if self.api_style == CALLBACKS:
            self._mcp_callback_methods = frozenset(
                {"tools/list", "tools/call", "resources/list", "resources/read"}
            )
            self.server = Server(
                name,
                version=version,
                instructions=instructions,
                on_list_tools=self._mcp_on_list_tools,
                on_call_tool=self._mcp_on_call_tool,
                on_list_resources=self._mcp_on_list_resources,
                on_read_resource=self._mcp_on_read_resource,
            )
        else:
            self.server = Server(
                name,
                version=version,
                instructions=instructions,
            )
        assert_server_shape(self.server, self.api_style)
        if self.api_style == CALLBACKS:
            install_request_handler_view(
                self.server,
                {
                    "tools/list": self._mcp_on_list_tools,
                    "tools/call": self._mcp_on_call_tool,
                    "resources/list": self._mcp_on_list_resources,
                    "resources/read": self._mcp_on_read_resource,
                },
            )

        # 1.x registers handlers after construction; 2.x received them above.
        self._setup_handlers()

    @property
    def registered_mcp_methods(self) -> frozenset[str]:
        """Expose the registered methods without depending on SDK internals."""

        return registered_mcp_methods(self.server, self._mcp_callback_methods)

    def _load_tools(self) -> None:
        """Load all available tools."""
        tools = get_all_tools()
        self.tools = {tool.name: tool for tool in tools}
        logger.info(f"Loaded {len(self.tools)} tools: {list(self.tools.keys())}")

    def _setup_handlers(self) -> None:
        """Register request handlers on 1.x Servers (2.x uses constructor callbacks)."""

        if self.api_style == CALLBACKS:
            return

        @self.server.list_tools()
        async def list_tools() -> list[Tool]:
            """List available tools."""
            return await self._list_tools_payload()

        @self.server.list_resources()
        async def list_resources():
            """List MCP resources."""
            return await self._list_resources_payload()

        @self.server.read_resource()
        async def read_resource(uri):
            """Read an MCP resource without initializing the browser."""
            return await self._read_resource_payload(uri)

        async def call_tool_handler(req: CallToolRequest):
            """MCP request handler for tool calls.

            The low-level SDK decorator normalizes tuple/dict returns with
            ``isError=False``. Registering the handler directly keeps tool-level
            failures distinguishable while still returning structuredContent.
            """
            result = await self._call_tool_impl(
                req.params.name,
                dict(req.params.arguments or {}),
            )
            return wrap_server_result(result)

        self.server.request_handlers[CallToolRequest] = call_tool_handler

        # Touch these imports so static analysis keeps the request types associated
        # with the decorators above.
        _ = (
            ListResourcesRequest,
            ReadResourceRequest,
        )

    async def _list_tools_payload(self) -> list[Tool]:
        return [self._tool_to_mcp_tool(tool) for tool in self.tools.values()]

    async def _list_resources_payload(self) -> list[Resource]:
        return list_resource_definitions()

    async def _read_resource_payload(self, uri: Any) -> list[Any]:
        return read_resource_definition(str(uri))

    async def _mcp_on_list_tools(self, ctx: Any, params: Any = None) -> ListToolsResult:
        return ListToolsResult(tools=await self._list_tools_payload())

    async def _mcp_on_list_resources(
        self, ctx: Any, params: Any = None
    ) -> ListResourcesResult:
        return ListResourcesResult(resources=await self._list_resources_payload())

    async def _mcp_on_read_resource(
        self, ctx: Any, params: Any
    ) -> ReadResourceResult:
        uri = getattr(params, "uri", params)
        contents = _to_resource_contents(await self._read_resource_payload(uri), uri)
        return ReadResourceResult(contents=contents)

    async def _mcp_on_call_tool(self, ctx: Any, params: Any) -> CallToolResult:
        return await self._call_tool_impl(
            params.name,
            dict(getattr(params, "arguments", None) or {}),
        )

    async def _call_tool_impl(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> CallToolResult:
        """Execute a tool with given arguments and preserve isError semantics."""
        tool = self.tools.get(name)
        if not tool:
            replacement = REMOVED_TOOL_REPLACEMENTS.get(name)
            message = f"Tool '{name}' not found"
            details: dict[str, Any] = {"tool_name": name}
            if replacement:
                message = f"{message}. Use '{replacement}' instead."
                details["suggested_tool"] = replacement
            outcome = ToolOutcome()
            outcome.add_error(message, ErrorCode.TOOL_NOT_FOUND, **details)
            return self._call_result(outcome)

        try:
            validated_args = tool.input_schema.model_validate(arguments or {})
        except ValidationError as exc:
            outcome = ToolOutcome()
            outcome.add_error(
                _validation_error_message(exc),
                ErrorCode.MCP_ARGUMENT_INVALID,
                tool_name=name,
            )
            return self._call_result(outcome)

        call_started = False
        try:
            if name in {"page_navigate", "page_navigate_with_http_auth"}:
                try:
                    validate_navigation(validated_args.url)
                except PolicyDeniedError as exc:
                    outcome = ToolOutcome()
                    outcome.add_error(
                        str(exc),
                        ErrorCode.POLICY_DENIED,
                        rule=exc.rule,
                        value=exc.value,
                    )
                    return self._call_result(outcome)
            context = await self._begin_tool_call()
            call_started = True
            outcome = await self._execute_with_scope(
                name, tool, context, validated_args
            )
            return self._call_result(outcome)
        except Exception as e:
            logger.error("Error executing tool %s (%s)", name, type(e).__name__)
            error_code = classify_error(e, name)
            outcome = ToolOutcome()
            candidate = (
                tool.failure_message(validated_args, e)
                if tool.failure_message is not None
                else f"Error executing tool {name}: {e}"
            )
            outcome.add_error(
                public_failure_message(
                    e,
                    error_code,
                    candidate,
                ),
                error_code,
                tool_name=name,
            )
            return self._call_result(outcome)
        finally:
            if call_started:
                await self._end_tool_call()

    async def _execute_with_scope(
        self,
        name: str,
        tool: DrissionTool,
        context: DrissionPageContext,
        args: Any,
    ) -> ToolOutcome:
        """Schedule one call according to its browser-object lifetime.

        Tab-scoped tools use the target captured from ``args.tab_id`` (or the
        current tab at call start) and claim only that tab's action lock. Browser
        and context lifecycle tools retain the historical global lane. Dialog
        observation/response intentionally bind a tab without serializing its
        action lock so a native modal can overlap the action that opens it.
        """

        if name == "page_navigate":
            if bool(getattr(args, "new_tab", False)):
                # The handler creates and claims the new PageTab itself. There is
                # no pre-existing target to resolve, and context.new_tab()
                # protects the short browser creation lifecycle.
                return await tool.execute(context, args)
            await context.ensure_tab()
            async with context.tab_action(getattr(args, "tab_id", None)):
                return await tool.execute(context, args)

        tab_action = getattr(type(context), "tab_action", None)
        if tool.target_scope is ToolTargetScope.TAB and callable(tab_action):
            tab_id = getattr(args, "tab_id", None)
            serialized = name not in _CONCURRENT_DIALOG_TOOLS
            async with context.tab_action(tab_id, serialized=serialized):
                return await tool.execute(context, args)

        if (
            name in _CONCURRENT_DIALOG_TOOLS
            or tool.execution_mode is ToolExecutionMode.CONCURRENT
        ):
            return await tool.execute(context, args)
        async with self._execution_lock:
            return await tool.execute(context, args)

    def _tool_to_mcp_tool(self, tool: DrissionTool) -> Tool:
        """Convert an internal tool definition to an MCP SDK Tool model."""

        kwargs: dict[str, Any] = {
            "name": tool.name,
            "title": tool.title,
            "description": tool.description,
            "inputSchema": tool.input_schema.model_json_schema(),
            "annotations": ToolAnnotations(
                title=tool.title,
                readOnlyHint=tool.tool_type == ToolType.READ_ONLY,
                destructiveHint=tool.tool_type == ToolType.DESTRUCTIVE,
                idempotentHint=tool.idempotent,
                openWorldHint=True,
            ),
        }
        if _tool_supports_output_schema():
            kwargs["outputSchema"] = tool.output_schema()
        return Tool(**kwargs)

    def _call_result(self, outcome: ToolOutcome) -> CallToolResult:
        """Build a direct MCP call result for tests and internal callers."""
        return CallToolResult(
            content=list(outcome.content()),
            structuredContent=outcome.structured_content(),
            isError=outcome.is_error,
        )

    async def run_server(self, read_stream, write_stream) -> None:
        """Run the MCP server with stdio streams."""
        try:
            await self.server.run(
                read_stream,
                write_stream,
                InitializationOptions(
                    server_name=self.name,
                    server_version=self.version,
                    capabilities=self.server.get_capabilities(
                        notification_options=NotificationOptions(),
                        experimental_capabilities={},
                    ),
                ),
            )
        except Exception as e:
            logger.error("Server run error (%s)", type(e).__name__)
            raise
        finally:
            await self.cleanup()

    async def cleanup(self) -> None:
        """Clean up resources."""
        async with self._lifecycle_condition:
            while self._cleanup_active:
                await self._lifecycle_condition.wait()
            self._cleanup_active = True
            while self._active_tool_calls:
                await self._lifecycle_condition.wait()
            context = self.context
            self.context = None
        try:
            if context:
                result = context.cleanup()
                if inspect.isawaitable(result):
                    await result
        finally:
            async with self._lifecycle_condition:
                self._cleanup_active = False
                self._lifecycle_condition.notify_all()
        logger.info("Server cleanup completed")

    async def _begin_tool_call(self) -> DrissionPageContext:
        """Claim one context user without racing cleanup or lazy creation."""

        async with self._lifecycle_condition:
            while self._cleanup_active:
                await self._lifecycle_condition.wait()
            if self.context is None:
                self.context = DrissionPageContext()
            self._active_tool_calls += 1
            return self.context

    async def _end_tool_call(self) -> None:
        async with self._lifecycle_condition:
            self._active_tool_calls -= 1
            if self._active_tool_calls == 0:
                self._lifecycle_condition.notify_all()


def _to_resource_contents(items: Any, uri: Any) -> list[TextResourceContents]:
    """Normalize helper contents into SDK resource contents (2.x callbacks)."""

    contents: list[TextResourceContents] = []
    for item in items:
        if isinstance(item, TextResourceContents):
            contents.append(item)
            continue
        item_uri = getattr(item, "uri", None) or uri
        mime = (
            getattr(item, "mime_type", None)
            or getattr(item, "mimeType", None)
            or "text/plain"
        )
        text = getattr(item, "content", item)
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False, sort_keys=True)
            mime = "application/json"
        contents.append(
            TextResourceContents(
                uri=str(item_uri),
                text=text,
                mimeType=mime,
            )
        )
    return contents


def _tool_supports_output_schema() -> bool:
    """Return whether the installed MCP SDK Tool model accepts an output schema."""

    fields = getattr(Tool, "model_fields", None) or getattr(Tool, "__fields__", {})
    if "outputSchema" in fields or "output_schema" in fields:
        return True
    try:
        params = inspect.signature(Tool).parameters
        return "outputSchema" in params or "output_schema" in params
    except (TypeError, ValueError):
        return False


def _validation_error_message(exc: ValidationError) -> str:
    """Return actionable validation details without echoing rejected input values."""

    issues = []
    for error in exc.errors(include_input=False, include_url=False):
        location = ".".join(str(item) for item in error.get("loc", ())) or "input"
        issues.append(f"{location}: {error['msg']}")
    return f"Input validation error: {'; '.join(issues)}"


REMOVED_TOOL_REPLACEMENTS = {
    "element_input_text": "element_type",
    "wait_sleep": "wait_time",
}


# Dialog observation/response must overlap the serialized action that opens the
# native modal; both operations are bounded to the pending dialog lifecycle.
_CONCURRENT_DIALOG_TOOLS = frozenset(
    {"page_dialog_observe", "page_dialog_respond"}
)
