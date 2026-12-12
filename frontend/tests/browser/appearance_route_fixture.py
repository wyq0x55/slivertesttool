"""Disposable Flask UI fixture: fresh local PostgreSQL, synthetic projects, no worker.

Run with the project's Python. Pass a private, newly created directory in argv[1].
Its ready.json is the calling test's local rendezvous, never a server response.
The fixture exits (and closes its private DB) when stop is created in that directory.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


def seed(root):
    from app.extensions import db
    from app.models import (LMUser, ProjectModel, Task, TestItemRow, TestRunRecord,
                            UtAttempt, UtBatch, UtJob, UtTarget)
    from app.services.lanmatrix import books_service, projects_service

    admin = LMUser.query.filter_by(username=os.environ["LM_ADMIN_USER"]).one()
    ids = {}
    for kind in projects_service.PROJECT_TYPES:
        project = projects_service.create_project(
            admin, code=kind.replace("_", "-"), name="QA " + kind, project_type=kind)
        ids[kind] = project.id
        if kind == "unit_test":
            batch = UtBatch(project_id=project.id, status="done", label="QA batch")
            target = UtTarget(project_id=project.id, row_no=1, source_name="sample.c",
                              function="sample_signal", source_rel="src/sample.c", unit_rel="sample")
            pending = UtTarget(project_id=project.id, row_no=2, source_name="filter.c",
                               function="apply_filter", source_rel="src/filter.c", unit_rel="filter")
            unrun = UtTarget(project_id=project.id, row_no=3, source_name="sample.c",
                             function="reset_signal", source_rel="src/sample.c", unit_rel="sample")
            running = UtBatch(project_id=project.id, label="QA generation")
            db.session.add_all([batch, target, pending, unrun, running])
            db.session.flush()
            job = UtJob(project_id=project.id, batch_id=batch.id, target_id=target.id,
                        state=UtJob.AWAITING_REVIEW, last_verdict="PASS", gate_code="MACHINE_PASS")
            active = UtJob(project_id=project.id, batch_id=running.id, target_id=pending.id,
                           state=UtJob.GENERATING)
            db.session.add_all([job, active])
            db.session.flush()
            sample = root / "sample.csv"
            sample.write_bytes(b"mod,sample.c/sample_signal,Signal,1,1\r\n"
                               b"#COMMENT,sample.c/signal,sample.c/sample_signal@@\r\n"
                               b";$L$,Low input\r\n,0,0\r\n;$L$,High input\r\n,1,1\r\n")
            attempt = UtAttempt(job_id=job.id, seq=1, origin=UtAttempt.ORIGIN_GENERATOR,
                                csv_path=str(sample), csv_sha256=hashlib.sha256(sample.read_bytes()).hexdigest(),
                                verdict="PASS", check={"issues": []})
            db.session.add(attempt)
            db.session.flush()
            job.current_attempt_id = attempt.id
            target.latest_job_id = job.id
            pending.latest_job_id = active.id
            db.session.commit()
            continue

        model_dir = root / "model" / str(project.id)
        model_dir.mkdir(parents=True)
        (model_dir / "sample.sbs").write_text("// QA signal\ninput_var(real, QA_in)\n", encoding="utf-8")
        model = ProjectModel(project_id=project.id, name="QA Model", version="v1.0",
                             kind="bundle", bundle_dir=str(model_dir),
                             sil_path=str(model_dir / "sample.sil"), is_current=True)

        db.session.add(model)
        db.session.flush()
        book_id = None
        if kind == "silver_books":
            book_id = books_service.create_book(admin, project, name="QA book",
                                                source_filename="qa.xlsx", model_id=model.id).id
        for i, verdict in enumerate(("PASS", "FAIL", "Not Tested")):
            case = f"QA-{project.id}-{i}"
            row = TestItemRow(project_id=project.id, book_id=book_id, uuid=case, case_id=case,
                              title="QA signal", sheet="test", row_order=i, result=verdict,
                              priority=("P0", "P1", "P2")[i], workflow_status="Draft",
                              custom_values={"test_id": case, "steps": "[]"})
            db.session.add(row)
            if i > 1:
                continue
            work = root / "workspace" / f"task-{case}"
            log = work / "log" / case
            log.mkdir(parents=True)
            (log / "output.csv").write_text("time,QA_in,QA_out\n0,0,0\n0.001,1,0\n0.002,1,2\n",
                                            encoding="utf-8")
            (log / "jdgrslt.log").write_text("INFO:root:Step.1 is passed at 0.002s.\n",
                                             encoding="utf-8")

            db.session.add(Task(workspace=str(work), task_key=f"T{project.id:02}{i:04}", project_id=project.id,
                                task_name="QA task", file_name="qa.zip", test_id=case,
                                row_uuid=case, book_id=book_id, submitter="QA", submitter_id=admin.id,
                                sil_name=model.name, sil_version=model.version,
                                status=("passed", "failed")[i], progress=100, result=verdict))
            stamp = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=i)
            db.session.add(TestRunRecord(project_id=project.id, row_uuid=case, test_id=case,
                                         task_key=f"T{project.id:02}{i:04}", verdict=verdict,
                                         outcome=verdict.lower(), model_name=model.name,
                                         model_version=model.version, executor_id=admin.id,
                                         executor_name="QA", executed_at=stamp, executed_on=stamp.date()))
        db.session.commit()
    projects_service.backfill_sheet_fields()
    return ids


def run(root: Path) -> None:
    from werkzeug.serving import make_server

    def executable(name):
        return str(Path(os.environ["PG_BIN"]) / name) if os.environ.get("PG_BIN") else name

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    password = secrets.token_hex(24)
    pg = root / "pgdata"
    pwfile = root / "pg-password"
    pwfile.write_text(password, encoding="ascii")
    subprocess.run([executable("initdb"), "-D", str(pg), "-U", "qa", "--encoding=UTF8",
                    "--no-locale", "--auth=scram-sha-256", "--pwfile", str(pwfile)], check=True)
    pwfile.unlink()
    subprocess.run([executable("pg_ctl"), "-D", str(pg), "-l", str(root / "pg.log"),
                    "-o", f"-h 127.0.0.1 -p {port}", "-w", "start"], check=True)
    try:
        dsn = f"postgresql+psycopg2://qa:{password}@127.0.0.1:{port}/postgres"
        for key in ("INSTANCE", "UPLOAD", "REPORT", "WORKSPACE", "MODEL", "LOG", "POOL"):
            os.environ[key + "_DIR"] = str(root / key.lower())
        os.environ.update(DATABASE_URL=dsn, HUEY_DATABASE_URL=dsn, RUNNER_BACKEND="mock",
                          HUEY_IMMEDIATE="1", LM_ALLOW_REGISTRATION="1", LM_ADMIN_USER="qa_admin",
                          LM_ADMIN_PASSWORD=password, GLOBAL_LOGIN_REQUIRED="1",
                          SECRET_KEY=secrets.token_hex(32), COLLAB_SSE_AUTO="0")
        from app import create_app
        from app.bootstrap import bootstrap_app

        app = create_app()
        bootstrap_app(app)
        with app.app_context():
            projects = seed(root)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        server.timeout = .2
        info = {"origin": f"http://127.0.0.1:{server.server_port}", "projects": projects,
                "username": "qa_admin", "password": password}
        (root / "ready.tmp").write_text(json.dumps(info), encoding="utf-8")
        (root / "ready.tmp").replace(root / "ready.json")
        deadline = time.monotonic() + 3600
        try:
            while not (root / "stop").exists() and time.monotonic() < deadline:
                server.handle_request()
        finally:
            server.server_close()
            (root / "ready.json").unlink(missing_ok=True)
    finally:
        subprocess.run([executable("pg_ctl"), "-D", str(pg), "-m", "fast", "-w", "stop"],
                       check=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
