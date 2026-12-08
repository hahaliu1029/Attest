"""Drive the container's Chromium over CDP. Pages are read as accessibility
snapshots (text), so the model needs no image input."""

from __future__ import annotations

import json
import re
from collections import deque
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from attest.evidence import EvidenceStore

if TYPE_CHECKING:
    from playwright.sync_api import Locator

ACTION_TIMEOUT_MS = 5_000  # a target that does not match fails fast; the page itself gets longer
NAVIGATION_TIMEOUT_MS = 15_000
ELEMENT_REF = re.compile(r"(?:f\d+)?e\d+")
MAX_SNAPSHOT = 12_000
SNAPSHOT_TAIL = 2_000
MAX_BODY = 24_000
MAX_TOOL_BODY = 6_000
AUTH_PATH_SEGMENTS = {"auth", "login", "logout", "logoutonlineuser", "oauth", "oauth2", "token"}
SECRET_FIELDS = (
    "apikey", "authorization", "community", "cookie", "credential", "credentials", "password", "passwordhash",
    "privatekey", "secret", "secretkey", "token",
)


def readable_error(exc: Exception) -> str:
    """A tool error as the model and the trace show it. Playwright timeouts arrive as a
    retry log; what matters is whether the target matched nothing or something unusable."""
    text = str(exc)
    if "Timeout" not in text or "Call log" not in text:
        return f"{type(exc).__name__}: {text}"
    action = text.split(":", 1)[0].removeprefix("Locator.").removeprefix("Page.")
    wait = re.search(r"Timeout (\d+)ms", text)
    seconds = f"{int(wait.group(1)) // 1000} s" if wait else "the wait"
    matched = re.search(r"locator resolved to (.+)", text)
    if not matched:
        return (
            f"{action}: no element matched the target within {seconds}. "
            "Take a browser_snapshot and use a ref from it as the target."
        )
    target = matched.group(1).strip()
    cover = re.search(r"(<[^\n]*?>…?(?:</\w+>)?) (?:from [^\n]*? subtree )?intercepts pointer events", text)
    if cover:
        return (
            f"{action}: the target matched {target} but it is covered by {cover.group(1)}: a dialog or overlay is open "
            "on top of the page. Its controls are listed first in the snapshot; use them, or press Escape to close it."
        )
    if "not enabled" in text:
        return f"{action}: the target matched {target} but it is disabled. Something else on the page has to be done first."
    state = "it is not visible (often a hidden input behind a styled control)" if "not visible" in text else "it could not be used"
    return f"{action}: the target matched {target} but {state}. Use the ref of the visible control instead."


_OVERLAY = re.compile(r"^(\s*)- (?:dialog|alertdialog|tooltip|listbox)\b")


def overlays_first(snapshot: str) -> str:
    """Move open dialogs, confirmations and dropdowns to the top of a page snapshot.
    Pages render them last, where a long page's snapshot is cut off, yet they are what
    the next action has to deal with and they block clicks on everything else."""
    lines = snapshot.splitlines()
    top: list[str] = []
    rest: list[str] = []
    indent = None  # indentation of the overlay being collected
    for line in lines:
        depth = len(line) - len(line.lstrip())
        if indent is not None and line.strip() and depth > indent:
            top.append(line[indent:])
            continue
        found = _OVERLAY.match(line)
        indent = len(found.group(1)) if found else None
        (top if found else rest).append(line[indent:] if found else line)
    if not top:
        return snapshot
    return "On top of the page (deal with these first; they can block clicks on the rest):\n" + "\n".join(top) + "\nPage:\n" + "\n".join(rest)


def _network_url(url: str) -> str | None:
    parts = urlsplit(url)
    if AUTH_PATH_SEGMENTS.intersection(parts.path.casefold().split("/")):
        return None
    return parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()


def _redact_json(value):
    if isinstance(value, dict):
        return {
            key: "[redacted]" if "".join(c for c in key.casefold() if c.isalnum()).endswith(SECRET_FIELDS)
            else _redact_json(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    return value


class Browser:
    def __init__(self, cdp_url: str, store: EvidenceStore) -> None:
        self._cdp_url = cdp_url
        self._store = store
        self._requests: deque[dict] = deque(maxlen=300)
        self._pw = None
        self._browser = None
        self.page = None

    def start(self) -> None:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(self._cdp_url)
        context = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        self.page = context.pages[0] if context.pages else context.new_page()
        self.page.set_default_timeout(ACTION_TIMEOUT_MS)
        self.page.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        self.page.on("requestfinished", self._on_request_finished)
        self.page.on("requestfailed", self._on_request_failed)

    def stop(self) -> None:
        # Disconnect only: the Chromium process belongs to the container.
        if self._pw:
            self._pw.stop()

    def _on_request_finished(self, request) -> None:
        url = _network_url(request.url)
        if request.resource_type not in ("xhr", "fetch") or url is None:
            return
        entry = {"method": request.method, "url": url, "request_body": self._network_body(request.post_data)}
        try:
            response = request.response()
            entry["status"] = response.status if response else None
            entry["response_body"] = self._network_body(response.text()) if response else ""
        except Exception:  # body may be gone after a navigation
            entry["response_body"] = "<unavailable>"
        self._requests.append(entry)

    def _on_request_failed(self, request) -> None:
        url = _network_url(request.url)
        if request.resource_type in ("xhr", "fetch") and url is not None:
            self._requests.append({"method": request.method, "url": url, "status": None, "failure": request.failure})

    def _network_body(self, body: str | None) -> str:
        if not body:
            return ""
        try:
            value = json.loads(body)
        except ValueError:
            return "<non-JSON body omitted>"
        if isinstance(value, str):
            return "<JSON string omitted>"
        safe = json.dumps(self._store.redact_fields(_redact_json(value)), ensure_ascii=False, separators=(",", ":"))
        return safe if len(safe) <= MAX_BODY else f"{safe[:MAX_BODY]}… [truncated]"

    def _settle(self) -> None:
        try:
            self.page.wait_for_load_state("networkidle", timeout=8_000)
        except Exception:
            pass  # pages that poll never go idle

    def _locator(self, target: str) -> "Locator":
        """`target` is a ref from the latest snapshot or a Playwright selector."""
        ref = target.strip()
        if ELEMENT_REF.fullmatch(ref):
            return self.page.get_by_ref(ref)
        return self.page.locator(target).first

    def login(self, spec, username: str, password: str) -> str:
        """The profile's scripted login. Returns an empty string on success, else why it failed."""
        try:
            self.page.goto(spec.url, wait_until="domcontentloaded")
            self.page.locator(spec.username).first.fill(username)
            self.page.locator(spec.password).first.fill(password)
            self.page.locator(spec.submit).first.click()
            if spec.landed:
                self.page.wait_for_url(f"**{spec.landed}**", timeout=NAVIGATION_TIMEOUT_MS)
            self._settle()
        except Exception as exc:
            return readable_error(exc)
        return ""

    def _where(self) -> str:
        return f"url={self.page.url} title={self.page.title()!r}"

    # -- actions returned to the model as text ------------------------------------
    def navigate(self, url: str) -> str:
        self.page.goto(url, wait_until="domcontentloaded")
        self._settle()
        return self.snapshot()

    def snapshot(self) -> str:
        text = overlays_first(self.page.locator("body").aria_snapshot(mode="ai"))
        if len(text) > MAX_SNAPSHOT + SNAPSHOT_TAIL:
            # Dialogs and notifications rendered in portals often follow the main page content.
            head = text[:MAX_SNAPSHOT].rsplit("\n", 1)[0]
            tail = text[-SNAPSHOT_TAIL:].split("\n", 1)[-1]
            text = f"{head}\n... [truncated, {len(text)} chars in total]\n{tail}"
        return f"{self._where()}\n{text}"

    def click(self, target: str, capture_text: str = "") -> str:
        element = self._locator(target)
        capture = ""
        if capture_text:
            capture = "\n" + self._click_and_capture(element, capture_text)
        else:
            element.click()
        self._settle()
        return f"clicked {target}{capture}\n{self.snapshot()}"

    def _click_and_capture(self, element: Locator, text: str) -> str:
        from playwright.sync_api import Error as PlaywrightError, expect

        notice = self.page.get_by_text(text, exact=True).and_(self.page.locator(":visible")).first
        was_visible = notice.is_visible()
        element.click()
        if was_visible:
            return f"{text!r} was already visible before the click. No new screenshot was captured."
        try:
            expect(notice).to_be_in_viewport(ratio=1, timeout=8_000)
            artifact_id = self._save_screenshot(f"UI message: {text}", transient=True)
        except (AssertionError, PlaywrightError, OSError):
            return f"No screenshot captured for {text!r} after the click."
        return f"Observed {text!r} and saved screenshot as evidence {artifact_id}"

    def fill(self, target: str, value: str) -> str:
        self._locator(target).fill(value)
        return f"filled {target}"

    def press(self, key: str) -> str:
        self.page.keyboard.press(key)
        self._settle()
        return f"pressed {key}\n{self.snapshot()}"

    def wait_for_text(self, text: str, seconds: int = 15) -> str:
        self.page.get_by_text(text).first.wait_for(state="visible", timeout=seconds * 1000)
        return f"text {text!r} is visible"

    def screenshot(self, note: str) -> str:
        artifact_id = self._save_screenshot(note)
        return f"saved screenshot as evidence {artifact_id}; {self._where()}"

    def _save_screenshot(self, note: str, *, transient: bool = False) -> str:
        if transient:
            image = self.page.screenshot(full_page=False, animations="disabled", timeout=4_000)
        else:
            image = self.page.screenshot(full_page=False)
        artifact = self._store.add_artifact("screenshot", ".png", image, note, inline_preview=transient)
        return artifact.id

    def network(self, url_contains: str, note: str) -> str:
        matches = [r for r in self._requests if url_contains in r["url"]]
        if not matches:
            return f"no XHR/fetch request with {url_contains!r} in its URL was captured"
        artifact = self._store.add_artifact("network", ".json", json.dumps(matches, ensure_ascii=False, indent=2), note)
        lines = [f"{r['method']} {r['url']} -> {r.get('status')}" for r in matches[-15:]]
        last = matches[-1]
        return (
            f"saved {len(matches)} request(s) as evidence {artifact.id}\n" + "\n".join(lines)
            + f"\nlast request body: {last.get('request_body', '')[:MAX_TOOL_BODY]}"
            + f"\nlast response body: {last.get('response_body', '')[:MAX_TOOL_BODY]}"
        )
