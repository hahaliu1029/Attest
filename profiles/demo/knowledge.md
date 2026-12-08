The demo serves a task queue at `http://127.0.0.1:8000/` inside the container.
It uses four synthetic tasks. It has no login or external services.

`GET http://127.0.0.1:8000/api/tasks` returns a JSON array of tasks with `id`,
`title`, and `priority` fields. The web page displays each task in a table row.
The application is in `/opt/demo/demo_app.py`. The `Handler` sends the output of
`response_for`, which calls the same `ordered_tasks` function for both routes.

Save a browser screenshot of the queue for the page evidence. For the API
evidence, save the output of a request to `/api/tasks` with a shell evidence note.
