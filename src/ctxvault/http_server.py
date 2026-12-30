"""One local server for everything that speaks HTTP: remote MCP (/mcp), the dashboard (/) and its API (/api).

Two kinds of callers:
  - the owner, with the token in the vault home (or CTXVAULT_TOKEN): dashboard and full MCP access;
  - a connector, with its own token as a bearer header or inside the link /c/<token>/mcp, for tools such as
    ChatGPT that can only be given a URL. It acts as one account and cannot touch files on this computer."""
import hmac
import json
import os
import re
import secrets
import time

from . import identity, paths


def token() -> str:
    t = os.environ.get("CTXVAULT_TOKEN")
    if t:
        return t
    f = paths.home() / "http_token"
    if f.exists():
        return f.read_text("utf-8").strip()
    paths.private_home()
    t = secrets.token_urlsafe(32)
    f.write_text(t, "utf-8")
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
    return t


MAX_BODY = 1_000_000  # bytes
RATE = 300  # requests per minute per caller
_LINK = re.compile(r"^/c/([A-Za-z0-9_\-]{20,})(/mcp/?)$")
_PUBLIC = ("/", "/health", "/favicon.ico")  # the page itself holds no data; its API calls carry the token


class BearerAuth:
    def __init__(self, app, tok, rate=RATE, resolve=None):
        self.app, self.tok, self.rate, self.hits = app, tok.encode(), rate, {}
        self.resolve = resolve or (lambda t: None)

    def _limited(self, key) -> bool:
        now = time.time()
        recent = [t for t in self.hits.get(key, []) if now - t < 60]
        if len(self.hits) > 10000:  # bound memory under many distinct clients
            self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < 60}
        if len(recent) >= self.rate:
            return True
        self.hits[key] = recent + [now]
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, headers = scope["path"], dict(scope["headers"])
        if path == "/health":
            return await _reply(send, 200, {"ok": True, "app": "ctxvault"})
        client = (scope.get("client") or ("?",))[0]
        if path in _PUBLIC:
            if self._limited(f"ip:{client}"):
                return await _reply(send, 429, {"error": "rate limit"}, receive)
            return await self.app(scope, receive, send)
        m = _LINK.match(path)
        if m:
            given, path = m.group(1), "/mcp"
            scope = {**scope, "path": path, "raw_path": path.encode()}
        else:
            hdr = headers.get(b"authorization", b"")
            given = hdr[7:].decode("latin-1") if hdr.lower().startswith(b"bearer ") else ""
        ident = None
        if given and not m and hmac.compare_digest(given.encode("latin-1"), self.tok):
            ident = identity.local("owner")
        elif given:
            ident = self.resolve(given)
        # Tunnels make everyone share one address, so known callers are counted by who they are.
        if self._limited(f"id:{ident.actor}" if ident else f"ip:{client}"):
            return await _reply(send, 429, {"error": "rate limit"}, receive)
        if not ident:
            return await _reply(send, 401, {"error": "unauthorized"}, receive)
        try:
            size = int(headers.get(b"content-length", b"0") or 0)
        except ValueError:
            return await _reply(send, 400, {"error": "bad content-length"}, receive)
        if size > MAX_BODY:
            return await _reply(send, 413, {"error": "body too large"}, receive)
        if path == "/mcp":  # never log link tokens or bodies
            print(json.dumps({"t": int(time.time()), "who": ident.actor, "path": path}), flush=True)
        scope["ctxvault.identity"] = ident
        await self.app(scope, receive, send)


async def _reply(send, status, obj, receive=None):
    # Closing with an unread request body makes the OS reset the connection, and the caller never sees the error.
    left = MAX_BODY
    while receive and left > 0:
        msg = await receive()
        left -= len(msg.get("body", b""))
        if not msg.get("more_body"):
            break
    body = json.dumps(obj).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def build_app(tok=None):
    from . import connectors, web
    from .mcp_server import _conn, mcp
    app = mcp.streamable_http_app()
    app.router.routes.extend(web.routes())
    return BearerAuth(app, tok or token(), resolve=lambda t: connectors.resolve(_conn(), t))


def running(port) -> bool:
    """Is a ctxvault server already on this port?"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
            return json.load(r).get("app") == "ctxvault"
    except (OSError, ValueError):
        return False


def _keep_chats_fresh():
    """Copy new chats every minute from the tool folders the owner allowed."""
    from . import backup, capture, db
    conn = db.connect()
    while True:
        try:
            backup.daily(conn)
            capture.run(conn)
        except Exception as e:  # a locked file or database: try again in a minute
            print(f"ctxvault: could not back up or copy chats: {type(e).__name__}", flush=True)
        time.sleep(60)


def run(host="127.0.0.1", port=8765, open_browser=False):
    import uvicorn
    url = f"http://127.0.0.1:{port}/#token={token()}"  # a #fragment never leaves the browser
    if open_browser:
        import threading
        import webbrowser
        if running(port):
            webbrowser.open(url)
            print("dashboard already running, opened it in your browser")
            return
        threading.Timer(1.5, webbrowser.open, (url,)).start()
    print(f"ctxvault on http://{host}:{port}  (MCP at /mcp, dashboard at /)\n"
          f"Token: {'CTXVAULT_TOKEN' if os.environ.get('CTXVAULT_TOKEN') else paths.home() / 'http_token'}. "
          "Open the dashboard with: ctxvault dashboard", flush=True)
    import threading
    threading.Thread(target=_keep_chats_fresh, daemon=True).start()
    uvicorn.run(build_app(), host=host, port=port, log_level="warning")
