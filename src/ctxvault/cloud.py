"""Hosted sync + remote MCP through kunalyadav.co.in/context-vault (shared ByteLabs account, email code sign-in).

`ctxvault cloud login` emails you a 6-digit code; you type it in; a 30-day session token is stored in the vault
home (0600). `ctxvault cloud sync` pushes/pulls rows with the same idempotent, newest-wins merge as file sync.
`ctxvault cloud connector` prints a personal MCP URL to add as a custom connector in claude.ai.

Set CTXVAULT_CLOUD_ENCRYPT=1 + CTXVAULT_PASSPHRASE to upload ciphertext only (then the hosted MCP tools cannot
search those rows; the local app still can)."""
import base64
import json
import os
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import crypto, db, paths, permissions

DEFAULT_URL = "https://kunalyadav.co.in"
PLURAL = {"memory": "memories", "conversation": "conversations", "message": "messages", "tombstone": "tombstones"}
# The hosted service only stores these kinds. The task board and skills sync through a folder, Turso or your own server.
BATCH = 100


class CloudError(RuntimeError):
    pass


def base_url() -> str:
    return os.environ.get("CTXVAULT_CLOUD_URL", DEFAULT_URL).rstrip("/")


def _token_file():
    return paths.home() / "cloud_token"


def _call(method, path, body=None, token=None, interactive=None):
    url = base_url() + path
    permissions.require("network", urlparse(url).hostname or "", "talk to your Context Vault cloud account", interactive)
    headers = {"Content-Type": "application/json", "User-Agent": "ctxvault"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error") or str(e)
        except ValueError:
            msg = str(e)
        raise CloudError(msg) from e


def request_code(email, signup=None, interactive=None):
    """signup: None to sign in, or dict(name, country, phone) to create the shared account."""
    body = {"email": email, "mode": "signin", "source": "context-vault"}
    if signup:
        body.update({"mode": "signup", "marketing": False, **signup})
    return _call("POST", "/api/mdv/auth/request", body, interactive=interactive)


def verify_code(email, code, interactive=None) -> str:
    out = _call("POST", "/api/mdv/auth/verify", {"email": email, "code": str(code).strip()}, interactive=interactive)
    paths.home().mkdir(parents=True, exist_ok=True)
    f = _token_file()
    f.write_text(out["token"], "utf-8")
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
    return out["user"]["email"]


def logout():
    _token_file().unlink(missing_ok=True)


def token() -> str:
    try:
        return _token_file().read_text("utf-8").strip()
    except FileNotFoundError:
        raise CloudError("not signed in; run: ctxvault cloud login") from None


def _wrap(obj) -> str:
    raw = json.dumps(obj)
    if os.environ.get("CTXVAULT_CLOUD_ENCRYPT") == "1":
        return "enc:" + base64.b64encode(crypto.encrypt(raw.encode(), crypto.passphrase())).decode()
    return raw


def _unwrap(payload: str):
    if payload.startswith("enc:"):
        payload = crypto.decrypt(base64.b64decode(payload[4:]), crypto.passphrase()).decode()
    return json.loads(payload)


def _state(conn, key, default=None):
    r = conn.execute("SELECT value FROM sync_state WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def _set_state(conn, key, value):
    with conn:
        conn.execute("INSERT OR REPLACE INTO sync_state VALUES(?,?)", (key, str(value)))


def push(conn, interactive=None) -> int:
    """Uploads rows changed since the last push (all rows the first time)."""
    tok = token()
    conn.execute("CREATE TABLE IF NOT EXISTS cloud_pushed(kind TEXT, id TEXT, updated REAL, PRIMARY KEY(kind,id))")
    done = {(r[0], r[1]): r[2] for r in conn.execute("SELECT kind,id,updated FROM cloud_pushed")}
    data = db.export_rows(conn)
    private = {c["id"] for c in data["conversations"] if json.loads(c["meta"] or "{}").get("private")}  # never uploaded
    data["conversations"] = [c for c in data["conversations"] if c["id"] not in private]
    data["messages"] = [m for m in data["messages"] if m["conv_id"] not in private]
    items = [("memory", m["id"], m["updated_at"] or 0, m) for m in data["memories"]]
    items += [("conversation", c["id"], c["updated_at"] or 0, c) for c in data["conversations"]]
    items += [("message", m["content_hash"], m["ts"] or 0, m) for m in data["messages"]]
    items += [("tombstone", t["id"], t["deleted_at"] or 0, t) for t in data["tombstones"] if not t["id"].startswith(("task:", "skill:", "conv:", "msg:"))]
    # Exact tracking (not a timestamp cutoff): imported history can carry old timestamps.
    items = [i for i in items if done.get((i[0], i[1]), -1) < i[2]]
    for i in range(0, len(items), BATCH):
        chunk = items[i:i + BATCH]
        rows = [{"kind": k, "id": id_, "updated": upd, "payload": _wrap(obj)} for k, id_, upd, obj in chunk]
        _call("POST", "/api/ctxvault/sync/push", {"rows": rows}, tok, interactive)
        with conn:
            conn.executemany("INSERT OR REPLACE INTO cloud_pushed VALUES(?,?,?)", [(k, id_, upd) for k, id_, upd, _ in chunk])
    return len(items)


def _whole(r, d):
    """A row written by something other than this client can lack fields. Fill them in, or skip the row: one odd row
    must not stop every later sync."""
    if not isinstance(d, dict):
        return None
    if r["kind"] == "memory":
        body = d.get("body") or d.get("content")
        if not body:
            return None
        kind, tags, when = d.get("type") or d.get("kind"), d.get("tags") or [], d.get("updated_at") or r["updated"]
        return {**{k: d.get(k) for k in ("conv_id", "source_account", "source_client", "supersedes_id")},
                "id": d.get("id") or r["id"], "type": kind if kind in db.TYPES else "note",
                "title": d.get("title") or body.split("\n")[0][:120], "body": body,
                "tags": tags if isinstance(tags, str) else json.dumps(tags), "created_at": d.get("created_at") or when,
                "updated_at": when, "deleted": d.get("deleted") or 0, "project": d.get("project") or None,
                "scope": d.get("scope") or ("project" if d.get("project") else "global"), "visibility": d.get("visibility") or "shared"}
    need = {"conversation": ("id", "title", "account_id", "client", "started_at", "updated_at", "meta"),
            "message": ("conv_id", "seq", "role", "content", "content_hash", "ts", "meta"), "tombstone": ("id", "deleted_at")}
    return d if all(k in d for k in need[r["kind"]]) else None


def pull(conn, interactive=None) -> dict:
    tok = token()
    cursor = int(_state(conn, "cloud_cursor", 0))
    total = {"memories": 0, "conversations": 0, "messages": 0}
    while True:
        out = _call("GET", f"/api/ctxvault/sync/pull?since={cursor}", None, tok, interactive)
        data = {"memories": [], "conversations": [], "messages": [], "tombstones": []}
        for r in out["rows"]:
            if r["kind"] in PLURAL:
                row = _whole(r, _unwrap(r["payload"]))
                if row:
                    data[PLURAL[r["kind"]]].append(row)
        for k, v in db.import_rows(conn, data).items():
            total[k] = total.get(k, 0) + v
        cursor = out["cursor"]
        _set_state(conn, "cloud_cursor", cursor)
        if not out.get("more"):
            break
    return total


def sync(conn, interactive=None) -> dict:
    pulled = pull(conn, interactive)
    pushed = push(conn, interactive)
    _set_state(conn, "last_sync", time.strftime("%Y-%m-%dT%H:%M:%S"))
    return {"pulled": pulled, "pushed": pushed}


def status(interactive=None):
    return _call("GET", "/api/ctxvault/status", None, token(), interactive)


def connector(label="claude.ai", interactive=None) -> str:
    return _call("POST", "/api/ctxvault/connector", {"label": label}, token(), interactive)["url"]


def revoke_connectors(interactive=None):
    return _call("DELETE", "/api/ctxvault/connector", None, token(), interactive)


def feedback(message, kind="feedback", interactive=None):
    """Send feedback to the maintainer (answered by email)."""
    return _call("POST", "/api/ctxvault/feedback", {"message": message, "kind": kind}, token(), interactive)
