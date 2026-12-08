import json
import os

from attest.web import LIVE_FILE, find_runs, handle


def _finished(root, name, verdict="passed", title="List loads"):
    run = root / name
    (run / "artifacts").mkdir(parents=True)
    (run / "artifacts" / "A001-screenshot.png").write_bytes(b"png")
    (run / "artifacts" / "A002-shell.txt").write_text("<script>x</script>")
    (run / "timeline.jsonl").write_text(
        json.dumps({"t": 10, "event": "tool", "name": "shell", "args": {"command": "ls"}, "result": "<b>out</b>"}) + "\n"
        + json.dumps({"t": 75, "event": "check", "status": "passed", "title": "List loads"}) + "\n{broken"
    )
    (run / "manifest.json").write_text(json.dumps({
        "task": {"title": title}, "verdict": verdict, "error": None,
        "criteria": [{"id": "a", "text": "A <i>works</i>", "inferred": True, "status": "passed"}],
        "checks": [{"title": "List loads", "status": "passed", "summary": "ok", "evidence": ["A001", "A002"], "criterion_id": "a"}],
        "issues": [{"severity": "medium", "title": "Blank column", "detail": "d", "evidence": []}],
        "artifacts": [{"id": "A001", "kind": "screenshot", "file": "artifacts/A001-screenshot.png", "note": "list"},
                      {"id": "A002", "kind": "shell", "file": "artifacts/A002-shell.txt", "note": "ls"}],
        "notes": {"product": "example-shop", "started": 100},
    }))
    return run


def _live(root, name, pid, vnc_port=None):
    run = root / name
    run.mkdir(parents=True)
    (run / "timeline.jsonl").write_text(json.dumps({"t": 5, "event": "model", "text": "Opening the list"}) + "\n")
    (run / LIVE_FILE).write_text(json.dumps({"pid": pid, "started": 200, "title": "Live task", "product": "example-shop", "vnc_port": vnc_port}))
    return run


def test_index_lists_finished_running_and_interrupted_runs(tmp_path):
    _finished(tmp_path, "batch/one", verdict="failed")
    _live(tmp_path, "two", os.getpid(), vnc_port=5999)
    _live(tmp_path, "three", pid=2**22 + 12345)  # no such process
    runs = {r.rel: r for r in find_runs(tmp_path)}
    assert runs["batch/one"].status == "failed" and runs["two"].status == "running" and runs["three"].status == "interrupted"
    assert runs["two"].vnc_port == 5999 and runs["three"].vnc_port is None
    status, _, body = handle(tmp_path, "/")
    assert status == 200 and b"/run/batch/one" in body and b"Live task" in body


def test_report_page_escapes_run_content_and_links_evidence(tmp_path):
    _finished(tmp_path, "one", title="<script>alert(1)</script>")
    status, content_type, body = handle(tmp_path, "/run/one?lang=en")
    text = body.decode()
    assert status == 200 and content_type.startswith("text/html")
    assert "<script>alert(1)</script>" not in text and "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "A &lt;i&gt;works&lt;/i&gt;" in text and "inferred" in text
    assert "/files/one/artifacts/A001-screenshot.png" in text and "<img" in text
    assert "&lt;b&gt;out&lt;/b&gt;" in text and "Blank column" in text


def test_artifacts_are_served_but_never_as_html_and_never_outside_the_root(tmp_path):
    root = tmp_path / "runs"
    _finished(root, "one")
    (tmp_path / "secret.txt").write_text("secret")
    status, content_type, body = handle(root, "/files/one/artifacts/A002-shell.txt")
    assert status == 200 and content_type.startswith("text/plain") and b"<script>" in body
    assert handle(root, "/files/one/artifacts/A001-screenshot.png")[1] == "image/png"
    assert handle(root, "/files/../secret.txt")[0] == 404
    assert handle(root, "/files/%2e%2e/secret.txt")[0] == 404
    assert handle(root, "/run/../")[0] == 404
    assert handle(root, "/static/../web.py")[0] == 404
    (tmp_path / "report.md").write_text("outside")
    (root / "one" / "report.md").symlink_to(tmp_path / "report.md")
    assert handle(root, "/files/one/report.md?lang=zh-CN")[0] == 404
    assert handle(root, "/files/%2e%2e/report.md?lang=en")[0] == 404


def test_live_page_and_polling_api(tmp_path):
    _live(tmp_path, "two", os.getpid(), vnc_port=5999)
    status, _, body = handle(tmp_path, "/run/two")
    assert status == 200 and b"novnc/core/rfb.js" in body and b"viewOnly = true" in body and b"5999" in body
    payload = json.loads(handle(tmp_path, "/api/run/two?after=0")[2])
    assert payload["status"] == "running" and payload["count"] == 1 and "Opening the list" in payload["html"]
    assert json.loads(handle(tmp_path, "/api/run/two?after=1")[2])["html"] == ""


def test_static_client_files_are_present():
    assert handle(None, "/static/app.css")[0] == 200
    assert handle(None, "/static/novnc/core/rfb.js")[1].startswith("text/javascript")


def test_ledger_api_reports_new_runs_without_a_page_reload(tmp_path):
    assert b"No runs yet" in handle(tmp_path, "/?lang=en")[2] and b"/api/runs" in handle(tmp_path, "/")[2]
    _live(tmp_path, "batch/two", os.getpid())
    payload = json.loads(handle(tmp_path, "/api/runs")[2])
    assert "Live task" in payload["ledger"] and "data-filter='running'" in payload["tally"]


def test_trace_hides_raw_content_block_dumps(tmp_path):
    from attest.web import render_event

    assert render_event({"event": "model", "t": 1, "text": "[{'type': 'reasoning', 'encrypted_content': 'gAAA'}]"}, 0) == ""
    assert "Checking the list" in render_event({"event": "model", "t": 1, "text": "Checking the list"}, 0)


def test_live_status_and_trace_share_the_run_clock(tmp_path):
    from attest.web import activity

    run = _live(tmp_path, "two", os.getpid(), vnc_port=5999)  # started at t=200
    (run / "timeline.jsonl").write_text(
        json.dumps({"t": 230, "event": "stage", "note": "product healthy"}) + "\n"
        + json.dumps({"t": 265, "event": "model", "text": "", "tool_calls": ["browser_click"]}) + "\n")
    payload = json.loads(handle(tmp_path, "/api/run/two?lang=en&after=0")[2])
    assert payload["now"] == {"label": "running browser_click", "since": 265}
    assert "00:30" in payload["html"]  # offset from the run start (200), not from the first event
    assert activity([{"event": "tool", "t": 9}], "en")["label"] == "model thinking"
    assert activity([], "en")["label"] == "starting container"


def test_live_status_tracks_the_product_update_and_model_preparation(tmp_path):
    run = _live(tmp_path, "one", os.getpid())
    events = [
        {"event": "stage", "t": 201, "note": "container started"},
        {"event": "update", "t": 207, "rule": "web"},
        {"event": "stage", "t": 280, "note": "product healthy"},
        {"event": "stage", "t": 284, "note": "logged in"},
        {"event": "intent", "t": 286, "chars": 42},
    ]
    expected = [
        ("waiting for the product", "正在等待产品就绪"),
        ("updating the product", "正在更新产品"),
        ("preparing verification", "正在准备验证"),
        ("preparing verification", "正在准备验证"),
        ("analyzing the change and criteria", "正在分析变更与验收标准"),
        ("analyzing the change and criteria", "正在分析变更与验收标准"),
        ("starting the agent", "正在启动智能体"),
    ]
    events += [{"event": "inferred_criteria", "t": 335}, {"event": "change_areas", "t": 336}]
    for index, (english, chinese) in enumerate(expected):
        (run / "timeline.jsonl").write_text("\n".join(map(json.dumps, events[: index + 1])))
        for language, label in (("en", english), ("zh-CN", chinese)):
            page = handle(tmp_path, f"/run/one?lang={language}")[2].decode()
            result = json.loads(handle(tmp_path, f"/api/run/one?lang={language}")[2])
            assert f"id='now'>{label}</span>" in page
            assert result["now"] == {"label": label, "since": events[index]["t"]}


def test_web_language_is_explicit_in_navigation_and_ledger_polling(tmp_path):
    default = handle(tmp_path, "/")[2].decode()
    assert "<html lang='zh-CN'>" in default and "暂无运行记录" in default
    assert "href='/?lang=zh-CN'" in default and "href='/?lang=en'" in default
    assert "/api/runs?lang=zh-CN" in default

    for query in ("?lang=EN", "?lang=zh", "?lang=en&lang=zh-CN", "?lang=<script>"):
        assert "<html lang='zh-CN'>" in handle(tmp_path, "/" + query)[2].decode()

    _finished(tmp_path, "batch/one")
    english = handle(tmp_path, "/?lang=en")[2].decode()
    assert "<html lang='en'>" in english and "/api/runs?lang=en" in english
    assert "href='/run/batch/one?lang=en'" in english

    payload = json.loads(handle(tmp_path, "/api/runs?lang=zh-CN")[2])
    assert "data-status='passed'" in payload["ledger"] and "href='/run/batch/one?lang=zh-CN'" in payload["ledger"]
    assert "data-filter='passed'" in payload["tally"]


def test_live_language_survives_polling(tmp_path):
    run = _live(tmp_path, "batch/two", os.getpid())
    with (run / "timeline.jsonl").open("a") as timeline:
        timeline.write(json.dumps({"event": "model", "t": 20, "tool_calls": ["browser_click"]}) + "\n")

    english = handle(tmp_path, "/run/batch/two?lang=en")[2].decode()
    assert "<html lang='en'>" in english and "/api/run/batch/two?lang=en" in english
    assert "href='/?lang=en'" in english and "href='/run/batch/two?lang=zh-CN'" in english
    assert "${api}&after=${count}" in english and "location.reload()" in english

    for language, label in (("en", "running browser_click"), ("zh-CN", "正在调用 browser_click")):
        payload = json.loads(handle(tmp_path, f"/api/run/batch/two?lang={language}&after=1")[2])
        assert payload["status"] == "running" and payload["count"] == 2 and payload["html"] == ""
        assert payload["now"]["label"] == label

    _finished(tmp_path, "batch/two")
    assert json.loads(handle(tmp_path, "/api/run/batch/two?lang=en&after=2")[2])["status"] == "passed"
    assert b"<html lang='en'>" in handle(tmp_path, "/run/batch/two?lang=en")[2]


def test_finished_report_switches_its_labels_and_keeps_the_original_narrative(tmp_path):
    run = _finished(tmp_path, "batch/one", verdict="unconfirmed", title="任务列表 <overview>")
    stored_report = b"Original Markdown\r\n"
    (run / "report.md").write_bytes(stored_report)
    manifest_bytes = (run / "manifest.json").read_bytes()

    english = handle(tmp_path, "/run/batch/one?lang=en")[2].decode()
    chinese = handle(tmp_path, "/run/batch/one?lang=zh-CN")[2].decode()
    for page in (english, chinese):
        assert "任务列表 &lt;overview&gt;" in page and "A &lt;i&gt;works&lt;/i&gt;" in page
        assert "Blank column" in page and "href='/files/batch/one/report.md'" in page
        assert "href='/files/batch/one/manifest.json'" in page
    assert "checks in this run passed; acceptance criteria pending confirmation" in english and ">Criteria<" in english
    assert "验收标准待确认" in chinese and ">验收标准<" in chinese
    assert "运行轨迹" in chinese and "证据文件" in chinese and "命令输出" in chinese
    assert "任务列表 &lt;overview&gt;" in json.loads(handle(tmp_path, "/api/runs?lang=zh-CN")[2])["ledger"]

    plain = "/files/batch/one/report.md"
    for query in ("", "?lang=zh-CN", "?lang=en", "?lang=invalid", "?lang=zh-CN&lang=en"):
        status, content_type, data = handle(tmp_path, plain + query)
        assert status == 200 and content_type.startswith("text/plain") and data == stored_report
        assert handle(tmp_path, f"/files/batch/one/manifest.json{query}")[2] == manifest_bytes
    assert (run / "report.md").read_bytes() == stored_report and (run / "manifest.json").read_bytes() == manifest_bytes


def test_live_activity_escapes_data_inside_script_and_html(tmp_path):
    run = _live(tmp_path, "one", os.getpid())
    tool = "</script><script>alert(1)</script>"
    (run / "timeline.jsonl").write_text(json.dumps({"event": "model", "t": 20, "tool_calls": [tool]}) + "\n")
    body = handle(tmp_path, "/run/one?lang=zh-CN")[2].decode()
    assert tool not in body
    assert "&lt;/script&gt;" in body and "\\u003c/script>" in body
