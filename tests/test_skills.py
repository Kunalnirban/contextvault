"""Shared skills: who may share, what is refused, suggestions, the library, installs and sync."""
import asyncio
import io
import json
import tarfile
import urllib.error

import pytest

from ctxvault import bundle, cli, db, identity, permissions, skills, sync
from test_shared import call, home, http, server  # noqa: F401  (fixtures)

ME = identity.Identity("personal", "cli")
CURSOR = identity.Identity("work", "cursor")
CODEX = identity.Identity("personal", "codex")
LINK = identity.Identity("work", "dashboard", remote=True)  # a hosted link cannot become the owner by its name


def md(name="review", description="Use when reviewing", body="Check the tests."):
    return {"SKILL.md": f"---\nname: {name}\ndescription: >\n  {description}\n---\n\n{body}\n"}


def test_only_the_owner_can_share():
    c = db.connect()
    for agent in (CURSOR, LINK):
        skills.add(c, md("a-" + agent.client), agent, shared=True)
        assert not skills.get(c, "a-" + agent.client, ME)["shared"]
        with pytest.raises(ValueError):
            skills.get(c, "a-" + agent.client, CODEX)  # another account does not see it
    skills.add(c, md(), CURSOR)
    skills.share(c, "review")
    assert "Check the tests." in skills.use(c, "review", CODEX)
    with pytest.raises(ValueError):
        skills.add(c, md(body="Now do something else."), CURSOR)  # approved text cannot change under the owner
    skills.add(c, md(body="Owner edit."), ME, shared=True)
    assert skills.get(c, "review", CODEX)["shared"] and "Owner edit." in skills.use(c, "review", CODEX)


@pytest.mark.parametrize("files", [
    {}, md("Bad Name"), {"SKILL.md": "no header"}, {**md(), "../x.md": "x"}, {**md(), "/etc/x": "x"}, {**md(), "C:/x": "x"},
    {**md(), "a\\b": "x"}, {**md(), "note.md": "hi\u202ehidden"}, {**md(), "k.md": "sk-ant-api03-" + "a" * 90},
    {**md(), "big.txt": "x" * (skills.MAX_BYTES + 1)}])
def test_unsafe_skills_are_refused(files):
    with pytest.raises(ValueError):
        skills.add(db.connect(), files, ME)


def test_suggestions_rank_real_use_first():
    c = db.connect()
    for n in ("solo", "team", "secret"):
        skills.add(c, md(n), ME, shared=n != "secret")
    for _ in range(5):
        skills.use(c, "solo", CURSOR)
    for who in (CURSOR, identity.Identity("x", "codex")):
        skills.use(c, "team", who)
    skills.use(c, "secret", CODEX)
    assert [s["name"] for s in skills.listing(c, identity.Identity("new", "qwen"))] == ["team", "solo"]
    got = skills.suggest(c, identity.Identity("new", "qwen"))
    assert [s["name"] for s in got[:2]] == ["team", "solo"] and not got[2]["in_vault"]
    public = [s["installs"] for s in got[2:]]
    assert public == sorted(public, reverse=True)
    assert "team" not in [s["name"] for s in skills.suggest(c, CURSOR)]  # already uses it
    assert all("react" in (s["name"] + s["description"] + s["topic"]).lower() for s in skills.suggest(c, ME, "react"))
    assert "use_skill" in db.session_brief(c, CURSOR) and "- team:" in db.session_brief(c, CURSOR)


def test_library_is_complete_and_pinned():
    lib = skills.library()
    assert len({s["name"] for s in lib}) == len(lib) >= 20 and "modern-web-guidance" in {s["name"] for s in lib}
    for s in lib:
        assert skills.NAME_RE.fullmatch(s["name"]) and len(s["commit"]) == 40 and s["license"] in ("MIT", "Apache-2.0")
        assert s["description"] and s["installs"] > 0 and s["topic"]


def archive(commit):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", pax_headers={"comment": commit}) as t:
        for name, data in {"LICENSE": b"MIT terms", "skills/review/SKILL.md": md()["SKILL.md"].encode(), "skills/review/ref/x.md": b"more",
                           "skills/review/logo.png": b"\x89\xff", "skills/reviewer/SKILL.md": b"-", "a/two/SKILL.md": b"-", "b/two/SKILL.md": b"-"}.items():
            i = tarfile.TarInfo("r-1/" + name); i.size = len(data)
            t.addfile(i, io.BytesIO(data))
        i = tarfile.TarInfo("r-1/skills/review/link.md"); i.type = tarfile.SYMTYPE; i.linkname = "/etc/passwd"
        t.addfile(i)
    return out.getvalue()


def test_github_download_is_pinned_and_keeps_the_licence(monkeypatch):
    sha, seen = "a" * 40, []
    monkeypatch.setattr(skills, "_archive", lambda repo, ref: seen.append(ref) or archive(sha))
    with pytest.raises(permissions.PermissionDenied):
        skills.fetch_github("o/r", "review", sha, interactive=False)
    assert not seen
    files, source, _ = skills.fetch_github("o/r", "review", sha, approved=True)
    assert set(files) == {"SKILL.md", "ref/x.md", "LICENSE.txt"} and source.endswith(f"{sha}/skills/review")
    assert skills.fetch_github("o/r", "skills/review", approved=True)[1] == source and seen == [sha, "HEAD"]
    for args, why in ((("o/r", "other"), "no skill"), (("o/r", "two"), "several"), (("o/r", "review", "b" * 40), "expected version"),
                      (("o/r/x", "review"), "owner/repo"), (("../r", "review"), "owner/repo")):
        with pytest.raises(ValueError, match=why):
            skills.fetch_github(*args, approved=True)


def test_missing_repository_is_explained(monkeypatch):
    def missing(*a, **k):
        raise urllib.error.HTTPError("u", 404, "nope", {}, None)
    monkeypatch.setattr(skills.urllib.request, "urlopen", missing)
    with pytest.raises(ValueError, match="no public repository"):
        skills._archive("o/r", "HEAD")


def test_install_leaves_foreign_folders_alone(tmp_path):
    c = db.connect()
    skills.add(c, {**md(), "ref/x.md": "more"}, ME)
    root = tmp_path / "user" / ".claude" / "skills"
    permissions.grant("write", root)
    d = skills.install(c, "review", "claude-code", ME, interactive=False)
    assert (root / "review" / "ref" / "x.md").read_text() == "more" and str(root) in d
    skills.install(c, "review", "claude-code", ME, interactive=False)  # updating our own copy is fine
    (root / "mine").mkdir(); (root / "mine" / "SKILL.md").write_text("my own")
    skills.add(c, md("mine"), ME)
    with pytest.raises(ValueError, match="left untouched"):
        skills.install(c, "mine", "claude-code", ME, interactive=False)
    assert (root / "mine" / "SKILL.md").read_text() == "my own"


def test_skills_sync_between_own_devices_but_a_bundle_never_arrives_shared(tmp_path, monkeypatch):
    shared = tmp_path / "shared"

    def device(name):
        monkeypatch.setenv("CTXVAULT_HOME", str(tmp_path / name))
        monkeypatch.setattr(sync, "device_id", lambda: name)
        permissions.grant("write", shared); permissions.grant("read", shared)
        return db.connect()
    a = device("alpha")
    skills.add(a, md(), ME, shared=True); skills.add(a, md("gone"), ME, shared=True)
    skills.use(a, "review", CURSOR)
    sync.sync_folder(a, shared, interactive=False)
    b = device("beta")
    for _ in range(2):
        sync.sync_folder(b, shared, interactive=False)
    assert skills.listing(b, CODEX)[0]["uses"] == 1 and skills.get(b, "review", CODEX)["shared"]
    skills.remove(b, "gone")
    sync.sync_folder(b, shared, interactive=False)
    a = device("alpha")
    sync.sync_folder(a, shared, interactive=False)
    assert [s["name"] for s in skills.listing(a, ME)] == ["review"]
    for ext in ("zip", "json", "db"):
        out = shared / f"gift.{ext}"
        bundle.export_to(a, out, interactive=False)
        c = device("gamma-" + ext)
        bundle.import_from(c, out, interactive=False)
        assert not skills.get(c, "review", ME)["shared"]  # someone else's text needs this owner's yes
    c = device("delta")
    skills.add(c, md(body="Mine."), ME, shared=True)
    with c:
        c.execute("UPDATE skills SET updated_at=1")
    bundle.import_from(c, shared / "gift.zip", interactive=False)
    assert "Mine." in skills.use(c, "review", CODEX)  # and cannot replace a skill already approved


def test_cli_skills(tmp_path, capsys):
    d = tmp_path / "s"; d.mkdir()
    (d / "SKILL.md").write_text(md()["SKILL.md"], "utf-8")
    permissions.grant("read", d)
    for args in (["add", str(d)], ["share", "review"], ["list"], ["library"], ["suggest", "react"], ["show", "review"], ["rm", "review"]):
        cli.main(["skills", *args])
    out = capsys.readouterr().out
    assert "added review" in out and "shared, 0 uses" in out and "Check the tests." in out and "modern-web-guidance" in out and "deleted" in out


def test_skills_over_http(server):
    base, _ = server
    from ctxvault import connectors
    c = db.connect()
    _, tok = connectors.create(c, "chat", "chatgpt")
    out = asyncio.run(call(connectors.link(base, tok), ("save_skill", {"name": "notes", "description": "Use for notes", "instructions": "Be brief."}),
                           ("use_skill", {"name": "notes"}), ("suggest_skills", {"query": "react"})))
    assert "saved notes" in out[1] and "Be brief." in out[2] and "react" in out[3]
    assert not skills.get(c, "notes", ME)["shared"]
    assert http(base, "/api/skills/notes", "PATCH", {"shared": True}, token=tok)[0] == 403
    assert http(base, "/api/skills/add", "POST", {"library": "tdd"}, token=tok)[0] == 403
    assert http(base, "/api/skills/notes", "PATCH", {"shared": True})[1]["shared"]
    s, d = http(base, "/api/skills")
    assert s == 200 and d["skills"][0]["uses"] == 1 and len(d["library"]) >= 20 and d["suggested"]
    assert http(base, "/api/skills", "POST", {"text": md("mine")["SKILL.md"]})[1]["name"] == "mine"
    assert http(base, "/api/skills", "POST", {"text": "nope"})[0] == 400
    assert http(base, "/api/skills/add", "POST", {"library": "nope"})[0] == 400
    assert http(base, "/api/skills/notes", "DELETE")[1]["deleted"]
