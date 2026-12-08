"""Render the final report from the manifest. Nothing here reads agent prose."""

from __future__ import annotations

# Wording for a run whose acceptance criteria still need author confirmation.
UNCONFIRMED_MEANING = "checks in this run passed; acceptance criteria pending confirmation"

_VERDICT = {
    "passed": "PASSED",
    "failed": "FAILED",
    "incomplete": "INCOMPLETE (some criteria or change areas were not verified)",
    "unconfirmed": f"UNCONFIRMED ({UNCONFIRMED_MEANING})",
    "error": "ERROR (the run itself broke; this says nothing about the change)",
}


_CAUSES = (
    ("Killed", "the process was killed, which usually means the container ran out of memory"),
    ("No space left on device", "Docker ran out of disk space"),
    ("Server disconnected", "the tool service in the container stopped answering; the container may have died or run out of resources"),
    ("Connection refused", "the tool service in the container was not reachable; the container may have died"),
)


def summarize_error(exc: Exception, stage: str) -> str:
    """One or two lines a person can act on: where the run broke, what was raised, and a
    likely cause when the output names one. The traceback stays in the manifest."""
    text = str(exc).strip()
    head = (text.splitlines()[0] if text else "").rstrip(":")
    if type(exc).__name__ != "SandboxError":  # sandbox errors already say what failed
        head = f"{type(exc).__name__}: {head}" if head else type(exc).__name__
    cause = next((why for mark, why in _CAUSES if any(line.strip().startswith(mark) or mark in head for line in text.splitlines())), "")
    return f"Failed while {stage}: {head}." + (f" Likely cause: {cause}." if cause else "")


def describe(verdict: str) -> str:
    """Explain the unconfirmed outcome when it appears in a one-line result."""
    return f"{verdict} ({UNCONFIRMED_MEANING})" if verdict == "unconfirmed" else verdict


def fails_run(issue: dict) -> bool:
    """Whether an issue of a manifest fails its run. Manifests written before issues were
    scoped to the change have no `fails_run`; there the severity decides."""
    return issue.get("fails_run", issue.get("severity") in ("high", "medium"))


def _origin(criterion: dict) -> str:
    if criterion.get("source") == "tests":
        return " *(read by the model from the author's tests)*"
    return " *(inferred)*" if criterion.get("inferred") else ""


def _line(text: object) -> str:
    """Text from a task or a model on one line, shown as text."""
    flat = " ".join(str(text).split()).replace("\\", "\\\\")  # first, so a backslash in the text cannot undo the rest
    return flat.replace("<", "&lt;").replace("[", "\\[").replace("#", "\\#").replace("*", "\\*")  # no HTML, links, images or headings


def _code(text: object) -> str:
    """Text shown letter for letter, as an assertion or a path must be."""
    return "`" + " ".join(str(text).split()).replace("`", "'") + "`"


def _cell(text: object) -> str:
    """The same as one table cell: it cannot end the cell or start a row either."""
    return _line(text).replace("|", "\\|")


def _evidence(ids: list[str], artifacts: dict[str, dict]) -> str:
    return ", ".join(f"[{i}]({artifacts[i]['file']})" for i in ids) or "none"


def render_markdown(manifest: dict) -> str:
    artifacts = {a["id"]: a for a in manifest["artifacts"]}
    task = manifest["task"]
    notes = manifest.get("notes", {})
    lines = [f"# Verification report: {task['title']}", "", f"**Verdict: {_VERDICT[manifest['verdict']]}**", ""]
    if manifest.get("error"):
        lines += ["## Run error", ""]
        if notes.get("error_summary"):
            lines += [str(notes["error_summary"]), ""]
        lines += ["<details><summary>Traceback</summary>", "", "```", str(manifest["error"]), "```", "", "</details>", ""]

    names = ("product", "image", "image_commit", "head", "patch", "model", "turns", "stop_reason")
    meta = [("stopped" if k == "stop_reason" else k, notes[k]) for k in names if notes.get(k)]
    if meta:
        lines += ["| | |", "|---|---|"] + [f"| {k} | `{v}` |" for k, v in meta] + [""]
    if notes.get("undeployed_paths"):
        lines += [
            "> **Changed paths no update rule covers, so the container does not run them:**",
            *[f"> - `{p}`" for p in notes["undeployed_paths"]],
            "",
        ]

    if manifest["criteria"]:
        lines += ["## Acceptance criteria", "", "| Id | Criterion | Status |", "|---|---|---|"]
        lines += [
            f"| {_cell(c['id'])} | {_cell(c['text'])}{_origin(c)} | {c['status']} |"
            for c in manifest["criteria"]
        ] + [""]
        based = [c for c in manifest["criteria"] if c.get("basis")]
        if based:
            lines += [f"- `{_line(c['id'])}` rests on {_code(c['basis'])}" for c in based] + [""]
        if any(c.get("source") == "tests" for c in manifest["criteria"]) and manifest["verdict"] != "passed":
            # A run recorded as passed under the earlier rule keeps its verdict and gets no contradiction.
            lines += ["> The criteria marked as read from the author's tests are the model's reading of those "
                      "tests, so this run cannot be reported as passed: at best it is unconfirmed.", ""]
        if any(c.get("inferred") for c in manifest["criteria"]):
            lines += [
                "> The change came without acceptance criteria. The criteria marked *inferred* were written "
                "by the model, so this run cannot be reported as passed: at best it is unconfirmed.",
                "",
            ]

    if notes.get("criteria_over_limit"):
        lines += ["Read from the author's tests and not checked in this run, over the limit of criteria:", ""]
        lines += [f"- {_line(text)}" for text in notes["criteria_over_limit"]] + [""]
    if notes.get("criteria_unsupported"):
        lines += [f"{notes['criteria_unsupported']} criteria the model wrote could not be tied to a line of a "
                  "changed test and were dropped.", ""]
    if notes.get("criteria_unread"):
        lines += ["Changed tests that could not be read for criteria: "
                  + ", ".join(_code(path) for path in notes["criteria_unread"]), ""]

    if manifest.get("change_areas"):
        lines += [
            "## Change coverage", "",
            "Behaviours the change can affect, derived from the diff by the model. One without a passed "
            "check keeps the run from being reported as passed.", "",
            "| Id | Change area | Expected | Status |", "|---|---|---|---|",
        ]
        lines += [
            f"| {_cell(a['id'])} | {_cell(a['text'])} | {_cell(a.get('expect', ''))} | {a['status']} |"
            for a in manifest["change_areas"]
        ] + [""]
    elif notes.get("change_files_read") and not manifest.get("change_gaps") and not manifest.get("error"):
        lines += ["> The model found no behaviour of the running product that this diff can affect, "
                  "so only the criteria were checked.", ""]
    if manifest.get("change_gaps"):
        lines += ["Part of the change was not examined, so this run cannot be reported as passed:", ""]
        lines += [f"- {_line(gap)}" for gap in manifest["change_gaps"]] + [""]
    if notes.get("change_ignored"):
        shown = [f"`{_line(p)}`" for p in notes["change_ignored"][:20]]
        more = len(notes["change_ignored"]) - len(shown)
        lines += ["Left out of the change the model read, because the profile says they change no behaviour: "
                  + ", ".join(shown) + (f" and {more} more" if more else ""), ""]

    lines += ["## Checks", ""]
    if not manifest["checks"]:
        lines += ["No checks were recorded.", ""]
    for check in manifest["checks"]:
        scope = f" ({check['criterion_id']})" if check.get("criterion_id") else ""
        lines += [
            f"### {check['status'].upper()}: {_line(check['title'])}{scope}",
            "",
            _line(check["summary"]),
            "",
            *([f"Reached through: {_line(check['reached_through'])}", ""] if check.get("reached_through") else []),
            f"Evidence: {_evidence(check['evidence'], artifacts)}",
            "",
        ]
        for artifact_id in check["evidence"]:
            artifact = artifacts[artifact_id]
            if artifact["kind"] == "screenshot" and artifact.get("inline_preview"):
                lines += [f"![Screenshot evidence {artifact_id}]({artifact['file']})", ""]

    lines += ["## Issues found", ""]
    failing = [i for i in manifest["issues"] if fails_run(i)]
    scoped = any(i.get("set_aside") for i in manifest["issues"])
    if failing:
        lines += [f"{len(failing)} medium or high severity issue(s){' caused by the change' if scoped else ''} "
                  "fail this run regardless of the criteria.", ""]
    if not manifest["issues"]:
        lines += ["None recorded.", ""]
    for issue in manifest["issues"]:
        lines += [
            f"### [{issue['severity']}{', not caused by the change' if issue.get('set_aside') else ''}] {_line(issue['title'])}",
            "",
            _line(issue["detail"]),
            "",
            f"Evidence: {_evidence(issue['evidence'], artifacts)}",
            "",
        ]

    lines += ["## Artifacts", "", "| Id | Kind | Note | File |", "|---|---|---|---|"]
    lines += [f"| {a['id']} | {a['kind']} | {_cell(a['note'])} | [{a['file']}]({a['file']}) |" for a in manifest["artifacts"]]
    lines += ["", "Full tool timeline: `timeline.jsonl`", ""]
    return "\n".join(lines)
