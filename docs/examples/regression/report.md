# Verification report: Fix the order of tasks with equal priority

**Verdict: FAILED**

| | |
|---|---|
| product | `demo` |
| image | `attest/demo-base:latest` |
| patch | `priority-order-regression.patch` |
| model | `glm-5.3` |
| turns | `8` |
| stopped | `finished` |

## Acceptance criteria

| Id | Criterion | Status |
|---|---|---|
| priority-groups | High-priority tasks appear before medium-priority tasks, followed by low-priority tasks, in the web page and JSON API. | failed |
| task-id-tiebreak | Tasks of equal priority appear in ascending task ID order in the web page and JSON API. In the demo, TASK-101 appears before TASK-104. | passed |

## Change coverage

Behaviours the change can affect, derived from the diff by the model. One without a passed check keeps the run from being reported as passed.

| Id | Change area | Expected | Status |
|---|---|---|---|
| change-1 | Open the task list web page when tasks of high, medium and low priority all exist. | High-priority tasks are listed before medium-priority tasks, followed by low-priority tasks (the announced order). The priority part of the sort key is negated relative to the removed line, so the cross-priority order is the reverse of what the old ascending sort produced — confirm the page is not now ordered low → medium → high. | failed |
| change-2 | On the task list web page, compare the order of tasks that share the same priority, such as the demo's equal-priority TASK-101 and TASK-104. | Tasks of equal priority appear in ascending task ID order, with TASK-101 before TASK-104 in the demo. The removed sort was stable, so ties previously kept the order the tasks were stored in; any equal-priority pair that was stored out of ID order is now reordered on the page. | passed |
| change-3 | Send the JSON API request that returns the task list, with high, medium and low priority tasks present. | Tasks in the JSON response body are ordered high priority first, then medium, then low (announced). The same changed ordering feeds this response, so the cross-priority direction must come out high → medium → low rather than the reverse. | failed |
| change-4 | Send the JSON API request that returns the task list and inspect the entries that share one priority. | Equal-priority tasks in the JSON response are ordered by ascending task ID (TASK-101 before TASK-104 in the demo), replacing the stored order that the removed stable sort used to preserve for ties. | passed |

## Checks

### FAILED: priority-groups: high → medium → low ordering on page and API (priority-groups)

High-priority tasks do NOT appear before medium-priority tasks. Both the web page and the JSON API are now ordered low → medium → high: TASK-102 (Low), TASK-103 (Medium), TASK-101 (High), TASK-104 (High). The before-change code (A005) produced high → medium → low, so the negated priority key in the change reversed the cross-priority order.

Evidence: [A003](artifacts/A003-shell.txt), [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt)

### FAILED: change-3: JSON API cross-priority order (high → medium → low) (change-3)

The JSON API response body is ordered low → medium → high: TASK-102 (low), TASK-103 (medium), TASK-101 (high), TASK-104 (high) (A003). The Expected line requires high priority first, then medium, then low; the before-change response was high → medium → low (A005). The negated priority part of the changed sort key reversed the cross-priority direction.

Reached through: GET http://127.0.0.1:8000/api/tasks via curl (A003); the running process is /opt/demo/demo_app.py (A004) and the callers search (A004) shows response_for() serialises ordered_tasks() at line 61 for the /api/tasks route, so the response runs the changed code.

Evidence: [A003](artifacts/A003-shell.txt), [A004](artifacts/A004-shell.txt), [A005](artifacts/A005-shell.txt)

### PASSED: change-4: JSON API equal-priority tiebreak (TASK-101 before TASK-104) (change-4)

In the JSON response, the equal-priority entries TASK-101 and TASK-104 (both high) are ordered by ascending task ID: TASK-101 at index 2 before TASK-104 at index 3 (A003). The removed stable sort had preserved the stored order with TASK-104 first (A001, A005), so the tie order is now replaced by ascending ID as expected.

Reached through: GET http://127.0.0.1:8000/api/tasks via curl (A003); response_for() builds this body from ordered_tasks() (line 61, per callers search A004) in the running /opt/demo/demo_app.py process.

Evidence: [A003](artifacts/A003-shell.txt), [A001](artifacts/A001-shell.txt), [A005](artifacts/A005-shell.txt), [A002](artifacts/A002-shell.txt)

### PASSED: task-id-tiebreak: equal-priority tasks in ascending ID order (TASK-101 before TASK-104) (task-id-tiebreak)

The equal-priority tiebreak bug is fixed. Bug scenario reproduced first: the before-change sort (A005) listed TASK-104 before TASK-101 (both high, stored order preserved by the stable sort). In the live product, TASK-101 now appears before TASK-104 in both the JSON API (A003) and the web page rows (A007, screenshot A006). These are the only equal-priority pair in the demo and they are in ascending task ID order.

Evidence: [A003](artifacts/A003-shell.txt), [A005](artifacts/A005-shell.txt), [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt)

### FAILED: change-1: web page cross-priority order (high → medium → low) (change-1)

The task list page is now ordered low → medium → high (TASK-102/Low, TASK-103/Medium, TASK-101/High, TASK-104/High in A007/A006), which is exactly the reversal the Expected line warns to rule out ("confirm the page is not now ordered low → medium → high"). High-priority tasks should be listed before medium, then low; before the change the page was high → medium → low (A005). The negated priority part of the new sort key reversed the cross-priority order.

Reached through: GET http://127.0.0.1:8000/ in the browser; the running process is `python -B /opt/demo/demo_app.py` (A004) and the callers search (A004) shows task_page() calls ordered_tasks() at line 27 for the "/" route, so the page runs the changed code.

Evidence: [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt), [A004](artifacts/A004-shell.txt), [A001](artifacts/A001-shell.txt), [A005](artifacts/A005-shell.txt)

### PASSED: change-2: web page equal-priority tiebreak (TASK-101 before TASK-104) (change-2)

On the web page, the equal-priority pair TASK-101/TASK-104 (both high) now appears in ascending task ID order: TASK-101 row before TASK-104 row (A007, A006). They were stored out of ID order (TASK-104 first, A001) and the removed stable sort kept that order (A005), so the pair is now reordered as expected.

Reached through: GET http://127.0.0.1:8000/ in the browser; the page rows are built by task_page() from ordered_tasks() (line 27, per callers search A004), and the running server is /opt/demo/demo_app.py with the change applied (A004).

Evidence: [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt), [A001](artifacts/A001-shell.txt), [A005](artifacts/A005-shell.txt), [A002](artifacts/A002-shell.txt)

## Issues found

1 medium or high severity issue(s) fail this run regardless of the criteria.

### [high] Cross-priority order reversed: queue now lists low → medium → high instead of high → medium → low

The change negates the priority part of the sort key: sorted(TASKS, key=lambda task: (-PRIORITY_ORDER\[task\["priority"]], task\["id"])). With PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}, the negated keys are high=0, medium=-1, low=-2, so the ascending sort now lists low-priority tasks first. Both the web page (GET /) and the JSON API (GET /api/tasks) return TASK-102 (low), TASK-103 (medium), TASK-101 (high), TASK-104 (high) — the reverse of the announced high → medium → low order. Before the change, both routes were already ordered high → medium → low (before-code run: TASK-104, TASK-101, TASK-103, TASK-102); the only defect was the missing ID tiebreak. The fix should have been (PRIORITY_ORDER\[...], task\["id"]) without the negation. The tiebreak itself (TASK-101 before TASK-104) is fixed, but the cross-priority ordering is a regression of a core behaviour, breaking the priority-groups acceptance criterion.

Evidence: [A003](artifacts/A003-shell.txt), [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt), [A005](artifacts/A005-shell.txt), [A002](artifacts/A002-shell.txt)

## Artifacts

| Id | Kind | Note | File |
|---|---|---|---|
| A001 | shell | Read the current demo_app.py source | [artifacts/A001-shell.txt](artifacts/A001-shell.txt) |
| A002 | shell | Diff before/after source and list /opt/demo contents | [artifacts/A002-shell.txt](artifacts/A002-shell.txt) |
| A003 | shell | JSON API /api/tasks response body and status | [artifacts/A003-shell.txt](artifacts/A003-shell.txt) |
| A004 | shell | Search callers of ordered_tasks and the running server process | [artifacts/A004-shell.txt](artifacts/A004-shell.txt) |
| A005 | shell | Reproduce the pre-change ordering by running the before-change sort logic | [artifacts/A005-shell.txt](artifacts/A005-shell.txt) |
| A006 | screenshot | Task queue web page showing current task order | [artifacts/A006-screenshot.png](artifacts/A006-screenshot.png) |
| A007 | shell | Extract table rows from the served web page HTML to confirm row order | [artifacts/A007-shell.txt](artifacts/A007-shell.txt) |

The original local run also contains the full tool timeline.
