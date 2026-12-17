"""Compatibility boundary for the MCP Python SDK used by the server wiring."""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import re
import typing
from collections.abc import Iterable
from typing import Any

from mcp.server import Server

from . import __version__

MCP_SDK_RANGE = ">=1.0.0,<3"
MCP_SDK_REQUIREMENT = f"mcp{MCP_SDK_RANGE}"
MCP_SDK_REPAIR_COMMAND = (
    'python -m pip install -U '
    f'"drissionpage-mcp>={__version__}" "{MCP_SDK_REQUIREMENT}"'
)

CALLBACKS = "callbacks"
DECORATORS = "decorators"

_CALLBACK_NAMES = (
    "on_list_tools",
    "on_call_tool",
    "on_list_resources",
    "on_read_resource",
)
_DECORATOR_NAMES = ("list_tools", "list_resources", "read_resource")
_REQUEST_METHODS = {
    "tools/list": "ListToolsRequest",
    "tools/call": "CallToolRequest",
    "resources/list": "ListResourcesRequest",
    "resources/read": "ReadResourceRequest",
    "prompts/list": "ListPromptsRequest",
    "prompts/get": "GetPromptRequest",
}


def installed_mcp_sdk_version() -> str:
    """Return the installed MCP SDK version without assuming a module attribute."""

    try:
        return importlib.metadata.version("mcp")
    except importlib.metadata.PackageNotFoundError:
        pass

    try:
        module = importlib.import_module("mcp")
    except Exception as exc:  # pragma: no cover - dependency metadata normally exists.
        return f"unavailable: {exc}"
    return str(getattr(module, "__version__", "unknown"))


def is_supported_mcp_sdk_version(version: str) -> bool:
    """Return whether a version is inside the tested MCP SDK majors (1 and 2)."""

    match = re.match(r"^\s*(\d+)(?:\.|$)", version)
    if not match:
        return False
    return int(match.group(1)) in (1, 2)


def ensure_supported_mcp_sdk(version: str | None = None) -> str:
    """Fail before handler registration when the installed SDK is incompatible."""

    installed = version or installed_mcp_sdk_version()
    if is_supported_mcp_sdk_version(installed):
        return installed
    raise RuntimeError(
        f"Unsupported MCP Python SDK version {installed!r}. "
        f"drissionpage-mcp {__version__} requires {MCP_SDK_REQUIREMENT}. "
        f"Repair the environment with: {MCP_SDK_REPAIR_COMMAND}"
    )


def _constructor_has_callbacks() -> bool:
    for target in (Server, Server.__init__):
        try:
            params = inspect.signature(target).parameters
        except (TypeError, ValueError):  # pragma: no cover - introspection guard.
            continue
        if all(name in params for name in _CALLBACK_NAMES):
            return True
    return False


def _class_has_decorators() -> bool:
    return all(callable(getattr(Server, name, None)) for name in _DECORATOR_NAMES)


def server_api_style() -> str:
    """Detect the low-level Server API shape instead of trusting a version string."""

    if _constructor_has_callbacks():
        return CALLBACKS
    if _class_has_decorators():
        return DECORATORS
    raise RuntimeError(
        "Unsupported MCP Python SDK Server API shape; "
        f"drissionpage-mcp {__version__} requires {MCP_SDK_REQUIREMENT}. "
        f"Repair the environment with: {MCP_SDK_REPAIR_COMMAND}"
    )


def assert_server_shape(instance: Any, style: str) -> None:
    """Validate the constructed Server matches the detected API style."""

    if style == CALLBACKS:
        missing = [
            name
            for name in ("_request_handlers", "get_capabilities")
            if not hasattr(instance, name)
        ]
    else:
        missing = [
            name
            for name in (*_DECORATOR_NAMES, "request_handlers")
            if not hasattr(instance, name)
        ]
    if missing:
        raise RuntimeError(f"Incomplete MCP Server API ({style}): {missing}")


def install_request_handler_view(
    lowlevel_server: Any,
    handlers: dict[str, Any],
) -> None:
    """Expose a 1.x-style ``request_handlers`` view on a 2.x Server object.

    The 2.x low-level Server dispatches through constructor callbacks and has no
    public ``request_handlers`` mapping. Adding a read-only compatibility view
    keeps existing integrations and tests working while callbacks stay the
    source of truth. Only installed when the attribute is absent.
    """

    if hasattr(lowlevel_server, "request_handlers"):
        return

    from mcp import types

    type_to_method = {
        getattr(types, request_name): method
        for method, request_name in _REQUEST_METHODS.items()
        if getattr(types, request_name, None) is not None
    }

    def build_handler(method: str):
        async def handler(request: Any = None):
            callback = handlers.get(method)
            if callback is None:
                raise KeyError(method)
            params = getattr(request, "params", None)
            return await callback(None, params)

        return handler

    view = {
        request_type: build_handler(method)
        for request_type, method in type_to_method.items()
        if method in handlers
    }
    lowlevel_server.request_handlers = view


def serverresult_is_constructible() -> bool:
    """MCP 2.x exposes ServerResult as a typing.Union alias, not a model class."""

    from mcp import types

    candidate = getattr(types, "ServerResult", None)
    return candidate is not None and typing.get_origin(candidate) is None and isinstance(candidate, type)


def wrap_server_result(result: Any) -> Any:
    """Wrap a result for the 1.x dispatch layer; 2.x callbacks return results directly."""

    if not serverresult_is_constructible():
        return result
    from mcp.types import ServerResult

    return ServerResult(result)


def registered_mcp_methods(
    lowlevel_server: Any, callback_methods: Iterable[str] = ()
) -> frozenset[str]:
    """Return registered MCP methods in a version-independent form."""

    methods: set[str] = set(callback_methods)

    if server_api_style() == CALLBACKS:
        handlers = getattr(lowlevel_server, "_request_handlers", {}) or {}
        methods.update(str(name) for name in handlers)
        return frozenset(methods)

    handlers = getattr(lowlevel_server, "request_handlers", {}) or {}
    from mcp import types

    for method, request_name in _REQUEST_METHODS.items():
        request_type = getattr(types, request_name, None)
        if request_type is not None and request_type in handlers:
            methods.add(method)
    return frozenset(methods)


def model_field(obj: Any, *names: str, default: Any = None) -> Any:
    """Read a pydantic model attribute using snake_case or camelCase names."""

    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    dumped: dict[str, Any] = {}
    if hasattr(obj, "model_dump"):
        dumped = obj.model_dump(by_alias=True)
    for name in names:
        if name in dumped:
            return dumped[name]
    return default


__all__ = [
    "CALLBACKS",
    "DECORATORS",
    "MCP_SDK_RANGE",
    "MCP_SDK_REPAIR_COMMAND",
    "MCP_SDK_REQUIREMENT",
    "assert_server_shape",
    "ensure_supported_mcp_sdk",
    "install_request_handler_view",
    "installed_mcp_sdk_version",
    "is_supported_mcp_sdk_version",
    "model_field",
    "registered_mcp_methods",
    "server_api_style",
    "serverresult_is_constructible",
    "wrap_server_result",
]
