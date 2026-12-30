"""Shared task board, agent messages and the divisibility gate.

Every AI tool and account works on the same board. A task is *claimed* before work starts: the claim is one atomic
UPDATE, so two agents sharing a vault can never both get it, and it carries a lease, so a crashed agent's task
becomes available again. Every change is kept as an event with who did it.

For plan_split, the plan (divisible? subtasks?) comes from a model; fixed rules validate it. Default: do not split."""
import json
import time
import uuid

from .secretscan import scrub

BOARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, to_agent TEXT, from_agent TEXT, topic TEXT, body TEXT,
  ts REAL, read INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS message_reads(uid TEXT, agent TEXT, ts REAL, PRIMARY KEY(uid, agent));
CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY, title TEXT, owner TEXT, status TEXT DEFAULT 'todo',
  depends_on TEXT DEFAULT '[]', result TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS task_events(
  id TEXT PRIMARY KEY, task_id TEXT NOT NULL, ts REAL, actor TEXT, kind TEXT, body TEXT);
CREATE INDEX IF NOT EXISTS idx_task_events ON task_events(task_id, ts);
CREATE TABLE IF NOT EXISTS split_decisions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT, split INTEGER, reasons TEXT, plan TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS sync_state(key TEXT PRIMARY KEY, value TEXT);
"""
_NEW_COLUMNS = {
    "tasks": (("project", "TEXT"), ("description", "TEXT DEFAULT ''"), ("priority", "INTEGER DEFAULT 2"),
              ("labels", "TEXT DEFAULT '[]'"), ("created_by", "TEXT"), ("created_at", "REAL"),
              ("lease_until", "REAL")),
    "agent_messages": (("uid", "TEXT"), ("project", "TEXT")),
}
STATUSES = ("todo", "doing", "review", "blocked", "done")
PRIORITIES = {0: "urgent", 1: "high", 2: "normal", 3: "low"}
LEASE_SECONDS = 2 * 3600
TASK_FIELDS = ("id", "title", "owner", "status", "depends_on", "result", "updated_at", "project", "description",
               "priority", "labels", "created_by", "created_at", "lease_until")


class Taken(ValueError):
    """Another agent holds a live claim on the task."""


def ensure(conn):
    from . import db
    conn.executescript(BOARD_SCHEMA)
    for table, cols in _NEW_COLUMNS.items():
        db.add_columns(conn, table, cols)
    if conn.execute("SELECT 1 FROM agent_messages WHERE uid IS NULL LIMIT 1").fetchone():
        with conn:
            conn.execute("UPDATE agent_messages SET uid=lower(hex(randomblob(8))) WHERE uid IS NULL")


# ---------- messages ----------
def send_message(conn, to, topic, body, sender="unknown", project=None):
    with conn:
        cur = conn.execute(
            "INSERT INTO agent_messages(to_agent,from_agent,topic,body,ts,uid,project) VALUES(?,?,?,?,?,?,?)",
            (to, sender, scrub(topic or "")[:100], scrub(body or "")[:5000], time.time(), uuid.uuid4().hex[:16], project))
    return cur.lastrowid


def read_inbox(conn, agent, mark_read=True, limit=50):
    """Unread messages for `agent` (a name, or a list of names one agent answers to) plus broadcasts.
    Reading is tracked per agent, so a broadcast reaches everyone. The first name is the reader."""
    names = [agent] if isinstance(agent, str) else list(agent)
    reader = names[0]
    rows = [dict(r) for r in conn.execute(
        f"SELECT * FROM agent_messages m WHERE (to_agent IN ({','.join('?' * len(names))}) "
        "OR (to_agent='*' AND from_agent IS NOT ?)) AND read=0 "
        "AND NOT EXISTS (SELECT 1 FROM message_reads r WHERE r.uid=m.uid AND r.agent=?) ORDER BY id LIMIT ?",
        (*names, reader, reader, limit))]
    if mark_read and rows:
        with conn:
            conn.executemany("INSERT OR IGNORE INTO message_reads VALUES(?,?,?)",
                             [(r["uid"], reader, time.time()) for r in rows])
    return rows


def list_messages(conn, limit=100, project=None):
    return [dict(r) for r in conn.execute(
        "SELECT uid,to_agent,from_agent,topic,body,ts,project FROM agent_messages "
        "WHERE (? IS NULL OR project=?) ORDER BY ts DESC LIMIT ?", (project, project, limit))]


# ---------- tasks ----------
def _task(row):
    d = dict(row)
    d["depends_on"] = json.loads(d["depends_on"] or "[]")
    d["labels"] = json.loads(d["labels"] or "[]")
    return d


def _event(conn, task_id, actor, kind, body=""):
    conn.execute("INSERT INTO task_events VALUES(?,?,?,?,?,?)",
                 (uuid.uuid4().hex, task_id, time.time(), actor or "unknown", kind, scrub(body or "")[:5000]))


def new_id():
    return "T-" + uuid.uuid4().hex[:6]


def upsert_task(conn, id=None, title=None, owner=None, status=None, depends_on=None, result=None, *,
                project=None, description=None, priority=None, labels=None, actor=None, force=False):
    """Create or change a task; only the given fields change. When `actor` is given, a task somebody else is
    actively working on is protected unless force=True. An empty string clears owner, project or result."""
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    if priority is not None and priority not in PRIORITIES:
        raise ValueError("priority must be 0 (urgent), 1 (high), 2 (normal) or 3 (low)")
    if title is not None and not title.strip():
        raise ValueError("title is empty")
    id = id or new_id()
    now = time.time()
    given = {"title": title and scrub(title)[:200], "owner": owner, "status": status, "result": result and scrub(result)[:20000], "project": project,
             "description": description and scrub(description)[:20000], "priority": priority,
             "depends_on": json.dumps(depends_on) if depends_on is not None else None,
             "labels": json.dumps(sorted(set(labels))) if labels is not None else None}
    given = {k: v for k, v in given.items() if v is not None}
    for k in ("owner", "project", "result"):
        if given.get(k) == "":
            given[k] = None
    if id in (depends_on or []):
        raise ValueError("a task cannot depend on itself")
    conn.execute("BEGIN IMMEDIATE")  # read and write as one step: other tools write to the same file
    try:
        cur = conn.execute("SELECT * FROM tasks WHERE id=?", (id,)).fetchone()
        if cur:
            if actor and not force and cur["status"] == "doing" and cur["owner"] not in (None, actor) \
                    and (cur["lease_until"] or 0) > now:
                raise Taken(f"{id} is being worked on by {cur['owner']}; add a comment, or use force to take it over")
            changed = {k: v for k, v in given.items() if cur[k] != v}
            after = {**dict(cur), **changed}
            if changed:
                lease = now + LEASE_SECONDS if after["status"] == "doing" else None
                conn.execute(f"UPDATE tasks SET {','.join(k + '=?' for k in changed)}, lease_until=?, updated_at=? WHERE id=?",
                             (*changed.values(), lease, now, id))
                for k, v in changed.items():
                    long = k in ("description", "result")
                    _event(conn, id, actor or after["owner"], k, "" if long and k == "description" else
                           f"{v if v is not None else ''}" if long else f"{cur[k] if cur[k] is not None else '-'} -> {v if v is not None else '-'}")
        else:
            row = {"title": id, "status": "todo", "depends_on": "[]", "labels": "[]", "description": "", "priority": 2,
                   "created_by": actor, "created_at": now, "updated_at": now, **given, "id": id}
            row["lease_until"] = now + LEASE_SECONDS if row["status"] == "doing" else None
            conn.execute(f"INSERT INTO tasks({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
            conn.execute("DELETE FROM tombstones WHERE id=?", ("task:" + id,))
            _event(conn, id, actor or owner, "created", row["title"])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return id


_READY = """status IN ('todo','doing') AND (status='todo' OR COALESCE(lease_until,0) < :now)
  AND (owner IS NULL OR owner IN (:actor, :account, :client) OR status='doing')
  AND NOT EXISTS (SELECT 1 FROM json_each(tasks.depends_on) d LEFT JOIN tasks t2 ON t2.id=d.value
                  WHERE t2.id IS NULL OR t2.status!='done')"""


def claim_task(conn, actor, id=None, project=None, account=None, client=None):
    """Atomically take a task: the given one, or the most important ready one. None if nothing is ready.
    Ready = todo (or an expired claim), every dependency done, and not assigned to somebody else."""
    now = time.time()
    args = {"now": now, "actor": actor, "account": account, "client": client, "id": id, "project": project,
            "lease": now + LEASE_SECONDS}
    pick = "id=:id" if id else "(:project IS NULL OR project=:project)"
    with conn:
        row = conn.execute(
            f"UPDATE tasks SET status='doing', owner=:actor, lease_until=:lease, updated_at=:now WHERE id=("
            f"SELECT id FROM tasks WHERE {pick} AND {_READY} ORDER BY priority, created_at LIMIT 1) RETURNING *",
            args).fetchall()
        if row:
            _event(conn, row[0]["id"], actor, "claimed")
    if row:
        return _task(row[0])
    if id:
        t = get_task(conn, id)
        if not t:
            raise ValueError(f"no such task: {id}")
        if t["owner"] == actor and t["status"] == "doing":
            return t  # already mine
        waiting = [d for d in t["depends_on"] if (get_task(conn, d) or {}).get("status") != "done"]
        raise Taken(f"{id} cannot be claimed: " + (f"waiting for {', '.join(waiting)}" if waiting else
                                                   f"status {t['status']}, owner {t['owner'] or 'nobody'}"))
    return None


def comment(conn, id, body, actor=None):
    if not (body or "").strip():
        raise ValueError("comment is empty")
    if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (id,)).fetchone():
        raise ValueError(f"no such task: {id}")
    now = time.time()
    with conn:
        _event(conn, id, actor, "comment", body)
        # a comment from the owner shows it is still alive, so it renews the claim
        conn.execute("UPDATE tasks SET updated_at=?, lease_until=CASE WHEN status='doing' AND owner IS ? THEN ? "
                     "ELSE lease_until END WHERE id=?", (now, actor, now + LEASE_SECONDS, id))


def get_task(conn, id, events=False):
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (id,)).fetchone()
    if not r:
        return None
    t = _task(r)
    if events:
        t["events"] = [dict(e) for e in conn.execute(
            "SELECT ts,actor,kind,body FROM task_events WHERE task_id=? ORDER BY ts DESC LIMIT 200", (id,))]
    return t


def delete_task(conn, id) -> bool:
    with conn:
        n = conn.execute("DELETE FROM tasks WHERE id=?", (id,)).rowcount
        conn.execute("DELETE FROM task_events WHERE task_id=?", (id,))
        if n:
            conn.execute("INSERT OR REPLACE INTO tombstones VALUES(?,?)", ("task:" + id, time.time()))
    return n > 0


def list_tasks(conn, status=None, project=None, owner=None):
    return [_task(r) for r in conn.execute(
        "SELECT * FROM tasks WHERE (:s IS NULL OR status=:s) AND (:p IS NULL OR project=:p) "
        "AND (:o IS NULL OR owner=:o) ORDER BY updated_at DESC", {"s": status, "p": project, "o": owner})]


def board_text(conn, project=None, limit=25) -> str:
    """Open tasks as short lines, most important first."""
    rows = sorted((t for t in list_tasks(conn, project=project) if t["status"] != "done"),
                  key=lambda t: (t["priority"], t["created_at"] or 0))
    out = []
    for t in rows[:limit]:
        deps = f", after {'+'.join(t['depends_on'])}" if t["depends_on"] else ""
        out.append(f"- [{t['id']}] {t['title']} ({t['status']}, {PRIORITIES.get(t['priority'], 'normal')}, "
                   f"{t['owner'] or 'unassigned'}{deps})")
    if len(rows) > limit:
        out.append(f"({len(rows) - limit} more open tasks)")
    return "\n".join(out)


# ---------- sync ----------
def export_rows(conn) -> dict:
    def t(q):
        return [dict(r) for r in conn.execute(q)]
    return {"tasks": t(f"SELECT {','.join(TASK_FIELDS)} FROM tasks"),
            "task_events": t("SELECT * FROM task_events ORDER BY ts"),
            "agent_messages": t("SELECT uid,to_agent,from_agent,topic,body,ts,project,read FROM agent_messages ORDER BY id")}


def import_rows(conn, data) -> dict:
    """Newest change to a task wins; events and messages are append-only, so nothing is ever duplicated."""
    n = {"tasks": 0, "task_events": 0, "agent_messages": 0}
    with conn:
        for t in data.get("tombstones", []):
            if t["id"].startswith("task:"):
                gone = conn.execute("DELETE FROM tasks WHERE id=? AND COALESCE(updated_at,0)<=?",
                                    (t["id"][5:], t["deleted_at"])).rowcount
                if gone:
                    conn.execute("DELETE FROM task_events WHERE task_id=?", (t["id"][5:],))
        for t in data.get("tasks", []):
            t = {**dict.fromkeys(TASK_FIELDS), "labels": "[]", "priority": 2, "description": "", **t}
            dead = conn.execute("SELECT deleted_at FROM tombstones WHERE id=?", ("task:" + t["id"],)).fetchone()
            if dead and dead[0] >= (t["updated_at"] or 0):
                continue
            n["tasks"] += conn.execute(
                f"INSERT INTO tasks({','.join(TASK_FIELDS)}) VALUES({','.join(':' + f for f in TASK_FIELDS)}) "
                f"ON CONFLICT(id) DO UPDATE SET {','.join(f'{f}=excluded.{f}' for f in TASK_FIELDS[1:])} "
                "WHERE excluded.updated_at > tasks.updated_at", t).rowcount
        for e in data.get("task_events", []):
            if conn.execute("SELECT 1 FROM tasks WHERE id=?", (e["task_id"],)).fetchone():
                n["task_events"] += conn.execute(
                    "INSERT OR IGNORE INTO task_events VALUES(:id,:task_id,:ts,:actor,:kind,:body)", e).rowcount
        for m in data.get("agent_messages", []):
            if not conn.execute("SELECT 1 FROM agent_messages WHERE uid=?", (m["uid"],)).fetchone():
                conn.execute("INSERT INTO agent_messages(uid,to_agent,from_agent,topic,body,ts,project,read) "
                             "VALUES(:uid,:to_agent,:from_agent,:topic,:body,:ts,:project,:read)", {"project": None, "read": 0, **m})
                n["agent_messages"] += 1
    return n


def plan_split(conn, task: str, plan: dict, min_independent=2, min_saving=0.30, overhead_tokens=500):
    """Validate a model-proposed split. Returns {split, reasons, saving}. Logs the decision."""
    reasons, saving = [], 0.0
    subs = plan.get("subtasks") or []
    if not plan.get("divisible"):
        reasons.append("model judged task not divisible")
    ids = {s.get("id") for s in subs}
    indep = [s for s in subs if not (set(s.get("depends_on") or []) & ids)]
    if len(indep) < min_independent:
        reasons.append(f"only {len(indep)} independent subtask(s); need {min_independent}")
    seen, clash = {}, set()
    for s in indep:
        for f in s.get("files") or []:
            if f in seen and seen[f] != s["id"]:
                clash.add(f)
            seen[f] = s["id"]
    if clash:
        reasons.append("subtasks touch the same files: " + ", ".join(sorted(clash)))
    cost = {s["id"]: int(s.get("est_tokens") or 0) for s in subs}
    seq = sum(cost.values())
    if seq <= 0:
        reasons.append("no token estimates")
    else:
        # critical path = longest dependency chain; independent subtasks run in parallel
        memo = {}
        def path(i, stack=()):
            if i in stack:
                return float("inf")  # cycle
            if i not in memo:
                deps = [d for d in next(s for s in subs if s["id"] == i).get("depends_on") or [] if d in cost]
                memo[i] = cost[i] + max([path(d, stack + (i,)) for d in deps], default=0)
            return memo[i]
        par = max(path(i) for i in cost) + overhead_tokens * len(subs)
        saving = (seq - par) / seq
        if saving < min_saving:
            reasons.append(f"estimated saving {saving:.0%} below {min_saving:.0%}")
    split = not reasons
    with conn:
        conn.execute("INSERT INTO split_decisions(task,split,reasons,plan,ts) VALUES(?,?,?,?,?)",
                     (task[:500], int(split), json.dumps(reasons or ["all gate rules passed"]), json.dumps(plan), time.time()))
    return {"split": split, "reasons": reasons or ["all gate rules passed"], "saving": round(saving, 3)}
