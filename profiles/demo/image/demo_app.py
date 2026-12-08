"""A tiny task queue with synthetic data for the Attest demo."""

import json
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


TASKS = (
    {"id": "TASK-104", "title": "Restore export jobs", "priority": "high"},
    {"id": "TASK-102", "title": "Refresh test data", "priority": "low"},
    {"id": "TASK-101", "title": "Investigate a failed import", "priority": "high"},
    {"id": "TASK-103", "title": "Review the weekly report", "priority": "medium"},
)
PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def ordered_tasks():
    return sorted(TASKS, key=lambda task: PRIORITY_ORDER[task["priority"]])


def task_page():
    rows = "\n".join(
        f'<tr><td>{escape(task["id"])}</td><td>{escape(task["title"])}</td>'
        f'<td>{escape(task["priority"].capitalize())}</td></tr>'
        for task in ordered_tasks()
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Task queue</title>
  <style>
    body {{ color: #1a2b41; background: #f6f8fb; font: 1rem system-ui, sans-serif; margin: 0; }}
    main {{ max-width: 44rem; margin: 3rem auto; padding: 0 1rem; }}
    h1 {{ margin: 0 0 1.25rem; }}
    table {{ width: 100%; border-collapse: collapse; background: white; }}
    th, td {{ padding: 0.75rem; border-bottom: 1px solid #ccd4df; text-align: left; }}
    th {{ color: #324c66; background: #e9eef5; }}
  </style>
</head>
<body>
  <main>
    <h1>Task queue</h1>
    <table>
      <thead><tr><th scope="col">Task ID</th><th scope="col">Task</th><th scope="col">Priority</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </main>
</body>
</html>
""".encode("utf-8")


def response_for(path):
    if path == "/":
        return HTTPStatus.OK, "text/html; charset=utf-8", task_page()
    if path == "/api/tasks":
        return HTTPStatus.OK, "application/json", json.dumps(ordered_tasks()).encode("utf-8")
    if path == "/healthz":
        return HTTPStatus.OK, "application/json", b'{"status":"ok"}'
    return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"Not found\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, content_type, body = response_for(urlsplit(self.path).path)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8000), Handler) as server:
        server.serve_forever()
