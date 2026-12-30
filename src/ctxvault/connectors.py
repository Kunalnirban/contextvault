"""Personal links for tools that connect over HTTP (ChatGPT, claude.ai, another computer).

Each link belongs to one account and one tool, so its work is attributed correctly and it can be revoked alone.
Only a hash of the token is stored; the link is shown once."""
import hashlib
import secrets
import time
import uuid

from .identity import Identity

SCHEMA = """CREATE TABLE IF NOT EXISTS connectors(
  id TEXT PRIMARY KEY, account TEXT NOT NULL, client TEXT, token_hash TEXT UNIQUE NOT NULL,
  created_at REAL, last_used REAL,
  read_only INTEGER DEFAULT 0)"""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # 256-bit random tokens need no slow hash


def create(conn, account: str, client: str = "chatgpt", read_only: bool = False) -> tuple[str, str]:
    """Returns (id, token)."""
    if not (account or "").strip():
        raise ValueError("a connector needs an account name")
    cid, token = "c-" + uuid.uuid4().hex[:6], secrets.token_urlsafe(32)
    with conn:
        conn.execute("INSERT INTO connectors(id,account,client,token_hash,created_at,read_only) VALUES(?,?,?,?,?,?)",
                     (cid, account.strip()[:60], (client or "remote").strip()[:60], _hash(token), time.time(), int(read_only)))
    return cid, token


def resolve(conn, token: str) -> Identity | None:
    r = conn.execute("SELECT id,account,client,last_used,read_only FROM connectors WHERE token_hash=?", (_hash(token),)).fetchone()
    if not r:
        return None
    if time.time() - (r["last_used"] or 0) > 60:  # no write on every request
        with conn:
            conn.execute("UPDATE connectors SET last_used=? WHERE id=?", (time.time(), r["id"]))
    return Identity(r["account"], r["client"], remote=True, read_only=bool(r["read_only"]))


def list_all(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id,account,client,created_at,last_used,read_only FROM connectors ORDER BY created_at")]


def revoke(conn, cid: str) -> bool:
    with conn:
        return conn.execute("DELETE FROM connectors WHERE id=?", (cid,)).rowcount > 0


def link(base: str, token: str) -> str:
    return f"{base.rstrip('/')}/c/{token}/mcp"
