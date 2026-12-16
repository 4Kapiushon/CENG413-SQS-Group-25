"""Evidence attachments (phase 5b, docs/DECISIONS.md ADR-006).

Each test names the rule it guards; breaking the rule makes it fail.
"""
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select, text

import main
from app import api_evidence, body_limit, db
from app.api_evidence import check_file, clean_filename, detect_type, total_max_bytes
from app.models import EvidenceBlob
from conftest import (
    PASSWORD,
    TINY_JPEG,
    TINY_PDF,
    TINY_PNG,
    Team,
    attach,
    make_project,
    needs_postgres,
    new_client,
    png_of_size,
)
from test_auth import _scenario

MIB = 1024 * 1024
FILE_MAX = 2 * MIB


# --- Type, size and name checks (no database) -------------------------------------------

def test_real_png_jpeg_and_pdf_are_recognised_from_their_bytes():
    assert detect_type(TINY_PNG) == "image/png"
    assert detect_type(TINY_JPEG) == "image/jpeg"
    assert detect_type(TINY_PDF) == "application/pdf"


@pytest.mark.parametrize("content", [
    b"",
    b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
    b"<!doctype html><script>alert(1)</script>",
    b"plain text",
    b"GIF89a\x01\x00\x01\x00",
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 20,      # PNG signature without its header chunk
    b"%PDF",                                   # cut short
    b"\x00\x00%PDF-1.4",                       # not at the start
], ids=lambda value: repr(value)[:30])
def test_anything_else_is_not_recognised(content):
    assert detect_type(content) is None


@pytest.mark.parametrize("content, name, status", [
    (b"", "a.png", 422),
    (b"<svg/>", "a.png", 415),
    (b"<html>", "a.pdf", 415),
    (TINY_PNG, "a.pdf", 415),       # bytes say PNG, name says PDF
    (TINY_PDF, "a.png", 415),
    (TINY_JPEG, "a.png", 415),
    (TINY_PNG, "screenshot", 415),  # no extension
    (png_of_size(FILE_MAX + 1), "a.png", 413),
], ids=lambda value: repr(value)[:30])
def test_wrong_type_size_or_extension_is_refused(content, name, status):
    with pytest.raises(HTTPException) as refused:
        check_file(content, name)
    assert refused.value.status_code == status


def test_the_extension_must_match_and_the_detected_type_is_kept():
    assert check_file(TINY_PNG, "a.PNG") == ("image/png", "a.png")
    assert check_file(TINY_JPEG, "a.jpeg") == ("image/jpeg", "a.jpeg")
    assert check_file(TINY_JPEG, "a.jpg") == ("image/jpeg", "a.jpg")
    assert check_file(TINY_PDF, "a.pdf") == ("application/pdf", "a.pdf")
    assert check_file(png_of_size(FILE_MAX), "a.png")[0] == "image/png"  # exactly 2 MiB


@pytest.mark.parametrize("name, cleaned", [
    ("../../etc/passwd.png", "passwd.png"),
    ("C:\\Users\\me\\shot.png", "shot.png"),
    ('a"b\r\nc.png', "a_bc.png"),
    ("<script>alert(1)</script>.png", "script_.png"),    # "/" starts a new folder name
    ("<b>x</b>", "b_"),
    ("<img onerror=alert(1)>.png", "_img onerror_alert(1)_.png"),
    ("invoice\u202egnp.pdf", "invoicegnp.pdf"),          # right-to-left override removed
    ("ekran görüntüsü.PNG", "ekran görüntüsü.png"),
    ("  ..hidden.png", "hidden.png"),
    (".png", "png"),
])
def test_file_names_are_cleaned(name, cleaned):
    assert clean_filename(name) == cleaned


def test_long_names_keep_their_extension_within_120_characters():
    cleaned = clean_filename("x" * 300 + ".jpeg")
    assert len(cleaned) == 120 and cleaned.endswith(".jpeg")


# --- The caps' settings (no database) ---------------------------------------------------

def test_caps_are_2_mib_5_files_25_mib_per_project_and_100_mib_in_all():
    assert api_evidence.FILE_MAX_BYTES == 2 * MIB
    assert api_evidence.FILES_PER_STEP == 5
    assert api_evidence.PROJECT_MAX_BYTES == 25 * MIB
    assert total_max_bytes({}) == 100 * MIB


def test_the_upload_route_accepts_bodies_up_to_the_file_limit():
    assert body_limit.limit_for("POST", "/api/runs/1/steps/2/evidence") == api_evidence.FILE_MAX_BYTES
    assert body_limit.limit_for("POST", "/api/evidence/1/remove") == body_limit.DEFAULT_LIMIT


@pytest.mark.parametrize("value, expected", [("300", 300 * MIB), (" 50 ", 50 * MIB), ("", 100 * MIB)])
def test_evidence_total_max_mib_overrides_the_tracker_cap(value, expected):
    assert total_max_bytes({"EVIDENCE_TOTAL_MAX_MIB": value}) == expected


@pytest.mark.parametrize("value", ["0", "-5", "abc", "1.5", "1e3", "٣"])
def test_a_bad_evidence_total_max_mib_is_refused(value):
    with pytest.raises(ValueError, match="EVIDENCE_TOTAL_MAX_MIB"):
        total_max_bytes({"EVIDENCE_TOTAL_MAX_MIB": value})


def test_a_bad_evidence_total_max_mib_stops_the_app_at_startup():
    env = {**os.environ, "EVIDENCE_TOTAL_MAX_MIB": "abc"}
    env.pop("DATABASE_URL", None)
    started = subprocess.run([sys.executable, "-c", "import main"], env=env, cwd=Path(__file__).parent,
                             capture_output=True, text=True, timeout=60)
    assert started.returncode != 0
    assert "EVIDENCE_TOTAL_MAX_MIB must be a positive whole number" in started.stderr


# --- Over HTTP (Postgres) -----------------------------------------------------------------

def _qa_run(team, name="Evidence"):
    """A project with a test case of two steps and a run, as the QA analyst starts it."""
    project = make_project(team, name)
    case = team.qa.post(f"/api/projects/{project['id']}/test-cases", json={
        "title": "T", "steps": [{"action": "a", "expected_result": "b"},
                                {"action": "c", "expected_result": "d"}]}).json()
    run = team.qa.post(f"/api/test-cases/{case['id']}/runs", json={}).json()
    return project, case, run


@needs_postgres
def test_attach_list_and_download_return_the_same_bytes(team):
    _, _, run = _qa_run(team)
    for content, name, kind, disposition in [
        (TINY_PNG, "login.png", "image/png", "inline"),
        (TINY_JPEG, "photo.jpg", "image/jpeg", "inline"),
        (TINY_PDF, "report.pdf", "application/pdf", "attachment"),
    ]:
        created = attach(team.qa, run["id"], content=content, name=name)
        assert created.status_code == 201, created.text
        file = created.json()
        assert (file["filename"], file["content_type"], file["size_bytes"], file["position"], file["uploaded_by"]) == (
            name, kind, len(content), 1, "quinn.qa")
        assert file["sha256"] == hashlib.sha256(content).hexdigest()
        for client in (team.pm, team.ba, team.qa):  # every member can download
            got = client.get(f"/api/evidence/{file['id']}/file")
            assert got.status_code == 200 and got.content == content
            assert got.headers["content-type"] == kind
            assert got.headers["content-disposition"].startswith(disposition + ";")
            assert got.headers["x-content-type-options"] == "nosniff"
            assert "sandbox" in got.headers["content-security-policy"]
            assert "default-src 'none'" in got.headers["content-security-policy"]
            assert got.headers["cache-control"] == "private, no-store"
    listed = team.ba.get(f"/api/runs/{run['id']}/evidence").json()
    assert [f["filename"] for f in listed["items"]] == ["login.png", "photo.jpg", "report.pdf"]
    assert "content" not in listed["items"][0]


@needs_postgres
def test_the_browser_type_is_ignored_and_the_stored_type_is_the_detected_one(team):
    _, _, run = _qa_run(team)
    created = team.qa.post(f"/api/runs/{run['id']}/steps/1/evidence", params={"name": "a.png"},
                           content=TINY_PNG, headers={"Content-Type": "text/html"})
    assert created.status_code == 201 and created.json()["content_type"] == "image/png"
    sneaky = team.qa.post(f"/api/runs/{run['id']}/steps/1/evidence", params={"name": "a.png"},
                          content=b"<script>alert(1)</script>", headers={"Content-Type": "image/png"})
    assert sneaky.status_code == 415


@needs_postgres
def test_unsupported_files_get_415_and_nothing_is_stored(team):
    _, _, run = _qa_run(team)
    for content, name in [(b"<svg/>", "a.svg"), (b"<svg/>", "a.png"), (b"<html></html>", "a.pdf"),
                          (TINY_PNG, "a.pdf"), (b"hello", "a.txt")]:
        refused = attach(team.qa, run["id"], content=content, name=name)
        assert refused.status_code == 415, (name, refused.text)
    assert attach(team.qa, run["id"], content=b"").status_code == 422
    assert team.qa.get(f"/api/runs/{run['id']}/evidence").json()["items"] == []


@needs_postgres
def test_exactly_2_mib_is_accepted_and_one_byte_more_gets_413(team):
    _, _, run = _qa_run(team)
    assert attach(team.qa, run["id"], content=png_of_size(FILE_MAX)).status_code == 201
    too_big = attach(team.qa, run["id"], content=png_of_size(FILE_MAX + 1))
    assert too_big.status_code == 413
    assert too_big.json() == {"detail": "The request body is larger than 2 MiB."}


@needs_postgres
def test_a_step_takes_at_most_5_files(team):
    _, _, run = _qa_run(team)
    for _ in range(5):
        assert attach(team.qa, run["id"]).status_code == 201
    sixth = attach(team.qa, run["id"])
    assert sixth.status_code == 409 and "5 files" in sixth.json()["detail"]
    assert attach(team.qa, run["id"], position=2).status_code == 201  # another step is separate


@needs_postgres
def test_the_project_cap_refuses_with_the_usage_and_removal_frees_space(team, monkeypatch):
    monkeypatch.setattr(api_evidence, "PROJECT_MAX_BYTES", 1 * MIB)  # 25 MiB in production
    _, _, run = _qa_run(team, "Full")
    _, _, other = _qa_run(team, "Other")
    first = attach(team.qa, run["id"], content=png_of_size(600 * 1024))
    assert first.status_code == 201
    refused = attach(team.qa, run["id"], position=2, content=png_of_size(600 * 1024))
    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "This project's evidence is full: 0.6 of 1 MiB used, and this file needs 0.6 MiB. "
        "Remove old evidence first.")
    assert attach(team.qa, other["id"], content=png_of_size(600 * 1024)).status_code == 201
    assert team.qa.post(f"/api/evidence/{first.json()['id']}/remove").status_code == 204
    assert attach(team.qa, run["id"], position=2, content=png_of_size(600 * 1024)).status_code == 201


@needs_postgres
def test_the_tracker_cap_counts_every_project(team, monkeypatch):
    monkeypatch.setattr(api_evidence, "TOTAL_MAX_BYTES", 1 * MIB)  # 100 MiB by default
    _, _, run_a = _qa_run(team, "A")
    _, _, run_b = _qa_run(team, "B")
    assert attach(team.qa, run_a["id"], content=png_of_size(600 * 1024)).status_code == 201
    refused = attach(team.qa, run_b["id"], content=png_of_size(600 * 1024))
    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "The tracker's evidence storage is full: 0.6 of 1 MiB used, and this file needs 0.6 MiB. "
        "Remove old evidence first.")
    assert attach(team.qa, run_b["id"], content=TINY_PNG).status_code == 201  # a small one still fits


@needs_postgres
def test_two_uploads_at_once_cannot_both_slip_under_the_cap(team, monkeypatch):
    """Without the lock both would read the same usage and both be stored."""
    monkeypatch.setattr(api_evidence, "TOTAL_MAX_BYTES", 1 * MIB)
    _, _, run_a = _qa_run(team, "A")
    _, _, run_b = _qa_run(team, "B")
    real_used = api_evidence._used

    def slow_used(session, project_id=None):
        used = real_used(session, project_id)
        time.sleep(0.3)  # widen the window between reading the usage and storing the file
        return used

    monkeypatch.setattr(api_evidence, "_used", slow_used)
    second_qa = new_client()  # the same QA analyst logged in a second time: one client per thread
    second_qa.headers["X-CSRF-Token"] = second_qa.post(
        "/api/auth/login", json={"username": "quinn.qa", "password": PASSWORD}).json()["csrf_token"]
    start = threading.Barrier(2)
    statuses = []

    def upload(client, run_id):
        start.wait()
        statuses.append(attach(client, run_id, content=png_of_size(600 * 1024)).status_code)

    threads = [threading.Thread(target=upload, args=(client, r["id"]))
               for client, r in ((team.qa, run_a), (second_qa, run_b))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [201, 409]


@needs_postgres
def test_attach_and_remove_only_on_the_latest_run_of_a_live_test_case(team):
    project, case, run = _qa_run(team)
    old = attach(team.qa, run["id"]).json()
    newer = team.qa.post(f"/api/test-cases/{case['id']}/runs", json={}).json()
    for refused in (attach(team.qa, run["id"]), team.qa.post(f"/api/evidence/{old['id']}/remove")):
        assert refused.status_code == 409 and "latest run" in refused.json()["detail"]
    assert team.pm.get(f"/api/evidence/{old['id']}/file").status_code == 200  # history stays readable
    assert attach(team.qa, newer["id"], position=9).status_code == 404  # no such step
    team.qa.post(f"/api/test-cases/{case['id']}/archive")
    assert attach(team.qa, newer["id"]).status_code == 409
    team.qa.post(f"/api/test-cases/{case['id']}/unarchive")
    team.pm.post(f"/api/projects/{project['id']}/archive")
    assert attach(team.qa, newer["id"]).status_code == 409


@needs_postgres
def test_role_and_run_checks_come_before_the_body_is_read(team, monkeypatch):
    """A refused upload is never read into memory: reading it here would raise."""
    _, case, run = _qa_run(team)
    team.qa.post(f"/api/test-cases/{case['id']}/runs", json={})  # run is no longer the latest

    async def must_not_read(self):
        raise AssertionError("the body was read")

    monkeypatch.setattr("starlette.requests.Request.body", must_not_read)
    assert attach(team.ba, run["id"]).status_code == 403
    assert attach(team.pm, run["id"]).status_code == 403
    assert attach(team.outsider, run["id"]).status_code == 404
    assert attach(team.anon, run["id"]).status_code == 401
    assert attach(team.qa, run["id"]).status_code == 409


@needs_postgres
def test_pm_and_ba_view_but_never_remove(team):
    _, _, run = _qa_run(team)
    file = attach(team.qa, run["id"]).json()
    for client in (team.pm, team.ba):
        assert client.get(f"/api/runs/{run['id']}/evidence").status_code == 200
        assert client.post(f"/api/evidence/{file['id']}/remove").status_code == 403
    assert team.outsider.get(f"/api/evidence/{file['id']}/file").status_code == 404
    assert team.anon.get(f"/api/evidence/{file['id']}/file").status_code == 401


@needs_postgres
def test_uploads_and_removals_need_the_csrf_token(team):
    _, _, run = _qa_run(team)
    file = attach(team.qa, run["id"]).json()
    token = team.qa.headers.pop("X-CSRF-Token")
    assert attach(team.qa, run["id"]).status_code == 403
    assert team.qa.post(f"/api/evidence/{file['id']}/remove").status_code == 403
    team.qa.headers["X-CSRF-Token"] = token


@needs_postgres
def test_removal_deletes_the_contents_too(team):
    _, _, run = _qa_run(team)
    file = attach(team.qa, run["id"]).json()
    assert team.qa.post(f"/api/evidence/{file['id']}/remove").status_code == 204
    assert team.pm.get(f"/api/evidence/{file['id']}/file").status_code == 404
    with db.get_engine().connect() as conn:
        assert conn.scalar(select(func.count()).select_from(EvidenceBlob)) == 0


@needs_postgres
def test_download_names_are_safe_in_the_header(team):
    _, _, run = _qa_run(team)
    file = attach(team.qa, run["id"], name='../x"\r\n<script>görüntü.png').json()
    assert file["filename"] == "x__script_görüntü.png"
    header = team.pm.get(f"/api/evidence/{file['id']}/file").headers["content-disposition"]
    assert not re.search(r'[\r\n<>]', header) and header.count('"') == 2
    assert header.startswith('inline; filename="x__script_g_r_nt_.png"; ')
    assert unquote(header.split("filename*=UTF-8''")[1]) == "x__script_görüntü.png"


@needs_postgres
def test_files_survive_a_restart(team):
    _, _, run = _qa_run(team)
    content = png_of_size(300 * 1024)
    file = attach(team.qa, run["id"], content=content).json()
    db.dispose_engine()  # every database connection closed, as when the pod restarts
    got = team.pm.get(f"/api/evidence/{file['id']}/file")
    assert hashlib.sha256(got.content).hexdigest() == file["sha256"] == hashlib.sha256(content).hexdigest()


@needs_postgres
def test_contents_are_stored_uncompressed_out_of_line(database):
    with db.get_engine().connect() as conn:
        storage = conn.scalar(text(
            "SELECT attstorage FROM pg_attribute "
            "WHERE attrelid = 'evidence_blobs'::regclass AND attname = 'content'"))
    assert storage == "e"  # EXTERNAL


# --- File contents never load in a list (Postgres) ---------------------------------------

def _get_routes():
    for path, operations in main.app.openapi()["paths"].items():
        if "get" in operations and path.startswith("/api/"):
            yield path


@needs_postgres
def test_no_request_but_the_download_reads_file_contents(database):
    """Every GET endpoint of the API runs against a project with evidence while its SQL is
    recorded. Only the download may mention evidence_blobs: if a list or detail query
    selected the contents (a join, a relationship, select(EvidenceBlob)), this fails."""
    team = Team()
    ids = _scenario(team, 0)
    names = {"project_id": "project", "epic_id": "epic", "requirement_id": "requirement",
             "test_case_id": "test_case", "run_id": "run", "sprint_id": "sprint",
             "evidence_id": "evidence", "user_id": "qa_user"}
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db.get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        seen = {}
        for path in _get_routes():
            url = re.sub(r"\{(\w+)\}", lambda m: str(ids[names[m.group(1)]]), path)
            statements.clear()
            response = team.pm.get(url)
            assert response.status_code == 200, (url, response.text)
            seen[path] = list(statements)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    download = "/api/evidence/{evidence_id}/file"
    assert len(seen) >= 18  # every GET route of the API was called
    assert any("evidence_blobs" in s for s in seen.pop(download))  # the check can see it
    assert any("evidence_files" in s for s in seen["/api/runs/{run_id}/evidence"])  # the list ran
    for path, sql in seen.items():
        assert not any("evidence_blobs" in s for s in sql), path
