import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ctxvault import board, db, mesh, permissions
from ctxvault.turso import Turso


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CTXVAULT_ACCOUNT", raising=False)


class FakeTurso(BaseHTTPRequestHandler):
    """Implements the documented /v2/pipeline execute shape on top of sqlite3 (protocol check, not real Turso)."""
    store = None
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer tok" or self.path != "/v2/pipeline":
            self.send_response(401); self.end_headers(); return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        results = []
        with self.lock:
            for r in body["requests"]:
                if r["type"] == "close":
                    results.append({"type": "ok", "response": {"type": "close"}}); continue
                args = []
                for a in r["stmt"]["args"]:
                    args.append(None if a["type"] == "null" else int(a["value"]) if a["type"] == "integer"
                                else float(a["value"]) if a["type"] == "float" else a["value"])
                cur = self.store.execute(r["stmt"]["sql"], args)
                rows = []
                for row in cur.fetchall():
                    cells = []
                    for v in row:
                        cells.append({"type": "null"} if v is None else {"type": "integer", "value": str(v)} if isinstance(v, int)
                                     else {"type": "float", "value": v} if isinstance(v, float) else {"type": "text", "value": v})
                    rows.append(cells)
                results.append({"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": rows}}})
            self.store.commit()
        out = json.dumps({"baton": None, "results": results}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


@pytest.fixture
def turso_url():
    FakeTurso.store = sqlite3.connect(":memory:", check_same_thread=False)
    srv = HTTPServer(("127.0.0.1", 0), FakeTurso)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_turso_needs_network_grant(turso_url):
    with pytest.raises(permissions.PermissionDenied):
        Turso(turso_url, "tok", interactive=False)


def test_turso_two_devices_converge(turso_url, tmp_path, monkeypatch):
    permissions.grant("network", "127.0.0.1")
    a = db.connect()
    keep = db.save_memory(a, "Alpha", "written on device one")
    gone = db.save_memory(a, "Doomed", "will be forgotten")
    db.add_conversation(a, "c1", "chat"); db.add_message(a, "c1", "user", "hello from one")
    ta = Turso(turso_url, "tok", interactive=False)
    assert ta.push(a) > 0

    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "dev2"))
    permissions.grant("network", "127.0.0.1")
    b = db.connect()
    tb = Turso(turso_url, "tok", interactive=False)
    tb.sync(b)
    assert db.search_memories(b, "device") and db.search_messages(b, "hello")
    db.forget(b, gone)
    db.save_memory(b, "Beta", "written on device two")
    tb.sync(b)

    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    ta.sync(a)
    assert db.search_memories(a, "two") and not db.search_memories(a, "forgotten")
    ta.sync(a)  # idempotent
    assert db.stats(a)["messages"] == 1


def test_turso_encrypted_payloads(turso_url, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setenv("CTXVAULT_TURSO_ENCRYPT", "1"); monkeypatch.setenv("CTXVAULT_PASSPHRASE", "pw")
    permissions.grant("network", "127.0.0.1")
    c = db.connect()
    db.save_memory(c, "Secretish", "plaintext must not reach the cloud")
    Turso(turso_url, "tok", interactive=False).push(c)
    raw = " ".join(r[0] for r in FakeTurso.store.execute("SELECT payload FROM ctxvault_rows"))
    assert "plaintext" not in raw and "enc:" in raw


def test_turso_bad_token(turso_url):
    permissions.grant("network", "127.0.0.1")
    with pytest.raises(OSError):
        Turso(turso_url, "wrong", interactive=False).push(db.connect())


class FakeLLM:
    def __init__(self, plan):
        self.plan, self.calls = plan, []

    def __call__(self, prompt, model):
        self.calls.append(prompt)
        if "decide whether a task can be split" in prompt:
            return "sure: " + json.dumps(self.plan)
        return "result for: " + prompt[-30:]


def S(id, files, tok=3000):
    return {"id": id, "goal": f"do {id}", "files": files, "depends_on": [], "est_tokens": tok}


def test_mesh_splits_when_gate_passes():
    c = db.connect()
    llm = FakeLLM({"divisible": True, "subtasks": [S("a", ["a.py"]), S("b", ["b.py"]), S("c", ["c.py"])]})
    r = mesh.run(c, "build three modules", llm=llm)
    assert r["mode"] == "parallel" and r["decision"]["split"]
    assert len(llm.calls) == 1 + 3 + 1                      # planner + 3 workers + reviewer
    assert len([t for t in board.list_tasks(c) if t["status"] == "done"]) >= 4
    assert len(board.read_inbox(c, "mesh")) == 3


def test_mesh_defaults_to_single_agent():
    c = db.connect()
    for plan in ({"divisible": False}, "garbage", {"divisible": True, "subtasks": [S("a", ["x"]), S("b", ["x"])]}):
        llm = FakeLLM(plan) if isinstance(plan, dict) else (lambda p, m: "not json at all")
        r = mesh.run(c, f"task {plan}", llm=llm)
        assert r["mode"] == "single" and not r["decision"]["split"]


def test_mesh_network_needs_grant(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    with pytest.raises(permissions.PermissionDenied):
        mesh.openrouter_llm("hi", "m", interactive=False)
