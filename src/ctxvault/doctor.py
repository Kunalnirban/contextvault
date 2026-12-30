"""`ctxvault doctor`: is the vault healthy, and does the MCP server really answer?"""
import asyncio
import os
import shutil
import sqlite3
import sys
import time

from . import __version__, backup, capture, clients, db, paths


def checks(conn) -> list[tuple[str, bool, str]]:
    """(what, ok, detail) for every check. Changes nothing."""
    out = [("version", True, f"ctxvault {__version__}, Python {sys.version.split()[0]}, SQLite {sqlite3.sqlite_version}")]

    def check(what, fn):
        try:
            ok, detail = fn()
        except Exception as e:  # one broken part must not hide the others
            ok, detail = False, f"{type(e).__name__}: {e}"
        out.append((what, ok, detail))

    def integrity():
        r = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return r == "ok", str(paths.db_path()) if r == "ok" else f"{r}. Restore a backup: ctxvault restore"

    def index():
        gaps = [t for t, q in (("chats", "SELECT (SELECT COUNT(*) FROM messages)-(SELECT COUNT(*) FROM messages_fts)"),
                               ("memories", "SELECT (SELECT COUNT(*) FROM memories WHERE deleted=0)-(SELECT COUNT(*) FROM memories_fts)"))
                if conn.execute(q).fetchone()[0]]
        return not gaps, "complete" if not gaps else f"search misses some {' and '.join(gaps)}; fix with: ctxvault doctor --fix"

    def backups():
        b = backup.listing()
        return True, f"{len(b)} in {backup.folder()}, newest {time.strftime('%Y-%m-%d %H:%M', time.localtime(b[0].stat().st_mtime))}" if b else "none yet; one is made each day"

    def disk():
        free = shutil.disk_usage(paths.home()).free
        return free > 500_000_000, f"{free // 1_000_000_000} GB free"

    def access():
        if os.name == "nt":
            return True, "protected by your Windows account"
        mode = paths.home().stat().st_mode & 0o077
        return not mode, "only you can read it" if not mode else f"others can read it; run: chmod 700 '{paths.home()}'"

    check("vault file", integrity)
    check("search index", index)
    check("backups", backups)
    check("disk", disk)
    check("file access", access)
    check("MCP server", server)
    for s in clients.status():
        if s["installed"]:
            out.append((s["label"], s["state"] != "config unreadable", s["state"]))
    on = [s["label"] for s in capture.status(conn) if s["on"] and s["found"]]
    out.append(("chat capture", True, ", ".join(on) or "off; turn on with: ctxvault capture"))
    return out


def server() -> tuple[bool, str]:
    """Start the server exactly as an AI tool does, connect with the official client, and call a tool."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        cmd = clients.command_line()
        params = StdioServerParameters(command=cmd[0], args=cmd[1:] + ["serve"], env={**os.environ, "CTXVAULT_CLIENT": "doctor"})
        with open(os.devnull, "w") as quiet:
            async with stdio_client(params, errlog=quiet) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                result = await s.call_tool("status", {})
                return not result.isError, f"answers with {len(tools)} tools"
    start = time.monotonic()
    ok, text = asyncio.run(asyncio.wait_for(go(), 60))
    return ok, f"{text} in {time.monotonic() - start:.1f} s"


def fix(conn) -> None:
    """Rebuild the search index from the stored rows."""
    with conn:
        conn.execute("DELETE FROM messages_fts")
        conn.execute("INSERT INTO messages_fts(rowid,content) SELECT id,content FROM messages")
        conn.execute("DELETE FROM memories_fts")
        conn.execute("INSERT INTO memories_fts(rowid,title,body,tags) SELECT rowid,title,body,tags FROM memories WHERE deleted=0")
