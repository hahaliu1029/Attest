# Contributing

Install the Python dependencies with `uv sync --locked` and run `uv run pytest`.
Install the Node dependencies in `pi/` if your change needs a live agent.

- The Python runner, tool bridge, evidence store, report and UI are in `attest/`.
- The pi extension and its dependency lock are in `pi/`.
- The common Docker layer and tool service are in `runtime/`.
- The standalone example is in `profiles/demo/`.

For a behavior change, add a test that fails before the fix, then run the relevant tests.
Use synthetic fixtures. When changing the full run flow, verify it with the demo and record
the actual result and evidence. Keep run directories, local notes, API keys, private product
inputs, and private merge request material out of contributions.
