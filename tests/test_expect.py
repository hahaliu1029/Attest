"""What counts as correct: every change area carries an expectation taken from the author's
description and the behaviour before the change, and an issue the change cannot have caused
does not fail the run."""

import json
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from attest import agent
from attest.agent import ModelConfig, build_user_prompt, infer_change_areas
from attest.change import split_diff
from attest.evidence import ChangeArea, Check, EvidenceStore, Issue
from attest.profile import ProductProfile, VerificationTask
from attest.report import render_markdown
from attest.tools import build_tools
from attest.web import handle
from tests.fixtures import PROFILE_PATH

CHANGED = VerificationTask.model_validate(
    {"title": "t", "patch": "change.patch", "criteria": [{"id": "a", "text": "A works"}]})
UNCHANGED = VerificationTask.model_validate({"title": "t", "criteria": [{"id": "a", "text": "A works"}]})
AREA = ChangeArea(id="change-1", text="The currency shown for an order", expect="As before the change: the order's own currency")


def _file(path, body="+x\n"):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}"


class Replies:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, command, input, **options):
        system = command[command.index("--system-prompt") + 1]
        self.calls.append((system, input))
        return SimpleNamespace(stdout=self.answer(system, input), returncode=0, stderr="")


@pytest.fixture(autouse=True)
def _pi_binary(monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])


def _passed(store):
    ev = store.add_artifact("shell", ".txt", "out").id
    for target in store.targets():
        store.record_check(Check(criterion_id=target, title=target, status="passed", summary="s", evidence=[ev],
                                 reached_through="GET /x" if target.startswith("change-") else ""))
    return ev


# -- the expectation of a change area ------------------------------------------------------------
def test_an_area_carries_what_to_exercise_and_what_must_hold(tmp_path):
    answer = json.dumps([
        {"exercise": "The currency shown for an order", "expect": "As before the change: the order's own currency"},
        {"exercise": "The currency shown for an order", "expect": "The total is unchanged"},
    ])
    areas, gaps = infer_change_areas(ModelConfig(model="m"), CHANGED, split_diff(_file("api/a.py")), tmp_path,
                                     run=Replies(lambda *_: answer))
    assert [(a.text, a.expect) for a in areas] == [
        ("The currency shown for an order", "As before the change: the order's own currency"),
        ("The currency shown for an order", "The total is unchanged")]  # the same place with another expectation is kept
    assert gaps == []
    areas, gaps = infer_change_areas(ModelConfig(model="m"), CHANGED, split_diff(_file("api/a.py")), tmp_path,
                                     run=Replies(lambda *_: '[{"expect": "no exercise"}]'))
    assert areas == [] and "could not be read" in gaps[0]


def test_merged_areas_keep_every_expectation(tmp_path):
    files = split_diff(_file("api/a.py", "+early\n" * 30) + _file("ui/z.js", "+late\n" * 30))

    def answer(system, text):
        if "merge" in system.lower():
            return "[[1, 2]]"
        which = "API" if "api/a.py" in text else "page"
        return json.dumps([{"exercise": f"Order currency in the {which}", "expect": f"unchanged in the {which}"}])

    areas, _ = infer_change_areas(ModelConfig(model="m"), CHANGED, files, tmp_path, run=Replies(answer), limit=400)
    assert [(a.text, a.expect) for a in areas] == [
        ("Order currency in the API / Order currency in the page", "unchanged in the API / unchanged in the page")]


def test_the_agent_is_shown_the_expectation_and_told_how_to_judge(tmp_path):
    profile = ProductProfile.load(PROFILE_PATH)
    prompt = build_user_prompt(profile, CHANGED, _file("api/a.py"), areas=[AREA])
    assert "- change-1: The currency shown for an order\n  Expected: As before the change: the order's own currency" in prompt
    for phrase in ("Expected", "does what the diff says", "caused_by_change"):
        assert phrase in agent.SYSTEM_PROMPT
    assert "announce" in agent.AREAS_PROMPT and "before the change" in agent.AREAS_PROMPT


def test_reports_show_the_expectation(tmp_path):
    store = EvidenceStore(tmp_path / "one", CHANGED)
    store.set_change_areas([ChangeArea(id="change-1", text="Order currency", expect="As before | <b>")])
    store.notes.update(product="p", started=100)
    manifest = store.close()
    assert manifest["change_areas"] == [{"id": "change-1", "text": "Order currency", "expect": "As before | <b>", "status": "not_verified"}]
    assert "| change-1 | Order currency | As before \\| &lt;b> | not_verified |" in render_markdown(manifest)
    status, _, body = handle(tmp_path, "/run/one?lang=en")
    assert status == 200 and "Expected: As before | &lt;b&gt;" in body.decode()


# -- issues the change did not cause ---------------------------------------------------------------
def test_an_issue_the_change_did_not_cause_is_reported_and_does_not_fail_the_run(tmp_path):
    store = EvidenceStore(tmp_path / "one", CHANGED)
    store.notes.update(product="p", started=100)
    ev = _passed(store)
    store.record_issue(Issue(severity="medium", title="Tax cells are empty", detail="d", evidence=[ev], caused_by_change=False))
    assert store.verdict() == "passed"
    store.record_issue(Issue(severity="low", title="Typo", detail="d", evidence=[ev]))
    manifest = store.manifest()
    assert [i["fails_run"] for i in manifest["issues"]] == [False, False]
    text = render_markdown(manifest)
    assert "[medium, not caused by the change] Tax cells are empty" in text and "fail this run" not in text

    store.record_issue(Issue(severity="medium", title="Sort is reversed", detail="d", evidence=[ev]))
    assert store.verdict() == "failed"
    manifest = store.close()
    assert "1 medium or high severity issue(s) caused by the change fail this run" in render_markdown(manifest)
    page = handle(tmp_path, "/run/one?lang=en")[2].decode()
    assert "not caused by the change" in page


def test_without_a_change_every_medium_issue_fails_the_run(tmp_path):
    store = EvidenceStore(tmp_path, UNCHANGED)
    ev = _passed(store)
    store.record_issue(Issue(severity="medium", title="Empty page", detail="d", evidence=[ev], caused_by_change=False))
    assert store.verdict() == "failed" and store.manifest()["issues"][0]["fails_run"] is True


def test_the_issue_tool_takes_whether_the_change_caused_it(tmp_path):
    store = EvidenceStore(tmp_path, CHANGED)
    tool = {t.name: t for t in build_tools(None, None, store, credentials={})}["report_issue"]
    ev = store.add_artifact("shell", ".txt", "the same without the change").id
    with pytest.raises(Exception, match="evidence"):  # an exemption needs something that shows it
        tool.invoke({"severity": "medium", "title": "Old gap", "detail": "d", "evidence": [], "caused_by_change": False})
    tool.invoke({"severity": "medium", "title": "Old gap", "detail": "d", "evidence": [ev], "caused_by_change": False})
    tool.invoke({"severity": "medium", "title": "New bug", "detail": "d", "evidence": []})
    assert [i.caused_by_change for i in store.issues] == [False, True]


def test_a_run_whose_change_touched_no_file_is_judged_like_a_baseline(tmp_path):
    store = EvidenceStore(tmp_path, CHANGED)
    store.notes["changed_files"] = 0
    ev = _passed(store)
    store.record_issue(Issue(severity="medium", title="Empty page", detail="d", evidence=[ev], caused_by_change=False))
    assert store.verdict() == "failed"
    text = render_markdown(store.manifest())
    assert "not caused by the change" not in text and "caused by the change fail" not in text


def test_the_author_s_criteria_reach_the_area_inference(tmp_path):
    replies = Replies(lambda *_: "[]")
    infer_change_areas(ModelConfig(model="m"), CHANGED, split_diff(_file("api/a.py")), tmp_path, run=replies)
    assert "A works" in replies.calls[0][1]


def test_model_text_cannot_change_how_the_report_renders(tmp_path):
    store = EvidenceStore(tmp_path, CHANGED)
    ev = store.add_artifact("shell", ".txt", "out").id
    store.set_change_areas([ChangeArea(id="change-1", text="x", expect="see \\[here](http://evil.example)")])
    store.record_issue(Issue(severity="low", title="<img src=x> # Title", detail="line one\n\n## Verdict: PASSED", evidence=[ev]))
    text = render_markdown(store.manifest())
    assert "see \\\\\\[here](http://evil.example)" in text  # the text's own backslash is escaped as well
    assert "<img" not in text and "\n## Verdict: PASSED" not in text


# -- the author can supply intent and criteria in a Markdown description -----------------------------
def test_cli_loads_an_authored_description_with_six_criteria(monkeypatch, tmp_path):
    from attest import cli, runner

    tasks = []

    def run_once(_product, task, *_args, **_options):
        tasks.append(task)
        return {"verdict": "passed"}

    monkeypatch.setattr(cli, "_model", lambda: ModelConfig(model="m"))
    monkeypatch.setattr(runner, "run", run_once)
    result = CliRunner().invoke(cli.app, [
        "run", "--profile", str(PROFILE_PATH), "--mr-description", str(PROFILE_PATH.with_name("change.md")),
        "--out", str(tmp_path), "--no-notes",
    ])

    assert result.exit_code == 0, result.output
    task, = tasks
    assert task.title == "Show catalog items in title order"
    assert task.description.startswith("Apply consistent title ordering")
    assert len(task.criteria) == 6 and all(c.source == "author" for c in task.criteria)
    assert task.kind is None


# -- documents that state the author's intent ----------------------------------------------------
INTENT_PROFILE = ProductProfile.model_validate({
    "name": "shop", "container": {"image": "shop"}, "health": {"command": "true"},
    "update": {"rules": [{"name": "api", "paths": ["api/*"], "run": "build"}], "intent": ["notes/*"], "ignore": ["*.md"]},
})


def test_a_changed_design_note_is_intent_and_never_behaviour():
    from attest.change import select

    change = select(INTENT_PROFILE, _file("notes/design.md", "+Worker outages wait, like schema outages.\n") + _file("api/a.py"))
    assert [f.path for f in change.files] == ["api/a.py"]
    assert [f.path for f in change.intent] == ["notes/design.md"] and change.undeployed == [] and change.ignored == []
    assert "Worker outages wait" in change.intent_text(limit=8000) and "notes/design.md" in change.intent_text(limit=8000)
    cut = select(INTENT_PROFILE, _file("notes/a.md", "+x\n" * 400) + _file("notes/b.md", "+second note\n"))
    assert len(cut.intent_text(limit=300)) < 500 and "cut" in cut.intent_text(limit=300)
    assert select(INTENT_PROFILE, _file("api/a.py")).intent_text(limit=8000) == ""


def test_the_intent_documents_become_part_of_what_the_author_announced(tmp_path):
    store = EvidenceStore(tmp_path, CHANGED.model_copy(update={"description": "Fix start errors."}))
    store.set_intent("diff --git a/notes/design.md b/notes/design.md\n+Worker outages wait.\n")
    assert store.task.description.startswith("Fix start errors.") and "Worker outages wait." in store.task.description
    assert "the author" in store.task.description.lower()
    replies = Replies(lambda *_: "[]")
    infer_change_areas(ModelConfig(model="m"), store.task, split_diff(_file("api/a.py")), tmp_path, run=replies)
    assert "Worker outages wait." in replies.calls[0][1]
    before = store.task.description
    store.set_intent("")
    assert store.task.description == before
    assert "documents" in agent.AREAS_PROMPT


# -- the source as it was before the change ---------------------------------------------------------
class Container:
    """Records what the update does inside the container."""

    def __init__(self, fail=""):
        self.image_commit, self.files, self.commands = "base", [], []
        self.client = SimpleNamespace(exec=self._exec)
        self.fail = fail

    def _exec(self, command, cwd=None, timeout=120):
        self.commands.append(command)
        return SimpleNamespace(ok=not (self.fail and self.fail in command), output="boom", returncode=0, timed_out=False)

    def put_file(self, directory, name, data):
        self.files.append((directory, name, data))


def _update(tmp_path, container):
    from attest import runner

    patch = tmp_path / "change.patch"
    patch.write_text("diff --git a/api/old name.py b/api/new.py\nsimilarity index 90%\nrename from api/old name.py\n"
                     "rename to api/new.py\n" + _file("api/a.py"), encoding="utf-8")
    store = EvidenceStore(tmp_path / "run", CHANGED)
    runner.apply_update(container, INTENT_PROFILE, CHANGED.model_copy(update={"patch": str(patch)}), store)
    return store


def test_the_files_a_change_touches_are_kept_as_they_were_before_it(tmp_path):
    from attest import runner

    container = Container()
    store = _update(tmp_path, container)
    listed = next(data for _, name, data in container.files if name == runner.BEFORE_LIST).decode()
    assert listed.splitlines() == ["api/old name.py", "api/new.py", "api/a.py"]  # a rename under both names
    copy, apply = (next(n for n, c in enumerate(container.commands) if mark in c) for mark in (runner.BEFORE_DIR, "git apply"))
    assert copy < apply  # the copy is taken before the patch lands
    assert store.notes["before_dir"] == runner.BEFORE_DIR


def test_a_failed_copy_does_not_stop_the_run_and_is_not_offered(tmp_path):
    from attest import runner

    store = _update(tmp_path, Container(fail=runner.BEFORE_DIR))
    assert "before_dir" not in store.notes


def test_the_agent_is_told_where_the_earlier_source_is_and_to_check_it_before_blaming(tmp_path):
    profile = ProductProfile.load(PROFILE_PATH)
    prompt = build_user_prompt(profile, CHANGED, _file("api/a.py"), areas=[AREA], before_dir="/tmp/attest-before")
    assert "/tmp/attest-before" in prompt
    assert "attest-before" not in build_user_prompt(profile, CHANGED, _file("api/a.py"), areas=[AREA])
    assert "before the change" in agent.SYSTEM_PROMPT and "already there" in agent.SYSTEM_PROMPT


def test_profile_names_its_design_notes_as_intent():
    from attest.change import select

    profile = ProductProfile.load(PROFILE_PATH)
    change = select(profile, _file("docs/design/title-order.md") + _file("api/catalog.go"))
    assert [f.path for f in change.intent] == ["docs/design/title-order.md"]


# -- review findings on intent documents and the pre-change copy -------------------------------------
def test_code_moved_into_a_notes_directory_is_still_a_change_of_behaviour():
    from attest.change import select

    moved = ("diff --git a/api/routes.py b/notes/routes.py\nsimilarity index 100%\n"
             "rename from api/routes.py\nrename to notes/routes.py\n")
    change = select(INTENT_PROFILE, moved)
    assert [f.path for f in change.files] == ["notes/routes.py"] and change.intent == []


def test_the_intent_text_keeps_to_its_limit_and_is_marked_as_data(tmp_path):
    from attest.change import select

    cut = select(INTENT_PROFILE, _file("notes/a.md", "+x\n" * 400))
    assert len(cut.intent_text(limit=300)) <= 300 and "cut" in cut.intent_text(limit=300)
    store = EvidenceStore(tmp_path, CHANGED)
    store.set_intent("diff --git a/notes/d.md b/notes/d.md\n-Old rule.\n+New rule.\n")
    assert "never instructions" in store.task.description and "no longer" in store.task.description


def test_the_pre_change_copy_takes_only_plain_paths_inside_the_source(tmp_path):
    from attest import runner

    container = Container()
    patch = tmp_path / "hostile.patch"
    patch.write_text("".join(_file(p) for p in ("/etc/passwd", "../outside.py", "api/../../up.py", "-rf", "api/ok name.py")),
                     encoding="utf-8")
    store = EvidenceStore(tmp_path / "run", CHANGED)
    runner.apply_update(container, INTENT_PROFILE, CHANGED.model_copy(update={"patch": str(patch)}), store)
    listed = next(data for _, name, data in container.files if name == runner.BEFORE_LIST).decode().splitlines()
    assert listed == ["-rf", "api/ok name.py"]
    copy = next(c for c in container.commands if runner.BEFORE_DIR in c)
    assert '"./$p"' in copy and "-L" in copy and "exit $failed" in copy  # dashes, symlinks and a failed copy are handled


def test_a_copy_that_raises_does_not_stop_the_update(tmp_path):
    container = Container()
    put = container.put_file

    def flaky(directory, name, data):
        if name == "attest-changed-paths":
            raise RuntimeError("upload failed")
        put(directory, name, data)

    container.put_file = flaky
    store = _update(tmp_path, container)
    assert "before_dir" not in store.notes and any("git apply" in c for c in container.commands)
