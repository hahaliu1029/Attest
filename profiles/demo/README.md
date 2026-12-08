# Task queue demo

The demo is a small Python web app with four synthetic tasks. Its web page and
JSON API display the same task queue. The base image groups tasks from high to
low priority and uses fixture order within each group. The change under test
sorts tasks with equal priority by ascending task ID.

Run the commands from the Attest repository root after setting up Docker, pi,
and your model as described in the [Attest quickstart](../../README.md).

```sh
sh profiles/demo/image/build.sh
uv run attest check-profile profiles/demo/profile.yaml --task profiles/demo/tasks/priority-order.yaml
```

Run the fix. The expected verdict is `passed` (exit code 0). The task order in
both views is TASK-101, TASK-104, TASK-103, TASK-102.

```sh
uv run attest run \
  --profile profiles/demo/profile.yaml \
  --task profiles/demo/tasks/priority-order.yaml \
  --patch profiles/demo/drills/priority-order-fix.patch \
  --out runs/demo --no-notes
```

Run the regression against a fresh container from the same image. This patch
fixes the tie but reverses the priority groups. The expected verdict is `failed`
(exit code 1). The task order is TASK-102, TASK-103, TASK-101, TASK-104.

```sh
uv run attest run \
  --profile profiles/demo/profile.yaml \
  --task profiles/demo/tasks/priority-order.yaml \
  --patch profiles/demo/drills/priority-order-regression.patch \
  --out runs/demo --no-notes
```

The first image build downloads Chromium and other public runtime dependencies.
Set `ATTEST_DEMO_DEBIAN_MIRROR` to an HTTPS mirror origin if you need another
mirror. It must serve both `/debian` and `/debian-security`.

Each run writes `report.md` and its evidence inside `runs/demo/`. Run
`uv run attest serve --runs runs/demo` and open `http://127.0.0.1:8787` to view
the runs. The app routes at `http://127.0.0.1:8000/` and `/api/tasks` are inside
the run container.

The demo's route tests use the Python standard library. They exercise the
base app without Docker or a model.

```sh
uv run python -m unittest discover -s profiles/demo/tests
```
