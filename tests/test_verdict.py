"""Checks on criteria the model inferred or read from tests can finish as unconfirmed."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from attest import agent, cli, runner
from attest.agent import ModelConfig
from attest.change import select, split_diff
from attest.evidence import Check, EvidenceStore
from attest.profile import Criterion, ProductProfile, VerificationTask
from attest.report import describe, render_markdown
from attest.sandbox import ExecResult
from attest.web import find_runs, handle
from tests.fakepi import FakePi
from tests.fixtures import PROFILE_PATH

ROOT = Path(__file__).parent.parent
PROFILE = ProductProfile.model_validate({
    "name": "shop", "container": {"image": "shop"}, "health": {"command": "true"},
    "update": {"rules": [{"name": "api", "paths": ["api/*"], "run": "build"}], "tests": ["*_test.py"]},
})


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


def _store(tmp_path, *criteria):
    store = EvidenceStore(tmp_path, VerificationTask(title="t"))
    store.set_inferred_criteria(list(criteria))
    store.notes.update(product="p", started=100)
    return store


def _record(store, **statuses):
    ev = store.add_artifact("shell", ".txt", "out").id
    for target, status in statuses.items():
        store.record_check(Check(criterion_id=target, title=target, status=status, summary="s", evidence=[ev]))


MODEL = Criterion(id="i1", text="A works", inferred=True, source="model")
TESTS = Criterion(id="t1", text="Locked orders are recorded as failed", source="tests")


# -- the verdict ---------------------------------------------------------------------------------
def test_everything_passed_on_inferred_criteria_is_unconfirmed_not_incomplete(tmp_path):
    store = _store(tmp_path / "one", MODEL)
    assert store.verdict() == "incomplete"  # nothing checked yet
    _record(store, i1="not_verified")
    assert store.verdict() == "incomplete"
    _record(store, i1="passed")
    assert store.verdict() == "unconfirmed"
    manifest = store.close()
    meaning = "checks in this run passed; acceptance criteria pending confirmation"
    assert f"**Verdict: UNCONFIRMED ({meaning})**" in render_markdown(manifest)
    assert describe("unconfirmed") == f"unconfirmed ({meaning})" and describe("passed") == "passed"
    assert cli.EXIT_CODES == {"passed": 0, "failed": 1, "incomplete": 2, "error": 3, "unconfirmed": 4}
    run, = find_runs(tmp_path)
    assert run.status == "unconfirmed"
    page = handle(tmp_path, "/run/one?lang=en")[2].decode()
    assert "unconfirmed" in page.lower() and meaning in page
    assert ".unconfirmed" in (ROOT / "attest/static/app.css").read_text()


def test_a_failure_or_a_gap_still_wins_over_unconfirmed(tmp_path):
    failed = _store(tmp_path / "a", MODEL)
    _record(failed, i1="failed")
    assert failed.verdict() == "failed"
    gap = _store(tmp_path / "b", MODEL)
    gap.set_change_areas([], gaps=["a file was not read"])
    _record(gap, i1="passed")
    assert gap.verdict() == "incomplete"


# -- criteria from the author's tests -----------------------------------------------------------------
def test_changed_tests_are_set_apart_from_behaviour_and_from_what_is_ignored():
    change = select(PROFILE, _file("api/orders.py") + _file("api/orders_test.py", "+assert total == 3\n"))
    assert [f.path for f in change.files] == ["api/orders.py"] and [f.path for f in change.tests] == ["api/orders_test.py"]
    moved = "diff --git a/api/orders.py b/api/orders_test.py\nsimilarity index 100%\nrename from api/orders.py\nrename to api/orders_test.py\n"
    assert select(PROFILE, moved).tests == []  # code renamed into a test name is still a change of behaviour
    shop = ProductProfile.load(PROFILE_PATH)
    assert [f.path for f in select(shop, _file("api/catalog_test.go") + _file("frontend/src/catalog.test.jsx")).tests] == [
        "api/catalog_test.go", "frontend/src/catalog.test.jsx"]


TEST_BODY = "+def test_locked_order_is_recorded_as_failed():\n+    assert task.status == 'FAILED'\n-    assert task.status == 'OLD'\n"


def _answer(*items):
    return json.dumps([{"criterion": c, "test": t, "asserts": q} for c, t, q in items])


def _from_tests(tmp_path, answer, tests=None, **options):
    tests = tests if tests is not None else split_diff(_file("api/orders_test.py", TEST_BODY))
    replies = Replies(answer if callable(answer) else lambda *_: answer)
    return agent.criteria_from_tests(ModelConfig(model="m"), VerificationTask(title="t"), tests, tmp_path, run=replies, **options), replies


def test_a_criterion_from_tests_names_its_test_and_quotes_the_assertion(tmp_path):
    found, replies = _from_tests(tmp_path, _answer(
        ("A locked order is recorded as failed", "test_locked_order_is_recorded_as_failed", "assert  task.status == 'FAILED'")))
    criterion, = found.criteria
    assert (criterion.id, criterion.source, criterion.inferred) == ("t1", "tests", False)
    assert criterion.basis == "test_locked_order_is_recorded_as_failed: assert task.status == 'FAILED'"
    assert found.over_limit == [] and found.unsupported == 0
    assert "test_locked_order_is_recorded_as_failed" in replies.calls[0][1]
    assert "do not generalise" in replies.calls[0][0].lower()


def test_a_criterion_that_cannot_be_tied_to_a_changed_test_is_dropped(tmp_path):
    name = "test_locked_order_is_recorded_as_failed"
    found, _ = _from_tests(tmp_path, _answer(
        ("Invented", name, "assert rows == all_rows"),  # no such line in the changed tests
        ("From a removed line", name, "assert task.status == 'OLD'"),  # the author took this assertion out
        ("No such test", "test_something_else", "assert task.status == 'FAILED'"),
        ("Too vague", name, "assert"),
        ("Kept", name, "assert task.status == 'FAILED'"),
    ) [:-1] + ', "a bare sentence"]')
    assert [c.text for c in found.criteria] == ["Kept"] and found.unsupported == 5
    for nothing in ("no idea", "[]"):
        assert _from_tests(tmp_path, nothing)[0].criteria == []
    assert _from_tests(tmp_path, "[]", tests=[])[0].criteria == []


def test_a_test_named_only_in_the_hunk_header_still_counts(tmp_path):
    hunk = ("diff --git a/api/x_test.go b/api/x_test.go\n--- a/api/x_test.go\n+++ b/api/x_test.go\n"
            "@@ -40,3 +40,3 @@ func TestLockedOrder(t *testing.T) {\n-\trequire.Equal(t, 1, n)\n+\trequire.Equal(t, 2, n)\n")
    found, _ = _from_tests(tmp_path, _answer(("Two tasks are created", "TestLockedOrder", "require.Equal(t, 2, n)")),
                           tests=split_diff(hunk))
    assert [c.basis for c in found.criteria] == ["TestLockedOrder: require.Equal(t, 2, n)"]


def test_the_limit_takes_from_every_part_in_turn_and_reports_what_is_left_over(tmp_path):
    def body(prefix):
        return "".join(f"+def test_{prefix}{n}():\n+    assert {prefix}{n} == 1\n" for n in range(4)) + "+# pad\n" * 20

    tests = split_diff(_file("api/a_test.py", body("api")) + _file("ui/b_test.py", body("web")))

    def answer(system, text):
        prefix = "api" if "api/a_test.py" in text else "web"
        return _answer(*[(f"{prefix} behaviour {n}", f"test_{prefix}{n}", f"assert {prefix}{n} == 1") for n in range(4)])

    found, replies = _from_tests(tmp_path, answer, tests=tests, limit=400, ceiling=5)
    assert len(replies.calls) == 2
    assert [c.text for c in found.criteria] == [
        "api behaviour 0", "web behaviour 0", "api behaviour 1", "web behaviour 1", "api behaviour 2"]
    assert found.over_limit == ["web behaviour 2", "api behaviour 3", "web behaviour 3"]
    assert "{limit}" not in agent.TESTS_PROMPT and agent.MAX_TEST_CRITERIA == 12


def test_criteria_from_tests_do_not_unlock_passed_and_the_reports_show_their_basis(tmp_path):
    with_basis = TESTS.model_copy(update={"basis": "test_locked_order: assert status == 'FAILED' | <b>"})
    store = _store(tmp_path / "one", with_basis)
    store.notes.update(criteria_over_limit=["web behaviour 2"], criteria_unsupported=3)
    _record(store, t1="passed")
    assert store.verdict() == "unconfirmed"  # the model's reading of a test is still the model's
    manifest = store.close()
    assert manifest["criteria"][0]["source"] == "tests" and manifest["criteria"][0]["basis"] == with_basis.basis
    text = render_markdown(manifest)
    assert "read by the model from the author's tests" in text and "*(inferred)*" not in text
    assert "`t1` rests on `test_locked_order: assert status == 'FAILED' | <b>`" in text  # shown letter for letter
    assert "web behaviour 2" in text and "3 criteria" in text
    page = handle(tmp_path, "/run/one?lang=en")[2].decode()
    assert "From the test: test_locked_order: assert status == &#x27;FAILED&#x27; | &lt;b&gt;" in page
    prompt = agent.build_user_prompt(ProductProfile.load(PROFILE_PATH), store.task, "")
    assert "- t1: Locked orders are recorded as failed\n  From the author's test: test_locked_order" in prompt


def _run(monkeypatch, tmp_path, diff, from_tests):
    sandbox = Mock()
    sandbox.image_commit, sandbox.vnc_port = "fixture-commit", None
    sandbox.client.exec.return_value = ExecResult(returncode=0, output="")
    pi = FakePi(["nothing to do"])
    monkeypatch.setattr(runner.Sandbox, "start", lambda *_: sandbox)
    monkeypatch.setattr(runner, "Browser", lambda *_: Mock())
    monkeypatch.setattr(runner, "apply_update", lambda *_: diff)
    monkeypatch.setattr(runner, "infer_change_areas", lambda *a, **k: ([], []))
    seen = []
    monkeypatch.setattr(runner, "criteria_from_tests",
                        lambda model, task, tests, work_dir: seen.append([f.path for f in tests])
                        or agent.TestCriteria(from_tests, ["left over"] if from_tests else [], 2, []))
    monkeypatch.setattr(runner, "infer_criteria", lambda *a, **k: seen.append("model") or [MODEL])
    monkeypatch.setattr(runner, "start_pi", lambda config, work_dir: pi.start)
    manifest = runner.run(PROFILE, VerificationTask(title="t", patch="change.patch"), ModelConfig(model="m"),
                          tmp_path / "run", "run-1", max_steps=0, max_minutes=0)
    assert manifest["error"] is None, manifest["error"]
    if from_tests and seen != ["model"]:
        assert manifest["notes"]["criteria_over_limit"] == ["left over"] and manifest["notes"]["criteria_unsupported"] == 2
    return seen, [c["id"] for c in manifest["criteria"]]


def test_a_run_without_criteria_takes_them_from_the_changed_tests_before_asking_the_model(monkeypatch, tmp_path):
    diff = _file("api/orders.py") + _file("api/orders_test.py")
    assert _run(monkeypatch, tmp_path / "a", diff, [TESTS]) == ([["api/orders_test.py"]], ["t1"])
    assert _run(monkeypatch, tmp_path / "b", diff, []) == ([["api/orders_test.py"], "model"], ["i1"])  # tests said nothing usable
    assert _run(monkeypatch, tmp_path / "c", _file("api/orders.py"), [TESTS]) == (["model"], ["i1"])  # no test changed


# -- review findings ---------------------------------------------------------------------------------
def test_the_quote_must_be_consecutive_lines_of_the_file_that_names_the_test(tmp_path):
    two_hunks = ("diff --git a/api/a_test.py b/api/a_test.py\n--- a/api/a_test.py\n+++ b/api/a_test.py\n"
                 "@@ -1,4 +1,4 @@ def test_total():\n+    expect(result).toEqual({\n-      total: 2,\n+      total: 3,\n+    })\n"
                 "@@ -40,2 +40,2 @@ def test_total():\n+    assert members == healthy\n")
    tests = split_diff(two_hunks + _file("api/b_test.py", "+def test_members():\n+    assert rows == 9\n"))
    found, _ = _from_tests(tmp_path, _answer(
        ("Other file", "test_total", "assert rows == 9"),  # the assertion belongs to another test file
        ("Across hunks", "test_total", "total: 3, }) assert members == healthy"),  # lines that are not next to each other
        ("Through a removed line", "test_total", "expect(result).toEqual({ total: 2,"),
        ("Several lines", "test_total", "expect(result).toEqual({\n  total: 3,\n})"),  # one assertion written over three lines
        ("One line", "test_total", "assert members == healthy"),
    ), tests=tests)
    assert [c.text for c in found.criteria] == ["Several lines", "One line"] and found.unsupported == 3
    assert found.criteria[0].basis == "test_total: expect(result).toEqual({ total: 3, })"
    assert '{"criterion"' in agent.TESTS_PROMPT and "{{" not in agent.TESTS_PROMPT  # the example is valid JSON
    assert "no more than the quoted assertion" in agent.SYSTEM_PROMPT


def test_the_agent_is_told_that_a_test_it_altered_proves_nothing():
    prompt = " ".join(agent.SYSTEM_PROMPT.split())
    assert "as it is" in prompt and "does not count" in prompt and "not_verified" in prompt


def test_a_part_of_the_tests_that_could_not_be_read_is_reported(tmp_path):
    def body(name):
        return f"+def test_{name}():\n+    assert {name} == 1\n" + "+# pad\n" * 30

    tests = split_diff(_file("api/a_test.py", body("api")) + _file("ui/b_test.py", body("web")))
    found, _ = _from_tests(
        tmp_path, lambda system, text: "no idea" if "ui/b_test.py" in text else _answer(("api", "test_api", "assert api == 1")),
        tests=tests, limit=400)
    assert [c.text for c in found.criteria] == ["api"] and found.unread == ["ui/b_test.py"]
    store = _store(tmp_path / "run", found.criteria[0])
    store.notes.update(criteria_unread=found.unread, criteria_over_limit=[], criteria_unsupported=0)
    text = render_markdown(store.manifest())
    assert "could not be read" in text and "ui/b_test.py" in text


def test_repeats_keep_their_first_place_in_the_round(tmp_path):
    def body(prefix):
        return f"+def test_{prefix}():\n+    assert {prefix} == 1\n+    assert shared == 1\n" + "+# pad\n" * 30

    tests = split_diff(_file("api/a_test.py", body("api")) + _file("ui/b_test.py", body("web")))

    def answer(system, text):
        prefix = "api" if "api/a_test.py" in text else "web"
        return _answer(("Shared", f"test_{prefix}", "assert shared == 1"), (prefix, f"test_{prefix}", f"assert {prefix} == 1"))

    found, _ = _from_tests(tmp_path, answer, tests=tests, limit=400, ceiling=2)
    assert [c.text for c in found.criteria] == ["Shared", "api"] and found.over_limit == ["web"]


def test_only_tests_of_deployed_code_count_and_ignore_wins_over_tests():
    profile = ProductProfile.model_validate({
        "name": "shop", "container": {"image": "shop"}, "health": {"command": "true"},
        "update": {"rules": [{"name": "api", "paths": ["api/*"], "run": "build"}],
                   "tests": ["*_test.py", "*.spec.ts"], "ignore": ["api/harness/*"]},
    })
    change = select(profile, "".join(_file(p) for p in ("api/a_test.py", "api/harness/b_test.py", "tools/c_test.py")))
    assert [f.path for f in change.tests] == ["api/a_test.py"]
    assert change.ignored == ["api/harness/b_test.py"] and change.undeployed == ["tools/c_test.py"]
    moved = "diff --git a/api/a_test.py b/api/harness/a.spec.ts\nsimilarity index 100%\nrename from api/a_test.py\nrename to api/harness/a.spec.ts\n"
    change = select(profile, moved)
    assert change.files == [] and change.ignored == ["api/harness/a.spec.ts"]  # a test moved among non-runtime paths is no behaviour


def test_bullets_inside_a_code_block_are_not_criteria():
    task = VerificationTask.from_mr_description(
        "Title\n\n## Verification\n\n- Real criterion.\n\n```\n## Verification\n- go test ./...\n```\n- Another one.\n")
    assert [c.text for c in task.criteria] == ["Real criterion.", "Another one."]


def test_leftovers_show_without_criteria_and_an_old_passed_run_is_not_contradicted(tmp_path):
    empty = EvidenceStore(tmp_path / "one", VerificationTask(title="t", patch="x.patch"))
    empty.notes.update(product="p", started=100, criteria_over_limit=["web **behaviour**"], criteria_unsupported=4, criteria_unread=[])
    manifest = empty.close()
    text = render_markdown(manifest)
    assert "4 criteria" in text and "web \\*\\*behaviour\\*\\*" in text
    page = handle(tmp_path, "/run/one?lang=en")[2].decode()
    assert "Criteria not checked" in page and "web **behaviour**" in page and "4 criteria" in page
    old = {**manifest, "verdict": "passed", "criteria": [
        {"id": "t1", "text": "x", "inferred": False, "source": "tests", "basis": "test_x: assert **READY**", "status": "passed"}]}
    text = render_markdown(old)
    assert "cannot be reported as passed" not in text and "`test_x: assert **READY**`" in text
