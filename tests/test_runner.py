import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import docker
import pytest
from typer.testing import CliRunner

from attest import cli, runner
from attest.agent import ModelConfig
from attest.profile import ProductProfile, VerificationTask
from attest.sandbox import ExecResult, Sandbox
from tests.fakepi import FakePi
from tests.fixtures import PROFILE_PATH, TASK_PATH



@pytest.mark.parametrize("base_url,api", [
    (None, "openai-responses"), ("https://api.openai.com/v1", "openai-responses"), ("http://127.0.0.1:1234/v1", "openai-completions"),
])
def test_model_endpoint_is_described_to_pi_without_the_key(monkeypatch, base_url, api):
    key = "synthetic-provider-key-for-test"
    monkeypatch.setenv("ATTEST_LLM_MODEL", "example-tool-model")
    monkeypatch.setenv("ATTEST_LLM_API_KEY", key)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("ATTEST_LLM_API", raising=False)
    if base_url is None:
        monkeypatch.delenv("ATTEST_LLM_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("ATTEST_LLM_BASE_URL", base_url)

    config = cli._model()
    provider = config.models_json()["providers"]["attest"]
    assert provider["api"] == api and provider["baseUrl"] == (base_url or "https://api.openai.com/v1")
    assert provider["models"][0]["id"] == "example-tool-model"
    assert config.api_key == key and key not in json.dumps(config.models_json())


def test_local_endpoint_needs_no_key_and_openai_does(monkeypatch):
    for name in ("ATTEST_LLM_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "ATTEST_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ATTEST_LLM_MODEL", "m")
    with pytest.raises(ValueError, match="API_KEY"):
        ModelConfig.from_env()
    monkeypatch.setenv("ATTEST_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    assert ModelConfig.from_env().api_key == "none"


def test_run_ids_are_distinct_within_one_second(monkeypatch, tmp_path):
    started = []

    def fake_run(product, task, model, run_dir, run_id, **options):
        started.append((run_dir, run_id))
        return {"verdict": "passed"}

    monkeypatch.setattr(cli, "time", SimpleNamespace(strftime=lambda _: "20260102-030405"))
    monkeypatch.setattr(cli, "_model", lambda: None)
    monkeypatch.setattr(runner, "run", fake_run)
    args = ["run", "--profile", str(PROFILE_PATH), "--task", str(TASK_PATH), "--out", str(tmp_path)]
    invoke = CliRunner().invoke

    for _ in range(2):
        result = invoke(cli.app, args)
        assert result.exit_code == 0, result.output

    assert started[0][1] != started[1][1]
    assert all(run_dir == tmp_path / run_id for run_dir, run_id in started)


def test_run_with_relative_output_uses_absolute_pi_paths(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sandbox = Mock(image_commit="fixture-commit")
    sandbox.client.exec.return_value = ExecResult(returncode=0, output="")
    monkeypatch.setattr(runner.Sandbox, "start", lambda *_: sandbox)
    monkeypatch.setattr(runner, "Browser", lambda *_: Mock())
    start_pi = Mock()
    monkeypatch.setattr(runner, "start_pi", start_pi)
    monkeypatch.setattr(runner, "run_agent", Mock())

    model = ModelConfig(model="fixture-model")
    runner.run(ProductProfile.load(PROFILE_PATH), VerificationTask.load(TASK_PATH), model, Path("runs/fixture"), "fixture")

    start_pi.assert_called_once_with(model, tmp_path.resolve() / "runs/fixture/.pi")


@pytest.mark.parametrize("limit,turns,verdict", [(None, 120, "incomplete"), (0, 130, "passed"), (80, 80, "incomplete")])
def test_cli_step_budget_has_a_default_and_zero_lifts_it(monkeypatch, tmp_path, limit, turns, verdict):
    task = tmp_path / "task.yaml"
    task.write_text("title: Continue until checked\ncriteria:\n  - id: readback\n    text: Readback is correct.\n")
    sandbox = Mock()
    sandbox.image_commit = "fixture-commit"
    sandbox.client.exec.return_value = ExecResult(returncode=0, output="readback is correct")
    browser = Mock()
    browser.snapshot.return_value = "fixture page"

    snapshot = ("browser_snapshot", {})
    plan = ("plan", {"steps": [{"criterion_id": "readback", "actions": "read", "evidence": "output"}]})
    pi = FakePi([[plan, snapshot]] + [[snapshot]] * 128 + [[
        ("shell", {"command": "true", "evidence_note": "Readback"}),
        ("record_check", {"title": "Readback", "criterion_id": "readback", "status": "passed",
                          "summary": "Readback was correct", "evidence": ["A001"]}),
        ("finish", {"summary": "Verified"}),
    ]])
    monkeypatch.setattr(runner.Sandbox, "start", lambda *_: sandbox)
    monkeypatch.setattr(runner, "Browser", lambda *_: browser)
    monkeypatch.setattr(runner, "start_pi", lambda config, work_dir: pi.start)
    monkeypatch.setattr(cli, "_model", lambda: ModelConfig(model="fixture-model"))
    run_once = Mock(wraps=runner.run)
    monkeypatch.setattr(runner, "run", run_once)

    output = tmp_path / "runs"
    args = ["run", "--profile", str(PROFILE_PATH), "--task", str(task), "--out", str(output), "--state", str(tmp_path / "state")]
    if limit is not None:
        args += ["--max-steps", str(limit)]
    result = CliRunner().invoke(cli.app, args)

    assert result.exit_code == (0 if verdict == "passed" else 2), result.output
    assert run_once.call_args.kwargs["max_steps"] == (120 if limit is None else limit)
    manifest_file, = output.glob("*/manifest.json")
    manifest = json.loads(manifest_file.read_text())
    assert manifest["verdict"] == verdict
    assert manifest["notes"]["stop_reason"] == ("finished" if limit == 0 else f"step budget of {limit or 120} exhausted")
    assert manifest["notes"]["turns"] == turns


def test_cleanup_failure_preserves_run_error_and_report(monkeypatch, tmp_path):
    sandbox = Mock()
    sandbox.image_commit = "fixture-commit"
    sandbox.container.name = "attest-fixture"
    sandbox.wait_healthy.side_effect = RuntimeError("health check failed")
    sandbox.destroy.side_effect = RuntimeError("remove failed")
    monkeypatch.setattr(runner.Sandbox, "start", lambda *_: sandbox)

    manifest = runner.run(ProductProfile.load(PROFILE_PATH), VerificationTask.load(TASK_PATH), ModelConfig(model="m"), tmp_path, "fixture")

    assert manifest["verdict"] == "error"
    report = (tmp_path / "report.md").read_text()
    assert "health check failed" in report and "remove failed" in report
    assert "attest-fixture" in report
    assert (tmp_path / "manifest.json").is_file()


def test_model_key_is_redacted_from_run_errors(monkeypatch, tmp_path):
    key = "synthetic-provider-key-for-test"

    def fail(*_):
        raise RuntimeError(f"model error echoed {key}")

    monkeypatch.setattr(runner.Sandbox, "start", fail)
    model = ModelConfig(model="m", api_key=key)
    manifest = runner.run(ProductProfile.load(PROFILE_PATH), VerificationTask.load(TASK_PATH), model, tmp_path, "fixture")

    assert "model error echoed [redacted]" in manifest["error"]
    for name in ("report.md", "manifest.json", "timeline.jsonl"):
        assert key not in (tmp_path / name).read_text()


def test_docker_start_failure_attempts_removal_and_preserves_primary_error(monkeypatch):
    container = Mock()
    container.name = "attest-fixture"
    container.start.side_effect = RuntimeError("start failed")
    container.remove.side_effect = RuntimeError("remove failed")
    engine = Mock()
    engine.containers.create.return_value = container
    engine.containers.run.side_effect = container.start
    monkeypatch.setattr(docker, "from_env", lambda: engine)

    with pytest.raises(RuntimeError, match="start failed") as error:
        Sandbox.start(ProductProfile.load(PROFILE_PATH), "fixture")

    container.remove.assert_called_once_with(force=True)
    assert any("attest-fixture" in note and "remove failed" in note for note in error.value.__notes__)
