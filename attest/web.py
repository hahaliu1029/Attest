"""Local web UI: the ledger of runs, each run's report, and a live view of a run in progress.

Read-only over the runs directory. Everything that comes from a run (model text, page
content, product data) is untrusted and is HTML-escaped; artifacts are never served as HTML.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from functools import partial
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from attest.i18n import CHINESE, DEFAULT_LANGUAGE, ENGLISH, severity_label, status_label, stop_reason_label
from attest.report import UNCONFIRMED_MEANING, fails_run

STATIC = Path(__file__).parent / "static"
LIVE_FILE = "live.json"
CONTENT_TYPES = {
    ".png": "image/png",
    ".json": "text/plain; charset=utf-8",
    ".jsonl": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
}
STATUS_ORDER = ("running", "failed", "error", "incomplete", "interrupted", "unconfirmed", "passed")
Response = tuple[int, str, bytes]

_ZH = {
    "Language": "语言",
    "Runs": "运行记录",
    "runs": "次运行",
    "Run": "运行",
    "No runs yet": "暂无运行记录",
    "{n} issue": "{n} 个问题",
    "{n} issues": "{n} 个问题",
    "no issues": "无问题",
    "steps": "步",
    "{n} events": "{n} 条事件",
    "patch {value}": "补丁 {value}",
    "commit {value}": "提交 {value}",
    "base image": "基础镜像",
    "running {tools}": "正在调用 {tools}",
    "recording checks": "正在记录检查结果",
    "starting the agent": "正在启动智能体",
    "waiting for the product": "正在等待产品就绪",
    "updating the product": "正在更新产品",
    "preparing verification": "正在准备验证",
    "analyzing the change and criteria": "正在分析变更与验收标准",
    "model thinking": "模型正在处理",
    "starting container": "正在启动容器",
    "container started": "容器已启动",
    "product healthy": "产品已就绪",
    "logged in": "已登录",
    "waiting for the browser preview": "正在等待浏览器画面",
    "view only": "仅查看",
    "issue": "问题",
    "stage": "运行阶段",
    "update": "更新",
    "plan": "计划",
    "model attempt": "模型调用尝试",
    "intent": "变更意图",
    "inferred criteria": "推断验收标准",
    "change areas": "变更范围",
    "Reached through": "验证路径",
    "Run error": "运行错误",
    "Traceback": "错误堆栈",
    "Changed, not deployed": "未部署的变更",
    "Issues": "问题",
    "not caused by the change": "与本次改动无关",
    "Criteria": "验收标准",
    "Change coverage": "变更覆盖",
    "from tests": "来自测试",
    "inferred": "模型推断",
    "Expected": "预期",
    "From the test": "测试依据",
    "Change not examined": "未检查的变更",
    "Criteria not checked": "未检查的验收标准",
    "{n} criteria could not be tied to a line of a changed test and were dropped": "{n} 条标准缺少变更测试的对应行，已排除",
    "could not be read": "读取失败",
    "Other checks": "其他检查",
    "Trace": "运行轨迹",
    "Product": "产品",
    "Change": "变更",
    "Image": "镜像",
    "Image commit": "镜像提交",
    "Model": "模型",
    "Started": "开始时间",
    "Duration": "耗时",
    "Steps": "步数",
    "Tool errors": "工具错误",
    "Stopped": "停止原因",
    "Artifacts": "证据文件",
    "Markdown report": "Markdown 报告",
    "shell": "命令输出",
    "network": "网络请求",
    "{passed} of {total} criteria": "{passed}/{total} 条验收标准通过",
    "{passed} of {total} change areas": "{passed}/{total} 项变更检查通过",
    UNCONFIRMED_MEANING: "本轮检查已通过，验收标准待确认",
}


def _t(english: str, language: str, **values: object) -> str:
    word = _ZH.get(english, english) if language == CHINESE else english
    return word.format(**values) if values else word


def _localized_path(path: str, language: str) -> str:
    return f"{path}?lang={language}"


# -- reading runs -------------------------------------------------------------------
@dataclass
class RunInfo:
    rel: str  # path of the run directory relative to the runs root
    status: str  # passed | failed | incomplete | error | running | interrupted
    title: str
    product: str
    started: float
    vnc_port: int | None = None
    criteria: list[str] = field(default_factory=list)  # one status per criterion, in order
    issues: int = 0  # issues that fail the run
    steps: int = 0
    seconds: int = 0
    change: str = ""

    @property
    def url(self) -> str:
        return "/run/" + quote(self.rel)

    @property
    def suite(self) -> str:
        """Top-level folder: one batch of runs."""
        return self.rel.split("/", 1)[0] if "/" in self.rel else ""

    @property
    def case(self) -> str:
        """Folders between the suite and the run folder, e.g. `drills/bug-delete-noop`."""
        return "/".join(self.rel.split("/")[1:-1])


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _alive(pid: object) -> bool:
    try:
        os.kill(int(pid), 0)  # signal 0 only checks that the process exists
        return True
    except (OSError, TypeError, ValueError):
        return False


def read_events(run_dir: Path) -> list[dict]:
    try:
        lines = (run_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line still being written
    return events


def _change(notes: dict, language: str) -> str:
    if notes.get("patch"):
        return _t("patch {value}", language, value=notes["patch"])
    if notes.get("head"):
        return _t("commit {value}", language, value=str(notes["head"])[:10])
    return _t("base image", language)


def run_info(
    root: Path, run_dir: Path, events: list[dict] | None = None, *,
    manifest: dict | None = None, language: str = DEFAULT_LANGUAGE,
) -> RunInfo:
    if manifest is None:
        manifest = _read_json(run_dir / "manifest.json")
    live = _read_json(run_dir / LIVE_FILE)
    events = read_events(run_dir) if events is None else events
    rel = str(run_dir.relative_to(root))
    times = [e["t"] for e in events if isinstance(e.get("t"), (int, float))]
    started = live.get("started") or (times[0] if times else run_dir.stat().st_mtime)
    steps = sum(1 for e in events if e.get("event") == "model")
    if manifest:
        task, notes = manifest.get("task", {}), manifest.get("notes", {})
        started = notes.get("started") or started
        return RunInfo(
            rel, manifest.get("verdict", "error"), task.get("title", ""), str(notes.get("product", "")), started,
            criteria=[c.get("status", "not_verified") for c in manifest.get("criteria", [])],
            issues=sum(1 for i in manifest.get("issues", []) if fails_run(i)),
            steps=steps, seconds=int(times[-1] - started) if times else 0, change=_change(notes, language),
        )
    running = bool(live) and _alive(live.get("pid"))
    return RunInfo(
        rel, "running" if running else "interrupted", live.get("title", ""), live.get("product", ""), started,
        vnc_port=live.get("vnc_port") if running else None, steps=steps,
        seconds=int((time.time() if running else (times[-1] if times else started)) - started),
    )


def find_runs(root: Path, language: str = DEFAULT_LANGUAGE) -> list[RunInfo]:
    dirs = {p.parent for pattern in ("manifest.json", LIVE_FILE) for p in root.rglob(pattern)}
    runs = [run_info(root, path, language=language) for path in dirs]
    return sorted(runs, key=lambda r: r.started, reverse=True)


def resolve(root: Path, rel: str) -> Path | None:
    """A path under the runs root, or None when `rel` tries to leave it."""
    target = (root / rel).resolve()
    return target if target == root.resolve() or root.resolve() in target.parents else None


# -- small pieces -------------------------------------------------------------------
def _page(
    title: str, body: str, script: str = "", crumb: str = "", *, language: str, current: str = "/",
) -> bytes:
    choices = []
    for code, name in ((CHINESE, "中文"), (ENGLISH, "English")):
        active = " aria-current='page'" if code == language else ""
        choices.append(f"<a href='{_localized_path(current, code)}' lang='{code}' hreflang='{code}'{active}>{name}</a>")
    breadcrumbs = f"<nav class='crumb' aria-label='{_t('Runs', language)}'>{crumb}</nav>" if crumb else ""
    return (
        f"<!doctype html><html lang='{language}'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title><link rel='stylesheet' href='/static/app.css'></head>"
        f"<body><header class='top'><a class='mark' href='{_localized_path('/', language)}'><i></i>Attest</a>"
        f"{breadcrumbs}<nav class='locale' aria-label='{_t('Language', language)}'>{''.join(choices)}</nav>"
        f"</header><main>{body}</main>{script}</body></html>"
    ).encode("utf-8")


def _status(status: str, language: str) -> str:
    return f"<span class='st {escape(status)}'>{escape(status_label(status, language, spaced=True))}</span>"


def _duration(seconds: int, language: str) -> str:
    seconds = max(0, int(seconds))
    if language == CHINESE:
        return f"{seconds // 60} 分 {seconds % 60:02d} 秒" if seconds >= 60 else f"{seconds} 秒"
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _when(ts: float, language: str) -> str:
    when = time.localtime(ts)
    pattern = "%m月%d日 %H:%M" if language == CHINESE else "%b %d, %H:%M"
    return time.strftime(pattern, when)


def _issue_count(count: int, language: str) -> str:
    return _t("{n} issue" if count == 1 else "{n} issues", language, n=count)


def _strip(statuses: list[str]) -> str:
    return "<span class='strip'>" + "".join(f"<i class='{escape(s)}'></i>" for s in statuses) + "</span>" if statuses else ""


# -- ledger -------------------------------------------------------------------------
def _row(run: RunInfo, language: str) -> str:
    passed = sum(1 for s in run.criteria if s == "passed")
    criteria = f"{_strip(run.criteria)}<span class='num'>{passed}/{len(run.criteria)}</span>" if run.criteria else ""
    issues = f"<span class='num bad'>{_issue_count(run.issues, language)}</span>" if run.issues else ""
    return (
        f"<a class='row {escape(run.status)}' data-status='{escape(run.status)}' href='{_localized_path(run.url, language)}'>"
        f"{_status(run.status, language)}"
        f"<span class='what'><b>{escape(run.title or run.rel)}</b><small>{escape(' · '.join(filter(None, [run.case, run.change])))}</small></span>"
        f"<span class='crit'>{criteria}{issues}</span>"
        f"<span class='num'>{run.steps} {_t('steps', language)}</span><span class='num'>{_duration(run.seconds, language)}</span>"
        f"<time>{_when(run.started, language)}</time></a>"
    )


def index_parts(runs: list[RunInfo], language: str) -> tuple[str, str]:
    """The tally and the ledger as HTML; the page polls for both and swaps them in place."""
    if not runs:
        return "", f"<p class='empty'>{_t('No runs yet', language)}</p>"
    counts = {s: sum(1 for r in runs if r.status == s) for s in STATUS_ORDER}
    tally = f"<span class='total'><b>{len(runs)}</b>{_t('runs', language)}</span>" + "".join(
        f"<button class='st {s}' data-filter='{s}' aria-pressed='false'><b>{n}</b>{status_label(s, language)}</button>"
        for s, n in counts.items() if n
    )
    groups: dict[str, list[RunInfo]] = {}
    for run in runs:
        groups.setdefault(run.suite, []).append(run)
    ledger = "".join(
        f"<section class='suite'><h2>{escape(suite) or _t('Runs', language)}</h2>{''.join(_row(r, language) for r in members)}</section>"
        for suite, members in groups.items()
    )
    return tally, ledger


INDEX_SCRIPT = (
    "const tally = document.getElementById('tally'), ledger = document.getElementById('ledger'); let active = null;\n"
    "function apply() {\n"
    "  tally.querySelectorAll('[data-filter]').forEach(x => { const on = x.dataset.filter === active;\n"
    "    x.classList.toggle('on', on); x.setAttribute('aria-pressed', String(on)); });\n"
    "  ledger.querySelectorAll('.row').forEach(r => r.hidden = !!active && r.dataset.status !== active);\n"
    "  ledger.querySelectorAll('.suite').forEach(s => s.hidden = !s.querySelector('.row:not([hidden])')); }\n"
    "tally.addEventListener('click', e => { const b = e.target.closest('[data-filter]'); if (!b) return;\n"
    "  active = active === b.dataset.filter ? null : b.dataset.filter; apply(); });\n"
    # Poll always, so a run that starts after the page was opened shows up by itself.
    # Never swap rows under a pressed pointer (the click would be lost); keep keyboard focus across a swap.
    "let pressed = false; addEventListener('pointerdown', () => pressed = true); addEventListener('pointerup', () => pressed = false);\n"
    "setInterval(async () => { if (pressed) return; try { const r = await (await fetch(api)).json();\n"
    "  if (r.tally !== tally.dataset.html) { tally.innerHTML = r.tally; tally.dataset.html = r.tally; }\n"
    "  if (r.ledger !== ledger.dataset.html) { const focus = document.activeElement?.getAttribute('href');\n"
    "    ledger.innerHTML = r.ledger; ledger.dataset.html = r.ledger;\n"
    "    if (focus) ledger.querySelector(`a[href=\"${CSS.escape(focus)}\"]`)?.focus(); }\n"
    "  apply(); } catch (e) {} }, 3000);</script>"
)


def render_index(runs: list[RunInfo], language: str) -> bytes:
    tally, ledger = index_parts(runs, language)
    script = f"<script>const api = '{_localized_path('/api/runs', language)}';\n" + INDEX_SCRIPT
    body = f"<div class='tally' id='tally'>{tally}</div><div id='ledger'>{ledger}</div>"
    return _page("Attest", body, script, language=language)


# -- trace --------------------------------------------------------------------------
def _brief(args: dict) -> str:
    for key in ("command", "url", "target", "text", "title", "note", "url_contains", "summary", "key"):
        if args.get(key):
            return str(args[key])
    return json.dumps(args, ensure_ascii=False) if args else ""


def render_event(event: dict, start: float, language: str = DEFAULT_LANGUAGE) -> str:
    kind = event.get("event", "")
    offset = max(0, int(event.get("t", start) - start))
    stamp = f"<time>{offset // 60:02d}:{offset % 60:02d}</time>"
    if kind == "tool":
        args = event.get("args") or {}
        result = str(event.get("result", ""))
        failed = " failed" if result.startswith("ERROR") else ""
        return (
            f"<details class='ev tool{failed}'><summary>{stamp}<b>{escape(str(event.get('name')))}</b>"
            f"<span>{escape(_brief(args)[:200])}</span></summary>"
            f"<pre>{escape(json.dumps(args, ensure_ascii=False, indent=1))}\n\n{escape(result)}</pre></details>"
        )
    if kind == "model":
        text = str(event.get("text", "")).strip()
        if text.startswith(("[{", "[]")):  # older runs logged the raw content blocks; nothing readable in them
            return ""
        return f"<div class='ev note'>{stamp}<span>{escape(text[:600])}</span></div>" if text else ""
    if kind == "check":
        return f"<div class='ev mark'>{stamp}{_status(str(event.get('status')), language)}<span>{escape(str(event.get('title')))}</span></div>"
    if kind == "issue":
        severity = severity_label(str(event.get("severity", "")), language)
        return (
            f"<div class='ev mark'>{stamp}<span class='st failed'>{_t('issue', language)} · {escape(severity)}</span>"
            f"<span>{escape(str(event.get('title')))}</span></div>"
        )
    detail = {k: v for k, v in event.items() if k not in ("t", "event")}
    label = _t(kind.replace("_", " "), language)
    message = _brief(detail)[:300]
    if kind == "stage":
        message = _t(message, language)
    return f"<div class='ev sys'>{stamp}<b>{escape(label)}</b><span>{escape(message)}</span></div>"


_ACTIVITY = {
    "update": "updating the product",
    "intent": "analyzing the change and criteria",
    "inferred_criteria": "analyzing the change and criteria",
    "change_areas": "starting the agent",
    "plan": "model thinking",
    "model": "model thinking",
    "model_attempt": "model thinking",
    "tool": "model thinking",
    "check": "model thinking",
    "issue": "model thinking",
}


def activity(events: list[dict], language: str = DEFAULT_LANGUAGE) -> dict:
    """What the run is doing right now, for the live status line."""
    last = next((event for event in reversed(events)
                 if event.get("event") == "stage" or str(event.get("event")) in _ACTIVITY), {})
    kind = last.get("event")
    note = str(last.get("note", ""))
    calls = last.get("tool_calls") or []
    if kind == "model" and calls:
        label = _t("running {tools}", language, tools=", ".join(str(c) for c in calls))
    elif kind == "stage" and note.endswith("wrapping up"):
        label = _t("recording checks", language)
    elif kind == "stage":
        ready = note in ("product healthy", "logged in") or note.startswith("scripted login failed")
        label = _t("preparing verification" if ready else "waiting for the product", language)
    else:
        label = _t(_ACTIVITY.get(kind, "starting container"), language)
    return {"label": label, "since": last.get("t")}


def _trace(events: list[dict], start: float, language: str) -> str:
    return "".join(render_event(e, start, language) for e in events)


# -- report -------------------------------------------------------------------------
def _exhibits(ids: list[str], artifacts: dict[str, dict], base: str, language: str) -> str:
    shots, files = [], []
    for artifact_id in ids:
        artifact = artifacts.get(artifact_id)
        if not artifact:
            continue
        href = f"{base}/{quote(artifact['file'])}"
        note = escape(artifact.get("note", ""))
        if artifact["file"].endswith(".png"):
            shots.append(
                f"<a class='shot' href='{href}' data-zoom title='{note}'><img loading='lazy' src='{href}' alt='{note}'>"
                f"<span>{escape(artifact_id)}</span></a>"
            )
        else:
            kind = _t(artifact.get("kind", ""), language)
            files.append(f"<a href='{href}' target='_blank' title='{note}'>{escape(artifact_id)}<small>{escape(kind)}</small></a>")
    out = f"<div class='shots'>{''.join(shots)}</div>" if shots else ""
    return out + (f"<div class='files'>{''.join(files)}</div>" if files else "")


def _check(check: dict, artifacts: dict[str, dict], base: str, language: str, head: bool = True) -> str:
    """One check. Under a criterion with a single check the head would repeat the criterion."""
    top = f"<p class='head'>{_status(check.get('status', ''), language)}<b>{escape(check.get('title', ''))}</b></p>" if head else ""
    reached = f"<p>{_t('Reached through', language)}: {escape(str(check['reached_through']))}</p>" if check.get("reached_through") else ""
    return (
        f"<div class='check'>{top}<p>{escape(check.get('summary', ''))}</p>{reached}"
        f"{_exhibits(check.get('evidence', []), artifacts, base, language)}</div>"
    )


def _facts(pairs: list[tuple[str, object]]) -> str:
    return "<dl class='facts'>" + "".join(
        f"<dt>{escape(label)}</dt><dd>{escape(str(value))}</dd>" for label, value in pairs if value not in (None, "", [])
    ) + "</dl>"


def _crumb(info: RunInfo, language: str) -> str:
    where = "/".join(filter(None, [info.suite, info.case]))
    ledger = f"<a href='{_localized_path('/', language)}'>{_t('Runs', language)}</a>"
    return f"{ledger}<span>{escape(where)}</span>" if where else ledger


def _verdict_block(info: RunInfo, line: str, language: str, live: bool = False) -> str:
    return (
        f"<section class='verdict {escape(info.status)}'><div class='word'>{'<i class=pulse></i>' if live else ''}"
        f"{escape(status_label(info.status, language, spaced=True))}</div>"
        f"<h1>{escape(info.title or info.rel)}</h1><p class='line'>{line}</p></section>"
    )


LIGHTBOX = (
    "<dialog id='zoom'><img alt=''></dialog><script>const zoom = document.getElementById('zoom');\n"
    "document.addEventListener('click', e => { const a = e.target.closest('[data-zoom]');\n"
    "  if (a) { e.preventDefault(); zoom.firstChild.src = a.href; zoom.showModal(); }\n"
    "  else if (e.target === zoom || e.target.parentNode === zoom) zoom.close(); });</script>"
)


def render_report(info: RunInfo, manifest: dict, events: list[dict], language: str) -> bytes:
    text = partial(_t, language=language)
    base = "/files/" + quote(info.rel)
    artifacts = {a["id"]: a for a in manifest.get("artifacts", [])}
    notes, task = manifest.get("notes", {}), manifest.get("task", {})
    criteria, checks, issues = manifest.get("criteria", []), manifest.get("checks", []), manifest.get("issues", [])
    areas = manifest.get("change_areas", [])
    passed = sum(1 for c in criteria if c.get("status") == "passed")
    areas_passed = sum(1 for area in areas if area.get("status") == "passed")
    tool_errors = sum(1 for e in events if e.get("event") == "tool" and str(e.get("result", "")).startswith("ERROR"))
    line = " · ".join(filter(None, [
        text(UNCONFIRMED_MEANING) if manifest.get("verdict") == "unconfirmed" else "",
        text("{passed} of {total} criteria", passed=passed, total=len(criteria)) if criteria else "",
        text("{passed} of {total} change areas", passed=areas_passed, total=len(areas)) if areas else "",
        _issue_count(len(issues), language) if issues else text("no issues"),
        f"{info.steps} {text('steps')}", _duration(info.seconds, language),
    ]))
    main = []
    if manifest.get("error"):
        summary = f"<p>{escape(str(notes['error_summary']))}</p>" if notes.get("error_summary") else ""
        main.append(
            f"<section><h2>{text('Run error')}</h2>{summary}<details{'' if summary else ' open'}><summary>{text('Traceback')}</summary>"
            f"<pre class='error'>{escape(str(manifest['error']))}</pre></details></section>")
    if notes.get("undeployed_paths"):
        paths = "".join(f"<li>{escape(p)}</li>" for p in notes["undeployed_paths"])
        main.append(f"<section class='gap'><h2>{text('Changed, not deployed')}</h2><ul>{paths}</ul></section>")
    if issues:
        cause = f"<em>{text('not caused by the change')}</em>"
        main.append(f"<section><h2>{text('Issues')}</h2>" + "".join(
            f"<article class='item {'failed' if fails_run(i) else 'low'}'>"
            f"<p class='head'><span class='st {'failed' if fails_run(i) else 'low'}'>{escape(severity_label(i.get('severity', ''), language))}</span>"
            f"<b>{escape(i.get('title', ''))}</b>{cause if i.get('set_aside') else ''}</p>"
            f"<p>{escape(i.get('detail', ''))}</p>"
            f"{_exhibits(i.get('evidence', []), artifacts, base, language)}</article>" for i in issues) + "</section>")
    for heading, targets in (("Criteria", criteria), ("Change coverage", areas)):
        blocks = []
        for criterion in targets:
            own = [c for c in checks if c.get("criterion_id") == criterion.get("id")]
            inferred = ""
            if criterion.get("source") == "tests":
                inferred = f"<em>{text('from tests')}</em>"
            elif criterion.get("inferred"):
                inferred = f"<em>{text('inferred')}</em>"
            blocks.append(
                f"<article class='item {escape(criterion.get('status', ''))}'><p class='head'>{_status(criterion.get('status', ''), language)}"
                f"<b>{escape(criterion.get('text', ''))}</b>{inferred}</p>"
                + (f"<p>{text('Expected')}: {escape(str(criterion['expect']))}</p>" if criterion.get("expect") else "")
                + (f"<p>{text('From the test')}: {escape(str(criterion['basis']))}</p>" if criterion.get("basis") else "") +
                f"{''.join(_check(c, artifacts, base, language, head=len(own) > 1) for c in own)}</article>"
            )
        if blocks:
            main.append(f"<section><h2>{text(heading)}</h2>{''.join(blocks)}</section>")
    if manifest.get("change_gaps"):
        gaps = "".join(f"<li>{escape(str(g))}</li>" for g in manifest["change_gaps"])
        main.append(f"<section class='gap'><h2>{text('Change not examined')}</h2><ul>{gaps}</ul></section>")
    left = [f"<li>{escape(str(t))}</li>" for t in notes.get("criteria_over_limit") or []]
    if notes.get("criteria_unsupported"):
        unsupported = text("{n} criteria could not be tied to a line of a changed test and were dropped", n=int(notes["criteria_unsupported"]))
        left.append(f"<li>{unsupported}</li>")
    left += [f"<li>{text('could not be read')}: {escape(str(p))}</li>" for p in notes.get("criteria_unread") or []]
    if left:
        main.append(f"<section class='gap'><h2>{text('Criteria not checked')}</h2><ul>{''.join(left)}</ul></section>")
    known = {c.get("id") for c in criteria + areas}
    loose = [c for c in checks if c.get("criterion_id") not in known]
    if loose:
        main.append(f"<section><h2>{text('Other checks')}</h2>" + "".join(
            f"<article class='item {escape(c.get('status', ''))}'>{_check(c, artifacts, base, language)}</article>" for c in loose) + "</section>")
    if events:
        main.append(
            f"<section><details class='trace'><summary><h2>{text('Trace')}</h2>"
            f"<span>{text('{n} events', n=len(events))}</span></summary>{_trace(events, info.started, language)}</details></section>"
        )
    facts = [
        ("Product", notes.get("product")), ("Change", info.change), ("Image", notes.get("image")),
        ("Image commit", str(notes.get("image_commit") or "")[:12]), ("Model", notes.get("model")),
        ("Started", _when(info.started, language)), ("Duration", _duration(info.seconds, language)), ("Steps", info.steps),
        ("Tool errors", tool_errors or None), ("Stopped", stop_reason_label(notes.get("stop_reason") or "", language)),
        ("Artifacts", len(artifacts) or None),
    ]
    report_url = f"{base}/report.md"
    rail = (
        _facts([(text(label), value) for label, value in facts])
        + f"<p class='raw'><a href='{report_url}' target='_blank'>{text('Markdown report')}</a>"
        + "".join(f"<a href='{base}/{name}' target='_blank'>{name}</a>" for name in ("manifest.json", "timeline.jsonl"))
        + "</p>"
    )
    info.status = manifest.get("verdict", info.status)
    body = f"{_verdict_block(info, line, language)}<div class='sheet'><div class='main'>{''.join(main)}</div><aside>{rail}</aside></div>"
    return _page(task.get("title", text("Run")), body, LIGHTBOX, _crumb(info, language), language=language, current=info.url)


def _script_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def render_live(info: RunInfo, events: list[dict], language: str) -> bytes:
    title = info.title or _t("Run", language)
    crumb = _crumb(info, language)
    trace = _trace(events, info.started, language)
    steps = _t("steps", language)
    duration = _duration(info.seconds, language)
    if info.status != "running":
        verdict = _verdict_block(info, f"{info.steps} {steps} · {duration}", language)
        body = f"{verdict}<div class='trace open'>{trace}</div>"
        return _page(title, body, crumb=crumb, language=language, current=info.url)
    waiting = _t("waiting for the browser preview", language)
    screen = "<div id='screen'></div>" if info.vnc_port else f"<div id='screen' class='waiting'>{waiting}</div>"
    now = activity(events, language)
    line = (
        f"<span id='steps'>{info.steps}</span> {steps} · <span id='clock'>{duration}</span> · "
        f"<span id='now'>{escape(now['label'])}</span>"
    )
    body = (
        f"{_verdict_block(info, line, language, live=True)}<div class='live'><figure>{screen}"
        f"<figcaption>{_t('view only', language)}</figcaption></figure><div id='events' class='trace open'>{trace}</div></div>"
    )
    api = _localized_path(f"/api/run/{quote(info.rel)}", language)
    minute_unit, second_unit = (" 分 ", " 秒") if language == CHINESE else ("m ", "s")
    script = (
        f"<script type='module'>const api = {_script_json(api)}; let count = {len(events)}; "
        f"let port = {_script_json(info.vnc_port)}; const started = {_script_json(info.started)}; "
        f"let now = {_script_json(now)}; const minuteUnit = {_script_json(minute_unit)}, secondUnit = {_script_json(second_unit)};\n"
        "import RFB from '/static/novnc/core/rfb.js';\n"
        "const screen = document.getElementById('screen'), list = document.getElementById('events');\n"
        "function connect() { screen.textContent = ''; screen.className = '';\n"
        "  const rfb = new RFB(screen, `ws://${location.hostname}:${port}`);\n"
        "  rfb.viewOnly = true; rfb.scaleViewport = true; }\n"  # view only: never disturb the agent
        "if (port) connect(); list.scrollTop = list.scrollHeight;\n"
        "setInterval(() => { const s = Math.max(0, Math.floor(Date.now() / 1000 - started));\n"
        "  document.getElementById('clock').textContent = s >= 60 ? `${Math.floor(s / 60)}${minuteUnit}${String(s % 60).padStart(2, '0')}${secondUnit}` : `${s}${secondUnit}`;\n"
        "  const idle = now.since ? Math.max(0, Math.floor(Date.now() / 1000 - now.since)) : s;\n"
        "  document.getElementById('now').textContent = `${now.label} ${idle}${secondUnit}`; }, 1000);\n"
        "setInterval(async () => { const r = await (await fetch(`${api}&after=${count}`)).json();\n"
        "  if (r.status !== 'running') return location.reload();\n"
        "  if (!port && r.vnc_port) { port = r.vnc_port; connect(); }\n"
        "  if (r.html) { list.insertAdjacentHTML('beforeend', r.html); list.scrollTop = list.scrollHeight; }\n"
        "  count = r.count; now = r.now; document.getElementById('steps').textContent = r.steps; }, 1500);\n</script>"
    )
    return _page(title, body, script, crumb, language=language, current=info.url)


# -- routing ------------------------------------------------------------------------
def _file(path: Path | None) -> Response:
    if not path or not path.is_file() or path.suffix not in CONTENT_TYPES:
        return 404, "text/plain; charset=utf-8", b"not found"
    return 200, CONTENT_TYPES[path.suffix], path.read_bytes()


def handle(root: Path, raw_path: str) -> Response:
    url = urlsplit(raw_path)
    path = unquote(url.path)
    query = parse_qs(url.query, keep_blank_values=True)
    language = ENGLISH if query.get("lang") == [ENGLISH] else DEFAULT_LANGUAGE
    if path == "/":
        return 200, "text/html; charset=utf-8", render_index(find_runs(root, language), language)
    if path == "/api/runs":
        tally, ledger = index_parts(find_runs(root, language), language)
        return 200, "application/json", json.dumps({"tally": tally, "ledger": ledger}).encode("utf-8")
    if path.startswith("/static/"):
        return _file(resolve(STATIC, path.removeprefix("/static/")))
    if path.startswith("/files/"):
        return _file(resolve(root, path.removeprefix("/files/")))
    for prefix in ("/run/", "/api/run/"):
        if path.startswith(prefix):
            run_dir = resolve(root, path.removeprefix(prefix))
            if not run_dir or not ((run_dir / "manifest.json").is_file() or (run_dir / LIVE_FILE).is_file()):
                break
            events = read_events(run_dir)
            manifest = _read_json(run_dir / "manifest.json")
            info = run_info(root, run_dir, events, manifest=manifest, language=language)
            if prefix == "/api/run/":
                after = int(query.get("after", ["0"])[0] or 0)
                payload = {"status": info.status, "vnc_port": info.vnc_port, "count": len(events), "steps": info.steps,
                           "now": activity(events, language), "html": _trace(events[after:], info.started, language)}
                return 200, "application/json", json.dumps(payload).encode("utf-8")
            page = (render_report(info, manifest, events, language) if manifest
                    else render_live(info, events, language))
            return 200, "text/html; charset=utf-8", page
    return 404, "text/plain; charset=utf-8", b"not found"


def serve(root: Path, host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            try:
                status, content_type, body = handle(root, self.path)
            except Exception as exc:  # a broken run folder must not take the server down
                status, content_type, body = 500, "text/plain; charset=utf-8", f"error: {exc}".encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "max-age=3600" if self.path.startswith("/static/novnc") else "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    ThreadingHTTPServer((host, port), Handler).serve_forever()
