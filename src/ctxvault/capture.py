"""Copy chats that AI tools keep on this computer into the vault, so any tool or account can continue them.

Only what you typed and what the assistant answered is copied: no tool output, file contents or hidden reasoning.
A tool's folder is read only after you allow it, and its files are never changed. The formats belong to the tools and
can change, so an unreadable file is skipped, never guessed at."""
import json
import os
import re
import sqlite3
import time
from collections import namedtuple
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from . import db, identity, ingest, paths, permissions

Chat = namedtuple("Chat", "id title project rows")  # rows: [(role, text, timestamp or None)]
SCHEMA = "CREATE TABLE IF NOT EXISTS captured(path TEXT PRIMARY KEY, stamp TEXT);"
UNSUPPORTED = {"cursor": "Cursor", "vscode": "VS Code", "windsurf": "Windsurf", "claude-desktop": "Claude Desktop"}


def _lines(p):
    if p.suffix == ".zst":  # Codex compresses older sessions
        import io
        import zstandard
        with p.open("rb") as f:
            text = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(f), "utf-8", errors="replace").read()
    else:
        text = p.read_text("utf-8", errors="replace")
    for line in text.splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue  # the tool may be writing the last line right now
        if isinstance(o, dict):
            yield o


def _ts(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() if v else None
    except ValueError:
        return None


def _folder(path):
    return str(path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None if path else None


def _parts(content):
    """Text of Gemini-style content: a string, or parts where thoughts and tool calls are left out."""
    if isinstance(content, dict):
        content = content.get("parts")
    if isinstance(content, str):
        return content
    return "\n".join(p["text"] for p in content or [] if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought"))


def _claude(p):
    rows, cwd, title = [], None, ""
    for o in _lines(p):
        cwd = cwd or o.get("cwd")
        title = title or (str(o.get("summary") or "") if o.get("type") == "summary" else "")
        m = o.get("message") if isinstance(o.get("message"), dict) else {}
        if o.get("type") in ("user", "assistant") and not o.get("isSidechain") and not o.get("isMeta"):
            rows.append((o["type"], ingest._text(m.get("content")), _ts(o.get("timestamp"))))
    return Chat("cc-" + p.stem, title, _folder(cwd), rows)


def _codex(p):
    rows, sid, cwd = [], None, None
    for o in _lines(p):
        pl = o.get("payload")
        if not isinstance(pl, dict):
            continue
        if o.get("type") == "session_meta":
            sid, cwd = sid or pl.get("id"), cwd or pl.get("cwd")
        elif o.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") in ("user", "assistant"):
            text = "\n".join(b.get("text") or "" for b in pl.get("content") or [] if isinstance(b, dict))
            if not re.match(r"\s*(<(environment_context|user_instructions|permissions|INSTRUCTIONS)|# AGENTS\.md)", text):
                rows.append((pl["role"], text, _ts(o.get("timestamp"))))
    return Chat(f"codex-{sid or p.name.split('.')[0]}", "", _folder(cwd), rows)


def _antigravity(p):
    cid = p.parents[2].name
    info = _antigravity_index(p.parents[4]).get(cid, {})
    if info.get("parent"):
        return None  # a helper agent's own log, not a chat with you
    rows = []
    for o in _lines(p):
        text = o.get("content")
        if not isinstance(text, str):
            continue
        if o.get("type") == "USER_INPUT":
            m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
            rows.append(("user", m.group(1).strip() if m else text, _ts(o.get("created_at"))))
        elif o.get("type") == "PLANNER_RESPONSE":
            rows.append(("assistant", text, _ts(o.get("created_at"))))
    return Chat("agy-" + cid, info.get("title", ""), info.get("project"), rows)


def _antigravity_index(root):
    try:
        c = sqlite3.connect(f"{(root / 'conversation_summaries.db').as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            out = {}
            for cid, title, uris, parent in c.execute(
                    "SELECT conversation_id,title,workspace_uris,parent_conversation_id FROM conversation_summaries"):
                try:
                    uri = (json.loads(uris or "[]") or [None])[0]
                except ValueError:
                    uri = None
                out[cid] = {"title": title, "project": _folder(unquote(uri)) if isinstance(uri, str) else None, "parent": parent}
            return out
        finally:
            c.close()
    except sqlite3.Error:
        return {}


def _gemini(p):
    try:
        doc = json.loads(p.read_text("utf-8"))  # older versions: one JSON document
    except ValueError:
        doc = None
    items = [doc] if isinstance(doc, dict) else list(_lines(p))
    meta, msgs = {}, {}
    for o in items:
        if "$rewindTo" in o:  # the user went back: later messages no longer belong to the chat
            ids = list(msgs)
            for i in ids[ids.index(o["$rewindTo"]):] if o["$rewindTo"] in msgs else ids:
                del msgs[i]
            continue
        new = o.get("$set") if isinstance(o.get("$set"), dict) else o
        meta.update({k: new[k] for k in ("sessionId", "directories", "summary", "kind") if k in new})
        if isinstance(new.get("messages"), list):
            msgs = {m.get("id") or n: m for n, m in enumerate(new["messages"]) if isinstance(m, dict)}
        elif o.get("type"):
            msgs[o.get("id") or len(msgs)] = o  # a message is written again when it grows
    if meta.get("kind") == "subagent":
        return None
    marker = p.parents[1] / ".project_root"
    project = _folder(marker.read_text("utf-8").strip()) if marker.exists() else p.parents[1].name
    if re.fullmatch(r"[0-9a-f]{64}", project or ""):
        project = _folder((meta.get("directories") or [None])[0])
    rows = [("user" if m["type"] == "user" else "assistant", _parts(m.get("content")), _ts(m.get("timestamp")))
            for m in msgs.values() if m.get("type") in ("user", "gemini")]
    return Chat(f"gemini-{meta.get('sessionId') or p.stem}", meta.get("summary") or "", project, rows)


def _qwen(p):
    rows, cwd, sid = [], None, None
    for o in _lines(p):
        cwd, sid = cwd or o.get("cwd"), sid or o.get("sessionId")
        if o.get("type") in ("user", "assistant") and not o.get("subtype") and o.get("provenance") != "system":
            rows.append((o["type"], _parts(o.get("message")), _ts(o.get("timestamp"))))
    return Chat(f"qwen-{sid or p.stem}", "", _folder(cwd), rows)


def _env(name, *default):
    return Path(os.environ[name]) if os.environ.get(name) else Path.home().joinpath(*default)


# tool: (label, folder, file patterns, reader)
SOURCES = {
    "claude-code": ("Claude Code", lambda: _env("CLAUDE_CONFIG_DIR", ".claude") / "projects", ("*/*.jsonl",), _claude),
    "codex": ("Codex", lambda: _env("CODEX_HOME", ".codex") / "sessions", ("**/*.jsonl", "**/*.jsonl.zst"), _codex),
    "antigravity": ("Antigravity", lambda: Path.home() / ".gemini" / "antigravity",
                    ("brain/*/.system_generated/logs/transcript_full.jsonl",), _antigravity),
    "gemini-cli": ("Gemini CLI", lambda: Path.home() / ".gemini" / "tmp", ("*/chats/session-*.json", "*/chats/session-*.jsonl"), _gemini),
    "qwen-code": ("Qwen Code", lambda: Path.home() / ".qwen" / "projects", ("*/chats/*.jsonl",), _qwen),
}


# ---------- settings ----------
def _skip_file():
    return paths.home() / "capture_skip.json"


def skipped() -> list[str]:
    """Projects whose chats are never copied."""
    try:
        return json.loads(_skip_file().read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return []


def skip(project, on=True) -> list[str]:
    now = sorted({p for p in skipped() if p.lower() != project.lower()} | ({project} if on else set()))
    paths.home().mkdir(parents=True, exist_ok=True)
    _skip_file().write_text(json.dumps(now), "utf-8")
    return now


def status(conn) -> list[dict]:
    out = []
    for key, (label, root, _, _) in SOURCES.items():
        d = root()
        out.append({"client": key, "label": label, "path": str(d), "found": d.is_dir(), "on": permissions.allowed("read", d),
                    "chats": conn.execute("SELECT COUNT(*) FROM conversations WHERE client=?", (key,)).fetchone()[0]})
    return out


def turn(tool, on=True) -> None:
    root = SOURCES[tool][1]()
    if on:
        permissions.grant("read", root)
    else:
        permissions.revoke("read", root)
        if permissions.allowed("read", root):
            raise ValueError(f"a wider permission still covers {root}; see: ctxvault grants")


# ---------- copying ----------
def run(conn, tools=None, seconds=None) -> dict:
    """Copy new messages from every allowed folder, newest files first. `seconds` limits the time spent; the rest
    follows on the next run. Unchanged files are not opened."""
    stop = time.monotonic() + seconds if seconds else None
    seen = dict(conn.execute("SELECT path,stamp FROM captured").fetchall())
    ignore = {p.lower() for p in skipped()}
    todo = []
    for tool in tools or SOURCES:
        _, root, patterns, read = SOURCES[tool]
        d = root()
        if not d.is_dir() or not permissions.allowed("read", d):
            continue
        for pattern in patterns:
            for p in d.glob(pattern):
                try:
                    s = p.stat()
                except OSError:
                    continue
                stamp = f"{s.st_mtime_ns}:{s.st_size}"
                if seen.get(str(p)) != stamp:
                    todo.append((s.st_mtime, str(p), stamp, tool, read))
    out = {"chats": 0, "messages": 0, "unreadable": 0, "waiting": 0}
    for n, (mtime, path, stamp, tool, read) in enumerate(sorted(todo, reverse=True, key=lambda t: t[0])):
        if stop and time.monotonic() > stop:
            out["waiting"] = len(todo) - n
            break
        try:
            chat = read(Path(path))
        except Exception:  # someone else's format changed; never break a session over it
            out["unreadable"] += 1
            chat = None
        if chat and chat.rows and (chat.project or "").lower() not in ignore:
            added = db.add_transcript(conn, chat.id, chat.rows, chat.title, identity.local(tool).account, tool,
                                      db.known_project(conn, chat.project), mtime)
            out["chats"] += added > 0
            out["messages"] += added
        with conn:
            conn.execute("INSERT OR REPLACE INTO captured VALUES(?,?)", (path, stamp))
    return out


def quick(conn) -> None:
    """Before a session starts or resumes: bring in the latest chats, without making anyone wait long."""
    try:
        run(conn, seconds=2)
    except (OSError, sqlite3.Error):
        pass
