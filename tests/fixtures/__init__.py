"""File-backed inputs for tests that exercise the profile and task loaders."""

from pathlib import Path

PROFILE_PATH = Path(__file__).with_name("profile.yaml")
TASK_PATH = Path(__file__).with_name("task.yaml")
