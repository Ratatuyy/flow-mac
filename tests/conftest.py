import os

import tempfile

_test_home = tempfile.TemporaryDirectory(prefix="flow-tests-")
os.environ["FLOW_HOME"] = _test_home.name

import pytest


@pytest.fixture
def source_server(tmp_path):
    import functools
    import http.server
    import threading

    (tmp_path / "file.bin").write_bytes(b"Flow payload" * 1000)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/file.bin"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def isolated_db(monkeypatch, request):
    from flow.sizes import selected_size

    def synthetic_size(item, options, **kwargs):
        value, approximate = selected_size(item)
        return {"bytes": value, "approximate": approximate}

    monkeypatch.setattr("flow.drive_upload.remote_config", lambda dest: None)
    monkeypatch.setattr("flow.ui.size_details", synthetic_size)
    monkeypatch.setattr("flow.ui.capacity_snapshot", lambda *a: {"mac": 100 * 1024**3, "external": [],
                                                                "cloud_state": "none"})
    monkeypatch.setattr("flow.services.stop_service", lambda *a, **kw: None)
    monkeypatch.setattr("flow.services.ensure_worker", lambda *a, **kw: None)
    monkeypatch.setattr("flow.services.install_service", lambda *a, **kw: None)
    from flow.db import Database
    from flow.config import HOME, DEFAULTS
    from flow.worker import STOP

    db = Database()
    with db.connect() as c:
        for table in ("jobs", "events", "media", "playlists", "youtube_views", "settings", "queue_members", "removals", "job_parts"):
            c.execute("DELETE FROM " + table)
    db.set_setting(
        "config",
        {
            **DEFAULTS,
            "temp_dir": str(HOME / "staging" / request.node.name),
            "notifications": False,
            "background": False,
            "min_free_gib": 1,
            "temp_limit_gib": 2,
        },
    )
    STOP.clear()
    yield
    STOP.clear()
