"""Selected current candidates, not a new approval or a re-encoded export."""
from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest
from test_ut_pipeline import BAD, GOOD, _configure, _enqueue, _job, env  # noqa: F401

from app.extensions import db
from app.models import LMUser, UtAttempt, UtJob
from app.services.lanmatrix import projects_service
from app.services.lanmatrix.errors import ServiceError
from app.services.ut_pipeline import testcsv_export


def _download(env, ids, *, base=None, client=None):
    return (client or env.client).post((base or env.base) + "/testcsv/export",
                                       json={"job_ids": ids}, headers=env.headers)


def test_download_matches_individual_current_versions_and_source_tree(env, monkeypatch):
    original = env.bridge.index

    def index(*args):
        rows = original(*args)
        rows[0]["source_rel"] = r"製品\core\a.c"
        rows[1]["source_rel"] = "other/a.c"
        return rows

    monkeypatch.setattr(env.bridge, "index", index)
    targets = _configure(env)
    jobs = _enqueue(env, targets["f"], targets["g"])
    # These are drafts: selected export must not require or imply approval.
    details = [_job(env, jid) for jid in jobs]
    assert all(job["state"] != "approved" for job in details)
    response = _download(env, jobs)
    assert response.status_code == 200 and response.mimetype == "application/zip"
    assert response.headers["Content-Disposition"] == f'attachment; filename="testcsv-P{env.pid}.zip"'
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert sorted(archive.namelist()) == ["other/a.c/g/testcsv/g.csv", "製品/core/a.c/f/testcsv/f.csv"]
        for job in details:
            t = job["target"]
            prefix = t["source_rel"].replace("\\", "/") + "/" + t["function"] + "/testcsv/"
            individual = env.client.get(env.base + f"/jobs/{job['id']}/attempts/{job['current_attempt_id']}/csv")
            assert individual.status_code == 200
            assert archive.read(prefix + t["function"] + ".csv") == individual.data


def test_exports_current_human_revision_not_first_generator_version(env):
    targets = _configure(env)
    env.bridge.generated = BAD
    [job_id] = _enqueue(env, targets["f"])
    first = _job(env, job_id)["current_attempt_id"]
    status, body = env.call("post", f"/jobs/{job_id}/revision", json={"csv": GOOD.decode("cp932")})
    assert status == 202, body
    current = _job(env, job_id)["current_attempt_id"]
    assert first != current

    def single(aid):
        return env.client.get(env.base + f"/jobs/{job_id}/attempts/{aid}/csv").data

    original, revised = single(first), single(current)
    assert original != revised
    with zipfile.ZipFile(io.BytesIO(_download(env, [job_id]).data)) as archive:
        assert archive.read("src/a.c/f/testcsv/f.csv") == revised


def test_colliding_jobs_keep_distinct_exact_current_bytes(env, app_ctx):
    targets = _configure(env)
    [first] = _enqueue(env, targets["f"])
    [second] = _enqueue(env, targets["f"])
    original, actual = _job(env, first)["current_attempt_id"], _job(env, second)["current_attempt_id"]
    with app_ctx.app_context():
        first_bytes = b"\xef\xbb\xbf001,1E3\r\n"
        second_bytes = "項目,000123\r\n".encode("cp932")
        for aid, data in ((original, first_bytes), (actual, second_bytes)):
            attempt = db.session.get(UtAttempt, aid)
            Path(attempt.csv_path).write_bytes(data)
            attempt.csv_sha256 = hashlib.sha256(data).hexdigest()
        db.session.commit()
    prefix = "src/a.c/f/testcsv/f--job-"
    expected = {f"{prefix}{first}-attempt-{original}.csv": first_bytes,
                f"{prefix}{second}-attempt-{actual}.csv": second_bytes}
    for ids in ([first, second], [second, first]):
        resp = _download(env, ids)
        assert resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(resp.data)) as archive:
            assert len(archive.namelist()) == 2
            assert {n: archive.read(n) for n in archive.namelist()} == expected


@pytest.mark.parametrize("ids", [[], [True], [0], [-1], [2**31], [1.1], ["1"], [1, 1],
                                 list(range(1, 102)), None, "1,2"])
def test_bad_selection_is_rejected_before_database(ids):
    with pytest.raises(ServiceError, match="作业") as exc:
        testcsv_export.build_archive(1, ids)
    assert exc.value.code == "BAD_REQUEST"


@pytest.mark.parametrize("source", ["../a.c", "src/../a.c", "/src/a.c", r"C:\src\a.c",
                                    r"\\server\share\a.c", "src:stream/a.c", "src/con/a.c",
                                    "src/name./a.c", "src/a.c\0other"])
def test_zip_never_invents_or_trusts_an_unsafe_source_path(source):
    with pytest.raises(ServiceError):
        testcsv_export._member_path(source, "valid_function")


@pytest.mark.parametrize("function", ["group/name", r"group\name"])
def test_function_is_one_archive_component(function):
    assert not testcsv_export._component_ok(function)
    with pytest.raises(ServiceError) as exc:
        testcsv_export._member_path("src/a.c", function)
    assert exc.value.code == "INTEGRITY_ERROR"


@pytest.mark.parametrize("source,function", [(None, "f"), (17, "f"), ("a.c", None), ("a.c", 17)])
def test_invalid_legacy_metadata_is_a_structured_error(source, function):
    with pytest.raises(ServiceError) as exc:
        testcsv_export._member_path(source, function)
    assert exc.value.code == "INTEGRITY_ERROR"


def test_job_without_candidate_or_with_damaged_bytes_fails_entire_export(env, app_ctx, monkeypatch):
    targets = _configure(env)
    first, second = _enqueue(env, targets["f"], targets["g"])
    aid = _job(env, second)["current_attempt_id"]
    with app_ctx.app_context():
        path = Path(db.session.get(UtAttempt, aid).csv_path)
    with monkeypatch.context() as limits:
        limits.setattr(testcsv_export, "MAX_TOTAL_BYTES", 1)
        assert _download(env, [first, second]).get_json()["error"]["code"] == "EXPORT_TOO_LARGE"
    path.write_bytes(b"changed")
    resp = _download(env, [first, second])
    assert resp.status_code == 400 and resp.get_json()["error"]["code"] == "INTEGRITY_ERROR"
    assert f"#{second}" in resp.get_json()["error"]["message"]
    with app_ctx.app_context():
        db.session.get(UtJob, second).current_attempt_id = None
        db.session.commit()
    resp = _download(env, [first, second])
    assert resp.status_code == 404 and not resp.headers.get("Content-Disposition")


def test_project_and_attempt_ownership_and_view_permission(env, app_ctx):
    targets = _configure(env)
    first, second = _enqueue(env, targets["f"], targets["g"])
    wrong_aid = _job(env, second)["current_attempt_id"]
    with app_ctx.app_context():
        admin = LMUser.query.filter_by(is_system_admin=True).one()
        other = projects_service.create_project(admin, code="OTHER", name="Other", project_type="unit_test")
        db.session.get(UtJob, first).current_attempt_id = wrong_aid
        outsider = LMUser(username="outside", display_name="Outside UT project")
        outsider.set_password("not-used")
        db.session.add(outsider)
        db.session.commit()
        other_base, outsider_id = f"/api/v1/projects/{other.id}/ut", outsider.id
    assert _download(env, [first, second]).status_code == 404
    assert _download(env, [second], base=other_base).status_code == 404
    visitor = app_ctx.test_client()
    with visitor.session_transaction() as session:
        session["csrf_token"] = "t"
    assert _download(env, [second], client=visitor).status_code == 401
    with visitor.session_transaction() as session:
        session["lm_user_id"] = outsider_id
    assert _download(env, [second], client=visitor).status_code == 403
