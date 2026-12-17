"""Administrator clean-up of the practice data before live fieldwork (requested 2026-12-17).

Removes, in one transaction: the ToT class accounts with their tablets and SA codes, every field exit check-out,
every daily DQM report, every Field Monitor error with its follow-ups, activity and the Field Monitors' sync logs, every incident with
its updates, and the "Demo User" KPI reports. Every other account, the reference frames, the incident SA codes,
settings, rights, the M&E data and the audit trail are kept.
"""

from __future__ import annotations

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.models import Activity, Device, DqmDailyReport, ErrorRecord, ExitCheckout, FollowUp, MeKpiReport, Role, SyncLog, Team, User
from app.models.incident import Incident, IncidentUpdate
from app.models.mefm import MefmCheckin, MefmVisit
from app.services import tot_practice
from app.services.me_kpi_demo import DEMO_USERNAME, DEVICE, remove_demo


def counts(db: Session) -> dict[str, int]:
    """What a clean-up would remove now (records already marked as deleted included)."""
    def n(model, *where) -> int:
        return db.execute(select(func.count()).select_from(model).where(*where)).scalar_one()

    demo = select(User.id).where(User.username == DEMO_USERNAME)
    return {
        "practice_accounts": n(User, tot_practice.PRACTICE_USERNAME),
        "practice_sas": n(Team, tot_practice.PRACTICE_TEAM),
        "exit_checkouts": n(ExitCheckout),
        "dqm_reports": n(DqmDailyReport),
        "errors": n(ErrorRecord),
        "incidents": n(Incident),
        "demo_reports": n(MeKpiReport, MeKpiReport.user_id.in_(demo), MeKpiReport.device == DEVICE),
    }


def clean(db: Session) -> dict:
    out: dict = counts(db)
    for model in (FollowUp, Activity, ErrorRecord, ExitCheckout, DqmDailyReport, IncidentUpdate, Incident):
        db.execute(delete(model))
    # the M&E app writes to the same sync log: only the Field Monitors' and the class accounts' rows go
    monitors = select(User.id).where(or_(User.role == Role.FIELD_MONITOR, tot_practice.PRACTICE_USERNAME))
    db.execute(delete(SyncLog).where(SyncLog.user_id.in_(monitors)).execution_options(synchronize_session=False))
    remove_demo(db)
    # a visit made on a class tablet stays; only its link to the tablet goes, so the tablet can be deleted
    tablets = select(Device.id).where(Device.user_id.in_(select(User.id).where(tot_practice.PRACTICE_USERNAME)))
    for model in (MefmVisit, MefmCheckin):
        db.execute(update(model).where(model.device_id.in_(tablets)).values(device_id=None).execution_options(synchronize_session=False))
    removed = tot_practice.remove(db)
    out["practice_accounts"] = removed["accounts"]
    out["accounts_kept"] = removed.get("accounts_kept_with_other_records", 0)
    out["tablets"] = removed["devices"]
    return out
