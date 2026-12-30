"""Who is calling: an account (whose login) and a client (which tool).

Order of precedence for the account:
  1. the connector token of a remote request (set per request by the HTTP server),
  2. CTXVAULT_ACCOUNT in the environment (pinned in a tool's config),
  3. the active account chosen with `ctxvault use NAME [--client TOOL]`.
Switching the login inside a tool therefore needs one command, not a config edit."""
import contextvars
import json
import os
from dataclasses import dataclass

from . import paths


@dataclass(frozen=True)
class Identity:
    account: str | None = None
    client: str | None = None
    remote: bool = False  # came in with a per-account connector token, so no access to this computer's files
    read_only: bool = False  # a link that may look but not change anything

    @property
    def actor(self) -> str:
        """Name shown on the board, e.g. work/cursor."""
        return "/".join(p for p in (self.account, self.client) if p) or "unknown"

    @property
    def inboxes(self) -> list[str]:
        """Message addresses this caller answers to."""
        return list(dict.fromkeys(n for n in (self.actor, self.account, self.client) if n))


_current: contextvars.ContextVar = contextvars.ContextVar("ctxvault_identity", default=None)


def _file():
    return paths.home() / "active_accounts.json"


def active() -> dict:
    try:
        data = json.loads(_file().read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def use(account: str | None, client: str | None = None) -> None:
    """Make `account` the active one for a tool, or for every tool when client is None."""
    data = active()
    if client is None:
        data = {}
    if account:
        data[client or "*"] = account
    else:
        data.pop(client or "*", None)
    paths.home().mkdir(parents=True, exist_ok=True)
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    tmp.replace(_file())


def local(client: str | None = None) -> Identity:
    client = client or os.environ.get("CTXVAULT_CLIENT")
    account = os.environ.get("CTXVAULT_ACCOUNT")
    if not account:
        a = active()
        account = a.get(client or "") or a.get("*")
    return Identity(account, client)


def current() -> Identity:
    return _current.get() or local()


def bind(ident: Identity):
    """Set the caller for the running request; pass the result to unbind()."""
    return _current.set(ident)


def unbind(tok) -> None:
    _current.reset(tok)
