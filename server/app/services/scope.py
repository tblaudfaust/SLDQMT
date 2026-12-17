"""Row-level scoping: which districts a user may see."""

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import District, Team, User, UserScope
from app.models.user import UNSCOPED_ROLES, Role


def assigned_district_ids_for(db: Session, user: User) -> list[int]:
    """The districts of the SAs that carry this officer's staff code (empty when no SA does)."""
    column = _workload_column(user)
    if column is None:
        return []
    rows = db.execute(select(Team.district_id).where(column == user.staff_code, Team.active.is_(True)).distinct()).scalars().all()
    return sorted(set(rows))


def district_ids_for(db: Session, user: User) -> list[int] | None:
    """None means every district. An empty list means nothing at all.
    A Field Monitor or District DQM whose staff code is on SAs in the workload is scoped to the
    district(s) of those SAs: the workload is the source of truth, so an account created with the
    wrong district still sees its own cases. Other accounts use their explicit scopes."""
    if user.role in UNSCOPED_ROLES:
        return None
    assigned = assigned_district_ids_for(db, user)
    if assigned:
        return assigned
    scopes = db.execute(select(UserScope).where(UserScope.user_id == user.id)).scalars().all()
    district_ids: set[int] = {s.district_id for s in scopes if s.district_id}
    region_ids = {s.region_id for s in scopes if s.region_id}
    if region_ids:
        rows = db.execute(select(District.id).where(District.region_id.in_(region_ids))).scalars().all()
        district_ids.update(rows)
    return sorted(district_ids)


def incident_district_ids_for(db: Session, user: User) -> list[int] | None:
    """A District Statistician with a region reads the approved check-outs of the whole region, but manages the
    incidents of their own district only."""
    if user.role == Role.DISTRICT_STATISTICIAN:
        return sorted({s.district_id for s in user.scopes if s.district_id})
    return district_ids_for(db, user)


def intersect(scope: list[int] | None, requested: list[int] | None) -> list[int] | None:
    """Narrow a scope by a requested filter; None on either side means no narrowing."""
    if scope is None:
        return requested
    if requested is None:
        return scope
    return sorted(set(scope) & set(requested))


def is_field_monitor(user: User) -> bool:
    return user.role == Role.FIELD_MONITOR


def _workload_column(user: User):
    if not user.staff_code:
        return None
    if user.role == Role.FIELD_MONITOR:
        return Team.monitor_code
    if user.role == Role.DISTRICT_DQM:
        return Team.dqm_code
    return None


def assigned_team_ids_for(db: Session, user: User) -> list[int] | None:
    """The SAs this officer is responsible for: the SAs of a Zonal officer's chiefdom, or teams whose monitor_code (Field Monitor) or
    dqm_code (District DQM) equals the account's staff code. None when the account has no
    staff code, or no SA carries it yet, so the district scope applies instead."""
    chiefdoms = chiefdom_codes_for(user)
    column = _workload_column(user)
    if chiefdoms is not None:
        own = db.execute(select(Team.id).where(Team.active.is_(True), in_chiefdoms(Team.code, chiefdoms))).scalars().all()
        return sorted(own)
    if column is None:
        return None
    ids = db.execute(select(Team.id).where(column == user.staff_code, Team.active.is_(True))).scalars().all()
    return sorted(ids) or None


def chiefdom_codes_for(user: User) -> list[str] | None:
    """The chiefdoms a Zonal DQM officer is limited to. None means no chiefdom limit (the district,
    region or national scope applies on its own)."""
    if user.role in UNSCOPED_ROLES:
        return None
    codes = {s.chiefdom_code for s in user.scopes if s.chiefdom_code}
    return sorted(codes) or None


def in_chiefdoms(column, codes: list[str]):
    """SA and EA codes start with the 5-digit chiefdom code."""
    return or_(*[column.like(f"{c}%") for c in codes])


def chiefdom_names(db: Session) -> dict[str, str]:
    """Chiefdom code -> name, from the SAs of the frame."""
    out: dict[str, str] = {}
    for code, name in db.execute(select(Team.code, Team.chiefdom).where(Team.chiefdom.is_not(None))):
        out.setdefault(code[:5], name)
    return out
