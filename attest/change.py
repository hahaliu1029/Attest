"""The change under test, cut into pieces a model can read whole.

Nothing here guesses a file's role from its path or language. Which changed files reach the
running product is the profile's knowledge: its update rules say what gets deployed, and its
`ignore` patterns name what changes no behaviour (tests, documents, generated files).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatch

from attest.profile import ProductProfile

_HEADER = re.compile(r"^diff --git ", flags=re.MULTILINE)
_QUOTED_PAIR = re.compile(r'^("(?:[^"\\]|\\.)*") ("(?:[^"\\]|\\.)*")$')


@dataclass(frozen=True)
class FileDiff:
    """One file's section of a git diff."""

    path: str  # the name after the change; of a deleted file, the name it had
    old_path: str  # the name before the change; differs from `path` for a rename or a copy
    text: str
    added: int
    removed: int


@dataclass(frozen=True)
class Change:
    files: list[FileDiff]  # what can change the running product's behaviour
    intent: list[FileDiff]  # documents changed along with it that say what the author meant
    tests: list[FileDiff]  # tests changed along with it: what the author asserts must hold
    ignored: list[str]  # deployed, but the profile says they change no behaviour
    undeployed: list[str]  # no update rule covers them, so the container does not run them

    @property
    def text(self) -> str:
        return "".join(f.text for f in self.files)

    def intent_text(self, limit: int) -> str:
        """The intent documents' diffs, cut at `limit` characters with a line that says so."""
        text = "".join(f.text for f in self.intent)
        note = "\n... [cut: the rest of the documents is not shown]\n"
        return text if len(text) <= limit else text[:max(0, limit - len(note))] + note


def _name(raw: str, prefix: str = "") -> str | None:
    """A file name as git prints it: maybe C-quoted, maybe followed by a tab, maybe /dev/null."""
    raw = raw.rstrip("\r\t")
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:  # git writes every byte outside ASCII as an octal escape
            raw = raw[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape").encode("latin-1").decode("utf-8", "replace")
        except UnicodeError:
            raw = raw[1:-1]
    if raw == "/dev/null":
        return None
    return raw.removeprefix(prefix)


def _paths(section: str) -> tuple[str, str]:
    """(old, new) name of one file section. The lines git writes for the purpose are read
    first; the header alone is ambiguous for a name that holds " b/"."""
    lines = section.splitlines()
    head = lines[1:next((n for n, line in enumerate(lines) if line.startswith("@@")), len(lines))]
    found: dict[str, str | None] = {}
    for line in head:
        for mark, key, prefix in (("rename from ", "old", ""), ("copy from ", "old", ""), ("rename to ", "new", ""),
                                  ("copy to ", "new", ""), ("--- ", "old", "a/"), ("+++ ", "new", "b/")):
            if line.startswith(mark) and key not in found:
                found[key] = _name(line[len(mark):], prefix)
    if "old" not in found or "new" not in found:  # a mode change or a binary file: only the header names it
        rest = lines[0][len("diff --git "):].rstrip("\r")
        quoted = _QUOTED_PAIR.match(rest)
        half = rest[2:2 + (len(rest) - 5) // 2]
        if quoted:
            old, new = _name(quoted.group(1), "a/"), _name(quoted.group(2), "b/")
        elif rest == f"a/{half} b/{half}":
            old = new = half
        else:
            old, _, new = rest.removeprefix("a/").partition(" b/")
        found = {"old": found.get("old", old), "new": found.get("new", new)}
    old, new = found["old"], found["new"]
    return old or new or "", new or old or ""


def split_diff(diff: str) -> list[FileDiff]:
    """The file sections of a git-format diff, in order and with nothing between them lost.
    Text that is not empty and holds no `diff --git` header is refused: read as "no files",
    it would pass for a change that touches nothing."""
    starts = [m.start() for m in _HEADER.finditer(diff)]
    if not starts and diff.strip():
        raise ValueError("not a git-format patch: no `diff --git` header (create it with `git diff` or `git format-patch`)")
    files = []
    for start, end in zip(starts, [*starts[1:], len(diff)]):
        text = diff[start:end]
        old, new = _paths(text)
        body = text.splitlines()
        body = body[next((n for n, line in enumerate(body) if line.startswith("@@")), len(body)):]
        files.append(FileDiff(
            path=new, old_path=old, text=text,
            added=sum(1 for line in body if line.startswith("+")),
            removed=sum(1 for line in body if line.startswith("-") and line.rstrip() != "--"),  # not a mail signature
        ))
    return files


def select(profile: ProductProfile, diff: str) -> Change:
    """Keep the files that can change what the running product does. A rename counts under
    both of its names: moving a file out of a deployed directory changes that directory."""
    files, intent, tests, ignored, undeployed = [], [], [], [], []
    for file in split_diff(diff):
        names = list(dict.fromkeys((file.old_path, file.path)))
        if all(any(fnmatch(n, pattern) for pattern in profile.update.intent) for n in names):
            intent.append(file)  # whether deployed or not: it speaks for the author, it does not run
            continue  # a file renamed into or out of such a path is judged below, under both names
        # Without update rules nothing says what is deployed, so nothing is ruled out.
        deployed = [n for n in names if not profile.unmatched_paths([n])] if profile.update.rules else names

        def all_match(patterns: list[str]) -> bool:
            return all(any(fnmatch(n, pattern) for pattern in patterns) for n in deployed)

        if not deployed:
            undeployed.append(file.path)  # the tests of code the container does not run are among these
        elif not all_match(profile.update.ignore + profile.update.tests):
            files.append(file)
        elif all_match(profile.update.tests) and not any(fnmatch(n, p) for n in deployed for p in profile.update.ignore):
            tests.append(file)
        else:
            ignored.append(file.path)  # `ignore` wins over `tests`: a test harness asserts nothing about the product
    return Change(files=files, intent=intent, tests=tests, ignored=ignored, undeployed=undeployed)


def pack(files: list[FileDiff], limit: int, max_parts: int) -> tuple[list[list[FileDiff]], list[str]]:
    """Group files, in diff order, into parts of at most `limit` characters. Returns the parts
    and what could not be included: a file longer than one part is cut to its beginning, and
    files past `max_parts` are left out. Each is a gap in what the model read."""
    parts: list[list[FileDiff]] = []
    gaps: list[str] = []
    size = 0
    for file in files:
        if len(file.text) > limit:
            gaps.append(f"{file.path}: only the first {limit} of {len(file.text)} characters of its diff were read")
            file = FileDiff(file.path, file.old_path, file.text[:limit], file.added, file.removed)
        if not parts or size + len(file.text) > limit:
            parts.append([])
            size = 0
        parts[-1].append(file)
        size += len(file.text)
    if len(parts) > max_parts:
        unread = [f.path for part in parts[max_parts:] for f in part]
        gaps.append(f"{len(unread)} changed file(s) were not read, past the limit of {max_parts} parts: {', '.join(unread)}")
        parts = parts[:max_parts]
    return parts, gaps
