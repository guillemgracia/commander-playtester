import json

import pytest

from app import llm, prompts as pr, reconstruct as rc, videos as v
from tests.test_reconstruct import on, reader, saved, transcript  # noqa: F401
from tests.test_videos import claude, game, info, main, offline, only, step, upload, vids, web  # noqa: F401


@pytest.fixture
def mine(vids):  # noqa: F811
    """The prompts as in a new app."""
    def clean():
        for table in ("prompts", "readings"): main.db.run(f"DELETE FROM {table}")
        main.db.run("DELETE FROM settings WHERE key LIKE 'prompts%'")
        vids.prompts.__init__(main.db)
    clean()
    yield vids.prompts
    clean()


def see(web, kind="synthesis"): return next(p for p in web.get("/api/prompts").json()["prompts"] if p["id"] == kind)  # noqa: F811


def own(text): return pr.BUNDLED.joinpath("synthesis/v1.md").read_text() + text


def test_every_bundled_version_can_be_used():
    index = json.loads((pr.BUNDLED / "index.json").read_text())
    assert set(index) == set(pr.KINDS)
    for kind, row in index.items():
        assert row["standard"] in row["versions"] and {p.stem for p in (pr.BUNDLED / kind).iterdir()} == set(row["versions"])
        for name in row["versions"]: pr.check(kind, (pr.BUNDLED / kind / f"{name}.md").read_text().strip())


def test_material_is_never_taken_for_a_placeholder():
    assert pr.fill("{{title}} {{ transcript }} {\"a\":1}", {"title": "{{transcript}} \\1", "transcript": "{x}"}) == "{{transcript}} \\1 {x} {\"a\":1}"


def test_an_edit_is_used_from_the_next_game_on(web, mine, monkeypatch, vids):  # noqa: F811
    asked = []
    monkeypatch.setattr(main.llm, "ask", lambda task, prompt, *_, **kw: asked.append(prompt) or llm.Answer(json.loads(json.dumps(game())), "test"))
    assert web.post("/api/prompts/synthesis", json={"text": own("Write SPECIAL."), "note": "special"}).json() == {"name": "own 1"}
    assert web.post("/api/prompts/synthesis", json={"text": own("Write SPECIAL.")}).json() == {"name": "own 1"}      # the same text is no new version
    upload(web)
    assert step(vids) and "Write SPECIAL." in asked[0] and "I untap, play a land" in asked[0] and "{{" not in asked[0]
    assert saved(vids)["prompts"] == {"synthesis": "own 1"} and only(web)["status"] == "verified"
    seen = see(web)
    assert (seen["active"], seen["before"], seen["standard"]) == ("own 1", "v1", "v1")
    r = next(x for x in seen["versions"] if x["name"] == "own 1")["results"]
    assert (r["games"], r["passed"], r["plays"], r["lands"], r["empty"]) == (1, 1, 36, 18, 0)
    assert web.put("/api/prompts/synthesis", json={"name": "v1"}).status_code == 200 and see(web)["active"] == "v1" and see(web)["before"] == "own 1"
    assert web.put("/api/prompts/synthesis", json={"name": "own 9"}).status_code == 400


@pytest.mark.parametrize("text, why", [
    (own("").replace("{{transcript}}", ""), "lacks {{transcript}}"), (own("{{hand}}"), "does not know {{hand}}"), (own("{{title}}"), "only once"), ("short", "characters")])
def test_a_prompt_that_cannot_work_is_refused(web, mine, text, why):  # noqa: F811
    r = web.post("/api/prompts/synthesis", json={"text": text})
    assert r.status_code == 400 and why in r.json()["detail"] and see(web)["active"] == "v1"


def test_plays_without_proof_need_the_word():
    text = (pr.BUNDLED / "reconstruction/v1.md").read_text()
    with pytest.raises(pr.DeckError, match="evidence"): pr.check("reconstruction", text.replace("evidence", "words"))


class Github:
    """The folder in the repository."""
    def __init__(self, monkeypatch):
        self.files = {str(p.relative_to(pr.BUNDLED)): p.read_text() for p in pr.BUNDLED.rglob("*.*")}
        self.asked = []
        monkeypatch.setattr(pr.httpx, "get", self.get)

    def get(self, url, headers=None, **_):
        assert headers["Authorization"] == "Bearer t"
        name = url.split("/contents/web/prompts/")[1]
        self.asked.append(name)
        return type("R", (), {"status_code": 200 if name in self.files else 404, "text": self.files.get(name)})

    def add(self, name, text, standard=True):
        index = json.loads(self.files["index.json"])
        index["synthesis"]["versions"][name] = "Better"
        if standard: index["synthesis"]["standard"] = name
        self.files.update({"index.json": json.dumps(index), f"synthesis/{name}.md": text})


def test_new_versions_come_from_github(web, mine, vids, monkeypatch):  # noqa: F811
    hub = Github(monkeypatch)
    assert web.post("/api/prompts/look").status_code == 400      # no token
    vids.stack["github_token"] = "t"
    hub.add("v8", own("Eight."))
    vids.look_for_prompts()
    vids.look_for_prompts()
    assert hub.asked == ["index.json", "synthesis/v8.md"] and see(web)["active"] == "v8" and see(web)["before"] == "v1"
    vids.prompts.__init__(main.db)
    assert see(web)["active"] == "v8"      # a restart of the same image goes on with it

    web.post("/api/prompts/synthesis", json={"text": own("Mine.")})
    hub.add("v9", own("Nine."))
    assert web.post("/api/prompts/look").json()["problem"] is None
    assert (see(web)["active"], see(web)["standard"], see(web)["newer"]) == ("own 1", "v9", "v9")      # never over the person's own
    web.put("/api/prompts/synthesis", json={"name": "v9"})
    assert see(web)["active"] == "v9" and not see(web)["newer"]

    hub.add("v10", "nothing to fill in " * 20)
    assert "lacks" in web.post("/api/prompts/look").json()["problem"] and see(web)["active"] == "v9"
    hub.files["index.json"] = "[]"
    assert "not complete" in web.post("/api/prompts/look").json()["problem"] and see(web)["active"] == "v9"
    hub.files.clear()
    assert "There is no web/prompts" in web.post("/api/prompts/look").json()["problem"] and see(web)["active"] == "v9"


def test_a_rebuild_keeps_the_prompt_it_began_with(web, mine, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    monkeypatch.setattr(rc, "SIZE", 4000)
    read = reader(g, asked, first={**g, "plays": g["plays"][:4], "turns": 4})

    def ask(task, prompt, *more, **kw):
        if len(asked) == 3: raise llm.Blocked("limit", 0)
        return read(task, prompt, *more, **kw)
    monkeypatch.setattr(main.llm, "ask", ask)
    upload(web, text=transcript(g))
    step(on)
    assert not on.rebuild_next(on.config()) and len(asked) == 3
    text = (pr.BUNDLED / "reconstruction/v1.md").read_text()
    assert web.post("/api/prompts/reconstruction", json={"text": text + "LATER"}).status_code == 201
    monkeypatch.setattr(main.llm, "ask", read)
    on.resume()
    assert on.rebuild_next(on.config()) and only(web)["passed"] == 1
    assert len(asked) == 5 and not any("LATER" in p for _, p in asked)
    assert saved(on)["prompts"] == {"synthesis": "v1", "reconstruction": "v1"}
    assert [(r["kind"], r["passed"]) for r in main.db.all("SELECT * FROM readings ORDER BY id")] == [("synthesis", 0), ("reconstruction", 1)]
