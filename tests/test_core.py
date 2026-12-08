import json

import httpx
import pytest
from attest import runner
from attest.agent import Session, run_agent
from attest.evidence import Check, EvidenceError, EvidenceStore, Issue
from attest.profile import ProductProfile, VerificationTask
from attest.report import render_markdown
from attest.sandbox import ExecResult, SandboxClient, SandboxError
from attest.tools import build_tools
from tests.fakepi import FakePi
from tests.fixtures import PROFILE_PATH, TASK_PATH

TASK = VerificationTask.model_validate(
    {"title": "t", "criteria": [{"id": "a", "text": "A works"}, {"id": "b", "text": "B works"}]}
)


@pytest.fixture
def store(tmp_path):
    return EvidenceStore(tmp_path, TASK)


# -- profile ---------------------------------------------------------------------
def test_profile_loads_its_knowledge_and_task_loads_its_criteria():
    profile = ProductProfile.load(PROFILE_PATH)
    task = VerificationTask.load(TASK_PATH)
    assert "product.env" in profile.knowledge
    assert [c.id for c in task.criteria][0] == "list-loads"


def test_update_plan_selects_rules_and_reports_uncovered_paths():
    profile = ProductProfile.load(PROFILE_PATH)
    changed = ["api/catalog.go", "tools/import.go"]
    assert [r.name for r in profile.update_plan(changed)] == ["api"]
    assert profile.unmatched_paths(changed) == ["tools/import.go"]


def test_task_rejects_duplicate_ids_and_head_without_repo():
    with pytest.raises(ValueError):
        VerificationTask.model_validate({"title": "t", "criteria": [{"id": "a", "text": "x"}] * 2})
    with pytest.raises(ValueError):
        VerificationTask.model_validate({"title": "t", "head": "abc"})


# -- evidence and verdict ----------------------------------------------------------
def test_passed_check_without_evidence_is_rejected(store):
    with pytest.raises(EvidenceError):
        store.record_check(Check(criterion_id="a", title="x", status="passed", summary="s"))
    with pytest.raises(EvidenceError):
        store.record_check(Check(criterion_id="a", title="x", status="passed", summary="s", evidence=["A999"]))
    with pytest.raises(EvidenceError):
        store.record_check(Check(criterion_id="zzz", title="x", status="blocked", summary="s"))


def test_verdict_is_incomplete_until_every_criterion_passed(store):
    assert store.verdict() == "incomplete"
    ev = store.add_artifact("shell", ".txt", "out").id
    store.record_check(Check(criterion_id="a", title="x", status="passed", summary="s", evidence=[ev]))
    assert store.verdict() == "incomplete"
    store.record_check(Check(criterion_id="b", title="y", status="passed", summary="s", evidence=[ev]))
    assert store.verdict() == "passed"


def test_failed_check_or_high_issue_fails_and_error_wins(store):
    ev = store.add_artifact("shell", ".txt", "out").id
    for cid in ("a", "b"):
        store.record_check(Check(criterion_id=cid, title="x", status="passed", summary="s", evidence=[ev]))
    store.record_issue(Issue(severity="low", title="i", detail="d", evidence=[]))
    assert store.verdict() == "passed"
    store.record_issue(Issue(severity="high", title="i", detail="d", evidence=[ev]))
    assert store.verdict() == "failed"
    store.record_check(Check(criterion_id="a", title="x", status="failed", summary="s", evidence=[ev]))
    assert store.criterion_status("a") == "failed"
    store.error = "boom"
    assert store.verdict() == "error"


def test_report_renders_from_manifest(store, tmp_path):
    ev = store.add_artifact("screenshot", ".png", b"png", "list page").id
    store.record_check(Check(criterion_id="a", title="List loads", status="passed", summary="ok", evidence=[ev]))
    store.notes["undeployed_paths"] = ["tools/import.go"]
    manifest = store.close()
    text = render_markdown(manifest)
    assert "INCOMPLETE" in text and "| b | B works | not_verified |" in text
    assert f"[{ev}](artifacts/{ev}-screenshot.png)" in text and "tools/import.go" in text
    assert json.loads((tmp_path / "manifest.json").read_text())["verdict"] == "incomplete"


# -- sandbox client ----------------------------------------------------------------
def _client(handler):
    return SandboxClient("", http=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://sb"))


def test_exec_returns_completed_result():
    def handler(request):
        assert request.url.path == "/api/shell/exec-command"
        assert json.loads(request.content)["command"] == "echo hi"
        return httpx.Response(200, json={"code": 200, "data": {"session_id": "s", "status": "completed", "returncode": 0, "output": "hi"}})

    result = _client(handler).exec("echo hi")
    assert result.ok and result.output == "hi"


def test_exec_kills_and_reports_timeout():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        data = {
            "/api/shell/exec-command": {"session_id": "s", "status": "running"},
            "/api/shell/read-shell-output": {"session_id": "s", "output": "partial"},
            "/api/shell/kill-process": {"status": "terminated", "returncode": -9},
        }[request.url.path]
        return httpx.Response(200, json={"code": 200, "data": data})

    result = _client(handler).exec("sleep 999", timeout=1)
    assert result.timed_out and not result.ok and result.output == "partial"
    assert calls[-1] == "/api/shell/kill-process"


def test_exec_raises_on_business_error():
    with pytest.raises(SandboxError):
        _client(lambda r: httpx.Response(200, json={"code": 500, "msg": "bad"})).exec("x")


# -- agent loop ----------------------------------------------------------------------
class FakeSandbox:
    def __init__(self):
        self.commands = []

    def exec(self, command, cwd=None, timeout=120):
        self.commands.append((command, cwd))
        return ExecResult(returncode=0, output="3 rows")


PLAN = [{"criterion_id": "a", "actions": "query", "evidence": "rows"}, {"criterion_id": "b", "actions": "query", "evidence": "rows"}]


def _agent(store, turns, planned=True, sandbox=None, **limits):
    """Run scripted turns through the real bridge and pacing; returns the fake pi."""
    if planned:
        store.notes["plan"] = PLAN
    pi = FakePi(turns)
    limits = {"max_steps": 0, "max_minutes": 0, **limits}
    run_agent(pi.start, build_tools(sandbox or FakeSandbox(), browser=None, store=store), "task", store, **limits)
    return pi


def _probes(n):
    return [[("shell", {"command": f"probe {i}", "evidence_note": f"probe {i}"})] for i in range(n)]


def _check(criterion, status="passed", evidence=("A001",)):
    return ("record_check", {"title": criterion, "status": status, "summary": "3 rows", "evidence": list(evidence), "criterion_id": criterion})


FINISH_TURN = [("finish", {"summary": "done"})]


def test_agent_records_checks_with_evidence_and_finishes(store):
    pi = _agent(store, [
        [_check("a", evidence=())],
        [("shell", {"command": "psql -c 'select 1'", "evidence_note": "db rows"})],
        [_check("a")],
        "I think I am done.",
        [_check("b", status="blocked", evidence=())],
        FINISH_TURN,
    ])
    assert store.notes["stop_reason"] == "finished" and store.notes["turns"] == 6
    assert [c.status for c in store.checks] == ["passed", "blocked"]
    assert store.verdict() == "incomplete"
    assert "ERROR: EvidenceError" in pi.results[0]  # the evidence-free check came back as an error
    assert "['b']" in pi.prompts()[1]  # the model was told which criteria were still open
    assert {"record_check", "shell", "plan", "finish"} <= {spec["name"] for spec in pi.specs}
    assert pi.specs[0]["parameters"]["type"] == "object"


def test_agent_stops_at_step_budget(store):
    pi = _agent(store, _probes(5), max_steps=3)
    assert store.notes["stop_reason"] == "step budget of 3 exhausted" and store.notes["turns"] == 3
    assert pi.sent[-1] == {"type": "abort"}


def test_aborted_attempt_does_not_count_as_a_completed_turn(store):
    sent = []
    session = Session([], store, lambda **command: sent.append(command), max_steps=1)
    session.turn_ended({"role": "assistant", "stopReason": "toolUse"})
    session.turn_ended({"role": "assistant", "stopReason": "aborted", "errorMessage": "This operation was aborted"})

    assert sent == [{"type": "abort"}]
    assert session.turns == 1 and session.settled()
    assert store.notes["stop_reason"] == "step budget of 1 exhausted"
    events = [json.loads(line) for line in (store.run_dir / "timeline.jsonl").read_text().splitlines()]
    assert events[-1]["event"] == "model_attempt" and events[-1]["outcome"] == "aborted"


def test_failed_model_attempt_only_errors_if_pi_settles_before_recovery(store):
    session = Session([], store, lambda **command: None)
    failed = {"role": "assistant", "stopReason": "error", "errorMessage": "synthetic provider failure"}
    session.turn_ended(failed)
    assert session.turns == 0
    with pytest.raises(RuntimeError, match="synthetic provider failure"):
        session.settled()

    session.turn_ended({"role": "assistant", "stopReason": "stop"})
    assert session.turns == 1 and not session.settled()


def test_agent_stops_when_the_model_twice_stops_calling_tools(store):
    _agent(store, ["thinking", "still thinking"])
    assert store.notes["stop_reason"] == "model stopped calling tools"


def test_nothing_runs_before_a_plan_that_covers_every_criterion(store):
    pi = _agent(store, [
        _probes(1)[0],
        [("plan", {"steps": PLAN[:1]})],
        [("plan", {"steps": PLAN})],
        _probes(1)[0],
        FINISH_TURN,
    ], planned=False)
    assert "call plan first" in pi.results[0] and "no step for ['b']" in pi.results[1]
    assert pi.results[2] == "plan recorded" and "saved as evidence A001" in pi.results[3]
    assert "Plan:" in pi.ledgers[-1] and "- a: query -> rows" in pi.ledgers[-1]


# -- incremental update ----------------------------------------------------------------
class FakeContainerSandbox:
    def __init__(self, commit, fail_on=None):
        self.image_commit = commit
        self.client = FakeSandbox()
        self.files = []
        if fail_on:
            ok = self.client.exec
            self.client.exec = lambda c, cwd=None, timeout=120: (
                ExecResult(returncode=1, output="BUILD FAILURE") if fail_on in c else ok(c, cwd, timeout))

    def put_file(self, directory, name, data):
        self.files.append((directory, name, data))


def _fake_git(monkeypatch, files):
    def git(repo, *args):
        assert args[-1] == "base123..head456"
        return ("\n".join(files) if "--name-only" in args else "PATCH").encode()

    monkeypatch.setattr(runner, "_git", git)


def test_update_applies_patch_then_runs_matching_rules(store, monkeypatch):
    _fake_git(monkeypatch, ["frontend/src/a.tsx", "docs/x.md"])
    profile = ProductProfile.load(PROFILE_PATH)
    task = VerificationTask.model_validate({"title": "t", "repo": "/r", "head": "head456"})
    sandbox = FakeContainerSandbox("base123")
    assert runner.apply_update(sandbox, profile, task, store) == "PATCH"
    assert sandbox.files[-1] == ("/tmp", "attest.patch", b"PATCH")
    assert [c for c, _ in sandbox.client.commands][1:] == [
        "git apply --whitespace=nowarn /tmp/attest.patch",
        "/etc/attest/update/frontend.sh",
        "/etc/attest/update/restart.sh",
    ]
    assert all(cwd == "/opt/src" for _, cwd in sandbox.client.commands)
    assert store.notes["undeployed_paths"] == ["docs/x.md"]


def test_update_fails_loudly_on_build_failure_or_missing_label(store, monkeypatch):
    _fake_git(monkeypatch, ["frontend/src/a.tsx"])
    profile = ProductProfile.load(PROFILE_PATH)
    task = VerificationTask.model_validate({"title": "t", "repo": "/r", "head": "head456"})
    with pytest.raises(SandboxError, match="BUILD FAILURE"):
        runner.apply_update(FakeContainerSandbox("base123", fail_on="frontend.sh"), profile, task, store)
    with pytest.raises(SandboxError, match="label"):
        runner.apply_update(FakeContainerSandbox(None), profile, task, store)


def test_medium_issue_fails_the_run_and_low_does_not(store):
    ev = store.add_artifact("shell", ".txt", "out").id
    for cid in ("a", "b"):
        store.record_check(Check(criterion_id=cid, title="x", status="passed", summary="s", evidence=[ev]))
    store.record_issue(Issue(severity="low", title="noise", detail="d", evidence=[]))
    assert store.verdict() == "passed"
    store.record_issue(Issue(severity="medium", title="blank column", detail="d", evidence=[ev]))
    assert store.verdict() == "failed"
    text = render_markdown(store.manifest())
    assert "FAILED" in text and "medium or high severity issue" in text


def test_trace_text_keeps_words_and_names_the_tools_called():
    from attest.agent import message_text

    message = {"content": [
        {"type": "thinking", "thinking": "Plan the delete"}, {"type": "text", "text": "Deleting item-01 now"},
        {"type": "toolCall", "name": "browser_click", "arguments": {}},
    ]}
    assert message_text(message) == ("Plan the delete\nDeleting item-01 now", ["browser_click"])
    assert message_text({"content": "plain"}) == ("plain", [])


# -- memory, pacing and budget of the run ---------------------------------------------------
def test_ledger_lists_held_evidence_checks_and_open_criteria_before_every_turn(store):
    pi = _agent(store, [*_probes(2), [_check("a")], FINISH_TURN], max_steps=40)
    assert pi.ledgers[1].count("A00") == 1
    last = pi.ledgers[-1]
    assert "A001 (shell): probe 0" in last and "A002 (shell): probe 1" in last
    assert "a=passed" in last and "['b']" in last and "Turns used: 3 of 40" in last


def test_agent_is_reminded_when_it_records_nothing(store):
    from attest.agent import STALL_TURNS

    pi = _agent(store, [*_probes(STALL_TURNS), FINISH_TURN])
    assert len(pi.steers()) == 1 and "Record a check now" in pi.steers()[0]


def test_agent_wraps_up_with_record_tools_before_the_step_budget_ends(store):
    pi = _agent(store, [*_probes(17), [_check("a")], FINISH_TURN], max_steps=20)
    # turns 1-15 explore; the last five are reserved for recording
    assert "step budget of 20 is nearly spent" in pi.steers()[-1] and "record_check" in pi.steers()[-1]
    assert pi.steers()[-1] in pi.ledgers[15]
    assert "not available now" in pi.results[15] and "not available now" in pi.results[16]
    assert len(store.artifacts) == 15
    assert [c.criterion_id for c in store.checks] == ["a"]
    assert store.notes["stop_reason"] == "wrapped up at the step budget of 20"


def test_agent_is_stopped_when_the_wrap_up_turns_run_out(store):
    pi = _agent(store, _probes(30), max_steps=20)
    assert store.notes["stop_reason"] == "step budget of 20 exhausted" and store.notes["turns"] == 20
    assert pi.sent[-1] == {"type": "abort"}


def test_agent_wraps_up_at_the_time_limit(store):
    now = [0]

    class SlowSandbox(FakeSandbox):
        def exec(self, command, cwd=None, timeout=120):
            now[0] += 40
            return super().exec(command, cwd, timeout)

    _agent(store, [*_probes(3), FINISH_TURN], sandbox=SlowSandbox(), max_minutes=1, clock=lambda: now[0])
    assert len(store.artifacts) == 2
    assert store.notes["stop_reason"] == "wrapped up at the time limit of 1 minutes"


def test_agent_is_told_its_budget(store):
    pi = _agent(store, [FINISH_TURN], max_steps=40, max_minutes=10)
    assert "40 turns" in pi.prompts()[0] and "10 minutes" in pi.prompts()[0]


def test_run_fails_loudly_when_pi_dies(store):
    class DeadPi(FakePi):
        def send(self, **command):
            self.emit({"type": "exit"})

        def diagnostics(self):
            return "Cannot find module extension.ts"

    with pytest.raises(RuntimeError, match="Cannot find module"):
        run_agent(DeadPi([]).start, [], "task", store)


# -- errors a person can read --------------------------------------------------------------
def test_browser_timeouts_are_explained_to_the_model():
    from attest.browser import readable_error

    missing = TimeoutError('Locator.click: Timeout 15000ms exceeded.\nCall log:\n  - waiting for locator("role=button[name=\\"未知\\"]").first\n')
    text = readable_error(missing)
    assert "no element matched" in text and "ref" in text and "Call log" not in text
    hidden = TimeoutError("Locator.click: Timeout 15000ms exceeded.\nCall log:\n  - locator resolved to <input type=\"radio\"/>\n    - element is not visible\n")
    assert "not visible" in readable_error(hidden) and "<input type=\"radio\"/>" in readable_error(hidden)
    assert readable_error(ValueError("bad value")) == "ValueError: bad value"


def test_run_error_is_summarised_with_its_stage_and_a_likely_cause():
    from attest.report import summarize_error

    killed = SandboxError("update step 'web' failed:\n\n> build\nCreating an optimized production build...\nKilled\nnpm notice\n")
    summary = summarize_error(killed, "applying the change")
    assert summary.startswith("Failed while applying the change: update step 'web' failed")
    assert "out of memory" in summary and "npm notice" not in summary
    dropped = summarize_error(httpx.RemoteProtocolError("Server disconnected without sending a response."), "applying the change")
    assert "container" in dropped and "Server disconnected" in dropped


def test_report_leads_with_the_error_summary_and_says_why_the_run_stopped(store):
    store.error = "Traceback (most recent call last):\n  File x\nSandboxError: update step 'web' failed"
    store.notes.update(error_summary="Failed while applying the change: update step 'web' failed", stop_reason="step budget of 80 exhausted", turns=80)
    text = render_markdown(store.manifest())
    assert text.index("Failed while applying the change") < text.index("<details>") < text.index("Traceback")
    assert "| stopped | `step budget of 80 exhausted` |" in text and "| turns | `80` |" in text


# -- roll-up of several checks for one criterion ----------------------------------------------
def _recorded(store, *statuses, criterion="a"):
    evidence = [store.add_artifact("shell", ".txt", "out").id]
    for status in statuses:
        store.record_check(Check(criterion_id=criterion, title=criterion, status=status, summary="s", evidence=evidence))


def test_a_later_check_supersedes_an_earlier_unfinished_one(store):
    _recorded(store, "not_verified", "passed")
    _recorded(store, "blocked", "passed", criterion="b")
    assert store.criterion_status("a") == "passed" and store.criterion_status("b") == "passed"
    assert store.verdict() == "passed"


def test_a_failed_check_is_never_superseded_and_a_retraction_counts(store):
    _recorded(store, "failed", "passed")
    _recorded(store, "passed", "not_verified", criterion="b")
    assert store.criterion_status("a") == "failed" and store.criterion_status("b") == "not_verified"
    assert store.verdict() == "failed"


def test_checks_outside_the_criteria_still_have_to_pass(store):
    _recorded(store, "passed")
    _recorded(store, "passed", criterion="b")
    evidence = [store.add_artifact("shell", ".txt", "out").id]
    store.record_check(Check(title="extra", status="not_verified", summary="s", evidence=evidence))
    assert store.verdict() == "incomplete"
