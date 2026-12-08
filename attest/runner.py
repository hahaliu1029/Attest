"""One run: container up, bring it to the commit under test, verify, report, container down."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import subprocess
import traceback
from pathlib import Path

from attest.agent import (
    DEFAULT_MAX_MINUTES, DEFAULT_MAX_STEPS, MAX_DIFF_CHARS, SYSTEM_PROMPT, ModelConfig, PiProcess, build_user_prompt, criteria_from_tests, infer_change_areas,
    infer_criteria, run_agent,
)
from attest.browser import Browser
from attest.change import select, split_diff
from attest.decision import DecisionModel
from attest.evidence import EvidenceStore
from attest.notes import NotesStore
from attest.profile import ProductProfile, VerificationTask
from attest.report import render_markdown, summarize_error
from attest.sandbox import Sandbox, SandboxError
from attest.tools import build_tools, fixture_credentials
from attest.web import LIVE_FILE

PATCH_DIR = "/tmp"
PATCH_NAME = "attest.patch"
BEFORE_DIR = "/tmp/attest-before"  # in the container: the files a change touches, as they were before it
BEFORE_LIST = "attest-changed-paths"
INTENT_CHARS = 8_000  # of documents that state the author's intent, added to the description


def _git(repo: str, *args: str) -> bytes:
    """Read-only git queries against the local checkout."""
    done = subprocess.run(["git", "-C", repo, *args], capture_output=True, check=False)
    if done.returncode != 0:
        raise SandboxError(f"git {' '.join(args)} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def patch_paths(patch: str) -> list[str]:
    """Paths a git-format patch touches, in order; a rename counts as both names."""
    paths: list[str] = []
    for file in split_diff(patch):
        for path in (file.old_path, file.path):
            if path not in paths:
                paths.append(path)
    return paths


def start_pi(config: ModelConfig, work_dir: Path):
    """How `run` starts pi; tests replace this."""
    return lambda url, token, emit: PiProcess(config, work_dir, SYSTEM_PROMPT, url, token, emit)


def _change(sandbox: Sandbox, task: VerificationTask, store: EvidenceStore) -> tuple[list[str], bytes, str]:
    """The change under test as (changed paths, patch bytes, diff text for the agent)."""
    if task.patch:
        data = Path(task.patch).read_bytes()
        text = data.decode(errors="replace")
        store.notes["patch"] = Path(task.patch).name
        return patch_paths(text), data, text
    base = sandbox.image_commit
    if not base:
        raise SandboxError("the base image has no attest.source.commit label, so the change cannot be computed")
    span = f"{base}..{task.head}"
    store.notes["head"] = task.head
    changed = _git(task.repo, "diff", "--name-only", span).decode().split()
    if not changed:
        return [], b"", ""
    return changed, _git(task.repo, "diff", "--binary", span), _git(task.repo, "diff", span).decode(errors="replace")


def _keep_before(sandbox: Sandbox, profile: ProductProfile, changed: list[str], diff: str, store: EvidenceStore) -> None:
    """Copy the files the change touches to BEFORE_DIR before the patch lands, so the agent
    can tell what the change did from what was already there. A failure here costs the agent
    that comparison and nothing else."""
    names = [name for file in split_diff(diff) for name in (file.old_path, file.path)] if "diff --git " in diff else changed

    def plain(path: str) -> bool:  # inside the source tree, and one line of the list
        return bool(path) and not path.startswith("/") and ".." not in path.split("/") and "\n" not in path

    paths = [p for p in dict.fromkeys(names) if plain(p)]
    try:
        sandbox.put_file(PATCH_DIR, BEFORE_LIST, ("\n".join(paths) + "\n").encode())
        copied = sandbox.client.exec(
            f'rm -rf {BEFORE_DIR} && mkdir -p {BEFORE_DIR} && failed=0 && while IFS= read -r p; do '
            f'if [ -f "./$p" ] && [ ! -L "./$p" ]; then '  # a new file has no earlier version; a link is not followed
            f'mkdir -p -- "{BEFORE_DIR}/$(dirname -- "./$p")" && cp -p -- "./$p" "{BEFORE_DIR}/$p" || failed=1; fi; '
            f'done < {PATCH_DIR}/{BEFORE_LIST}; exit $failed',
            cwd=profile.update.source_dir, timeout=300,
        )
        failure = "" if copied.ok else copied.output[-500:]
    except Exception as exc:  # the change must still be applied and verified
        failure = f"{type(exc).__name__}: {exc}"
    if failure:
        store.log("stage", note=f"could not keep the pre-change files: {failure}")
    else:
        store.notes["before_dir"] = BEFORE_DIR


def apply_update(sandbox: Sandbox, profile: ProductProfile, task: VerificationTask, store: EvidenceStore) -> str:
    """Apply the change onto the image's source tree, then run the update rules whose
    paths changed. Returns the diff text for the agent."""
    changed, patch, diff = _change(sandbox, task, store)
    store.notes["changed_files"] = len(changed)
    if not changed:
        return ""

    _keep_before(sandbox, profile, changed, diff, store)
    sandbox.put_file(PATCH_DIR, PATCH_NAME, patch)
    applied = sandbox.client.exec(
        f"git apply --whitespace=nowarn {PATCH_DIR}/{PATCH_NAME}", cwd=profile.update.source_dir, timeout=300
    )
    if not applied.ok:
        raise SandboxError(f"could not apply the change onto the image source:\n{applied.output[-3000:]}")

    plan = profile.update_plan(changed)
    store.notes["update_rules"] = [rule.name for rule in plan]
    store.notes["undeployed_paths"] = profile.unmatched_paths(changed)
    steps = [(rule.name, rule.run, rule.timeout_seconds) for rule in plan]
    if profile.update.after:
        steps.append(("after", profile.update.after, 900))
    for name, command, timeout in steps:
        store.log("update", rule=name, command=command)
        result = sandbox.client.exec(command, cwd=profile.update.source_dir, timeout=timeout)
        if not result.ok:
            raise SandboxError(f"update step {name!r} failed:\n{result.output[-3000:]}")
    return diff


def run(
    profile: ProductProfile,
    task: VerificationTask,
    model: ModelConfig,
    run_dir: Path,
    run_id: str,
    max_steps: int = DEFAULT_MAX_STEPS,
    max_minutes: int = DEFAULT_MAX_MINUTES,
    keep_container: bool = False,
    state_dir: Path | None = None,
) -> dict:
    """`state_dir` holds what carries across runs (operating notes); None keeps the run
    from reading or writing any."""
    store = EvidenceStore(run_dir, task)
    if model.api_key != "none":
        store.protect_secret(model.api_key)
    store.notes.update(product=profile.name, image=profile.container.image, model=model.model, kind=task.kind)
    work_dir = (run_dir / ".pi").resolve()  # pi starts with a different working directory
    sandbox: Sandbox | None = None
    browser: Browser | None = None
    live = {"pid": os.getpid(), "started": time.time(), "title": task.title, "product": profile.name, "vnc_port": None}
    store.notes["started"] = live["started"]
    live_file = run_dir / LIVE_FILE
    live_file.write_text(json.dumps(live), encoding="utf-8")
    stage = "starting the container"
    try:
        sandbox = Sandbox.start(profile, run_id)
        port = getattr(sandbox, "vnc_port", None)
        live["vnc_port"] = port if isinstance(port, int) else None
        live_file.write_text(json.dumps(live), encoding="utf-8")
        store.notes["image_commit"] = sandbox.image_commit
        store.log("stage", note="container started")
        stage = "applying the change"
        diff = apply_update(sandbox, profile, task, store) if task.has_change else ""
        stage = "waiting for the product to become healthy"
        sandbox.wait_healthy(profile.health)
        store.log("stage", note="product healthy")
        stage = "starting the agent"
        browser = Browser(sandbox.cdp_url, store)
        browser.start()
        credentials = fixture_credentials(sandbox.client, store)
        logged_in = False
        if profile.login and len(credentials) == 2:
            failure = browser.login(profile.login, credentials["username"], credentials["password"])
            logged_in = not failure
            store.log("stage", note="logged in" if logged_in else f"scripted login failed, left to the agent: {failure}")
        areas = {a.name: a.summary for a in profile.areas}
        notes = NotesStore(state_dir, profile.name, areas, run_id) if state_dir else None
        decision = DecisionModel.from_env()
        store.notes["decision_model"] = decision.model if decision else None
        change = select(profile, diff)
        store.notes.update(change_ignored=change.ignored, change_files_read=len(change.files))
        store.set_intent(change.intent_text(INTENT_CHARS))
        task = store.task  # what the author announced now includes the documents changed with the code
        inline = len(change.text) <= MAX_DIFF_CHARS  # a longer change is listed by file and read on demand
        tools = build_tools(sandbox.client, browser, store, notes=notes, credentials=credentials, decision=decision,
                            change_files=None if inline else change.files)
        stage = "reading the change"
        change_areas, gaps = infer_change_areas(model, task, change.files, work_dir)
        if not task.criteria:
            # First what the author's own tests assert; failing that, what the model infers from the
            # change as filtered above, where the areas stand for a diff too long to show.
            criteria = []
            if change.tests:
                read = criteria_from_tests(model, task, change.tests, work_dir)
                criteria = read.criteria
                store.notes.update(criteria_over_limit=read.over_limit, criteria_unsupported=read.unsupported,
                                   criteria_unread=read.unread)
            store.set_inferred_criteria(criteria or infer_criteria(
                model, task, change.text if inline else "", work_dir, areas=change_areas, files=None if inline else change.files))
        store.set_change_areas(change_areas, gaps)
        stage = "running the agent"
        prompt = build_user_prompt(
            profile, store.task, change.text if inline else "", notes=notes.start_text() if notes else "",
            logged_in=logged_in, areas=store.areas, files=None if inline else change.files,
            before_dir=str(store.notes.get("before_dir") or ""))
        run_agent(start_pi(model, work_dir), tools, prompt, store, max_steps=max_steps, max_minutes=max_minutes)
    except Exception as exc:
        store.error = traceback.format_exc()
        store.notes["error_summary"] = summarize_error(exc, stage)
    finally:
        if browser:
            try:
                browser.stop()
            except Exception:
                pass
        if sandbox:
            if keep_container:
                store.notes["kept_container"] = sandbox.container.name
            else:
                try:
                    sandbox.destroy()
                except Exception:
                    cleanup_error = f"Could not remove sandbox container {sandbox.container.name}:\n{traceback.format_exc()}"
                    store.error = f"{store.error}\n{cleanup_error}" if store.error else cleanup_error
    stderr = work_dir / "pi-stderr.log"
    if store.error and stderr.exists() and stderr.stat().st_size:
        shutil.copy(stderr, run_dir / "pi-stderr.log")  # kept only when the run broke
    shutil.rmtree(work_dir, ignore_errors=True)
    manifest = store.close()
    live_file.unlink(missing_ok=True)
    (run_dir / "report.md").write_text(render_markdown(manifest), encoding="utf-8")
    return manifest
