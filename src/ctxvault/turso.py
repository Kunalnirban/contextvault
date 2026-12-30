"""Turso cloud sync over Turso's documented HTTP pipeline API (POST /v2/pipeline, Bearer token). Stdlib only.

Local SQLite stays the working copy. `push` upserts every row into one remote table (newest `updated` wins),
`pull` compares versions row by row (so a device that was offline for a week is never skipped) and merges what is
new with the same idempotent importer used for files. Optional end-to-end encryption of payloads (CTXVAULT_TURSO_ENCRYPT=1 + CTXVAULT_PASSPHRASE) means the
cloud only ever stores ciphertext.

Config (env, never files): CTXVAULT_TURSO_URL (https://<db>-<org>.turso.io), CTXVAULT_TURSO_TOKEN."""
import base64
import json
import os
import time
import urllib.request
from urllib.parse import urlparse

from . import crypto, db, permissions

TABLE = ("CREATE TABLE IF NOT EXISTS ctxvault_rows(kind TEXT NOT NULL, id TEXT NOT NULL, updated REAL NOT NULL, "
         "payload TEXT NOT NULL, PRIMARY KEY(kind,id))")
UPSERT = ("INSERT INTO ctxvault_rows(kind,id,updated,payload) VALUES(?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET "
          "updated=excluded.updated, payload=excluded.payload WHERE excluded.updated > ctxvault_rows.updated")
BATCH = 100


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": str(v)}


def _val(cell):
    if cell.get("type") == "null":
        return None
    v = cell.get("value")
    return {"integer": int, "float": float}.get(cell["type"], lambda x: x)(v)


class Turso:
    def __init__(self, url=None, token=None, interactive=None):
        self.url = (url or os.environ.get("CTXVAULT_TURSO_URL", "")).rstrip("/")
        self.token = token or os.environ.get("CTXVAULT_TURSO_TOKEN", "")
        if not self.url or not self.token:
            raise RuntimeError("set CTXVAULT_TURSO_URL and CTXVAULT_TURSO_TOKEN")
        if self.url.startswith("libsql://"):
            self.url = "https://" + self.url[len("libsql://"):]
        host = urlparse(self.url).hostname or ""
        permissions.require("network", host, "sync memories with your Turso database", interactive)

    def execute_many(self, stmts):
        """stmts: [(sql, args)] -> list of row lists. One HTTP round trip."""
        reqs = [{"type": "execute", "stmt": {"sql": q, "args": [_arg(a) for a in args]}} for q, args in stmts]
        reqs.append({"type": "close"})
        req = urllib.request.Request(self.url + "/v2/pipeline", json.dumps({"requests": reqs}).encode(),
                                     {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            out = json.load(r)
        rows = []
        for res in out["results"][:-1]:
            if res.get("type") != "ok":
                raise RuntimeError(f"turso error: {res.get('error')}")
            rows.append([[_val(c) for c in row] for row in res["response"]["result"]["rows"]])
        return rows

    def _wrap(self, obj) -> str:
        raw = json.dumps(obj)
        if os.environ.get("CTXVAULT_TURSO_ENCRYPT") == "1":
            return "enc:" + base64.b64encode(crypto.encrypt(raw.encode(), crypto.passphrase())).decode()
        return raw

    def _unwrap(self, payload: str):
        if payload.startswith("enc:"):
            payload = crypto.decrypt(base64.b64decode(payload[4:]), crypto.passphrase()).decode()
        return json.loads(payload)

    @staticmethod
    def _items(data):
        """(kind, id, version, row) for every row the vault syncs."""
        spec = (("memory", "memories", "id", "updated_at"), ("conversation", "conversations", "id", "updated_at"),
                ("message", "messages", "content_hash", "ts"), ("tombstone", "tombstones", "id", "deleted_at"),
                ("task", "tasks", "id", "updated_at"), ("task_event", "task_events", "id", "ts"),
                ("agent_message", "agent_messages", "uid", "ts"), ("skill", "skills", "name", "updated_at"),
                ("skill_use", "skill_uses", "id", "ts"))
        return [(kind, r[key], float(r[ver] or 0), r) for kind, rows, key, ver in spec for r in data[rows]]

    def _remote_versions(self):
        self.execute_many([(TABLE, [])])
        (rows,) = self.execute_many([("SELECT kind,id,updated FROM ctxvault_rows", [])])
        return {(k, i): float(u) for k, i, u in rows}

    def push(self, conn) -> int:
        remote = self._remote_versions()
        items = [i for i in self._items(db.export_rows(conn)) if remote.get((i[0], i[1]), -1.0) < i[2]]
        for n in range(0, len(items), BATCH):
            self.execute_many([(UPSERT, [k, id_, upd, self._wrap(obj)]) for k, id_, upd, obj in items[n:n + BATCH]])
        # A chat deleted here is erased from the database too, not only marked.
        gone = {r[0] for r in conn.execute("SELECT id FROM tombstones WHERE id LIKE 'conv:%' OR id LIKE 'msg:%'")}
        drop = [(k, i) for k, i in remote if f"{ {'conversation': 'conv', 'message': 'msg'}.get(k)}:{i}" in gone]
        for n in range(0, len(drop), BATCH):
            self.execute_many([("DELETE FROM ctxvault_rows WHERE kind=? AND id=?", list(key)) for key in drop[n:n + BATCH]])
        return len(items)

    def pull(self, conn) -> dict:
        remote = self._remote_versions()
        have = {(k, i): v for k, i, v, _ in self._items(db.export_rows(conn))}
        # a memory deleted here still exists remotely until the next push: do not fetch it again
        dead = {i for k, i in have if k == "tombstone"}
        want = [key for key, ver in remote.items() if have.get(key, -1.0) < ver and
                ({"conversation": "conv:", "message": "msg:", "task": "task:", "skill": "skill:"}.get(key[0], "") + key[1]) not in dead]
        data = {k: [] for k in db.ROW_KINDS}
        plural = {"memory": "memories", "conversation": "conversations", "message": "messages", "tombstone": "tombstones",
                  "task": "tasks", "task_event": "task_events", "agent_message": "agent_messages",
                  "skill": "skills", "skill_use": "skill_uses"}
        for n in range(0, len(want), BATCH):
            for rows in self.execute_many([("SELECT kind,payload FROM ctxvault_rows WHERE kind=? AND id=?", list(key))
                                           for key in want[n:n + BATCH]]):
                for kind, payload in rows:
                    if kind in plural:  # kinds from a newer version are left alone
                        data[plural[kind]].append(self._unwrap(payload))
        counts = db.import_rows(conn, data)
        with conn:
            conn.execute("INSERT OR REPLACE INTO sync_state VALUES('last_sync',?)", (time.strftime("%Y-%m-%dT%H:%M:%S"),))
        return counts

    def sync(self, conn) -> dict:
        pulled = self.pull(conn)
        return {"pulled": pulled, "pushed": self.push(conn)}
