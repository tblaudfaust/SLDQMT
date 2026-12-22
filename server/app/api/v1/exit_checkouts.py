from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.deps import audit, diff, get_current_user, has_perm, snapshot
from app.db.session import get_db
from app.models import CheckoutStatus, ClearanceDecision, StaffRole, User
from app.schemas.exit_checkout import APPROVALS, CHECKLIST, DECISIONS, ITEMS, OLD_APPROVALS, RECIPIENTS, BulkClearIn, CheckoutIn, CheckoutListRow, CheckoutOut, ClearanceIn, DeleteIn, ExitSummary, ReturnIn, SignIn, StaffReport, TeamEa, TeamStaff
from app.services import exit_checkout_service as svc
from app.services import exit_officer_report, report_service

router = APIRouter(prefix="/exit-checkouts", tags=["exit-checkouts"])


def view(request: Request, user: User = Depends(get_current_user)) -> User:
    """Staff of the protocol, or the readers of approved check-outs (the service limits them to those)."""
    if not has_perm(request, "exit_checkouts.view") and not has_perm(request, "exit_checkouts.approved"):
        raise HTTPException(403, "You do not have the right: exit_checkouts.view")
    return user


def _perms(request: Request) -> set[str]:
    return getattr(request.state, "permissions", set())


def _file(report: report_service.Report, fmt: str) -> Response:
    stamp = report.generated_at.strftime("%Y%m%d-%H%M")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in report.title)[:80]
    if fmt == "pdf":
        return Response(report_service.to_pdf(report), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{safe}-{stamp}.pdf"'})
    return Response(report_service.to_xlsx(report), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="{safe}-{stamp}.xlsx"'})


@router.get("/options")
def options(request: Request, user: User = Depends(view)):
    p = _perms(request)
    return {
        "checklist": [{"n": n, "text": t} for n, t in CHECKLIST],
        "items": [{"code": c, "text": t} for c, t in ITEMS],
        "approvals": [{"role": c, "text": t} for c, t in APPROVALS],
        "old_approvals": [{"role": c, "text": t} for c, t in OLD_APPROVALS],
        "recipients": RECIPIENTS,
        "decisions": DECISIONS,
        "my_step": svc.step_of(user),
        "can_create": "exit_checkouts.create" in p,
        "can_edit": "exit_checkouts.edit" in p,
        "can_submit": "exit_checkouts.submit" in p and svc.step_of(user) == "ZONAL_DQM",
        "can_clear": "exit_checkouts.clear" in p,
        "can_delete": "exit_checkouts.delete" in p,
        "can_bulk_clear": svc.may_bulk_clear(user, p),
    }


@router.get("", response_model=list[CheckoutListRow])
def list_checkouts(
    request: Request,
    district_id: int | None = None, region_id: int | None = None, role: StaffRole | None = None,
    status: CheckoutStatus | None = None, decision: ClearanceDecision | None = None, search: str | None = None, deleted: bool = False,
    db: Session = Depends(get_db), user: User = Depends(view),
):
    if deleted and not has_perm(request, "exit_checkouts.delete"):
        raise HTTPException(403, "You do not have the right: exit_checkouts.delete")
    return svc.list_checkouts(db, user, district_id, region_id, role, status, decision, search, deleted)


@router.get("/staff-report", response_model=StaffReport)
def staff_report(
    district_id: int | None = None, region_id: int | None = None, officer_id: int | None = None, search: str | None = None,
    payment: str = Query(default="QUALIFIED", pattern="^(QUALIFIED|ON_HOLD|IN_CERTIFICATION|ALL)$"), limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db), user: User = Depends(view),
):
    return svc.staff_report(db, user, district_id, region_id, officer_id, None if payment == "ALL" else payment, search, limit, offset)


@router.get("/staff-report/export")
def staff_report_export(
    request: Request, district_id: int | None = None, region_id: int | None = None, officer_id: int | None = None, search: str | None = None,
    payment: str = Query(default="QUALIFIED", pattern="^(QUALIFIED|ON_HOLD|IN_CERTIFICATION|ALL)$"), format: str = Query(default="xlsx", pattern="^(xlsx|pdf)$"),
    db: Session = Depends(get_db), user: User = Depends(view),
):
    link = {"district_id": district_id, "region_id": region_id, "officer_id": officer_id, "payment": payment if payment != "QUALIFIED" else None}
    query = urlencode({"officer" if k == "officer_id" else k: v for k, v in link.items() if v is not None})
    out = svc.export_staff_report(db, user, format, f"?{query}" if query else "", district_id=district_id, region_id=region_id, officer_id=officer_id, payment=None if payment == "ALL" else payment, search=search)
    audit(db, user, "exit_staff.export", "exit_checkout", None, {**link, "format": format, "staff": len(out.sheets[0].rows)}, request)
    db.commit()
    return _file(out, format)


@router.get("/master-list/export")
def master_list_export(request: Request, district_id: int | None = None, region_id: int | None = None, format: str = Query(default="pdf", pattern="^(xlsx|pdf)$"),
                       db: Session = Depends(get_db), user: User = Depends(view)):
    out = svc.export_master_list(db, user, format, district_id, region_id)
    audit(db, user, "exit_master.export", "exit_checkout", None, {"district_id": district_id, "region_id": region_id, "format": format, "staff": sum(max(len(s.rows) - 1, 0) for s in out.sheets)}, request)
    db.commit()
    return _file(out, format)


@router.get("/bulk-clear/sample")
def bulk_clear_sample(request: Request, district_id: int, percent: int = Query(default=10, ge=1, le=100), db: Session = Depends(get_db), user: User = Depends(view)):
    return svc.clear_sample(db, user, _perms(request), district_id, percent)


@router.post("/bulk-clear")
def bulk_clear(body: BulkClearIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    out = svc.bulk_clear(db, user, _perms(request), body.district_id, body.ids)
    audit(db, user, "exit_checkout.bulk_clearance", "exit_checkout", None, {"district_id": body.district_id, "whole_district": body.ids is None, **out}, request)
    db.commit()
    return out


@router.get("/officer-report", response_model=exit_officer_report.OfficerReport)
def officer_report(kind: str = Query(default="monitor", pattern="^(monitor|zonal)$"), district_id: int | None = None, region_id: int | None = None, search: str | None = None,
                   db: Session = Depends(get_db), user: User = Depends(view)):
    return exit_officer_report.build(db, user, kind, district_id=district_id, region_id=region_id, search=search)


@router.get("/officer-report/export")
def officer_report_export(request: Request, kind: str = Query(default="monitor", pattern="^(monitor|zonal)$"), district_id: int | None = None, region_id: int | None = None, search: str | None = None,
                          format: str = Query(default="xlsx", pattern="^(xlsx|pdf)$"), db: Session = Depends(get_db), user: User = Depends(view)):
    out = exit_officer_report.export(db, user, kind, district_id=district_id, region_id=region_id, search=search)
    audit(db, user, "exit_officers.export", "exit_checkout", None, {"kind": kind, "district_id": district_id, "region_id": region_id, "format": format, "officers": len(out.sheets[1].rows)}, request)
    db.commit()
    return _file(out, format)


@router.get("/teams/{team_id}/eas", response_model=list[TeamEa])
def team_eas(team_id: int, db: Session = Depends(get_db), user: User = Depends(view)):
    return svc.team_eas(db, user, team_id)


@router.get("/teams/{team_id}/staff", response_model=list[TeamStaff])
def team_staff(team_id: int, db: Session = Depends(get_db), user: User = Depends(view)):
    return svc.team_staff(db, user, team_id)


@router.get("/summary", response_model=ExitSummary)
def summary(level: str = Query(default="district", pattern="^(district|region|national)$"), district_id: int | None = None, region_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(view)):
    return svc.summary(db, user, level, district_id, region_id)


@router.get("/summary/export")
def summary_export(request: Request, level: str = Query(default="district", pattern="^(district|region|national)$"), district_id: int | None = None, region_id: int | None = None, format: str = Query(default="xlsx", pattern="^(xlsx|pdf)$"), db: Session = Depends(get_db), user: User = Depends(view)):
    audit(db, user, "exit_summary.export", "exit_summary", level, f"district={district_id} region={region_id}", request)
    db.commit()
    return _file(svc.export_summary(svc.summary(db, user, level, district_id, region_id)), format)


@router.post("", response_model=CheckoutOut, status_code=201)
def create(body: CheckoutIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.create(db, user, _perms(request), body)
    audit(db, user, "exit_checkout.create", "exit_checkout", r.id, {"staff_name": r.staff_name, "role": r.role, "district_id": r.district_id}, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.get("/{checkout_id}", response_model=CheckoutOut)
def get(checkout_id: int, db: Session = Depends(get_db), user: User = Depends(view)):
    return svc.to_out(db, svc.get_in_scope(db, user, checkout_id), user)


@router.put("/{checkout_id}", response_model=CheckoutOut)
def update(checkout_id: int, body: CheckoutIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    before = snapshot(svc.get_in_scope(db, user, checkout_id))
    r = svc.update(db, user, _perms(request), checkout_id, body)
    audit(db, user, "exit_checkout.update", "exit_checkout", r.id, {"changes": diff(before, snapshot(r))}, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.post("/{checkout_id}/submit", response_model=CheckoutOut)
def submit(checkout_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.submit(db, user, _perms(request), checkout_id)
    audit(db, user, "exit_checkout.submit", "exit_checkout", r.id, None, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.post("/{checkout_id}/confirm", response_model=CheckoutOut)
def confirm(checkout_id: int, body: SignIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.confirm(db, user, _perms(request), checkout_id, body.comment)
    audit(db, user, "exit_checkout.confirm", "exit_checkout", r.id, {"step": svc.step_of(user), "comment": body.comment}, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.post("/{checkout_id}/return", response_model=CheckoutOut)
def send_back(checkout_id: int, body: ReturnIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.send_back(db, user, _perms(request), checkout_id, body.reason, body.staff)
    audit(db, user, "exit_checkout.return", "exit_checkout", r.id, {"reason": body.reason, "staff": body.staff}, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.post("/{checkout_id}/clearance", response_model=CheckoutOut)
def clearance(checkout_id: int, body: ClearanceIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.clearance(db, user, _perms(request), checkout_id, body)
    audit(db, user, "exit_checkout.clearance", "exit_checkout", r.id, {"decision": body.decision, "deadline": body.deadline, "issues": body.outstanding_issues}, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.delete("/{checkout_id}", response_model=CheckoutOut)
def delete(checkout_id: int, body: DeleteIn, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.delete(db, user, _perms(request), checkout_id, body.reason)
    audit(db, user, "exit_checkout.delete", "exit_checkout", r.id, {"staff_name": r.staff_name, "reason": body.reason}, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.post("/{checkout_id}/restore", response_model=CheckoutOut)
def restore(checkout_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(view)):
    r = svc.restore(db, user, _perms(request), checkout_id)
    audit(db, user, "exit_checkout.restore", "exit_checkout", r.id, None, request)
    db.commit()
    return svc.to_out(db, r, user)


@router.get("/{checkout_id}/export")
def export(checkout_id: int, format: str = Query(default="pdf", pattern="^(xlsx|pdf)$"), db: Session = Depends(get_db), user: User = Depends(view)):
    return _file(svc.export_checkout(db, user, checkout_id), format)
