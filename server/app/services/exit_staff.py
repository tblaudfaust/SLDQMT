"""The field staff a check-out stands for, and whether its certification qualifies them for payment.

A supervisor's check-out covers the supervisor and the enumerators of the ticked EAs; an older enumerator check-out
covers that enumerator. The list is fixed when the Zonal officer certifies, so it is what the officers signed for."""

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CheckoutStatus, ClearanceDecision, EnumerationArea, Enumerator, ExitCheckout, StaffRole, Supervisor

QUALIFIED, ON_HOLD, IN_CERTIFICATION = "QUALIFIED", "ON_HOLD", "IN_CERTIFICATION"
PAYMENT_NAMES = {QUALIFIED: "Qualified for payment", ON_HOLD: "Payment on hold", IN_CERTIFICATION: "In certification"}


def payment(r: ExitCheckout) -> str | None:
    """approved_at is set only by the last of the four signatures: a check-out from before them does not qualify anyone.
    Officers cannot sign for a No; one approved before that rule is on hold until corrected or cleared by the Director."""
    if r.deleted_at is not None:
        return None
    if r.status == CheckoutStatus.SUBMITTED:
        return IN_CERTIFICATION
    if r.status not in (CheckoutStatus.NATIONAL_SIGNED, CheckoutStatus.CLEARED) or r.approved_at is None:
        return None
    if r.decision is not None:
        return ON_HOLD if r.decision in (ClearanceDecision.NOT_CLEARED, ClearanceDecision.CONDITIONAL) else QUALIFIED
    return ON_HOLD if (with_a_no(r, json.loads(r.staff)) if r.staff else _has_no(r.checklist)) else QUALIFIED


def _has_no(checklist: str | list | None) -> bool:
    rows = json.loads(checklist or "[]") if not isinstance(checklist, list) else checklist
    return any(c.get("answer") == "NO" for c in rows)


def person_payment(r: ExitCheckout, has_no: bool) -> str | None:
    state = payment(r)
    if state in (QUALIFIED, ON_HOLD) and r.decision is None:
        return ON_HOLD if has_no else QUALIFIED
    return state


def key(p: dict) -> str:
    return "|".join(str(p.get(k) or "") for k in ("role", "login_id", "ea_code", "name"))


def with_a_no(r: ExitCheckout, people: list[dict]) -> list[dict]:
    """The people who cannot be signed for. An EA's No is for its enumerators; it is the supervisor's when every EA
    has one, or when the EA has no enumerator on the check-out."""
    left = [p for p in people if not p.get("returned_to")]
    eas = json.loads(r.ea_checklists or "[]")
    if not eas:
        return left if _has_no(r.checklist) else []
    no = {e["code"] for e in eas if _has_no(e.get("checklist") or [])}
    staffed = {p["ea_code"] for p in people if p["role"] == "ENUMERATOR"} if r.role == StaffRole.SUPERVISOR else set()
    lead = len(no) == len(eas) or bool(no - staffed)
    return [p for p in left if (p["ea_code"] in no if p["role"] == "ENUMERATOR" and r.role == StaffRole.SUPERVISOR else lead)]


def register(db: Session, team_ids: set[int]) -> dict[int, list[dict]]:
    """Supervisor first, then the enumerators (primary and support) with their EA, per SA."""
    out: dict[int, list[dict]] = {t: [] for t in team_ids}
    if not team_ids:
        return out
    linked, codes = {}, set()
    for enumerator_id, code in db.execute(select(EnumerationArea.enumerator_id, EnumerationArea.pop_ea_code).where(EnumerationArea.team_id.in_(team_ids))):
        if code:
            codes.add(code)
        if enumerator_id is not None:
            linked[enumerator_id] = code
    for s in db.execute(select(Supervisor).where(Supervisor.team_id.in_(team_ids), Supervisor.active.is_(True)).order_by(Supervisor.id)).scalars():
        out[s.team_id].append({"role": "SUPERVISOR", "name": s.name, "login_id": s.login_id, "phone": s.phone, "ea_code": None, "post": s.external_id})
    for e in db.execute(select(Enumerator).where(Enumerator.team_id.in_(team_ids), Enumerator.active.is_(True)).order_by(Enumerator.external_id, Enumerator.id)).scalars():
        prefix = (e.external_id or "")[:10]  # a post number is the EA code plus 01 (primary) or 02, 03... (support)
        out[e.team_id].append({"role": "ENUMERATOR", "name": e.name, "login_id": e.login_id, "phone": e.phone, "ea_code": prefix if prefix in codes else linked.get(e.id), "post": e.external_id})
    return out


def _cover(r: ExitCheckout, people: list[dict]) -> list[dict]:
    known = next((p for p in people if r.login_id and p["login_id"] == r.login_id), None) or next((p for p in people if p["role"] == r.role.value and p["name"] == r.staff_name), None) or {}
    lead = {"role": r.role.value, "name": r.staff_name, "login_id": r.login_id or known.get("login_id"), "phone": known.get("phone"), "ea_code": r.sa_ea_codes if r.role == StaffRole.ENUMERATOR else None}
    if r.role == StaffRole.ENUMERATOR or r.split_from:
        return [lead]
    ticked = {e.get("code") for e in json.loads(r.ea_checklists or "[]")}
    return [lead, *[p for p in people if p["role"] == "ENUMERATOR" and p["ea_code"] in ticked]]


def covered(db: Session, rows: list[ExitCheckout]) -> dict[int, list[dict]]:
    """The staff of each check-out, with those returned for correction (returned_to). A phone number corrected in the register after the certification is the one shown."""
    reg = register(db, {r.team_id for r in rows if r.team_id})
    phones = {p["login_id"]: p["phone"] for people in reg.values() for p in people if p["login_id"] and p["phone"]}
    out = {}
    for r in rows:
        people = json.loads(r.staff) if r.staff else _cover(r, reg.get(r.team_id, []))
        out[r.id] = [{**p, "phone": phones.get(p["login_id"]) or p["phone"]} for p in people]
    return out


def refresh_names(db: Session) -> int:
    """Put the register's spelling of a name on the check-outs already recorded. People are matched on their PHC
    code only: somebody new on a post has another code and never replaces the person who was certified. Returns the
    number of check-outs changed."""
    seen: dict[str, set[str]] = {}
    for model in (Supervisor, Enumerator):
        for login, name in db.execute(select(model.login_id, model.name).where(model.login_id.is_not(None), model.active.is_(True))):
            if login and name:
                seen.setdefault(login, set()).add(name)
    names = {login: next(iter(n)) for login, n in seen.items() if len(n) == 1}  # one code under two names: left alone
    changed = 0
    for r in db.execute(select(ExitCheckout).where(ExitCheckout.deleted_at.is_(None))).scalars():
        touched = False
        if r.login_id in names and r.staff_name != names[r.login_id]:
            r.staff_name, touched = names[r.login_id], True
        if r.staff:
            people = json.loads(r.staff)
            for p in people:
                if p.get("login_id") in names and p.get("name") != names[p["login_id"]]:
                    p["name"], touched = names[p["login_id"]], True
            if touched:
                r.staff = json.dumps(people)
        changed += touched
    return changed


def freeze(db: Session, r: ExitCheckout) -> None:
    people = _cover(r, register(db, {r.team_id} if r.team_id else set()).get(r.team_id, []))
    # somebody returned alone earlier keeps their own check-out
    for s in db.execute(select(ExitCheckout).where(ExitCheckout.split_from == r.id, ExitCheckout.deleted_at.is_(None))).scalars():
        for p in people:
            if p["role"] == s.role.value and (p["login_id"] == s.login_id if s.login_id else p["name"] == s.staff_name):
                p["returned_to"] = s.id
    r.staff = json.dumps(people)
