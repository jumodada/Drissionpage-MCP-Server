"""Test-only compatibility shims for MCP SDK model attribute naming.

MCP SDK 2.x switched pydantic model attributes to snake_case while keeping
camelCase only as validation/serialization aliases. The existing test suite
asserts the 1.x-style camelCase attributes and ``ServerResult.root`` wrapping.
This module installs those aliases on 2.x models so the suite exercises both
SDK generations without rewriting every assertion.
"""

from __future__ import annotations

from mcp import types

_ALIASES = {
    "CallToolResult": (
        ("isError", "is_error"),
        ("structuredContent", "structured_content"),
    ),
    "Tool": (
        ("inputSchema", "input_schema"),
        ("outputSchema", "output_schema"),
    ),
    "Resource": (("mimeType", "mime_type"),),
    "TextResourceContents": (("mimeType", "mime_type"),),
    "BlobResourceContents": (("mimeType", "mime_type"),),
    "TextContent": (("text", "text"),),
    "ToolAnnotations": (
        ("readOnlyHint", "read_only_hint"),
        ("destructiveHint", "destructive_hint"),
        ("idempotentHint", "idempotent_hint"),
        ("openWorldHint", "open_world_hint"),
    ),
    "InitializeResult": (
        ("serverInfo", "server_info"),
        ("protocolVersion", "protocol_version"),
    ),
}
_RESULT_MODELS = (
    "CallToolResult",
    "ListToolsResult",
    "ListResourcesResult",
    "ReadResourceResult",
    "ListPromptsResult",
    "GetPromptResult",
)


def _install_aliases() -> None:
    for model_name, pairs in _ALIASES.items():
        model = getattr(types, model_name, None)
        if model is None:
            continue
        for camel, snake in pairs:
            if camel == snake or hasattr(model, camel):
                continue
            setattr(model, camel, property(lambda self, name=snake: getattr(self, name)))

    for model_name in _RESULT_MODELS:
        model = getattr(types, model_name, None)
        if model is not None and not hasattr(model, "root"):
            setattr(model, "root", property(lambda self: self))


_install_aliases()
