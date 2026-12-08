"""Product profile and verification task: the only product-specific inputs."""

from __future__ import annotations

import re
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class HealthCheck(BaseModel):
    """A shell command, run inside the container, that exits 0 when the product is ready."""

    command: str
    timeout_seconds: int = 600
    interval_seconds: int = 5


class UpdateRule(BaseModel):
    """Run `run` inside the container when any changed path matches one of `paths`."""

    name: str
    paths: list[str]
    run: str
    timeout_seconds: int = 1800

    def matches(self, changed: list[str]) -> bool:
        return any(fnmatch(path, pattern) for path in changed for pattern in self.paths)


class UpdateRecipe(BaseModel):
    """How a container built from the base image is brought to the commit under test."""

    source_dir: str = "/opt/src"
    rules: list[UpdateRule] = Field(default_factory=list)
    # Deployed paths whose changes cannot alter what the product does (tests, documents,
    # generated files), as fnmatch patterns. They are kept out of the change the model reads.
    ignore: list[str] = Field(default_factory=list)
    # Paths whose changes say what the author meant (design notes, changelogs), as fnmatch
    # patterns. Their text is read as part of the description, never as a change of behaviour.
    intent: list[str] = Field(default_factory=list)
    # Paths that are tests, as fnmatch patterns. A changed test is kept out of the behaviour
    # diff; what it asserts is read as the author's own acceptance criteria.
    tests: list[str] = Field(default_factory=list)
    after: str | None = None  # runs once after the matching rules, e.g. restart services


class ContainerSpec(BaseModel):
    image: str
    environment: dict[str, str] = Field(default_factory=dict)
    memory: str | None = None
    shm_size: str = "1g"
    privileged: bool = False
    chrome_args: str = "--ignore-certificate-errors"


class LoginSpec(BaseModel):
    """How to log in with the fixture account, done by the runner before the agent starts.
    The targets are Playwright selectors. Without this the agent logs in by itself."""

    url: str
    username: str
    password: str
    submit: str
    landed: str = ""  # a URL fragment that shows the login worked, e.g. /dashboard


class Area(BaseModel):
    """A part of the product that operating notes are grouped by: a name and what it
    covers, in product terms. The agent decides which areas a change touches; nothing
    here follows the source layout."""

    name: str
    summary: str = ""


class ProductProfile(BaseModel):
    name: str
    container: ContainerSpec
    health: HealthCheck
    update: UpdateRecipe = Field(default_factory=UpdateRecipe)
    login: LoginSpec | None = None
    areas: list[Area] = Field(default_factory=list)
    knowledge_file: str | None = None  # markdown the agent reads before it starts
    knowledge: str = ""
    root: Path = Path(".")

    @classmethod
    def load(cls, path: str | Path) -> "ProductProfile":
        path = Path(path)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        profile = cls.model_validate({**data, "root": path.parent})
        if profile.knowledge_file:
            profile.knowledge = (path.parent / profile.knowledge_file).read_text(encoding="utf-8")
        return profile

    def update_plan(self, changed: list[str]) -> list[UpdateRule]:
        return [rule for rule in self.update.rules if rule.matches(changed)]

    def unmatched_paths(self, changed: list[str]) -> list[str]:
        """Changed paths no rule covers: the update cannot have deployed them."""
        patterns = [p for rule in self.update.rules for p in rule.paths]
        return [c for c in changed if not any(fnmatch(c, p) for p in patterns)]


class Criterion(BaseModel):
    id: str
    text: str
    inferred: bool = False  # written by the model, not by the author of the change
    # Who said it: the author in the task or the MR text, the tests the author changed (read
    # by the model, asserted by the author), or the model alone.
    source: Literal["author", "tests", "model"] = "author"
    basis: str = ""  # for a criterion read from tests: the test and the assertion it rests on


_CRITERIA_HEADING = re.compile(
    r"^#+\s*(verification|acceptance(\s+criteria)?|test\s+plan|验收标准|验收|验证|测试计划)\s*[:：]?\s*$", re.IGNORECASE
)
_KINDS = (("fix", re.compile(r"\b(?:fix|bugfix|hotfix)[/(:]", re.IGNORECASE)), ("feature", re.compile(r"\b(?:feature|feat)[/(:]", re.IGNORECASE)))
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.+?)\s*$")


class VerificationTask(BaseModel):
    """What to verify. The change under test is a commit (`repo` + `head`) or a patch
    file (`patch`, relative to the image source). With neither, the base image is
    verified as built."""

    title: str
    description: str = ""
    criteria: list[Criterion] = Field(default_factory=list)
    repo: str | None = None  # local checkout holding both commits
    head: str | None = None  # commit under test
    patch: str | None = None  # git-format patch file, applied onto the image source
    kind: Literal["feature", "fix"] | None = None  # sets what the agent emphasises; None is neutral

    @property
    def has_change(self) -> bool:
        return bool(self.head or self.patch)

    @model_validator(mode="after")
    def _unique_ids(self) -> "VerificationTask":
        ids = [c.id for c in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("criterion ids must be unique")
        if any(not i.strip() for i in ids):
            raise ValueError("a criterion id cannot be blank")  # a check could never name it
        if self.head and not self.repo:
            raise ValueError("`head` needs `repo`")
        if self.head and self.patch:
            raise ValueError("give `head` or `patch`, not both")
        return self

    @classmethod
    def from_mr_description(cls, text: str, **fields) -> "VerificationTask":
        """Title from the first line, criteria from the bullets of a Verification /
        Acceptance / Test plan / 验收标准 section. No such section means no criteria;
        the runner then asks the model to infer them and flags them as inferred."""
        lines = text.strip().splitlines()
        title = lines[0].lstrip("# ").strip() if lines else "Untitled change"
        criteria: list[Criterion] = []
        in_section = False
        fenced = False
        for line in lines[1:]:
            if line.lstrip().startswith("```"):
                fenced = not fenced
            if fenced or line.lstrip().startswith("```"):
                continue  # an example or a command in a code block is not a criterion
            if line.lstrip().startswith("#"):
                in_section = bool(_CRITERIA_HEADING.match(line.strip()))
                continue
            bullet = _BULLET.match(line) if in_section else None
            if bullet:
                criteria.append(Criterion(id=f"c{len(criteria) + 1}", text=bullet.group(1)))
        fields.setdefault("kind", cls.kind_of(text))
        return cls(title=title, description="\n".join(lines[1:]).strip(), criteria=criteria, **fields)

    @staticmethod
    def kind_of(text: str) -> str | None:
        """feature or fix, from a branch prefix or a conventional-commit type in the text
        (`fix/queue-order`, `feat(queue): ...`). The first one mentioned wins."""
        found = [(m.start(), kind) for kind, pattern in _KINDS if (m := pattern.search(text))]
        return min(found)[1] if found else None

    @classmethod
    def load(cls, path: str | Path) -> "VerificationTask":
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
