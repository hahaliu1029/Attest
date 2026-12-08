"""A change of any size is read whole: split by file, packed into parts the model can take,
areas derived per part and merged. Only what was really left unread caps the verdict."""

import json
from types import SimpleNamespace

import pytest

from attest import agent
from attest.agent import ModelConfig, build_user_prompt, infer_change_areas
from attest.change import pack, select, split_diff
from attest.evidence import ChangeArea, Check, EvidenceStore
from attest.profile import ProductProfile, VerificationTask
from attest.report import render_markdown
from attest.tools import build_tools
from attest.web import handle
from tests.fakepi import areas

TASK = VerificationTask.model_validate({"title": "t", "criteria": [{"id": "a", "text": "A works"}]})
PROFILE = ProductProfile.model_validate({
    "name": "shop", "container": {"image": "shop"}, "health": {"command": "true"},
    "update": {
        "rules": [{"name": "api", "paths": ["api/*"], "run": "build"}, {"name": "ui", "paths": ["ui/*"], "run": "build"}],
        "ignore": ["*_test.py", "*.md"],
    },
})


def _file(path, body="+changed\n-old\n", old=None):
    return f"diff --git a/{old or path} b/{path}\n--- a/{old or path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}"


def _files(*specs):
    return split_diff("".join(_file(path, body) for path, body in specs))


class Replies:
    """Stands in for the one-shot pi calls: `answer(system_prompt, text)` gives each reply."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, command, input, **options):
        system = command[command.index("--system-prompt") + 1]
        self.calls.append((system, input))
        return SimpleNamespace(stdout=self.answer(system, input), returncode=0, stderr="")


@pytest.fixture(autouse=True)
def _pi_binary(monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])


# -- reading the diff ----------------------------------------------------------------------
def test_a_diff_is_split_by_file_with_its_line_counts():
    files = split_diff(_file("api/orders.py", "+a\n+b\n-c\n") + _file("ui/new name.js", old="ui/old.js"))
    assert [(f.path, f.added, f.removed) for f in files] == [("api/orders.py", 2, 1), ("ui/new name.js", 1, 1)]
    assert files[0].text.startswith("diff --git a/api/orders.py") and "ui/" not in files[0].text
    assert split_diff("") == []


def test_only_files_that_reach_the_running_product_are_kept():
    change = select(PROFILE, "".join(_file(p) for p in (
        "api/orders.py", "api/orders_test.py", "api/README.md", "tools/release.sh", "ui/cart.js")))
    assert [f.path for f in change.files] == ["api/orders.py", "ui/cart.js"]
    assert change.ignored == ["api/orders_test.py", "api/README.md"]  # the profile says they change no behaviour
    assert change.undeployed == ["tools/release.sh"]  # no update rule deploys it
    assert "orders_test" not in change.text and "ui/cart.js" in change.text


def test_files_are_packed_into_parts_under_the_limit_and_an_oversize_file_is_cut():
    files = _files(("api/a.py", "+a\n" * 10), ("api/b.py", "+b\n" * 10), ("api/huge.py", "+h\n" * 400), ("ui/c.js", "+c\n"))
    parts, gaps = pack(files, limit=300, max_parts=10)
    assert [[f.path for f in part] for part in parts] == [["api/a.py", "api/b.py"], ["api/huge.py"], ["ui/c.js"]]
    assert all(sum(len(f.text) for f in part) <= 300 for part in parts)
    assert len(gaps) == 1 and "api/huge.py" in gaps[0]

    parts, gaps = pack(files, limit=300, max_parts=2)
    assert len(parts) == 2 and any("ui/c.js" in gap for gap in gaps)


# -- deriving areas from every part ---------------------------------------------------------
def test_areas_come_from_every_part_of_a_large_diff_and_are_merged(tmp_path):
    files = _files(("api/a.py", "+early\n" * 30), ("ui/z.js", "+late hunk\n" * 30))

    def answer(system, text):
        if "merge" in system.lower():
            assert "Orders total" in text and "Cart badge" in text
            return "[[2, 3], [1]]"
        return areas("Orders total") if "api/a.py" in text else areas("Cart badge", "Cart badge count")

    replies = Replies(answer)
    found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, files, tmp_path, run=replies, limit=500)
    assert [(a.id, a.text) for a in found] == [("change-1", "Cart badge / Cart badge count"), ("change-2", "Orders total")]
    assert gaps == []
    sent = [text for system, text in replies.calls if "merge" not in system.lower()]
    assert len(sent) == 2 and any("late hunk" in text for text in sent)  # the end of the diff was read


def test_a_small_diff_takes_one_call_and_no_merge(tmp_path):
    replies = Replies(lambda system, text: areas("Orders total"))
    found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, _files(("api/a.py", "+x\n")), tmp_path, run=replies)
    assert [a.text for a in found] == ["Orders total"] and gaps == [] and len(replies.calls) == 1
    assert infer_change_areas(ModelConfig(model="m"), TASK, [], tmp_path, run=replies) == ([], [])


def test_an_unreadable_part_is_a_gap_and_the_other_parts_still_count(tmp_path):
    files = _files(("api/a.py", "+early\n" * 30), ("ui/z.js", "+late\n" * 30))
    replies = Replies(lambda system, text: "no idea" if "ui/z.js" in text else areas("Orders total"))
    found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, files, tmp_path, run=replies, limit=400)
    assert [a.text for a in found] == ["Orders total"]
    assert len(gaps) == 1 and "ui/z.js" in gaps[0] and "api/a.py" not in gaps[0]


def test_areas_over_the_ceiling_are_named_as_a_gap(tmp_path):
    many = areas(*[f"Behaviour {n}" for n in range(1, 6)])
    files = _files(*[(f"api/f{n}.py", "+x\n" * 30) for n in range(4)])
    replies = Replies(lambda system, text: "unreadable" if "merge" in system.lower() else many.replace("Behaviour", text.split("api/f")[1][0]))
    found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, files, tmp_path, run=replies, limit=250, ceiling=12)
    assert len(found) == 12 and len({a.text for a in found}) == 12  # the failed merge fell back to the plain list
    assert len(gaps) == 1 and "8 change areas" in gaps[0] and "3 5" in gaps[0]


# -- verdict, prompt, tool and report ---------------------------------------------------------
def test_a_gap_caps_the_verdict_and_the_reports_name_it(tmp_path):
    store = EvidenceStore(tmp_path / "one", TASK)
    store.set_change_areas([ChangeArea(id="change-1", text="Orders total")], gaps=["ui/z.js was not read | <b>"])
    store.notes.update(product="shop", started=100, change_ignored=["api/orders_test.py"])
    ev = store.add_artifact("shell", ".txt", "out").id
    for target in ("a", "change-1"):
        store.record_check(Check(criterion_id=target, title=target, status="passed", summary="s", evidence=[ev],
                                 reached_through="GET /orders"))
    assert store.verdict() == "incomplete"
    manifest = store.close()
    text = render_markdown(manifest)
    assert manifest["change_gaps"] == ["ui/z.js was not read | <b>"]
    assert "- ui/z.js was not read | &lt;b>" in text and "cannot be reported as passed" in text
    assert "api/orders_test.py" in text

    status, _, body = handle(tmp_path, "/run/one")
    assert status == 200 and "ui/z.js was not read | &lt;b&gt;" in body.decode()

    clean = EvidenceStore(tmp_path / "two", TASK)
    clean.set_change_areas([], gaps=[])
    clean.record_check(Check(criterion_id="a", title="a", status="passed", summary="s",
                             evidence=[clean.add_artifact("shell", ".txt", "out").id]))
    assert clean.verdict() == "passed"


def test_a_large_change_is_listed_by_file_and_read_on_demand(tmp_path):
    files = _files(("api/a.py", "+first\n" * 40), ("ui/z.js", "+second\n" * 3))
    listed = build_user_prompt(PROFILE, TASK, "", files=files)
    assert "- api/a.py (+40 -0)" in listed and "- ui/z.js (+3 -0)" in listed
    assert "change_diff" in listed and "+first" not in listed
    inline = build_user_prompt(PROFILE, TASK, "".join(f.text for f in files))
    assert "+first" in inline and "change_diff" not in inline

    store = EvidenceStore(tmp_path, TASK)
    tools = {t.name: t for t in build_tools(None, None, store, credentials={}, change_files=files, diff_part_chars=200)}
    assert "change_diff" not in {t.name for t in build_tools(None, None, store, credentials={})}
    first = tools["change_diff"].invoke({"path": "api/a.py"})
    assert first.startswith("[part 1 of") and "diff --git a/api/a.py" in first and len(first) < 300
    assert "+first" in tools["change_diff"].invoke({"path": "api/a.py", "part": 2})
    assert "+second" in tools["change_diff"].invoke({"path": "ui/z.js"})
    unknown = tools["change_diff"].invoke({"path": "nope.py"})
    assert unknown.startswith("ERROR") and "api/a.py" in unknown


# -- awkward diffs ---------------------------------------------------------------------------
AWKWARD = (
    'diff --git "a/api/\\346\\226\\207 x.py" "b/api/\\346\\226\\207 x.py"\n'
    '--- "a/api/\\346\\226\\207 x.py"\n+++ "b/api/\\346\\226\\207 x.py"\n@@ -1 +1 @@\n-old\n+new\n'
    "diff --git a/api/start b/archive/start\nsimilarity index 100%\nrename from api/start\nrename to archive/start\n"
    "diff --git a/api/a b/c.sql b/api/a b/c.sql\n--- a/api/a b/c.sql\n+++ b/api/a b/c.sql\n@@ -2 +2 @@\n--- a comment\n+++ a comment\n"
    "diff --git a/api/gone.py b/api/gone.py\ndeleted file mode 100644\n--- a/api/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    "diff --git a/ui/run.sh b/ui/run.sh\nold mode 100644\nnew mode 100755\n"
    "diff --git a/ui/logo.png b/ui/logo.png\nindex 1..2 100644\nBinary files a/ui/logo.png and b/ui/logo.png differ\n"
)


def test_quoted_renamed_deleted_binary_and_mode_only_files_are_all_read():
    files = split_diff(AWKWARD.replace("\n", "\r\n"))
    assert [(f.old_path, f.path) for f in files] == [
        ("api/文 x.py", "api/文 x.py"), ("api/start", "archive/start"), ("api/a b/c.sql", "api/a b/c.sql"),
        ("api/gone.py", "api/gone.py"), ("ui/run.sh", "ui/run.sh"), ("ui/logo.png", "ui/logo.png"),
    ]
    assert (files[2].added, files[2].removed) == (1, 1)  # content that looks like a file header still counts
    assert "".join(f.text for f in files) == AWKWARD.replace("\n", "\r\n")  # nothing between the files is lost

    change = select(PROFILE, AWKWARD)
    assert [f.path for f in change.files] == [f.path for f in files]  # the rename out of api/ still changes api/
    assert change.undeployed == [] and change.ignored == []


def test_text_that_is_not_a_git_diff_is_refused_not_silently_empty():
    with pytest.raises(ValueError, match="git-format"):
        split_diff("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n")
    assert split_diff(" \n") == []


def test_a_profile_without_update_rules_keeps_every_file():
    bare = ProductProfile.model_validate({"name": "p", "container": {"image": "i"}, "health": {"command": "true"}})
    assert [f.path for f in select(bare, _file("anything/x.py")).files] == ["anything/x.py"]


# -- answers that cannot be trusted ----------------------------------------------------------
def _two_parts():
    return _files(("api/a.py", "+early\n" * 30), ("ui/z.js", "+late\n" * 30))


def test_the_merge_can_group_and_order_but_neither_drop_nor_invent(tmp_path):
    def run_with(merge_answer):
        def answer(system, text):
            if "merge" in system.lower():
                assert "1. Orders total" in text and "3. Cart badge count" in text
                return merge_answer
            return areas("Orders total") if "api/a.py" in text else areas("Cart badge", "Cart badge count")
        return infer_change_areas(ModelConfig(model="m"), TASK, _two_parts(), tmp_path, run=Replies(answer), limit=400)

    found, gaps = run_with("[[2, 3], [1]]")
    assert [a.text for a in found] == ["Cart badge / Cart badge count", "Orders total"] and gaps == []
    for bad in ('["Something else entirely"]', "[[2], [1]]", "[[1, 2, 3, 4]]", "[[1, 1], [2], [3]]", "nonsense"):
        found, gaps = run_with(bad)
        assert [a.text for a in found] == ["Orders total", "Cart badge", "Cart badge count"] and gaps == []


def test_an_answer_with_anything_but_strings_is_unreadable_and_six_areas_are_all_kept(tmp_path):
    files = _files(("api/a.py", "+x\n"))
    for unreadable in ("[null]", '["a bare sentence"]', '[{"exercise": "x"}]', '[{"exercise": "x", "expect": " "}]'):
        found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, files, tmp_path, run=Replies(lambda *_: unreadable))
        assert found == [] and "could not be read" in gaps[0], unreadable
    six = areas(*[f"Behaviour {n}" for n in range(6)])
    found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, files, tmp_path, run=Replies(lambda *_: six))
    assert len(found) == 6 and gaps == []


def test_a_failed_or_timed_out_call_is_a_gap_and_the_other_parts_still_count(tmp_path):
    import subprocess

    def flaky(command, input, **options):
        system = command[command.index("--system-prompt") + 1]
        if "merge" in system.lower():
            return SimpleNamespace(stdout="", returncode=1, stderr="boom")
        if "ui/z.js" in input:
            raise subprocess.TimeoutExpired(command, 600)
        return SimpleNamespace(stdout=areas("Orders total", "Orders tax"), returncode=0, stderr="")

    found, gaps = infer_change_areas(ModelConfig(model="m"), TASK, _two_parts(), tmp_path, run=flaky, limit=400)
    assert [a.text for a in found] == ["Orders total", "Orders tax"]
    assert len(gaps) == 1 and "ui/z.js" in gaps[0]


# -- the on-demand diff ------------------------------------------------------------------------
def test_change_diff_redacts_before_paging_and_joins_sections_of_one_path(tmp_path):
    store = EvidenceStore(tmp_path, TASK)
    store.protect_secret("SECRETVALUE")
    files = split_diff(_file("api/a.py", "+" + "x" * 150 + "SECRETVALUE" + "y" * 150 + "\n") + _file("api/a.py", "+second section\n"))
    tool = {t.name: t for t in build_tools(None, None, store, credentials={}, change_files=files, diff_part_chars=200)}["change_diff"]
    pages = [tool.invoke({"path": "api/a.py", "part": n}) for n in (1, 2, 3)]
    assert not any(piece in "".join(pages) for piece in ("SECRET", "VALUE")) and "[redacted]" in "".join(pages)
    assert "second section" in "".join(pages)


def test_the_file_list_in_the_prompt_is_bounded():
    files = _files(*[(f"api/f{n}.py", "+x\n") for n in range(450)])
    prompt = build_user_prompt(PROFILE, TASK, "", files=files)
    assert "api/f0.py" in prompt and "api/f449.py" not in prompt and "250 more" in prompt
