"""Keeping chats and resuming them: capture from each tool, checkpoints, resume points, private and deleted chats."""
import asyncio
import json
import os
import sqlite3
import time

import pytest

from ctxvault import bundle, capture, cli, cloud, connectors, db, identity, permissions, sync
from test_shared import call, home, http, server  # noqa: F401  (fixtures)

CLAUDE = identity.Identity("personal", "claude-code")


def put(p, *rows):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")
    return p


def tool_files(u):
    """One chat per tool, in the format each tool writes, with the parts that must not be copied."""
    t = "2026-12-01T10:00:0{}Z"
    put(u / ".claude/projects/x/s1.jsonl", {"type": "user", "cwd": "D:\\work\\shop", "timestamp": t.format(1), "message": {"role": "user", "content": "build the cart"}},
        {"type": "assistant", "timestamp": t.format(2), "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "HIDDEN"}, {"type": "text", "text": "cart built"}]}},
        {"type": "user", "timestamp": t.format(3), "message": {"role": "user", "content": [{"type": "tool_result", "content": "HIDDEN"}]}},
        {"type": "user", "timestamp": t.format(4), "message": {"role": "user", "content": "yes"}},
        {"type": "assistant", "timestamp": t.format(5), "message": {"role": "assistant", "content": "ok"}},
        {"type": "user", "timestamp": t.format(6), "message": {"role": "user", "content": "yes"}})
    rows = [{"type": "session_meta", "payload": {"id": "c1", "cwd": "/work/shop"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>HIDDEN</environment_context>"}]}},
            {"type": "response_item", "timestamp": t.format(1), "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix the api"}]}},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": "HIDDEN"}}]
    import zstandard
    z = u / ".codex/sessions/2026/12/01/rollout-1.jsonl.zst"
    z.parent.mkdir(parents=True)
    z.write_bytes(zstandard.compress("\n".join(map(json.dumps, rows)).encode()))
    a = u / ".gemini/antigravity"
    log = "brain/{}/.system_generated/logs/transcript_full.jsonl"
    put(a / log.format("a1"), {"type": "USER_INPUT", "created_at": t.format(1), "content": "<USER_REQUEST>\nadd login\n</USER_REQUEST>\n<ADDITIONAL_METADATA>HIDDEN</ADDITIONAL_METADATA>"},
        {"type": "GENERIC", "content": "HIDDEN"}, {"type": "PLANNER_RESPONSE", "thinking": "HIDDEN", "created_at": t.format(2), "content": "login added"})
    put(a / log.format("a2"), {"type": "USER_INPUT", "content": "HIDDEN helper agent"})
    c = sqlite3.connect(a / "conversation_summaries.db")
    c.execute("CREATE TABLE conversation_summaries(conversation_id,title,workspace_uris,parent_conversation_id)")
    c.executemany("INSERT INTO conversation_summaries VALUES(?,?,?,?)", [("a1", "Login", '["file:///d%3A/work/shop"]', ""), ("a2", "", "[]", "a1")])
    c.commit(); c.close()
    g = u / ".gemini/tmp/shop"
    put(g / "chats/session-1.jsonl", {"sessionId": "g1", "projectHash": "h"}, {"id": "1", "type": "user", "timestamp": t.format(1), "content": [{"text": "style it"}]},
        {"id": "2", "type": "gemini", "content": "part"}, {"id": "2", "type": "gemini", "content": "styled", "thoughts": ["HIDDEN"]},
        {"id": "3", "type": "user", "content": "HIDDEN undone"}, {"$rewindTo": "3"}, {"$set": {"lastUpdated": "x"}})
    (g / ".project_root").write_text("/work/shop")
    (g / "chats/session-0.json").write_text(json.dumps({"sessionId": "g0", "messages": [{"id": "1", "type": "user", "content": "old format"}]}))
    put(u / ".qwen/projects/p/chats/q1.jsonl", {"type": "user", "sessionId": "q1", "cwd": "/work/shop", "timestamp": t.format(1), "message": {"role": "user", "parts": [{"text": "write docs"}]}},
        {"type": "assistant", "sessionId": "q1", "message": {"role": "model", "parts": [{"text": "HIDDEN", "thought": True}, {"text": "docs written"}, {"functionCall": {}}]}},
        {"type": "user", "subtype": "notification", "message": {"parts": [{"text": "HIDDEN"}]}}, {"type": "tool_result", "message": {"parts": [{"text": "HIDDEN"}]}})


def test_capture_every_tool(tmp_path):
    u = tmp_path / "user"; tool_files(u)
    c = db.connect()
    assert capture.run(c)["chats"] == 0  # nothing is read before the owner allows it
    for t in capture.SOURCES:
        capture.turn(t)
    r = capture.run(c)
    assert r["chats"] == 6 and not r["unreadable"]
    text = {row["id"]: [tuple(m) for m in c.execute("SELECT role,content FROM messages WHERE conv_id=? ORDER BY seq", (row["id"],))]
            for row in db.list_conversations(c)}
    assert text["cc-s1"] == [("user", "build the cart"), ("assistant", "cart built"), ("user", "yes"), ("assistant", "ok"), ("user", "yes")]
    assert text["codex-c1"] == [("user", "fix the api")]
    assert text["agy-a1"] == [("user", "add login"), ("assistant", "login added")]
    assert text["gemini-g1"] == [("user", "style it"), ("assistant", "styled")] and text["gemini-g0"] == [("user", "old format")]
    assert text["qwen-q1"] == [("user", "write docs"), ("assistant", "docs written")]
    assert "HIDDEN" not in str(text) and {x["project"] for x in db.list_conversations(c)} == {"shop"}
    assert capture.run(c)["messages"] == 0
    assert all(x["updated_at"] < time.time() - 60 for x in db.list_conversations(c) if x["id"] == "cc-s1")  # real time, not import time
    f = u / ".claude/projects/x/s1.jsonl"
    f.write_text(f.read_text() + json.dumps({"type": "assistant", "message": {"content": "shipped"}}) + "\n{half a li")
    assert capture.run(c)["messages"] == 1
    capture.turn("claude-code", False)
    f.write_text(f.read_text() + "\n" + json.dumps({"type": "user", "message": {"content": "later"}}))
    assert capture.run(c)["messages"] == 0


def test_skipped_project_is_never_copied(tmp_path):
    tool_files(tmp_path / "user")
    capture.skip("Shop"); capture.turn("claude-code")
    c = db.connect()
    assert capture.run(c)["chats"] == 0 and capture.skip("shop", False) == []


def test_resume_from_a_point_with_checkpoint():
    c = db.connect()
    db.add_transcript(c, "x", [("user" if i % 2 else "assistant", f"message {i}", 1000 + i) for i in range(1, 41)], "Cart", "work", "cursor", "shop")
    r = db.resume_conversation(c, project="shop")
    assert r["last_messages"][-1]["content"] == "message 40" and r["earlier_messages"] == 20 and r["tool"] == "cursor"
    back = db.resume_conversation(c, "x", at=10)
    assert [m["seq"] for m in back["last_messages"]] == list(range(1, 11)) and back["earlier_messages"] == 0
    db.save_checkpoint(c, CLAUDE, "Cart works", "Write the payment test", "shop", files=["cart.py"])
    assert "Next: Write the payment test" in db.resume_conversation(c, "x")["checkpoint"]["body"]
    assert db.resume_conversation(c, "x", at=10)["checkpoint"] is None  # an earlier point must not leak what came later
    assert "Resume point" in db.session_brief(c, identity.Identity("work", "codex"), "shop")
    assert "message 40" in db.resume_text(db.resume_conversation(c, "x")) and db.resume_conversation(c, "nope") is None
    with pytest.raises(ValueError):
        db.save_checkpoint(c, CLAUDE, "x", " ")
    with pytest.raises(db.SecretDetected):
        db.save_checkpoint(c, CLAUDE, "password = hunter2hunter2", "go")
    long = db.add_transcript(c, "l", [("user", "z" * 50_000, None)], "", "work", "cursor", "big")
    assert long == 1 and "[cut" in db.resume_conversation(c, "l")["last_messages"][0]["content"]


@pytest.mark.parametrize("text, secret", [
    ("DB_PASSWORD=correct-horse", "correct-horse"), ("export STRIPE_API_KEY=abcdef123456", "abcdef123456"),
    ("postgres://bob:s3cretpw@db.example.com/x", "s3cretpw"), ("Authorization: Bearer abcdefghij0123456789xyz", "abcdefghij0123456789xyz"),
    ("AIza" + "b" * 35, "AIza" + "b" * 35), ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.SflKxwRJSMeKKF", "SflKxwRJSMeKKF")])
def test_secrets_in_chats_are_removed(text, secret):
    c = db.connect()
    db.add_transcript(c, "s", [("user", "here:\n" + text + "\nthanks", None)])
    got = c.execute("SELECT content FROM messages").fetchone()[0]
    assert secret not in got and "thanks" in got and secret not in c.execute("SELECT title FROM conversations").fetchone()[0]


def test_ordinary_code_stays_readable():
    code = "token = get_token()\nMAX_TOKENS=4096\nhttps://example.com:8080/a@b\nAPI_KEY=$KEY"
    assert db.redact_chat(code) == code


def test_private_chat_is_hidden_from_other_accounts_and_the_hosted_account(monkeypatch):
    c = db.connect()
    db.add_transcript(c, "p", [("user", "zebra plan", None)], "Zebra", "personal", "codex", "shop")
    me, other = identity.Identity("personal", "codex"), identity.Identity("work", "cursor")
    tok = identity.bind(me)
    db.set_chat_private(c, "p")
    assert db.resume_conversation(c, "p")["private"]
    identity.unbind(tok); tok = identity.bind(other)
    assert not db.list_conversations(c) and not db.search_messages(c, "zebra") and db.resume_conversation(c, "p") is None
    assert "Zebra" not in db.project_context(c, "shop") and not db.list_projects(c) and "Zebra" not in str(db.tree(c))
    with pytest.raises(ValueError):
        db.forget_chat(c, "p")
    identity.unbind(tok)
    sent = []
    monkeypatch.setattr(cloud, "token", lambda: "t")
    monkeypatch.setattr(cloud, "_call", lambda m, p, body=None, *a, **k: sent.append(body) or {})
    db.add_transcript(c, "open", [("user", "public plan", None)])
    cloud.push(c)
    assert "public plan" in json.dumps(sent) and "zebra" not in json.dumps(sent).lower()


def test_deleted_chat_stays_deleted_everywhere(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    tool_files(tmp_path / "user")

    def device(name):
        monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / name))
        monkeypatch.setattr(sync, "device_id", lambda: name)
        permissions.grant("write", shared); permissions.grant("read", shared)
        return db.connect()
    a = device("alpha"); capture.turn("claude-code"); capture.run(a)
    sync.sync_folder(a, shared, interactive=False)
    b = device("beta"); sync.sync_folder(b, shared, interactive=False)
    assert db.resume_conversation(b, "cc-s1")["last_messages"][-1]["content"] == "yes"  # resume on another computer
    assert db.forget_chat(b, "cc-s1") == 5 and not db.search_messages(b, "cart")
    sync.sync_folder(b, shared, interactive=False)
    a = device("alpha"); sync.sync_folder(a, shared, interactive=False)
    f = tmp_path / "user/.claude/projects/x/s1.jsonl"
    f.write_text(f.read_text() + json.dumps({"type": "user", "message": {"content": "more"}}))
    capture.run(a); sync.sync_folder(a, shared, interactive=False)
    assert not db.list_conversations(a) and not a.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    out = shared / "x.db"
    bundle.export_to(a, out, interactive=False)
    assert b"s1.jsonl" not in out.read_bytes()


def test_resume_in_a_new_chat_finds_the_earlier_one():
    c = db.connect()
    db.add_transcript(c, "old", [("user", "build it", time.time() - 7200), ("assistant", "half done", time.time() - 7100)], "", "a", "codex", "shop")
    db.add_transcript(c, "new", [("user", "resume", time.time())], "", "a", "claude-code", "shop")
    assert db.resume_conversation(c, project="shop")["conv_id"] == db.resume_conversation(c)["conv_id"] == "old"


def test_nobody_adds_to_a_deleted_or_private_chat(monkeypatch):
    from ctxvault import mcp_server
    c = db.connect()
    db.add_transcript(c, "d", [("user", "hi", None)]); db.forget_chat(c, "d")
    db.add_transcript(c, "p", [("user", "hi", None)], "", "someone", "codex")
    with c:
        c.execute("UPDATE conversations SET meta='{\"private\":1}' WHERE id='p'")
    for i in ("d", "p"):
        assert mcp_server.save_transcript_chunk(i, [{"role": "user", "content": "x"}]).startswith("error")
    assert mcp_server.save_transcript_chunk("n", [{"role": "user", "content": "x"}]) == "added 1 of 1"


def test_latest_is_the_last_saved_even_in_the_same_instant(monkeypatch):
    c, now = db.connect(), time.time()
    monkeypatch.setattr(db.time, "time", lambda: now)
    for i in "zyx":
        db.add_conversation(c, i, i, "a", "codex", project="shop"); db.add_message(c, i, "user", f"chat {i}")
        db.save_checkpoint(c, CLAUDE, f"state {i}", "go on", "shop")
    assert db.resume_conversation(c, project="shop")["conv_id"] == db.list_conversations(c)[0]["id"] == "x"
    assert "state x" in db.last_checkpoint(c, "shop")["body"]


def test_cli_resume(tmp_path, monkeypatch, capsys):
    import io
    tool_files(tmp_path / "user")
    monkeypatch.setattr("sys.stdin", io.StringIO("y\nn\nn\nn\nn\n"))
    cli.main(["capture"])
    out = capsys.readouterr().out
    assert "Claude Code    on         1 chats" in out and "Codex          off" in out and "Cursor" in out
    for args in (["checkpoint", "Cart done", "Add tests", "--project", "shop"], ["resume", "--project", "shop", "--text"],
                 ["resume", "--conv", "cc-s1", "--at", "2", "--text"], ["chat", "private", "cc-s1"], ["chat", "rm", "cc-s1"]):
        cli.main(args)
    out = capsys.readouterr().out
    assert "Next: Add tests" in out and "**User:** yes" in out and "deleted 5 messages" in out


def test_resume_in_another_tool_through_a_link(server):
    base, _ = server
    c = db.connect()
    db.add_transcript(c, "cc-9", [("user", "plan the menu", 1), ("assistant", "soup first", 2), ("user", "then bread", 3)], "", "personal", "claude-code", "cafe")
    _, tok = connectors.create(c, "chat", "chatgpt")
    out = asyncio.run(call(connectors.link(base, tok), ("resume_conversation", {"project": "cafe"}), ("resume_conversation", {"conv_id": "cc-9", "at": 2}),
                           ("save_checkpoint", {"summary": "menu half done", "next_steps": "pick a dessert", "project": "cafe"}), ("start_session", {"project": "cafe"})))
    assert json.loads(out[1])["last_messages"][-1]["content"] == "then bread" and "then bread" not in out[2]
    assert "saved checkpoint" in out[3] and "pick a dessert" in out[4]
    assert http(base, "/api/capture", token=tok)[0] == 403 and http(base, "/api/chats/cc-9", "DELETE", token=tok)[0] == 403
    assert "soup first" in http(base, "/api/chats/cc-9/text?at=2")[1]["text"]
    s, d = http(base, "/api/capture")
    assert s == 200 and not any(t["on"] for t in d["tools"])
    assert http(base, "/api/chats/cc-9", "DELETE")[1]["deleted"] == 3 and http(base, "/api/chats/cc-9")[0] == 404
