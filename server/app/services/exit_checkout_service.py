"""Field Exit Protocol check-outs: CRUD, workflow, listing, summaries, export."""

import json
import math
import random
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import CheckoutStatus, ClearanceDecision, District, EnumerationArea, Enumerator, ExitCheckout, Region, StaffRole, Supervisor, Team, User, UserScope
from app.models.user import Role
from app.schemas.exit_checkout import (
    APPROVALS,
    CHECKLIST,
    DECISIONS,
    ITEM_CODES,
    ITEMS,
    OLD_APPROVALS,
    RECIPIENTS,
    Recipient,
    ApprovalRow,
    ChecklistRow,
    CheckoutIn,
    CheckoutListRow,
    CheckoutOut,
    ClearanceIn,
    EaChecklist,
    ExitSummary,
    ExitSummaryRow,
    PaymentSummaryRow,
    ItemRow,
    PackRow,
    StaffReport,
    StaffReportRow,
    TeamEa,
    TeamStaff,
)
from app.core.config import settings
from app.services import exit_staff, report_service
from app.services.permission_service import effective_permissions
from app.services.scope import assigned_team_ids_for, chiefdom_codes_for, district_ids_for, in_chiefdoms

JSON_FIELDS = {"checklist": ChecklistRow, "ea_checklists": EaChecklist, "items": ItemRow, "pack": PackRow, "approvals": ApprovalRow}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _loads(text: str | None, model) -> list:
    try:
        rows = [model.model_validate(x) for x in json.loads(text or "[]")]
        return [x for x in rows if x.item in ITEM_CODES] if model is ItemRow else rows
    except (ValueError, TypeError):
        return []


def _geo(db: Session):
    return (
        {d.id: d for d in db.execute(select(District)).scalars()},
        {r.id: r for r in db.execute(select(Region)).scalars()},
        {t.id: t for t in db.execute(select(Team)).scalars()},
    )


APPROVED = (CheckoutStatus.NATIONAL_SIGNED, CheckoutStatus.CLEARED)
STEP_NAMES = dict(APPROVALS)


def step_of(user: User) -> str | None:
    """The one step of the certification an account can sign. District DQM accounts without a tier are SA-level officers."""
    if user.role == Role.REGIONAL:
        return "REGIONAL_DQM"
    if user.role == Role.DISTRICT_DQM:
        return {"District Lead": "DISTRICT_DQM", "District Deputy": "DEPUTY_DQM"}.get(user.tier or "", "ZONAL_DQM")
    return None


def waiting_for(r: ExitCheckout) -> list[str]:
    """The steps that can sign a certified check-out now."""
    if r.status != CheckoutStatus.SUBMITTED or r.deleted_at is not None:
        return []
    signed = {a.role for a in _loads(r.approvals, ApprovalRow) if a.signed_by}
    return [s for s in ("DISTRICT_DQM", "DEPUTY_DQM") if s not in signed] or ["REGIONAL_DQM"]


def _may_return(r: ExitCheckout, user: User, perms: set[str]) -> bool:
    if r.deleted_at is not None:
        return False
    if r.status == CheckoutStatus.SUBMITTED and "exit_checkouts.confirm" in perms and step_of(user) in ("DISTRICT_DQM", "DEPUTY_DQM", "REGIONAL_DQM"):
        return True
    return r.status in (CheckoutStatus.SUBMITTED, CheckoutStatus.NATIONAL_SIGNED) and "exit_checkouts.sign" in perms


def _certified(db: Session, r: ExitCheckout) -> list[dict]:
    """The staff on a certified check-out, each with their own payment status."""
    people = exit_staff.covered(db, [r])[r.id]
    no = {exit_staff.key(p) for p in exit_staff.with_a_no(r, people)}
    moved = {p["returned_to"] for p in people if p.get("returned_to")}
    own = {s.id: exit_staff.payment(s) for s in db.execute(select(ExitCheckout).where(ExitCheckout.id.in_(moved))).scalars()} if moved else {}
    return [{**p, "key": (k := exit_staff.key(p)), "has_no": k in no, "payment": own.get(p["returned_to"]) if p.get("returned_to") else exit_staff.person_payment(r, k in no)} for p in people]


def recipients(db: Session, d: District | None) -> list[Recipient]:
    """Who the approved report is for. The names are those of the active accounts holding the post: the District
    Statistician of this district, the National Field Coordinator, and the National DQM account with that designation."""
    active = select(User.full_name).where(User.active.is_(True)).order_by(User.full_name)
    ds = active.where(User.role == Role.DISTRICT_STATISTICIAN)
    own = ds.where(User.id.in_(select(UserScope.user_id).where(UserScope.district_id == d.id))) if d else ds.where(False)
    if d and db.execute(own).first() is None:  # a district without one of its own: the regional head
        own = ds.where(User.id.in_(select(UserScope.user_id).where(UserScope.region_id == d.region_id)))
    names = (
        own,
        active.where(User.role == Role.NATIONAL_DQM, func.lower(User.designation) == RECIPIENTS[1].lower()),
        active.where(User.role == Role.NATIONAL_FC),
    )
    return [Recipient(title=t, people=db.execute(q).scalars().all()) for t, q in zip(RECIPIENTS, names)]


def to_out(db: Session, r: ExitCheckout, user: User | None = None, geo=None) -> CheckoutOut:
    districts, regions, teams = geo or _geo(db)
    d = districts.get(r.district_id)
    reg = regions.get(d.region_id) if d else None
    t = teams.get(r.team_id) if r.team_id else None
    data = {c.key: getattr(r, c.key) for c in r.__table__.columns}
    for f, model in JSON_FIELDS.items():
        data[f] = _loads(getattr(r, f), model)
    _with_posts(db, data["approvals"])
    data.update(district=d.name if d else "", region_id=reg.id if reg else None, region=reg.name if reg else "", team=f"{t.code} {t.name}" if t else None, waiting_for=waiting_for(r),
                staff=_certified(db, r) if r.status != CheckoutStatus.DRAFT else [], payment=exit_staff.payment(r), recipients=recipients(db, d))
    if user is not None:
        perms = effective_permissions(db, user)
        data.update(can_confirm="exit_checkouts.confirm" in perms and step_of(user) in data["waiting_for"], can_return=_may_return(r, user, perms))
    return CheckoutOut.model_validate(data)


def _need(perms: set[str], code: str) -> None:
    if code not in perms:
        raise HTTPException(403, f"You do not have the right: {code}")


def resolve_district(db: Session, user: User, requested: int | None) -> int:
    scope = district_ids_for(db, user)
    if user.role == Role.DISTRICT_DQM:
        if not scope:
            raise HTTPException(403, "Your account has no district assigned")
        if requested is not None and requested not in scope:
            raise HTTPException(403, "You can only check out staff of your own district")
        return requested if requested is not None else scope[0]
    if requested is None:
        raise HTTPException(400, "district_id is required")
    if scope is not None and requested not in scope:
        raise HTTPException(403, "District outside your scope")
    if db.get(District, requested) is None:
        raise HTTPException(404, "District not found")
    return requested


def _visible(db: Session, user: User):
    """A Zonal officer sees the check-outs of their own chiefdom (by SA, or by the codes typed on the
    form) and any they wrote; the readers of approved check-outs (District Statistician, National Field
    Coordinator) see those only. None = no extra limit."""
    limits = []
    if "exit_checkouts.view" not in effective_permissions(db, user):
        limits.append(and_(ExitCheckout.status.in_(APPROVED), ExitCheckout.deleted_at.is_(None)))
    codes = chiefdom_codes_for(user)
    if codes is not None:
        typed = [ExitCheckout.sa_ea_codes.like(f"%{sep}{c}%") for c in codes for sep in (" ", ",", ";", "/")]
        limits.append(or_(
            ExitCheckout.created_by == user.id,
            ExitCheckout.team_id.in_(select(Team.id).where(in_chiefdoms(Team.code, codes))),
            in_chiefdoms(ExitCheckout.sa_ea_codes, codes), *typed,
        ))
    return and_(*limits) if limits else None


def get_in_scope(db: Session, user: User, checkout_id: int) -> ExitCheckout:
    r = db.get(ExitCheckout, checkout_id)
    scope = district_ids_for(db, user)
    if r is None or (scope is not None and r.district_id not in scope):
        raise HTTPException(404, "Check-out not found in your scope")
    visible = _visible(db, user)
    if visible is not None and db.execute(select(ExitCheckout.id).where(ExitCheckout.id == r.id, visible)).first() is None:
        raise HTTPException(404, "Check-out not found in your scope")
    return r


def _old_rows(r: ExitCheckout) -> list[ApprovalRow]:
    return [a for a in _loads(r.approvals, ApprovalRow) if a.role in dict(OLD_APPROVALS)]


def _set_approvals(r: ExitCheckout, rows: list[ApprovalRow]) -> None:
    r.approvals = json.dumps([a.model_dump(mode="json") for a in rows])


def _signature(user: User, step: str, comment: str | None) -> ApprovalRow:
    return ApprovalRow(role=step, name=user.full_name, comment=(comment or "").strip(), signed_on=date.today(), signed_by=user.id, designation=user.designation or STEP_NAMES[step])


def _with_posts(db: Session, rows: list[ApprovalRow]) -> None:
    """Signatures from before the designation was kept with them: the officer's post now, or the step they signed."""
    old = [a for a in rows if a.signed_by and not a.designation]
    if old:
        posts = dict(db.execute(select(User.id, User.designation).where(User.id.in_({a.signed_by for a in old}))).all())
        for a in old:
            a.designation = posts.get(a.signed_by) or STEP_NAMES.get(a.role, "")


def _apply(r: ExitCheckout, body: CheckoutIn, district_id: int) -> None:
    if body.team_id is not None and (r.team_id != body.team_id):
        r.team_id = body.team_id
    if body.team_id is None:
        r.team_id = None
    data = body.model_dump(exclude={"district_id", "team_id", "approvals"})
    # nobody signs by typing a name: the form only carries the Zonal officer's comment
    comment = next((a.comment for a in body.approvals if a.role == "ZONAL_DQM"), "")
    _set_approvals(r, [*([ApprovalRow(role="ZONAL_DQM", comment=comment)] if comment else []), *_old_rows(r)])
    for f in JSON_FIELDS.keys() - {"approvals"}:
        data[f] = json.dumps([row.model_dump(mode="json") for row in getattr(body, f)])
    for k, v in data.items():
        setattr(r, k, v)
    r.district_id = district_id


def _check_team(db: Session, user: User, team_id: int | None, district_id: int) -> None:
    if team_id is None:
        return
    t = db.get(Team, team_id)
    if t is None or t.district_id != district_id:
        raise HTTPException(400, "Team does not belong to this district")
    codes = chiefdom_codes_for(user)
    if codes is not None and t.code[:5] not in codes:
        raise HTTPException(403, "You can only check out staff of your own chiefdom")


def _need_team(db: Session, user: User, team_id: int) -> None:
    t = db.get(Team, team_id)
    scope = district_ids_for(db, user)
    codes = chiefdom_codes_for(user)
    if t is None or (scope is not None and t.district_id not in scope) or (codes is not None and t.code[:5] not in codes):
        raise HTTPException(404, "Team not found in your scope")


def team_staff(db: Session, user: User, team_id: int) -> list[TeamStaff]:
    """The supervisor and the enumerators (primary and support) of one SA, to fill in section A."""
    _need_team(db, user, team_id)
    return [TeamStaff.model_validate(p) for p in exit_staff.register(db, {team_id})[team_id]]


def team_eas(db: Session, user: User, team_id: int) -> list[TeamEa]:
    """The EAs of one SA, for the tick boxes on the form."""
    _need_team(db, user, team_id)
    rows = db.execute(
        select(EnumerationArea, Enumerator.name).outerjoin(Enumerator, Enumerator.id == EnumerationArea.enumerator_id)
        .where(EnumerationArea.team_id == team_id, EnumerationArea.active.is_(True)).order_by(EnumerationArea.code)
    ).all()
    return [TeamEa(code=ea.pop_ea_code or ea.code, name=ea.name or ea.locality or "", enumerator=enumerator) for ea, enumerator in rows]


def _with_eas(db: Session, user: User, body: CheckoutIn, stored: ExitCheckout | None = None) -> CheckoutIn:
    """Check the ticked EAs against the team and work out the overall checklist from theirs: a requirement
    is No when any EA says No, Yes when every EA says Yes, and open otherwise."""
    if not body.ea_checklists:
        return body
    if body.team_id is None:
        raise HTTPException(400, "Choose the team (supervisory area) of the EAs")
    known = {e.code: e.name for e in team_eas(db, user, body.team_id)}
    if stored is not None and stored.team_id == body.team_id:  # an EA retired from the frame stays on its check-out
        known = {e.code: e.name for e in _loads(stored.ea_checklists, EaChecklist)} | known
    codes = [e.code for e in body.ea_checklists]
    if len(set(codes)) != len(codes):
        raise HTTPException(400, "An EA is listed twice")
    wrong = [c for c in codes if c not in known]
    if wrong:
        raise HTTPException(400, f"Not an EA of this team: {', '.join(wrong)}")
    eas = [e.model_copy(update={"name": known[e.code]}) for e in sorted(body.ea_checklists, key=lambda e: e.code)]
    overall = []
    for n, _ in CHECKLIST:
        rows = [(e.code, next((c for c in e.checklist if c.n == n), None)) for e in eas]
        answers = [c.answer if c else None for _, c in rows]
        answer = "NO" if "NO" in answers else "YES" if all(a == "YES" for a in answers) else None
        overall.append(ChecklistRow(n=n, answer=answer, remarks="; ".join(f"{code}: {c.remarks.strip()}" for code, c in rows if c and c.remarks.strip())))
    return body.model_copy(update={"ea_checklists": eas, "checklist": overall, "sa_ea_codes": ", ".join(e.code for e in eas)})


def create(db: Session, user: User, perms: set[str], body: CheckoutIn) -> ExitCheckout:
    _need(perms, "exit_checkouts.create")
    district_id = resolve_district(db, user, body.district_id)
    _check_team(db, user, body.team_id, district_id)
    body = _with_eas(db, user, body)
    r = ExitCheckout(created_by=user.id, status=CheckoutStatus.DRAFT, district_id=district_id, staff_name=body.staff_name, role=body.role)
    _apply(r, body, district_id)
    db.add(r)
    db.commit()
    db.refresh(r)
    return r


def update(db: Session, user: User, perms: set[str], checkout_id: int, body: CheckoutIn) -> ExitCheckout:
    _need(perms, "exit_checkouts.edit")
    r = get_in_scope(db, user, checkout_id)
    if r.deleted_at is not None:
        raise HTTPException(409, "This check-out is deleted; restore it first")
    if r.status != CheckoutStatus.DRAFT:  # the signatures stand for what was signed
        raise HTTPException(409, "A certified check-out can only be edited after it is returned for correction")
    if body.district_id not in (None, r.district_id):
        raise HTTPException(400, "district cannot be changed")
    _check_team(db, user, body.team_id, r.district_id)
    body = _with_eas(db, user, body, r)
    _apply(r, body, r.district_id)
    db.commit()
    db.refresh(r)
    return r


def _no_serial(r: ExitCheckout) -> list[str]:
    """The posts of the tablet pack whose serial number is not filled in."""
    return [x.post for x in _loads(r.pack, PackRow) if not x.serial.strip()]


def submit(db: Session, user: User, perms: set[str], checkout_id: int) -> ExitCheckout:
    _need(perms, "exit_checkouts.submit")
    if step_of(user) != "ZONAL_DQM":
        raise HTTPException(403, "The Zonal Data Quality Manager certifies the check-out first")
    r = get_in_scope(db, user, checkout_id)
    if r.deleted_at is not None:
        raise HTTPException(409, "This check-out is deleted")
    if r.status != CheckoutStatus.DRAFT:
        raise HTTPException(409, "Already submitted")
    for e in _loads(r.ea_checklists, EaChecklist):
        blank = [n for n, _ in CHECKLIST if not any(c.n == n and c.answer for c in e.checklist)]
        if blank:
            raise HTTPException(400, f"EA {e.code}: answer Yes or No for checklist item(s) {', '.join(map(str, blank))} before submitting")
    missing = [n for n, _ in CHECKLIST if not any(c.n == n and c.answer for c in _loads(r.checklist, ChecklistRow))]
    if missing:
        raise HTTPException(400, f"Answer Yes or No for checklist item(s) {', '.join(map(str, missing))} before submitting")
    if _no_serial(r):
        raise HTTPException(400, f"Type the tablet serial number for: {', '.join(_no_serial(r))}")
    r.status = CheckoutStatus.SUBMITTED
    r.submitted_by = user.id
    r.submitted_at = _now()
    r.returned_name = r.returned_at = r.return_reason = None
    comment = next((a.comment for a in _loads(r.approvals, ApprovalRow) if a.role == "ZONAL_DQM"), "")
    _set_approvals(r, [_signature(user, "ZONAL_DQM", comment), *_old_rows(r)])
    exit_staff.freeze(db, r)
    db.commit()
    db.refresh(r)
    return r


def _locked(db: Session, user: User, checkout_id: int) -> ExitCheckout:
    """The District DQM and the Deputy may sign at the same moment: one after the other, so neither signature is lost."""
    get_in_scope(db, user, checkout_id)
    r = db.execute(select(ExitCheckout).where(ExitCheckout.id == checkout_id).with_for_update().execution_options(populate_existing=True)).scalar_one()
    if r.deleted_at is not None:
        raise HTTPException(409, "This check-out is deleted")
    return r


def confirm(db: Session, user: User, perms: set[str], checkout_id: int, comment: str | None) -> ExitCheckout:
    _need(perms, "exit_checkouts.confirm")
    step = step_of(user)
    if step not in ("DISTRICT_DQM", "DEPUTY_DQM", "REGIONAL_DQM"):
        raise HTTPException(403, "Only the District DQM, the Deputy and the Regional DQM confirm a check-out")
    r = _locked(db, user, checkout_id)
    if r.status == CheckoutStatus.DRAFT:
        raise HTTPException(409, "The Zonal Data Quality Manager has not certified this check-out yet")
    rows = _loads(r.approvals, ApprovalRow)
    if r.status != CheckoutStatus.SUBMITTED or any(a.role == step and a.signed_by for a in rows):
        raise HTTPException(409, "Already confirmed")
    pending = waiting_for(r)
    if step not in pending:
        raise HTTPException(409, f"Waiting for: {', '.join(STEP_NAMES[p] for p in pending)}")
    no = exit_staff.with_a_no(r, exit_staff.covered(db, [r])[r.id])
    if no:
        raise HTTPException(409, f"The checklist has a No for: {', '.join(p['name'] for p in no)}. Return them for correction before signing")
    if _no_serial(r):
        raise HTTPException(409, f"The tablet serial number is missing for: {', '.join(_no_serial(r))}. Return the check-out for correction before signing")
    _set_approvals(r, [a for a in rows if a.role != step] + [_signature(user, step, comment)])
    if step == "REGIONAL_DQM":  # the last step: the District Statistician and the National Field Coordinator see it from now on
        r.status = CheckoutStatus.NATIONAL_SIGNED
        r.approved_at = _now()
    db.commit()
    db.refresh(r)
    return r


def _split(db: Session, r: ExitCheckout, p: dict, user: User, reason: str) -> ExitCheckout:
    """A draft of their own for one person returned for correction, with the answers given so far."""
    supervisor = p["role"] == StaffRole.SUPERVISOR.value
    eas = [e for e in _loads(r.ea_checklists, EaChecklist) if supervisor or e.code == p["ea_code"]]
    one = eas[0] if len(eas) == 1 and not supervisor else None
    mine = {x.code for x in eas}
    pack = [x for x in _loads(r.pack, PackRow) if supervisor or (x.role == StaffRole.ENUMERATOR and (x.post == p["post"] if p.get("post") else x.post[:10] in mine))]
    s = ExitCheckout(
        district_id=r.district_id, team_id=r.team_id, status=CheckoutStatus.DRAFT, staff_name=p["name"], login_id=p["login_id"], role=StaffRole(p["role"]),
        sa_ea_codes=p["ea_code"] or r.sa_ea_codes, checklist=json.dumps([c.model_dump(mode="json") for c in one.checklist]) if one else r.checklist,
        ea_checklists=json.dumps([e.model_dump(mode="json") for e in eas]), items=r.items if supervisor else "[]", pack=json.dumps([x.model_dump(mode="json") for x in pack]), supervisor_conduct=r.supervisor_conduct if supervisor else None,
        approvals="[]", created_by=r.created_by, split_from=r.id, returned_name=user.full_name, returned_at=_now(), return_reason=reason,
    )
    db.add(s)
    db.flush()
    return s


def send_back(db: Session, user: User, perms: set[str], checkout_id: int, reason: str, staff: list[str] | None = None) -> ExitCheckout:
    """Return a certified check-out to draft: it is corrected and goes through every step again. With `staff`, only
    those people are returned, each on a draft of their own; the signatures stay for the others."""
    r = _locked(db, user, checkout_id)
    if not _may_return(r, user, perms):
        raise HTTPException(409 if r.status in (CheckoutStatus.DRAFT, CheckoutStatus.CLEARED) else 403, "This check-out cannot be returned by you at this stage")
    if not reason.strip():
        raise HTTPException(400, "Say what must be corrected")
    if staff is not None:
        if not r.staff:
            exit_staff.freeze(db, r)
        people = json.loads(r.staff)
        left = [p for p in people if not p.get("returned_to")]
        chosen = [p for p in left if exit_staff.key(p) in staff]
        if not chosen or len(chosen) != len(set(staff)):
            raise HTTPException(409, "The staff list has changed: reload the page and choose again")
        if len(chosen) < len(left):
            for p in chosen:
                p["returned_to"] = _split(db, r, p, user, reason.strip()).id
            r.staff = json.dumps(people)
            db.commit()
            db.refresh(r)
            return r
    _set_approvals(r, _old_rows(r))
    r.status = CheckoutStatus.DRAFT
    r.submitted_by = r.submitted_at = r.approved_at = r.staff = None
    r.returned_name, r.returned_at, r.return_reason = user.full_name, _now(), reason.strip()
    db.commit()
    db.refresh(r)
    return r


def clearance(db: Session, user: User, perms: set[str], checkout_id: int, body: ClearanceIn) -> ExitCheckout:
    _need(perms, "exit_checkouts.clear")
    r = get_in_scope(db, user, checkout_id)
    if r.deleted_at is not None:
        raise HTTPException(409, "This check-out is deleted")
    if r.status not in APPROVED:
        raise HTTPException(409, "Every step of the certification must be signed before the decision")
    if body.decision in (ClearanceDecision.CONDITIONAL, ClearanceDecision.NOT_CLEARED) and not (body.outstanding_issues or "").strip():
        raise HTTPException(400, "State the outstanding issues or conditions")
    r.decision = body.decision
    r.outstanding_issues = body.outstanding_issues
    r.deadline = body.deadline
    r.decided_name = body.decided_name or "Director, Data Science Division"
    r.decided_by = user.id
    r.decided_at = _now()
    r.status = CheckoutStatus.CLEARED
    db.commit()
    db.refresh(r)
    return r


def may_bulk_clear(user: User, perms: set[str]) -> bool:
    return "exit_checkouts.clear" in perms and user.role in (Role.NATIONAL_DQM, Role.ADMIN)


def _to_clear(db: Session, user: User, perms: set[str], district_id: int) -> tuple[list[ExitCheckout], int]:
    """The check-outs of a district that carry all four signatures and no decision yet, and how many more are on
    hold (a No in the checklist): those are decided one by one, never in bulk."""
    if not may_bulk_clear(user, perms):
        raise HTTPException(403, "Bulk clearance is for the National Data Quality Manager")
    districts, _, _ = _geo(db)
    if district_id not in districts:
        raise HTTPException(404, "District not found")
    q = _scoped_query(db, user, districts, district_id, None).where(ExitCheckout.deleted_at.is_(None), ExitCheckout.status == CheckoutStatus.NATIONAL_SIGNED, ExitCheckout.decision.is_(None))
    rows = list(db.execute(q.order_by(ExitCheckout.id)).scalars())
    ready = [r for r in rows if exit_staff.payment(r) == exit_staff.QUALIFIED]
    return ready, len(rows) - len(ready)


def clear_sample(db: Session, user: User, perms: set[str], district_id: int, percent: int) -> dict:
    """A random sample of the district's check-outs ready for clearance, for the National DQM to read first."""
    ready, held = _to_clear(db, user, perms, district_id)
    _, _, teams = _geo(db)
    picked = sorted(random.sample(ready, min(len(ready), max(1, math.ceil(len(ready) * percent / 100)))), key=lambda r: r.id) if ready else []
    people = exit_staff.covered(db, ready)
    return {
        "ready": len(ready), "on_hold": held, "staff": sum(len([p for p in people[r.id] if not p.get("returned_to")]) for r in ready),
        "sample": [{"id": r.id, "staff_name": r.staff_name, "role": r.role.value, "team": f"{t.code} {t.name}" if (t := teams.get(r.team_id)) else None,
                    "staff": len([p for p in people[r.id] if not p.get("returned_to")]), "approved_at": r.approved_at} for r in picked],
    }


def bulk_clear(db: Session, user: User, perms: set[str], district_id: int, ids: list[int] | None) -> dict:
    """Cleared for final payment: the listed check-outs of the district, or all that are ready when none is listed."""
    ready, held = _to_clear(db, user, perms, district_id)
    chosen = [r for r in ready if ids is None or r.id in set(ids)]
    now = _now()
    for r in chosen:
        r.decision = ClearanceDecision.CLEARED_PAYMENT
        r.outstanding_issues = r.deadline = None
        r.decided_name = f"{user.full_name}, {user.designation or 'National Data Quality Manager'}"
        r.decided_by = user.id
        r.decided_at = now
        r.status = CheckoutStatus.CLEARED
    db.commit()
    return {"cleared": len(chosen), "ids": [r.id for r in chosen], "skipped": (len(ids) - len(chosen)) if ids is not None else 0, "on_hold": held}


def delete(db: Session, user: User, perms: set[str], checkout_id: int, reason: str) -> ExitCheckout:
    _need(perms, "exit_checkouts.delete")
    r = get_in_scope(db, user, checkout_id)
    if r.deleted_at is not None:
        raise HTTPException(409, "Already deleted")
    if not reason.strip():
        raise HTTPException(400, "A reason is required")
    r.deleted_at = _now()
    r.deleted_by = user.id
    r.delete_reason = reason.strip()
    db.commit()
    db.refresh(r)
    return r


def restore(db: Session, user: User, perms: set[str], checkout_id: int) -> ExitCheckout:
    _need(perms, "exit_checkouts.delete")
    r = get_in_scope(db, user, checkout_id)
    if r.deleted_at is None:
        raise HTTPException(409, "Not deleted")
    r.deleted_at = None
    r.deleted_by = None
    r.delete_reason = None
    db.commit()
    db.refresh(r)
    return r


def _scoped_query(db: Session, user: User, districts: dict, district_id: int | None, region_id: int | None):
    scope = district_ids_for(db, user)
    q = select(ExitCheckout)
    if scope is not None:
        q = q.where(ExitCheckout.district_id.in_(scope))
    visible = _visible(db, user)
    if visible is not None:
        q = q.where(visible)
    if district_id:
        q = q.where(ExitCheckout.district_id == district_id)
    if region_id:
        q = q.where(ExitCheckout.district_id.in_([d.id for d in districts.values() if d.region_id == region_id]))
    return q


def list_checkouts(db: Session, user: User, district_id: int | None, region_id: int | None, role: StaffRole | None, status: CheckoutStatus | None, decision: ClearanceDecision | None, search: str | None, deleted: bool = False) -> list[CheckoutListRow]:
    districts, regions, teams = _geo(db)
    q = _scoped_query(db, user, districts, district_id, region_id).order_by(ExitCheckout.updated_at.desc())
    q = q.where(ExitCheckout.deleted_at.is_not(None)) if deleted else q.where(ExitCheckout.deleted_at.is_(None))
    if role:
        q = q.where(ExitCheckout.role == role)
    if status:
        q = q.where(ExitCheckout.status == status)
    if decision:
        q = q.where(ExitCheckout.decision == decision)
    if search:
        like = f"%{search}%"
        q = q.where(ExitCheckout.staff_name.ilike(like) | ExitCheckout.login_id.ilike(like) | ExitCheckout.sa_ea_codes.ilike(like))
    out = []
    mine = step_of(user) if "exit_checkouts.confirm" in effective_permissions(db, user) else None
    for r in db.execute(q).scalars():
        d = districts.get(r.district_id)
        t = teams.get(r.team_id) if r.team_id else None
        out.append(
            CheckoutListRow(
                id=r.id, district_id=r.district_id, district=d.name if d else "", region=regions[d.region_id].name if d and d.region_id in regions else "",
                team=f"{t.code} {t.name}" if t else None, staff_name=r.staff_name, login_id=r.login_id, role=r.role, status=r.status,
                checklist_no=sum(1 for c in _loads(r.checklist, ChecklistRow) if c.answer == "NO"),
                items_missing=sum(1 for i in _loads(r.items, ItemRow) if i.returned is False),
                payment=exit_staff.payment(r), waiting_for=waiting_for(r), my_turn=mine in waiting_for(r) or (mine == "ZONAL_DQM" and r.returned_at is not None and r.deleted_at is None), returned=r.returned_at is not None,
                decision=r.decision, deadline=r.deadline, submitted_at=r.submitted_at, updated_at=r.updated_at, deleted_at=r.deleted_at,
            )
        )
    return out


# ---- Payment report: one line per certified person ----------------------------


def staff_report(db: Session, user: User, district_id: int | None = None, region_id: int | None = None, officer_id: int | None = None,
                 payment: str | None = exit_staff.QUALIFIED, search: str | None = None, limit: int | None = 100, offset: int = 0) -> StaffReport:
    """Everybody whose check-out is certified, with the officers who signed. A person on two approved check-outs is
    listed once, with the later one. `officer_id` keeps only those that officer certified or confirmed."""
    districts, regions, teams = _geo(db)
    q = _scoped_query(db, user, districts, district_id, region_id).where(ExitCheckout.deleted_at.is_(None), ExitCheckout.status != CheckoutStatus.DRAFT)
    found = [(r, p) for r in db.execute(q.order_by(ExitCheckout.approved_at.desc(), ExitCheckout.id.desc())).scalars() if (p := exit_staff.payment(r))]
    people = exit_staff.covered(db, [r for r, _ in found])
    needle = (search or "").strip().lower()
    rows, seen, officer = [], set(), None
    # a supervisor has no EA of their own: their post number without the final 00 stands in the EA code column
    posts = {t: code or "" for t, code in db.execute(select(Supervisor.team_id, Supervisor.external_id).where(
        Supervisor.team_id.in_({r.team_id for r, _ in found if r.team_id}), Supervisor.active.is_(True)).order_by(Supervisor.id.desc()))}
    for r, state in found:
        signed = [a for a in _loads(r.approvals, ApprovalRow) if a.signed_by]
        own = next((a for a in signed if a.signed_by == officer_id), None)
        d, t = districts.get(r.district_id), teams.get(r.team_id) if r.team_id else None
        no = {exit_staff.key(p) for p in exit_staff.with_a_no(r, people[r.id])}
        for p in people[r.id]:
            if p.get("returned_to"):  # on a check-out of their own
                continue
            mine = exit_staff.person_payment(r, exit_staff.key(p) in no)
            if p["role"] == "SUPERVISOR" and not p.get("ea_code"):
                p = {**p, "ea_code": posts.get(r.team_id, "")[:10] or None}
            if state != exit_staff.IN_CERTIFICATION and p["login_id"]:
                if p["login_id"] in seen:
                    continue
                seen.add(p["login_id"])
            if officer_id is not None:
                if own is None:
                    continue
                officer = officer or f"{own.name} ({STEP_NAMES.get(own.role, own.role)})"
            if needle and needle not in " ".join(str(x or "") for x in (p["name"], p["login_id"], p["phone"], p["ea_code"], t.code if t else "", t.name if t else "")).lower():
                continue
            rows.append(StaffReportRow.model_construct(
                **{**p, "role": StaffRole(p["role"])}, checkout_id=r.id, sa_code=t.code if t else None, sa_name=t.name if t else None, district=d.name if d else "", district_id=r.district_id, comment=_not_returned(r, p, posts.get(r.team_id)),
                region=regions[d.region_id].name if d and d.region_id in regions else "", payment=mine, approved_at=r.approved_at, approvals=signed,
            ))
    _with_posts(db, list({id(a): a for x in rows for a in x.approvals}.values()))
    counts = {k: sum(1 for x in rows if x.payment == k) for k in exit_staff.PAYMENT_NAMES}
    if payment:
        rows = [x for x in rows if x.payment == payment]
    rows.sort(key=lambda x: (x.region, x.district, x.sa_code or "", x.role != StaffRole.SUPERVISOR, x.ea_code or "", x.name))
    supervisors = sum(1 for x in rows if x.role == StaffRole.SUPERVISOR)
    return StaffReport.model_construct(rows=rows[offset:offset + limit] if limit else rows, total=len(rows), supervisors=supervisors, enumerators=len(rows) - supervisors, counts=counts, officer=officer)


PROPERTY = {"TABLET": "Tablet and its accessories", "POWER_SIM": "Power bank, charger and SIM card"}


def _not_returned(r: ExitCheckout, p: dict, supervisor_post: str | None) -> str:
    """The census property this person did not hand back, for the payment team to deduct: their tablet in the pack
    table, and for the person the check-out is in the name of, the items answered No."""
    pack = _loads(r.pack, PackRow)
    post = p.get("post") or (supervisor_post if p["role"] == "SUPERVISOR" else None)
    row = next((x for x in pack if x.post == post), None) if post else None
    if not post:  # recorded before posts were kept: the only tablet of that role (and EA)
        same = [x for x in pack if x.role.value == p["role"] and (p["role"] == "SUPERVISOR" or x.post[:10] == (p.get("ea_code") or "-"))]
        row = same[0] if len(same) == 1 else None
    out = {}
    if row is not None and not row.returned:
        out["TABLET"] = f"Tablet (serial {row.serial.strip()})" if row.serial.strip() else "Tablet"
    if p["role"] == r.role.value:
        for x in _loads(r.items, ItemRow):
            if x.item in PROPERTY and x.returned is False:
                out[x.item] = PROPERTY[x.item] + (f" ({x.condition.strip()})" if x.condition.strip() else "")
    return "Not returned: " + "; ".join(out.values()) if out else ""


PDF_MAX_STAFF = 3000


def export_staff_report(db: Session, user: User, fmt: str, query: str, **filters) -> report_service.Report:
    rep = staff_report(db, user, limit=None, **filters)
    if fmt == "pdf" and rep.total > PDF_MAX_STAFF:
        raise HTTPException(400, f"{rep.total} staff are too many for one PDF: choose a district, or use Excel")
    districts, regions, _ = _geo(db)
    d, g = districts.get(filters.get("district_id")), regions.get(filters.get("region_id"))
    place = d.name if d else g.name if g else None
    state = exit_staff.PAYMENT_NAMES.get(filters.get("payment") or "", "Certified field staff")
    title = " - ".join(x for x in (state, place) if x)
    note = "; ".join(x for x in (f"certified by {rep.officer}" if rep.officer else "", f"search {filters['search']}" if filters.get("search") else "") if x) or "none"
    day = lambda v: v.date().isoformat() if v else ""  # noqa: E731
    sign = lambda x, step: next((a for a in x.approvals if a.role == step), None)  # noqa: E731
    if fmt == "pdf":
        sheet = report_service.Sheet("Field staff", ["Full name", "PHC code", "Phone number", "District", "SA code", "EA code", "Status", "Certified and approved by"], [
            [f"{x.name}\n{x.role.value.title()}", x.login_id, x.phone, x.district, x.sa_code, x.ea_code, f"{exit_staff.PAYMENT_NAMES[x.payment]}\n{day(x.approved_at)}",
             "\n".join(f"{a.name}, {a.designation} ({a.signed_on or ''})" for k in STEP_NAMES if (a := sign(x, k)))] for x in rep.rows
        ], landscape=True, widths=[21, 13, 12, 12, 10, 11, 14, 47])
    else:
        head = ["Full name", "Role", "PHC code", "Phone number", "Region", "District", "SA code", "SA name", "EA code", "Status", "Approved on"]
        sheet = report_service.Sheet("Field staff", head + [h for _, n in APPROVALS for h in (n, "Designation", "Signed on")], [
            [x.name, x.role.value.title(), x.login_id, x.phone, x.region, x.district, x.sa_code, x.sa_name, x.ea_code, exit_staff.PAYMENT_NAMES[x.payment], day(x.approved_at),
             *[v for k, _ in APPROVALS for a in (sign(x, k),) for v in ((a.name, a.designation, a.signed_on.isoformat() if a.signed_on else "") if a else ("", "", ""))]] for x in rep.rows
        ])
    return report_service.Report(kind="exit_staff", title=title, sheets=[sheet], generated_at=_now(), filters=f"{note} · {rep.total} staff", url=site_url(f"/dqm/exit/payment{query}"))


MASTER_HEAD = ["No.", "Full name", "Role", "PHC code", "Phone number", "SA / EA code", "Status", "Comment (items not returned, to deduct)", "Signature"]


def export_master_list(db: Session, user: User, fmt: str, district_id: int | None = None, region_id: int | None = None) -> report_service.Report:
    """The list the payment team prints: the staff qualified for payment, one table per district, numbered, with what
    each person did not hand back and room to sign."""
    rep = staff_report(db, user, district_id, region_id, payment=exit_staff.QUALIFIED, limit=None)
    if fmt == "pdf" and rep.total > PDF_MAX_STAFF:
        raise HTTPException(400, f"{rep.total} staff are too many for one PDF: choose a district, or use Excel")
    by_district: dict[str, list] = {}
    for x in rep.rows:  # already in order: district, SA, supervisor first, EA
        by_district.setdefault(x.district or "No district", []).append(x)
    sheets = []
    for name, people in by_district.items():
        rows = [[i, x.name, x.role.value.title(), x.login_id, x.phone, x.ea_code or x.sa_code, exit_staff.PAYMENT_NAMES[x.payment], x.comment, ""] for i, x in enumerate(people, start=1)]
        lead, owing = sum(1 for x in people if x.role == StaffRole.SUPERVISOR), sum(1 for x in people if x.comment)
        rows.append(["", f"Total: {len(people)} staff", f"{lead} supervisors, {len(people) - lead} enumerators", "", "", "", "", f"{owing} with items not returned", ""])
        sheets.append(report_service.Sheet(name, MASTER_HEAD, rows, landscape=True, widths=[4, 22, 10, 16, 12, 12, 19, 30, 15]))
    if not sheets:
        sheets.append(report_service.Sheet("Master payment list", MASTER_HEAD, [], landscape=True, widths=[4, 22, 10, 16, 12, 12, 19, 30, 15]))
    districts, regions, _ = _geo(db)
    d, g = districts.get(district_id), regions.get(region_id)
    title = " - ".join(x for x in ("Master payment list", d.name if d else g.name if g else None) if x)
    owing = sum(1 for x in rep.rows if x.comment)
    return report_service.Report(kind="exit_master", title=title, sheets=sheets, generated_at=_now(), filters=f"qualified for payment · {rep.total} staff · {owing} with items not returned")


def site_url(path: str) -> str:
    return settings.BACKEND_CORS_ORIGINS[0].rstrip("/") + path if settings.BACKEND_CORS_ORIGINS else ""


# ---- Summaries -------------------------------------------------------------


def _zero(key: int, label: str) -> ExitSummaryRow:
    return ExitSummaryRow(key=key, label=label, total=0, enumerators=0, supervisors=0, draft=0, submitted=0, national_signed=0, cleared=0, cleared_payment=0, cleared_redeployment=0, conditional=0, not_cleared=0, checklist_no=[0] * 12, items_missing=[0] * len(ITEMS), overdue_conditions=0)


def _add(row: ExitSummaryRow, r: ExitCheckout, people: list[dict], today: date) -> None:
    """Counts field staff, not forms: a supervisor's check-out stands for the whole team. A draft is not a check-out
    yet (its boxes may still be unticked), so it is only counted as a draft."""
    if r.status == CheckoutStatus.DRAFT:
        row.draft += 1
        return
    n = len(people)
    lead = sum(1 for p in people if p["role"] == StaffRole.SUPERVISOR.value)
    row.total += n
    row.supervisors += lead
    row.enumerators += n - lead
    if r.decision:
        setattr(row, r.decision.value.lower(), getattr(row, r.decision.value.lower()) + n)
        if r.decision in (ClearanceDecision.CLEARED_PAYMENT, ClearanceDecision.CLEARED_REDEPLOYMENT):
            row.cleared += n
        elif r.deadline and r.deadline < today:
            row.overdue_conditions += n
    elif r.status == CheckoutStatus.SUBMITTED:
        row.submitted += n
    else:
        row.national_signed += n
    for c in _loads(r.checklist, ChecklistRow):
        if c.answer == "NO" and 1 <= c.n <= 12:
            row.checklist_no[c.n - 1] += 1
    codes = [code for code, _ in ITEMS]
    for i in _loads(r.items, ItemRow):
        if i.returned is False and i.item in codes:
            row.items_missing[codes.index(i.item)] += 1


def _sum_rows(rows: list[ExitSummaryRow], label: str = "Total") -> ExitSummaryRow:
    t = _zero(0, label)
    for row in rows:
        for f in ("total", "enumerators", "supervisors", "draft", "submitted", "national_signed", "cleared", "cleared_payment", "cleared_redeployment", "conditional", "not_cleared", "overdue_conditions"):
            setattr(t, f, getattr(t, f) + getattr(row, f))
        t.checklist_no = [a + b for a, b in zip(t.checklist_no, row.checklist_no)]
        t.items_missing = [a + b for a, b in zip(t.items_missing, row.items_missing)]
    return t


PAY_FIELDS = ("staff_qualified", "staff_in_certification", "staff_on_hold", "staff_owing", "teams", "teams_complete", "teams_in_certification")


def summary(db: Session, user: User, level: str, district_id: int | None, region_id: int | None) -> ExitSummary:
    districts, regions, _ = _geo(db)
    scope = district_ids_for(db, user)
    today = date.today()
    if level == "national":
        if user.role not in (Role.NATIONAL_DQM, Role.ADMIN, Role.NATIONAL_FC):
            raise HTTPException(403, "The national summary is for national staff")
        in_scope = list(districts.values())
        units = {r.id: r.name for r in regions.values()}
        unit_of = lambda d: d.region_id  # noqa: E731
        unit_label, title = "Region", "National"
    elif level == "region":
        if user.role == Role.REGIONAL:
            mine = {districts[d].region_id for d in (scope or []) if d in districts}
            if region_id is None and len(mine) == 1:
                region_id = next(iter(mine))
            if region_id not in mine:
                raise HTTPException(403, "Region outside your scope")
        if region_id is None or region_id not in regions:
            raise HTTPException(400, "region_id is required")
        in_scope = [d for d in districts.values() if d.region_id == region_id and (scope is None or d.id in scope)]
        units = {d.id: d.name for d in in_scope}
        unit_of = lambda d: d.id  # noqa: E731
        unit_label, title = "District", regions[region_id].name
    else:
        if district_id is None:
            if scope and len(scope) == 1:
                district_id = scope[0]
            else:
                raise HTTPException(400, "district_id is required")
        if district_id not in districts or (scope is not None and district_id not in scope):
            raise HTTPException(403, "District outside your scope")
        in_scope = [districts[district_id]]
        units = {district_id: districts[district_id].name}
        unit_of = lambda d: d.id  # noqa: E731
        unit_label, title = "District", districts[district_id].name

    ids = [d.id for d in in_scope]
    rows = {k: _zero(k, v) for k, v in sorted(units.items(), key=lambda kv: kv[1])}
    per_district = {d.id: _zero(d.id, d.name) for d in sorted(in_scope, key=lambda x: x.name)}
    pay = {d.id: PaymentSummaryRow(key=d.id, label=d.name) for d in sorted(in_scope, key=lambda x: x.name)}
    done: dict[int, set[int]] = {}
    signing: dict[int, set[int]] = {}
    cq = select(ExitCheckout).where(ExitCheckout.district_id.in_(ids), ExitCheckout.deleted_at.is_(None))
    visible = _visible(db, user)
    if visible is not None:
        cq = cq.where(visible)
    found = [r for r in db.execute(cq).scalars() if r.district_id in districts]
    # the newest approval first: somebody on two approved check-outs is counted once, as in the payment report
    found.sort(key=lambda r: (r.approved_at.timestamp() if r.approved_at else 0, r.id), reverse=True)
    covered = exit_staff.covered(db, [r for r in found if r.status != CheckoutStatus.DRAFT])
    seen: set[str] = set()
    for r in found:
        d = districts[r.district_id]
        people = []
        for p in covered.get(r.id, []):
            if p.get("returned_to"):  # on a check-out of their own
                continue
            if r.status in APPROVED and p["login_id"]:
                if p["login_id"] in seen:
                    continue
                seen.add(p["login_id"])
            people.append(p)
        key = unit_of(d)
        if key in rows:
            _add(rows[key], r, people, today)
        _add(per_district[r.district_id], r, people, today)
        if r.team_id and r.role == StaffRole.SUPERVISOR and r.split_from is None:
            state = exit_staff.payment(r)
            if state == exit_staff.QUALIFIED:
                done.setdefault(r.district_id, set()).add(r.team_id)
            elif state == exit_staff.IN_CERTIFICATION:
                signing.setdefault(r.district_id, set()).add(r.team_id)
    expected = None
    if ids:
        team_district = {t.id: t.district_id for t in db.execute(select(Team).where(Team.district_id.in_(ids))).scalars()}
        if chiefdom_codes_for(user) is not None:
            team_district = {t: team_district[t] for t in set(team_district) & set(assigned_team_ids_for(db, user) or [])}
        team_ids = sorted(team_district)
        for t, dist in team_district.items():
            pay[dist].teams += 1
            if t in done.get(dist, ()):
                pay[dist].teams_complete += 1
            elif t in signing.get(dist, ()):
                pay[dist].teams_in_certification += 1
        for x in staff_report(db, user, payment=None, limit=None).rows:
            if x.district_id in pay:
                line = pay[x.district_id]
                setattr(line, f"staff_{x.payment.lower()}", getattr(line, f"staff_{x.payment.lower()}") + 1)
                line.staff_owing += bool(x.comment and x.payment == exit_staff.QUALIFIED)
        if team_ids:
            sup = db.execute(select(func.count()).select_from(Supervisor).where(Supervisor.team_id.in_(team_ids), Supervisor.active.is_(True))).scalar_one()
            enum = db.execute(select(func.count()).select_from(Enumerator).where(Enumerator.team_id.in_(team_ids), Enumerator.active.is_(True))).scalar_one()
            expected = sup + enum
    return ExitSummary(
        level=level, unit_label=unit_label, title=title, rows=list(rows.values()), districts=list(per_district.values()),
        totals=_sum_rows(list(rows.values())), checklist_labels=[t for _, t in CHECKLIST], item_labels=[t for _, t in ITEMS], expected_staff=expected,
        payment=list(pay.values()), payment_total=PaymentSummaryRow(key=0, label="Total", **{f: sum(getattr(x, f) for x in pay.values()) for f in PAY_FIELDS}),
    )


# ---- Export -----------------------------------------------------------------


STATUS_NAMES = {CheckoutStatus.DRAFT: "Draft", CheckoutStatus.SUBMITTED: "Certified, awaiting confirmation", CheckoutStatus.NATIONAL_SIGNED: "Approved", CheckoutStatus.CLEARED: "Cleared"}


def _workload_sheets(o: CheckoutOut) -> list[report_service.Sheet]:
    """Section B: one table per ticked EA, or the single table of a check-out without EAs."""
    headers = ["#", "Clearance requirement", "Yes", "No", "Remarks"]

    def rows(checklist: list[ChecklistRow]) -> list[list]:
        by = {c.n: c for c in checklist}
        return [[n, text, "X" if n in by and by[n].answer == "YES" else "", "X" if n in by and by[n].answer == "NO" else "", by[n].remarks if n in by else ""] for n, text in CHECKLIST]

    # no longer asked on the form (item 12 covers it): printed only where an earlier check-out has one
    conduct = [["", "Comment on the integrity, conduct and attitude of the enumerator", "", "", o.enumerator_conduct]] if o.enumerator_conduct else []
    if not o.ea_checklists:
        return [report_service.Sheet("B. Workload completion", headers, rows(o.checklist) + conduct)]
    out = [report_service.Sheet(f"B. EA {e.code}", headers, [["", e.name, "", "", ""]] + rows(e.checklist)) for e in o.ea_checklists]
    return out + ([report_service.Sheet("B. Enumerator conduct", headers, conduct)] if conduct else [])


def export_checkout(db: Session, user: User, checkout_id: int) -> report_service.Report:
    r = get_in_scope(db, user, checkout_id)
    o = to_out(db, r)
    f = lambda v: "" if v is None else v  # noqa: E731
    items = {i.item: i for i in o.items}
    approvals = {a.role: a for a in o.approvals}
    sheets = [
        report_service.Sheet("A. Field staff details", ["Field", "Value"], [
            [f"Name of {o.role.value.lower()}", o.staff_name], ["Login ID", f(o.login_id)], ["Role", o.role.value.title()], ["Region / District", f"{o.region} / {o.district}"],
            ["EA code(s)", f(o.sa_ea_codes)], ["Team", f(o.team)], ["Status", STATUS_NAMES[o.status]], *([["Payment", exit_staff.PAYMENT_NAMES[o.payment]]] if o.payment else []),
        ]),
        *([report_service.Sheet("Staff certified", ["Full name", "Role", "PHC code", "Phone number", "SA / EA code", "Status"], [
            [p.name, p.role.value.title(), f(p.login_id), f(p.phone), p.ea_code or (o.team or "").split(" ")[0], exit_staff.PAYMENT_NAMES.get(p.payment or "", "Returned for correction" if p.returned_to else "")] for p in o.staff
        ])] if o.staff else []),
        *_workload_sheets(o),
        report_service.Sheet("C. Final sync and retrieval", ["Item issued", "Returned", "Condition / remarks", "Final clearance status"], [
            [text, "Yes" if items.get(code) and items[code].returned else ("No" if items.get(code) and items[code].returned is False else ""), items[code].condition if items.get(code) else "", items[code].clearance if items.get(code) else ""] for code, text in ITEMS
        ] + [["Comment on the integrity, conduct and attitude of the supervisor", "", f(o.supervisor_conduct), ""]]),
        *([report_service.Sheet("Tablet pack", ["Pos.", "Role", "Supervisor / Enumerator ID", "Serial No.", "No password", "Returned"], [
            [n, "Supervisor" if x.role == StaffRole.SUPERVISOR else "Enumerator" if x.post.endswith("01") else "Support enum.", x.post, x.serial, "X" if x.no_password else "", "X" if x.returned else ""] for n, x in enumerate(o.pack, 1)
        ])] if o.pack else []),
        report_service.Sheet("Certification and approval", ["Role", "Name", "Designation", "Comment", "Signed on"], [
            [text, approvals[code].name if approvals.get(code) else "", approvals[code].designation if approvals.get(code) else "", approvals[code].comment if approvals.get(code) else "", approvals[code].signed_on.isoformat() if approvals.get(code) and approvals[code].signed_on else ""]
            for code, text in [*APPROVALS, *[x for x in OLD_APPROVALS if approvals.get(x[0]) and approvals[x[0]].name]]
        ]),
        report_service.Sheet("Approval report sent to", ["Recipient", "Name", "Sent on"], [[x.title, "\n".join(x.people), o.approved_at.date().isoformat() if o.approved_at else ""] for x in o.recipients]),
        report_service.Sheet("D. Clearance", ["Decision and approval by Director, Data Science Division", "Value"], [
            [label, "X" if o.decision and o.decision.value == code else ""] for code, label in DECISIONS.items()
        ] + [["Outstanding issues or conditions", f(o.outstanding_issues)], ["Deadline for resolving outstanding issues", o.deadline.isoformat() if o.deadline else ""], ["Decided by", f(o.decided_name)], ["Recorded", report_service._fmt(o.decided_at)]]),
    ]
    return report_service.Report(kind="exit_checkout", title=f"DQM Check-Out - {o.staff_name} ({o.role.value.title()}) - {o.district}", sheets=sheets, generated_at=_now(), filters=f"district={o.district}", url=site_url(f"/dqm/exit/{o.id}"))


def export_summary(s: ExitSummary) -> report_service.Report:
    headers = ["Unit", "Staff checked out", "Enumerators", "Supervisors", "Draft forms", "In certification", "Approved, awaiting decision", "Cleared", "Cleared: payment", "Cleared: redeployment", "Conditional", "Not cleared", "Past deadline"] + [f"No: {i + 1}" for i in range(12)] + [f"Missing: {t}" for t in s.item_labels]
    def row(x: ExitSummaryRow):
        return [x.label, x.total, x.enumerators, x.supervisors, x.draft, x.submitted, x.national_signed, x.cleared, x.cleared_payment, x.cleared_redeployment, x.conditional, x.not_cleared, x.overdue_conditions] + x.checklist_no + x.items_missing
    title = "Field Exit Protocol - National summary" if s.level == "national" else f"Field Exit Protocol - {s.title} summary"
    return report_service.Report(kind="exit_summary", title=title, sheets=[report_service.Sheet("Summary", headers, [row(r) for r in s.rows] + [row(s.totals)], landscape=True), report_service.Sheet("Payment by district", ["District", "Staff qualified for payment", "Staff in certification", "Staff on hold", "Qualified with items not returned", "Teams (SAs)", "Complete teams", "Teams in certification"], [[x.label, *[getattr(x, f) for f in PAY_FIELDS]] for x in [*s.payment, *([s.payment_total] if s.payment_total else [])]], landscape=True), report_service.Sheet("Checklist", ["#", "Requirement"], [[i + 1, t] for i, t in enumerate(s.checklist_labels)])], generated_at=_now(), filters=f"level={s.level}")
