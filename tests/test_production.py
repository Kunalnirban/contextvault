"""What has to hold in daily use: the MCP contract, many tools at once, backups, upgrades, and secrets."""
import asyncio
import json
import os
import random
import re
import shutil
import sqlite3
import string
import subprocess
import sys
import time

import pytest

from ctxvault import backup, board, bundle, cli, connectors, db, doctor, identity, mcp_server, secretscan
from test_shared import http, server  # noqa: F401  (fixture)

ME = identity.Identity("personal", "codex")


def stdio(work, **env):
    """Run `work(session)` against the real server process, as an AI tool would."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        p = StdioServerParameters(command=sys.executable, args=["-m", "ctxvault", "serve"], env={**os.environ, "CTXVAULT_CLIENT": "cursor", **env})
        async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
            return await work(s, await s.initialize())
    return asyncio.run(asyncio.wait_for(go(), 60))


# ---------- MCP contract ----------
def test_mcp_contract_over_stdio():
    async def work(s, init):
        tools = {t.name: t for t in (await s.list_tools()).tools}
        ok = await s.call_tool("save_memory", {"title": "Port", "body": "the api listens on 8080"})
        bad = await s.call_tool("save_memory", {"title": "x", "body": "password: hunter2xyz"})
        wrong = await s.call_tool("task_board", {"action": "explode"})
        gone = await s.call_tool("resume_conversation", {"conv_id": "nope"})
        many = await asyncio.gather(*[s.call_tool("recall", {"query": "api", "limit": -1}) for _ in range(20)])
        prompts = {p.name for p in (await s.list_prompts()).prompts}
        text = (await s.get_prompt("resume", {"chat": 'the "cart"'})).messages[0].content.text
        return init, tools, ok, bad, wrong, gone, many, prompts, text
    init, tools, ok, bad, wrong, gone, many, prompts, text = stdio(work)
    from ctxvault import __version__
    assert init.serverInfo.version == __version__ and len(tools) >= 33
    assert tools["recall"].annotations.readOnlyHint and not tools["save_memory"].annotations.readOnlyHint
    assert tools["forget"].annotations.destructiveHint and all(t.description for t in tools.values())
    assert not ok.isError and len(ok.content) == 1 and not getattr(ok, "structuredContent", None)  # the text is sent once
    assert bad.isError and wrong.isError and "secret" in bad.content[0].text and not gone.isError
    assert all("8080" in m.content[0].text for m in many)
    assert prompts == {"resume", "checkpoint", "start"} and "resume_conversation" in text


def test_long_answers_are_cut_and_lists_are_bounded(monkeypatch):
    c = db.connect()
    for i in range(130):
        board.upsert_task(c, title=f"t{i}", description="x" * 2000, status="done" if i < 40 else "todo", actor="a")
    rows = json.loads(mcp_server.task_board())
    assert len(rows) == 100 and len(rows[0]["description"]) == 300
    assert mcp_server._cap(-1, 20) == 1 and mcp_server._cap(None, 20) == 20 and mcp_server._cap(500, 20) == 20

    async def work(s, _):
        return (await s.call_tool("use_skill", {"name": "big"})).content[0].text
    from ctxvault import skills
    skills.add(c, {"SKILL.md": "---\nname: big\ndescription: d\n---\n" + "word " * 30_000}, ME)
    skills.share(c, "big") if hasattr(skills, "share") else None
    with c:
        c.execute("UPDATE skills SET shared=1")
    text = stdio(work)
    assert len(text) < 61_000 and "[cut:" in text


def test_transcript_chunks_accept_what_agents_really_send():
    save = mcp_server.save_transcript_chunk
    assert save("a", [{"role": "model", "content": [{"type": "text", "text": "hello"}]}, {"role": "user", "content": None}]) == "added 1 of 2"
    assert save("b", [{"role": "user"}]).startswith("error")
    assert not db.connect().execute("SELECT 1 FROM conversations WHERE id='b'").fetchone()


def test_a_slow_tool_does_not_stop_the_others(monkeypatch):
    from ctxvault import turso

    class Slow:
        def __init__(self, **kw): pass
        def sync(self, conn):
            time.sleep(1.5)
            return {"rows": conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]}
    monkeypatch.setattr(turso, "Turso", Slow)

    async def go():
        t = time.monotonic()
        slow = asyncio.create_task(mcp_server.mcp.call_tool("turso_sync", {}))
        await asyncio.sleep(0.2)
        await mcp_server.mcp.call_tool("status", {})
        quick = time.monotonic() - t
        return quick, str(await slow)
    quick, out = asyncio.run(go())
    assert quick < 1.2 and '\\"rows\\": 0' in out.replace('"rows": 0', '\\"rows\\": 0')


def test_read_only_link(server):  # noqa: F811
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    base, _ = server
    c = db.connect()
    db.save_memory(c, "Colour", "the brand colour is teal")
    _, tok = connectors.create(c, "guest", "chatgpt", read_only=True)

    async def go():
        async with streamablehttp_client(connectors.link(base, tok)) as (r, w, _), ClientSession(r, w) as s:
            await s.initialize()
            return [await s.call_tool(n, a) for n, a in (("recall", {"query": "colour"}), ("start_session", {}), ("save_memory", {"title": "x", "body": "y"}),
                                                          ("claim_task", {}), ("forget", {"id": "x"}), ("export_bundle", {"path": "x.zip"}))]
    look, start, *writes = asyncio.run(go())
    assert "teal" in look.content[0].text and not start.isError and all(w.isError for w in writes)
    assert http(base, "/api/memories", "POST", {"title": "x", "body": "y"}, token=tok)[0] == 403
    assert http(base, "/api/connectors", "POST", {"account": "g", "read_only": "1"})[0] == 200
    assert [x["read_only"] for x in connectors.list_all(c)] == [1, 1]


# ---------- many tools at once ----------
def test_many_processes_share_one_vault():
    code = ("import sys;from ctxvault import db,board;c=db.connect();me=sys.argv[1]\n"
            "for i in range(25):\n db.save_memory(c,f'{me}-{i}',f'note {me} {i}',dedup=False);db.add_conversation(c,'one','t');db.add_message(c,'one','user',f'{me} says {i}')\n"
            "n=0\nwhile board.claim_task(c,me): n+=1\nprint(n)")
    c = db.connect()
    for i in range(30):
        board.upsert_task(c, title=f"t{i}", actor="x")
    ps = [subprocess.Popen([sys.executable, "-c", code, f"p{n}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(6)]
    out = [p.communicate(timeout=90) for p in ps]
    assert not any(p.returncode for p in ps), out
    assert sum(int(o) for o, _ in out) == 30  # every task taken exactly once
    assert c.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 150
    assert c.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 150
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_first_start_waits_for_another_tool(monkeypatch):
    real, tries = db._set_up, []
    def busy(conn):
        tries.append(1)
        if len(tries) < 4:
            raise sqlite3.OperationalError("database is locked")
        real(conn)
    monkeypatch.setattr(db, "_set_up", busy)
    assert db.connect().execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION and len(tries) == 4


def test_first_start_of_many_processes():
    ps = [subprocess.Popen([sys.executable, "-m", "ctxvault", "status"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(6)]
    out = [p.communicate(timeout=60) for p in ps]
    assert not any(p.returncode for p in ps), out


# ---------- backups and upgrades ----------
def test_upgrade_makes_a_backup_and_keeps_everything():
    from ctxvault import paths
    c = db.connect()
    db.save_memory(c, "Keep", "me"); db.add_transcript(c, "x", [("user", "hi", None)])
    c.execute("DROP TABLE connectors"); c.execute("CREATE TABLE connectors(id TEXT PRIMARY KEY, account TEXT NOT NULL, client TEXT, token_hash TEXT UNIQUE NOT NULL, created_at REAL, last_used REAL)")
    c.execute("PRAGMA user_version=0"); c.commit(); c.close()
    c = db.connect()
    assert [p.name.endswith("before-upgrade.db") for p in backup.listing()] == [True]
    assert db.list_recent(c)[0]["title"] == "Keep" and connectors.create(c, "a", read_only=True)
    db.connect(); assert len(backup.listing()) == 1
    c.execute(f"PRAGMA user_version={db.SCHEMA_VERSION + 1}"); c.close()
    with pytest.raises(RuntimeError, match="newer"):
        db.connect()
    assert paths.db_path().exists()


def test_backup_and_restore(capsys, tmp_path):
    c = db.connect()
    assert backup.daily(c) is None  # nothing to protect yet
    db.save_memory(c, "First", "original")
    first = backup.daily(c)
    assert first and backup.daily(c) is None
    db.save_memory(c, "Second", "added later entirely different")
    assert cli.main(["restore", first.name]) in (0, None)
    assert [m["title"] for m in db.list_recent(c)] == ["First"]  # also for a tool that had the vault open
    safety = next(p for p in backup.listing() if "before-restore" in p.name)
    cli.main(["restore", safety.name])
    assert len(db.list_recent(c)) == 2
    assert len({backup.make(c) for _ in range(5)}) == 5  # also within one second
    junk = tmp_path / "junk.db"; junk.write_text("not a database" * 100)
    assert cli.main(["restore", str(junk)]) == 1 and cli.main(["restore", "missing"]) == 1
    assert len(db.list_recent(c)) == 2
    for i in range(9):
        (backup.folder() / f"ctxvault-2020010{i}-000000-daily.db").write_bytes(b"x")
    backup.make(c)
    assert len(backup.listing()) == backup.KEEP and all("2020" not in p.name for p in backup.listing()[:6])


def test_exported_database_opens_as_a_vault(tmp_path, monkeypatch):
    c = db.connect(); db.save_memory(c, "A", "b")
    home = tmp_path / "other"; home.mkdir()
    bundle.export_to(c, home / "ctxvault.db", _trusted=True)
    monkeypatch.setenv("CTXVAULT_HOME", str(home))
    c = db.connect()
    assert connectors.list_all(c) == [] and db.list_recent(c)[0]["title"] == "A"


def test_doctor(capsys):
    c = db.connect()
    db.add_transcript(c, "x", [("user", "findable words", None)])
    assert cli.main(["doctor"]) == 0
    assert "answers with" in capsys.readouterr().out
    with c:
        c.execute("DELETE FROM messages_fts")
    assert not dict((w, ok) for w, ok, _ in doctor.checks(c))["search index"]
    doctor.fix(c)
    assert db.search_messages(c, "findable")


# ---------- secrets ----------
_r = random.Random(1)
def _a(n): return "".join(_r.choice(string.ascii_letters + string.digits) for _ in range(n))


SECRETS = ["sk-ant-" + _a(40), "password: hunter2xyz", "my password is Tr0ub4dor&3", "the wifi password was sunflower99.", f'{{"api_key": "{_a(24)}"}}',
           f"client_secret='{_a(20)}'", "DB_PASS=correcthorse", f"STRIPE_KEY={_a(20)}9a", "mysql --password=abc12345 -u root", "curl -u admin:s3cret https://x.io",
           "redis://:p4ssw0rd@host:6379", f"https://a.io/cb?access_token={_a(30)}", f"Cookie: session={_a(20)}", f"X-Api-Key: {_a(20)}", f"whsec_{_a(32)}",
           f"cfsk_ma_prod_{_a(32)}", f"123456789:AA{_a(33)}", f"GOCSPX-{_a(28)}", f"http://127.0.0.1:8765/c/{_a(43)}/mcp", f"aws_secret_access_key = {_a(40)}",
           f"Authorization: Basic {_a(24)}", f"$env:API_TOKEN='{_a(20)}'", "passphrase: 'blue horse 77 battery'", 'PASSWORD="two words 1"',
           "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"]
HARMLESS = ["token = get_token()", "MAX_TOKENS=128000", "SORT_KEY=created_at", "password: string", "api_key = settings.api_key", "the token is invalid",
            "secret: undefined", "password = os.environ['X']", "https://example.com:8080/a@b", "API_KEY=$KEY", '"password": "Enter your password"',
            "reset password to continue", "input_tokens: 1234567", "const token = useToken(ctx)", "https://x.io/?key=home", "API_KEY=your-key-here",
            "git commit abcdef1234567890", "password=<your password>", "primaryKey: 'id'", "PATH=/usr/bin:/bin", "The secret is to test early"]


@pytest.mark.parametrize("text", SECRETS)
def test_secret_is_removed(text):
    assert secretscan.MARK in secretscan.scrub("see:\n" + text + "\nok") and secretscan.scrub("see:\n" + text + "\nok").endswith("ok")


@pytest.mark.parametrize("text", HARMLESS)
def test_ordinary_text_is_kept(text):
    assert secretscan.scrub(text) == text


def test_secret_scan_time_grows_with_length_only():
    def cost(text):
        start = time.process_time()
        secretscan.scrub(text)
        return time.process_time() - start
    for t in ("a", "password ", "curl ", "key-", "x://", "--token ", "a_", " ", "\n", "password: "):
        small, big = min(cost(t * (10_000 // len(t))) for _ in range(3)), cost(t * (80_000 // len(t)))
        assert big < 25 * small + 0.3, t  # 8 times the text: about 8 times the work, never 64


def test_secrets_are_removed_from_tasks_and_messages_and_old_chats():
    c, key = db.connect(), SECRETS[0]
    tid = board.upsert_task(c, title="Deploy", description=f"use {key}", actor="a")
    board.comment(c, tid, f"or {key}", "a"); board.send_message(c, "*", "key", f"it is {key}")
    db.add_transcript(c, "x", [("user", "placeholder", None)])
    with c:
        c.execute("UPDATE messages SET content=?", (f"old {key} chat",))
    assert db.scrub(c) == 1 and db.scrub(c) == 0
    rest = " ".join(str(tuple(r)) for t in ("tasks", "task_events", "agent_messages", "messages") for r in c.execute(f"SELECT * FROM {t}"))
    assert key not in rest and "old" in rest and db.search_messages(c, "old")


def test_an_odd_cloud_row_does_not_stop_the_sync(monkeypatch):
    from ctxvault import cloud
    c = db.connect()
    rows = [("memory", {"id": "m1", "kind": "decision", "content": "Saffron header", "tags": ["ui"], "project": "shop", "updated_at": 5}),
            ("memory", {"id": "m2"}), ("message", {"content": "no chat"}), ("conversation", ["?"]),
            ("memory", {"id": "m3", "content": "Later row", "updated_at": 6})]
    out = {"rows": [{"kind": k, "id": str(i), "updated": 5, "payload": json.dumps(d)} for i, (k, d) in enumerate(rows)], "cursor": 9}
    monkeypatch.setattr(cloud, "token", lambda: "t")
    monkeypatch.setattr(cloud, "_call", lambda *a, **k: out)
    assert cloud.pull(c)["memories"] == 2
    got = {r["id"]: dict(r) for r in c.execute("SELECT * FROM memories")}
    assert got["m1"]["type"] == "decision" and got["m1"]["title"] == "Saffron header" and got["m1"]["project"] == "shop"
    assert [m["id"] for m in db.search_memories(c, "saffron")] == ["m1"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node to parse the script")
def test_dashboard_script_parses(tmp_path):
    from importlib.resources import files
    html = (files("ctxvault") / "dashboard.html").read_text("utf-8")
    js = tmp_path / "dashboard.js"
    js.write_text("\n".join(re.findall(r"<script>(.*?)</script>", html, re.S)), "utf-8")
    r = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
    assert js.stat().st_size > 5000 and r.returncode == 0, r.stderr
