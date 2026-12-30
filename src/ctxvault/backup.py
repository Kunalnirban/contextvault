"""Backups of the vault file: one a day, one before every upgrade or restore, the newest 7 kept."""
import os
import sqlite3
import time
from pathlib import Path

from . import paths

KEEP = 7


def folder() -> Path:
    return paths.home() / "backups"


def listing() -> list[Path]:
    """Newest first."""
    return sorted(folder().glob("ctxvault-*.db"), key=lambda p: p.name, reverse=True)


def make(conn, why="manual") -> Path:
    """A consistent copy, also while other tools are writing."""
    d = folder()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"ctxvault-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9 // 1000:06d}-{why}.db"  # never the same name twice
    tmp = d / f"{p.name}.{os.getpid()}.tmp"
    dst = sqlite3.connect(str(tmp))
    try:
        conn.backup(dst)
        ok = dst.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file
    finally:
        dst.close()
    if not ok:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("the vault file is damaged; no backup made, older backups kept. Run: ctxvault doctor")
    tmp.replace(p)
    for old in listing()[KEEP:]:
        old.unlink(missing_ok=True)
    return p


def daily(conn) -> Path | None:
    """At most one a day, whichever tool gets here first."""
    last = listing()
    if last and time.time() - last[0].stat().st_mtime < 86400:
        return None
    if not conn.execute("SELECT EXISTS(SELECT 1 FROM memories) OR EXISTS(SELECT 1 FROM messages) OR EXISTS(SELECT 1 FROM tasks)").fetchone()[0]:
        return None
    return make(conn, "daily")


def restore(conn, name) -> Path:
    """Put a backup back. The current content is saved first, so this can be undone. Returns that safety copy."""
    src = next((p for p in listing() if p.name == name), None) or Path(name).expanduser()
    if not src.is_file():
        raise ValueError(f"no such backup: {name}")
    s = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    try:
        if s.execute("PRAGMA quick_check").fetchone()[0] != "ok" or not s.execute(
                "SELECT 1 FROM sqlite_master WHERE name='memories'").fetchone():
            raise ValueError(f"{src} is not a healthy vault")
        safety = make(conn, "before-restore")
        s.backup(conn)  # through SQLite, so tools that have the vault open simply see the restored content
    except sqlite3.DatabaseError as e:
        raise ValueError(f"{src} is not a healthy vault ({e})") from e
    finally:
        s.close()
    return safety
