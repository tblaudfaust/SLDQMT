"""Cleaning the practice data: class accounts, check-outs, reports, errors, incidents and demo reports go;
real accounts (District DQM included), frames, incident SA codes and the audit trail stay."""

from sqlalchemy import func, select

from app.db import session as session_module
from app.models import AuditLog, Device, ExitCheckout, MeKpiReport, SyncLog, Team, User
from app.models.incident import Incident, IncidentSaCode, IncidentUpdate
from app.services import me_kpi_demo, tot_practice
from tests.test_dqm_reports import report_body, users  # noqa: F401
from tests.test_exit_checkouts import checkout_body
from tests.test_incidents import incident
from tests.test_tot_practice import _workbook

URL = "/api/v1/admin/practice-data"


def test_clean_removes_practice_and_keeps_the_rest(client, admin, geo, users, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tot_practice, "WORKBOOK", _workbook(tmp_path))
    assert client.post("/api/v1/admin/reference/practice", json={"dqm_password": "DqmClass2026", "fm_password": "FmClass2026"}, headers=admin).status_code == 200
    client.put("/api/v1/incidents/sa-codes", json=[{"sa_code": "000000000100", "district": "Western Area Urban", "team_code": "WAU-SA01"}], headers=admin)
    assert client.post("/api/v1/public/incidents", json=incident(sa_code="000000000100", reporter_name="Mohamed Kamara", reporter_phone="076111111", reporter_code="SUP-0412")).status_code == 200
    assert client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=users["wau"]).status_code == 201
    assert client.post("/api/v1/dqm-reports", json=report_body(), headers=users["wau"]).status_code == 201
    with session_module.SessionLocal() as db:
        me_kpi_demo.seed_demo(db, force=True)
        ids = {u.username: u.id for u in db.execute(select(User)).scalars()}
        for dev, name in (("d-class", "fm-wau-h1-01"), ("d-real", "national")):
            db.add(Device(id=dev, user_id=ids[name], model="Tab")); db.flush()
            db.add(SyncLog(device_id=dev, user_id=ids[name]))
        db.commit()
        before = db.execute(select(func.count()).select_from(User)).scalar_one()
        sas = db.execute(select(func.count()).select_from(Team)).scalar_one()

    assert client.get(URL, headers=users["national"]).status_code == 403
    seen = client.get(URL, headers=admin).json()
    demo = seen.pop("demo_reports")
    assert demo > 0 and seen == {"practice_accounts": 3, "practice_sas": 3, "exit_checkouts": 1, "dqm_reports": 1, "errors": 0, "incidents": 1}
    seen["demo_reports"] = demo
    assert client.post(f"{URL}/clean", json={"confirm": "DELETE", "seen": seen}, headers=users["national"]).status_code == 403
    assert client.post(f"{URL}/clean", json={"confirm": "yes", "seen": seen}, headers=admin).status_code == 400
    assert client.post(f"{URL}/clean", json={"confirm": "DELETE", "seen": {**seen, "incidents": 0}}, headers=admin).status_code == 409
    assert client.get(URL, headers=admin).json() == seen  # nothing was deleted by the refused calls

    r = client.post(f"{URL}/clean", json={"confirm": "DELETE", "seen": seen}, headers=admin)
    assert r.status_code == 200 and r.json()["tablets"] == 1 and r.json()["accounts_kept"] == 0, r.text
    assert set(client.get(URL, headers=admin).json().values()) == {0}
    with session_module.SessionLocal() as db:
        n = lambda m: db.execute(select(func.count()).select_from(m)).scalar_one()  # noqa: E731
        assert [n(m) for m in (ExitCheckout, Incident, IncidentUpdate, MeKpiReport)] == [0, 0, 0, 0]
        assert n(User) == before - 3 and n(Team) == sas and n(IncidentSaCode) == 1
        assert db.execute(select(SyncLog.device_id)).scalars().all() == ["d-real"] == db.execute(select(Device.id)).scalars().all()
        assert db.execute(select(AuditLog).where(AuditLog.action == "practice.clean")).scalar_one().user_id is not None
    # real staff carry on working, numbering starts again
    assert client.post("/api/v1/exit-checkouts", json=checkout_body(), headers=users["wau"]).status_code == 201
    again = client.post("/api/v1/public/incidents", json=incident(sa_code="000000000100", reporter_name="Mohamed Kamara", reporter_phone="076111111", reporter_code="SUP-0412")).json()
    assert again["number"].endswith("-0001")
