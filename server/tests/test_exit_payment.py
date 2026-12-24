"""The payment report: everybody covered by a fully signed check-out, with PHC code, phone, EA/SA and the officers who
signed; officers link to the staff they certified; scope, holds, returns and double check-outs."""

import io

from openpyxl import load_workbook

from tests.conftest import auth, login
from tests.test_dqm_reports import users  # noqa: F401
from tests.test_exit_checkouts import OWN, approve, chain, checkout_body, post  # noqa: F401
from tests.test_staff_register import EA1, EA2, SA, frame, register, row, send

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
    assert rep["rows"][0]["role"] == "SUPERVISOR" and rep["rows"][0]["ea_code"] == SA[:10]  # the supervisor's own post, without the final 00
    x = rep["rows"][1]
    assert (x["login_id"], x["ea_code"], x["checkout_id"], x["payment"]) == ("PHC2026-000002", EA1, cid, "QUALIFIED") and x["phone"] and x["sa_code"] and x["approved_at"]
    assert [a["role"] for a in x["approvals"]] == ["ZONAL_DQM", "DISTRICT_DQM", "DEPUTY_DQM", "REGIONAL_DQM"]
    assert [a["designation"] for a in x["approvals"]][0] == "Zonal Data Quality Manager"  # no post on the account: the step signed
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
    third = client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="No Register", checklist=full), headers=chain["zonal"]).json()["id"]
    approve(client, chain, third)
    assert "No Register" in names(client, chain["ds"])
    post(client, chain["national"], third, "return", reason="Recheck")
    assert "No Register" not in names(client, chain["national"], payment="ALL")


def ans(*no):
    return [{"n": i, "answer": "NO" if i in no else "YES", "remarks": ""} for i in range(1, 13)]


def test_a_no_cannot_be_signed_for(client, chain):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models import ExitCheckout

    body = checkout_body(staff_name="Has A No", checklist=ans(3, 9))
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    assert post(client, chain["zonal"], cid, "submit").json()["staff"][0]["has_no"] is True
    r = post(client, chain["lead"], cid, "confirm")
    assert r.status_code == 409 and "Has A No" in r.json()["detail"]
    assert post(client, chain["lead"], cid, "return", reason="Items 3 and 9").json()["status"] == "DRAFT"
    assert client.put(f"/api/v1/exit-checkouts/{cid}", json={**body, "checklist": ans()}, headers=chain["zonal"]).status_code == 200
    assert approve(client, chain, cid)["payment"] == "QUALIFIED"

    with SessionLocal() as db:  # one approved with a No before this rule: on hold until the Director clears it
        db.get(ExitCheckout, cid).checklist = '[{"n": 3, "answer": "NO", "remarks": ""}]'
        db.commit()
    assert names(client, chain["ds"]) == [] and names(client, chain["ds"], payment="ON_HOLD") == ["Has A No"]
    assert post(client, chain["national"], cid, "clearance", decision="CLEARED_PAYMENT").json()["payment"] == "QUALIFIED"
    assert names(client, chain["ds"]) == ["Has A No"]


def test_only_the_staff_who_do_not_qualify_are_returned(client, admin, chain, users):  # noqa: F811
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support"), row(f"{EA2}01", "PHC2026-000005", "Second Primary")))
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": ans()}, {"code": EA2, "checklist": ans(5)}])
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    staff = post(client, chain["zonal"], cid, "submit").json()["staff"]
    assert [p["name"] for p in staff if p["has_no"]] == ["Second Primary"]
    k = {p["name"]: p["key"] for p in staff}
    assert "Second Primary" in post(client, chain["lead"], cid, "confirm").json()["detail"]
    assert post(client, chain["lead"], cid, "return", reason="x", staff=["nobody"]).status_code == 409
    assert post(client, chain["lead"], cid, "return", reason="x", staff=[]).status_code == 409
    assert post(client, chain["zonal"], cid, "return", reason="x", staff=[k["Second Primary"]]).status_code == 403

    # the one person gets a draft of their own; the others carry on
    r = post(client, chain["lead"], cid, "return", reason="Item 5", staff=[k["Second Primary"]]).json()
    assert r["status"] == "SUBMITTED" and r["approvals"][0]["signed_by"]
    own = next(p["returned_to"] for p in r["staff"] if p["name"] == "Second Primary")
    d = client.get(f"/api/v1/exit-checkouts/{own}", headers=chain["zonal"]).json()
    assert (d["status"], d["role"], d["staff_name"], d["login_id"], d["sa_ea_codes"], d["split_from"], d["return_reason"], d["returned_name"]) == ("DRAFT", "ENUMERATOR", "Second Primary", "PHC2026-000005", EA2, cid, "Item 5", "Name of lead")
    assert d["checklist"][4]["answer"] == "NO" and [e["code"] for e in d["ea_checklists"]] == [EA2]
    assert post(client, chain["lead"], cid, "return", reason="x", staff=[k["Second Primary"]]).status_code == 409  # not twice
    assert post(client, chain["lead"], cid, "confirm").status_code == 200

    # an officer may return anybody else too; the signatures already given stay
    r = post(client, chain["deputy"], cid, "return", reason="Phone", staff=[k["First Support"]]).json()
    assert r["waiting_for"] == ["DEPUTY_DQM"]
    for who in ("deputy", "region"):
        r = post(client, chain[who], cid, "confirm").json()
    assert r["payment"] == "QUALIFIED" and {p["name"]: p["payment"] for p in r["staff"]} == {"Test Supervisor": "QUALIFIED", "First Primary": "QUALIFIED", "First Support": None, "Second Primary": None}
    assert names(client, chain["ds"], payment="ALL") == ["Test Supervisor", "First Primary"]
    for fmt in ("xlsx", "pdf"):
        assert client.get(f"/api/v1/exit-checkouts/{cid}/export", params={"format": fmt}, headers=chain["ds"]).status_code == 200

    # corrected and signed by all four: qualified, listed once
    fixed = {f: d[f] for f in ("team_id", "staff_name", "login_id", "role")} | {"ea_checklists": [{"code": EA2, "checklist": ans()}]}
    assert client.put(f"/api/v1/exit-checkouts/{own}", json=fixed, headers=chain["zonal"]).status_code == 200
    assert approve(client, chain, own)["payment"] == "QUALIFIED"
    assert names(client, chain["ds"]) == ["Test Supervisor", "First Primary", "Second Primary"]

    # the team check-out returned whole and signed again does not take them back
    post(client, chain["national"], cid, "return", reason="Recheck")
    assert names(client, chain["ds"]) == ["Second Primary"]
    assert client.put(f"/api/v1/exit-checkouts/{cid}", json={**body, "ea_checklists": [{"code": EA1, "checklist": ans()}, {"code": EA2, "checklist": ans()}]}, headers=chain["zonal"]).status_code == 200
    approve(client, chain, cid)
    assert names(client, chain["ds"], payment="ALL") == ["Test Supervisor", "First Primary", "Second Primary"]


def test_the_supervisor_returned_alone(client, admin, chain, users):  # noqa: F811
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary")))
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": ans()}])
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    staff = post(client, chain["zonal"], cid, "submit").json()["staff"]
    r = post(client, chain["lead"], cid, "return", reason="SD card", staff=[staff[0]["key"]]).json()
    own = r["staff"][0]["returned_to"]
    for who in ("lead", "deputy", "region"):
        assert post(client, chain[who], cid, "confirm").status_code == 200
    assert names(client, chain["ds"], payment="ALL") == ["First Primary"]
    assert [p["name"] for p in approve(client, chain, own)["staff"]] == ["Test Supervisor"]
    assert names(client, chain["ds"]) == ["Test Supervisor", "First Primary"]

    # a No in the only EA is everybody's: ticking all returns the whole check-out
    two = client.post("/api/v1/exit-checkouts", json={**body, "ea_checklists": [{"code": EA1, "checklist": ans(2)}]}, headers=chain["zonal"]).json()["id"]
    staff = post(client, chain["zonal"], two, "submit").json()["staff"]
    assert all(p["has_no"] for p in staff)
    r = post(client, chain["lead"], two, "return", reason="Item 2", staff=[p["key"] for p in staff]).json()
    assert r["status"] == "DRAFT" and r["staff"] == []


def test_the_post_of_the_officer_is_kept_with_the_signature(client, chain):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models import ExitCheckout, User

    def post_of_zonal(value):
        with SessionLocal() as db:
            db.get(User, zonal).designation = value
            db.commit()

    shown = lambda: client.get(URL, headers=chain["ds"]).json()["rows"][0]["approvals"][0]["designation"]  # noqa: E731
    zonal = client.get("/api/v1/auth/me", headers=chain["zonal"]).json()["id"]
    post_of_zonal("Zonal DQM KENEMA")
    cid = client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=chain["zonal"]).json()["id"]
    approve(client, chain, cid)
    post_of_zonal("Regional Lead EASTERN")
    assert shown() == "Zonal DQM KENEMA"
    with SessionLocal() as db:  # signed before the post was kept
        r = db.get(ExitCheckout, cid)
        r.approvals = r.approvals.replace('"designation": "Zonal DQM KENEMA"', '"designation": ""')
        db.commit()
    assert shown() == "Regional Lead EASTERN"


def test_recipients_carry_the_names_of_the_accounts(client, admin, chain):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models import User

    cid = client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=chain["zonal"]).json()["id"]
    got = lambda: {x["title"]: x["people"] for x in client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain["zonal"]).json()["recipients"]}  # noqa: E731
    assert got() == {"District Statistician (DS)": ["Name of ds"], "National Data Quality Manager": [], "National Field Coordinator": ["Name of nfc"]}  # not the DS of the other district
    with SessionLocal() as db:
        db.get(User, client.get("/api/v1/auth/me", headers=chain["national"]).json()["id"]).designation = "National Data Quality Manager"
        db.get(User, client.get("/api/v1/auth/me", headers=chain["ds"]).json()["id"]).active = False
        db.commit()
    assert got()["District Statistician (DS)"] == [] and len(got()["National Data Quality Manager"]) == 1
    for fmt in ("xlsx", "pdf"):
        assert client.get(f"/api/v1/exit-checkouts/{cid}/export", params={"format": fmt}, headers=chain["zonal"]).status_code == 200


def test_regional_staff_read_the_reports_of_their_region(client, admin, chain, users):  # noqa: F811
    head = "username,password,full_name,role,districts,region,tier,designation\n"
    line = "head.west,Password123,Head West,DISTRICT_STATISTICIAN,WAR,Western,,Regional Head\n"
    send_file = lambda **q: client.post("/api/v1/admin/users/import", params=q, files={"file": ("u.csv", head + line, "text/csv")}, headers=admin).json()  # noqa: E731
    assert send_file()["created"] == 1 and send_file(update=True)["skipped"] == 1
    h = auth(login(client, "head.west", "Password123")["access_token"])
    assert client.post("/api/v1/auth/change-password", json={"current_password": "Password123", "new_password": OWN}, headers=h).status_code == 204
    cid = client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=chain["zonal"]).json()["id"]  # in WAU
    assert names(client, h, payment="ALL") == []
    approve(client, chain, cid)
    assert names(client, h) == ["Fatmata Sesay"] and client.get(f"/api/v1/exit-checkouts/{cid}", headers=h).status_code == 200
    assert names(client, chain["other_ds"]) == []  # a District Statistician of WAR alone: still their own district
    assert post(client, h, cid, "confirm").status_code == 403

    ds_line = lambda: client.get(f"/api/v1/exit-checkouts/{cid}", headers=h).json()["recipients"][0]["people"]  # noqa: E731
    assert ds_line() == ["Name of ds"]  # the district's own comes first
    listed = [u for u in client.get("/api/v1/admin/users", headers=admin).json() if u["username"] == "ds"]
    assert client.post(f"/api/v1/admin/users/{listed[0]['id']}/deactivate", headers=admin).status_code in (200, 204)
    assert ds_line() == ["Head West"]

    # incidents stay with the own district
    from app.db.session import SessionLocal
    from app.models import User
    from app.services.incident_service import district_ids_for as incidents_of
    from app.services.scope import district_ids_for as reports_of

    with SessionLocal() as db:
        u = db.query(User).filter_by(username="head.west").one()
        assert incidents_of(db, u) == [users["war_id"]] and users["wau_id"] in reports_of(db, u)


def test_markup_in_a_name_does_not_break_the_pdf(client, chain):  # noqa: F811
    cid = client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="A & B <b"), headers=chain["zonal"]).json()["id"]
    approve(client, chain, cid)
    for url in (f"{URL}/export", f"/api/v1/exit-checkouts/{cid}/export"):
        assert client.get(url, params={"format": "pdf"}, headers=chain["national"]).status_code == 200


def test_register_corrects_names_on_check_outs(client, admin, chain, users):  # noqa: F811
    """The same person (same PHC code) spelt differently in a later register: the check-outs follow, after a preview."""
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support")))
    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}])
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    approve(client, chain, cid)
    sup = ("Test Supervisor Corrected", "030000001", "PHC2026-000001")
    fixed = register(row(f"{EA1}01", "PHC2026-000009", "Replacement Person", supervisor=sup), row(f"{EA1}02", "PHC2026-000003", "First Support Corrected", supervisor=sup))
    assert send(client, admin, fixed, dry_run=True)["checkouts"] == 1 and "First Support" in names(client, chain["ds"])
    assert send(client, admin, fixed)["checkouts"] == 1
    assert names(client, chain["ds"]) == ["Test Supervisor Corrected", "First Primary", "First Support Corrected"]  # a new person on a post replaces nobody
    assert send(client, admin, fixed)["checkouts"] == 0


def test_tablet_pack(client, admin, chain, users):  # noqa: F811
    """The SA's tablets: the posts come from the register, the Zonal officer fills in the rest, a person returned alone keeps their row."""
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support")))
    people = client.get(f"/api/v1/exit-checkouts/teams/{team}/staff", headers=chain["zonal"]).json()
    assert [p["post"] for p in people][:3] == [SA, f"{EA1}01", f"{EA1}02"]
    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    pack = [{"post": SA, "role": "SUPERVISOR", "serial": "R9-001", "no_password": True, "returned": True}, {"post": f"{EA1}01", "role": "ENUMERATOR", "serial": "R9-002", "no_password": True, "returned": False}, {"post": f"{EA1}02", "role": "ENUMERATOR"}]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}], pack=pack)
    r = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"])
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert [(x["post"], x["serial"], x["no_password"], x["returned"]) for x in r.json()["pack"]] == [(SA, "R9-001", True, True), (f"{EA1}01", "R9-002", True, False), (f"{EA1}02", "", False, False)]
    r = post(client, chain["zonal"], cid, "submit")
    assert r.status_code == 400 and f"{EA1}02" in r.text  # every tablet needs its serial number
    body["pack"][2]["serial"] = "R9-003"
    assert client.put(f"/api/v1/exit-checkouts/{cid}", json=body, headers=chain["zonal"]).status_code == 200
    assert post(client, chain["zonal"], cid, "submit").status_code == 200
    wb = load_workbook(io.BytesIO(client.get(f"/api/v1/exit-checkouts/{cid}/export", params={"format": "xlsx"}, headers=chain["zonal"]).content))
    ws = next(w for w in wb if w.title.startswith("Tablet pack"))
    assert any(row[2] == f"{EA1}02" and row[1] == "Support enum." for row in ws.iter_rows(values_only=True))
    one = next(p for p in client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain["lead"]).json()["staff"] if p["name"] == "First Primary")
    assert post(client, chain["lead"], cid, "return", reason="Tablet", staff=[one["key"]]).status_code == 200
    moved = next(p for p in client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain["lead"]).json()["staff"] if p["name"] == "First Primary")["returned_to"]
    assert [x["post"] for x in client.get(f"/api/v1/exit-checkouts/{moved}", headers=chain["zonal"]).json()["pack"]] == [f"{EA1}01"]


def test_master_payment_list(client, admin, chain, users):  # noqa: F811
    """The list to print: the qualified staff of the district, numbered, with what each did not hand back."""
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support")))
    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    pack = [{"post": SA, "role": "SUPERVISOR", "serial": "R9-001", "returned": True}, {"post": f"{EA1}01", "role": "ENUMERATOR", "serial": "R9-002", "returned": False}, {"post": f"{EA1}02", "role": "ENUMERATOR", "serial": "R9-003", "returned": True}]
    items = [{"item": "TABLET", "returned": True}, {"item": "POWER_SIM", "returned": False, "condition": "lost"}, {"item": "PARADATA", "returned": False}]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}], pack=pack, items=items)
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    for who, step in (("zonal", "submit"), ("lead", "confirm"), ("deputy", "confirm"), ("region", "confirm")):
        assert post(client, chain[who], cid, step).status_code == 200
    rows = {x["name"]: x["comment"] for x in client.get(URL, headers=chain["ds"]).json()["rows"]}
    assert rows == {"Test Supervisor": "Not returned: Power bank, charger and SIM card (lost)", "First Primary": "Not returned: Tablet (serial R9-002)", "First Support": ""}
    r = client.get("/api/v1/exit-checkouts/master-list/export", params={"format": "xlsx"}, headers=chain["ds"])
    assert r.status_code == 200, r.text
    ws = load_workbook(io.BytesIO(r.content)).worksheets[0]
    table = [list(x) for x in ws.iter_rows(min_row=4, values_only=True)]
    assert table[0][:2] == ["No.", "Full name"] and table[0][-1] == "Signature"
    assert [(x[0], x[1], x[7]) for x in table[1:4]] == [(1, "Test Supervisor", "Not returned: Power bank, charger and SIM card (lost)"), (2, "First Primary", "Not returned: Tablet (serial R9-002)"), (3, "First Support", None)]
    assert table[4][1] == "Total: 3 staff" and table[4][7] == "2 with items not returned"
    assert client.get("/api/v1/exit-checkouts/master-list/export", params={"format": "pdf"}, headers=chain["ds"]).status_code == 200
    assert client.get("/api/v1/exit-checkouts/master-list/export", headers=chain["other_ds"]).status_code == 200  # their own district: empty


def test_summary_counts_staff_and_complete_teams(client, admin, chain, users):  # noqa: F811
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support")))
    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    pack = [{"post": SA, "role": "SUPERVISOR", "serial": "R9-001", "returned": True}, {"post": f"{EA1}01", "role": "ENUMERATOR", "serial": "R9-002", "returned": False}]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}], pack=pack, items=[{"item": "TABLET", "returned": True}, {"item": "POWER_SIM", "returned": True}])
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    get = lambda: client.get("/api/v1/exit-checkouts/summary", params={"level": "national"}, headers=chain["national"]).json()["payment_total"]  # noqa: E731
    assert (get()["staff_in_certification"], get()["teams_in_certification"], get()["teams_complete"]) == (0, 0, 0)
    post(client, chain["zonal"], cid, "submit")
    assert (get()["staff_in_certification"], get()["teams_in_certification"], get()["staff_qualified"]) == (3, 1, 0)
    for who in ("lead", "deputy", "region"):
        post(client, chain[who], cid, "confirm")
    t = get()
    assert (t["staff_qualified"], t["staff_in_certification"], t["staff_owing"], t["teams_complete"], t["teams_in_certification"]) == (3, 0, 1, 1, 0) and t["teams"] >= 1
    s = client.get("/api/v1/exit-checkouts/summary", params={"level": "national"}, headers=chain["national"]).json()
    assert sum(x["staff_qualified"] for x in s["payment"]) == 3 and [x["teams_complete"] for x in s["payment"] if x["staff_qualified"]] == [1]
    # the regions table counts the same people: one form, three field staff
    assert (s["totals"]["total"], s["totals"]["supervisors"], s["totals"]["enumerators"], s["totals"]["national_signed"], s["totals"]["cleared"]) == (3, 1, 2, 3, 0)
    client.post(f"/api/v1/exit-checkouts/{cid}/clearance", json={"decision": "NOT_CLEARED", "outstanding_issues": "tablet"}, headers=chain["national"])
    s = client.get("/api/v1/exit-checkouts/summary", params={"level": "national"}, headers=chain["national"]).json()["totals"]
    assert (s["total"], s["not_cleared"], s["cleared"], s["national_signed"]) == (3, 3, 0, 0)  # a refusal is not "cleared"
    assert client.get("/api/v1/exit-checkouts/summary/export", params={"level": "national"}, headers=chain["national"]).status_code == 200


def test_national_dqm_clears_a_district_in_bulk(client, admin, chain, users):  # noqa: F811
    """A sample to read first, then the sample or the whole district; only fully signed check-outs, never one on hold."""
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary")))
    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}])
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    district = client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain["zonal"]).json()["district_id"]
    sample = lambda h=chain["national"]: client.get("/api/v1/exit-checkouts/bulk-clear/sample", params={"district_id": district}, headers=h)  # noqa: E731
    clear = lambda h=chain["national"], **b: client.post("/api/v1/exit-checkouts/bulk-clear", json={"district_id": district, **b}, headers=h)  # noqa: E731
    assert client.get("/api/v1/exit-checkouts/options", headers=chain["national"]).json()["can_bulk_clear"] is True
    assert client.get("/api/v1/exit-checkouts/options", headers=chain["region"]).json()["can_bulk_clear"] is False
    assert sample(chain["region"]).status_code == clear(chain["lead"]).status_code == 403
    post(client, chain["zonal"], cid, "submit")
    assert sample().json()["ready"] == 0 and clear().json()["cleared"] == 0  # still in certification: untouched
    for who in ("lead", "deputy", "region"):
        post(client, chain[who], cid, "confirm")
    s = sample().json()
    assert (s["ready"], s["staff"], [x["id"] for x in s["sample"]]) == (1, 2, [cid])
    assert clear(ids=[999999]).json() == {"cleared": 0, "ids": [], "skipped": 1, "on_hold": 0}
    assert clear().json()["ids"] == [cid]
    r = client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain["national"]).json()
    assert (r["status"], r["decision"], r["payment"]) == ("CLEARED", "CLEARED_PAYMENT", "QUALIFIED") and "National" in r["decided_name"]
    assert sample().json()["ready"] == 0 and clear().json()["cleared"] == 0
