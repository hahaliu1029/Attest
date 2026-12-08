"""Runs driven by a patch file (drills): no product checkout and no commits needed."""

from pathlib import Path

import pytest

from attest import runner
from attest.evidence import EvidenceStore
from attest.profile import ProductProfile, VerificationTask
from attest.sandbox import ExecResult

PATCH = """diff --git a/frontend/src/queue/TaskList.tsx b/frontend/src/queue/TaskList.tsx
index 111..222 100644
--- a/frontend/src/queue/TaskList.tsx
+++ b/frontend/src/queue/TaskList.tsx
@@ -1 +1 @@
-old
+new
diff --git a/docs/old name.md b/docs/new name.md
similarity index 100%
rename from docs/old name.md
rename to docs/new name.md
"""

PROFILE = {
    "name": "p",
    "container": {"image": "img"},
    "health": {"command": "true"},
    "update": {
        "source_dir": "/opt/src",
        "rules": [{"name": "web", "paths": ["frontend/src/*"], "run": "build-web"}],
        "after": "restart",
    },
}


class Client:
    def __init__(self):
        self.commands = []

    def exec(self, command, cwd=None, timeout=120):
        self.commands.append(command)
        return ExecResult(returncode=0, output="")


class Box:
    image_commit = None  # a patch is relative to the image source, so no label is needed

    def __init__(self):
        self.client = Client()
        self.files = []

    def put_file(self, directory, name, data):
        self.files.append((name, data))


def test_changed_paths_are_read_from_the_patch():
    assert runner.patch_paths(PATCH) == [
        "frontend/src/queue/TaskList.tsx",
        "docs/old name.md",
        "docs/new name.md",
    ]


def test_patch_run_applies_the_file_and_runs_matching_rules(tmp_path):
    patch_file = tmp_path / "drill.patch"
    patch_file.write_text(PATCH, encoding="utf-8")
    task = VerificationTask.model_validate({"title": "t", "patch": str(patch_file)})
    store = EvidenceStore(tmp_path / "run", task)
    box = Box()
    diff = runner.apply_update(box, ProductProfile.model_validate(PROFILE), task, store)
    assert diff == PATCH
    assert box.files[-1] == ("attest.patch", PATCH.encode())
    assert box.client.commands[1:] == ["git apply --whitespace=nowarn /tmp/attest.patch", "build-web", "restart"]
    assert runner.BEFORE_DIR in box.client.commands[0]  # the touched files are copied aside first
    assert store.notes["patch"] == "drill.patch"
    assert store.notes["undeployed_paths"] == ["docs/old name.md", "docs/new name.md"]


def test_task_takes_a_patch_or_a_head_but_not_both():
    with pytest.raises(ValueError):
        VerificationTask.model_validate({"title": "t", "patch": "x.patch", "repo": "/r", "head": "abc"})
    assert VerificationTask.model_validate({"title": "t", "patch": "x.patch"}).has_change
    assert not VerificationTask.model_validate({"title": "t"}).has_change
