# Verification report: Fix the order of tasks with equal priority

**Verdict: PASSED**

| | |
|---|---|
| product | `demo` |
| image | `attest/demo-base:latest` |
| patch | `priority-order-fix.patch` |
| model | `glm-5.3` |
| turns | `9` |
| stopped | `finished` |

## Acceptance criteria

| Id | Criterion | Status |
|---|---|---|
| priority-groups | High-priority tasks appear before medium-priority tasks, followed by low-priority tasks, in the web page and JSON API. | passed |
| task-id-tiebreak | Tasks of equal priority appear in ascending task ID order in the web page and JSON API. In the demo, TASK-101 appears before TASK-104. | passed |

## Change coverage

Behaviours the change can affect, derived from the diff by the model. One without a passed check keeps the run from being reported as passed.

| Id | Change area | Expected | Status |
|---|---|---|---|
| change-1 | Open the web page that lists the task queue. | High-priority tasks appear before medium-priority tasks, then low-priority tasks, and within the same priority the tasks appear in ascending task ID order (in the demo, TASK-101 before TASK-104). | passed |
| change-2 | Request the task list from the JSON API endpoint. | The tasks in the response are ordered high to low priority, and tasks of equal priority appear in ascending task ID order, matching the order shown on the web page. | passed |
| change-3 | Look at a group of equal-priority tasks on the page or in the API response whose order in the underlying task data is not ascending by task ID. | They are shown in ascending task ID order; the old behaviour, where equal-priority tasks kept their stored/insertion order because the sort used only the priority key, no longer happens. | passed |
| change-4 | Check tasks across different priority tiers (high, medium, low) on the page and the JSON API. | The primary ordering by priority from the removed sort key is unchanged: no medium- or low-priority task appears before a high-priority one, and no low-priority task before a medium-priority one. | passed |

## Checks

### PASSED: High before medium before low priority in web page and JSON API (priority-groups)

In both the web page and the JSON API, the two high-priority tasks (TASK-101, TASK-104) come first, followed by the medium task (TASK-103), then the low task (TASK-102).

Reached through: GET http://127.0.0.1:8000/ (page, A006) and GET http://127.0.0.1:8000/api/tasks (A007); both routes call ordered_tasks, the changed function (caller search A005, source A001), and the running server process executes /opt/demo/demo_app.py (A003)

Evidence: [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt)

### PASSED: Equal-priority tasks in ascending task ID order; TASK-101 before TASK-104 (task-id-tiebreak)

The only equal-priority group (high: TASK-101, TASK-104) appears in ascending task ID order in both the page table and the API array; TASK-101 appears before TASK-104. The pre-change code produced TASK-104 before TASK-101 (A004), so the tiebreak is the new behaviour.

Reached through: GET / (page) and GET /api/tasks, both served by ordered_tasks (A005) in the running /opt/demo/demo_app.py process (A003)

Evidence: [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt), [A004](artifacts/A004-shell.txt)

### PASSED: Web page shows tiers high>medium>low and ascending IDs within each tier (change-1)

Web page table rows read TASK-101 (High), TASK-104 (High), TASK-103 (Medium), TASK-102 (Low): high before medium before low, and within the high group ascending task ID order with TASK-101 before TASK-104.

Reached through: Opened http://127.0.0.1:8000/ in the browser; the page is rendered by task_page(), which iterates ordered_tasks() (A005, A001), and the live server runs /opt/demo/demo_app.py, the changed file (A003)

Evidence: [A006](artifacts/A006-screenshot.png), [A005](artifacts/A005-shell.txt), [A003](artifacts/A003-shell.txt), [A001](artifacts/A001-shell.txt)

### PASSED: JSON API task order matches page: priority tiers and ID tiebreak (change-2)

The JSON array is ordered TASK-101 (high), TASK-104 (high), TASK-103 (medium), TASK-102 (low) — high to low priority with ascending IDs in the equal-priority group — exactly the order shown on the web page (A006).

Reached through: GET http://127.0.0.1:8000/api/tasks; response_for serialises ordered_tasks() for this route (A005), running from /opt/demo/demo_app.py (A003)

Evidence: [A007](artifacts/A007-shell.txt), [A006](artifacts/A006-screenshot.png), [A005](artifacts/A005-shell.txt), [A003](artifacts/A003-shell.txt)

### PASSED: Equal-priority group stored out of ID order now rendered ascending; old behaviour gone (change-3)

The stored high-priority group order is TASK-104, TASK-101 (not ascending). The pre-change sort (priority key only) reproduced the bug: TASK-104 before TASK-101. The live page and API now list TASK-101 before TASK-104, so the old stored/insertion-order behaviour no longer occurs.

Reached through: Reproduced the old behaviour by executing the pre-change ordered_tasks from /tmp/attest-before/demo_app.py against the same TASKS data (A004); then exercised the live changed code through both entry points, the page (A006) and /api/tasks (A007)

Evidence: [A004](artifacts/A004-shell.txt), [A001](artifacts/A001-shell.txt), [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt)

### PASSED: Cross-tier ordering unchanged: no medium/low before high, no low before medium (change-4)

Primary tier ordering is unchanged: in both the page and the API, no medium- or low-priority task precedes a high-priority one (medium TASK-103 comes after both high tasks) and the low task TASK-102 comes after the medium task. This matches the pre-change tier order (A004: high, high, medium, low); only the ordering inside the high group changed.

Reached through: Compared live output of both routes that run the changed code — page (A006) and /api/tasks (A007) — with the pre-change ordering computed from /tmp/attest-before/demo_app.py (A004)

Evidence: [A006](artifacts/A006-screenshot.png), [A007](artifacts/A007-shell.txt), [A004](artifacts/A004-shell.txt)

## Issues found

None recorded.

## Artifacts

| Id | Kind | Note | File |
|---|---|---|---|
| A001 | shell | Product source with the change applied | [artifacts/A001-shell.txt](artifacts/A001-shell.txt) |
| A002 | shell | Diff between before-version and deployed version | [artifacts/A002-shell.txt](artifacts/A002-shell.txt) |
| A003 | shell | Running server process serving the app on port 8000 | [artifacts/A003-shell.txt](artifacts/A003-shell.txt) |
| A004 | shell | Bug reproduced: pre-change ordered_tasks output (old code, priority key only) against the same TASKS data | [artifacts/A004-shell.txt](artifacts/A004-shell.txt) |
| A005 | shell | Caller search: ordered_tasks is called by task_page (route /) and response_for (route /api/tasks); Handler.do_GET is the entry point for both | [artifacts/A005-shell.txt](artifacts/A005-shell.txt) |
| A006 | screenshot | Task queue web page: high (TASK-101, TASK-104), medium (TASK-103), low (TASK-102), ascending IDs within high group | [artifacts/A006-screenshot.png](artifacts/A006-screenshot.png) |
| A007 | shell | JSON API GET /api/tasks response with full task order | [artifacts/A007-shell.txt](artifacts/A007-shell.txt) |
| A008 | shell | Neighbouring routes unaffected: /healthz still 200, unknown path still 404 | [artifacts/A008-shell.txt](artifacts/A008-shell.txt) |

The original local run also contains the full tool timeline.
