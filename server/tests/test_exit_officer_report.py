"""The Field Monitor and Zonal DQM payment report: the SAs assigned to each officer, completed and pending, by district."""

import io

from openpyxl import Workbook, load_workbook

from tests.test_dqm_reports import users  # noqa: F401
from tests.test_exit_checkouts import approve, chain, checkout_body, post  # noqa: F401
from tests.test_staff_register import EA1, SA, frame, send

URL = "/api/v1/exit-checkouts/officer-report"


def test_officer_report(client, admin, chain, users):  # noqa: F811
    team = frame(client, admin, users)
    wb = Workbook()
    ws = wb.active
    ws.append(["Region", "District", "Chiefdom", "Locality", "SA code", "EA code", "EA name", "Enumerator type", "Post", "Enumerator PHC code", "Enumerator", "Enumerator phone", "Supervisor", "Supervisor phone", "Field Monitor", "FM phone"])
    ws.append(["Western", "Western Urban", "West", "Here", SA, EA1, "An EA", "Primary", f"{EA1}01", "PHC2026-000002", "First Primary", "030000002", "Test Supervisor", "030000001", "Test Monitor", "030000009"])
    buf = io.BytesIO()
    wb.save(buf)
    send(client, admin, buf.getvalue())
    text = "username,password,full_name,role,districts,region,chiefdoms,tier,designation\nzone8,Password123,Zone Eight,DISTRICT_DQM,WAU,Western,52908,Zonal,Zonal DQM WA URBAN\n"
    r = client.post("/api/v1/admin/users/import", files={"file": ("u.csv", text, "text/csv")}, headers=admin)
    assert r.status_code == 200 and r.json()["errors"] == [], r.text

    def get(kind, h=None, **q):
        r = client.get(URL, params={"kind": kind, **q}, headers=h or chain["national"])
        assert r.status_code == 200, r.text
        return r.json()

    for kind, name in (("monitor", "Test Monitor"), ("zonal", "Zone Eight")):
        rep = get(kind)
        x = next(x for x in rep["rows"] if x["name"] == name)
        assert (x["sas"], x["completed"], x["pending"], x["status"], x["district"]) == (1, 0, 1, "NOT_STARTED", "Western Area Urban"), x
        assert rep["officers"] >= 1 and rep["qualified"] == 0 and rep["total"]["not_submitted"] == rep["total"]["sas"]
        assert [s["state"] for s in rep["sas"] if s["officer"] == name] == ["NOT_SUBMITTED"]

    full = [{"n": i, "answer": "YES", "remarks": ""} for i in range(1, 13)]
    body = checkout_body(team_id=team, role="SUPERVISOR", staff_name="Test Supervisor", login_id="PHC2026-000001", checklist=[], ea_checklists=[{"code": EA1, "checklist": full}])
    cid = client.post("/api/v1/exit-checkouts", json=body, headers=chain["zonal"]).json()["id"]
    assert next(x for x in get("monitor")["rows"] if x["name"] == "Test Monitor")["status"] == "NOT_STARTED"  # a draft is not submitted
    assert post(client, chain["zonal"], cid, "submit").status_code == 200
    x = next(x for x in get("monitor")["rows"] if x["name"] == "Test Monitor")
    assert (x["in_certification"], x["pending"], x["status"]) == (1, 1, "IN_PROGRESS")
    for who in ("lead", "deputy", "region"):
        assert post(client, chain[who], cid, "confirm").status_code == 200

    for kind, name in (("monitor", "Test Monitor"), ("zonal", "Zone Eight")):
        rep = get(kind)
        x = next(x for x in rep["rows"] if x["name"] == name)
        assert (x["sas"], x["completed"], x["pending"], x["percent"], x["status"]) == (1, 1, 0, 100, "QUALIFIED"), x
        d = next(d for d in rep["districts"] if d["district"] == "Western Area Urban")
        assert (d["completed"], d["qualified"], d["pending"]) == (1, 1, d["sas"] - 1) and rep["qualified"] == 1
        nobody = [x for x in rep["rows"] if not x["assigned"] and x["district"] == d["district"]]  # SAs without an officer are still accounted for
        assert sum(x["sas"] for x in nobody) == d["sas"] - 1
        s = next(s for s in rep["sas"] if s["officer"] == name)
        assert (s["state"], s["checkout_id"], s["supervisor"]) == ("COMPLETED", cid, "Test Supervisor") and s["approved_at"]
    assert get("monitor", search="nobody at all")["rows"] == [] and "Test Monitor" not in [x["name"] for x in get("monitor", chain["other_lead"])["rows"]]  # another district sees nothing of this one
    assert [x["name"] for x in get("monitor", chain["ds"])["rows"] if x["assigned"]] == ["Test Monitor"]

    r = client.get(f"{URL}/export", params={"kind": "monitor"}, headers=chain["national"])
    assert r.status_code == 200, r.text
    book = load_workbook(io.BytesIO(r.content))
    assert book.sheetnames == ["By district", "Field Monitors", "SAs"]
    cells = [[c for c in row] for row in book["Field Monitors"].iter_rows(values_only=True)]
    assert any("Test Monitor" in row and "Qualified for payment" in row for row in cells)
    assert client.get(f"{URL}/export", params={"kind": "zonal", "format": "pdf"}, headers=chain["national"]).content[:4] == b"%PDF"
