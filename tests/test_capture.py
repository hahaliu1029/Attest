import json
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from attest.agent import run_agent
from attest.browser import Browser
from attest.evidence import EvidenceStore
from attest.profile import VerificationTask
from attest.report import render_markdown
from attest.sandbox import ExecResult
from attest.tools import build_tools
from tests.fakepi import FakePi


def test_fixture_password_is_used_without_entering_agent_or_report(tmp_path):
    password = 'fixture-$"密钥'
    store = EvidenceStore(tmp_path, VerificationTask(title="Fixture login"))

    def exec_command(command, timeout):
        output = f"fixture-user\n{password}\n" if "printf" in command else f"config contains {password}"
        return ExecResult(returncode=0, output=output)

    def fill(target, value):
        assert target == "#password"
        assert value == password
        raise RuntimeError(f"fill failed for {value}")

    tools = build_tools(SimpleNamespace(exec=exec_command), SimpleNamespace(fill=fill), store)
    store.notes["plan"] = [{"criterion_id": "-", "actions": "-", "evidence": "-"}]
    pi = FakePi([
        [("browser_fill_fixture", {"target": "#password", "field": "password"}), ("shell", {"command": "read config", "evidence_note": "config"})],
        [("finish", {"summary": "done"})],
    ])
    run_agent(pi.start, tools, "Test the fixture", store, max_steps=0, max_minutes=0)
    assert pi.results[:2] == ["ERROR: RuntimeError: fill failed for [redacted]", "[exit code 0]\nconfig contains [redacted]\nsaved as evidence A001"]
    store.notes["exception"] = {"detail": f"debug: {password}"}
    manifest = store.close()
    timeline = [json.loads(line) for line in (tmp_path / "timeline.jsonl").read_text().splitlines()]
    assert timeline[0]["result"] == "ERROR: RuntimeError: fill failed for [redacted]"
    assert manifest["notes"]["exception"]["detail"] == "debug: [redacted]"
    assert password not in render_markdown(manifest)
    assert "config contains [redacted]" in (tmp_path / "artifacts/A001-shell.txt").read_text()


def test_network_evidence_omits_auth_and_preserves_a_wide_list(tmp_path):
    store = EvidenceStore(tmp_path, VerificationTask(title="List"))
    browser = Browser("", store)
    base_url = "http://127.0.0.1:8443/api"
    rows = [{"id": i, "title": f"Task {i}", "detail": "x" * 1000} for i in range(3)]

    def request(path, response_body):
        return SimpleNamespace(
            resource_type="xhr", method="POST", url=f"{base_url}/{path}", post_data='{"page":1}',
            response=lambda: SimpleNamespace(status=200, text=lambda: json.dumps(response_body)),
        )

    browser._on_request_finished(request("v2/auth/login", {"data": "login-token"}))
    browser._on_request_finished(request("v1/queue/tasks?token=query-token", {
        "data": {"total": 3, "rows": rows, "access_token": "nested-token"},
    }))
    assert "no XHR" in browser.network("/auth/login", "login")
    assert "Task 2" in browser.network("/queue/tasks", "queued tasks")
    store.close()
    raw = (tmp_path / "artifacts/A001-network.json").read_text()
    assert not any(secret in raw for secret in ("login-token", "query-token", "nested-token"))
    evidence = json.loads(raw)
    assert len(evidence) == 1
    assert json.loads(evidence[0]["response_body"])["data"]["rows"] == rows


@pytest.mark.parametrize("message", ["new", "missing", "stale"])
def test_click_captures_transient_message_before_settling(tmp_path, monkeypatch, message):
    task = VerificationTask(title="Confirmed delete", criteria=[{"id": "delete-works", "text": "Show success"}])
    store = EvidenceStore(tmp_path, task)
    actions = Mock()
    actions.is_visible.return_value = message == "stale"
    actions.screenshot.return_value = b"screenshot bytes"
    if message == "missing":
        actions.wait_for_text.side_effect = AssertionError("Text did not enter the viewport")

    target = 'role=button[name="确 认"]'
    message_locator = Mock()
    visible_locator = object()
    notice = SimpleNamespace(is_visible=actions.is_visible)
    message_locator.and_.return_value.first = notice
    locators = {target: SimpleNamespace(first=SimpleNamespace(click=actions.click)), "aria-ref=e7": SimpleNamespace(click=actions.click), ":visible": visible_locator,
                "body": SimpleNamespace(aria_snapshot=lambda mode: "- main: task queue")}
    browser = Browser("", store)
    browser.page = SimpleNamespace(
        locator=locators.__getitem__, get_by_text=Mock(return_value=message_locator),
        screenshot=actions.screenshot, wait_for_load_state=actions.settle,
        url="http://localhost/queue", title=lambda: "Task queue",
    )
    expect = Mock(return_value=SimpleNamespace(to_be_in_viewport=actions.wait_for_text))
    monkeypatch.setattr("playwright.sync_api.expect", expect)
    sandbox = SimpleNamespace(exec=Mock(return_value=ExecResult(returncode=0, output="")))
    tools = {tool.name: tool for tool in build_tools(sandbox, browser, store)}

    result = tools["browser_click"].invoke({"target": target, "capture_text": "删除成功"})

    browser.page.get_by_text.assert_called_once_with("删除成功", exact=True)
    message_locator.and_.assert_called_once_with(visible_locator)
    expected = [call.is_visible(), call.click()]
    if message != "stale":
        expect.assert_called_once_with(notice)
        expected.append(call.wait_for_text(ratio=1, timeout=8_000))
    if message == "new":
        expected.append(call.screenshot(full_page=False, animations="disabled", timeout=4_000))
        assert "Observed '删除成功' and saved screenshot as evidence A001" in result
        tools["record_check"].invoke({
            "criterion_id": "delete-works", "title": "Delete", "status": "passed",
            "summary": "The notice appeared", "evidence": ["A001"],
        })
        assert (tmp_path / "artifacts/A001-screenshot.png").read_bytes() == b"screenshot bytes"
    else:
        assert result.startswith(f"clicked {target}") and "screenshot" in result
        assert not store.artifacts
    assert result.endswith("- main: task queue")  # the page after the click, without a snapshot call
    assert actions.mock_calls == [*expected, call.settle("networkidle", timeout=8_000)]

    manifest = store.close()
    image = "![Screenshot evidence A001](artifacts/A001-screenshot.png)"
    assert (image in render_markdown(manifest)) == (message == "new")
