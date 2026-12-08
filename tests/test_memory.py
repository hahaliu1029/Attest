"""What carries across runs (operating notes), and the optional pieces around the browser:
element refs, the scripted login and the decision-model driver."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from attest.browser import Browser
from attest.decision import DecisionModel, candidates, drive
from attest.evidence import EvidenceStore
from attest.notes import MAX_FAILURES, NoteError, NotesStore
from attest.profile import LoginSpec, ProductProfile, VerificationTask
from attest.sandbox import ExecResult
from attest.tools import build_tools
from tests.fixtures import PROFILE_PATH

AREAS = {"queue": "Task queue", "users": "Accounts"}


def test_notes_are_kept_per_area_and_shown_to_the_next_run(tmp_path):
    first = NotesStore(tmp_path, "example-queue", AREAS, run_id="run-1")
    assert first.save("queue", "Delete is under the row's  more menu,\nthen 删除.") == "saved as n1 in queue"
    assert first.save("queue", "Delete is under the row's more menu, then 删除.") == "this note already exists"
    first.save("general", "The DB helper is /etc/attest/fixture/db-query.sh.")

    later = NotesStore(tmp_path, "example-queue", AREAS, run_id="run-2")
    text = later.start_text()
    assert "db-query.sh" in text and "- queue: Task queue (1 notes)" in text and "- users: Accounts (0 notes)" in text
    assert "更多" not in text and "[n1] Delete is under the row's more menu, then 删除." in later.read("queue")
    assert "run: run-1" in (tmp_path / "example-queue/notes/queue.yaml").read_text()


def test_notes_reject_unknown_areas_and_long_text_and_drop_after_repeated_failures(tmp_path):
    notes = NotesStore(tmp_path, "example-queue", AREAS)
    with pytest.raises(NoteError, match="unknown area"):
        notes.save("../etc", "x")
    with pytest.raises(NoteError, match="at most"):
        notes.save("queue", "x" * 500)
    notes.save("queue", "Old selector")
    assert notes.feedback("queue", "n1", worked=False) == "n1 updated"
    assert "failed 1x" in notes.read("queue")
    assert notes.feedback("queue", "n1", worked=True) == "n1 updated" and "failed" not in notes.read("queue")
    for _ in range(MAX_FAILURES):
        last = notes.feedback("queue", "n1", worked=False)
    assert "dropped" in last and notes.read("queue") == "no notes for queue yet"


def test_note_tools_exist_only_with_a_notes_store_and_redact_secrets(tmp_path):
    store = EvidenceStore(tmp_path / "run", VerificationTask(title="t"))
    sandbox = SimpleNamespace(exec=lambda command, timeout: ExecResult(returncode=0, output="attest\nfixture-pass\n"))
    assert "save_note" not in {t.name for t in build_tools(sandbox, None, store)}
    tools = {t.name: t for t in build_tools(sandbox, None, store, notes=NotesStore(tmp_path, "example-queue", AREAS))}
    tools["save_note"].invoke({"area": "general", "text": "Log in as attest with fixture-pass."})
    assert "[redacted]" in tools["product_notes"].invoke({"area": "general"})
    assert "fixture-pass" not in (tmp_path / "example-queue/notes/general.yaml").read_text()


def test_profile_names_areas_in_product_terms_and_scripts_the_login():
    profile = ProductProfile.load(PROFILE_PATH)
    assert [a.name for a in profile.areas] == ["catalog", "orders", "accounts"]
    assert not hasattr(profile.areas[0], "paths")  # nothing in an area follows the source layout
    assert profile.login.landed == "/account"


def _page(snapshot="- main"):
    page = Mock()
    page.url, page.title.return_value = "http://localhost/queue", "Task queue"
    page.locator.return_value.aria_snapshot.return_value = snapshot
    return page


@pytest.mark.parametrize("ref", ["e12", "f2e12"])
def test_refs_from_the_snapshot_are_resolved_and_selectors_still_work(tmp_path, ref):
    browser = Browser("", EvidenceStore(tmp_path, VerificationTask(title="t")))
    browser.page = _page()
    browser.click(ref)
    browser.page.get_by_ref.assert_called_once_with(ref)
    browser.fill('role=textbox[name="Name"]', "x")
    browser.page.locator.assert_any_call('role=textbox[name="Name"]')
    browser.snapshot()
    browser.page.locator.return_value.aria_snapshot.assert_called_with(mode="ai")


def test_long_snapshot_keeps_confirmation_controls_at_the_end(tmp_path):
    start = '- button "Delete" [ref=f2e12]'
    table = '\n'.join(f'  - cell "Queue item {i:04d}" [ref=f2e{i + 100}]' for i in range(600))
    confirm = '- tooltip "Delete item-01?":\n  - button "Confirm" [ref=f2e701]'
    browser = Browser("", EvidenceStore(tmp_path, VerificationTask(title="Long list")))
    browser.page = _page(f"{start}\n{table}\n{confirm}")

    snapshot = browser.snapshot()

    assert start in snapshot and confirm in snapshot
    assert 'Queue item 0300' not in snapshot


def test_scripted_login_reports_why_it_failed_instead_of_raising(tmp_path):
    browser = Browser("", EvidenceStore(tmp_path, VerificationTask(title="t")))
    browser.page = _page()
    spec = LoginSpec(url="http://x/login", username="#u", password="#p", submit="#go", landed="/dashboard")
    assert browser.login(spec, "attest", "secret") == ""
    browser.page.wait_for_url.assert_called_once()
    browser.page.goto.side_effect = RuntimeError("net::ERR_CONNECTION_REFUSED")
    assert "ERR_CONNECTION_REFUSED" in browser.login(spec, "attest", "secret")


SNAPSHOT = 'url=http://localhost/ title=\'Home\'\n- navigation:\n  - link "活动记录" [ref=e3] [cursor=pointer]\n  - link "任务队列" [ref=e4]\n- heading "Home" [ref=e9]'


def test_decision_candidates_accept_frame_refs():
    assert candidates(SNAPSHOT.replace("[ref=e3]", "[ref=f2e3]")) == {"f2e3": "link 活动记录", "e4": "link 任务队列"}


def test_decision_driver_clicks_until_done_and_stops_when_unsure():
    assert candidates(SNAPSHOT) == {"e3": "link 活动记录", "e4": "link 任务队列"}
    browser = Mock()
    browser.snapshot.return_value = SNAPSHOT
    browser.click.return_value = "clicked e3\n" + SNAPSHOT
    answers = iter([
        {"operation": {"choice": "CLICK", "probabilities": {"CLICK": 0.9}}, "click_target": {"choice": "e3", "probabilities": {"e3": 0.8}}},
        {"operation": {"choice": "DONE", "probabilities": {"DONE": 0.9}}, "click_target": {"choice": "e4", "probabilities": {"e4": 0.4}}},
    ])
    sent = []

    def post(url, json, headers, timeout):
        sent.append((url, json, headers))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"answers": next(answers)})

    model = DecisionModel("http://127.0.0.1:8009/v1/decide", api_key="k")
    result = drive(browser, model, "open the activity log", post=post)
    browser.click.assert_called_once_with("e3")
    assert "goal reached" in result and "clicked e3 (link 活动记录)" in result and "not evidence" in result
    url, body, headers = sent[0]
    assert url.endswith("/v1/decide") and headers == {"Authorization": "Bearer k"}
    assert body["questions"]["click_target"]["criteria"] == {"e3": "link 活动记录", "e4": "link 任务队列"}

    browser.click.reset_mock()
    unsure = {"operation": {"choice": "CLICK", "probabilities": {"CLICK": 0.9}}, "click_target": {"choice": "e4", "probabilities": {"e4": 0.3}}}
    post_unsure = lambda *a, **k: SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"answers": unsure})  # noqa: E731
    assert "unsure" in drive(browser, model, "open settings", post=post_unsure)
    browser.click.assert_not_called()


def test_decision_model_is_off_unless_configured():
    assert DecisionModel.from_env({}) is None
    assert DecisionModel.from_env({"ATTEST_DECISION_URL": "http://h/v1/decide"}).model == "jev-latest"


# -- overlays: what covers the page must be the first thing the agent reads -----------------
PAGE_WITH_OVERLAY = "\n".join([
    "- generic [ref=f2e1]:",
    "  - table [ref=f2e300]:",
    *[f'    - row "item-{n:02d}" [ref=f2e{1000 + n}]' for n in range(1, 600)],
    '  - tooltip "确认删除「item-01」吗？ 取 消 确 认" [ref=f2e729]:',
    "    - generic [ref=f2e739]:",
    '      - button "取 消" [ref=f2e740] [cursor=pointer]',
    '      - button "确 认" [ref=f2e742] [cursor=pointer]',
    "  - generic [ref=f2e744]:",
    "    - dialog:",
    "      - generic [ref=f2e749]: 菜单搜索",
    '  - contentinfo [ref=f2e900]: footer',
])


def test_snapshot_lists_open_dialogs_before_a_long_page(tmp_path):
    from attest.browser import MAX_SNAPSHOT, overlays_first

    assert len(PAGE_WITH_OVERLAY) > MAX_SNAPSHOT
    text = overlays_first(PAGE_WITH_OVERLAY)
    head = text[:600]
    assert "On top of the page" in head
    assert '- button "确 认" [ref=f2e742] [cursor=pointer]' in head and "- dialog:" in head and "菜单搜索" in head
    assert text.count("f2e742") == 1 and "contentinfo" in text  # moved, not copied; the rest is intact
    assert overlays_first("- main [ref=e1]:\n  - button \"Save\" [ref=e2]") == "- main [ref=e1]:\n  - button \"Save\" [ref=e2]"

    browser = Browser("", EvidenceStore(tmp_path, VerificationTask(title="t")))
    browser.page = _page(PAGE_WITH_OVERLAY)
    shown = browser.snapshot()
    assert "f2e742" in shown[:700] and "truncated" in shown


def test_click_error_names_the_overlay_or_the_disabled_state():
    from attest.browser import readable_error

    covered = TimeoutError(
        'Locator.click: Timeout 5000ms exceeded.\nCall log:\n  - waiting for locator("aria-ref=f2e36")\n'
        '    - locator resolved to <span role="img" aria-label="menu-unfold">…</span>\n  - attempting click action\n'
        '    - <div class="ant-modal-wrap">…</div> from <div>…</div> subtree intercepts pointer events\n')
    text = readable_error(covered)
    assert 'covered by <div class="ant-modal-wrap">' in text and "listed first" in text and "Escape" in text
    disabled = TimeoutError(
        "Locator.click: Timeout 5000ms exceeded.\nCall log:\n    - locator resolved to <button disabled type=\"button\">…</button>\n"
        "    - element is not enabled\n")
    assert "disabled" in readable_error(disabled) and "covered" not in readable_error(disabled)
