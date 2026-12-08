# Attest

English | [简体中文](README.zh-CN.md)

Attest checks a code change in a disposable Docker container. It starts from a product image,
applies the change, and asks a model to verify it against the acceptance criteria. The model
can exercise the UI and API and inspect logs or the database. Attest records the checks and
links the verdict to evidence.

[Watch the project introduction (Chinese, MP4)](docs/examples/video_v1.mp4)

## Try the demo

Use Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), Node.js 22.19 or newer, a running
Docker Engine or Docker Desktop, and an OpenAI-compatible model that supports tool calls.
Run these commands from the source checkout:

```sh
uv sync --locked
(cd pi && npm ci)
uv run attest check-profile profiles/demo/profile.yaml --task profiles/demo/tasks/priority-order.yaml
sh profiles/demo/image/build.sh
```

The demo is a small task queue with four synthetic records. Its API and UI should show high
priority first and sort tied tasks by ID.

Set `ATTEST_LLM_MODEL` to your model ID. For OpenAI, set `ATTEST_LLM_API_KEY` or
`OPENAI_API_KEY` in your shell. For another provider or a local server, also set
`ATTEST_LLM_BASE_URL` to its API base URL, including `/v1` where required. Supply a key
if that endpoint requires one. Keep keys in your environment.

```sh
uv run attest run --profile profiles/demo/profile.yaml \
  --task profiles/demo/tasks/priority-order.yaml \
  --patch profiles/demo/drills/priority-order-fix.patch --no-notes
```

The fix orders tasks correctly. Repeat the run with the regression patch to see how evidence
of reversed priorities appears in a report. The regression should produce `failed` and exit
with code 1.

```sh
uv run attest run --profile profiles/demo/profile.yaml \
  --task profiles/demo/tasks/priority-order.yaml \
  --patch profiles/demo/drills/priority-order-regression.patch --no-notes
```

Each run prints the path to its `report.md`. Use `uv run attest serve` to open the run ledger
at [localhost:8787](http://127.0.0.1:8787). The local UI shows reports and evidence and can
display the browser during a run. It has no login. Keep the listener on loopback.

The demo was verified with Docker and GLM-5.3. The
[fix report](docs/examples/fix/report.md) passed, and the
[regression report](docs/examples/regression/report.md) recorded the incorrect priority
order. Both reports link to the API evidence and a screenshot from that run.

## Verify your product

Start with the [product integration guide](docs/adapting-a-product.md). You supply a product
image and a YAML profile that describes how to start, update, and check it. Give Attest a local
checkout and a commit, or a patch. Put the acceptance criteria in a task file or pass the
merge request description with `--mr-description`.

Attest reports the following verdicts:

| Exit | Verdict | Meaning |
| --- | --- | --- |
| 0 | `passed` | The checks met the authored criteria and covered the affected behavior. |
| 1 | `failed` | A check failed or the run found a qualifying issue. |
| 2 | `incomplete` | Required checks or change coverage are missing. |
| 3 | `error` | Attest could not complete the run. |
| 4 | `unconfirmed` | The checks passed on criteria proposed by the model. The acceptance criteria still need confirmation. |

Attest is an advisory tool. The configured model receives the relevant diff, task text, and tool
results during verification. The local `runs/` directory may contain source excerpts, logs, and
screenshots. See [Security](SECURITY.md) for the trust boundary and sharing guidance.

## Development

Run `uv run pytest` for the Python unit suite. See [Contributing](CONTRIBUTING.md) for the
source layout and verification workflow. [LICENSE](LICENSE) and [NOTICE](NOTICE) describe
the license and third-party components.
