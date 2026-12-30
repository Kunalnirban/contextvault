"""Multi-device sync through any shared folder (Dropbox, OneDrive, iCloud, Syncthing, NAS).
Each device writes its own <device>.jsonl; every device imports the others. Import is last-write-wins,
hash-deduped and tombstone-aware, so the merge is idempotent and order-independent."""
import json
import socket
import time

from . import bundle, db, permissions


def device_id() -> str:
    return "".join(c for c in socket.gethostname() if c.isalnum() or c in "-_") or "device"


def sync_folder(conn, folder, interactive=None) -> dict:
    d = permissions.require("write", folder, "read/write sync folder", interactive)
    permissions.require("read", folder, "read other devices' sync files", interactive)
    d.mkdir(parents=True, exist_ok=True)
    me = device_id()
    pulled = {}
    for f in sorted(d.glob("*.jsonl")):
        if f.stem == me:
            continue
        for k, v in db.import_rows(conn, bundle.from_lines(f.read_text("utf-8"))).items():
            pulled[k] = pulled.get(k, 0) + v
    rows = db.export_rows(conn)
    tmp = d / f"{me}.jsonl.tmp"
    with tmp.open("w", encoding="utf-8") as fh:
        for k in db.ROW_KINDS:
            for r in rows[k]:
                fh.write(json.dumps({"_t": k, **r}) + "\n")
    tmp.replace(d / f"{me}.jsonl")  # atomic
    with conn:
        conn.execute("INSERT OR REPLACE INTO sync_state VALUES('last_sync',?)", (time.strftime('%Y-%m-%dT%H:%M:%S'),))
    return {"pulled": pulled, "pushed": {k: len(v) for k, v in rows.items() if k != "version"}}
