"""Every test gets its own vault and its own user folder. Nothing may touch the real ones."""
import pytest


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / "home"))
    for v in ("CTXVAULT_ACCOUNT", "CTXVAULT_CLIENT", "CTXVAULT_TOKEN", "CTXVAULT_PROJECT", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "CTXVAULT_PUBLIC_URL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "user"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "user" / "AppData"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "user" / ".config"))
    return tmp_path
