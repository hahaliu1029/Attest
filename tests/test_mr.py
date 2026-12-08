"""Tasks built from an MR description; criteria the model had to infer cap the verdict."""

from types import SimpleNamespace

import pytest

from attest import agent
from attest.evidence import Check, EvidenceStore
from attest.profile import VerificationTask
from attest.report import render_markdown

WITH_SECTION = """# fix(catalog): include items with unassigned categories

Items that have no category were dropped by the "unassigned" filter.

## Verification

- Filtering the catalog by unassigned category shows items that have no category.
- [ ] Filtering by supplies still shows only supply items.
1. The total above the list matches the number of rows.

## Notes

- not a criterion
"""

WITHOUT_SECTION = "fix(web): email validation unified\n\nUse one validator for all email inputs.\n"


class OneReply:
    """Stands in for the one-shot pi call that infers criteria."""

    def __init__(self, text, returncode=0, stderr=""):
        self.text = text
        self.returncode = returncode
        self.stderr = stderr
        self.inputs = []

    def __call__(self, command, input, **options):
        self.inputs.append((command, input))
        return SimpleNamespace(stdout=self.text, returncode=self.returncode, stderr=self.stderr)


@pytest.fixture(autouse=True)
def _pi_binary(monkeypatch):
    monkeypatch.setattr(agent, "_pi_command", lambda: ["pi"])


def _infer(reply, task, diff, tmp_path):
    return agent.infer_criteria(agent.ModelConfig(model="m"), task, diff, tmp_path, run=reply)


def test_criteria_are_read_from_the_verification_section():
    task = VerificationTask.from_mr_description(WITH_SECTION)
    assert task.title == "fix(catalog): include items with unassigned categories"
    assert [c.id for c in task.criteria] == ["c1", "c2", "c3"]
    assert task.criteria[1].text == "Filtering by supplies still shows only supply items."
    assert not any(c.inferred for c in task.criteria)
    assert "have no category" in task.description


def test_description_without_a_section_gives_no_criteria():
    task = VerificationTask.from_mr_description(WITHOUT_SECTION)
    assert task.title == "fix(web): email validation unified" and task.criteria == []


def test_chinese_section_heading_is_recognised():
    task = VerificationTask.from_mr_description("# t\n\n## 验收标准\n\n- 列表加载成功\n")
    assert [c.text for c in task.criteria] == ["列表加载成功"]


def test_model_infers_criteria_and_they_are_flagged(tmp_path):
    reply = OneReply('Here you go:\n```json\n["Email inputs reject \\"a@\\"", "Valid emails are accepted"]\n```')
    criteria = _infer(reply, VerificationTask.from_mr_description(WITHOUT_SECTION), "diff --git a/x b/x", tmp_path)
    assert [(c.id, c.inferred) for c in criteria] == [("i1", True), ("i2", True)]
    command, text = reply.inputs[0]
    assert "diff --git a/x b/x" in text and "--no-tools" in command and "--print" in command


def test_unparseable_inference_gives_no_criteria(tmp_path):
    assert _infer(OneReply("I cannot tell."), VerificationTask(title="t"), "", tmp_path) == []


def test_inference_reports_pi_failure_without_the_model_key(tmp_path):
    reply = OneReply('["partial output"]', returncode=1, stderr="Request failed with key test-secret")
    with pytest.raises(RuntimeError, match=r"pi criteria inference failed.*\[redacted\]") as error:
        agent.infer_criteria(agent.ModelConfig(model="m", api_key="test-secret"),
                             VerificationTask(title="t"), "", tmp_path, run=reply)
    assert "test-secret" not in str(error.value)


def test_inferred_criteria_cap_the_verdict_at_unconfirmed(tmp_path):
    task = VerificationTask(title="t")
    store = EvidenceStore(tmp_path, task)
    store.set_inferred_criteria(_infer(OneReply('["A works"]'), task, "", tmp_path))
    ev = store.add_artifact("shell", ".txt", "out").id
    store.record_check(Check(criterion_id="i1", title="A", status="passed", summary="s", evidence=[ev]))
    assert store.verdict() == "unconfirmed"
    text = render_markdown(store.manifest())
    assert "inferred" in text and "A works" in text


def test_kind_is_read_from_a_branch_prefix_or_commit_type():
    kind = VerificationTask.kind_of
    assert kind("Merge branch 'fix/SHOP-23-unassigned-category' into 'dev'") == "fix"
    assert kind("Merge branch 'feature/SHOP-81-order-export' into 'dev'") == "feature"
    assert kind("feat(web): export columns\n\nalso fix/typo") == "feature"
    assert kind("Update readme") is None
    assert VerificationTask.from_mr_description(WITH_SECTION).kind == "fix"
    assert VerificationTask.from_mr_description(WITH_SECTION, kind="feature").kind == "feature"
