import json

import pytest

from ctxvault import bundle, db, ingest, permissions


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    return tmp_path


def test_save_recall_forget():
    c = db.connect()
    mid = db.save_memory(c, "Editor", "Kunal prefers neovim", "preference", ["tools"], account="A")
    assert db.search_memories(c, "neovim")[0]["id"] == mid
    assert "nothing found" == db.format_recall(db.search_memories(c, "zzzunknown"))
    assert db.forget(c, mid)
    assert db.search_memories(c, "neovim") == []


def test_update_supersedes():
    c = db.connect()
    a = db.save_memory(c, "City", "lives in Pune")
    db.save_memory(c, "City", "lives in Delhi", supersedes_id=a)
    r = db.search_memories(c, "lives")
    assert len(r) == 1 and "Delhi" in r[0]["body"]


def test_secret_blocked():
    with pytest.raises(db.SecretDetected):
        db.save_memory(db.connect(), "k", "api_key = abcdef123456")


def test_message_dedup_and_resume():
    c = db.connect()
    db.add_conversation(c, "c1", "t")
    assert db.add_message(c, "c1", "user", "hello world")
    assert not db.add_message(c, "c1", "user", "hello world")
    r = db.resume_conversation(c, query="hello")
    assert r["conv_id"] == "c1" and len(r["last_messages"]) == 1


def test_permission_denied_without_grant(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("{}")
    with pytest.raises(permissions.PermissionDenied):
        permissions.require("read", f, "t", interactive=False)
    permissions.grant("read", tmp_path)
    permissions.require("read", f, "t", interactive=False)
    assert permissions.revoke("read", tmp_path) == 1
    with pytest.raises(permissions.PermissionDenied):
        permissions.require("read", f, "t", interactive=False)


def test_grant_does_not_cover_sibling_prefix(tmp_path):
    (tmp_path / "ab").mkdir(); (tmp_path / "abc").mkdir()
    permissions.grant("read", tmp_path / "ab")
    with pytest.raises(permissions.PermissionDenied):
        permissions.require("read", tmp_path / "abc" / "f", "t", interactive=False)


@pytest.mark.parametrize("name", ["b.zip", "b.json", "b.jsonl", "b.db"])
def test_export_import_roundtrip(tmp_path, name, monkeypatch):
    c = db.connect()
    db.save_memory(c, "T", "body one", tags=["x"])
    db.add_conversation(c, "cv", "conv")
    db.add_message(c, "cv", "user", "msg one")
    permissions.grant("write", tmp_path); permissions.grant("read", tmp_path)
    bundle.export_to(c, tmp_path / name, interactive=False)
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "fresh"))
    permissions.grant("read", tmp_path)
    d = db.connect()
    bundle.import_from(d, tmp_path / name, interactive=False)
    assert db.stats(d) == {**db.stats(c), "tombstones": 0}
    assert db.search_memories(d, "body")[0]["tags"] == ["x"]
    bundle.import_from(d, tmp_path / name, interactive=False)  # idempotent
    assert db.stats(d)["messages"] == 1


def test_ingest_claude_code(tmp_path):
    f = tmp_path / "s1.jsonl"
    f.write_text("\n".join(json.dumps(o) for o in [
        {"type": "user", "message": {"role": "user", "content": "plan the vault"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok plan"}]}},
        {"type": "summary"}]))
    c = db.connect()
    with pytest.raises(permissions.PermissionDenied):
        ingest.ingest_claude_code_file(c, f, interactive=False)
    permissions.grant("read", tmp_path)
    assert ingest.ingest_claude_code_file(c, f, "A", interactive=False)["added"] == 2
    assert ingest.ingest_claude_code_file(c, f, "A", interactive=False)["added"] == 0
    assert db.search_messages(c, "plan")


def test_mcp_tools_registered():
    from ctxvault import mcp_server
    import asyncio
    names = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert {"save_memory", "recall", "resume_conversation", "export_bundle"} <= names
    assert mcp_server.save_memory("A", "stored fact") .startswith("saved")
    assert "stored fact" in mcp_server.recall("stored")


def test_dedup_and_scope():
    c = db.connect()
    a = db.save_memory(c, "Stack", "uses python sqlite and mcp for storage", scope="project", project="p1")
    with pytest.raises(db.Duplicate):
        db.save_memory(c, "stack", "something else", scope="project", project="p1")
    with pytest.raises(db.Duplicate):
        db.save_memory(c, "Other title", "uses python sqlite and mcp for storage", scope="project", project="p1")
    db.save_memory(c, "Stack", "now uses postgres", supersedes_id=a, scope="project", project="p1")
    assert db.search_memories(c, "postgres", project="p1")
    assert db.search_memories(c, "postgres", project="other") == []


def test_bootstrap_and_handoff(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "pyproject.toml").write_text("x")
    (tmp_path / "proj" / "a.py").write_text("x")
    c = db.connect()
    with pytest.raises(permissions.PermissionDenied):
        ingest.bootstrap_project(c, tmp_path / "proj", interactive=False)
    permissions.grant("read", tmp_path)
    ingest.bootstrap_project(c, tmp_path / "proj", interactive=False)
    assert "pyproject.toml" in db.handoff(c, project="proj")


def test_markdown_export(tmp_path):
    c = db.connect()
    db.save_memory(c, "T", "body")
    permissions.grant("write", tmp_path)
    assert bundle.export_markdown(c, tmp_path / "md", interactive=False) == 1


def test_sync_two_devices(tmp_path, monkeypatch):
    from ctxvault import sync
    shared = tmp_path / "shared"
    permissions.grant("write", shared); permissions.grant("read", shared)
    a = db.connect()
    ida = db.save_memory(a, "A fact", "from device alpha")
    gone = db.save_memory(a, "Old", "to be forgotten")
    monkeypatch.setattr(sync, "device_id", lambda: "alpha")
    sync.sync_folder(a, shared, interactive=False)
    # device beta
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "beta"))
    permissions.grant("write", shared); permissions.grant("read", shared)
    b = db.connect()
    monkeypatch.setattr(sync, "device_id", lambda: "beta")
    sync.sync_folder(b, shared, interactive=False)
    assert db.search_memories(b, "alpha")
    db.forget(b, gone)
    db.save_memory(b, "B fact", "from device beta")
    sync.sync_folder(b, shared, interactive=False)
    # back on alpha
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sync, "device_id", lambda: "alpha")
    sync.sync_folder(a, shared, interactive=False)
    assert db.search_memories(a, "beta") and not db.search_memories(a, "forgotten")


def test_http_auth():
    import asyncio
    from ctxvault.http_server import BearerAuth

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def call(headers):
        out = []
        async def send(m): out.append(m)
        async def recv(): return {}
        await BearerAuth(inner, "tok")({"type": "http", "path": "/mcp", "headers": headers}, recv, send)
        return out[0]["status"]
    assert asyncio.run(call([])) == 401
    assert asyncio.run(call([(b"authorization", b"Bearer wrong")])) == 401
    assert asyncio.run(call([(b"authorization", b"Bearer tok")])) == 200


def test_install_and_hooks(tmp_path, monkeypatch, capsys):
    from ctxvault import cli
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData")); monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    with pytest.raises(permissions.PermissionDenied):
        cli.install_code(interactive=False)
    permissions.grant("config", tmp_path); permissions.grant("read", tmp_path)
    p = cli.install_code(interactive=False); cli.install_code(interactive=False)  # idempotent
    cfg = json.loads(open(p).read())
    assert len(cfg["hooks"]["SessionEnd"]) == 1 and "session-end" in json.dumps(cfg)
    d = json.loads(open(cli.install_desktop(interactive=False)).read())
    assert "ctxvault" in d["mcpServers"]


def test_multi_account(monkeypatch):
    c = db.connect()
    monkeypatch.setenv("CTXVAULT_ACCOUNT", "work")
    db.add_conversation(c, "w1", "work chat", "work", "claude.ai")
    db.add_message(c, "w1", "user", "quarterly roadmap discussion", account="work")
    db.save_memory(c, "Shared", "roadmap uses sqlite", account="work")
    db.save_memory(c, "Secret plan", "roadmap salary negotiation notes", account="work", visibility="private")
    monkeypatch.setenv("CTXVAULT_ACCOUNT", "personal")
    db.add_conversation(c, "p1", "home chat", "personal", "claude.ai")
    ids = {a["account"]: a for a in db.list_accounts(c)}
    assert set(ids) == {"work", "personal"} and ids["work"]["memories"] == 2
    assert [m["title"] for m in db.search_memories(c, "roadmap")] == ["Shared"]
    assert "quarterly roadmap" in db.switch_brief(c, "work")
    assert db.list_conversations(c, "work")[0]["id"] == "w1"
    monkeypatch.setenv("CTXVAULT_ACCOUNT", "work")
    assert len(db.search_memories(c, "roadmap")) == 2
