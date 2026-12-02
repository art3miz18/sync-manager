"""Persistent sync previews, row outcomes and verified common baselines."""
import json

from .engine import compare
from .policy import Problem
from .storage import as_json, now, uid

LEASE = 20 * 60


class Jobs:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def expire(db):
        db.execute("UPDATE jobs SET state='interrupted' WHERE state='running' AND updated < ?", (now() - LEASE,))
        db.execute("UPDATE jobs SET state='expired' WHERE state='preview' AND updated < ?", (now() - LEASE,))

    def preview(self, actor, project, target, left, right, selection, mode):
        pair = as_json([project, target])
        job = uid()
        with self.store.connect(write=True) as db:
            self.expire(db)
            db.execute(
                """DELETE FROM jobs WHERE state NOT IN ('running','preview') AND id IN
                (SELECT id FROM jobs WHERE actor=? ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET 99)""",
                (actor,),
            )
            if db.execute("SELECT 1 FROM jobs WHERE pair=? AND state='running'", (pair,)).fetchone():
                raise Problem(409, "A sync for these folders is already running.")
            active_previews = db.execute(
                "SELECT count(*) FROM jobs WHERE actor=? AND state='preview'", (actor,),
            ).fetchone()[0]
            if active_previews >= 20:
                raise Problem(429, "Too many active previews. Cancel a preview or wait for it to expire.")
            baseline = dict(db.execute("SELECT path,sha FROM baseline WHERE pair=?", (pair,)))
            rows = compare(left, right, baseline, selection, mode)
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)",
                       (job, pair, actor, project, target, "preview", now(), now()))
            db.executemany("INSERT INTO events (job,seq,data,state) VALUES (?,?,?,'pending')",
                           ((job, index, as_json(row)) for index, row in enumerate(rows)))
        return {"id": job, "rows": rows}

    @staticmethod
    def require(db, actor, job_id, state=None):
        job = db.execute("SELECT * FROM jobs WHERE id=? AND actor=?", (job_id, actor)).fetchone()
        if not job:
            raise Problem(404, "Sync job not found.")
        if state and job["state"] != state:
            raise Problem(409, f"Sync job is {job['state']}.")
        return job

    def start(self, actor, job_id, resolutions):
        with self.store.connect(write=True) as db:
            self.expire(db)
            job = self.require(db, actor, job_id, "preview")
            if db.execute("SELECT 1 FROM jobs WHERE project=? AND state='running'",
                          (job["project"],)).fetchone():
                raise Problem(409, "Another sync is running for this project.")
            actions = []
            rows = db.execute("SELECT seq,data FROM events WHERE job=? ORDER BY seq", (job_id,)).fetchall()
            for row in rows:
                seq, data = row["seq"], json.loads(row["data"])
                action = data["status"]
                if action == "conflict":
                    action = resolutions.get(data["path"])
                    if action not in (*data["choices"], "skip"):
                        raise Problem(400, "Choose a direction or Skip for every conflict.")
                if action in ("push", "pull", "equal"):
                    actions.append({**data, "seq": seq, "action": action})
                    db.execute("UPDATE events SET state=?, detail=? WHERE job=? AND seq=?",
                               ("ready", action, job_id, seq))
                else:
                    db.execute("UPDATE events SET state='skipped',detail=? WHERE job=? AND seq=?",
                               (data["note"], job_id, seq))
            db.execute("UPDATE jobs SET state='expired' WHERE pair=? AND state='preview' AND id!=?",
                       (job["pair"], job_id))
            db.execute("UPDATE jobs SET state='running',updated=? WHERE id=?", (now(), job_id))
        return actions

    def record(self, actor, job_id, seq, verified, error):
        with self.store.connect(write=True) as db:
            self.expire(db)
            job = self.require(db, actor, job_id, "running")
            row = db.execute("SELECT * FROM events WHERE job=? AND seq=?", (job_id, seq)).fetchone()
            if not row or row["state"] != "ready":
                raise Problem(409, "Sync row is no longer pending.")
            data = json.loads(row["data"])
            if error:
                state, detail = "failed", error
            else:
                expected = data["peer"] if row["detail"] == "pull" else data["local"]
                if expected is None or expected != verified:
                    raise Problem(409, "Verified hash does not match the preview.")
                db.execute("INSERT OR REPLACE INTO baseline VALUES (?,?,?)", (job["pair"], data["path"], verified))
                state, detail = "verified", row["detail"]
            db.execute("UPDATE events SET state=?,detail=? WHERE job=? AND seq=?", (state, detail, job_id, seq))
            db.execute("UPDATE jobs SET updated=? WHERE id=?", (now(), job_id))

    def finish(self, actor, job_id, cancel):
        with self.store.connect(write=True) as db:
            job = self.require(db, actor, job_id)
            if cancel and job["state"] == "preview":
                state = "cancelled"
            elif job["state"] == "running":
                errors = db.execute(
                    "SELECT 1 FROM events WHERE job=? AND state IN ('failed','ready') LIMIT 1", (job_id,),
                ).fetchone()
                state = "interrupted" if cancel else ("partial" if errors else "completed")
            else:
                return job["state"]
            db.execute("UPDATE jobs SET state=?,updated=? WHERE id=?", (state, now(), job_id))
        return state

    def history(self, actor, job_id=None):
        with self.store.connect(write=True) as db:
            self.expire(db)
            if job_id:
                job = dict(self.require(db, actor, job_id))
                rows = db.execute("SELECT * FROM events WHERE job=? ORDER BY seq", (job_id,)).fetchall()
                job["rows"] = [{**json.loads(row["data"]), "result": row["state"], "detail": row["detail"]} for row in rows]
                return job
            rows = db.execute(
                """SELECT jobs.id, jobs.state, jobs.created, projects.label AS project, jobs.target
                FROM jobs LEFT JOIN projects ON jobs.project=projects.id WHERE actor=?
                ORDER BY jobs.created DESC, jobs.rowid DESC LIMIT 100""", (actor,),
            )
            return [dict(row) for row in rows]
