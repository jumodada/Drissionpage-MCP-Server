"""MCP Python SDK compatibility boundary coverage."""

from __future__ import annotations

import pytest

import drissionpage_mcp.mcp_compat as mcp_compat


@pytest.mark.parametrize(
    "version",
    ["1.0.0", "1.12.4", "1.29.0", "1.99.0rc1", "2.0.0", "2.3.0", "2.99.0rc1"],
)
def test_supported_mcp_sdk_versions_cover_major_one_and_two(version: str) -> None:
    assert mcp_compat.is_supported_mcp_sdk_version(version) is True


@pytest.mark.parametrize("version", ["0.9.9", "3.0.0", "3.0.0a1", "unavailable"])
def test_unsupported_mcp_sdk_versions_are_rejected(version: str) -> None:
    assert mcp_compat.is_supported_mcp_sdk_version(version) is False


def test_ensure_supported_mcp_sdk_returns_supported_version() -> None:
    assert mcp_compat.ensure_supported_mcp_sdk("2.3.0") == "2.3.0"


def test_ensure_supported_mcp_sdk_raises_actionable_install_error() -> None:
    with pytest.raises(RuntimeError) as exc_info:
        mcp_compat.ensure_supported_mcp_sdk("3.0.0")

    message = str(exc_info.value)
    assert "3.0.0" in message
    assert "mcp>=1.0.0,<3" in message
    assert "python -m pip install" in message
    assert "drissionpage-mcp>=0.9.0" in message


def test_server_api_style_matches_installed_sdk() -> None:
    assert mcp_compat.server_api_style() in {
        mcp_compat.CALLBACKS,
        mcp_compat.DECORATORS,
    }


def test_registered_mcp_methods_normalizes_callback_style() -> None:
    class FakeLowlevelServer:
        _request_handlers = {
            "tools/list": object(),
            "tools/call": object(),
        }

    methods = mcp_compat.registered_mcp_methods(
        FakeLowlevelServer(),
        ("resources/list", "resources/read"),
    )
    assert methods == frozenset(
        {"tools/list", "tools/call", "resources/list", "resources/read"}
    )


def test_model_field_reads_snake_case_and_alias_fallbacks() -> None:
    class Model:
        structured_content = {"ok": True}

        def model_dump(self, by_alias: bool = False):  # noqa: ARG002
            return {"isError": False}

    assert mcp_compat.model_field(Model(), "structuredContent", "structured_content") == {
        "ok": True
    }
    assert mcp_compat.model_field(Model(), "isError", "is_error") is False
    assert mcp_compat.model_field(Model(), "missing", default="fallback") == "fallback"
