"""Operating notes that carry from one run to the next: how to reach and operate the
product, grouped by product area. They never say what the product should do; that
stays in the hand-written knowledge file. A wrong note costs time but cannot change a
verdict, because a passed check still needs evidence from the current run.

One YAML file per area under `<state>/<product>/notes/`, readable and editable by hand.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import yaml

GENERAL = "general"
MAX_NOTE_CHARS = 400
MAX_SHOWN = 30
MAX_FAILURES = 3  # a note that failed this often is dropped
_AREA = re.compile(r"[a-z0-9][a-z0-9-]*")


class NoteError(ValueError):
    """Returned to the agent as a tool error."""


class NotesStore:
    def __init__(self, root: Path, product: str, areas: dict[str, str], run_id: str = "") -> None:
        self.dir = root / product / "notes"
        self.areas = {GENERAL: "Login, navigation and tools that apply everywhere", **areas}
        self.run_id = run_id

    def _file(self, area: str) -> Path:
        if area not in self.areas or not _AREA.fullmatch(area):
            raise NoteError(f"unknown area {area!r}. Areas: {sorted(self.areas)}")
        return self.dir / f"{area}.yaml"

    def _load(self, area: str) -> list[dict]:
        path = self._file(area)
        if not path.exists():
            return []
        notes = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        return [n for n in notes if isinstance(n, dict) and n.get("id") and n.get("text")]

    def _save(self, area: str, notes: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self._file(area).write_text(yaml.safe_dump(notes, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def index(self) -> str:
        return "\n".join(f"- {area}: {summary} ({len(self._load(area))} notes)" for area, summary in self.areas.items())

    def read(self, area: str) -> str:
        """Notes of one area, the most recently confirmed first."""
        notes = sorted(self._load(area), key=lambda n: str(n.get("last_worked", "")), reverse=True)
        if not notes:
            return f"no notes for {area} yet"
        return "\n".join(
            f"- [{n['id']}] {n['text']} (last worked {n.get('last_worked', '?')}"
            + (f", failed {n['failures']}x since" if n.get("failures") else "") + ")"
            for n in notes[:MAX_SHOWN]
        )

    def start_text(self) -> str:
        """What a run is given at its start: the general notes and an index of the areas.
        The agent reads the areas its plan touches with product_notes."""
        return (
            f"## {GENERAL}\n{self.read(GENERAL)}\n\n"
            "Areas (before you plan, read the ones this change touches with product_notes):\n" + self.index()
        )

    def save(self, area: str, text: str) -> str:
        text = " ".join(text.split())
        if not text or len(text) > MAX_NOTE_CHARS:
            raise NoteError(f"a note is one or two sentences, at most {MAX_NOTE_CHARS} characters")
        notes = self._load(area)
        if any(n["text"] == text for n in notes):
            return "this note already exists"
        number = max([int(str(n["id"])[1:]) for n in notes if str(n["id"])[1:].isdigit()], default=0) + 1
        notes.append({"id": f"n{number}", "text": text, "run": self.run_id, "last_worked": time.strftime("%Y-%m-%d"), "failures": 0})
        self._save(area, notes)
        return f"saved as n{number} in {area}"

    def feedback(self, area: str, note_id: str, worked: bool) -> str:
        notes = self._load(area)
        note = next((n for n in notes if n["id"] == note_id), None)
        if not note:
            raise NoteError(f"no note {note_id!r} in {area}")
        if worked:
            note.update(last_worked=time.strftime("%Y-%m-%d"), failures=0)
        else:
            note["failures"] = int(note.get("failures") or 0) + 1
        dropped = note["failures"] >= MAX_FAILURES
        self._save(area, [n for n in notes if not (dropped and n is note)])
        return f"{note_id} dropped after {MAX_FAILURES} failures" if dropped else f"{note_id} updated"
