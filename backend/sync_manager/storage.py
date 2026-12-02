"""SQLite state and immutable snapshots."""
import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .policy import Problem

SCHEMA = """
CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS grants (
    token TEXT PRIMARY KEY, role TEXT NOT NULL, device TEXT NOT NULL, label TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY, role TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, label TEXT NOT NULL, folder TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS shares (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, sha TEXT NOT NULL, size INTEGER NOT NULL,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS browser_maps (
    id TEXT PRIMARY KEY, device TEXT NOT NULL, project TEXT NOT NULL, label TEXT NOT NULL,
    UNIQUE(device, project)
);
CREATE TABLE IF NOT EXISTS baseline (
    pair TEXT NOT NULL, path TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY(pair, path)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, pair TEXT NOT NULL, actor TEXT NOT NULL, project TEXT NOT NULL,
    target TEXT NOT NULL, state TEXT NOT NULL, updated INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_pair ON jobs(pair, state);
CREATE TABLE IF NOT EXISTS events (
    job TEXT REFERENCES jobs(id) ON DELETE CASCADE, seq INTEGER, data TEXT NOT NULL,
    state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', PRIMARY KEY(job, seq)
);
CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, path TEXT NOT NULL, sha TEXT NOT NULL,
    content BLOB NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS versions_path ON versions(scope, path);
"""


def uid():
    return secrets.token_hex(16)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def now():
    return int(time.time())


def as_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Store:
    def __init__(self, root: Path, retention: int):
        self.root, self.retention = root, retention
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.shares = root / "shares"
        self.shares.mkdir(mode=0o700, exist_ok=True)
        self.path = root / "state.sqlite3"
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO config VALUES ('device', ?)", (uid(),))
            self.device = db.execute("SELECT value FROM config WHERE key='device'").fetchone()[0]

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def setting(self, key):
        with self.connect() as db:
            row = db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def save_setting(self, key, value):
        with self.connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (key, value))

    def snapshot(self, scope, path, sha, content):
        if not self.retention:
            return
        with self.connect(write=True) as db:
            last = db.execute(
                "SELECT sha FROM versions WHERE scope=? AND path=? ORDER BY rowid DESC LIMIT 1",
                (scope, path),
            ).fetchone()
            if last and last["sha"] == sha:
                return
            db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?)", (uid(), scope, path, sha, content, now()))
            db.execute(
                """DELETE FROM versions WHERE scope=? AND path=? AND id NOT IN
                (SELECT id FROM versions WHERE scope=? AND path=? ORDER BY rowid DESC LIMIT ?)""",
                (scope, path, scope, path, self.retention),
            )

    def versions(self, scope, path):
        with self.connect() as db:
            rows = db.execute(
                "SELECT id,sha,created,length(content) AS size FROM versions WHERE scope=? AND path=? ORDER BY rowid DESC",
                (scope, path),
            ).fetchall()
        return [dict(row) for row in rows]

    def version(self, scope, path, version):
        with self.connect() as db:
            row = db.execute(
                "SELECT sha,content FROM versions WHERE scope=? AND path=? AND id=?", (scope, path, version),
            ).fetchone()
        if row is None:
            raise Problem(404, "Snapshot not found.")
        return row["sha"], row["content"]
