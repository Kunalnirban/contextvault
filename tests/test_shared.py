"""One vault, many tools and accounts: identity, board claims, connectors, config edits, sync, dashboard API."""
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from ctxvault import board, bundle, cli, clients, connectors, db, identity, ingest, permissions, sync


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    for v in ("CTXVAULT_ACCOUNT", "CTXVAULT_CLIENT", "CTXVAULT_TOKEN", "CTXVAULT_PROJECT", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "CTXVAULT_PUBLIC_URL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "user"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "user" / "AppData"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "user" / ".config"))
    return tmp_path


# ---------- identity ----------
def test_switching_login_needs_no_config_edit(monkeypatch):
    identity.use("personal")
    identity.use("work", "cursor")
    assert identity.local("cursor").actor == "work/cursor" and identity.local("codex").actor == "personal/codex"
    monkeypatch.setenv("CTXVAULT_ACCOUNT", "pinned")
    assert identity.local("cursor").account == "pinned"


# ---------- board ----------
def test_claim_is_exclusive_across_processes_sharing_the_file():
    c = db.connect()
    for i in range(12):
        board.upsert_task(c, f"T{i}", f"job {i}", project="shop")
    won, errors = [], []

    def agent(name):
        try:
            own = db.connect()  # each tool has its own connection to the same file
            while t := board.claim_task(own, name, project="shop"):
                won.append((t["id"], name))
        except Exception as e:
            errors.append(e)
    ts = [threading.Thread(target=agent, args=(f"a{i}",)) for i in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not errors and len(won) == 12 and len({i for i, _ in won}) == 12


def test_claim_order_dependencies_assignment_and_expiry():
    c = db.connect()
    board.upsert_task(c, "low", "low", priority=3)
    board.upsert_task(c, "first", "first", priority=1)
    board.upsert_task(c, "after", "after", priority=0, depends_on=["first"])
    board.upsert_task(c, "his", "his", owner="work", priority=0)
    assert board.claim_task(c, "me/cursor", account="me", client="cursor")["id"] == "first"
    with pytest.raises(board.Taken, match="waiting for first"):
        board.claim_task(c, "me/cursor", "after")
    with pytest.raises(board.Taken):
        board.claim_task(c, "x/codex", "first")
    with pytest.raises(board.Taken):
        board.upsert_task(c, "first", status="done", actor="x/codex")
    assert board.claim_task(c, "work/codex", account="work", client="codex")["id"] == "his"
    board.upsert_task(c, "first", status="done", result="ok", actor="me/cursor")
    assert board.claim_task(c, "me/cursor", account="me")["id"] == "after"
    c.execute("UPDATE tasks SET lease_until=1 WHERE id='after'"); c.commit()  # its agent crashed
    assert board.claim_task(c, "x/codex", "after")["owner"] == "x/codex"
    kinds = [e["kind"] for e in board.get_task(c, "first", events=True)["events"]]
    assert {"created", "claimed", "status", "result"} <= set(kinds)


def test_broadcast_reaches_every_agent_once():
    c = db.connect()
    board.send_message(c, "*", "freeze", "no deploys", "work/cursor")
    board.send_message(c, "codex", "t", "for codex", "work/cursor")
    assert len(board.read_inbox(c, ["a/codex", "a", "codex"])) == 2
    assert board.read_inbox(c, ["a/codex", "a", "codex"]) == []
    assert len(board.read_inbox(c, ["b/qwen", "b", "qwen"])) == 1
    assert board.read_inbox(c, ["work/cursor"]) == []  # not your own broadcast


def test_old_board_is_migrated(tmp_path):
    import sqlite3
    (tmp_path / "home").mkdir()
    raw = sqlite3.connect(tmp_path / "home" / "ctxvault.db")
    raw.executescript("""CREATE TABLE tasks(id TEXT PRIMARY KEY,title TEXT,owner TEXT,status TEXT DEFAULT 'todo',depends_on TEXT DEFAULT '[]',result TEXT,updated_at REAL);
      INSERT INTO tasks VALUES('old','Old','x','doing','[]',NULL,1);
      CREATE TABLE agent_messages(id INTEGER PRIMARY KEY AUTOINCREMENT,to_agent TEXT,from_agent TEXT,topic TEXT,body TEXT,ts REAL,read INTEGER DEFAULT 0);
      INSERT INTO agent_messages(to_agent,from_agent,topic,body,ts,read) VALUES('a','b','t','seen',1,1),('a','b','t','new',1,0);""")
    raw.close()
    c = db.connect()
    assert board.get_task(c, "old")["priority"] == 2
    assert [m["body"] for m in board.read_inbox(c, "a")] == ["new"]


# ---------- sync ----------
def test_board_syncs_between_devices_through_a_folder(tmp_path, monkeypatch):
    shared = tmp_path / "shared"

    def device(name):
        monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / name))
        monkeypatch.setattr(sync, "device_id", lambda: name)
        permissions.grant("write", shared); permissions.grant("read", shared)
        return db.connect()
    a = device("alpha")
    board.upsert_task(a, "T1", "ship it", project="shop", labels=["x"], actor="work/cursor")
    board.upsert_task(a, "T2", "drop me")
    board.comment(a, "T1", "started", "work/cursor")
    board.send_message(a, "*", "hi", "from alpha", "work/cursor")
    sync.sync_folder(a, shared, interactive=False)
    b = device("beta")
    sync.sync_folder(b, shared, interactive=False)
    t = board.get_task(b, "T1", events=True)
    assert t["labels"] == ["x"] and any(e["body"] == "started" for e in t["events"])
    board.upsert_task(b, "T1", status="done", result="shipped")
    board.delete_task(b, "T2")
    sync.sync_folder(b, shared, interactive=False)
    a = device("alpha")
    for _ in range(2):  # twice: nothing doubles
        sync.sync_folder(a, shared, interactive=False)
    assert board.get_task(a, "T1")["result"] == "shipped" and board.get_task(a, "T2") is None
    assert len(board.list_messages(a)) == 1
    assert len(board.get_task(a, "T1", events=True)["events"]) == len(board.get_task(b, "T1", events=True)["events"])


def test_deletions_keep_their_original_time():
    c = db.connect()
    db.import_rows(c, {"tombstones": [{"id": "m1", "deleted_at": 123.0}]})
    assert c.execute("SELECT deleted_at FROM tombstones WHERE id='m1'").fetchone()[0] == 123.0


def test_turso_does_not_skip_a_device_that_was_offline(tmp_path, monkeypatch):
    from ctxvault.turso import Turso
    remote = {}

    def fake(self, stmts):
        out = []
        for q, a in stmts:
            if q.startswith("INSERT"):
                if remote.get((a[0], a[1]), (-1,))[0] < a[2]:
                    remote[(a[0], a[1])] = (a[2], a[3])
                out.append([])
            elif q.startswith("SELECT kind,id"):
                out.append([[k, i, v[0]] for (k, i), v in remote.items()])
            elif q.startswith("SELECT kind,payload"):
                out.append([[a[0], remote[tuple(a)][1]]])
            else:
                out.append([])
        return out
    monkeypatch.setattr(Turso, "execute_many", fake)

    def device(name):
        monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / name)); permissions.grant("network", "h")
        return db.connect(), Turso("http://h", "t", interactive=False)
    late, tl = device("late")
    db.save_memory(late, "Early", "written while offline")
    a, ta = device("a")
    time.sleep(0.02)
    db.save_memory(a, "Newer", "written later"); board.upsert_task(a, "T1", "synced task")
    ta.sync(a)
    c, tc = device("c")
    tc.sync(c)          # c has now seen the newer row
    tl.sync(late)       # the offline device arrives with an older one
    tc.sync(c)
    assert db.search_memories(c, "offline") and board.get_task(c, "T1")
    assert tc.push(c) == 0


# ---------- memory safety ----------
def test_other_accounts_private_memory_cannot_be_replaced_or_revealed():
    c = db.connect()
    mid = db.save_memory(c, "Pay", "private figure", account="a", visibility="private")
    tok = identity.bind(identity.Identity("b", "cursor"))
    try:
        with pytest.raises(ValueError):
            db.save_memory(c, "x", "y", supersedes_id=mid)
        db.save_memory(c, "Pay", "my own note")  # not reported as a duplicate of something invisible
        from ctxvault import mcp_server
    finally:
        identity.unbind(tok)
    os.environ["CTXVAULT_ACCOUNT"] = "b"
    try:
        assert mcp_server.forget(mid) == "not found"
    finally:
        del os.environ["CTXVAULT_ACCOUNT"]


def test_keys_in_transcripts_are_redacted_and_reimport_stays_idempotent():
    c = db.connect()
    db.add_conversation(c, "c")
    text = "use sk-" + "a" * 30 + " and token = get_token()"
    assert db.add_message(c, "c", "user", text) and not db.add_message(c, "c", "user", text)
    got = c.execute("SELECT content FROM messages").fetchone()[0]
    assert "aaaa" not in got and "token = get_token()" in got


def test_importing_a_database_does_not_modify_it(tmp_path):
    c = db.connect()
    db.save_memory(c, "T", "body")
    connectors.create(c, "a")
    permissions.grant("write", tmp_path); permissions.grant("read", tmp_path)
    p = tmp_path / "x.db"
    bundle.export_to(c, p, interactive=False)
    before = p.read_bytes()
    bundle.import_from(c, p, interactive=False)
    assert p.read_bytes() == before and b"token_hash" not in before


def test_chatgpt_and_codex_imports(tmp_path):
    permissions.grant("read", tmp_path)
    node = lambda role, text, parent, kids: {"message": {"author": {"role": role}, "content": {"parts": [text]}, "create_time": 5}, "parent": parent, "children": kids}
    (tmp_path / "conversations.json").write_text(json.dumps([{"title": "Plan", "conversation_id": "g1", "current_node": "c", "mapping": {
        "r": {"message": None, "parent": None, "children": ["a"]}, "a": node("user", "how to ship", "r", ["b", "c"]),
        "b": node("assistant", "discarded answer", "a", []), "c": node("assistant", "kept answer", "a", [])}}]))
    c = db.connect()
    assert ingest.import_chatgpt_export(c, tmp_path / "conversations.json", "gpt", interactive=False) == {"conversations": 1, "messages_added": 2}
    assert db.search_messages(c, "kept") and not db.search_messages(c, "discarded")
    d = tmp_path / "sessions"; d.mkdir()
    (d / "rollout-1.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"type": "session_meta", "payload": {"id": "s1", "cwd": "D:\\work\\shop"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix cart"}]}},
        {"type": "response_item", "payload": {"type": "reasoning"}}]))
    assert ingest.ingest_codex_dir(c, d, interactive=False)["messages_added"] == 1
    assert db.list_conversations(c, project="shop")[0]["title"] == "fix cart"


# ---------- tool configs ----------
@pytest.mark.parametrize("key", list(clients.CLIENTS))
def test_connect_keeps_other_settings_and_disconnect_restores(key, tmp_path):
    c = clients.CLIENTS[key]
    p = c.path(); p.parent.mkdir(parents=True, exist_ok=True)
    other = '# mine\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "o"\n\n[projects.\'D:\\a\']\ntrust = "yes"\n' if c.toml else \
        json.dumps({"keep": "é", c.root: {"other": {"command": "o"}}})
    p.write_text(other, "utf-8")
    with pytest.raises(permissions.PermissionDenied):
        clients.connect(key, interactive=False)
    assert p.read_text("utf-8") == other
    permissions.grant("config", tmp_path)
    for _ in range(2):
        clients.connect(key, "work", interactive=False)
    text = p.read_text("utf-8")
    cfg = clients._parse(c, p, text)
    servers = cfg["mcp_servers" if c.toml else c.root]
    assert set(servers) == {"other", "ctxvault"} and servers["ctxvault"]["env"]["CTXVAULT_CLIENT"] == key
    assert identity.local(key).actor == f"work/{key}"
    assert next(s for s in clients.status() if s["client"] == key)["state"] == "connected"
    assert list(p.parent.glob(p.name + ".ctxvault-*.bak"))
    clients.disconnect(key, interactive=False)
    after = clients._parse(c, p, p.read_text("utf-8"))
    assert after == clients._parse(c, p, other) and ("# mine" in p.read_text("utf-8")) == c.toml


@pytest.mark.parametrize("key,text", [("cursor", '{ // comment\n "a": 1 }'), ("antigravity", '{"mcpServers": {'), ("codex", "a = = 1")])
def test_unreadable_config_is_never_overwritten(key, text, tmp_path):
    permissions.grant("config", tmp_path)
    p = clients.CLIENTS[key].path(); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)
    with pytest.raises(ValueError, match="left untouched"):
        clients.connect(key, interactive=False)
    assert p.read_text() == text


def test_claude_settings_with_comments_are_not_wiped_by_hooks(tmp_path):
    permissions.grant("config", tmp_path); permissions.grant("read", tmp_path)
    p = tmp_path / "user" / ".claude" / "settings.json"; p.parent.mkdir(parents=True); p.write_text("{ bad")
    with pytest.raises(ValueError):
        cli.install_code(interactive=False)
    assert p.read_text() == "{ bad"


def test_empty_config_and_remote_link(tmp_path):
    permissions.grant("config", tmp_path)
    p = clients.CLIENTS["antigravity"].path(); p.parent.mkdir(parents=True); p.write_text("")
    clients.connect("antigravity", url="https://v.example/c/t/mcp", interactive=False)
    assert json.loads(p.read_text())["mcpServers"]["ctxvault"] == {"serverUrl": "https://v.example/c/t/mcp"}
    with pytest.raises(ValueError, match="Connectors"):
        clients.entry("claude-desktop", "https://x")


def test_rules_block_is_managed(tmp_path):
    permissions.grant("write", tmp_path)
    d = tmp_path / "shop"; d.mkdir(); (d / "CLAUDE.md").write_text("# Mine\n")
    clients.write_rules(d, interactive=False); clients.write_rules(d, "shop2", interactive=False)
    a, m = (d / "AGENTS.md").read_text(), (d / "CLAUDE.md").read_text()
    assert a.count("ctxvault:start") == 1 and 'project="shop2"' in a and m.startswith("# Mine\n") and not (d / "QWEN.md").exists()


def test_cli_board(capsys):
    assert not cli.main(["task", "add", "Write docs", "--project", "shop", "--priority", "1"])
    tid = capsys.readouterr().out.strip()
    assert not cli.main(["task", "claim", tid]) and not cli.main(["task", "comment", tid, "on it"])
    assert not cli.main(["task", "done", tid, "finished"])
    capsys.readouterr(); cli.main(["task", "show", tid])
    t = json.loads(capsys.readouterr().out)
    assert t["status"] == "done" and t["result"] == "finished"
    assert cli.main(["task", "set", "nope"]) == 1


def test_project_spelling_does_not_split_a_project(tmp_path):
    d = tmp_path / "Smart-home"; d.mkdir()
    permissions.grant("read", tmp_path)
    c = db.connect()
    ingest.bootstrap_project(c, d, interactive=False)
    assert [p["project"] for p in db.list_projects(c)] == ["Smart-home"]
    assert db.known_project(c, "smart-HOME") == "Smart-home" and db.known_project(c, "new") == "new"


# ---------- the real server ----------
@pytest.fixture
def server(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    log = (tmp_path / "server.log").open("w+")
    env = {**os.environ, "CTXVAULT_TOKEN": "owner-token"}
    proc = subprocess.Popen([sys.executable, "-m", "ctxvault", "serve-http", "--port", str(port)], env=env, stdout=log, stderr=log)
    from ctxvault.http_server import running
    for _ in range(150):
        if running(port):
            break
        time.sleep(0.1)
    else:
        proc.kill(); log.seek(0); raise RuntimeError(log.read())
    yield f"http://127.0.0.1:{port}", tmp_path / "server.log"
    proc.terminate(); proc.wait(10); log.close()


def http(base, path, method="GET", body=None, token="owner-token", **headers):
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": f"Bearer {token}", **headers}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


async def call(url, *calls, host=None):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url, headers={"Host": host} if host else None) as (r, w, _):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            return [init.instructions] + [(await s.call_tool(n, a)).content[0].text for n, a in calls]


async def stdio(env, *calls):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    p = StdioServerParameters(command=sys.executable, args=["-m", "ctxvault", "serve"], env={**os.environ, **env})
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        return [(await s.call_tool(n, a)).content[0].text for n, a in calls]


def test_chatgpt_link_and_local_cursor_share_everything(server):
    base, log = server
    c = db.connect()
    cid, tok = connectors.create(c, "personal", "chatgpt")
    link = connectors.link(base, tok)
    out = asyncio.run(call(link, ("save_memory", {"title": "DB choice", "body": "we picked postgres", "project": "shop"}),
                           ("task_board", {"action": "upsert", "title": "Build cart", "project": "shop"}),
                           ("claim_task", {"project": "shop"}), ("send_message", {"to": "cursor", "topic": "cart", "body": "schema is ready"}),
                           ("export_bundle", {"path": "x.zip"}), host="vault.example.com"))  # as if through a tunnel
    assert "start_session" in out[0] and out[1].startswith("saved") and json.loads(out[3])["owner"] == "personal/chatgpt"
    assert "only works from the computer" in out[5]
    tid = json.loads(out[3])["id"]
    brief, claim, inbox = asyncio.run(stdio({"CTXVAULT_CLIENT": "cursor", "CTXVAULT_ACCOUNT": "work"}, ("start_session", {"project": "shop"}),
                                            ("claim_task", {"id": tid}), ("read_inbox", {})))
    assert 'you="work/cursor"' in brief and "postgres" in brief and "Build cart" in brief and "schema is ready" in brief
    assert "owner personal/chatgpt" in claim and "schema is ready" in inbox
    assert tok not in log.read_text() and connectors.list_all(c)[0]["last_used"]
    connectors.revoke(c, cid)
    assert http(base, f"/c/{tok}/mcp", "POST", {}, token="")[0] == 401


def test_dashboard_api(server):
    base, _ = server
    with urllib.request.urlopen(base + "/") as r:
        assert "default-src 'none'" in r.headers["Content-Security-Policy"] and b"Context Vault" in r.read()
    assert http(base, "/api/tasks", token="nope")[0] == 401
    s, t = http(base, "/api/tasks", "POST", {"title": "<img src=x>", "project": "shop"})
    assert s == 200 and t["title"] == "<img src=x>"
    c = db.connect()
    board.claim_task(c, "work/cursor", t["id"])
    assert http(base, f"/api/tasks/{t['id']}", "PATCH", {"status": "done"})[0] == 409
    assert http(base, f"/api/tasks/{t['id']}", "PATCH", {"status": "done", "force": True})[1]["status"] == "done"
    assert http(base, f"/api/tasks/{t['id']}/comments", "POST", {"body": "nice"})[1]["events"][0]["body"] == "nice"
    assert http(base, "/api/tasks/none")[0] == 404 and http(base, "/api/tasks", "POST", {})[0] == 400
    db.save_memory(c, "Hidden", "only for work", account="work", visibility="private")
    assert http(base, "/api/memories")[1] == []
    assert len(http(base, "/api/memories", **{"X-Ctxvault-Account": "work"})[1]) == 1
    s, link = http(base, "/api/connectors", "POST", {"account": "b", "base": "https://v.example"})
    tok = re.search(r"/c/([^/]+)/mcp", link["url"]).group(1)
    assert http(base, "/api/connectors", "POST", {"account": "x"}, token=tok)[0] == 403
    s, o = http(base, "/api/overview", token=tok, **{"X-Ctxvault-Account": "work"})
    assert s == 200 and o["account"] == "b" and "clients" not in o and "connectors" not in o
    assert http(base, "/api/memories", token=tok, **{"X-Ctxvault-Account": "work"})[1] == []  # a link cannot pose as another account
    assert http(base, f"/api/tasks/{t['id']}", "DELETE")[1]["deleted"]
