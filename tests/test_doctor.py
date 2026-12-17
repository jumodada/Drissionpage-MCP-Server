"""Doctor/self-test diagnostics coverage."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

import drissionpage_mcp.doctor as doctor
from drissionpage_mcp.doctor import format_diagnostics, run_diagnostics


def test_doctor_reports_versions_and_skips_browser_launch_by_default() -> None:
    report = run_diagnostics()

    assert report["ok"] is True
    check_names = {item["name"] for item in report["checks"]}
    assert {
        "python",
        "mcp_package",
        "mcp_supported",
        "mcp_server_wiring",
        "drissionpage_package",
        "drissionpage_supported",
        "package_import",
        "package_metadata",
        "public_surface",
        "browser_launch",
    } <= check_names
    browser_launch = next(
        item for item in report["checks"] if item["name"] == "browser_launch"
    )
    assert browser_launch["ok"] is True
    assert "skipped" in browser_launch["detail"]
    server_wiring = next(
        item for item in report["checks"] if item["name"] == "mcp_server_wiring"
    )
    assert server_wiring["ok"] is True
    assert "69 tools" in server_wiring["detail"]


def test_doctor_reports_installation_source_and_public_surface() -> None:
    report = run_diagnostics()
    checks = {item["name"]: item for item in report["checks"]}

    assert (
        "drissionpage_mcp/__init__.py; source_tree="
        in checks["package_import"]["detail"]
    )
    assert "source_tree=" in checks["package_import"]["detail"]
    assert checks["package_metadata"]["ok"] is True
    assert "metadata_version=" in checks["package_metadata"]["detail"]
    assert checks["public_surface"]["ok"] is True
    assert "69 tools" in checks["public_surface"]["detail"]
    assert "0 prompts" in checks["public_surface"]["detail"]
    assert "1 resource" in checks["public_surface"]["detail"]


def test_doctor_flags_installed_metadata_version_mismatch(monkeypatch) -> None:
    monkeypatch.setattr(
        doctor,
        "_distribution_metadata",
        lambda: {
            "version": "0.8.0",
            "location": "/tmp/site-packages",
        },
    )
    monkeypatch.setattr(doctor, "_is_source_tree", lambda: False)
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")

    report = run_diagnostics()
    metadata_check = next(
        item for item in report["checks"] if item["name"] == "package_metadata"
    )
    assert report["ok"] is False
    assert metadata_check["ok"] is False
    assert "match=no" in metadata_check["detail"]


def test_format_diagnostics_includes_parseable_json_result() -> None:
    report = run_diagnostics()
    text = format_diagnostics(report)

    assert "DrissionPage MCP doctor" in text
    assert "### JSON_RESULT" in text
    payload = json.loads(re.search(r"```json\n(.*?)\n```", text, re.S).group(1))
    assert payload["version"] == report["version"]
    assert payload["checks"]


def test_package_version_falls_back_to_module_attribute(monkeypatch) -> None:
    def missing_distribution(_name: str) -> str:
        raise doctor.importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(doctor.importlib.metadata, "version", missing_distribution)
    monkeypatch.setattr(
        doctor.importlib,
        "import_module",
        lambda _name: SimpleNamespace(__version__="9.9.9"),
    )

    assert doctor._package_version("example") == "9.9.9"


def test_package_version_reports_unavailable_when_import_fails(monkeypatch) -> None:
    def missing_distribution(_name: str) -> str:
        raise doctor.importlib.metadata.PackageNotFoundError

    def fail_import(_name: str):
        raise RuntimeError("broken import")

    monkeypatch.setattr(doctor.importlib.metadata, "version", missing_distribution)
    monkeypatch.setattr(doctor.importlib, "import_module", fail_import)

    assert doctor._package_version("example").startswith("unavailable: broken import")


def test_find_browser_uses_environment_path_and_reports_none(monkeypatch) -> None:
    monkeypatch.setenv("CHROME_PATH", "/tmp/chrome")
    monkeypatch.setattr(doctor.os.path, "exists", lambda path: path == "/tmp/chrome")

    assert doctor._find_browser() == "/tmp/chrome"

    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.delenv("DP_BROWSER_PATH", raising=False)
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)
    monkeypatch.setattr(doctor.os.path, "exists", lambda _path: False)
    monkeypatch.setattr(doctor.sys, "platform", "linux")

    assert doctor._find_browser() is None


def test_run_diagnostics_reports_actionable_hints_for_old_python_and_no_browser(
    monkeypatch,
) -> None:
    monkeypatch.setattr(doctor.sys, "version_info", (3, 9, 18))
    monkeypatch.setattr(doctor, "_find_browser", lambda: None)

    report = doctor.run_diagnostics()

    assert report["ok"] is False
    assert "Use Python 3.10 or newer." in report["hints"]
    assert any("Install Chrome/Chromium" in hint for hint in report["hints"])


def test_run_diagnostics_warns_when_chrome_sandbox_is_disabled(monkeypatch) -> None:
    monkeypatch.setenv("DP_NO_SANDBOX", "1")
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")

    report = doctor.run_diagnostics()

    assert report["ok"] is True
    assert any("Chrome sandbox is disabled" in hint for hint in report["hints"])


def test_run_diagnostics_rejects_unsupported_mcp_sdk(monkeypatch) -> None:
    def fake_package_version(name: str) -> str:
        return "3.0.0" if name == "mcp" else "4.1.1.4"

    monkeypatch.setattr(doctor, "_package_version", fake_package_version)
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")
    monkeypatch.setattr(
        doctor,
        "_server_wiring_check",
        lambda: (False, "RuntimeError: unsupported MCP SDK 3.0.0"),
    )

    report = doctor.run_diagnostics()

    assert report["ok"] is False
    supported = next(
        item for item in report["checks"] if item["name"] == "mcp_supported"
    )
    wiring = next(
        item for item in report["checks"] if item["name"] == "mcp_server_wiring"
    )
    assert supported["ok"] is False
    assert "supported range: >=1.0.0,<3" in supported["detail"]
    assert wiring["ok"] is False
    assert any("mcp>=1.0.0,<3" in hint for hint in report["hints"])


def test_run_diagnostics_fails_when_server_handler_registration_breaks(
    monkeypatch,
) -> None:
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")
    monkeypatch.setattr(
        doctor,
        "_server_wiring_check",
        lambda: (False, "AttributeError: Server has no list_tools"),
    )

    report = doctor.run_diagnostics()

    assert report["ok"] is False
    wiring = next(
        item for item in report["checks"] if item["name"] == "mcp_server_wiring"
    )
    assert wiring["ok"] is False
    assert "Server has no list_tools" in wiring["detail"]
    assert any("server wiring" in hint.lower() for hint in report["hints"])


def test_doctor_redacts_navigation_patterns_and_counts_entries(monkeypatch) -> None:
    monkeypatch.setenv("DP_MCP_NAV_ALLOWLIST", "one.test, two.test, ")
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")

    report = doctor.run_diagnostics()
    config = next(item for item in report["checks"] if item["name"] == "config")
    payload = json.loads(config["detail"])

    assert payload["DP_MCP_NAV_ALLOWLIST"] == {
        "configured": True,
        "value": "<redacted>",
        "count": 2,
    }
    assert "one.test" not in config["detail"]


def test_doctor_reports_existing_and_creatable_profile_paths(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")

    monkeypatch.setenv("DP_USER_DATA_PATH", str(tmp_path))
    existing = doctor.run_diagnostics()
    existing_check = next(
        item for item in existing["checks"] if item["name"] == "profile_path"
    )
    assert existing_check["ok"] is True
    assert existing_check["detail"].endswith("exists")

    monkeypatch.setenv("DP_USER_DATA_PATH", str(tmp_path / "new-profile"))
    creatable = doctor.run_diagnostics()
    creatable_check = next(
        item for item in creatable["checks"] if item["name"] == "profile_path"
    )
    assert creatable_check["ok"] is True
    assert creatable_check["detail"].endswith("parent writable")


def test_doctor_warns_when_profile_parent_is_not_writable(monkeypatch) -> None:
    monkeypatch.setenv("DP_USER_DATA_PATH", "/missing/profile")
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")
    monkeypatch.setattr(doctor.os.path, "exists", lambda _path: False)
    monkeypatch.setattr(doctor.os.path, "isdir", lambda _path: False)

    report = doctor.run_diagnostics()
    profile = next(item for item in report["checks"] if item["name"] == "profile_path")

    assert profile["ok"] is False
    assert profile["detail"].endswith("parent not writable")
    assert any("parent directory is not writable" in hint for hint in report["hints"])


@pytest.mark.parametrize("version", ["4.1.1.4", "4.2.0", "5.0.0b0", "5.1.0"])
def test_supported_drissionpage_versions_cover_major_four_and_five(
    version: str,
) -> None:
    assert doctor.is_supported_drissionpage_version(version) is True


@pytest.mark.parametrize("version", ["3.9.9", "6.0.0", "unavailable"])
def test_unsupported_drissionpage_versions_are_rejected(version: str) -> None:
    assert doctor.is_supported_drissionpage_version(version) is False


def test_run_diagnostics_rejects_drissionpage_6_and_reports_upload_root(
    monkeypatch,
) -> None:
    def fake_package_version(name: str) -> str:
        return "6.0.0b0" if name == "DrissionPage" else "1.0.0"

    monkeypatch.setattr(doctor, "_package_version", fake_package_version)
    monkeypatch.setenv("DP_MCP_UPLOAD_ROOT", "/tmp/uploads")
    monkeypatch.setattr(doctor, "_find_browser", lambda: "/tmp/chrome")

    report = doctor.run_diagnostics()

    assert report["ok"] is False
    supported = next(
        item for item in report["checks"] if item["name"] == "drissionpage_supported"
    )
    assert supported["ok"] is False
    assert any("DrissionPage 6.0.0b0 is not supported" in hint for hint in report["hints"])
    config = next(item for item in report["checks"] if item["name"] == "config")
    assert "DP_MCP_UPLOAD_ROOT" in config["detail"]


def test_run_diagnostics_launch_browser_success_and_failure(monkeypatch) -> None:
    class FakeCompat:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.quit_calls = []

        def create_browser(self):
            if self.fail:
                raise RuntimeError("launch failed")
            return object()

        def quit_browser(self, browser) -> None:
            self.quit_calls.append(browser)

    compat = FakeCompat()
    monkeypatch.setitem(
        __import__("sys").modules,
        "drissionpage_mcp.compat",
        SimpleNamespace(
            create_browser=compat.create_browser,
            quit_browser=compat.quit_browser,
        ),
    )

    success = doctor.run_diagnostics(launch_browser=True)

    assert success["ok"] is True
    launch = next(
        item for item in success["checks"] if item["name"] == "browser_launch"
    )
    assert launch == {
        "name": "browser_launch",
        "ok": True,
        "detail": "launched successfully",
    }
    assert compat.quit_calls

    failing_compat = FakeCompat(fail=True)
    monkeypatch.setitem(
        __import__("sys").modules,
        "drissionpage_mcp.compat",
        SimpleNamespace(
            create_browser=failing_compat.create_browser,
            quit_browser=failing_compat.quit_browser,
        ),
    )

    failure = doctor.run_diagnostics(launch_browser=True)

    assert failure["ok"] is False
    launch = next(
        item for item in failure["checks"] if item["name"] == "browser_launch"
    )
    assert launch["ok"] is False
    assert "RuntimeError: launch failed" in launch["detail"]
    assert any("Browser launch failed" in hint for hint in failure["hints"])


def test_format_diagnostics_includes_hints() -> None:
    text = doctor.format_diagnostics(
        {
            "ok": False,
            "version": "0.test",
            "platform": {},
            "checks": [{"name": "browser", "ok": False, "detail": "missing"}],
            "hints": ["Install Chromium"],
        }
    )

    assert "hints:" in text
    assert "  - Install Chromium" in text
