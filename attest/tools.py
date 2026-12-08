"""The agent's tool surface. Kept small on purpose: internal models are more
reliable with few, plainly described tools."""

from __future__ import annotations

from typing import Literal

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel

from attest.browser import Browser
from attest.change import FileDiff
from attest.decision import DecisionModel, drive
from attest.evidence import Check, CheckStatus, EvidenceStore, Issue, Severity
from attest.notes import NotesStore
from attest.sandbox import SandboxClient

MAX_SHELL_OUTPUT = 6_000
DIFF_PART_CHARS = 12_000  # of one file's diff per change_diff call
FINISH = "finish"
PLAN = "plan"
RECORD_TOOLS = ("record_check", "report_issue", FINISH)  # all the agent keeps once its budget is spent
PLAN_FREE_TOOLS = (PLAN, "product_notes", "change_diff")  # callable before a plan exists

_TARGET_HELP = (
    "`target` is the full ref from the latest page snapshot, such as f2e12. A Playwright selector also works "
    "(role=button[name=\"Delete\"], text=Server list) when no snapshot shows the element."
)


class PlanStep(BaseModel):
    criterion_id: str  # a criterion id or a change area id
    actions: str  # what will be done, in a sentence
    evidence: str  # what will be captured to decide the criterion


def fixture_credentials(sandbox: SandboxClient, store: EvidenceStore) -> dict[str, str]:
    """The test account from the image. The password is registered for redaction."""
    fixture = sandbox.exec(
        'if [ -r /etc/attest/product.env ]; then . /etc/attest/product.env && '
        'printf "%s\\n%s\\n" "${ATTEST_FIXTURE_USERNAME:-}" "${ATTEST_FIXTURE_PASSWORD:-}"; fi',
        timeout=10,
    )
    fields = fixture.output.splitlines() if fixture.ok else []
    credentials = dict(zip(("username", "password"), fields)) if len(fields) == 2 else {}
    store.protect_secret(credentials.get("password", ""))
    return credentials


def build_tools(
    sandbox: SandboxClient, browser: Browser, store: EvidenceStore,
    notes: NotesStore | None = None, credentials: dict[str, str] | None = None,
    decision: DecisionModel | None = None, change_files: list[FileDiff] | None = None,
    diff_part_chars: int = DIFF_PART_CHARS,
) -> list[BaseTool]:
    """`change_files` is given when the change is too long for the prompt; the agent then
    reads one file's diff at a time with change_diff."""
    if credentials is None:
        credentials = fixture_credentials(sandbox, store)

    def plan(steps: list[PlanStep]) -> str:
        """State the plan before acting: one step per acceptance criterion and per change area
        (`criterion_id` takes either id), with the actions you will take and the evidence that
        will decide it. Call it again to revise."""
        missing = sorted(set(store.targets()) - {s.criterion_id for s in steps})
        if missing:
            return f"ERROR: the plan has no step for {missing}"
        store.notes["plan"] = [s.model_dump() for s in steps]
        store.log("plan", steps=store.notes["plan"])
        return "plan recorded"

    def shell(command: str, evidence_note: str = "", timeout_seconds: int = 120) -> str:
        """Run a shell command inside the product container (database queries, logs, curl).
        Each call is a new shell, so chain with && when state matters. Set `evidence_note`
        to save the full output as evidence and get an evidence id back."""
        result = sandbox.exec(command, timeout=timeout_seconds)
        status = "timed out" if result.timed_out else f"exit code {result.returncode}"
        text = store.redact(result.output)
        saved = ""
        if evidence_note:
            artifact = store.add_artifact("shell", ".txt", f"$ {command}\n[{status}]\n{text}", evidence_note)
            saved = f"\nsaved as evidence {artifact.id}"
        if len(text) > MAX_SHELL_OUTPUT:
            text = f"[first {len(text) - MAX_SHELL_OUTPUT} chars dropped]\n" + text[-MAX_SHELL_OUTPUT:]
        return f"[{status}]\n{text}{saved}"

    def browser_navigate(url: str) -> str:
        """Open a URL in the browser inside the container (the product is on localhost there).
        Returns the page that loaded as an accessibility tree."""
        return browser.navigate(url)

    def browser_snapshot() -> str:
        """Read the current page as an accessibility tree: roles, names, text, table rows, each
        element with a ref such as [ref=f2e12] to use as a `target`.
        browser_navigate, browser_click and browser_press already return it."""
        return browser.snapshot()

    def browser_click(target: str, capture_text: str = "") -> str:
        return browser.click(target, capture_text=capture_text)

    def browser_fill(target: str, value: str) -> str:
        return browser.fill(target, value)

    def browser_fill_fixture(target: str, field: Literal["username", "password"]) -> str:
        """Fill a login field with the configured fixture username or password."""
        value = credentials.get(field)
        if not value:
            return f"ERROR: fixture {field} is not configured in /etc/attest/product.env"
        return browser.fill(target, value)

    def browser_press(key: str) -> str:
        """Press a key such as Enter or Escape. Returns the page afterwards."""
        return browser.press(key)

    def browser_wait_for_text(text: str, seconds: int = 15) -> str:
        """Wait until the given text is visible on the page."""
        return browser.wait_for_text(text, seconds)

    def browser_screenshot(note: str) -> str:
        """Save a screenshot of the current page as evidence. Returns the evidence id."""
        return browser.screenshot(note)

    def browser_network(url_contains: str, note: str) -> str:
        """Save API requests whose URL path contains `url_contains` as evidence, including
        method, URL path, status and redacted JSON bodies. Returns the evidence id."""
        return browser.network(url_contains, note)

    def record_check(
        title: str, status: CheckStatus, summary: str, evidence: list[str], criterion_id: str = "",
        reached_through: str = "",
    ) -> str:
        """Record the result of one check. `status`: passed, failed, blocked (the environment
        prevented the check) or not_verified. passed and failed need evidence ids. Set
        `criterion_id` to the id of the acceptance criterion or the change area the check answers.
        A change area recorded as passed needs `reached_through`: the pages or requests that run
        the changed code, and how you established that."""
        store.record_check(Check(
            criterion_id=criterion_id or None, title=title, status=status, summary=summary, evidence=evidence,
            reached_through=reached_through,
        ))
        return "check recorded"

    def report_issue(severity: Severity, title: str, detail: str, evidence: list[str], caused_by_change: bool = True) -> str:
        """Record a defect, an omission or a suspicious behaviour you found, including ones
        outside the acceptance criteria. Any high or medium issue fails the run, so grade with care.
        Set `caused_by_change` to false when the code change under test cannot have caused it (its
        lines do not touch it, or it would be the same without the change): the issue is then
        reported without failing the run.
        `severity`: high = a core function or an acceptance criterion is broken; medium = a defect
        a user would see in the product (wrong or missing data, a broken control, an error shown);
        low = cosmetic, or noise from the test environment that the product or the change did not
        cause."""
        store.record_issue(Issue(
            severity=severity, title=title, detail=detail, evidence=evidence, caused_by_change=caused_by_change))
        return "issue recorded"

    def change_diff(path: str, part: int = 1) -> str:
        """Read the diff of one changed file of the code change under test. A long diff comes
        in parts; the first line says how many there are."""
        sections = [f.text for f in change_files if f.path == path]
        if not sections:
            names = sorted({f.path for f in change_files})
            more = f" and {len(names) - 50} more" if len(names) > 50 else ""
            return f"ERROR: no changed file {path!r}. Changed files: {names[:50]}{more}"
        text = store.redact("".join(sections))  # before paging, so no secret is split across two parts
        count = max(1, -(-len(text) // diff_part_chars))
        if not 1 <= part <= count:
            return f"ERROR: {path} has parts 1 to {count}"
        return f"[part {part} of {count}]\n" + text[(part - 1) * diff_part_chars:part * diff_part_chars]

    def finish(summary: str) -> str:
        """End the run when every acceptance criterion and every change area has a recorded check."""
        store.notes["agent_summary"] = summary
        return "finished"

    def product_notes(area: str) -> str:
        """Read the operating notes earlier runs saved for one product area."""
        return notes.read(area)

    def save_note(area: str, text: str) -> str:
        """Save one operating note for later runs: how to reach or operate something (a route,
        an element that worked, a query, which action produces which data). One or two
        sentences. Never save what the product should do, what is normal, or what to ignore."""
        return notes.save(area, store.redact(text))

    def note_feedback(area: str, note_id: str, worked: bool) -> str:
        """Say whether a note you followed worked. Notes that keep failing are dropped."""
        return notes.feedback(area, note_id, worked)

    def browser_do(goal: str, max_actions: int = 6) -> str:
        """Click through to a place in the UI with a fast decision model, for example "open the
        activity log" or "open the detail page for task TASK-101". Clicks only: fill inputs
        yourself. Returns the clicks made and the page reached; check the page before relying on it."""
        return drive(browser, decision, goal, max_actions=max(1, min(max_actions, 12)))

    extra = [StructuredTool.from_function(browser_do)] if decision else []
    if change_files:
        extra.append(StructuredTool.from_function(change_diff))
    note_tools = [StructuredTool.from_function(f) for f in (product_notes, save_note, note_feedback)] if notes else []
    tools = [
        StructuredTool.from_function(plan, name=PLAN),
        StructuredTool.from_function(shell),
        StructuredTool.from_function(browser_navigate),
        StructuredTool.from_function(browser_snapshot),
        StructuredTool.from_function(
            browser_click,
            description=(
                f"Click an element. {_TARGET_HELP} Set `capture_text` to the exact text of an expected transient "
                "message on the click that triggers it. Waits for the message in the same call and returns "
                "a screenshot evidence id if captured. Returns the page after the click."
            ),
        ),
        StructuredTool.from_function(browser_fill, description=f"Type a value into an input. {_TARGET_HELP}"),
        StructuredTool.from_function(browser_fill_fixture),
        StructuredTool.from_function(browser_press),
        StructuredTool.from_function(browser_wait_for_text),
        StructuredTool.from_function(browser_screenshot),
        StructuredTool.from_function(browser_network),
        StructuredTool.from_function(record_check),
        StructuredTool.from_function(report_issue),
        StructuredTool.from_function(finish, name=FINISH),
    ]
    return tools + extra + note_tools
