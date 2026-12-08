"""Change areas: the behaviours a diff can affect are tracked like criteria, so a run cannot
finish or pass without having examined what the change touches."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from attest import agent, runner
from attest.agent import ModelConfig, build_user_prompt, run_agent
from attest.change import split_diff
from attest.evidence import ChangeArea, Check, EvidenceError, EvidenceStore
from attest.profile import ProductProfile, VerificationTask
from attest.report import render_markdown
from attest.sandbox import ExecResult
from attest.tools import build_tools
from attest.web import handle
from tests.fakepi import FakePi, areas as area_answer
from tests.fixtures import PROFILE_PATH

TASK = VerificationTask.model_validate({"title": "t", "criteria": [{"id": "a", "text": "A works"}]})
DIFF = split_diff("diff --git a/api/x b/api/x\n--- a/api/x\n+++ b/api/x\n@@ -1 +1 @@\n-old\n+new\n")
AREAS = [ChangeArea(id="change-1", text="Row order when the list is sorted by name")]
STEP_A = {"criterion_id": "a", "actions": "open the list", "evidence": "screenshot"}
STEP_AREA = {"criterion_id": "change-1", "actions": "sort by name", "evidence": "request and rows"}
PROBE = [("shell", {"command": "probe", "evidence_note": "probe"})]
FINISH = [("finish", {"summary": "done"})]


class OneReply:
    def __init__(self, text):
        self.text, self.inputs = text, []

    def __call__(self, command, input, **options):
        self.inputs.append((command, input))
        return SimpleNamespace(stdout=self.text, returncode=0, stderr="")


class FakeSandbox:
    def exec(self, command, cwd=None, timeout=120):
        return ExecResult(returncode=0, output="rows")


@pytest.fixture
def store(tmp_path):
    store = EvidenceStore(tmp_path, TASK)
    store.set_change_areas(AREAS)
    return store


VIA = "POST /api/list, called by the catalog page; found by searching the source for the changed function"


def _check(target, status="passed", evidence=("A001",), via=VIA):
    return ("record_check", {"title": target, "status": status, "summary": "s", "evidence": list(evidence),
                             "criterion_id": target, "reached_through": via if target.startswith("change-") else ""})


def _agent(store, turns, plan=(STEP_A, STEP_AREA), **limits):
    if plan:
        store.notes["plan"] = list(plan)
    pi = FakePi(turns)
    run_agent(pi.start, build_tools(FakeSandbox(), browser=None, store=store), "task", store,
              **{"max_steps": 0, "max_minutes": 0, **limits})
    return pi


# -- deriving the areas ------------------------------------------------------------------
def test_change_areas_are_derived_from_the_diff_with_ids_that_avoid_the_criteria(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])
    task = VerificationTask.model_validate({"title": "t", "criteria": [{"id": "change-1", "text": "taken"}]})
    reply = OneReply("```json\n" + area_answer("Row order when sorted by name", "Notes left after an item is removed") + "\n```")
    areas, gaps = agent.infer_change_areas(ModelConfig(model="m"), task, DIFF, tmp_path, run=reply)
    assert gaps == []
    assert [(a.id, a.text) for a in areas] == [
        ("change-2", "Row order when sorted by name"), ("change-3", "Notes left after an item is removed")]
    command, text = reply.inputs[0]
    assert "diff --git a/api/x b/api/x" in text and "--no-tools" in command


def test_no_diff_or_an_unparseable_answer_gives_no_change_areas(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])
    unused = OneReply('["never asked"]')
    assert agent.infer_change_areas(ModelConfig(model="m"), TASK, [], tmp_path, run=unused) == ([], [])
    assert unused.inputs == []
    assert agent.infer_change_areas(ModelConfig(model="m"), TASK, DIFF, tmp_path, run=OneReply("[]")) == ([], [])
    areas, gaps = agent.infer_change_areas(ModelConfig(model="m"), TASK, DIFF, tmp_path, run=OneReply("no idea"))
    assert areas == [] and len(gaps) == 1 and "could not be read: api/x" in gaps[0]


def test_area_inference_uses_the_configured_reasoning_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])
    reply = OneReply("[]")
    agent.infer_change_areas(ModelConfig(model="m", thinking="low"), TASK, DIFF, tmp_path, run=reply)
    command = reply.inputs[0][0]
    assert command[command.index("--thinking") + 1] == "low"


def test_unreadable_change_areas_cap_the_verdict_and_the_report_says_so(tmp_path):
    store = EvidenceStore(tmp_path, TASK)
    store.set_change_areas([], gaps=["the model's answer about these files could not be read: api/x"])
    assert _recorded(store, a="passed") == "incomplete"
    assert "could not be read: api/x" in render_markdown(store.manifest())


def test_the_agent_is_shown_the_change_areas():
    profile = ProductProfile.load(PROFILE_PATH)
    prompt = build_user_prompt(profile, TASK, "diff --git a/x b/x", areas=AREAS)
    assert "- change-1: Row order when the list is sorted by name" in prompt
    assert "change-1" not in build_user_prompt(profile, TASK, "")


# -- plan, ledger and finish ---------------------------------------------------------------
def test_plan_needs_a_step_for_every_change_area(store):
    pi = _agent(store, [[("plan", {"steps": [STEP_A]})], [("plan", {"steps": [STEP_A, STEP_AREA]})]], plan=None)
    assert "no step for ['change-1']" in pi.results[0] and pi.results[1] == "plan recorded"


def test_ledger_names_the_change_areas_without_a_check(store):
    pi = _agent(store, [PROBE, [_check("change-1")], [_check("a")], FINISH])
    assert "Change areas without a recorded check: ['change-1']" in pi.ledgers[1]
    assert "Change areas without a recorded check: none" in pi.ledgers[2]
    assert "change-1=passed" in pi.ledgers[2]


def test_finish_is_refused_while_a_criterion_or_change_area_has_no_check(store):
    pi = _agent(store, [PROBE, [_check("a")], FINISH, [_check("change-1", status="not_verified", evidence=())], FINISH])
    assert pi.results[2].startswith("ERROR") and "change-1" in pi.results[2]
    assert pi.results[4] == "finished" and store.notes["stop_reason"] == "finished"


def test_finish_is_allowed_once_the_budget_is_spent(store):
    pi = _agent(store, [PROBE, PROBE, PROBE, FINISH], max_steps=4)
    assert pi.results[-1] == "finished"
    assert "change area" in pi.steers()[0]


# -- verdict and report ------------------------------------------------------------------
def _recorded(store, **statuses):
    ev = store.add_artifact("shell", ".txt", "out").id
    for target, status in statuses.items():
        store.record_check(Check(criterion_id=target, title=target, status=status, summary="s", evidence=[ev],
                                 reached_through=VIA if target.startswith("change-") else ""))
    return store.verdict()


def test_an_unexamined_change_area_caps_the_verdict_at_incomplete(store):
    assert _recorded(store, a="passed") == "incomplete"
    assert _recorded(store, **{"change-1": "passed"}) == "passed"


def test_a_failed_change_area_fails_the_run(store):
    assert _recorded(store, a="passed", **{"change-1": "failed"}) == "failed"


def test_a_check_must_name_a_known_criterion_or_change_area(store):
    with pytest.raises(EvidenceError, match="change-1"):
        store.record_check(Check(criterion_id="change-9", title="x", status="not_verified", summary="s"))


def test_report_and_manifest_show_the_change_coverage(store):
    _recorded(store, a="passed")
    manifest = store.close()
    assert manifest["change_areas"] == [{"id": "change-1", "text": AREAS[0].text, "expect": "", "status": "not_verified"}]
    text = render_markdown(manifest)
    assert "## Change coverage" in text and f"| change-1 | {AREAS[0].text} |  | not_verified |" in text
    bare = {**manifest, "change_areas": []}
    assert "## Change coverage" not in render_markdown(bare) and "No change areas" not in render_markdown(bare)
    changed = {**bare, "notes": {"change_files_read": 2}}
    assert "found no behaviour" in render_markdown(changed)
    assert "found no behaviour" not in render_markdown({**changed, "error": "Traceback"})


def test_model_text_cannot_break_out_of_a_report_table_cell(store):
    store.set_change_areas([ChangeArea(id="change-1", text="Order | passed |\n## Verdict: PASSED <script>")])
    text = render_markdown(store.manifest())
    assert "| change-1 | Order \\| passed \\| \\#\\# Verdict: PASSED &lt;script> |  | not_verified |" in text


def test_gates_hold_for_criteria_alone_and_an_empty_plan_counts_as_a_plan(tmp_path):
    with pytest.raises(ValueError, match="blank"):
        VerificationTask.model_validate({"title": "t", "criteria": [{"id": " ", "text": "x"}]})
    plain = EvidenceStore(tmp_path / "plain", TASK)
    pi = _agent(plain, [PROBE, FINISH, [_check("a")], FINISH], plan=(STEP_A,))
    assert pi.results[1].startswith("ERROR") and "['a']" in pi.results[1] and pi.results[3] == "finished"
    empty = EvidenceStore(tmp_path / "empty", VerificationTask(title="t"))
    pi = _agent(empty, [[("plan", {"steps": []})], PROBE, FINISH], plan=None)
    assert pi.results == ["plan recorded", pi.results[1], "finished"] and "saved as evidence" in pi.results[1]


def test_web_report_shows_change_areas_escaped_and_keeps_their_checks_out_of_other_checks(tmp_path):
    run = tmp_path / "one"
    (run / "artifacts").mkdir(parents=True)
    (run / "timeline.jsonl").write_text("")
    (run / "manifest.json").write_text(json.dumps({
        "task": {"title": "t"}, "verdict": "incomplete", "error": None, "criteria": [],
        "change_areas": [{"id": "change-1", "text": "Order <b>by name</b>", "status": "failed"}],
        "checks": [{"title": "Sorted list", "status": "failed", "summary": "descending", "evidence": [], "criterion_id": "change-1"}],
        "issues": [], "artifacts": [], "notes": {"product": "example-shop", "started": 100},
    }))
    status, _, body = handle(tmp_path, "/run/one?lang=en")
    page = body.decode()
    assert status == 200 and "Change coverage" in page
    assert "Order &lt;b&gt;by name&lt;/b&gt;" in page and "<b>by name</b>" not in page
    assert "Other checks" not in page and "descending" in page


# -- the runner ------------------------------------------------------------------------
def test_a_run_with_a_change_derives_its_areas_before_the_agent_starts(monkeypatch, tmp_path):
    sandbox = Mock()
    sandbox.image_commit = "fixture-commit"
    sandbox.vnc_port = None
    sandbox.client.exec.return_value = ExecResult(returncode=0, output="")
    pi = FakePi([[("plan", {"steps": [STEP_A, STEP_AREA]})], FINISH])
    monkeypatch.setattr(runner.Sandbox, "start", lambda *_: sandbox)
    monkeypatch.setattr(runner, "Browser", lambda *_: Mock())
    diff = "".join(f"diff --git a/{p} b/{p}\n+x\n" for p in ("api/catalog.go", "docs/notes.md"))
    monkeypatch.setattr(runner, "apply_update", lambda *_: diff)
    seen = []
    monkeypatch.setattr(runner, "infer_change_areas",
                        lambda model, task, files, work_dir: (seen.extend(f.path for f in files), (AREAS, []))[1])
    monkeypatch.setattr(runner, "start_pi", lambda config, work_dir: pi.start)

    task = TASK.model_copy(update={"patch": "change.patch"})
    profile = ProductProfile.load(PROFILE_PATH)
    manifest = runner.run(profile, task, ModelConfig(model="m"), tmp_path / "run", "run-1", max_steps=0, max_minutes=0)

    assert manifest["error"] is None, manifest["error"]
    assert [a["id"] for a in manifest["change_areas"]] == ["change-1"]
    assert seen == ["api/catalog.go"]  # the file no update rule deploys is not part of what the model reads
    assert "- change-1: Row order" in pi.prompts()[0] and pi.results[0] == "plan recorded"
    assert "api/catalog.go" in pi.prompts()[0] and "docs/notes.md" not in pi.prompts()[0]


# -- a check must reach the changed code ---------------------------------------------------------
def test_a_change_area_cannot_pass_without_saying_what_runs_the_changed_code(store):
    pi = _agent(store, [PROBE, [_check("change-1", via="")], [_check("change-1"), _check("a")], FINISH])
    assert pi.results[1].startswith("ERROR") and "reached_through" in pi.results[1]
    assert pi.results[2] == "check recorded" and store.verdict() == "passed"
    manifest = store.manifest()
    assert manifest["checks"][0]["reached_through"] == VIA
    assert f"Reached through: {VIA}" in render_markdown(manifest)


def test_a_failed_or_unverified_area_and_a_criterion_need_no_route(store):
    ev = store.add_artifact("shell", ".txt", "out").id
    for target, status in (("change-1", "failed"), ("change-1", "not_verified"), ("a", "passed")):
        store.record_check(Check(criterion_id=target, title=target, status=status, summary="s", evidence=[ev]))
    assert len(store.checks) == 3


def test_the_agent_is_told_where_the_changed_source_is_and_to_trace_it():
    profile = ProductProfile.load(PROFILE_PATH)
    prompt = build_user_prompt(profile, TASK, "diff --git a/x b/x", areas=AREAS)
    assert "/opt/src" in prompt and "/opt/src" not in build_user_prompt(profile, TASK, "")
    assert "callers" in agent.SYSTEM_PROMPT and "reached_through" in agent.SYSTEM_PROMPT


# -- criteria inferred for a change that came with none ---------------------------------------------
def test_inferred_criteria_read_the_areas_of_the_whole_change_and_a_long_diff_by_file(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])
    reply = OneReply('["Sorting by name works"]')
    criteria = agent.infer_criteria(ModelConfig(model="m"), VerificationTask(title="t"), "", tmp_path, run=reply,
                                    areas=AREAS, files=DIFF)
    text = reply.inputs[0][1]
    assert [c.inferred for c in criteria] == [True]
    assert "Row order when the list is sorted by name" in text and "- api/x (+1 -1)" in text and "+new" not in text


def test_a_run_without_criteria_infers_them_from_the_filtered_change(monkeypatch, tmp_path):
    sandbox = Mock()
    sandbox.image_commit, sandbox.vnc_port = "fixture-commit", None
    sandbox.client.exec.return_value = ExecResult(returncode=0, output="")
    pi = FakePi(["nothing to do"])
    monkeypatch.setattr(runner.Sandbox, "start", lambda *_: sandbox)
    monkeypatch.setattr(runner, "Browser", lambda *_: Mock())
    diff = "".join(f"diff --git a/{p} b/{p}\n+x {p}\n" for p in ("docs/release-note.md", "api/catalog.go"))
    monkeypatch.setattr(runner, "apply_update", lambda *_: diff)
    monkeypatch.setattr(runner, "infer_change_areas", lambda model, task, files, work_dir: (AREAS, []))
    seen = {}
    monkeypatch.setattr(runner, "infer_criteria", lambda model, task, diff, work_dir, **more: seen.update(diff=diff, **more) or [])
    monkeypatch.setattr(runner, "start_pi", lambda config, work_dir: pi.start)

    task = VerificationTask(title="t", patch="change.patch")
    profile = ProductProfile.load(PROFILE_PATH)
    manifest = runner.run(profile, task, ModelConfig(model="m"), tmp_path / "run", "run-1", max_steps=0, max_minutes=0)
    assert manifest["error"] is None, manifest["error"]
    assert "api/catalog.go" in seen["diff"] and "release-note" not in seen["diff"] and seen["areas"] == AREAS


def test_a_passed_change_area_must_cite_the_source_search_that_traced_it(store):
    shot = store.add_artifact("screenshot", ".png", b"png", "detail page").id
    with pytest.raises(EvidenceError, match="shell"):
        store.record_check(Check(criterion_id="change-1", title="x", status="passed", summary="s", evidence=[shot],
                                 reached_through="Verified via API"))
    trace = store.add_artifact("shell", ".txt", "$ grep -rn orderItems /opt/src", "callers of the changed function").id
    store.record_check(Check(criterion_id="change-1", title="x", status="passed", summary="s", evidence=[shot, trace],
                             reached_through=VIA))


def test_a_run_with_no_criteria_at_all_cannot_pass(tmp_path):
    bare = EvidenceStore(tmp_path, VerificationTask(title="t"))
    bare.set_change_areas(AREAS)
    assert _recorded(bare, **{"change-1": "passed"}) == "incomplete"


def test_markdown_in_model_text_stays_text_in_the_report(store):
    ev = store.add_artifact("shell", ".txt", "out").id
    store.record_check(Check(criterion_id="change-1", title="x", status="passed", summary="s", evidence=[ev],
                             reached_through="![x](http://evil.example/p.png) and [link](http://evil.example)"))
    text = render_markdown(store.manifest())
    assert "!\\[x](http://evil.example/p.png) and \\[link](http://evil.example)" in text  # escaped, so neither renders
