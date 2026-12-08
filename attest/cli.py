"""Command line entry: `attest run` and `attest check-profile`."""

from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

import typer

from attest.agent import DEFAULT_MAX_MINUTES, DEFAULT_MAX_STEPS, ModelConfig
from attest.profile import ProductProfile, VerificationTask
from attest.report import describe

app = typer.Typer(add_completion=False, no_args_is_help=True)
EXIT_CODES = {"passed": 0, "failed": 1, "incomplete": 2, "error": 3, "unconfirmed": 4}


def _model() -> ModelConfig:
    # OpenAI is the default endpoint; set ATTEST_LLM_BASE_URL for any other OpenAI-compatible one.
    try:
        return ModelConfig.from_env()
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def run(
    profile: Path = typer.Option(..., help="Product profile YAML."),
    task: Path = typer.Option(None, help="Verification task YAML."),
    mr_description: Path = typer.Option(None, help="MR title and description (markdown); used instead of --task."),
    repo: str = typer.Option(None, help="Local checkout of the product; overrides the task file."),
    head: str = typer.Option(None, help="Commit under test; omit to verify the base image as built."),
    patch: Path = typer.Option(None, help="Git-format patch to apply onto the image source (drills); no checkout needed."),
    out: Path = typer.Option(Path("runs"), help="Directory that receives one folder per run."),
    max_steps: int = typer.Option(DEFAULT_MAX_STEPS, help="Model turns; the last few are kept for recording checks. 0 for no limit."),
    max_minutes: int = typer.Option(DEFAULT_MAX_MINUTES, help="Minutes the agent may explore before it must record and finish. 0 for no limit."),
    kind: str = typer.Option(None, help="feature or fix; sets what the agent emphasises. Read from the MR text when omitted."),
    state: Path = typer.Option(Path("state"), help="Directory for what carries across runs (operating notes)."),
    no_notes: bool = typer.Option(False, help="Neither read nor write operating notes in this run."),
    keep_container: bool = typer.Option(False, help="Leave the container running for debugging."),
) -> None:
    """Verify one task in a fresh container and write report.md."""
    from attest.runner import run as run_once

    product = ProductProfile.load(profile)
    if bool(task) == bool(mr_description):
        raise typer.BadParameter("give exactly one of --task and --mr-description")
    job = VerificationTask.load(task) if task else VerificationTask.from_mr_description(
        mr_description.read_text(encoding="utf-8"))
    if repo or head or patch or kind:
        job = VerificationTask.model_validate({
            **job.model_dump(),
            "repo": repo or job.repo,
            "head": head or job.head,
            "patch": str(patch) if patch else job.patch,
            "kind": kind or job.kind,
        })
    run_id = f"{product.name}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex}"
    run_dir = out / run_id
    manifest = run_once(product, job, _model(), run_dir, run_id, max_steps=max_steps, max_minutes=max_minutes,
                        keep_container=keep_container, state_dir=None if no_notes else state)
    typer.echo(f"verdict: {describe(manifest['verdict'])}\nreport:  {run_dir / 'report.md'}")
    raise typer.Exit(EXIT_CODES[manifest["verdict"]])


@app.command()
def serve(
    runs: Path = typer.Option(Path("runs"), help="Directory that holds the run folders."),
    port: int = typer.Option(8787),
    host: str = typer.Option("127.0.0.1", help="Keep loopback: the UI has no login."),
) -> None:
    """Web UI: the list of runs, each report, and a live view of runs in progress."""
    from attest.web import serve as serve_ui

    runs.mkdir(parents=True, exist_ok=True)
    typer.echo(f"Attest UI: http://{host}:{port}")
    serve_ui(runs.resolve(), host, port)


@app.command("check-profile")
def check_profile(profile: Path, task: Path = typer.Option(None)) -> None:
    """Parse a profile (and a task) and print what was loaded. Starts nothing."""
    product = ProductProfile.load(profile)
    typer.echo(f"profile {product.name}: image={product.container.image} rules={[r.name for r in product.update.rules]}")
    if task:
        job = VerificationTask.load(task)
        typer.echo(f"task {job.title!r}: criteria={[c.id for c in job.criteria]}")


if __name__ == "__main__":
    app()
