"""Optional fast driver: a decision model picks the next click from the page's elements.

A decision model (the hosted Jev, or a local one such as OpenJev that serves the same
`POST /v1/systemone`) answers typed questions with probabilities and writes no text. It
is used for one thing only: clicking through to a place the main model named. Typing,
judging and recording stay with the main model. Off unless ATTEST_DECISION_URL is set.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

import httpx

from attest.browser import ELEMENT_REF

MAX_CANDIDATES = 40  # local decision models were evaluated with 8 to 40 candidates a step
MIN_CONFIDENCE = 0.5  # below this the driver stops and hands back to the main model
_ELEMENT = re.compile(rf'^\s*- (\w+)(?: "(.*?)")?[^\n]*?\[ref=({ELEMENT_REF.pattern})\]', re.MULTILINE)
_CLICKABLE = {"button", "link", "menuitem", "tab", "checkbox", "radio", "switch", "option", "combobox", "treeitem", "row", "cell"}


@dataclass(frozen=True)
class DecisionModel:
    url: str  # .../v1/systemone
    model: str = "jev-latest"
    api_key: str = ""

    @classmethod
    def from_env(cls, env=os.environ) -> "DecisionModel | None":
        if not env.get("ATTEST_DECISION_URL"):
            return None
        return cls(env["ATTEST_DECISION_URL"], env.get("ATTEST_DECISION_MODEL") or cls.model, env.get("ATTEST_DECISION_API_KEY", ""))

    def ask(self, state: dict, questions: dict, post=httpx.post) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = post(self.url, json={"model": self.model, "state": state, "questions": questions}, headers=headers, timeout=30)
        response.raise_for_status()
        return response.json()["answers"]


def candidates(snapshot: str) -> dict[str, str]:
    """Clickable elements of a page snapshot as {ref: "role name"}."""
    found = {ref: f"{role} {name or ''}".strip() for role, name, ref in _ELEMENT.findall(snapshot) if role in _CLICKABLE}
    return dict(list(found.items())[:MAX_CANDIDATES])


def _top(answer: dict) -> tuple[str, float]:
    choice = str(answer.get("choice"))
    return choice, float((answer.get("probabilities") or {}).get(choice, answer.get("confidence") or 0))


def drive(browser, model: DecisionModel, goal: str, max_actions: int = 6, post=httpx.post) -> str:
    """Click towards `goal` until the model says done or blocked, is unsure, or the
    action limit is reached. Returns what was done and the page it ended on."""
    trail: list[str] = []
    page = browser.snapshot()
    outcome = f"stopped after {max_actions} actions"
    for _ in range(max_actions):
        elements = candidates(page)
        questions = {"operation": {"type": "choice", "instructions": f"Goal: {goal}. What is the next step?", "criteria": {
            "CLICK": "Click one of the elements to move towards the goal",
            "DONE": "The page already shows what the goal asks for",
            "BLOCKED": "No listed element leads towards the goal",
        }}}
        if elements:
            questions["click_target"] = {"type": "choice", "instructions": f"Goal: {goal}. Which element should be clicked next?", "criteria": elements}
        state = {"goal": goal, "page": page.splitlines()[0], "elements": [{"ref": r, "label": l} for r, l in elements.items()], "recent_actions": trail[-10:]}
        answers = model.ask(state, questions, post=post)
        operation, sure = _top(answers["operation"])
        if operation != "CLICK" or not elements:
            outcome = "the decision model reports the goal reached" if operation == "DONE" else "the decision model found no way forward"
            break
        ref, sure_of_target = _top(answers["click_target"])
        if min(sure, sure_of_target) < MIN_CONFIDENCE or ref not in elements:
            outcome = "the decision model was unsure of the next click"
            break
        page = browser.click(ref)
        trail.append(f"clicked {ref} ({elements[ref]})")
    done = "\n".join(f"- {step}" for step in trail) or "- nothing"
    return f"{outcome}. Verify the page yourself; this is not evidence.\nActions:\n{done}\n{page if not trail else page.split(chr(10), 1)[-1]}"
