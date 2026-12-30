import asyncio

import pytest

from ctxvault import board, bundle, db, permissions


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CTXVAULT_ACCOUNT", raising=False)


def S(id, files, deps=(), tok=1000):
    return {"id": id, "goal": id, "files": files, "depends_on": list(deps), "est_tokens": tok}


SAMPLES = [  # (plan, expected split)
    ({"divisible": True, "subtasks": [S("a", ["x.py"], tok=3000), S("b", ["y.py"], tok=3000), S("c", ["z.py"], tok=3000)]}, True),
    ({"divisible": True, "subtasks": [S("fe", ["ui.ts"], tok=4000), S("be", ["api.py"], tok=4000)]}, True),
    ({"divisible": True, "subtasks": [S("t1", ["a"], tok=3000), S("t2", ["b"], tok=3000), S("t3", ["c"], tok=3000),
                                      S("merge", ["d"], ["t1", "t2", "t3"], tok=500)]}, True),
    ({"divisible": False, "subtasks": []}, False),                                           # model says no
    ({"divisible": True, "subtasks": [S("a", ["same.py"]), S("b", ["same.py"])]}, False),     # file clash
]


def test_plan_split_gate_5_samples():
    c = db.connect()
    got = [board.plan_split(c, f"task{i}", p)["split"] for i, (p, _) in enumerate(SAMPLES)]
    assert got == [e for _, e in SAMPLES]
    assert c.execute("SELECT COUNT(*) FROM split_decisions").fetchone()[0] == 5


def test_gate_rejects_tiny_and_chained():
    c = db.connect()
    tiny = {"divisible": True, "subtasks": [S("a", ["x"], tok=50), S("b", ["y"], tok=50)]}
    assert not board.plan_split(c, "tiny", tiny)["split"]            # overhead beats saving
    chain = {"divisible": True, "subtasks": [S("a", ["x"]), S("b", ["y"], ["a"])]}
    assert not board.plan_split(c, "chain", chain)["split"]          # only 1 independent
    assert not board.plan_split(c, "empty", {})["split"]


def test_messages_and_tasks():
    c = db.connect()
    board.send_message(c, "agent2", "handoff", "do the thing", "agent1")
    board.send_message(c, "*", "all", "broadcast", "agent1")
    assert len(board.read_inbox(c, "agent2")) == 2
    assert board.read_inbox(c, "agent2") == []                       # marked read
    board.upsert_task(c, "T1", "build", "agent2", "doing")
    board.upsert_task(c, "T1", status="done", result="ok")
    t = board.list_tasks(c)[0]
    assert t["status"] == "done" and t["owner"] == "agent2" and t["title"] == "build"
    with pytest.raises(ValueError):
        board.upsert_task(c, "T1", status="weird")
    st = db.full_status(c)
    assert st["open_tasks"] == 0 and st["unread_messages"] == 0


def test_update_memory_keeps_history():
    c = db.connect()
    m = db.save_memory(c, "Plan", "alpha design")
    n = db.update_memory(c, m, body="beta design")
    assert n != m and db.search_memories(c, "beta") and not db.search_memories(c, "alpha")
    assert c.execute("SELECT deleted FROM memories WHERE id=?", (m,)).fetchone()[0] == 1


def test_encrypted_bundle(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setenv("CTXVAULT_PASSPHRASE", "correct horse")
    c = db.connect()
    db.save_memory(c, "Private", "very sensitive text")
    permissions.grant("write", tmp_path); permissions.grant("read", tmp_path)
    p = tmp_path / "b.enc"
    bundle.export_to(c, p, interactive=False)
    assert b"sensitive" not in p.read_bytes()
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "fresh"))
    permissions.grant("read", tmp_path)
    d = db.connect()
    bundle.import_from(d, p, interactive=False)
    assert db.search_memories(d, "sensitive")
    monkeypatch.setenv("CTXVAULT_PASSPHRASE", "wrong")
    with pytest.raises(ValueError):
        bundle.import_from(db.connect(), p, interactive=False)
    assert not any("tmp" in g["path"] and g["path"].endswith("b.zip") for g in permissions.list_grants())


def test_http_rate_limit_and_size():
    from ctxvault.http_server import BearerAuth

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def call(app, headers):
        out = []
        async def send(m): out.append(m)
        await app({"type": "http", "path": "/mcp", "headers": headers, "client": ("1.2.3.4", 1)}, None, send)
        return out[0]["status"]
    app = BearerAuth(inner, "t", rate=3)
    auth = [(b"authorization", b"Bearer t")]
    assert [asyncio.run(call(app, auth)) for _ in range(4)] == [200, 200, 200, 429]
    big = BearerAuth(inner, "t")
    assert asyncio.run(call(big, auth + [(b"content-length", b"99999999")])) == 413


WORDS = ["falcon", "granite", "harbor", "lantern", "meadow", "nectar", "orchid", "pepper", "quartz", "ridge",
         "saffron", "tundra", "umber", "velvet", "willow", "xenon", "yarrow", "zephyr", "amber", "basalt"]


def test_retrieval_eval_top3_at_least_85pct():
    c = db.connect()
    ids = {}
    for i, w in enumerate(WORDS):
        ids[w] = db.save_memory(c, f"Note about {w}", f"The project uses {w} for item number {i}. Details differ per topic.",
                                dedup=False)
    hits = 0
    for w in WORDS:  # 20 queries phrased differently from the stored text
        res = db.search_memories(c, f"what do we use {w} for", 3)
        hits += ids[w] in [m["id"] for m in res]
    assert hits / len(WORDS) >= 0.85
    # no cross-leak: a private memory never appears for another account
    db.save_memory(c, "Hidden", "zzzprivate payload", account="a", visibility="private")
    import os
    os.environ["CTXVAULT_ACCOUNT"] = "b"
    try:
        assert db.search_memories(c, "zzzprivate") == []
    finally:
        del os.environ["CTXVAULT_ACCOUNT"]


def test_resume_hides_other_accounts_private_summary(monkeypatch):
    c = db.connect()
    db.add_conversation(c, "cv", "chat", "work")
    db.add_message(c, "cv", "user", "hello")
    db.save_memory(c, "Private summary", "salary details", conv_id="cv", account="work", visibility="private")
    monkeypatch.setenv("CTXVAULT_ACCOUNT", "personal")
    assert db.resume_conversation(c, "cv")["summaries"] == []
    monkeypatch.setenv("CTXVAULT_ACCOUNT", "work")
    assert len(db.resume_conversation(c, "cv")["summaries"]) == 1


def test_bootstrap_skips_node_modules(tmp_path):
    from ctxvault import ingest
    p = tmp_path / "proj"
    (p / "node_modules" / "x").mkdir(parents=True)
    (p / "node_modules" / "x" / "big.js").write_text("x")
    (p / "main.py").write_text("x")
    permissions.grant("read", tmp_path)
    c = db.connect()
    ingest.bootstrap_project(c, p, interactive=False)
    body = db.search_memories(c, "architecture", project="proj")[0]["body"]
    assert "main.py" in body and "big.js" not in body


def test_ingest_dir_single_approval(tmp_path):
    from ctxvault import ingest
    d = tmp_path / "sessions" / "p"
    d.mkdir(parents=True)
    for n in ("a", "b"):
        (d / f"{n}.jsonl").write_text('{"type":"user","message":{"role":"user","content":"hi %s"}}' % n)
    permissions.grant("read", tmp_path / "sessions")
    c = db.connect()
    assert sum(r["added"] for r in ingest.ingest_claude_code_dir(c, tmp_path / "sessions", interactive=False)) == 2


def test_cloud_requires_signin_and_grant(monkeypatch):
    from ctxvault import cloud
    with pytest.raises(cloud.CloudError):
        cloud.push(db.connect(), interactive=False)
    monkeypatch.setenv("CTXVAULT_CLOUD_URL", "http://127.0.0.1:9")
    with pytest.raises(permissions.PermissionDenied):
        cloud.request_code("a@b.co", interactive=False)


def _chat(c, cid, title, project, account, *msgs):
    db.add_conversation(c, cid, title, account, "claude-code", project=project)
    for role, text in msgs:
        db.add_message(c, cid, role, text, account=account)


def test_project_with_several_chats(monkeypatch):
    c = db.connect()
    _chat(c, "a1", "Design the schema", "shop", "work", ("user", "let us design the orders table"), ("assistant", "orders has id and total"))
    _chat(c, "a2", "Fix the checkout bug", "shop", "personal", ("user", "checkout fails on empty cart"), ("assistant", "added a guard for empty cart"))
    _chat(c, "a3", "Write the README", "shop", "work", ("user", "draft the readme intro"))
    _chat(c, "b1", "Other project chat", "blog", "work", ("user", "orders of magnitude post"))
    db.save_memory(c, "Shop stack", "shop uses sqlite", scope="project", project="shop", account="work")
    db.save_memory(c, "Schema summary", "orders table agreed", type="session", conv_id="a1", account="work")

    # one brief covers every chat of the project, from both accounts, and nothing from another project
    ctx = db.project_context(c, "shop")
    assert all(t in ctx for t in ("Design the schema", "Fix the checkout bug", "Write the README", "shop uses sqlite", "orders table agreed"))
    assert "acct=personal" in ctx and "Other project chat" not in ctx

    # resume defaults to the project's latest chat and offers the others instead of hiding them
    r = db.resume_conversation(c, project="shop")
    assert r["conv_id"] == "a3" and r["project"] == "shop"
    assert {o["conv_id"] for o in r["other_chats"]} == {"a1", "a2"}
    # a query picks the right chat inside the project even though another project also matches the word
    assert db.resume_conversation(c, query="orders", project="shop")["conv_id"] == "a1"
    assert db.resume_conversation(c, "a2")["title"] == "Fix the checkout bug"

    # search can be limited to a project and names the chat
    hits = db.search_messages(c, "orders", 10, project="shop")
    assert {h["conv_id"] for h in hits} == {"a1"} and hits[0]["chat"] == "Design the schema"
    assert {h["conv_id"] for h in db.search_messages(c, "orders", 10)} == {"a1", "b1"}

    assert [x["id"] for x in db.list_conversations(c, project="shop", account="work")] == ["a3", "a1"]
    projects = {p["project"]: p for p in db.list_projects(c)}
    assert projects["shop"]["chats"] == 3 and projects["shop"]["accounts"] == 2 and projects["shop"]["memories"] == 1
    t = db.tree(c)
    assert set(t) == {"work", "personal"} and set(t["work"]) == {"shop", "blog"} and len(t["work"]["shop"]) == 2
    h = db.handoff(c, project="shop")
    assert "Other chats in project 'shop'" in h and "a1" in h and "a2" in h


def test_claude_code_sessions_group_by_project(tmp_path):
    import json as _json
    from ctxvault import ingest
    d = tmp_path / "sessions"
    d.mkdir()
    def session(name, cwd, *turns):
        lines = [{"type": r, "cwd": cwd, "message": {"role": r, "content": t}} for r, t in turns]
        (d / f"{name}.jsonl").write_text("\n".join(_json.dumps(x) for x in lines))
    session("s1", r"E:\work\shop", ("user", "<system-reminder>ignore</system-reminder>"), ("user", "add a cart page"), ("assistant", "done"))
    session("s2", "/home/k/shop", ("user", "now add payments"))
    session("s3", "/home/k/blog", ("user", "write a post"))
    permissions.grant("read", tmp_path)
    c = db.connect()
    out = {r["conv_id"]: r for r in ingest.ingest_claude_code_dir(c, d, "work", interactive=False)}
    assert out["cc-s1"]["project"] == "shop" and out["cc-s2"]["project"] == "shop" and out["cc-s3"]["project"] == "blog"
    assert out["cc-s1"]["title"] == "add a cart page"            # first real prompt, not the injected reminder
    assert len(db.list_conversations(c, project="shop")) == 2
    ctx = db.project_context(c, "shop")
    assert "add a cart page" in ctx and "now add payments" in ctx and "write a post" not in ctx


def test_project_survives_export_import(tmp_path, monkeypatch):
    c = db.connect()
    _chat(c, "x1", "Chat one", "shop", "work", ("user", "hello shop"))
    permissions.grant("write", tmp_path); permissions.grant("read", tmp_path)
    bundle.export_to(c, tmp_path / "b.zip", interactive=False)
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "fresh"))
    permissions.grant("read", tmp_path)
    d = db.connect()
    bundle.import_from(d, tmp_path / "b.zip", interactive=False)
    assert db.list_conversations(d, project="shop")[0]["id"] == "x1"
    # a bundle written before projects existed still imports
    db.import_rows(d, {"conversations": [{"id": "old", "title": "t", "account_id": None, "client": None, "started_at": 1, "updated_at": 1, "meta": "{}"}]})
    assert any(x["id"] == "old" for x in db.list_conversations(d))


def test_old_database_is_migrated(tmp_path, monkeypatch):
    import sqlite3
    home = tmp_path / "legacy"
    home.mkdir()
    monkeypatch.setenv("CTXVAULT_HOME", str(home))
    raw = sqlite3.connect(home / "ctxvault.db")
    raw.execute("CREATE TABLE conversations(id TEXT PRIMARY KEY, title TEXT, account_id TEXT, client TEXT, started_at REAL, updated_at REAL, meta TEXT DEFAULT '{}')")
    raw.execute("INSERT INTO conversations VALUES('legacy1','old chat','work','claude-code',1,1,'{}')")
    raw.commit(); raw.close()
    c = db.connect()
    assert db.list_conversations(c)[0]["project"] is None
    db.add_conversation(c, "legacy1", "old chat", "work", "claude-code", project="shop")   # project learned later
    assert db.list_conversations(c, project="shop")[0]["id"] == "legacy1"
