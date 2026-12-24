from datetime import date, timedelta

import pytest

from tests.conftest import auth, login
from tests.test_dqm_reports import users  # noqa: F401  (fixture re-use)


def checkout_body(**over):
    body = {
        "staff_name": "Fatmata Sesay",
        "login_id": "006011",
        "role": "ENUMERATOR",
        "sa_ea_codes": "WAU-SA01 / WAU-SA01-EA01",
        "checklist": [{"n": n, "answer": "YES", "remarks": "Checked" if n == 9 else ""} for n in range(1, 13)],
        "enumerator_conduct": "Diligent",
        "items": [
            {"item": "TABLET", "returned": True, "condition": "Good", "clearance": ""},
            {"item": "POWER_SIM", "returned": False, "condition": "Lost", "clearance": "Deduct"},
            {"item": "SD_CARD", "returned": False, "condition": "Old row", "clearance": ""},
        ],
        "approvals": [{"role": "DISTRICT_FC", "name": "A. Koroma", "comment": "", "signed_on": date.today().isoformat()}],
    }
    body.update(over)
    return body


OWN = "My-own-456"


@pytest.fixture
def chain(client, admin, users):  # noqa: F811
    """Signed-in staff of every step of Western Area Urban, the neighbours, and the readers of approved check-outs."""
    people = {
        "zonal": ("DISTRICT_DQM", "WAU", "", "Zonal"), "lead": ("DISTRICT_DQM", "WAU", "", "District Lead"), "deputy": ("DISTRICT_DQM", "WAU", "", "District Deputy"),
        "other_lead": ("DISTRICT_DQM", "WAR", "", "District Lead"), "region": ("REGIONAL", "", "Western", "Regional"),
        "ds": ("DISTRICT_STATISTICIAN", "WAU", "", ""), "other_ds": ("DISTRICT_STATISTICIAN", "WAR", "", ""), "nfc": ("NATIONAL_FC", "", "", ""),
    }
    text = "username,password,full_name,role,districts,region,tier\n" + "".join(
        f"{n},Password123,Name of {n},{role},{d},{reg},{t}\n" for n, (role, d, reg, t) in people.items() if t != "Zonal"
    )
    r = client.post("/api/v1/admin/users/import", files={"file": ("u.csv", text, "text/csv")}, headers=admin)
    assert r.status_code == 200 and r.json()["errors"] == [], r.text
    out = {"zonal": users["wau"], "national": users["national"], "admin": admin}
    for n in people.keys() - {"zonal"}:
        out[n] = auth(login(client, n, "Password123")["access_token"])
        assert client.post("/api/v1/auth/change-password", json={"current_password": "Password123", "new_password": OWN}, headers=out[n]).status_code == 204
    return out


def post(client, h, cid, what, **body):
    return client.post(f"/api/v1/exit-checkouts/{cid}/{what}", json=body, headers=h)


def approve(client, chain, cid):
    assert post(client, chain["zonal"], cid, "submit").status_code == 200
    for who in ("lead", "deputy", "region"):
        r = post(client, chain[who], cid, "confirm")
        assert r.status_code == 200, r.text
    return r.json()


def test_four_steps_then_the_report_reaches_its_readers(client, chain, users):  # noqa: F811
    c = client.post("/api/v1/exit-checkouts", json=checkout_body(approvals=[{"role": "ZONAL_DQM", "name": "Somebody else", "comment": "All done"}, {"role": "DISTRICT_DQM", "name": "Forged", "signed_by": 1}]), headers=chain["zonal"])
    assert c.status_code == 201, c.text
    c = c.json()
    cid = c["id"]
    assert c["district_id"] == users["wau_id"] and c["status"] == "DRAFT" and len(c["checklist"]) == 12
    assert [(a["role"], a["name"]) for a in c["approvals"]] == [("ZONAL_DQM", "")]  # typed names and signatures are ignored
    assert client.post("/api/v1/exit-checkouts", json=checkout_body(district_id=users["war_id"]), headers=chain["zonal"]).status_code == 403
    half = client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="Half Done", checklist=[{"n": 1, "answer": "YES", "remarks": ""}]), headers=chain["zonal"]).json()
    assert post(client, chain["zonal"], half["id"], "submit").status_code == 400

    # nobody but the Zonal officer certifies, and nobody confirms before that
    for who in ("lead", "deputy", "region", "national", "admin"):
        assert post(client, chain[who], cid, "submit").status_code == 403, who
    assert post(client, chain["lead"], cid, "confirm").status_code == 409
    r = post(client, chain["zonal"], cid, "submit").json()
    assert r["status"] == "SUBMITTED" and r["waiting_for"] == ["DISTRICT_DQM", "DEPUTY_DQM"] and r["can_confirm"] is False
    assert r["approvals"][0]["name"] == "District DQM WAU" and r["approvals"][0]["comment"] == "All done"
    assert client.put(f"/api/v1/exit-checkouts/{cid}", json=checkout_body(), headers=chain["zonal"]).status_code == 409

    # the region waits for both; either of the two may be first; nobody signs twice or for another district
    assert post(client, chain["region"], cid, "confirm").status_code == 409
    assert post(client, chain["other_lead"], cid, "confirm").status_code == 404
    for who in ("zonal", "national", "admin", "ds", "nfc"):
        assert post(client, chain[who], cid, "confirm").status_code in (403, 404), who
    mine = lambda who: [x["my_turn"] for x in client.get("/api/v1/exit-checkouts", headers=chain[who]).json() if x["id"] == cid]  # noqa: E731
    assert mine("lead") == mine("deputy") == [True] and mine("region") == mine("national") == [False]
    r = post(client, chain["deputy"], cid, "confirm", comment="Checked").json()
    assert r["waiting_for"] == ["DISTRICT_DQM"] and mine("deputy") == [False]
    assert post(client, chain["deputy"], cid, "confirm").status_code == 409
    assert post(client, chain["national"], cid, "clearance", decision="CLEARED_PAYMENT").status_code == 409
    assert post(client, chain["lead"], cid, "confirm").json()["waiting_for"] == ["REGIONAL_DQM"]
    for who in ("ds", "nfc"):  # not approved yet: not in their list, not by its address either
        assert client.get("/api/v1/exit-checkouts", headers=chain[who]).json() == []
        assert client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain[who]).status_code == 404
        assert client.get(f"/api/v1/exit-checkouts/{cid}/export", headers=chain[who]).status_code == 404
    r = post(client, chain["region"], cid, "confirm").json()
    assert r["status"] == "NATIONAL_SIGNED" and r["approved_at"] and r["waiting_for"] == []
    assert {a["role"]: a["name"] for a in r["approvals"]} == {"ZONAL_DQM": "District DQM WAU", "DISTRICT_DQM": "Name of lead", "DEPUTY_DQM": "Name of deputy", "REGIONAL_DQM": "Name of region"}

    for who in ("ds", "nfc", "national", "zonal", "lead", "deputy", "region"):
        assert [x["id"] for x in client.get("/api/v1/exit-checkouts", params={"status": "NATIONAL_SIGNED"}, headers=chain[who]).json()] == [cid], who
        for fmt in ("pdf", "xlsx"):
            assert client.get(f"/api/v1/exit-checkouts/{cid}/export", params={"format": fmt}, headers=chain[who]).status_code == 200
    assert client.get(f"/api/v1/exit-checkouts/{cid}", headers=chain["other_ds"]).status_code == 404
    assert client.get("/api/v1/exit-checkouts/summary", params={"level": "national"}, headers=chain["nfc"]).json()["totals"]["total"] == 1  # the draft is not counted
    for who in ("ds", "nfc"):  # read only
        assert client.post("/api/v1/exit-checkouts", json=checkout_body(district_id=users["wau_id"]), headers=chain[who]).status_code == 403
        assert client.request("DELETE", f"/api/v1/exit-checkouts/{cid}", json={"reason": "x"}, headers=chain[who]).status_code == 403
        assert post(client, chain[who], cid, "return", reason="x").status_code == 403

    assert post(client, chain["national"], cid, "clearance", decision="NOT_CLEARED").status_code == 400
    r = post(client, chain["national"], cid, "clearance", decision="CONDITIONAL", outstanding_issues="Replace SD card", deadline=(date.today() - timedelta(days=1)).isoformat())
    assert r.status_code == 200 and r.json()["status"] == "CLEARED" and r.json()["decision"] == "CONDITIONAL"
    assert post(client, chain["national"], cid, "return", reason="late").status_code == 409


def test_return_for_correction_restarts_the_steps(client, chain):
    cid = client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=chain["zonal"]).json()["id"]
    post(client, chain["zonal"], cid, "submit")
    post(client, chain["lead"], cid, "confirm")
    assert post(client, chain["zonal"], cid, "return", reason="oops").status_code == 403
    assert post(client, chain["deputy"], cid, "return", reason=" ").status_code == 400
    r = post(client, chain["deputy"], cid, "return", reason="Recount EA 2").json()
    assert r["status"] == "DRAFT" and r["approvals"] == [] and (r["returned_name"], r["return_reason"]) == ("Name of deputy", "Recount EA 2")
    row = client.get("/api/v1/exit-checkouts", headers=chain["zonal"]).json()[0]
    assert row["returned"] is True and row["my_turn"] is True
    assert client.put(f"/api/v1/exit-checkouts/{cid}", json=checkout_body(), headers=chain["zonal"]).status_code == 200
    r = approve(client, chain, cid)
    assert r["status"] == "NATIONAL_SIGNED" and r["return_reason"] is None
    # an approved one can still be returned, by National DQM only, and then leaves the readers' lists
    assert post(client, chain["lead"], cid, "return", reason="x").status_code == 403
    assert post(client, chain["national"], cid, "return", reason="Wrong SD card").json()["status"] == "DRAFT"
    assert client.get("/api/v1/exit-checkouts", headers=chain["ds"]).json() == []


def test_checkouts_from_before_the_four_steps(client, chain):
    from app.db.session import SessionLocal
    from app.models import CheckoutStatus, ExitCheckout

    ids = [client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name=f"Old {n}"), headers=chain["zonal"]).json()["id"] for n in range(2)]
    old = '[{"role":"DISTRICT_DQM","name":"Typed name","comment":"","signed_on":"2026-11-01"},{"role":"NATIONAL_FC","name":"Old coordinator","comment":"","signed_on":null}]'
    with SessionLocal() as db:
        for cid, status in zip(ids, (CheckoutStatus.SUBMITTED, CheckoutStatus.NATIONAL_SIGNED)):
            r = db.get(ExitCheckout, cid)
            r.status, r.approvals = status, old
        db.commit()
    first = client.get(f"/api/v1/exit-checkouts/{ids[0]}", headers=chain["lead"]).json()
    assert first["waiting_for"] == ["DISTRICT_DQM", "DEPUTY_DQM"] and first["can_confirm"] is True
    r = post(client, chain["lead"], ids[0], "confirm").json()
    assert {a["role"]: a["name"] for a in r["approvals"]} == {"DISTRICT_DQM": "Name of lead", "NATIONAL_FC": "Old coordinator"}
    assert client.get(f"/api/v1/exit-checkouts/{ids[1]}/export", params={"format": "pdf"}, headers=chain["ds"]).status_code == 200


def test_listing_and_summaries(client, users, chain):  # noqa: F811
    a = client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=users["wau"]).json()
    client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="Mohamed Kamara", role="SUPERVISOR", login_id="1961", checklist=[{"n": n, "answer": "NO" if n in (3, 9) else "YES", "remarks": ""} for n in range(1, 13)]), headers=users["wau"])
    client.post("/api/v1/exit-checkouts", json=checkout_body(staff_name="Sorie Koroma"), headers=users["war"])
    approve(client, chain, a["id"])
    client.post(f"/api/v1/exit-checkouts/{a['id']}/clearance", json={"decision": "CLEARED_PAYMENT"}, headers=users["national"])

    assert len(client.get("/api/v1/exit-checkouts", headers=users["wau"]).json()) == 2
    assert len(client.get("/api/v1/exit-checkouts", headers=users["regional"]).json()) == 3
    rows = client.get("/api/v1/exit-checkouts", params={"role": "SUPERVISOR"}, headers=users["national"]).json()
    assert len(rows) == 1 and rows[0]["checklist_no"] == 2 and rows[0]["items_missing"] == 1
    assert len(client.get("/api/v1/exit-checkouts", params={"search": "sorie"}, headers=users["national"]).json()) == 1

    d = client.get("/api/v1/exit-checkouts/summary", params={"level": "district"}, headers=users["wau"]).json()
    assert d["title"] == "Western Area Urban" and d["totals"]["total"] == 1 and d["totals"]["supervisors"] == 0  # a draft is not a check-out yet
    assert d["totals"]["cleared"] == 1 and d["totals"]["cleared_payment"] == 1 and d["totals"]["draft"] == 1
    assert not any(d["totals"]["checklist_no"]) and d["totals"]["items_missing"][2] == 1 and len(d["totals"]["items_missing"]) == 4
    assert d["expected_staff"] == 3  # 1 supervisor + 2 enumerators in the WAU roster

    g = client.get("/api/v1/exit-checkouts/summary", params={"level": "region"}, headers=users["regional"]).json()
    assert {r["label"]: r["total"] for r in g["rows"]} == {"Western Area Urban": 1, "Western Area Rural": 0}
    assert g["totals"]["total"] == 1 and g["totals"]["draft"] == 2 and g["expected_staff"] == 5

    assert client.get("/api/v1/exit-checkouts/summary", params={"level": "national"}, headers=users["regional"]).status_code == 403
    n = client.get("/api/v1/exit-checkouts/summary", params={"level": "national"}, headers=users["national"]).json()
    assert n["unit_label"] == "Region" and n["rows"][0]["label"] == "Western" and n["rows"][0]["total"] == 1
    assert [x["label"] for x in n["districts"]] == ["Western Area Rural", "Western Area Urban"]
    for fmt in ("pdf", "xlsx"):
        assert client.get("/api/v1/exit-checkouts/summary/export", params={"level": "national", "format": fmt}, headers=users["national"]).status_code == 200


def full(**no):
    """A complete checklist; full(n3="remark") answers No to item 3 with that remark."""
    wrong = {int(k[1:]): v for k, v in no.items()}
    return [{"n": n, "answer": "NO" if n in wrong else "YES", "remarks": wrong.get(n, "")} for n in range(1, 13)]


def test_checklist_per_ticked_ea(client, users, geo):  # noqa: F811
    wau, war = geo["teams"]["WAU-SA01"]["id"], geo["teams"]["WAR-SA01"]["id"]
    eas = client.get(f"/api/v1/exit-checkouts/teams/{wau}/eas", headers=users["wau"]).json()
    assert len(eas) == 2 and eas[0]["enumerator"]
    one, two = (e["code"] for e in eas)
    assert client.get(f"/api/v1/exit-checkouts/teams/{war}/eas", headers=users["wau"]).status_code == 404

    body = checkout_body(team_id=wau, checklist=[], sa_ea_codes=None, ea_checklists=[{"code": two, "checklist": full(n3="recount")}, {"code": one, "checklist": full()[:11]}])
    c = client.post("/api/v1/exit-checkouts", json=body, headers=users["wau"])
    assert c.status_code == 201, c.text
    c = c.json()
    assert [e["code"] for e in c["ea_checklists"]] == [one, two] and c["sa_ea_codes"] == f"{one}, {two}"
    overall = {r["n"]: r for r in c["checklist"]}
    assert overall[1]["answer"] == "YES" and overall[3] == {"n": 3, "answer": "NO", "remarks": f"{two}: recount"} and overall[12]["answer"] is None
    r = client.post(f"/api/v1/exit-checkouts/{c['id']}/submit", headers=users["wau"])
    assert r.status_code == 400 and one in r.json()["detail"] and "12" in r.json()["detail"]

    body["ea_checklists"][1]["checklist"] = full()
    assert client.put(f"/api/v1/exit-checkouts/{c['id']}", json=body, headers=users["wau"]).status_code == 200
    assert client.post(f"/api/v1/exit-checkouts/{c['id']}/submit", headers=users["wau"]).status_code == 200
    assert client.get("/api/v1/exit-checkouts", headers=users["wau"]).json()[0]["checklist_no"] == 1
    for fmt in ("pdf", "xlsx"):
        r = client.get(f"/api/v1/exit-checkouts/{c['id']}/export", params={"format": fmt}, headers=users["wau"])
        assert r.status_code == 200
    import io

    from openpyxl import load_workbook
    names = load_workbook(io.BytesIO(r.content)).sheetnames
    assert sum(n.startswith("B. EA") for n in names) == 2

    for bad in ({"team_id": None}, {"ea_checklists": [{"code": "nope", "checklist": []}]}, {"ea_checklists": [{"code": one}, {"code": one}]}):
        assert client.post("/api/v1/exit-checkouts", json={**body, **bad}, headers=users["wau"]).status_code == 400
