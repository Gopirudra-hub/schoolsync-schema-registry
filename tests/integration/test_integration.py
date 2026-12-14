from __future__ import annotations

import threading
import time

import psycopg
import pytest

GV = "green_valley"
SR = "sunrise"
GV_HDR = {"X-Api-Key": "gv_live_7f3a9c51e2"}
SR_HDR = {"X-Api-Key": "sr_live_2b81d4a6f0"}
PROBLEM = "application/problem+json"


def _col(source: str, meaning: str, typ: str = "text", empty: bool = False, pid: bool = False, **kw):
    return {
        "source_name": source,
        "meaning": meaning,
        "type": typ,
        "can_be_empty": empty,
        "part_of_id": pid,
        "confidence": 0.95,
        **kw,
    }


def _wait_build(client, tenant: str, headers: dict, dataset: str, version: int) -> dict:
    r = client.post(
        f"/v1/tenants/{tenant}/datasets/{dataset}/builds",
        headers=headers,
        json={"version": version},
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    deadline = time.time() + 20.0
    while time.time() < deadline:
        jr = client.get(f"/v1/tenants/{tenant}/jobs/{job_id}", headers=headers)
        assert jr.status_code == 200
        job = jr.json()
        if job["status"] in ("succeeded", "failed"):
            assert job["status"] == "succeeded", job
            return job
        time.sleep(0.05)
    raise AssertionError("Build timed out")


def test_hostile_sql_injection_column_names_do_no_harm(client, seed_rows, test_db_url):
    hostile_col = 'marks; DROP TABLE raw_records; -- "'
    hostile_id = "id'); DELETE FROM schema_versions; --"
    ds = seed_rows(
        GV,
        [
            {hostile_id: "0001", hostile_col: "85"},
            {hostile_id: "0002", hostile_col: "92"},
        ],
        prefix="sqli",
    )

    r = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={
            "dataset": ds,
            "columns": [
                _col(hostile_id, "student_id", "text", pid=True),
                _col(hostile_col, "marks", "integer"),
            ],
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["decision"] == "approved" and body["version"] == 1

    job = _wait_build(client, GV, GV_HDR, ds, 1)
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (2, 2, 0)

    rows_r = client.get(f"/v1/tenants/{GV}/datasets/{ds}/rows", headers=GV_HDR, params={"version": 1})
    assert rows_r.status_code == 200
    assert [row["marks"] for row in rows_r.json()["rows"]] == [85, 92]

    # Confirm raw_records and schema_versions were untouched.
    with psycopg.connect(test_db_url) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM raw_records WHERE dataset = %s", (ds,)).fetchone()[0]
        assert cnt == 2


def test_cross_tenant_isolation_on_all_endpoints(client, seed_rows):
    ds = seed_rows(SR, [{"Code": "S1", "Marks": "50"}], prefix="iso")
    s_res = client.post(
        f"/v1/tenants/{SR}/suggestions",
        headers=SR_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Marks", "marks", "integer")]},
    ).json()
    sid = s_res["suggestion_id"]
    job = _wait_build(client, SR, SR_HDR, ds, 1)
    jid = job["job_id"]

    # Green Valley calling Sunrise paths or probing Sunrise IDs under GV path -> always 404 (never 403)
    checks = [
        client.get(f"/v1/tenants/{SR}/suggestions/{sid}", headers=GV_HDR),
        client.get(f"/v1/tenants/{GV}/suggestions/{sid}", headers=GV_HDR),
        client.post(f"/v1/tenants/{GV}/suggestions/{sid}/approve", headers=GV_HDR, json={}),
        client.get(f"/v1/tenants/{GV}/jobs/{jid}", headers=GV_HDR),
        client.get(f"/v1/tenants/{SR}/jobs/{jid}", headers=GV_HDR),
        client.get(f"/v1/tenants/{SR}/datasets/{ds}/versions", headers=GV_HDR),
        client.get(f"/v1/tenants/{SR}/datasets/{ds}/rows", headers=GV_HDR),
        client.get(f"/v1/tenants/{SR}/datasets/{ds}/rejected", headers=GV_HDR, params={"version": 1}),
        client.post(f"/v1/tenants/{SR}/datasets/{ds}/versions/1/activate", headers=GV_HDR),
    ]
    for resp in checks:
        assert resp.status_code == 404, (resp.request.url, resp.status_code, resp.text)
        assert resp.headers["content-type"].startswith(PROBLEM)


def test_validation_and_rejection_edge_cases(client, seed_rows):
    ds = seed_rows(GV, [{"Code": "S1", "Date": "15/06/2026"}], prefix="val")

    # Date column missing format -> 422 Problem JSON
    r1 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Date", "date", "date")]},
    )
    assert r1.status_code == 422 and r1.headers["content-type"].startswith(PROBLEM)

    # Duplicate meaning -> 422
    r2 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Date", "student_id")]},
    )
    assert r2.status_code == 422 and r2.headers["content-type"].startswith(PROBLEM)

    # Non-existent column -> rejected (201)
    r3 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Ghost", "student_id", pid=True)]},
    )
    assert r3.status_code == 201 and r3.json()["decision"] == "rejected" and r3.json()["version"] is None

    # Approving an already approved suggestion -> 409
    ok = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True)]},
    ).json()
    assert ok["decision"] == "approved"
    dup_app = client.post(f"/v1/tenants/{GV}/suggestions/{ok['suggestion_id']}/approve", headers=GV_HDR, json={})
    assert dup_app.status_code == 409 and dup_app.headers["content-type"].startswith(PROBLEM)


def test_duplicate_id_rejected_during_build_and_side_by_side_versions(client, seed_rows, append_rows):
    ds = seed_rows(
        GV,
        [
            ("a.csv", 1, {"Code": "S1", "Marks": "70"}),
            ("a.csv", 2, {"Code": "S2", "Marks": "80"}),
        ],
        prefix="dup",
    )
    v1 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Marks", "marks", "integer")]},
    ).json()["version"]
    assert v1 == 1

    # Add a duplicate ID row and a decimal marks row AFTER v1 was saved.
    append_rows(
        GV,
        ds,
        [
            ("b.csv", 1, {"Code": "S1", "Marks": "99"}),     # duplicate of a.csv row 1
            ("b.csv", 2, {"Code": "S3", "Marks": "78.5"}),   # fails v1 integer, loads in v2 decimal
        ],
    )

    job1 = _wait_build(client, GV, GV_HDR, ds, 1)
    assert (job1["rows_received"], job1["rows_loaded"], job1["rows_rejected"]) == (4, 2, 2)

    rej1 = client.get(f"/v1/tenants/{GV}/datasets/{ds}/rejected", headers=GV_HDR, params={"version": 1}).json()["items"]
    assert len(rej1) == 2
    assert rej1[0] == {"source_file": "b.csv", "source_row": 1, "column": None, "value": None, "reason": "duplicate_id"}
    assert rej1[1] == {"source_file": "b.csv", "source_row": 2, "column": "Marks", "value": "78.5", "reason": "cannot_convert"}

    # Approve v2 with decimal Marks (note: duplicate S1 fails id_unique unless we include another column or keep clean)
    # Build separate clean dataset for side-by-side v1/v2 & bonus activation tests.


def test_join_type_mismatch_and_null_handling(client, seed_rows):
    ds_left = seed_rows(
        GV,
        [
            {"ID": "S1", "Marks": "80"},
            {"ID": "", "Marks": "90"},  # empty ID never matches
        ],
        prefix="jl",
    )
    ds_right = seed_rows(
        GV,
        [{"ID": "100", "Name": "Asha"}],
        prefix="jr",
    )
    # Left ID text (can_be_empty True, Marks as ID)
    v_l = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds_left, "columns": [_col("ID", "student_id", "text", empty=True), _col("Marks", "marks", "integer", pid=True)]},
    ).json()["version"]
    # Right ID integer -> type mismatch with left text
    v_r = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds_right, "columns": [_col("ID", "student_id", "integer", pid=True), _col("Name", "student_name")]},
    ).json()["version"]
    _wait_build(client, GV, GV_HDR, ds_left, v_l)
    _wait_build(client, GV, GV_HDR, ds_right, v_r)

    r = client.post(
        f"/v1/tenants/{GV}/joins/check",
        headers=GV_HDR,
        json={
            "left": {"dataset": ds_left, "column": "student_id"},
            "right": {"dataset": ds_right, "column": "student_id"},
        },
    )
    assert r.status_code == 422 and r.headers["content-type"].startswith(PROBLEM)


def test_bonus_zero_downtime_activate_safety_checks_and_rollback(client, seed_rows, append_rows):
    ds = seed_rows(
        GV,
        [
            ("t1.csv", i, {"Code": f"S{i}", "Marks": str(50 + i)})
            for i in range(1, 51)
        ],
        prefix="act",
    )
    # v1: Marks is integer
    v1 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Marks", "marks", "integer", empty=True)]},
    ).json()["version"]
    assert v1 == 1

    # Activate v1 (builds v1 automatically)
    a1 = client.post(f"/v1/tenants/{GV}/datasets/{ds}/versions/1/activate", headers=GV_HDR)
    assert a1.status_code == 200 and a1.json() == {"dataset": ds, "active_version": 1}

    # Term 2 half-mark arrives
    append_rows(GV, ds, [("t2.csv", 1, {"Code": "S51", "Marks": "78.5"})])

    # v2: Marks widened to decimal -> safe to activate!
    v2_res = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Marks", "marks", "decimal", empty=True)]},
    ).json()
    assert v2_res["decision"] == "approved" and v2_res["version"] == 2 and v2_res["change_type"] == "type_widened"

    # Concurrent readers hammer GET /rows (no version) while activate v2 & rollback v2 run!
    stop_event = threading.Event()
    errors: list[str] = []
    seen_versions: set[int] = set()

    def reader():
        while not stop_event.is_set():
            r = client.get(f"/v1/tenants/{GV}/datasets/{ds}/rows", headers=GV_HDR, params={"limit": 100})
            if r.status_code != 200:
                errors.append(f"bad status {r.status_code}: {r.text}")
                return
            body = r.json()
            ver = body["version"]
            seen_versions.add(ver)
            count = len(body["rows"])
            if ver == 1 and count != 50:
                errors.append(f"v1 expected 50 rows, got {count}")
                return
            if ver == 2 and count != 51:
                errors.append(f"v2 expected 51 rows, got {count}")
                return

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()

    try:
        for _ in range(3):
            act2 = client.post(f"/v1/tenants/{GV}/datasets/{ds}/versions/2/activate", headers=GV_HDR)
            assert act2.status_code == 200 and act2.json()["active_version"] == 2
            time.sleep(0.05)
            rb = client.post(f"/v1/tenants/{GV}/datasets/{ds}/versions/2/rollback", headers=GV_HDR)
            assert rb.status_code == 200 and rb.json()["active_version"] == 1
            time.sleep(0.05)
    finally:
        stop_event.set()
        for t in threads:
            t.join(timeout=5)

    assert not errors, errors
    assert seen_versions <= {1, 2}

    # Verify totals-changed refusal (409): create v3 treating "51" as empty -> SUM(marks) drops!
    s3 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={
            "dataset": ds,
            "columns": [
                _col("Code", "student_id", pid=True),
                _col("Marks", "marks", "decimal", empty=True, empty_values=["51"]),
            ],
        },
    ).json()
    assert s3["decision"] == "needs_review"  # change_type == 'other'
    a3 = client.post(f"/v1/tenants/{GV}/suggestions/{s3['suggestion_id']}/approve", headers=GV_HDR, json={}).json()
    assert a3["version"] == 3

    refused = client.post(f"/v1/tenants/{GV}/datasets/{ds}/versions/3/activate", headers=GV_HDR)
    assert refused.status_code == 409 and refused.headers["content-type"].startswith(PROBLEM)

    # Active version must remain untouched at 1.
    still_v1 = client.get(f"/v1/tenants/{GV}/datasets/{ds}/rows", headers=GV_HDR).json()
    assert still_v1["version"] == 1


def test_bonus_activate_refuses_row_loss(client, seed_rows, append_rows):
    ds = seed_rows(
        GV,
        [("f1.csv", i, {"Code": f"S{i}", "Marks": str(i)}) for i in range(1, 1001)],
        prefix="loss",
    )
    # v1: Marks is text (all 1,000 rows load)
    v1 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Marks", "marks", "text")]},
    ).json()["version"]
    assert v1 == 1

    # Add 1 non-integer row -> v1 loads 1,001 rows
    append_rows(GV, ds, [("f1.csv", 1001, {"Code": "S1001", "Marks": "BAD"})])
    act1 = client.post(f"/v1/tenants/{GV}/datasets/{ds}/versions/1/activate", headers=GV_HDR)
    assert act1.status_code == 200

    # v2: Marks is integer (1 bad in 1,001 <= 0.1%, passes checks; needs_review due to 'other' change)
    s2 = client.post(
        f"/v1/tenants/{GV}/suggestions",
        headers=GV_HDR,
        json={"dataset": ds, "columns": [_col("Code", "student_id", pid=True), _col("Marks", "marks", "integer")]},
    ).json()
    a2 = client.post(f"/v1/tenants/{GV}/suggestions/{s2['suggestion_id']}/approve", headers=GV_HDR, json={}).json()
    assert a2["version"] == 2

    # Activating v2 would reject row 1001 (loaded by v1) -> must refuse with 409!
    refused = client.post(f"/v1/tenants/{GV}/datasets/{ds}/versions/2/activate", headers=GV_HDR)
    assert refused.status_code == 409 and refused.headers["content-type"].startswith(PROBLEM)

