"""The live staff register: names, phones and login IDs on the supervisors and enumerators of the frame."""
import io

from openpyxl import Workbook

from tests.test_dqm_reports import users  # noqa: F401  (fixture re-use)

HEAD = ["Region", "District", "Chiefdom", "Locality", "SA code", "EA code", "EA name", "Enumerator type", "Post", "Enumerator PHC code", "Enumerator name", "Enumerator phone", "Supervisor name", "Supervisor phone", "Supervisor PHC code"]
SA, EA1, EA2 = "529080110200", "5290810055", "5290810056"


def register(*people):
    wb = Workbook()
    ws = wb.active
    ws.title = "All enumerators"
    ws.append(["Enumerators and supervisors"])
    ws.append(["Live staff register"])
    ws.append([])
    ws.append(HEAD)
    for p in people:
        ws.append(p)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def row(post, login, name, sa=SA, supervisor=("Test Supervisor", "030000001", "PHC2026-000001")):
    return ["Western", "Western Urban", "West", "Here", sa, post[:10], "An EA", "Primary", post, login, name, "030000002", *supervisor]


def frame(client, admin, users):  # noqa: F811
    csv = (
        "District Code,District,SA Code,SA Name,Supervisor Code,Sup ID,Enumerator Code,Enum ID,EA Code,Pop EA Code\n"
        f"WAU,Western Area Urban,52908011,Wilberforce,77,{SA},000901,{EA1}01,529080110012,{EA1}\n"
        f"WAU,Western Area Urban,52908011,Wilberforce,77,{SA},000902,{EA2}01,529080110022,{EA2}\n"
    )
    r = client.post("/api/v1/admin/reference/import", files={"file": ("sa.csv", csv, "text/csv")}, headers=admin)
    assert r.status_code == 200, r.text
    return next(t["id"] for t in client.get("/api/v1/admin/reference/teams", headers=admin).json() if t["code"] == "52908011")


def send(client, admin, content, **params):
    r = client.post("/api/v1/admin/reference/import", params=params, files={"file": ("register.xlsx", content)}, headers=admin)
    assert r.status_code == 200, r.text
    return r.json()


def test_register_updates_people_and_never_geography(client, admin, users):  # noqa: F811
    team = frame(client, admin, users)
    teams = len(client.get("/api/v1/admin/reference/teams", headers=admin).json())
    districts = len(client.get("/api/v1/admin/reference/districts", headers=admin).json())
    people = lambda: client.get(f"/api/v1/exit-checkouts/teams/{team}/staff", headers=users["wau"]).json()  # noqa: E731
    assert {p["name"] for p in people()} == {"Supervisor 77", "Enumerator 000901", "Enumerator 000902"}

    content = register(
        row(f"{EA1}01", "PHC2026-000002", "First  Primary"), row(f"{EA1}02", "PHC2026-000003", "First Support"),
        row("999999999901", "PHC2026-000004", "Lost Person", sa="999999990100"),
    )
    preview = send(client, admin, content, dry_run=True)
    assert preview["updated"] == 2 and preview["enumerators"] == 1 and any("999999990100" in w for w in preview["warnings"])
    assert people()[0]["name"] == "Supervisor 77"  # a preview saves nothing

    send(client, admin, content)
    got = people()
    assert got[0] == {"role": "SUPERVISOR", "name": "Test Supervisor", "login_id": "PHC2026-000001", "ea_code": None, "post": SA}
    assert [(p["name"], p["login_id"], p["ea_code"]) for p in got[1:]] == [
        ("First Primary", "PHC2026-000002", EA1), ("First Support", "PHC2026-000003", EA1), ("Enumerator 000902", None, EA2)]
    again = send(client, admin, content)
    assert again["updated"] == 0 and again["enumerators"] == 0
    # an SA without a supervisor, or a blank cell, never wipes a stored name
    send(client, admin, register(row(f"{EA1}01", "", "First Primary", supervisor=("(no supervisor on register)", None, None))))
    assert people()[0]["name"] == "Test Supervisor" and people()[1]["login_id"] == "PHC2026-000002"
    assert len(client.get("/api/v1/admin/reference/teams", headers=admin).json()) == teams
    assert len(client.get("/api/v1/admin/reference/districts", headers=admin).json()) == districts


def test_staff_lists_follow_the_area(client, admin, users):  # noqa: F811
    team = frame(client, admin, users)
    assert client.get(f"/api/v1/exit-checkouts/teams/{team}/staff", headers=users["war"]).status_code == 404
    for kind in ("supervisors", "enumerators", "eas"):
        assert any(x["team_id"] == team for x in client.get(f"/api/v1/admin/reference/{kind}", headers=users["wau"]).json())
        assert not any(x["team_id"] == team for x in client.get(f"/api/v1/admin/reference/{kind}", headers=users["war"]).json())


def test_all_staff_file_with_field_monitor(client, admin, users):  # noqa: F811
    """The all-staff workbook: headings on row 3, 'Enumerator' and 'Supervisor' for the names, no supervisor PHC code,
    and the Field Monitor of the team with a phone."""
    team = frame(client, admin, users)
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary")))  # the supervisor's PHC code is stored
    wb = Workbook()
    ws = wb.active
    ws.append(["Supervisors and their enumerators"])
    ws.append(["Staff from the live staff register"])
    ws.append(["Region", "District", "Chiefdom", "Locality", "SA code", "EA code", "EA name", "Enumerator type", "Post", "Enumerator PHC code", "Enumerator", "Enumerator phone", "Supervisor", "Supervisor phone", "Field Monitor", "FM phone", "Has data"])
    ws.append(["Western", "Western Urban", "West", "Here", SA, EA1, "An EA", "Primary", f"{EA1}01", "PHC2026-000002", "Renamed Primary", "030000002", "Renamed Supervisor", "030000001", "Test Monitor", "030000009", "Yes"])
    buf = io.BytesIO()
    wb.save(buf)
    out = send(client, admin, buf.getvalue())
    assert out["rows"] == 1 and out["updated"] == 3, out
    t = next(t for t in client.get("/api/v1/admin/reference/teams", headers=admin).json() if t["id"] == team)
    assert (t["field_monitor"], t["field_monitor_phone"]) == ("Test Monitor", "030000009")
    staff = client.get(f"/api/v1/exit-checkouts/teams/{team}/staff", headers=admin).json()
    assert [(p["name"], p["login_id"]) for p in staff][:2] == [("Renamed Supervisor", "PHC2026-000001"), ("Renamed Primary", "PHC2026-000002")]  # the PHC code is kept
    send(client, admin, register(row(f"{EA1}01", "PHC2026-000002", "First Primary")))  # a file without the monitor columns leaves the monitor
    t = next(t for t in client.get("/api/v1/admin/reference/teams", headers=admin).json() if t["id"] == team)
    assert t["field_monitor"] == "Test Monitor"
