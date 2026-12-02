"""Single-origin SPA, local workspace API and opt-in paired Docker peer."""
import asyncio
import json
import logging
import os
import re
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import schemas as model
from .files import ProjectFiles, assert_hash, sha, sync_directory
from .jobs import Jobs
from .policy import IGNORE, MAX_BYTES, MAX_ENTRIES, MAX_FILES, Problem, digest_header, fold, ignored, parts, project_parts
from .storage import Store, as_json, now, token_hash, uid

PEER_ROUTE = re.compile(
    r"projects(?:/[a-f0-9]{32}/(?:manifest|file|versions(?:/[a-f0-9]{32})?))?"
)
MAX_JSON = 48 * 1024 * 1024
CREDENTIAL_LIFETIMES = {"owner": 12 * 3600, "browser": 30 * 86400, "peer": 365 * 86400}



class LimitBody:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT"):
            await self.app(scope, receive, send)
            return
        limit = MAX_JSON if scope["method"] == "POST" else MAX_BYTES
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await JSONResponse({"detail": "Request exceeds the size limit."}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, "Request exceeds the size limit.")
            return message

        await self.app(scope, bounded_receive, send)

def row_or_404(row, message):
    if row is None:
        raise Problem(404, message)
    return row


def response_file(content, name):
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        "X-Content-SHA256": sha(content),
    })


async def bounded_body(request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise Problem(413, "File exceeds the 64 MiB transfer limit.")
        data.extend(chunk)
    return bytes(data)


def create_app(state=None, root=None, password=None, static=None):
    password = os.getenv("SYNC_PASSWORD", "") if password is None else password
    if len(password) < 24 or len(password) > 300:
        raise RuntimeError("Set SYNC_PASSWORD to a random secret of 24 to 300 characters.")
    state = Path(state or os.getenv("SYNC_STATE", "./state")).absolute()
    root = Path(root or os.getenv("SYNC_PROJECT_ROOT", "./projects")).absolute()
    if not root.is_dir():
        raise RuntimeError("The configured project root must be an existing directory.")
    real_state, real_root = state.resolve(), root.resolve()
    if real_state.is_relative_to(real_root) or real_root.is_relative_to(real_state):
        raise RuntimeError("Project root and internal state must be separate directory trees.")
    state = real_state
    retention = int(os.getenv("SYNC_RETENTION", "5"))
    if not 1 <= retention <= 50:
        raise RuntimeError("SYNC_RETENTION must be between 1 and 50.")
    peer_url = os.getenv("SYNC_PEER_URL", "").rstrip("/")
    if peer_url:
        peer_location = urlsplit(peer_url)
        allowed_schemes = {"https", "http"} if os.getenv("SYNC_ALLOW_HTTP_PEER") == "1" else {"https"}
        if (peer_location.scheme not in allowed_schemes or not peer_location.hostname
                or peer_location.path or peer_location.username or peer_location.password
                or peer_location.query or peer_location.fragment):
            raise RuntimeError("SYNC_PEER_URL must be a single trusted HTTPS origin.")
    store = Store(state, retention)
    workspace = ProjectFiles(root, store)
    jobs = Jobs(store)
    app = FastAPI(title="sync-manager", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LimitBody)

    @app.middleware("http")
    async def headers(request, call_next):
        if request.url.path.startswith("/api/"):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
        else:
            response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "img-src 'self' data:; style-src 'self'; connect-src 'self'"
        )
        return response

    @app.exception_handler(Problem)
    async def problem(_request, exc):
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    @app.exception_handler(OSError)
    async def io_error(_request, exc):
        logging.getLogger(__name__).warning("Storage operation failed: %s", type(exc).__name__)
        return JSONResponse({"detail": "Storage operation failed. Check local permissions and available space."},
                            status_code=409)

    def role(*allowed):
        def check(request: Request):
            header = request.headers.get("Authorization", "")
            if not header.startswith("Bearer ") or len(header) > 200:
                raise Problem(401, "Sign in or pair this device.")
            with store.connect() as db:
                grant = db.execute("SELECT * FROM grants WHERE token=? AND expires>?",
                                   (token_hash(header[7:]), now())).fetchone()
            if grant is None:
                raise Problem(401, "Session expired or was revoked.")
            if grant["role"] not in allowed:
                raise Problem(403, "This device does not have access to that operation.")
            return dict(grant)
        return check

    owner = Depends(role("owner"))
    human = Depends(role("owner", "browser"))
    browser = Depends(role("browser"))
    project_access = Depends(role("owner", "browser", "peer"))

    def grant(db, kind, device, label):
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO grants VALUES (?,?,?,?,?)",
                   (token_hash(token), kind, device, label, now() + CREDENTIAL_LIFETIMES[kind]))
        return {"token": token, "role": kind, "device": device, "label": label, "node": store.device}

    def project_row(project):
        with store.connect() as db:
            row = db.execute("SELECT * FROM projects WHERE id=?", (project,)).fetchone()
        return row_or_404(row, "Project mapping not found.")

    def map_row(device, mapping):
        with store.connect() as db:
            row = db.execute("SELECT * FROM browser_maps WHERE device=? AND id=?", (device, mapping)).fetchone()
        return row_or_404(row, "Browser folder mapping not found.")

    def pair_key(user, project, kind, target):
        project_row(project)
        if kind == "browser" and user["role"] == "browser":
            with store.connect() as db:
                row = db.execute("SELECT * FROM browser_maps WHERE id=? AND device=? AND project=?",
                                 (target, user["device"], project)).fetchone()
            row_or_404(row, "Choose a browser folder mapping for this project.")
            return f"browser/{user['device']}/{target}"
        if kind == "peer" and user["role"] == "owner":
            peer = peer_config()
            return f"peer/{peer['node']}/{target}"
        raise Problem(403, "Target is not available to this device.")

    def peer_config():
        saved = store.setting("peer")
        if not saved or json.loads(saved)["url"] != peer_url:
            raise Problem(409, "Pair the configured Docker peer first.")
        return json.loads(saved)

    async def peer_request(method, route, *, data=None, raw=None, headers=None, params=None):
        if not peer_url:
            raise Problem(409, "Set SYNC_PEER_URL on this server to enable Docker pairing.")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=5), trust_env=False) as client:
                async with client.stream(method, f"{peer_url}/api/{route}", json=data, content=raw,
                                         headers=headers, params=params) as upstream:
                    if not 200 <= upstream.status_code < 300:
                        detail = "Docker peer rejected the request."
                        received = bytearray()
                        async for chunk in upstream.aiter_bytes():
                            if len(received) + len(chunk) > 2048:
                                break
                            received.extend(chunk)
                        try:
                            candidate = json.loads(received).get("detail")
                            if isinstance(candidate, str):
                                detail = candidate[:300]
                        except (ValueError, AttributeError):
                            pass
                        raise Problem(upstream.status_code if upstream.status_code in (400, 401, 403, 404, 409, 413) else 502, detail)
                    content = bytearray()
                    async for chunk in upstream.aiter_bytes():
                        if len(content) + len(chunk) > MAX_BYTES:
                            raise Problem(413, "Docker peer response exceeds the transfer limit.")
                        content.extend(chunk)
                    return bytes(content), upstream.headers
        except httpx.HTTPError as exc:
            raise Problem(502, "Docker peer is unreachable. Check LAN access, VPN routing, firewall and TLS.") from exc

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/me")
    def me(user=human):
        peer = store.setting("peer") if user["role"] == "owner" else None
        linked = json.loads(peer) if peer else {}
        return {"role": user["role"], "device": user["device"], "label": user["label"],
                "node": store.device, "peerConfigured": bool(peer_url and user["role"] == "owner"),
                "peerLabel": linked.get("label") if linked.get("url") == peer_url else None,
                "ignore": IGNORE, "maxBytes": MAX_BYTES, "maxFiles": MAX_FILES, "maxEntries": MAX_ENTRIES,
                "retention": retention}

    @app.post("/api/login")
    async def login(body: model.Login):
        if not secrets.compare_digest(body.password.encode(), password.encode()):
            await asyncio.sleep(0.2)
            raise Problem(401, "Incorrect owner password.")
        with store.connect(write=True) as db:
            db.execute("DELETE FROM grants WHERE expires<=?", (now(),))
            return grant(db, "owner", store.device, "Owner")

    @app.post("/api/logout")
    def logout(user=human):
        with store.connect(write=True) as db:
            db.execute("DELETE FROM grants WHERE token=?", (user["token"],))
        return {"ok": True}

    @app.post("/api/invites")
    def invite(body: model.Invite, _user=owner):
        code = secrets.token_urlsafe(24)
        with store.connect(write=True) as db:
            db.execute("DELETE FROM invites WHERE expires<=?", (now(),))
            db.execute("INSERT INTO invites VALUES (?,?,?)", (token_hash(code), body.role, now() + 600))
        return {"code": code, "expires": now() + 600}

    @app.post("/api/pair")
    def pair(body: model.Pair):
        with store.connect(write=True) as db:
            key = token_hash(body.code)
            row = db.execute("SELECT role FROM invites WHERE token=? AND expires>? AND role=?", (key, now(), body.role)).fetchone()
            if row is None:
                raise Problem(401, "Pairing code is invalid, expired, or already used.")
            db.execute("DELETE FROM invites WHERE token=?", (key,))
            return grant(db, row["role"], uid(), body.label)

    @app.get("/api/devices")
    def devices(_user=owner):
        with store.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT device, role, label, expires FROM grants WHERE role != 'owner' AND expires>? ORDER BY label",
                (now(),),
            )]

    @app.delete("/api/devices/{device}")
    def revoke(device: model.ID, _user=owner):
        with store.connect(write=True) as db:
            db.execute("DELETE FROM grants WHERE device=? AND role!='owner'", (device,))
        return {"ok": True}

    @app.post("/api/peer/pair")
    async def link_peer(body: model.PeerLink, _user=owner):
        raw, _ = await peer_request("POST", "pair", data={**body.model_dump(), "role": "peer"})
        try:
            linked = json.loads(raw)
            if (linked["role"] != "peer" or not re.fullmatch(r"[0-9a-f]{32}", linked["node"])
                    or linked["node"] == store.device):
                raise ValueError
            record = {"node": linked["node"], "token": linked["token"], "url": peer_url, "label": body.label}
        except (ValueError, KeyError, TypeError) as exc:
            raise Problem(409, "Pair with a Docker peer code from a different server.") from exc
        store.save_setting("peer", as_json(record))
        return {"label": body.label}

    @app.api_route("/api/peer/{route:path}", methods=["GET", "PUT"])
    async def proxy(route: str, request: Request, _user=owner):
        if not PEER_ROUTE.fullmatch(route) or (request.method == "PUT" and not route.endswith("/file")):
            raise Problem(404, "Unknown Docker peer operation.")
        linked = peer_config()
        headers = {"Authorization": f"Bearer {linked['token']}"}
        for key in ("x-expected-sha256", "x-content-sha256"):
            if key in request.headers:
                headers[key] = request.headers[key]
        raw = await bounded_body(request) if request.method == "PUT" else None
        content, upstream = await peer_request(request.method, route, raw=raw, headers=headers,
                                               params=list(request.query_params.multi_items()))
        response_headers = {key: upstream[key] for key in ("content-type", "content-disposition", "x-content-sha256")
                            if key in upstream}
        return Response(content, headers=response_headers)

    @app.get("/api/projects")
    def projects(user=project_access):
        columns = "id,label,folder" if user["role"] == "owner" else "id,label"
        with store.connect() as db:
            return [dict(row) for row in db.execute(f"SELECT {columns} FROM projects ORDER BY label")]

    @app.post("/api/projects")
    def add_project(body: model.Project, _user=owner):
        names = project_parts(body.folder)
        with workspace.directory(names, portable=True):
            pass
        key = uid()
        with store.connect(write=True) as db:
            for row in db.execute("SELECT folder FROM projects"):
                a, b = fold(row["folder"]), fold(body.folder)
                if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                    raise Problem(409, "Project folder overlaps an existing mapping.")
            db.execute("INSERT INTO projects VALUES (?,?,?)", (key, body.label, body.folder))
        return {"id": key, "label": body.label, "folder": body.folder}

    @app.get("/api/projects/{project}/manifest")
    def manifest(project: model.ID, _user=project_access):
        return workspace.manifest(project_row(project)["folder"])

    @app.get("/api/projects/{project}/file")
    def read_project(project: model.ID, path: model.Relative, _user=project_access):
        return response_file(workspace.read(project_row(project)["folder"], path), parts(path)[-1])

    @app.put("/api/projects/{project}/file")
    async def write_project(project: model.ID, path: model.Relative, request: Request, _user=project_access):
        folder = project_row(project)["folder"]
        expected = digest_header(request.headers.get("x-expected-sha256"), missing=True)
        wanted = digest_header(request.headers.get("x-content-sha256"))
        content = await bounded_body(request)
        return await run_in_threadpool(workspace.write, project, folder, path, content, expected, wanted)

    @app.get("/api/projects/{project}/versions")
    def project_versions(project: model.ID, path: model.Relative, _user=project_access):
        project_row(project)
        project_parts(path)
        return store.versions(project, path)

    @app.get("/api/projects/{project}/versions/{version}")
    def read_project_version(project: model.ID, version: model.ID, path: model.Relative, _user=project_access):
        project_row(project)
        project_parts(path)
        expected, content = store.version(project, path, version)
        assert_hash(content, expected)
        return response_file(content, parts(path)[-1])

    @app.get("/api/browser/maps/{project}")
    def get_map(project: model.ID, user=browser):
        with store.connect() as db:
            row = db.execute("SELECT id,label FROM browser_maps WHERE project=? AND device=?",
                             (project, user["device"])).fetchone()
        return dict(row) if row else None

    @app.post("/api/browser/maps/{project}")
    def set_map(project: model.ID, body: model.BrowserMap, user=browser):
        project_row(project)
        with store.connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO browser_maps VALUES (?,?,?,?)",
                       (uid(), user["device"], project, body.label))
            row = db.execute("SELECT id,label FROM browser_maps WHERE device=? AND project=?",
                             (user["device"], project)).fetchone()
        return dict(row)

    @app.put("/api/browser/snapshots/{mapping}")
    async def browser_snapshot(mapping: model.ID, path: model.Relative, request: Request, user=browser):
        map_row(user["device"], mapping)
        project_parts(path)
        expected = digest_header(request.headers.get("x-content-sha256"))
        content = await bounded_body(request)
        assert_hash(content, expected)
        await run_in_threadpool(store.snapshot, mapping, path, expected, content)
        return {"sha": expected}

    @app.get("/api/browser/snapshots/{mapping}")
    def browser_versions(mapping: model.ID, path: model.Relative, user=browser):
        map_row(user["device"], mapping)
        project_parts(path)
        return store.versions(mapping, path)

    @app.get("/api/browser/snapshots/{mapping}/{version}")
    def read_browser_version(mapping: model.ID, version: model.ID, path: model.Relative, user=browser):
        map_row(user["device"], mapping)
        project_parts(path)
        expected, content = store.version(mapping, path, version)
        assert_hash(content, expected)
        return response_file(content, parts(path)[-1])

    @app.get("/api/shares")
    def list_shares(_user=human):
        with store.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM shares ORDER BY created DESC,rowid DESC LIMIT 200")]

    @app.put("/api/shares")
    async def upload(name: model.Relative, request: Request, _user=human):
        if len(parts(name)) != 1:
            raise Problem(400, "Enter a single portable filename.")
        if ignored(name):
            raise Problem(400, "Filename is excluded by the transfer policy.")
        content = await bounded_body(request)
        checksum = await run_in_threadpool(sha, content)
        claimed = request.headers.get("x-content-sha256")
        if claimed is not None and checksum != digest_header(claimed):
            raise Problem(409, "Upload did not match its SHA-256 hash.")
        key, stamp = uid(), now()

        def save():
            stage = store.shares / f".stage-{key}"
            target = store.shares / key
            try:
                with stage.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(stage, target)
                directory = os.open(store.shares, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    sync_directory(directory)
                finally:
                    os.close(directory)
                with store.connect(write=True) as db:
                    db.execute("INSERT INTO shares VALUES (?,?,?,?,?)", (key, name, checksum, len(content), stamp))
            finally:
                stage.unlink(missing_ok=True)

        await run_in_threadpool(save)
        return {"id": key, "name": name, "sha": checksum, "size": len(content), "created": stamp}

    @app.get("/api/shares/{key}")
    def download(key: model.ID, _user=human):
        with store.connect() as db:
            row = row_or_404(db.execute("SELECT * FROM shares WHERE id=?", (key,)).fetchone(), "Upload not found.")
        with (store.shares / key).open("rb") as stream:
            content = stream.read(MAX_BYTES + 1)
        assert_hash(content, row["sha"])
        return response_file(content, row["name"])

    @app.post("/api/jobs/preview")
    def preview(body: model.Preview, user=human):
        target = pair_key(user, body.project, body.target_kind, body.target_project)
        return jobs.preview(user["device"], body.project, target, body.left.model_dump(), body.right.model_dump(),
                            body.selection, body.mode)

    @app.post("/api/jobs/{job}/start")
    def start(job: model.ID, body: model.Start, user=human):
        return {"actions": jobs.start(user["device"], job, body.resolutions)}

    @app.post("/api/jobs/{job}/rows/{seq}")
    def record(job: model.ID, seq: int, body: model.Status, user=human):
        jobs.record(user["device"], job, seq, body.sha, body.error)
        return {"ok": True}

    @app.post("/api/jobs/{job}/finish")
    def finish(job: model.ID, cancel: bool = False, user=human):
        return {"state": jobs.finish(user["device"], job, cancel)}

    @app.get("/api/jobs")
    def history(user=human):
        return jobs.history(user["device"])

    @app.get("/api/jobs/{job}")
    def job_info(job: model.ID, user=human):
        return jobs.history(user["device"], job)

    static = Path(static or os.getenv("SYNC_STATIC", "./frontend/dist"))
    if (static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static, html=True), name="web")
    return app
