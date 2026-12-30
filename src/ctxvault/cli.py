import argparse
import json
import os
import sqlite3
import sys
import time

from . import __version__, backup, capture, bundle, clients, connectors, db, identity, ingest, paths, permissions


def _project():
    return os.environ.get("CTXVAULT_PROJECT") or os.path.basename(os.getcwd())


def _cloud(action, text=None):
    from . import cloud
    if action in ("login", "signup"):
        email = input("Email: ").strip().lower()
        extra = None
        if action == "signup":
            extra = {"name": input("Name: ").strip(), "country": input("Country: ").strip(), "phone": input("Phone: ").strip()}
        cloud.request_code(email, extra)
        print("A 6-digit code was emailed to you.")
        print("signed in as", cloud.verify_code(email, input("Code: ")))
    elif action == "logout":
        cloud.logout()
        print("signed out")
    elif action in ("sync", "push", "pull"):
        print(json.dumps(getattr(cloud, action)(db.connect())))
    elif action == "status":
        print(json.dumps(cloud.status(), indent=1))
    elif action == "connector":
        print("Add this URL as a custom connector in claude.ai (treat it like a password; shown once):")
        print(cloud.connector())
    elif action == "revoke":
        cloud.revoke_connectors()
        print("all connector URLs revoked")
    elif action == "feedback":
        cloud.feedback(text or input("Your message: "))
        print("sent, thank you")


def install_desktop(interactive=None):
    return clients.connect("claude-desktop", interactive=interactive)


def install_code(interactive=None):
    """Claude Code: user-level settings hooks (SessionStart recall, SessionEnd ingest)."""
    p = permissions.require("config", paths.claude_code_dir() / "settings.json",
                            "add ctxvault SessionStart/SessionEnd hooks to Claude Code", interactive)
    # hooks run unattended, so pre-grant reading of sessions dir (user just approved the install)
    permissions.require("read", paths.claude_code_dir() / "projects", "hook ingests session transcripts", interactive)
    cfg = clients.load_json(p)
    base = " ".join(f'"{c}"' for c in clients.command_line())
    hooks = cfg.setdefault("hooks", {})
    for event, sub in (("SessionStart", "hook session-start"), ("SessionEnd", "hook session-end")):
        entries = [e for e in hooks.get(event, []) if "ctxvault" not in json.dumps(e)]
        entries.append({"hooks": [{"type": "command", "command": f"{base} {sub}"}]})
        hooks[event] = entries
    clients.write_config(p, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    return str(p)


def _connect(a):
    if a.client == "list":
        for c in clients.status():
            print(f"{c['client']:<16} {'installed' if c['installed'] else '-':<10} {c['state']:<18} account={c['account'] or '-'}")
        print("\nChatGPT and claude.ai (web, phone) connect by link: ctxvault connector add ACCOUNT --client chatgpt")
        return 0
    keys = clients.detected() if a.client == "all" else [a.client]
    if not keys:
        print("no supported tool found on this computer")
    failed = 0
    for k in keys:
        label = clients.CLIENTS[k].label
        try:
            if a.print:
                print(f"# {label}: {clients.CLIENTS[k].path()}\n{clients.snippet(k, a.url, a.account if a.pin else None)}\n")
                continue
            print(f"connected {label}: {clients.connect(k, a.account, a.url, a.pin)}")
            if k == "claude-code" and not a.url and not a.no_hooks:
                print(f"  hooks for automatic recall and history: {install_code()}")
        except (permissions.PermissionDenied, ValueError, OSError) as e:  # one broken config must not stop the rest
            failed = 1
            print(f"skipped {label}: {e}", file=sys.stderr)
    if not a.print:
        print("Restart the tools to load it.")
    return failed


def _connector(a, conn):
    if a.action == "add":
        cid, tok = connectors.create(conn, a.name, a.client, a.read_only)
        base = a.public_url or os.environ.get("CTXVAULT_PUBLIC_URL") or "http://127.0.0.1:8765"
        print(f"{cid}  {a.name}/{a.client}\n{connectors.link(base, tok)}\n"
              "Shown once. Anyone with this link can read and change your vault, so treat it like a password.")
        if base.startswith("http://127."):
            print("This address only works on this computer. ChatGPT and claude.ai need a public https address: "
                  "pass --public-url https://your-host")
    elif a.action == "revoke":
        print("revoked" if connectors.revoke(conn, a.name or "") else "no such connector")
    else:
        for c in connectors.list_all(conn):
            used = time.strftime("%Y-%m-%d %H:%M", time.localtime(c["last_used"])) if c["last_used"] else "never"
            print(f"{c['id']}  {c['account']}/{c['client']:<16} last used {used}")


def _task(a, conn):
    from . import board
    me = identity.local(os.environ.get("CTXVAULT_CLIENT") or "cli")
    if a.action == "add":
        print(board.upsert_task(conn, None, a.ref, a.owner, a.status, project=db.known_project(conn, a.project or _project()), description=a.text,
                                priority=a.priority, actor=me.actor))
    elif a.action == "claim":
        t = board.claim_task(conn, me.actor, a.ref, a.project, me.account, me.client)
        print(f"{t['id']} {t['title']}" if t else "nothing ready to claim")
    elif a.action == "comment":
        board.comment(conn, a.ref, a.text, me.actor)
    elif a.action == "show":
        t = board.get_task(conn, a.ref, events=True)
        print(json.dumps(t, indent=1) if t else "no such task")
    elif a.action == "rm":
        print("deleted" if board.delete_task(conn, a.ref) else "no such task")
    else:  # set | done
        if not board.get_task(conn, a.ref):
            raise ValueError(f"no such task: {a.ref}")
        board.upsert_task(conn, a.ref, None, a.owner, "done" if a.action == "done" else a.status, None, a.text,
                          project=a.project, priority=a.priority, actor=me.actor, force=a.force)


def _capture(a, conn):
    if a.skip or a.unskip:
        print("never copied:", ", ".join(capture.skip(a.skip or a.unskip, bool(a.skip))) or "nothing")
        return
    if a.off:
        if a.off not in capture.SOURCES:
            raise ValueError(f"tool must be one of {', '.join(capture.SOURCES)}")
        capture.turn(a.off, False)
        print(f"{a.off}: off. Chats already copied stay; delete one with: ctxvault chat rm ID")
        return
    if not a.list:
        if a.tool != "all" and a.tool not in capture.SOURCES:
            raise ValueError(f"tool must be all or one of {', '.join(capture.SOURCES)}")
        for s in capture.status(conn):
            if s["found"] and not s["on"] and a.tool in ("all", s["client"]):
                sys.stderr.write(f"\nCopy your {s['label']} chats into the vault, now and from then on?\n  folder: {s['path']}\n"
                                 "  Every account you connect can read them, except chats you mark private. Allow? [y]es / [N]o: ")
                sys.stderr.flush()
                if (sys.stdin.readline() or "").strip().lower() in ("y", "yes"):
                    capture.turn(s["client"])
        print(capture.run(conn, None if a.tool == "all" else [a.tool]))
    for s in capture.status(conn):
        print(f"{s['label']:<14} {'on' if s['on'] and s['found'] else 'off' if s['found'] else 'not found':<10} {s['chats']} chats")
    print("Saved by the agent only, because these keep no chat file that can be read reliably:", ", ".join(capture.UNSUPPORTED.values()))


def _skills(a, conn):
    from . import skills
    me = identity.Identity(identity.local().account, "cli")
    if a.action in ("list", "suggest", "library"):
        rows = {"list": lambda: skills.listing(conn, me, a.ref or ""), "suggest": lambda: skills.suggest(conn, me, a.ref or ""),
                "library": skills.library}[a.action]()
        for s in rows:
            note = s.get("why") or (f"{s['installs']:,} installs" if "installs" in s else
                                    f"{'shared' if s['shared'] else 'not shared'}, {s['uses']} uses")
            print(f"{s['name']:<30} {note:<34} {s['description'][:80]}")
        return
    if not a.ref:
        raise ValueError(f"skills {a.action} needs a name")
    if a.action == "add":
        if os.path.exists(a.ref):
            files, source, lic, name = skills.read_folder(a.ref), a.ref, None, None
        elif "/" in a.ref:
            if not a.skill:
                raise ValueError("pass --skill NAME for a repository")
            (files, source, lic), name = skills.fetch_github(a.ref, a.skill), None
        else:
            e = skills.library_entry(a.ref)
            files, source, _ = skills.fetch_github(e["repo"], e["path"], e["commit"])
            name, lic = e["name"], e["license"]
        name = skills.add(conn, files, me, source, lic, a.share, name)
        print(f"added {name}" + ("" if a.share else f". Read it with: ctxvault skills show {name}. Share it with: ctxvault skills share {name}"))
    elif a.action == "show":
        print(skills.get(conn, a.ref, me)["files"]["SKILL.md"])
    elif a.action in ("share", "unshare"):
        skills.share(conn, a.ref, a.action == "share"); print(f"{a.ref}: {a.action}d")
    elif a.action == "install":
        print("installed in", skills.install(conn, a.ref, a.client or "", me))
    else:
        print("deleted" if skills.remove(conn, a.ref) else "no such skill")


def hook(kind: str):
    """Claude Code hook entry. stdin: JSON with transcript_path/session_id. Never prompts."""
    payload = {}
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        pass
    conn = db.connect()
    if kind == "session-start":
        # cwd from the hook payload is the project folder; all of its chats are recalled together.
        project = os.path.basename(str(payload.get("cwd") or "").rstrip("/\\")) or _project()
        project = db.known_project(conn, project)
        capture.quick(conn)  # also picks up a session that was cut off before it could end
        print(db.session_brief(conn, identity.local("claude-code"), project, budget_chars=5000))
    elif kind == "session-end":
        tp = payload.get("transcript_path")
        cwd = str(payload.get("cwd") or "").rstrip("/\\")
        if tp and os.path.basename(cwd).lower() not in [p.lower() for p in capture.skipped()]:
            try:
                ingest.ingest_claude_code_file(conn, tp, identity.local("claude-code").account, interactive=False,
                                               project=os.path.basename(cwd) or None)
            except permissions.PermissionDenied as e:
                print(f"ctxvault: {e}", file=sys.stderr)


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # Windows pipes default to cp1252 and choke on emoji
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser("ctxvault", description="One shared memory and task board for all your AI tools and accounts.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the stdio MCP server")
    sub.add_parser("gui", help="open the desktop window")
    s = sub.add_parser("serve-http", help="remote MCP over HTTP with bearer token"); s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8765)
    s = sub.add_parser("dashboard", help="open the board, memory and connections in your browser"); s.add_argument("--port", type=int, default=8765)
    s = sub.add_parser("connect", help="connect an AI tool: list | all | " + " | ".join(clients.CLIENTS))
    s.add_argument("client", choices=["list", "all", *clients.CLIENTS], metavar="TOOL"); s.add_argument("--account", help="account this tool is signed in to")
    s.add_argument("--pin", action="store_true", help="write the account into the tool's config, for two logins side by side")
    s.add_argument("--url", help="connect to a vault on another computer (a connector link)")
    s.add_argument("--print", action="store_true", help="only show the config entry"); s.add_argument("--no-hooks", action="store_true")
    s = sub.add_parser("disconnect", help="remove ctxvault from a tool"); s.add_argument("client", choices=list(clients.CLIENTS))
    s = sub.add_parser("use", help="you switched login: make ACCOUNT active, for one tool or all"); s.add_argument("account"); s.add_argument("--client")
    s = sub.add_parser("connector", help="links for ChatGPT, claude.ai and other computers: add ACCOUNT | list | revoke ID")
    s.add_argument("action", choices=["add", "list", "revoke"]); s.add_argument("name", nargs="?"); s.add_argument("--client", default="chatgpt"); s.add_argument("--public-url")
    s.add_argument("--read-only", action="store_true", help="the link can look but not change anything")
    s = sub.add_parser("rules", help="tell every agent in a project folder to use the shared board and memory (AGENTS.md)"); s.add_argument("folder", nargs="?", default="."); s.add_argument("--project")
    s = sub.add_parser("task", help="work the board: add TITLE | claim [ID] | set ID | done ID | comment ID TEXT | show ID | rm ID")
    s.add_argument("action", choices=["add", "claim", "set", "done", "comment", "show", "rm"]); s.add_argument("ref", nargs="?"); s.add_argument("text", nargs="?")
    s.add_argument("--project"); s.add_argument("--owner"); s.add_argument("--status"); s.add_argument("--priority", type=int); s.add_argument("--force", action="store_true")
    s = sub.add_parser("skills", help="shared skills: list | library | suggest [TOPIC] | add NAME, FOLDER or OWNER/REPO | show | share | unshare | install | rm")
    s.add_argument("action", choices=["list", "library", "suggest", "add", "show", "share", "unshare", "install", "rm"]); s.add_argument("ref", nargs="?")
    s.add_argument("--skill"); s.add_argument("--share", action="store_true"); s.add_argument("--client")
    s = sub.add_parser("cloud", help="hosted account: login | logout | sync | push | pull | status | connector | revoke")
    s.add_argument("action", choices=["login", "signup", "logout", "sync", "push", "pull", "status", "connector", "revoke", "feedback"])
    s.add_argument("text", nargs="?", help="message for: cloud feedback \"...\"")
    s = sub.add_parser("turso", help="cloud sync via Turso (env: CTXVAULT_TURSO_URL/TOKEN)"); s.add_argument("action", choices=["push", "pull", "sync"])
    s = sub.add_parser("mesh", help="split-if-worthwhile multi-agent run (env: OPENROUTER_API_KEY)"); s.add_argument("task")
    s = sub.add_parser("sync", help="merge with other devices via a shared folder"); s.add_argument("folder")
    sub.add_parser("status")
    s = sub.add_parser("doctor", help="check the vault, its backups, every connection, and that the MCP server answers"); s.add_argument("--fix", action="store_true", help="rebuild the search index")
    sub.add_parser("backup", help="back up the vault now (one is made each day, 7 are kept)")
    s = sub.add_parser("restore", help="put a backup back: no name lists them"); s.add_argument("name", nargs="?")
    sub.add_parser("scrub", help="remove keys and passwords from chats and tasks saved earlier")
    s = sub.add_parser("update"); s.add_argument("id"); s.add_argument("--body"); s.add_argument("--title")
    s = sub.add_parser("tasks", help="show the shared task board"); s.add_argument("--status"); s.add_argument("--project")
    sub.add_parser("grants", help="list granted permissions")
    sub.add_parser("audit", help="show permission audit log")
    for n in ("grant", "revoke"):
        s = sub.add_parser(n)
        s.add_argument("kind", choices=permissions.KINDS)
        s.add_argument("path")
    s = sub.add_parser("save"); s.add_argument("title"); s.add_argument("body"); s.add_argument("--type", default="note"); s.add_argument("--tags", default=""); s.add_argument("--scope", default="global", choices=["global", "project"]); s.add_argument("--private", action="store_true")
    s = sub.add_parser("recall"); s.add_argument("query"); s.add_argument("--limit", type=int, default=5)
    s = sub.add_parser("history"); s.add_argument("query")
    s = sub.add_parser("resume", help="continue a saved chat: the latest of this folder, or --conv ID, from message --at N"); s.add_argument("--conv"); s.add_argument("--query"); s.add_argument("--project")
    s.add_argument("--at", type=int, help="resume from an earlier message number"); s.add_argument("--text", action="store_true", help="print text to paste into any AI tool")
    s = sub.add_parser("capture", help="copy chats from the AI tools on this computer: [TOOL|all] | --list | --off TOOL | --skip PROJECT")
    s.add_argument("tool", nargs="?", default="all"); s.add_argument("--list", action="store_true"); s.add_argument("--off"); s.add_argument("--skip"); s.add_argument("--unskip")
    s = sub.add_parser("chat", help="chat private ID | shared ID | rm ID"); s.add_argument("action", choices=["private", "shared", "rm"]); s.add_argument("id")
    s = sub.add_parser("checkpoint", help="save the point to resume from"); s.add_argument("summary"); s.add_argument("next"); s.add_argument("--done", default=""); s.add_argument("--project")
    s = sub.add_parser("projects", help="list projects with chat and memory counts"); s.add_argument("--account")
    s = sub.add_parser("project", help="one brief covering every chat in a project"); s.add_argument("name", nargs="?")
    sub.add_parser("tree", help="account -> project -> chats")
    s = sub.add_parser("accounts", help="list accounts; 'accounts add NAME --label L' registers one"); s.add_argument("action", nargs="?"); s.add_argument("name", nargs="?"); s.add_argument("--label", default="")
    s = sub.add_parser("conversations", help="list conversations"); s.add_argument("--account"); s.add_argument("--project")
    s = sub.add_parser("switch", help="brief from another account's chats, to continue on this one"); s.add_argument("from_account")
    s = sub.add_parser("handoff", help="paste-ready session handoff"); s.add_argument("--conv")
    s = sub.add_parser("bootstrap", help="scan a project folder into an architecture memory"); s.add_argument("path", nargs="?", default=".")
    s = sub.add_parser("export-md", help="write memories as Markdown files"); s.add_argument("folder")
    s = sub.add_parser("forget"); s.add_argument("id")
    s = sub.add_parser("export"); s.add_argument("path"); s.add_argument("--format")
    s = sub.add_parser("import"); s.add_argument("path")
    s = sub.add_parser("ingest-claude-code", help="import local Claude Code sessions"); s.add_argument("--dir"); s.add_argument("--account")
    s = sub.add_parser("import-claude-export", help="import claude.ai conversations.json"); s.add_argument("path"); s.add_argument("--account")
    s = sub.add_parser("import-chatgpt-export", help="import ChatGPT conversations.json"); s.add_argument("path"); s.add_argument("--account")
    s = sub.add_parser("ingest-codex", help="import local Codex sessions"); s.add_argument("--dir"); s.add_argument("--account")
    s = sub.add_parser("install", help="register with Claude clients (asks permission)"); s.add_argument("target", choices=["desktop", "code", "all"])
    s = sub.add_parser("hook"); s.add_argument("kind", choices=["session-start", "session-end"])
    a = ap.parse_args(argv)

    try:
        if a.cmd == "serve":
            from .mcp_server import main as serve
            return serve()
        if a.cmd == "serve-http":
            from .http_server import run as run_http
            return run_http(a.host, a.port)
        if a.cmd == "dashboard":
            from .http_server import run as run_http
            return run_http(port=a.port, open_browser=True)
        if a.cmd == "connect":
            return _connect(a)
        if a.cmd == "disconnect":
            print("removed from", clients.disconnect(a.client)); return
        if a.cmd == "use":
            identity.use(a.account, a.client); print(f"{a.client or 'all tools'} now {a.account}"); return
        if a.cmd == "rules":
            print("\n".join(clients.write_rules(a.folder, a.project))); return
        if a.cmd == "cloud":
            return _cloud(a.action, a.text)
        if a.cmd == "turso":
            from .turso import Turso
            t, c = Turso(), db.connect()
            print(json.dumps(t.sync(c) if a.action == "sync" else (t.push(c) if a.action == "push" else t.pull(c)))); return
        if a.cmd == "mesh":
            from . import mesh
            r = mesh.run(db.connect(), a.task, project=_project())
            print(f"[{r['mode']}] {r['decision']['reasons']}")
            print(r["result"])
            return
        if a.cmd == "sync":
            from .sync import sync_folder
            print(json.dumps(sync_folder(db.connect(), a.folder))); return
        if a.cmd == "gui":
            from .gui import run
            return run()
        if a.cmd == "hook":
            return hook(a.kind)
        if a.cmd == "grant":
            permissions.grant(a.kind, a.path); print("granted"); return
        if a.cmd == "revoke":
            print(f"revoked {permissions.revoke(a.kind, a.path)}"); return
        if a.cmd == "grants":
            for g in permissions.list_grants():
                print(g["kind"], g["path"])
            return
        if a.cmd == "audit":
            p = paths.audit_path()
            print(p.read_text("utf-8") if p.exists() else "no events"); return
        if a.cmd == "install":
            if a.target in ("desktop", "all"):
                print("Claude Desktop config:", install_desktop())
            if a.target in ("code", "all"):
                print("Claude Code settings:", install_code())
            return
        conn = db.connect()
        acct = identity.local().account
        if a.cmd == "status":
            print(json.dumps({**db.full_status(conn), "home": str(paths.home())}, indent=1))
        elif a.cmd == "connector":
            _connector(a, conn)
        elif a.cmd == "skills":
            _skills(a, conn)
        elif a.cmd == "task":
            if not a.ref and a.action != "claim":
                raise ValueError(f"task {a.action} needs " + ("a title" if a.action == "add" else "a task id"))
            _task(a, conn)
        elif a.cmd == "import-chatgpt-export":
            print(ingest.import_chatgpt_export(conn, a.path, a.account or acct))
        elif a.cmd == "ingest-codex":
            print(ingest.ingest_codex_dir(conn, a.dir, a.account or identity.local("codex").account))
        elif a.cmd == "update":
            print("updated", db.update_memory(conn, a.id, a.body, a.title))
        elif a.cmd == "tasks":
            from . import board
            for t in board.list_tasks(conn, a.status, a.project):
                print(f"{t['id']:<14} {t['status']:<8} {t['owner'] or '-':<20} {t['title']}")
        elif a.cmd == "save":
            print(db.save_memory(conn, a.title, a.body, a.type, [t for t in a.tags.split(",") if t], account=acct, client="cli",
                                 scope=a.scope, project=_project() if a.scope == "project" else None,
                                 visibility="private" if a.private else "shared"))
        elif a.cmd == "recall":
            print(db.format_recall(db.search_memories(conn, a.query, a.limit, _project())))
        elif a.cmd == "history":
            print(json.dumps(db.search_messages(conn, a.query), indent=1))
        elif a.cmd == "resume":
            capture.quick(conn)
            r = db.resume_conversation(conn, a.conv, a.query, project=a.project or _project(), at=a.at)
            print("nothing found" if not r else db.resume_text(r) if a.text else json.dumps(r, indent=1, default=str))
        elif a.cmd == "doctor":
            from . import doctor
            if a.fix:
                doctor.fix(conn)
            rows = doctor.checks(conn)
            for what, ok, detail in rows:
                print(f"{'ok  ' if ok else 'FAIL'}  {what:<18} {detail}")
            return 0 if all(ok for _, ok, _ in rows) else 1
        elif a.cmd == "backup":
            print("saved", backup.make(conn))
        elif a.cmd == "restore":
            if not a.name:
                print("\n".join(p.name for p in backup.listing()) or "no backups yet")
            else:
                safety = backup.restore(conn, a.name)
                db.connect().close()  # an older backup may need its tables upgraded
                print(f"restored {a.name}. What was there before: {safety.name}")
        elif a.cmd == "scrub":
            print(f"cleaned {db.scrub(conn)} entries. Backups made earlier still hold the old text: {backup.folder()}")
        elif a.cmd == "capture":
            _capture(a, conn)
        elif a.cmd == "chat":
            if a.action == "rm":
                print(f"deleted {db.forget_chat(conn, a.id)} messages")
            else:
                db.set_chat_private(conn, a.id, a.action == "private"); print(f"{a.id} is {a.action}")
        elif a.cmd == "checkpoint":
            print("saved", db.save_checkpoint(conn, identity.local(), a.summary, a.next, a.project or _project(), done=a.done))
        elif a.cmd == "projects":
            for p in db.list_projects(conn, a.account):
                print(f"{p['project']:<28} chats={p['chats']:<4} accounts={p['accounts']:<3} memories={p['memories']}")
        elif a.cmd == "project":
            print(db.project_context(conn, a.name or _project()))
        elif a.cmd == "tree":
            for acct, projects in db.tree(conn).items():
                print(acct)
                for proj, chats in projects.items():
                    print(f"  {proj}  ({len(chats)} chat{'s' if len(chats) != 1 else ''})")
                    for c in chats[:20]:
                        print(f"    {c['conv_id']:<42} msgs={c['messages']:<5} {(c['title'] or '')[:50]}")
        elif a.cmd == "accounts":
            if a.action == "add" and a.name:
                db.add_account(conn, a.name, a.label)
                print("registered", a.name)
            else:
                for r in db.list_accounts(conn):
                    print(f"{r['account']:<14} {r['label']:<14} convs={r['conversations']} memories={r['memories']}")
        elif a.cmd == "conversations":
            for r in db.list_conversations(conn, a.account, project=a.project):
                print(f"{r['id']:<40} {r['account_id'] or '?':<10} {(r['project'] or '-')[:16]:<16} msgs={r['n']:<5} {(r['title'] or '')[:40]}")
        elif a.cmd == "switch":
            print(db.switch_brief(conn, a.from_account, _project()))
        elif a.cmd == "handoff":
            print(db.handoff(conn, a.conv, _project()))
        elif a.cmd == "bootstrap":
            print("saved", ingest.bootstrap_project(conn, a.path, acct))
        elif a.cmd == "export-md":
            print(bundle.export_markdown(conn, a.folder), "files written")
        elif a.cmd == "forget":
            print("forgotten" if db.forget(conn, a.id) else "not found")
        elif a.cmd == "export":
            print("exported to", bundle.export_to(conn, a.path, a.format))
        elif a.cmd == "import":
            print(bundle.import_from(conn, a.path))
        elif a.cmd == "ingest-claude-code":
            print(json.dumps(ingest.ingest_claude_code_dir(conn, a.dir, a.account or acct)))
        elif a.cmd == "import-claude-export":
            print(ingest.import_claude_export(conn, a.path, a.account or acct))
    except permissions.PermissionDenied as e:
        print(f"denied: {e}", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except sqlite3.Error as e:
        print(f"error: the vault reported: {e}\nCheck it with: ctxvault doctor", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
