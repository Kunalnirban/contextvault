"""Shared skills: reusable instructions (SKILL.md folders) that every connected tool can use.

A skill is text that an agent will follow, so sharing is a decision only the vault's owner makes: agents may add
skills, but they stay visible to the account that added them until the owner marks them shared (dashboard or CLI).
Suggestions rank what is really used in this vault first, then a reviewed list of popular public skills. Usage
counts never leave the vault."""
import io
import json
import os
import re
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from importlib import resources
from pathlib import Path

from . import clients, db, permissions

SCHEMA = """
CREATE TABLE IF NOT EXISTS skills(
  name TEXT PRIMARY KEY, description TEXT, files TEXT NOT NULL, source TEXT, license TEXT,
  shared INTEGER DEFAULT 0, account TEXT, added_by TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS skill_uses(id TEXT PRIMARY KEY, skill TEXT, actor TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS idx_skill_uses ON skill_uses(skill, ts);
"""
FIELDS = ("name", "description", "files", "source", "license", "shared", "account", "added_by", "created_at", "updated_at")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MAX_FILES, MAX_BYTES, MAX_ARCHIVE = 400, 3_000_000, 80_000_000
RECENT = 90 * 86400
_HIDDEN = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\U000e0000-\U000e007f]")  # can hide text from a reviewer
TOOL_DIRS = {"claude-code": (".claude", "skills"), "cursor": (".cursor", "skills"), "qwen-code": (".qwen", "skills"),
             "codex": (".codex", "skills"), "antigravity": (".gemini", "antigravity", "skills")}
MARKER = ".ctxvault-skill"


def front_matter(text: str) -> dict:
    """The few top-level keys of a SKILL.md header, including folded (> or |) values."""
    m = re.match(r"\ufeff?---\r?\n(.*?)\r?\n---", text, re.S)
    out, key = {}, None
    for line in (m.group(1).splitlines() if m else []):
        k = re.match(r"([A-Za-z_-]+):\s*(.*)$", line)
        if k:
            key = k.group(1).lower()
            v = k.group(2).strip()
            out[key] = "" if v in (">", "|", ">-", "|-") else v.strip("\"'")
        elif key and line.startswith((" ", "\t")):
            out[key] = f"{out[key]} {line.strip()}".strip()
    return out


def _check(files: dict) -> dict:
    if "SKILL.md" not in files:
        raise ValueError("a skill needs a SKILL.md file")
    if len(files) > MAX_FILES or sum(len(v) for v in files.values()) > MAX_BYTES:
        raise ValueError(f"skill is too large (limit {MAX_FILES} files, {MAX_BYTES // 1_000_000} MB of text)")
    for p, text in files.items():
        parts = p.split("/")
        if not p or "\\" in p or ":" in p or p.startswith("/") or ".." in parts or "" in parts:
            raise ValueError(f"unsafe file path in skill: {p}")
        if _HIDDEN.search(text) and p.endswith(".md"):
            raise ValueError(f"{p} contains invisible characters that could hide instructions; not added")
        if db.redact(text) != text:
            raise ValueError(f"{p} looks like it contains a key; not added")
    return files


def add(conn, files: dict, ident, source=None, license=None, shared=False, name=None) -> str:
    """Store a skill. Nobody but the owner can change one that is already shared."""
    meta = front_matter(_check(files)["SKILL.md"])
    name = (name or meta.get("name") or "").strip().lower()
    if not NAME_RE.fullmatch(name):
        raise ValueError("skill name must be lowercase letters, digits and dashes")
    description = meta.get("description", "")[:1000]
    if not description:
        raise ValueError("SKILL.md needs a description in its header, so agents know when to use it")
    old = conn.execute("SELECT * FROM skills WHERE name=?", (name,)).fetchone()
    if old and not _owner(ident) and (old["shared"] or old["account"] != ident.account):
        raise ValueError(f"a skill named {name} already exists; choose another name")
    now = time.time()
    with conn:
        conn.execute(f"INSERT OR REPLACE INTO skills VALUES({','.join('?' * len(FIELDS))})",
                     (name, description, json.dumps(files), source, license or meta.get("license"),
                      int(bool(shared and _owner(ident))), old["account"] if old else ident.account, ident.actor,
                      old["created_at"] if old else now, now))
        conn.execute("DELETE FROM tombstones WHERE id=?", ("skill:" + name,))
    return name


def _owner(ident) -> bool:
    """The person, through the CLI or the dashboard; never an agent."""
    return not ident.remote and ident.client in ("cli", "dashboard")


def _visible(ident):
    return ("1=1", ()) if _owner(ident) else ("(shared=1 OR account IS ?)", (ident.account,))


def listing(conn, ident, query="") -> list[dict]:
    where, args = _visible(ident)
    rows = [dict(r) for r in conn.execute(
        "SELECT name,description,source,license,shared,account,added_by,updated_at,"
        "(SELECT COUNT(*) FROM skill_uses u WHERE u.skill=skills.name AND u.ts>?) AS uses,"
        "(SELECT COUNT(DISTINCT actor) FROM skill_uses u WHERE u.skill=skills.name AND u.ts>?) AS users "
        f"FROM skills WHERE {where}", (time.time() - RECENT,) * 2 + args)]
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    if words:
        rows = [r for r in rows if any(w in f"{r['name']} {r['description']}".lower() for w in words)]
    # used by many beats used often by one
    return sorted(rows, key=lambda r: (-r["users"], -r["uses"], r["name"]))


def get(conn, name, ident) -> dict:
    where, args = _visible(ident)
    r = conn.execute(f"SELECT * FROM skills WHERE name=? AND {where}", (name, *args)).fetchone()
    if not r:
        raise ValueError(f"no such skill: {name}")
    return {**dict(r), "files": json.loads(r["files"])}


def use(conn, name, ident, file="SKILL.md") -> str:
    """The text of a skill (or one of its files); opening SKILL.md counts as a use."""
    s = get(conn, name, ident)
    if file not in s["files"]:
        raise ValueError(f"{name} has no file {file}; it has: {', '.join(sorted(s['files'])[:60])}")
    if file != "SKILL.md":
        return s["files"][file]
    with conn:
        conn.execute("INSERT INTO skill_uses VALUES(?,?,?,?)", (uuid.uuid4().hex, name, ident.actor, time.time()))
    others = sorted(set(s["files"]) - {"SKILL.md"})
    more = f"\n\n[Other files of this skill, open with use_skill(name, file): {', '.join(others[:80])}]" if others else ""
    return s["files"]["SKILL.md"] + more


def share(conn, name, on=True) -> None:
    with conn:
        if not conn.execute("UPDATE skills SET shared=?, updated_at=? WHERE name=?", (int(on), time.time(), name)).rowcount:
            raise ValueError(f"no such skill: {name}")


def remove(conn, name) -> bool:
    with conn:
        n = conn.execute("DELETE FROM skills WHERE name=?", (name,)).rowcount
        if n:
            conn.execute("INSERT OR REPLACE INTO tombstones VALUES(?,?)", ("skill:" + name, time.time()))
    return n > 0


def library() -> list[dict]:
    """Popular public skills, reviewed and pinned to a commit. Only links and facts; the text stays at its source."""
    return json.loads(resources.files("ctxvault").joinpath("skill_library.json").read_text("utf-8"))["skills"]


def suggest(conn, ident, query="", limit=8) -> list[dict]:
    """What others in this vault use most, then popular public skills that are not in the vault yet."""
    mine = {r[0] for r in conn.execute("SELECT DISTINCT skill FROM skill_uses WHERE actor=?", (ident.actor,))}
    out = [{"name": s["name"], "description": s["description"], "in_vault": True,
            "why": f"used {s['uses']} times by {s['users']} of your tools and accounts"}
           for s in listing(conn, ident, query) if s["uses"] and s["name"] not in mine]
    have = {r[0] for r in conn.execute("SELECT name FROM skills")}
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    for s in sorted(library(), key=lambda s: -s["installs"]):
        text = f"{s['name']} {s['description']} {s['topic']}".lower()
        if s["name"] not in have and (not words or any(w in text for w in words)):
            out.append({**s, "in_vault": False, "why": f"{s['installs']:,} installs on skills.sh"})
    return out[:limit]


# ---------- adding ----------
def read_folder(folder, interactive=None) -> dict:
    d = permissions.require("read", folder, "add a skill from this folder", interactive)
    if d.is_file():
        d = d.parent
    files = {}
    for p in sorted(d.rglob("*")):
        if p.is_file() and not p.is_symlink() and p.name != MARKER and ".git" not in p.relative_to(d).parts:
            if len(files) >= MAX_FILES:
                raise ValueError("too many files; point to the skill's own folder")
            try:
                files[p.relative_to(d).as_posix()] = p.read_text("utf-8")
            except UnicodeDecodeError:
                pass  # images and binaries are not kept
    return files


def _archive(repo, ref) -> bytes:
    """One request for the whole repository. GitHub's API would allow only 60 lookups an hour."""
    req = urllib.request.Request(f"https://codeload.github.com/{repo}/tar.gz/{ref}", headers={"User-Agent": "ctxvault"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read(MAX_ARCHIVE + 1)
    except urllib.error.HTTPError as e:
        raise ValueError(f"GitHub has no public repository {repo}" if e.code == 404 else f"GitHub answered {e.code}; try again later") from None
    if len(data) > MAX_ARCHIVE:
        raise ValueError(f"{repo} is too large to download; clone it and add the skill's folder instead")
    return data


def fetch_github(repo, skill, commit=None, interactive=None, approved=False) -> tuple[dict, str, str | None]:
    """Download one skill folder at an exact commit: (files, source, licence). `skill` is its name or path.
    The archive is read in memory; nothing is unpacked to disk."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo or commit and not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("expected owner/repo")
    if approved:
        permissions.audit("dashboard", "network", "codeload.github.com", True)
    else:
        permissions.require("network", "codeload.github.com", f"download the skill {skill} from {repo}", interactive)
    with tarfile.open(fileobj=io.BytesIO(_archive(repo, commit or "HEAD")), mode="r:gz") as tar:
        members = {m.name.partition("/")[2]: m for m in tar if m.isfile()}  # links and devices are left out
        found = tar.pax_headers.get("comment", "")  # git writes the commit id here
        if commit and found != commit or not re.fullmatch(r"[0-9a-f]{40}", found):
            raise ValueError("the download is not the expected version")
        dirs = [p[:-len("/SKILL.md")] for p in members if p.endswith("/SKILL.md")]
        hits = [d for d in dirs if d == skill] or [d for d in dirs if d.rsplit("/", 1)[-1] == skill]
        if len(hits) != 1:
            raise ValueError(f"{repo} has {'no' if not hits else 'several'} skill called {skill}. It has: "
                             f"{', '.join(sorted(hits or dirs)[:40])}")
        root = hits[0] + "/"
        wanted = {p[len(root):]: m for p, m in members.items() if p.startswith(root)}
        if not any("LICENSE" in f.upper() for f in wanted):  # keep the terms next to the copy
            top = next((p for p in members if re.fullmatch(r"LICEN[SC]E(\.\w+)?", p, re.I)), None)
            if top:
                wanted["LICENSE.txt"] = members[top]
        if len(wanted) > MAX_FILES or sum(m.size for m in wanted.values()) > MAX_BYTES:
            raise ValueError("skill is too large")
        files = {}
        for p, m in wanted.items():
            try:
                files[p] = tar.extractfile(m).read().decode("utf-8")
            except UnicodeDecodeError:
                pass  # images and binaries are not kept
    return files, f"https://github.com/{repo}/tree/{found}/{hits[0]}", front_matter(files.get("SKILL.md", "")).get("license")


def library_entry(name) -> dict:
    e = next((s for s in library() if s["name"] == name), None)
    if not e:
        raise ValueError(f"{name} is not in the library")
    return e


def install(conn, name, tool, ident, interactive=None) -> str:
    """Also write the skill into a tool's own skills folder, so it triggers there without asking the vault."""
    if tool not in TOOL_DIRS:
        raise ValueError(f"tool must be one of {', '.join(TOOL_DIRS)}; every other tool can use use_skill")
    s = get(conn, name, ident)
    env = {"claude-code": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}.get(tool, "")
    base = Path(os.environ[env]) / "skills" if os.environ.get(env) else Path.home().joinpath(*TOOL_DIRS[tool])
    d = permissions.require("write", base / name, f"install the skill {name} in {clients.CLIENTS[tool].label}", interactive)
    if d.exists() and not (d / MARKER).exists():
        raise ValueError(f"{d} already exists and was not installed by ctxvault; left untouched")
    for rel, text in _check(s["files"]).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, "utf-8", newline="")
    (d / MARKER).write_text(s["source"] or "ctxvault", "utf-8")
    return str(d)


# ---------- sync ----------
def export_rows(conn) -> dict:
    return {"skills": [dict(r) for r in conn.execute("SELECT * FROM skills")],
            "skill_uses": [dict(r) for r in conn.execute("SELECT * FROM skill_uses")]}


def import_rows(conn, data) -> dict:
    n = {"skills": 0, "skill_uses": 0}
    with conn:
        for t in data.get("tombstones", []):
            if t["id"].startswith("skill:"):
                conn.execute("DELETE FROM skills WHERE name=? AND updated_at<=?", (t["id"][6:], t["deleted_at"]))
        for s in data.get("skills", []):
            dead = conn.execute("SELECT deleted_at FROM tombstones WHERE id=?", ("skill:" + s["name"],)).fetchone()
            if dead and dead[0] >= s["updated_at"] or not NAME_RE.fullmatch(s["name"]):
                continue
            _check(json.loads(s["files"]))
            n["skills"] += conn.execute(
                f"INSERT INTO skills({','.join(FIELDS)}) VALUES({','.join(':' + f for f in FIELDS)}) ON CONFLICT(name) DO UPDATE SET "
                f"{','.join(f'{f}=excluded.{f}' for f in FIELDS[1:])} WHERE excluded.updated_at > skills.updated_at", s).rowcount
        for u in data.get("skill_uses", []):
            n["skill_uses"] += conn.execute("INSERT OR IGNORE INTO skill_uses VALUES(:id,:skill,:actor,:ts)", u).rowcount
    return n
