"""Importers. Every file read goes through permissions.require()."""
import json
from pathlib import Path

from . import db, paths, permissions


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def ingest_claude_code_file(conn, path, account=None, interactive=None, _approved=False, project=None) -> dict:
    from . import capture
    p = Path(path) if _approved else permissions.require("read", path, "import Claude Code session transcript", interactive)
    conv_id = "cc-" + p.stem
    rows, cwd, title = [], None, ""
    for line in p.read_text("utf-8", errors="replace").splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        cwd = cwd or o.get("cwd")
        if o.get("type") == "summary" and o.get("summary") and not title:
            title = str(o["summary"])
        msg = o.get("message") or {}
        role = msg.get("role") or o.get("type")
        if role not in ("user", "assistant"):
            continue
        rows.append((role, _text(msg.get("content")), capture._ts(o.get("timestamp"))))
    # Several sessions in one folder are several chats of one project: group them by the folder name.
    project = project or (str(cwd).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] if cwd else None)
    if not title:  # first real thing the user asked, so chats in a project can be told apart
        title = db.chat_title(rows)
    added = db.add_transcript(conn, conv_id, rows, title, account, "claude-code", project)
    return {"conv_id": conv_id, "added": added, "project": project, "title": title}


def ingest_claude_code_dir(conn, root=None, account=None, interactive=None) -> list:
    root = Path(root) if root else paths.claude_code_dir() / "projects"
    r = permissions.require("read", root, "scan Claude Code sessions folder", interactive)
    return [ingest_claude_code_file(conn, f, account, _approved=True) for f in sorted(r.rglob("*.jsonl"))]


def import_claude_export(conn, path, account=None, interactive=None) -> dict:
    """claude.ai data export `conversations.json` (format [assumption]: uuid, name, chat_messages[])."""
    from . import capture
    p = permissions.require("read", path, "import claude.ai export", interactive)
    data = json.loads(p.read_text("utf-8"))
    convs = msgs = 0
    for c in data:
        cid = "web-" + str(c.get("uuid") or c.get("id"))
        proj = c.get("project") if isinstance(c.get("project"), dict) else {}
        convs += 1
        rows = [("user" if m.get("sender") in ("human", "user") else "assistant", m.get("text") or _text(m.get("content")),
                 capture._ts(m.get("created_at"))) for m in c.get("chat_messages", [])]
        msgs += _conversation(conn, cid, c.get("name"), account, "claude.ai", proj.get("name") or None, rows)
    return {"conversations": convs, "messages_added": msgs}


def _conversation(conn, cid, title, account, client, project, rows):
    """rows: [(role, text, ts)]"""
    return db.add_transcript(conn, cid, rows, title, account, client, project)


def import_chatgpt_export(conn, path, account=None, interactive=None) -> dict:
    """ChatGPT data export `conversations.json`: each chat is a tree; follow the branch that was last shown."""
    p = permissions.require("read", path, "import ChatGPT export", interactive)
    convs = msgs = 0
    for c in json.loads(p.read_text("utf-8")):
        nodes = c.get("mapping") or {}
        nid = c.get("current_node") or next((k for k, n in nodes.items() if not n.get("children")), None)
        rows, seen = [], set()
        while nid in nodes and nid not in seen:
            seen.add(nid)
            m = nodes[nid].get("message") or {}
            role = (m.get("author") or {}).get("role")
            parts = (m.get("content") or {}).get("parts") or []
            text = "\n".join(x for x in parts if isinstance(x, str))
            if role in ("user", "assistant") and text.strip():
                rows.append((role, text, m.get("create_time")))
            nid = nodes[nid].get("parent")
        cid = c.get("conversation_id") or c.get("id")
        if rows and cid:
            convs += 1
            msgs += _conversation(conn, f"gpt-{cid}", c.get("title"), account, "chatgpt", None, rows[::-1])
    return {"conversations": convs, "messages_added": msgs}


def ingest_codex_dir(conn, root=None, account=None, interactive=None) -> dict:
    """Codex (ChatGPT login) sessions: ~/.codex/sessions/**/rollout-*.jsonl."""
    import os
    root = Path(root) if root else Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    r = permissions.require("read", root, "import Codex sessions", interactive)
    convs = msgs = 0
    for f in sorted(r.rglob("*.jsonl")):
        rows, sid, cwd = [], f.stem, None
        for line in f.read_text("utf-8", errors="replace").splitlines():
            try:
                o = json.loads(line)
            except ValueError:
                continue
            pl = o.get("payload") if isinstance(o, dict) else None
            if not isinstance(pl, dict):
                continue
            if o.get("type") == "session_meta":
                sid, cwd = pl.get("id") or sid, pl.get("cwd") or cwd
            elif o.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") in ("user", "assistant"):
                text = "\n".join(b.get("text", "") for b in pl.get("content") or [] if isinstance(b, dict))
                if text.strip():
                    rows.append((pl["role"], text, None))
        if rows:
            project = str(cwd).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] if cwd else None
            convs += 1
            msgs += _conversation(conn, f"codex-{sid}", "", account, "codex", project, rows)
    return {"conversations": convs, "messages_added": msgs}


_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target"}
_MANIFESTS = ("pyproject.toml", "package.json", "Cargo.toml", "go.mod", "pom.xml", "requirements.txt", "README.md")


def bootstrap_project(conn, root, account=None, interactive=None, project=None) -> str:
    """Scan a project folder (permission-gated, read-only) and save an architecture memory."""
    import os
    r = permissions.require("read", root, "scan project to generate architecture memory", interactive)
    name = project or r.name
    exts, tree = {}, []
    files = []
    for base, dirs, names in os.walk(r):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP)  # prune: never descend into node_modules etc.
        files += [Path(base) / n for n in sorted(names)]
        if len(files) > 20000:
            break
    for f in files:
        exts[f.suffix or f.name] = exts.get(f.suffix or f.name, 0) + 1
        if len(f.relative_to(r).parts) <= 2 and len(tree) < 60:
            tree.append(str(f.relative_to(r)).replace("\\", "/"))
    found = [m for m in _MANIFESTS if (r / m).exists()]
    top = ", ".join(f"{k}:{v}" for k, v in sorted(exts.items(), key=lambda x: -x[1])[:8])
    body = f"Manifests: {', '.join(found) or 'none'}\nFile types: {top}\nTop files:\n" + "\n".join(tree)
    return db.save_memory(conn, f"{name} architecture overview", body[:db.MAX_BODY], "fact", ["bootstrap"],
                          account=account, client="bootstrap", scope="project", project=name, dedup=False)
