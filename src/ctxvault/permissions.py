"""Consent gate. Every file/config access outside the vault needs an explicit grant.

Kinds: read (path), write (path), config (path edited, e.g. Claude settings).
Interactive terminals are asked each time (once / always / no). Non-interactive
callers (MCP server, hooks) can only use grants made earlier; otherwise denied.
"""
import json
import os
import sys
import time
from pathlib import Path

from . import paths

KINDS = ("read", "write", "config", "network")  # network: host name, e.g. openrouter.ai


class PermissionDenied(Exception):
    pass


def _norm(p, kind: str = "read") -> str:
    if kind == "network":
        return str(p).strip().lower()
    return os.path.normcase(str(Path(p).expanduser().resolve()))


def _load() -> list:
    try:
        return json.loads(paths.grants_path().read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return []


def _save(grants: list) -> None:
    paths.home().mkdir(parents=True, exist_ok=True)
    paths.grants_path().write_text(json.dumps(grants, indent=2), "utf-8")


def audit(event: str, kind: str, target: str, ok: bool) -> None:
    paths.home().mkdir(parents=True, exist_ok=True)
    with paths.audit_path().open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{event}\t{kind}\t{target}\t{'allow' if ok else 'deny'}\n")


def list_grants() -> list:
    return _load()


def grant(kind: str, path) -> None:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    grants = _load()
    entry = {"kind": kind, "path": _norm(path, kind), "at": int(time.time())}
    if entry["path"] not in [g["path"] for g in grants if g["kind"] == kind]:
        grants.append(entry)
        _save(grants)


def revoke(kind: str, path) -> int:
    grants = _load()
    keep = [g for g in grants if not (g["kind"] == kind and g["path"] == _norm(path, kind))]
    _save(keep)
    return len(grants) - len(keep)


def _covered(kind: str, target: str) -> bool:
    for g in _load():
        if g["kind"] != kind:
            continue
        base = g["path"]
        if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def allowed(kind: str, path) -> bool:
    """Is there a grant already? Never asks and writes nothing to the audit log."""
    return _covered(kind, _norm(path, kind))


def require(kind: str, path, reason: str, interactive: bool | None = None) -> Path:
    """Return the resolved path if allowed, else raise PermissionDenied."""
    target = _norm(path, kind)  # lower-cased on Windows: only for comparing
    real = Path(path) if kind == "network" else Path(path).expanduser().resolve()
    if _covered(kind, target):
        audit("grant-hit", kind, target, True)
        return real
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stderr.isatty()
    if not interactive:
        audit("no-grant", kind, target, False)
        raise PermissionDenied(
            f"ctxvault needs {kind} permission for {target} ({reason}). "
            f"Run: ctxvault grant {kind} \"{target}\""
        )
    sys.stderr.write(f"\nctxvault wants {kind.upper()} access\n  path:   {target}\n  reason: {reason}\n"
                     "Allow? [o]nce / [a]lways / [N]o: ")
    sys.stderr.flush()
    ans = (sys.stdin.readline() or "").strip().lower()
    if ans in ("a", "always"):
        grant(kind, target)
        audit("ask", kind, target, True)
    elif ans in ("o", "once", "y", "yes"):
        audit("ask-once", kind, target, True)
    else:
        audit("ask", kind, target, False)
        raise PermissionDenied(f"{kind} access to {target} denied by user")
    return real
