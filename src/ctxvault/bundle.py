"""Export/import bundles: json | jsonl | sqlite | zip. File access is permission-gated."""
import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from . import crypto, db, permissions


def export_to(conn, path, fmt=None, interactive=None, _trusted=False) -> str:
    p = Path(path) if _trusted else permissions.require("write", path, "write export file", interactive)
    if p.suffix == ".enc":  # encrypted zip
        pw = crypto.passphrase()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "b.zip"
            export_to(conn, tmp, "zip", _trusted=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(crypto.encrypt(tmp.read_bytes(), pw))
        return str(p)
    fmt = fmt or {".jsonl": "jsonl", ".json": "json", ".zip": "zip", ".db": "sqlite", ".sqlite": "sqlite"}.get(p.suffix, "zip")
    data = db.export_rows(conn)
    p.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        p.write_text(json.dumps(data, indent=2), "utf-8")
    elif fmt == "jsonl":
        with p.open("w", encoding="utf-8") as f:
            for k in db.ROW_KINDS:
                for row in data[k]:
                    f.write(json.dumps({"_t": k, **row}) + "\n")
    elif fmt == "sqlite":
        if p.exists():
            p.unlink()
        dst = sqlite3.connect(str(p))
        conn.backup(dst)
        dst.execute("DROP TABLE IF EXISTS connectors")  # access tokens stay on this computer, even hashed
        dst.execute("DROP TABLE IF EXISTS captured")  # file paths of this computer
        dst.commit()
        dst.execute("PRAGMA user_version=0")  # so opening it as a vault sets the dropped tables up again
        dst.execute("PRAGMA journal_mode=DELETE")  # a single self-contained file
        dst.execute("VACUUM")  # dropping a table leaves its bytes behind until the file is rebuilt
        dst.close()
    elif fmt == "zip":
        body = "\n".join(json.dumps({"_t": k, **r}) for k in db.ROW_KINDS
                         for r in data[k])
        manifest = {"schema": 1, "counts": {k: len(data[k]) for k in db.ROW_KINDS},
                    "sha256": hashlib.sha256(body.encode()).hexdigest()}
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("memories.jsonl", body)
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
    else:
        raise ValueError("fmt must be json|jsonl|sqlite|zip")
    return str(p)


def from_lines(text):
    data = {k: [] for k in db.ROW_KINDS}
    for line in text.splitlines():
        if line.strip():
            o = json.loads(line)
            data.setdefault(o.pop("_t"), []).append(o)  # rows of a newer version are ignored later
    return data


def import_from(conn, path, interactive=None, _trusted=False) -> dict:
    p = Path(path) if _trusted else permissions.require("read", path, "import bundle", interactive)
    if p.suffix == ".enc":
        blob = crypto.decrypt(p.read_bytes(), crypto.passphrase())
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "b.zip"
            tmp.write_bytes(blob)
            return import_from(conn, tmp, _trusted=True)
    if p.suffix == ".json":
        data = json.loads(p.read_text("utf-8"))
    elif p.suffix == ".jsonl":
        data = from_lines(p.read_text("utf-8"))
    elif p.suffix == ".zip":
        with zipfile.ZipFile(p) as z:
            body = z.read("memories.jsonl").decode("utf-8")
            man = json.loads(z.read("manifest.json"))
        if hashlib.sha256(body.encode()).hexdigest() != man["sha256"]:
            raise ValueError("bundle checksum mismatch")
        data = from_lines(body)
    elif p.suffix in (".db", ".sqlite"):
        with tempfile.TemporaryDirectory() as td:  # opening migrates a vault: do that to a copy, never to your file
            src = db.connect(shutil.copy(p, Path(td) / "import.db"))
            data = db.export_rows(src)
            src.close()
    else:
        raise ValueError("unsupported bundle type")
    # A file can come from anyone, and shared skills are text that agents follow: they arrive unshared, and never
    # replace or delete a skill that is already here.
    have = {r[0] for r in conn.execute("SELECT name FROM skills")}
    data["skills"] = [{**s, "shared": 0} for s in data.get("skills", []) if s["name"] not in have]
    data["tombstones"] = [t for t in data.get("tombstones", []) if not t["id"].startswith("skill:")]
    return db.import_rows(conn, data)


def export_markdown(conn, folder, interactive=None) -> int:
    """Human-readable vault: one .md file per memory with frontmatter (Obsidian-friendly)."""
    d = permissions.require("write", folder, "write Markdown vault", interactive)
    d.mkdir(parents=True, exist_ok=True)
    n = 0
    for m in db.list_recent(conn, 100000):
        (d / f"{m['id']}.md").write_text(
            f"---\nid: {m['id']}\ntype: {m['type']}\nscope: {m.get('scope')}\nproject: {m.get('project') or ''}\n"
            f"tags: {json.dumps(m['tags'])}\naccount: {m.get('source_account') or ''}\n---\n# {m['title']}\n\n{m['body']}\n",
            "utf-8")
        n += 1
    return n
