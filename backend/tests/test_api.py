import os

import pytest
from fastapi.testclient import TestClient

from sync_manager.app import create_app
from sync_manager.files import sha

PASSWORD = "test-owner-credential-only-for-sample-files"
CONTENT = b"local sample\n"
ORIGINAL = b"previous contents\n"
MISSING = "-"


def require(response, status=200):
    assert response.status_code == status, response.text
    return response


def auth(token):
    return {"Authorization": "Bearer " + token}


def download(client, route, header, path):
    return client.get(route, headers=header, params={"path": path})


def upload(client, route, header, path, content, expected=MISSING, wanted=None):
    return client.put(route, headers={
        **header, "X-Expected-SHA256": expected, "X-Content-SHA256": wanted or sha(content),
    }, params={"path": path}, content=content)


def pair(client, owner, role, label="Windows sample device"):
    code = require(client.post("/api/invites", headers=owner, json={"role": role})).json()["code"]
    payload = {"code": code, "label": label, "role": role}
    info = require(client.post("/api/pair", json=payload)).json()
    require(client.post("/api/pair", json=payload), 401)
    return info


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNC_PEER_URL", raising=False)
    monkeypatch.setenv("SYNC_RETENTION", "2")
    root = tmp_path.resolve() / "approved"
    data = tmp_path.resolve() / "state"
    folder = root / "sample"
    folder.mkdir(parents=True)
    (folder / "hello.txt").write_bytes(CONTENT)
    app = create_app(data, root, PASSWORD)
    with TestClient(app) as client:
        token = require(client.post("/api/login", json={"password": PASSWORD})).json()["token"]
        owner = auth(token)
        project = require(client.post("/api/projects", headers=owner, json={"label": "Sample", "folder": "sample"})).json()
        yield client, owner, project, folder, data


def test_pairing_access_and_general_transfer(setup):
    client, owner, project, _, _ = setup
    require(client.get("/api/projects"), 401)
    require(client.get("/api/health"))
    require(client.post("/api/login", json={"password": "wrong"}), 401)
    browser = pair(client, owner, "browser")
    peer = pair(client, owner, "peer")
    bh, ph = auth(browser["token"]), auth(peer["token"])
    assert require(client.get("/api/projects", headers=ph)).json() == [{"id": project["id"], "label": "Sample"}]
    require(client.get("/api/shares", headers=ph), 403)
    require(client.post("/api/projects", headers=bh, json={"label": "x", "folder": "sample"}), 403)
    route = "/api/shares"
    require(client.put(route, params={"name": "../sample"}, headers=bh, content=CONTENT), 400)
    require(client.put(route, params={"name": ".env.local"}, headers=bh, content=CONTENT), 400)
    require(client.put(route, params={"name": "sample.txt"}, headers={
        **bh, "X-Content-SHA256": sha(b"wrong"),
    }, content=CONTENT), 409)
    saved = require(client.put(route, params={"name": "résumé.txt"}, headers=bh, content=CONTENT)).json()
    transferred = require(client.get(route + "/" + saved["id"], headers=owner))
    assert transferred.content == CONTENT
    assert transferred.headers["x-content-sha256"] == saved["sha"] == sha(CONTENT)
    assert "attachment" in transferred.headers["content-disposition"]
    assert transferred.headers["cache-control"] == "no-store"
    require(client.delete("/api/devices/" + browser["device"], headers=owner))
    require(client.get(route, headers=bh), 401)


def test_mapping_storage_reopens(setup):
    client, owner, project, folder, data = setup
    paired = pair(client, owner, "browser")
    browser = auth(paired["token"])
    endpoint = "/api/browser/maps/" + project["id"]
    mapping = require(client.post(endpoint, headers=browser, json={"label": "sample-windows"})).json()
    with TestClient(create_app(data, folder.parent, PASSWORD)) as reopened:
        assert require(reopened.get(endpoint, headers=browser)).json() == mapping
        assert require(reopened.get("/api/projects", headers=owner)).json()[0]["folder"] == "sample"
    second = auth(pair(client, owner, "browser")["token"])
    assert require(client.get(endpoint, headers=second)).json() is None
    require(client.get("/api/browser/snapshots/" + mapping["id"], params={"path": "hello.txt"}, headers=second), 404)


def test_verified_writes_and_rollback_retention(setup):
    client, owner, project, folder, _ = setup
    base = "/api/projects/" + project["id"]
    location = base + "/file"
    file = folder / "hello.txt"
    file.chmod(0o640)
    require(upload(client, location, owner, "hello.txt", ORIGINAL, wanted=sha(b"fake")), 409)
    require(upload(client, location, owner, "hello.txt", ORIGINAL, sha(b"stale")), 409)
    assert file.read_bytes() == CONTENT
    require(upload(client, location, owner, "hello.txt", ORIGINAL, sha(CONTENT)))
    assert file.stat().st_mode & 0o777 == 0o640
    require(upload(client, location, owner, "hello.txt", b"next", sha(ORIGINAL)))
    versions = require(download(client, base + "/versions", owner, "hello.txt")).json()
    assert [entry["sha"] for entry in versions] == [sha(ORIGINAL), sha(CONTENT)]
    prior = require(download(client, base + "/versions/" + versions[0]["id"], owner, "hello.txt"))
    require(upload(client, location, owner, "hello.txt", prior.content, sha(b"next"), versions[0]["sha"]))
    assert file.read_bytes() == ORIGINAL
    assert [entry["sha"] for entry in require(download(client, base + "/versions", owner, "hello.txt")).json()] == [
        sha(b"next"), sha(ORIGINAL),
    ]
    require(upload(client, location, owner, "new/deep.txt", CONTENT))
    assert (folder / "new/deep.txt").read_bytes() == CONTENT
    assert list(folder.rglob(".sync-manager-part-*")) == []


def test_path_symlink_hardlink_illegal_names_and_case(setup):
    client, owner, project, folder, _ = setup
    base = "/api/projects/" + project["id"]
    outside = folder.parent.parent / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_bytes(ORIGINAL)
    (folder / "escape").symlink_to(outside, target_is_directory=True)
    (folder / "link.txt").symlink_to(secret)
    os.link(secret, folder / "hardlink.txt")
    (folder / "Docs").mkdir()
    (folder / ".env").write_text("sample=not-a-secret")
    (folder / "CON.txt").write_bytes(b"unsafe")
    (folder / "model.safetensors").write_bytes(b"sample model placeholder")
    (folder / "oversized.dat").touch()
    with (folder / "oversized.dat").open("rb+") as stream:
        stream.truncate(64 * 1024 * 1024 + 1)
    result = require(client.get(base + "/manifest", headers=owner)).json()
    assert list(result["files"]) == ["hello.txt"]
    assert set(result["blocked"]) == {"escape", "link.txt", "hardlink.txt", ".env", "model.safetensors", "oversized.dat"}
    for path in ("../secret.txt", "hello.txt/../secret.txt", "A:/test", "CON.txt", ".env", "model.safetensors"):
        require(download(client, base + "/file", owner, path), 400)
    for path in ("escape/secret.txt", "link.txt", "hardlink.txt", "DOCS/mismatch.txt"):
        require(upload(client, base + "/file", owner, path, CONTENT), 409)
    require(upload(client, base + "/file", owner, "HELLO.txt", ORIGINAL), 409)
    assert secret.read_bytes() == ORIGINAL
    require(client.post("/api/projects", headers=owner, json={"label": "Nested", "folder": "sample/Docs"}), 409)


def test_jobs_conflict_baseline_partial_and_rescan(setup):
    client, owner, project, folder, _ = setup
    bh = auth(pair(client, owner, "browser")["token"])
    mapping = require(client.post("/api/browser/maps/" + project["id"], headers=bh, json={"label": "samples"})).json()
    folder.joinpath("two.txt").write_bytes(CONTENT)
    base = "/api/projects/" + project["id"]
    left = require(client.get(base + "/manifest", headers=bh)).json()
    right = {"files": {"hello.txt": {"sha": sha(ORIGINAL), "size": len(ORIGINAL)}}, "folders": [], "blocked": []}
    payload = {"project": project["id"], "target_kind": "browser", "target_project": mapping["id"],
               "left": left, "right": right, "selection": ["hello.txt", "two.txt"], "mode": "both"}
    preview = require(client.post("/api/jobs/preview", headers=bh, json=payload)).json()
    other_preview = require(client.post("/api/jobs/preview", headers=bh, json=payload)).json()
    assert [row["status"] for row in preview["rows"]] == ["conflict", "push"]
    route = "/api/jobs/" + preview["id"]
    require(client.post(route + "/start", headers=bh, json={"resolutions": {}}), 400)
    start = require(client.post(route + "/start", headers=bh, json={"resolutions": {"hello.txt": "pull"}})).json()
    assert [row["action"] for row in start["actions"]] == ["pull", "push"]
    require(client.post("/api/jobs/preview", headers=bh, json=payload), 409)
    require(client.post("/api/jobs/" + other_preview["id"] + "/start", headers=bh, json={"resolutions": {}}), 409)
    require(client.post(route + "/rows/0", headers=bh, json={"sha": sha(b"wrong")}), 409)
    require(upload(client, base + "/file", bh, "hello.txt", ORIGINAL, sha(CONTENT)))
    require(client.post(route + "/rows/0", headers=bh, json={"sha": sha(ORIGINAL)}))
    require(client.post(route + "/rows/1", headers=bh, json={"error": "Connection was interrupted"}))
    assert require(client.post(route + "/finish", headers=bh, json={})).json()["state"] == "partial"
    rows = require(client.get(route, headers=bh)).json()["rows"]
    assert [row["result"] for row in rows] == ["verified", "failed"]
    require(client.get(route, headers=owner), 404)
    del right["files"]["hello.txt"]
    payload["left"] = require(client.get(base + "/manifest", headers=bh)).json()
    again = require(client.post("/api/jobs/preview", headers=bh, json=payload)).json()
    assert [row["status"] for row in again["rows"]] == ["conflict", "push"]
    assert again["rows"][0]["choices"] == ["push"]
    assert (folder / "hello.txt").read_bytes() == ORIGINAL


def test_interrupted_job_recovers_from_verified_equal_scan(setup, monkeypatch):
    from sync_manager import jobs

    clock = 2_000_000_000
    monkeypatch.setattr(jobs, "now", lambda: clock)
    client, owner, project, folder, _ = setup
    bh = auth(pair(client, owner, "browser")["token"])
    mapping = require(client.post("/api/browser/maps/" + project["id"], headers=bh, json={"label": "samples"})).json()
    base = "/api/projects/" + project["id"]
    left = require(client.get(base + "/manifest", headers=bh)).json()
    payload = {"project": project["id"], "target_kind": "browser", "target_project": mapping["id"],
               "left": left, "right": {"files": {}, "folders": [], "blocked": []},
               "selection": ["hello.txt"], "mode": "both"}
    first = require(client.post("/api/jobs/preview", headers=bh, json=payload)).json()["id"]
    require(client.post("/api/jobs/" + first + "/start", headers=bh, json={"resolutions": {}}))
    clock += jobs.LEASE + 1
    payload["right"] = left
    retry = require(client.post("/api/jobs/preview", headers=bh, json=payload)).json()
    assert retry["rows"][0]["status"] == "equal"
    history = require(client.get("/api/jobs/" + first, headers=bh)).json()
    assert history["state"] == "interrupted"
    assert history["rows"][0]["result"] == "ready"
    assert (folder / "hello.txt").read_bytes() == CONTENT


def test_chunked_request_limit(setup, monkeypatch):
    from sync_manager import app

    monkeypatch.setattr(app, "MAX_BYTES", 4)
    client, owner, _, _, _ = setup
    data = (chunk for chunk in [b"abc", b"def"])
    require(client.put("/api/shares", params={"name": "small.txt"}, headers=owner, content=data), 413)
