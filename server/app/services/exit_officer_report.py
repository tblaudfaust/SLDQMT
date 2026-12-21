"""Payment report for Field Monitors and Zonal DQM officers: every SA assigned to an officer, with the state of its
check-out. An SA counts as completed once the supervisor's check-out carries all four signatures and nothing holds it."""

from datetime import datetime, timezone

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import District, ExitCheckout, Region, StaffRole, Supervisor, Team, User, UserScope
from app.models.exit_checkout import CheckoutStatus
from app.models.user import Role
from app.services import exit_staff, report_service
from app.services.scope import chiefdom_codes_for, district_ids_for, in_chiefdoms

COMPLETED, ON_HOLD, IN_CERTIFICATION, NOT_SUBMITTED = "COMPLETED", "ON_HOLD", "IN_CERTIFICATION", "NOT_SUBMITTED"
SA_NAMES = {COMPLETED: "Completed", ON_HOLD: "On hold", IN_CERTIFICATION: "In certification", NOT_SUBMITTED: "Not submitted"}
_RANK = {COMPLETED: 3, ON_HOLD: 2, IN_CERTIFICATION: 1, NOT_SUBMITTED: 0}
_OF = {exit_staff.QUALIFIED: COMPLETED, exit_staff.ON_HOLD: ON_HOLD, exit_staff.IN_CERTIFICATION: IN_CERTIFICATION}
KINDS = {"monitor": "Field Monitors", "zonal": "Zonal DQM"}
QUALIFIED, IN_PROGRESS, NOT_STARTED = "QUALIFIED", "IN_PROGRESS", "NOT_STARTED"
OFFICER_NAMES = {QUALIFIED: "Qualified for payment", IN_PROGRESS: "Pending", NOT_STARTED: "Not started"}


class Counts(BaseModel):
    sas: int = 0
    completed: int = 0
    on_hold: int = 0
    in_certification: int = 0
    not_submitted: int = 0
    pending: int = 0  # every SA that is not completed
    percent: float = 0


class OfficerRow(Counts):
    name: str
    phone: str | None = None
    designation: str | None = None
    region: str
    district: str
    district_id: int
    chiefdoms: str
    status: str  # QUALIFIED when every assigned SA is completed
    assigned: bool = True  # False for the line that gathers the SAs nobody is assigned to


class DistrictRow(Counts):
    region: str
    district: str
    district_id: int
    officers: int = 0
    qualified: int = 0
    in_progress: int = 0
    not_started: int = 0


class SaRow(BaseModel):
    region: str
    district: str
    chiefdom: str
    sa_code: str
    sa_name: str
    supervisor: str
    officer: str
    phone: str | None = None
    state: str
    approved_at: datetime | None = None
    checkout_id: int | None = None


class OfficerReport(BaseModel):
    kind: str
    title: str
    total: Counts
    officers: int
    qualified: int
    districts: list[DistrictRow]
    rows: list[OfficerRow]
    sas: list[SaRow]


def _count(states: list[str]) -> dict:
    n = {k: sum(1 for s in states if s == k) for k in SA_NAMES}
    return {
        "sas": len(states), "completed": n[COMPLETED], "on_hold": n[ON_HOLD], "in_certification": n[IN_CERTIFICATION], "not_submitted": n[NOT_SUBMITTED],
        "pending": len(states) - n[COMPLETED], "percent": round(100 * n[COMPLETED] / len(states), 1) if states else 0,
    }


def _status(c: dict) -> str:
    return QUALIFIED if c["sas"] and c["completed"] == c["sas"] else IN_PROGRESS if c["completed"] or c["on_hold"] or c["in_certification"] else NOT_STARTED


def build(db: Session, user: User, kind: str, district_id: int | None = None, region_id: int | None = None, search: str | None = None) -> OfficerReport:
    districts = {d.id: d for d in db.execute(select(District)).scalars()}
    regions = {r.id: r for r in db.execute(select(Region)).scalars()}
    q = select(Team).where(Team.active.is_(True))
    scope = district_ids_for(db, user)
    if scope is not None:
        q = q.where(Team.district_id.in_(scope))
    own = chiefdom_codes_for(user)
    if own is not None:
        q = q.where(in_chiefdoms(Team.code, own))
    if district_id:
        q = q.where(Team.district_id == district_id)
    if region_id:
        q = q.where(Team.district_id.in_([d.id for d in districts.values() if d.region_id == region_id]))
    teams = db.execute(q.order_by(Team.code)).scalars().all()
    ids = {t.id for t in teams}

    # the state of an SA is that of its supervisor's check-out; the furthest one when there are several
    state: dict[int, tuple[str, ExitCheckout | None]] = {}
    found = select(ExitCheckout).where(ExitCheckout.deleted_at.is_(None), ExitCheckout.role == StaffRole.SUPERVISOR, ExitCheckout.split_from.is_(None), ExitCheckout.team_id.is_not(None))
    if district_id or region_id or scope is not None:
        found = found.where(ExitCheckout.district_id.in_({t.district_id for t in teams}))
    for r in db.execute(found.order_by(ExitCheckout.id)).scalars():
        if r.team_id not in ids:
            continue
        s = _OF.get(exit_staff.payment(r) or "", NOT_SUBMITTED) if r.status != CheckoutStatus.DRAFT else NOT_SUBMITTED
        if r.team_id not in state or _RANK[s] >= _RANK[state[r.team_id][0]]:
            state[r.team_id] = (s, r)
    supervisors: dict[int, str] = {}
    for team_id, name in db.execute(select(Supervisor.team_id, Supervisor.name).where(Supervisor.active.is_(True)).order_by(Supervisor.id)):
        supervisors[team_id] = name

    # who is assigned to each SA: (name, phone, designation) per officer
    people: dict[int, list[tuple[str, str | None, str | None]]] = {t.id: [] for t in teams}
    if kind == "monitor":
        for t in teams:
            if t.field_monitor:
                people[t.id].append((t.field_monitor, t.field_monitor_phone, "Field Monitor"))
    else:
        zonal = db.execute(
            select(User).options(selectinload(User.scopes)).where(User.role == Role.DISTRICT_DQM, User.active.is_(True), User.id.in_(select(UserScope.user_id).where(UserScope.chiefdom_code.is_not(None)))).order_by(User.full_name)
        ).scalars().all()
        by_chiefdom: dict[str, list[tuple[str, str | None, str | None]]] = {}
        for u in zonal:
            for code in {s.chiefdom_code for s in u.scopes if s.chiefdom_code}:
                by_chiefdom.setdefault(code, []).append((u.full_name, u.phone, u.designation or "Zonal DQM"))
        for t in teams:
            people[t.id] = list(by_chiefdom.get(t.code[:5], []))

    nobody = (f"No {'Field Monitor' if kind == 'monitor' else 'Zonal DQM'} assigned", None, None)
    groups: dict[tuple, list[Team]] = {}
    sas: list[SaRow] = []
    needle = (search or "").strip().lower()
    for t in teams:
        d = districts[t.district_id]
        s, r = state.get(t.id, (NOT_SUBMITTED, None))
        for p in people[t.id] or [nobody]:
            if needle and needle not in " ".join(str(x or "") for x in (p[0], p[1], t.code, t.name, t.chiefdom, supervisors.get(t.id))).lower():
                continue
            groups.setdefault((t.district_id, *p), []).append(t)
            sas.append(SaRow(
                region=regions[d.region_id].name if d.region_id in regions else "", district=d.name, chiefdom=t.chiefdom or "", sa_code=t.code, sa_name=t.name, supervisor=supervisors.get(t.id) or "",
                officer=p[0], phone=p[1], state=s, approved_at=r.approved_at if r is not None and s == COMPLETED else None, checkout_id=r.id if r is not None else None,
            ))

    rows: list[OfficerRow] = []
    for (did, name, phone, designation), mine in groups.items():
        d = districts[did]
        c = _count([state.get(t.id, (NOT_SUBMITTED, None))[0] for t in mine])
        rows.append(OfficerRow(
            **c, name=name, phone=phone, designation=designation, region=regions[d.region_id].name if d.region_id in regions else "", district=d.name, district_id=did,
            chiefdoms=", ".join(sorted({t.chiefdom for t in mine if t.chiefdom})), status=_status(c), assigned=(name, phone, designation) != nobody,
        ))
    rows.sort(key=lambda x: (x.region, x.district, not x.assigned, x.name))

    shown = {(x.district, x.sa_code): x.state for x in sas}  # an SA with two officers counts once in the district totals
    by_district: list[DistrictRow] = []
    for did in sorted({x.district_id for x in rows}, key=lambda i: (regions[districts[i].region_id].name if districts[i].region_id in regions else "", districts[i].name)):
        d = districts[did]
        mine = [x for x in rows if x.district_id == did and x.assigned]
        by_district.append(DistrictRow(
            **_count([s for (name, _), s in shown.items() if name == d.name]), region=regions[d.region_id].name if d.region_id in regions else "", district=d.name, district_id=did,
            officers=len(mine), qualified=sum(1 for x in mine if x.status == QUALIFIED), in_progress=sum(1 for x in mine if x.status == IN_PROGRESS), not_started=sum(1 for x in mine if x.status == NOT_STARTED),
        ))
    real = [x for x in rows if x.assigned]
    return OfficerReport(
        kind=kind, title=f"{KINDS[kind]} payment report", total=Counts(**_count(list(shown.values()))), officers=len(real), qualified=sum(1 for x in real if x.status == QUALIFIED),
        districts=by_district, rows=rows, sas=sas,
    )


def export(db: Session, user: User, kind: str, **filters) -> report_service.Report:
    rep = build(db, user, kind, **filters)
    who = "Field Monitor" if kind == "monitor" else "Zonal DQM"

    def day(v: datetime | None) -> str:
        return v.strftime("%Y-%m-%d") if v else ""

    def counts(x: Counts) -> list:
        return [x.sas, x.completed, x.pending, x.in_certification, x.on_hold, x.not_submitted, x.percent]

    head = ["SAs assigned", "Completed", "Pending", "In certification", "On hold", "Not submitted", "% completed"]
    t = rep.total
    sheets = [
        report_service.Sheet("By district", ["Region", "District", f"{who}s", "Qualified for payment", "Pending", "Not started", *head], [
            *[[x.region, x.district, x.officers, x.qualified, x.in_progress, x.not_started, *counts(x)] for x in rep.districts],
            ["Total", "", rep.officers, rep.qualified, sum(x.in_progress for x in rep.districts), sum(x.not_started for x in rep.districts), *counts(t)],
        ], landscape=True),
        report_service.Sheet(f"{who}s", ["Region", "District", who, "Phone number", "Designation", "Chiefdom(s)", *head, "Status"], [
            [x.region, x.district, x.name, x.phone, x.designation, x.chiefdoms, *counts(x), OFFICER_NAMES[x.status] if x.assigned else ""] for x in rep.rows
        ], landscape=True),
        report_service.Sheet("SAs", ["Region", "District", "Chiefdom", "SA code", "SA name", "Supervisor", who, "Phone number", "Status", "Approved on"], [
            [x.region, x.district, x.chiefdom, x.sa_code, x.sa_name, x.supervisor, x.officer, x.phone, SA_NAMES[x.state], day(x.approved_at)] for x in rep.sas
        ], landscape=True),
    ]
    text = f"{rep.officers} {who}s, {rep.qualified} qualified for payment; {t.sas} SAs, {t.completed} completed, {t.pending} pending"
    return report_service.Report(kind="exit_officers", title=rep.title, sheets=sheets, generated_at=datetime.now(timezone.utc), filters=text)
