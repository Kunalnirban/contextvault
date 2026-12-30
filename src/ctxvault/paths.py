"""Cross-platform locations (Windows, macOS, every Linux)."""
import os
import sys
from pathlib import Path


def home() -> Path:
    env = os.environ.get("CTXVAULT_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "ctxvault"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ctxvault"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "ctxvault"


def private_home() -> Path:
    """The vault folder, readable only by this user (Windows user folders already are)."""
    h = home()
    if not h.exists():
        h.mkdir(parents=True, exist_ok=True)
        try:
            h.chmod(0o700)
        except OSError:
            pass
    return h


def db_path() -> Path:
    return home() / "ctxvault.db"


def grants_path() -> Path:
    return home() / "grants.json"


def audit_path() -> Path:
    return home() / "audit.log"


def claude_code_dir() -> Path:
    return Path.home() / ".claude"


def claude_desktop_config() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "Claude" / "claude_desktop_config.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "Claude" / "claude_desktop_config.json"
