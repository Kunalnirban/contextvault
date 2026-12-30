"""Dashboard page and its JSON API. Mounted by http_server, which authenticates every /api call first."""
import json
import os
from importlib import resources

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import __version__, board, clients, connectors, db, identity, paths, skills
from . import capture as chat_capture

MAX_BODY = 1_000_000
_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
        "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _conn():
    from .mcp_server import _conn as shared
    return shared()


class Forbidden(Exception):
    pass


class Missing(Exception):
    pass


def _api(fn, owner=False, fetch=None):
    """JSON in, JSON out. Handlers run on the event loop, one at a time, so they can share one connection."""
    async def endpoint(request: Request):
        ident = request.scope["ctxvault.identity"]
        if not ident.remote:  # the owner can look at the vault as any of their accounts
            ident = identity.Identity(request.headers.get("x-ctxvault-account") or ident.account, "dashboard")
        body = {}
        if request.method in ("POST", "PATCH"):
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > MAX_BODY:
                    return JSONResponse({"error": "body too large"}, 413)
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return JSONResponse({"error": "expected a JSON object"}, 400)
        tok = identity.bind(ident)
        try:
            if ident.read_only and request.method != "GET":
                raise Forbidden("this link can only read")
            if owner and ident.remote:
                raise Forbidden("only the vault owner can do this")
            if fetch:  # slow downloads run beside the server, not in it
                body["_fetched"] = await run_in_threadpool(fetch, body)
            return JSONResponse(fn(_conn(), request, body, ident), headers={"Cache-Control": "no-store"})
        except board.Taken as e:
            return JSONResponse({"error": str(e), "taken": True}, 409)
        except Forbidden as e:
            return JSONResponse({"error": str(e)}, 403)
        except Missing as e:
            return JSONResponse({"error": f"not found: {e}"}, 404)
        except OSError as e:
            return JSONResponse({"error": f"could not reach the source: {e}"}, 502)
        except (ValueError, TypeError, KeyError) as e:
            return JSONResponse({"error": str(e)}, 400)
        finally:
            identity.unbind(tok)
    return endpoint


def _pick(body, *names):
    return {k: body[k] for k in names if body.get(k) is not None}


def rev(c, req, body, me):
    """Cheap change marker: the page polls this and reloads only when it moved."""
    return {"rev": f"{c.execute('PRAGMA data_version').fetchone()[0]}-{c.total_changes}"}


def overview(c, req, body, me):
    out = {"version": __version__, "you": me.actor, "account": me.account, "owner": not me.remote,
           "status": db.full_status(c), "projects": db.list_projects(c), "accounts": db.list_accounts(c)}
    names = {p["project"] for p in out["projects"]}
    out["projects"] += [{"project": r[0], "chats": 0, "memories": 0} for r in c.execute(
        "SELECT DISTINCT project FROM tasks WHERE project IS NOT NULL ORDER BY project") if r[0] not in names]
    if not me.remote:
        out.update(clients=clients.status(), connectors=connectors.list_all(c), home=str(paths.home()),
                   public_url=os.environ.get("CTXVAULT_PUBLIC_URL", ""))
    return out


def tasks(c, req, body, me):
    return board.list_tasks(c, project=req.query_params.get("project") or None)


_TASK = ("title", "description", "status", "owner", "priority", "project", "labels", "depends_on", "result")


def task_new(c, req, body, me):
    if not str(body.get("title") or "").strip():
        raise ValueError("title is required")
    return board.get_task(c, board.upsert_task(c, actor=me.actor, **_pick(body, *_TASK)))


def task_get(c, req, body, me):
    t = board.get_task(c, req.path_params["id"], events=True)
    if not t:
        raise Missing(req.path_params["id"])
    return t


def task_edit(c, req, body, me):
    task_get(c, req, body, me)
    board.upsert_task(c, req.path_params["id"], actor=me.actor, force=bool(body.get("force")), **_pick(body, *_TASK))
    return task_get(c, req, body, me)


def task_del(c, req, body, me):
    return {"deleted": board.delete_task(c, req.path_params["id"])}


def task_comment(c, req, body, me):
    board.comment(c, req.path_params["id"], str(body.get("body") or ""), me.actor)
    return task_get(c, req, body, me)


def memories(c, req, body, me):
    q, project = req.query_params.get("q", "").strip(), req.query_params.get("project") or None
    return db.search_memories(c, q, 50, project) if q else db.list_recent(c, 100, project)


def memory_new(c, req, body, me):
    project = body.get("project") or None
    return {"id": db.save_memory(c, str(body.get("title") or ""), str(body.get("body") or ""), body.get("type") or "note",
                                 body.get("tags"), account=me.account, client=me.client,
                                 scope="project" if project else "global", project=project,
                                 visibility=body.get("visibility") or "shared")}


def memory_edit(c, req, body, me):
    return {"id": db.update_memory(c, req.path_params["id"], **_pick(body, "title", "body", "tags"))}


def memory_del(c, req, body, me):
    if not db.can_see(c, req.path_params["id"]):
        raise Missing(req.path_params["id"])
    return {"deleted": db.forget(c, req.path_params["id"])}


def chats(c, req, body, me):
    q, project = req.query_params.get("q", "").strip(), req.query_params.get("project") or None
    if q:
        return {"hits": db.search_messages(c, q, 40, project)}
    return {"chats": db.list_conversations(c, req.query_params.get("account") or None, 200, project)}


def capture_list(c, req, body, me):
    return {"tools": chat_capture.status(c), "unsupported": list(chat_capture.UNSUPPORTED.values()), "skipped": chat_capture.skipped()}


def capture_turn(c, req, body, me):
    tool = str(body.get("client"))
    if tool not in chat_capture.SOURCES:
        raise ValueError("unknown tool")
    chat_capture.turn(tool, bool(body.get("on")))
    return {"copied": chat_capture.run(c, [tool], seconds=20) if body.get("on") else None, "tools": chat_capture.status(c)}


def chat_edit(c, req, body, me):
    db.set_chat_private(c, req.path_params["id"], bool(body.get("private")))
    return {"private": bool(body.get("private"))}


def chat_del(c, req, body, me):
    return {"deleted": db.forget_chat(c, req.path_params["id"])}


def chat_text(c, req, body, me):
    at = req.query_params.get("at")
    r = db.resume_conversation(c, req.path_params["id"], last_n=60, budget_chars=40_000, at=int(at) if at else None)
    if not r:
        raise Missing(req.path_params["id"])
    return {"text": db.resume_text(r)}


def chat(c, req, body, me):
    r = db.resume_conversation(c, req.path_params["id"], last_n=300, budget_chars=300_000)
    if not r or not r["last_messages"]:
        raise Missing(req.path_params["id"])
    return r


def messages(c, req, body, me):
    return board.list_messages(c, 200, req.query_params.get("project") or None)


def message_new(c, req, body, me):
    if not str(body.get("body") or "").strip():
        raise ValueError("message is empty")
    return {"id": board.send_message(c, body.get("to") or "*", body.get("topic") or "note", body["body"], me.actor,
                                     body.get("project") or None)}


def connector_new(c, req, body, me):
    cid, tok = connectors.create(c, str(body.get("account") or ""), str(body.get("client") or "chatgpt"),
                                 bool(body.get("read_only")))
    base = str(body.get("base") or os.environ.get("CTXVAULT_PUBLIC_URL") or req.base_url)
    return {"id": cid, "url": connectors.link(base, tok)}


def connector_del(c, req, body, me):
    return {"revoked": connectors.revoke(c, req.path_params["id"])}


def skill_list(c, req, body, me):
    out = {"skills": skills.listing(c, me, req.query_params.get("q", "")), "suggested": skills.suggest(c, me, limit=6)}
    have = {r[0] for r in c.execute("SELECT name FROM skills")}
    out["library"] = [{**s, "added": s["name"] in have} for s in skills.library()]
    return out


def skill_get(c, req, body, me):
    return skills.get(c, req.path_params["name"], me)


def _download(body):
    """A library skill by name, or any public one as owner/repo + skill. Clicking Add is the permission."""
    if body.get("library"):
        e = skills.library_entry(str(body["library"]))
        return e["name"], skills.fetch_github(e["repo"], e["path"], e["commit"], approved=True), e["license"]
    return None, skills.fetch_github(str(body.get("repo") or ""), str(body.get("skill") or ""), approved=True), None


def skill_add(c, req, body, me):
    name, (files, source, lic), known = body["_fetched"]
    return {"name": skills.add(c, files, me, source, known or lic, name=name)}


def skill_write(c, req, body, me):
    return {"name": skills.add(c, {"SKILL.md": str(body.get("text") or "")}, me)}


def skill_share(c, req, body, me):
    skills.share(c, req.path_params["name"], bool(body.get("shared")))
    return skills.get(c, req.path_params["name"], me)


def skill_del(c, req, body, me):
    return {"deleted": skills.remove(c, req.path_params["name"])}


def use_account(c, req, body, me):
    identity.use(str(body.get("account") or "").strip() or None, body.get("client") or None)
    return {"active": identity.active()}


async def page(request):
    html = resources.files("ctxvault").joinpath("dashboard.html").read_text("utf-8")
    return HTMLResponse(html, headers={"Content-Security-Policy": _CSP, "Cache-Control": "no-store",
                                       "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})


async def favicon(request):
    return Response(status_code=204)


def routes():
    def r(path, method, fn, owner=False, fetch=None):
        return Route("/api" + path, _api(fn, owner, fetch), methods=[method])
    return [
        Route("/", page), Route("/favicon.ico", favicon),
        r("/rev", "GET", rev), r("/overview", "GET", overview),
        r("/tasks", "GET", tasks), r("/tasks", "POST", task_new), r("/tasks/{id}", "GET", task_get),
        r("/tasks/{id}", "PATCH", task_edit), r("/tasks/{id}", "DELETE", task_del),
        r("/tasks/{id}/comments", "POST", task_comment),
        r("/memories", "GET", memories), r("/memories", "POST", memory_new),
        r("/memories/{id}", "PATCH", memory_edit), r("/memories/{id}", "DELETE", memory_del),
        r("/chats", "GET", chats), r("/chats/{id:path}/text", "GET", chat_text), r("/chats/{id:path}", "GET", chat),
        r("/chats/{id:path}", "PATCH", chat_edit, True), r("/chats/{id:path}", "DELETE", chat_del, True),
        r("/messages", "GET", messages), r("/messages", "POST", message_new),
        r("/capture", "GET", capture_list, True), r("/capture", "POST", capture_turn, True),
        r("/skills", "GET", skill_list), r("/skills", "POST", skill_write, True),
        r("/skills/add", "POST", skill_add, True, _download), r("/skills/{name}", "GET", skill_get),
        r("/skills/{name}", "PATCH", skill_share, True), r("/skills/{name}", "DELETE", skill_del, True),
        r("/connectors", "POST", connector_new, True), r("/connectors/{id}", "DELETE", connector_del, True),
        r("/use", "POST", use_account, True),
    ]
