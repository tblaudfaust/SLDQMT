"""The payment report: everybody covered by a fully signed check-out, with PHC code, phone, EA/SA and the officers who
signed; officers link to the staff they certified; scope, holds, returns and double check-outs."""

import io

from openpyxl import load_workbook

from tests.test_dqm_reports import users  # noqa: F401
from tests.test_exit_checkouts import approve, chain, checkout_body, post  # noqa: F401
from tests.test_staff_register import EA1, EA2, frame, register, row, send

URL = "/api/v1/exit-checkouts/staff-report"


def names(client, h, **q):
    r = client.get(URL, params=q, headers=h)
    assert r.status_code == 200, r.text
    return [x["name"] for x in r.json()["rows"]]


def test_payment_report(client, admin, chain, users):  # noqa: F811
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support"), row(f"{EA2}01", "PHC2026-000005", "Second & <Primary>")))
    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}])
    r = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"])
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["staff"] == [] and r.json()["payment"] is None
    assert names(client, chain["national"], payment="ALL") == []

    r = post(client, chain["zonal"], cid, "submit").json()
    assert r["payment"] == "IN_CERTIFICATION" and [p["name"] for p in r["staff"]] == ["Test Supervisor", "First Primary", "First Support"]
    zonal = r["approvals"][0]["signed_by"]
    assert names(client, chain["national"]) == [] and len(names(client, chain["national"], payment="IN_CERTIFICATION")) == 3
    assert names(client, chain["ds"], payment="ALL") == names(client, chain["nfc"], payment="ALL") == []  # not approved: not theirs to see
    for who in ("lead", "deputy"):
        post(client, chain[who], cid, "confirm")
    assert names(client, chain["national"]) == []
    assert post(client, chain["region"], cid, "confirm").json()["payment"] == "QUALIFIED"

    for who in ("ds", "nfc", "national", "zonal", "lead", "deputy", "region", "admin"):
        assert names(client, chain[who]) == ["Test Supervisor", "First Primary", "First Support"], who  # not the enumerator of the other EA
    for who in ("other_ds", "other_lead"):
        assert names(client, chain[who], payment="ALL") == [], who
    rep = client.get(URL, headers=chain["ds"]).json()
    assert rep["total"] == 3 and rep["supervisors"] == 1 and rep["enumerators"] == 2 and rep["counts"]["QUALIFIED"] == 3
    x = rep["rows"][1]
    assert (x["login_id"], x["ea_code"], x["checkout_id"], x["payment"]) == ("PHC2026-000002", EA1, cid, "QUALIFIED") and x["phone"] and x["sa_code"] and x["approved_at"]
    assert [a["role"] for a in x["approvals"]] == ["ZONAL_DQM", "DISTRICT_DQM", "DEPUTY_DQM", "REGIONAL_DQM"]
    # an officer's link: the staff that officer signed for
    by = client.get(URL, params={"officer_id": zonal, "payment": "ALL"}, headers=chain["nfc"]).json()
    assert by["total"] == 3 and by["officer"] == "District DQM WAU (Zonal Data Quality Manager)"
    assert names(client, chain["nfc"], officer_id=999999, payment="ALL") == []
    assert names(client, chain["ds"], search="000003") == ["First Support"]
    page = client.get(URL, params={"limit": 1, "offset": 1}, headers=chain["ds"]).json()
    assert page["total"] == 3 and [p["name"] for p in page["rows"]] == ["First Primary"]

    # a name changed in the register later does not change who was certified; a corrected phone number is used
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000009", "Replacement Person")))
    assert "First Primary" in names(client, chain["ds"]) and "Replacement Person" not in names(client, chain["ds"])

    # a second check-out of the same people never lists them twice
    second = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    approve(client, chain, second)
    got = client.get(URL, headers=chain["ds"]).json()
    assert len([p for p in got["rows"] if p["login_id"] == "PHC2026-000001"]) == 1

    for fmt in ("xlsx", "pdf"):
        f = client.get(f"{URL}/export", params={"format": fmt}, headers=chain["ds"])
        assert f.status_code == 200 and f.content[:2] == (b"PK" if fmt == "xlsx" else b"%P")
        if fmt == "xlsx":
            cells = [[c.value for c in line] for line in load_workbook(io.BytesIO(f.content)).active.iter_rows(min_row=4)]
            assert cells[0][:4] == ["Full name", "Role", "PHC code", "Phone number"] and "Regional Data Quality Manager" in cells[0] and "Name of region" in cells[1]
        assert client.get(f"/api/v1/exit-checkouts/{cid}/export", params={"format": fmt}, headers=chain["ds"]).status_code == 200

    # the Director's decision can hold the payment; a return takes the people off the list
    post(client, chain["national"], second, "clearance", decision="NOT_CLEARED", outstanding_issues="Tablet missing")
    assert "Test Supervisor" not in names(client, chain["ds"]) and "Test Supervisor" in names(client, chain["ds"], payment="ON_HOLD")
    third = client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="No Register"), headers=chain["zonal"]).json()["id"]
    approve(client, chain, third)
    assert "No Register" in names(client, chain["ds"])
    post(client, chain["national"], third, "return", reason="Recheck")
    assert "No Register" not in names(client, chain["national"], payment="ALL")


def test_markup_in_a_name_does_not_break_the_pdf(client, chain):  # noqa: F811
    cid = client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="A & B <b"), headers=chain["zonal"]).json()["id"]
    approve(client, chain, cid)
    for url in (f"{URL}/export", f"/api/v1/exit-checkouts/{cid}/export"):
        assert client.get(url, params={"format": "pdf"}, headers=chain["national"]).status_code == 200
