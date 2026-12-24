"""Access by tier: National = country, Regional = region, District Lead / Deputy = district, Zonal = one chiefdom."""

from datetime import date

import pytest

from tests.conftest import auth, login

PW = "Password123"
OWN = "My-own-456"
FRAME = (
    "Region,District Code,District,SA Code,SA Name,Chiefdom,Supervisor,Enumerator,EA Code\n"
    "Southern,41,Bo,41101001,SA one,Badjia,Sup A,Enum A,411010120012\n"
    "Southern,41,Bo,41102001,SA two,Bagbo,Sup B,Enum B,411020120012\n"
    "Southern,42,Bonthe,42101001,SA three,Bendu-Cha,Sup C,Enum C,421010120012\n"
    "Eastern,11,Kailahun,11901001,SA four,Dea,Sup D,Enum D,119010120012\n"
)
HEAD = "username,password,full_name,phone,role,districts,region,chiefdoms,tier,designation\n"
USERS = HEAD + (
    f"nat,{PW},National One,,NATIONAL_DQM,,,,National,National Super User\n"
    f"reg,{PW},Regional South,,REGIONAL,,Southern,,Regional,Regional Lead SOUTHERN\n"
    f"lead,{PW},Lead Bo,,DISTRICT_DQM,Bo,Southern,,District Lead,District Lead BO\n"
    f"deputy,{PW},Deputy Bo,,DISTRICT_DQM,Bo,Southern,,District Deputy,Deputy Lead BO\n"
    f"z1,{PW},Zonal Badjia,,DISTRICT_DQM,Bo,Southern,41101,Zonal,Zonal DQM BO\n"
    f"z2,{PW},Zonal Bagbo,,DISTRICT_DQM,Bo,Southern,41102,Zonal,Zonal DQM BO\n"
    f"zbt,{PW},Zonal Bendu,,DISTRICT_DQM,Bonthe,Southern,42101,Zonal,Zonal DQM BONTHE\n"
    f"zka,{PW},Zonal Dea,,DISTRICT_DQM,Kailahun,Eastern,11901,Zonal,Zonal DQM KAILAHUN\n"
)
ZONAL = ("z1", "z2", "zbt", "zka")


def upload(client, admin, text, **params):
    r = client.post("/api/v1/admin/users/import", files={"file": ("u.csv", text, "text/csv")}, params=params, headers=admin)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def staff(client, admin):
    r = client.post("/api/v1/admin/reference/import", files={"file": ("sa.csv", FRAME, "text/csv")}, headers=admin)
    assert r.status_code == 200, r.text
    res = upload(client, admin, USERS)
    assert res["created"] == 8 and res["errors"] == []
    out = {u: auth(login(client, u, PW)["access_token"]) for u in ("nat", "reg", "lead", "deputy", *ZONAL)}
    for h in out.values():
        assert client.post("/api/v1/auth/change-password", json={"current_password": PW, "new_password": OWN}, headers=h).status_code == 204
    return out


def test_default_password_must_be_replaced_by_a_complex_one(client, admin):
    upload(client, admin, HEAD + "john.jones,StartHere,John Jones,,NATIONAL_DQM,,,,National,National Super User\n")
    d = login(client, "John.Jones", "StartHere")
    h = auth(d["access_token"])
    assert d["user"]["must_change_password"] is True
    r = client.get("/api/v1/dqm-reports", headers=h)
    assert r.status_code == 403 and r.json()["detail"] == "Change your password first"
    assert client.get("/api/v1/auth/me", headers=h).status_code == 200
    for weak in ("Sh0rt-a", "alllower-123", "ALLUPPER-123", "NoNumber-here", "NoSymbol123", "StartHere-1", "StartHere"):
        assert client.post("/api/v1/auth/change-password", json={"current_password": "StartHere", "new_password": weak}, headers=h).status_code in (400, 422), weak
    assert client.post("/api/v1/auth/change-password", json={"current_password": "StartHere", "new_password": OWN}, headers=h).status_code == 204
    assert client.get("/api/v1/dqm-reports", headers=h).status_code == 200
    assert login(client, "john.jones", OWN)["user"]["must_change_password"] is False


def report(client, h, **over):
    r = client.post("/api/v1/dqm-reports", json={"report_date": date.today().isoformat(), "period": "ENUMERATION", "day_number": 1, "reinterviews_received": 1, **over}, headers=h)
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_each_tier_sees_its_area_of_the_daily_reports(client, staff):
    ids = {u: report(client, staff[u]) for u in ("lead", *ZONAL)}
    assert ids["z1"]["chiefdom"] == "Badjia" and ids["lead"]["chiefdom"] is None
    want = {"nat": set(ids), "reg": {"lead", "z1", "z2", "zbt"}, "lead": {"lead", "z1", "z2"}, "deputy": {"lead", "z1", "z2"}, **{z: {z} for z in ZONAL}}
    for who, expected in want.items():
        rows = client.get("/api/v1/dqm-reports", headers=staff[who]).json()
        assert {r["id"] for r in rows} == {ids[k]["id"] for k in expected}, who
        for k, rep in ids.items():
            for url in (f"/api/v1/dqm-reports/{rep['id']}", f"/api/v1/dqm-reports/{rep['id']}/export?format=xlsx"):
                assert client.get(url, headers=staff[who]).status_code == (200 if k in expected else 404), (who, k, url)
    a = client.get("/api/v1/dqm-reports/analytics?level=district", headers=staff["z1"])
    assert a.status_code == 200 and a.json()["totals"]["reports"] == 1
    assert client.get("/api/v1/dqm-reports/analytics?level=district", headers=staff["lead"]).json()["totals"]["reports"] == 3
    assert client.get("/api/v1/dqm-reports/analytics?level=national", headers=staff["z1"]).status_code == 403
    region = client.get("/api/v1/admin/reference/regions", headers=staff["nat"]).json()
    south = next(x["id"] for x in region if x["name"] == "Southern")
    assert client.get(f"/api/v1/dqm-reports/summary?level=region&region_id={south}", headers=staff["z1"]).json()["totals"]["reports"] == 1


def test_a_replacement_zonal_officer_sees_the_chiefdoms_earlier_reports(client, admin, staff):
    old = report(client, staff["z1"])
    upload(client, admin, HEAD + f"z1b,{PW},New Badjia,,DISTRICT_DQM,Bo,,41101,Zonal,Zonal DQM BO\n")
    h = auth(login(client, "z1b", PW)["access_token"])
    assert client.post("/api/v1/auth/change-password", json={"current_password": PW, "new_password": OWN}, headers=h).status_code == 204
    assert [r["id"] for r in client.get("/api/v1/dqm-reports", headers=h).json()] == [old["id"]]
    assert client.put(f"/api/v1/dqm-reports/{old['id']}", json={"report_date": date.today().isoformat(), "period": "ENUMERATION", "day_number": 2}, headers=h).status_code == 403


def test_sas_and_checkouts_follow_the_chiefdom(client, staff):
    teams = {t["code"]: t["id"] for t in client.get("/api/v1/admin/reference/teams", headers=staff["nat"]).json()}
    assert len(teams) == 4
    for url in ("teams", "workload"):
        assert [t["code"] for t in client.get(f"/api/v1/admin/reference/{url}", headers=staff["z1"]).json()] == ["41101001"]
        assert len(client.get(f"/api/v1/admin/reference/{url}", headers=staff["lead"]).json()) == 2
    body = {"staff_name": "Enum B", "role": "ENUMERATOR", "team_id": teams["41102001"]}
    assert client.post("/api/v1/exit-checkouts", json=body, headers=staff["z1"]).status_code == 403
    made = client.post("/api/v1/exit-checkouts", json=body, headers=staff["z2"])
    assert made.status_code in (200, 201), made.text
    cid = made.json()["id"]
    typed = client.post("/api/v1/exit-checkouts", json={"staff_name": "Enum A", "role": "ENUMERATOR", "sa_ea_codes": "x, 411010120012"}, headers=staff["lead"]).json()["id"]
    seen = {w: {r["id"] for r in client.get("/api/v1/exit-checkouts", headers=staff[w]).json()} for w in ("z1", "z2", "lead", "zbt")}
    assert seen == {"z1": {typed}, "z2": {cid}, "lead": {cid, typed}, "zbt": set()}
    assert client.get(f"/api/v1/exit-checkouts/{cid}", headers=staff["z1"]).status_code == 404
    s = client.get("/api/v1/exit-checkouts/summary?level=district", headers=staff["z1"]).json()
    assert s["totals"]["draft"] == 1 and s["totals"]["total"] == 0 and s["expected_staff"] == 2  # only their own draft


def test_import_refuses_rows_that_would_open_too_much(client, admin, staff):
    res = upload(client, admin, HEAD + (
        f"a1,{PW},No code,,DISTRICT_DQM,Bo,,,Zonal,\n"
        f"a2,{PW},Wrong district,,DISTRICT_DQM,Bo,,42101,Zonal,\n"
        f"a3,{PW},Wrong role,,REGIONAL,,Southern,41101,Zonal,\n"
        f"a4,{PW},Not a code,,DISTRICT_DQM,Bo,,411,Zonal,\n"
    ))
    assert res["created"] == 0 and len(res["errors"]) == 4


def test_update_changes_area_but_not_password_and_editing_keeps_the_chiefdom(client, admin, staff):
    row = HEAD + "z1,Different999,Zonal Moved,077000000,DISTRICT_DQM,Bo,Southern,41102,Zonal,Zonal DQM BO\n"
    assert upload(client, admin, row)["skipped"] == 1
    res = upload(client, admin, row, update="true")
    assert (res["updated"], res["created"]) == (1, 0)
    assert upload(client, admin, row, update="true")["updated"] == 0  # repeating the file changes nothing
    me = login(client, "z1", OWN)["user"]
    assert me["full_name"] == "Zonal Moved" and [s["chiefdom"] for s in me["scopes"]] == ["Bagbo"] and me["tier"] == "Zonal"
    assert upload(client, admin, HEAD + f"admin,{PW},Taken over,,DISTRICT_DQM,Bo,,,,\n", update="true")["skipped"] == 1
    body = {"full_name": "Renamed", "district_ids": [s["district_id"] for s in me["scopes"]], "region_ids": []}
    r = client.patch(f"/api/v1/admin/users/{me['id']}", json=body, headers=admin)
    assert r.status_code == 200 and [s["chiefdom_code"] for s in r.json()["scopes"]] == ["41102"]
    assert client.patch(f"/api/v1/admin/users/{me['id']}", json={**body, "chiefdom_codes": ["42101"]}, headers=admin).status_code == 400
    assert [s["chiefdom_code"] for s in client.patch(f"/api/v1/admin/users/{me['id']}", json={**body, "chiefdom_codes": []}, headers=admin).json()["scopes"]] == [None]
