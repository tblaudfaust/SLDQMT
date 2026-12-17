import secrets
import string
from datetime import date, datetime, time, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import audit, diff, require_perm, require_web, snapshot
from app.core.districts import canonical_staff_code, district_abbreviation, staff_code_district, staff_code_role
from app.core.permissions import DEFAULT_ROLE_PERMISSIONS, PERMISSIONS
from app.core.security import hash_password
from app.db.session import get_db
from app.models import (
    MefmFrameVersion,
    AuditLog,
    Device,
    District,
    DqmDailyReport,
    Enumerator,
    EnumerationArea,
    ErrorCategory,
    ErrorRecord,
    ErrorSource,
    ExitCheckout,
    RefreshToken,
    Region,
    Setting,
    Supervisor,
    Team,
    User,
    UserScope,
)
from app.models.user import Role
from app.schemas.admin import (
    AuditOut,
    DeviceOut,
    DeviceStatusUpdate,
    FrameVersionOut,
    ImportResult,
    OfficerPairIn,
    OfficerPairOut,
    PasswordResetIn,
    PasswordResetOut, PinResetOut,
    PermissionInfo,
    PracticeCleanIn,
    PracticeLoadIn,
    PracticeLoadOut,
    PracticeRemoveOut,
    PracticeStatus,
    RoleMatrix,
    RolePermissionsIn,
    SettingsUpdate,
    UserActivity,
    UserAdminOut,
    UserCreate,
    UserImportResult,
    UserPermissionsIn,
    UserPermissionsOut,
    UserStats,
    UserUpdate,
)
from app.schemas.auth import ScopeOut
from app.schemas.reference import (
    DistrictOut,
    EAOut,
    EnumeratorOut,
    PickListIn,
    PickListOut,
    RegionOut,
    CreatedAccount,
    OfficerOut,
    SupervisorOut, WorkloadAccountsOut, WorkloadAssignIn, WorkloadRow,
    TeamOut,
)
from app.services import import_service, permission_service
from app.services.reference import current_settings
from app.services.scope import assigned_team_ids_for, chiefdom_codes_for, chiefdom_names, district_ids_for, in_chiefdoms

router = APIRouter(prefix="/admin", tags=["admin"])

manage_users = require_perm("users.manage")
manage_roles = require_perm("roles.manage")
manage_devices = require_perm("devices.manage")
manage_reference = require_perm("reference.manage")
manage_settings = require_perm("settings.manage")
view_audit = require_perm("audit.view")


def _user_out(u: User, names: dict[str, str] | None = None) -> UserAdminOut:
    out = UserAdminOut.model_validate(u)
    out.scopes = [ScopeOut(region_id=s.region_id, district_id=s.district_id, chiefdom_code=s.chiefdom_code, chiefdom=(names or {}).get(s.chiefdom_code)) for s in u.scopes]
    return out


def _chiefdom_scopes(db: Session, district: District, codes: list[str]) -> list[UserScope]:
    """Scope rows for chiefdoms of one district; a code that is not on the district's SAs is refused, so
    a typing mistake can never open the whole district or leave the officer with nothing."""
    out = []
    for code in dict.fromkeys(codes):
        if len(code) != 5 or not code.isdigit() or db.execute(select(Team.id).where(Team.district_id == district.id, in_chiefdoms(Team.code, [code])).limit(1)).first() is None:
            raise ValueError(f"unknown chiefdom code '{code}' in {district.name}")
        out.append(UserScope(district_id=district.id, chiefdom_code=code))
    return out


def _set_scopes(db: Session, user: User, district_ids: list[int], region_ids: list[int], chiefdom_codes: list[str] | None = None):
    if chiefdom_codes is None:  # not mentioned: districts that stay keep their chiefdom limit
        chiefdom_codes = [s.chiefdom_code for s in user.scopes if s.chiefdom_code and s.district_id in district_ids]
    new: list[UserScope] = []
    districts_ = []
    for d in district_ids:
        district = db.get(District, d)
        if district is None:
            raise HTTPException(400, f"Unknown district id {d}")
        districts_.append(district)
    left = [c.strip() for c in chiefdom_codes if c.strip()]
    if left and user.role != Role.DISTRICT_DQM:
        left = []  # only District DQM accounts can be limited to a chiefdom
    for district in districts_:
        mine = [c for c in left if c[:2] == district.code or db.execute(select(Team.id).where(Team.district_id == district.id, in_chiefdoms(Team.code, [c])).limit(1)).first()]
        left = [c for c in left if c not in mine]
        try:
            new += _chiefdom_scopes(db, district, mine) or [UserScope(district_id=district.id)]
        except ValueError as e:
            raise HTTPException(400, str(e).capitalize())
    if left:
        raise HTTPException(400, f"Chiefdom code not in the chosen district: {', '.join(left)}")
    for r in region_ids:
        if db.get(Region, r) is None:
            raise HTTPException(400, f"Unknown region id {r}")
        new.append(UserScope(region_id=r))
    user.scopes.clear()
    db.flush()
    user.scopes.extend(new)


# ---- Users -----------------------------------------------------------------


@router.get("/users", response_model=list[UserAdminOut])
def list_users(
    search: str | None = None,
    role: Role | None = None,
    district_id: int | None = None,
    region_id: int | None = None,
    active: bool | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(manage_users),
):
    q = select(User).options(selectinload(User.scopes)).order_by(User.full_name)
    if search:
        like = f"%{search.strip()}%"
        q = q.where(User.full_name.ilike(like) | User.username.ilike(like) | User.phone.ilike(like))
    if role:
        q = q.where(User.role == role)
    if active is not None:
        q = q.where(User.active == active)
    users = db.execute(q).scalars().all()
    if district_id or region_id:
        def in_scope(u: User) -> bool:
            if u.role in (Role.NATIONAL_DQM, Role.ADMIN):
                return False
            for s in u.scopes:
                if district_id and s.district_id == district_id:
                    return True
                if region_id and (s.region_id == region_id or (s.district_id and (d := db.get(District, s.district_id)) and d.region_id == region_id)):
                    return True
            return False
        users = [u for u in users if in_scope(u)]
    names = chiefdom_names(db)
    return [_user_out(u, names) for u in users]


@router.get("/users/stats", response_model=UserStats)
def user_stats(db: Session = Depends(get_db), _: User = Depends(manage_users)):
    users = db.execute(select(User)).scalars().all()
    now = datetime.now(timezone.utc)
    by_role: dict[str, int] = {r.value: 0 for r in Role}
    for u in users:
        by_role[u.role.value] += 1
    return UserStats(
        total=len(users), active=sum(1 for u in users if u.active), inactive=sum(1 for u in users if not u.active), by_role=by_role,
        locked=sum(1 for u in users if u.locked_until and u.locked_until.replace(tzinfo=u.locked_until.tzinfo or timezone.utc) > now),
        never_logged_in=sum(1 for u in users if u.last_login_at is None),
    )


@router.get("/users/template.csv")
def users_template(_: User = Depends(manage_users)):
    from fastapi.responses import PlainTextResponse

    body = (
        "username,password,full_name,phone,role,districts,region,chiefdoms,tier,designation\n"
        "dqm.bo,ChangeMe123,District DQM Bo,+23276000000,DISTRICT_DQM,Bo,,,District Lead,District Lead BO\n"
        "dqm.bo.badjia,ChangeMe123,Zonal DQM Badjia,,DISTRICT_DQM,Bo,,41101,Zonal,Zonal DQM BO\n"
        "regional.south,ChangeMe123,Regional Officer Southern,,REGIONAL,,Southern,,Regional,Regional Lead SOUTHERN\n"
        "fm.bo.1,ChangeMe123,Field Monitor Bo 1,+23277000000,FIELD_MONITOR,Bo,,,,\n"
    )
    return PlainTextResponse(body, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="users-template.csv"'})


@router.post("/users/import", response_model=UserImportResult)
async def import_users(request: Request, file: UploadFile = File(...), update: bool = False, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    """Create accounts from a CSV. With update=true, accounts that already exist get the file's name, phone,
    role, area, tier and designation; their password and their active state are never touched."""
    import csv
    import io

    content = (await file.read()).decode("utf-8-sig", errors="replace")
    rows = list(csv.DictReader(io.StringIO(content)))
    districts = {d.name.lower(): d for d in db.execute(select(District)).scalars()}
    districts.update({d.code.lower(): d for d in districts.values()})
    regions = {r.name.lower(): r for r in db.execute(select(Region)).scalars()}
    created, updated, skipped, errors, names, changed = 0, 0, 0, [], [], []
    for i, row in enumerate(rows, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        username = row.get("username", "").lower()
        if not username:
            errors.append(f"Row {i}: username missing")
            continue
        existing = db.execute(select(User).where(User.username == username)).scalars().first()
        if existing is not None and (not update or existing.role == Role.ADMIN):  # an administrator account is never changed by a file
            skipped += 1
            continue
        try:
            role = Role(row.get("role", "").upper())
        except ValueError:
            errors.append(f"Row {i}: unknown role '{row.get('role')}'")
            continue
        password = row.get("password") or secrets.token_urlsafe(9)
        if len(password) < 8:
            errors.append(f"Row {i}: password shorter than 8 characters")
            continue
        try:
            active_from = date.fromisoformat(row["active_from"]) if row.get("active_from") else None
            active_until = date.fromisoformat(row["active_until"]) if row.get("active_until") else None
        except ValueError:
            errors.append(f"Row {i}: active_from / active_until must be YYYY-MM-DD")
            continue
        tier, designation = row.get("tier") or None, row.get("designation") or None
        scopes: list[UserScope] = []
        wanted_districts: list[District] = []
        bad = False
        for name in filter(None, (x.strip() for x in row.get("districts", "").replace(";", ",").split(","))):
            d = districts.get(name.lower())
            if d is None:
                errors.append(f"Row {i}: unknown district '{name}'")
                bad = True
                break
            wanted_districts.append(d)
        if bad:
            continue
        chiefdoms = [x.strip() for x in row.get("chiefdoms", "").replace(";", ",").split(",") if x.strip()]
        if (tier or "").lower() == "zonal" and not chiefdoms:
            errors.append(f"Row {i}: a Zonal officer needs a chiefdom code")
            continue
        if chiefdoms:
            if role != Role.DISTRICT_DQM or len(wanted_districts) != 1:
                errors.append(f"Row {i}: chiefdoms need the role DISTRICT_DQM and exactly one district")
                continue
            try:
                scopes = _chiefdom_scopes(db, wanted_districts[0], chiefdoms)
            except ValueError as e:
                errors.append(f"Row {i}: {e}")
                continue
        else:
            scopes = [UserScope(district_id=d.id) for d in wanted_districts]
        if row.get("region"):
            r = regions.get(row["region"].lower())
            if r is None:
                errors.append(f"Row {i}: unknown region '{row['region']}'")
                continue
            # District-level roles are scoped by their district; their region follows from it. A region
            # scope would open the whole region to them, so for those roles the column is informational.
            if role not in (Role.FIELD_MONITOR, Role.DISTRICT_DQM):
                scopes.append(UserScope(region_id=r.id))
        if existing is not None:
            key = lambda xs: sorted((x.region_id or 0, x.district_id or 0, x.chiefdom_code or "") for x in xs)  # noqa: E731
            new_values = {"full_name": row.get("full_name") or existing.full_name, "phone": row.get("phone") or existing.phone, "role": role, "tier": tier or existing.tier, "designation": designation or existing.designation}
            if key(existing.scopes) == key(scopes) and all(getattr(existing, k) == v for k, v in new_values.items()):
                skipped += 1
                continue
            for k, v in new_values.items():
                setattr(existing, k, v)
            existing.scopes.clear()
            db.flush()
            existing.scopes.extend(scopes)
            updated += 1
            changed.append(username)
            continue
        user = User(username=username, password_hash=hash_password(password), full_name=row.get("full_name") or username, phone=row.get("phone") or None, role=role, staff_code=_staff_code(row.get("staff_code")), tier=tier, designation=designation, active_from=active_from, active_until=active_until, must_change_password=True)
        user.scopes.extend(scopes)
        db.add(user)
        db.flush()
        created += 1
        names.append(username)
    audit(db, admin, "user.import", "file", file.filename, {"created": created, "updated": updated, "skipped": skipped, "errors": len(errors), "users": names, "changed": changed}, request)
    db.commit()
    return UserImportResult(created=created, updated=updated, skipped=skipped, errors=errors[:100], created_users=names)


@router.post("/users/{user_id}/reset-pin", response_model=PinResetOut)
def reset_pin(user_id: int, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    """Ask a Field Monitor's tablet to forget its PIN.

    The tablet picks the request up at its next sync (or as soon as its session token can no
    longer be refreshed), wipes the PIN and the session, keeps the records, and shows the
    sign-in screen. The monitor signs in again with the password and chooses a new PIN, which
    clears the request. Reset the password first if the monitor has forgotten that too."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if user.role != Role.FIELD_MONITOR:
        raise HTTPException(400, "Only Field Monitor accounts use a tablet PIN")
    user.pin_reset_requested_at = datetime.now(timezone.utc)
    for t in db.execute(select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False))).scalars():
        t.revoked = True  # the tablet must sign in again even if it misses the sync flag
    audit(db, admin, "user.reset_pin", "user", user.id, {"username": user.username}, request)
    db.commit()
    return PinResetOut(user_id=user.id, username=user.username, pin_reset_requested_at=user.pin_reset_requested_at)


@router.post("/users/{user_id}/reset-password", response_model=PasswordResetOut)
def reset_password(user_id: int, body: PasswordResetIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    temp = None
    password = body.password
    if not password:
        temp = password = secrets.token_urlsafe(9)
    user.password_hash = hash_password(password)
    user.failed_logins = 0
    user.locked_until = None
    user.must_change_password = True
    for t in db.execute(select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False))).scalars():
        t.revoked = True  # sign the user out everywhere
    audit(db, admin, "user.reset_password", "user", user.id, {"username": user.username, "generated": temp is not None}, request)
    db.commit()
    return PasswordResetOut(user_id=user.id, username=user.username, temporary_password=temp)


@router.post("/users/{user_id}/deactivate", response_model=UserAdminOut)
def deactivate_user(user_id: int, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if user.id == admin.id:
        raise HTTPException(400, "You cannot deactivate your own account")
    user.active = False
    for t in db.execute(select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False))).scalars():
        t.revoked = True
    audit(db, admin, "user.deactivate", "user", user.id, {"username": user.username}, request)
    db.commit()
    db.refresh(user)
    return _user_out(user)


@router.post("/users/{user_id}/activate", response_model=UserAdminOut)
def activate_user(user_id: int, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    user.active = True
    user.failed_logins = 0
    user.locked_until = None
    audit(db, admin, "user.activate", "user", user.id, {"username": user.username}, request)
    db.commit()
    db.refresh(user)
    return _user_out(user)


@router.get("/users/{user_id}/activity", response_model=UserActivity)
def user_activity(user_id: int, db: Session = Depends(get_db), _: User = Depends(manage_users)):
    user = db.execute(select(User).options(selectinload(User.scopes)).where(User.id == user_id)).scalars().first()
    if user is None:
        raise HTTPException(404, "User not found")
    devices = []
    for d in db.execute(select(Device).where(Device.user_id == user_id).order_by(Device.last_sync_at.desc().nullslast())).scalars():
        o = DeviceOut.model_validate(d)
        o.username, o.full_name = user.username, user.full_name
        devices.append(o)
    recent = []
    for a in db.execute(select(AuditLog).where(AuditLog.user_id == user_id).order_by(AuditLog.at.desc()).limit(50)).scalars():
        o = AuditOut.model_validate(a)
        o.user_name, o.username = user.full_name, user.username
        recent.append(o)
    counts = {
        "errors_logged": db.execute(select(func.count()).select_from(ErrorRecord).where(ErrorRecord.user_id == user_id)).scalar_one(),
        "daily_reports": db.execute(select(func.count()).select_from(DqmDailyReport).where(DqmDailyReport.created_by == user_id)).scalar_one(),
        "checkouts": db.execute(select(func.count()).select_from(ExitCheckout).where(ExitCheckout.created_by == user_id)).scalar_one(),
        "logins": db.execute(select(func.count()).select_from(AuditLog).where(AuditLog.user_id == user_id, AuditLog.action == "auth.login")).scalar_one(),
    }
    return UserActivity(user=_user_out(user), devices=devices, recent=recent, counts=counts)


def _staff_code(value: str | None) -> str | None:
    """FM-Bo-001 / DQM-Bo-001 (the frame's FM-41-001 is accepted and converted); blank clears it."""
    return canonical_staff_code(value)


def _initial_password() -> str:
    """10 readable characters (no look-alikes): easy to read out and type on a tablet."""
    alphabet = [c for c in string.ascii_letters + string.digits if c not in "0O1lI"]
    return "".join(secrets.choice(alphabet) for _ in range(10))


def _next_officer_number(db: Session, district: District, abbr: str) -> int:
    """One more than the highest number used by this district's officers, on accounts or on SAs."""
    highest = 0
    codes = list(db.execute(select(User.staff_code).where(User.staff_code.ilike(f"%-{abbr}-%"))).scalars())
    for mc, dc in db.execute(select(Team.monitor_code, Team.dqm_code).where(Team.district_id == district.id)):
        codes += [mc, dc]
    for code in codes:
        parts = (code or "").split("-")
        if len(parts) == 3 and parts[1].lower() == abbr.lower() and parts[2].isdigit():
            highest = max(highest, int(parts[2]))
    return highest + 1


@router.post("/users/officer-pair", response_model=OfficerPairOut, status_code=201)
def create_officer_pair(body: OfficerPairIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    """Create a Field Monitor and the DQM officer linked to them, in one district: FM-Bo-048 and DQM-Bo-048.
    The staff code is the username (sign-in ignores case) and stands in as the name until edited.
    The pair shares the SAs that carry these codes; assign SAs on the Workload page if none do yet."""
    district = db.get(District, body.district_id)
    if district is None:
        raise HTTPException(404, "District not found")
    abbr = district_abbreviation(district.code)
    number = body.number or _next_officer_number(db, district, abbr)
    fm_code, dqm_code = f"FM-{abbr}-{number:03d}", f"DQM-{abbr}-{number:03d}"
    for code in (fm_code, dqm_code):
        clash = db.execute(select(User).where(or_(User.staff_code == code, User.username == code.lower()))).scalars().first()
        if clash:
            raise HTTPException(409, f"{code} already exists ({clash.full_name}); choose another number")
    out = []
    for code, role, name, phone, password in (
        (fm_code, Role.FIELD_MONITOR, body.fm_full_name, body.fm_phone, body.fm_password),
        (dqm_code, Role.DISTRICT_DQM, body.dqm_full_name, body.dqm_phone, body.dqm_password),
    ):
        password = password or _initial_password()
        user = User(username=code.lower(), password_hash=hash_password(password), full_name=(name or "").strip() or code, phone=(phone or "").strip() or None, role=role, staff_code=code, must_change_password=True)
        user.scopes.append(UserScope(district_id=district.id))
        db.add(user)
        out.append(CreatedAccount(username=code.lower(), staff_code=code, role=role.value, district=district.name, password=password))
    db.flush()
    sa_count = db.execute(select(func.count()).select_from(Team).where(Team.active.is_(True), or_(Team.monitor_code == fm_code, Team.dqm_code == dqm_code))).scalar_one()
    audit(db, admin, "user.create_pair", "district", district.id, {"district": district.name, "usernames": [o.username for o in out], "sa_count": sa_count}, request)
    db.commit()
    return OfficerPairOut(field_monitor=out[0], dqm=out[1], sa_count=sa_count)


@router.post("/users", response_model=UserAdminOut, status_code=201)
def create_user(body: UserCreate, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    username = body.username.strip().lower()
    if db.execute(select(User).where(User.username == username)).scalars().first():
        raise HTTPException(409, "Username already exists")
    user = User(username=username, password_hash=hash_password(body.password), full_name=body.full_name, phone=body.phone, role=body.role, staff_code=_staff_code(body.staff_code), tier=body.tier, designation=body.designation, active_from=body.active_from, active_until=body.active_until, must_change_password=True)
    db.add(user)
    db.flush()
    _set_scopes(db, user, body.district_ids, body.region_ids, body.chiefdom_codes)
    audit(db, admin, "user.create", "user", user.id, {"username": username, "role": body.role, "district_ids": body.district_ids, "region_ids": body.region_ids, "chiefdom_codes": body.chiefdom_codes}, request)
    db.commit()
    db.refresh(user)
    return _user_out(user)


@router.patch("/users/{user_id}", response_model=UserAdminOut)
def update_user(user_id: int, body: UserUpdate, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    before = snapshot(user)
    before_scopes = sorted((s.region_id or 0, s.district_id or 0, s.chiefdom_code or "") for s in user.scopes)
    for field in ("full_name", "phone", "role", "active"):
        value = getattr(body, field)
        if value is not None:
            setattr(user, field, value)
    if body.staff_code is not None:
        user.staff_code = _staff_code(body.staff_code)
    for field in ("active_from", "active_until", "tier", "designation"):
        if field in body.model_fields_set:
            setattr(user, field, getattr(body, field))
    if body.password:
        user.must_change_password = True
    if body.password:
        user.password_hash = hash_password(body.password)
        user.failed_logins = 0
        user.locked_until = None
    if body.district_ids is not None or body.region_ids is not None:
        _set_scopes(db, user, body.district_ids or [], body.region_ids or [], body.chiefdom_codes)
    after_scopes = sorted((s.region_id or 0, s.district_id or 0, s.chiefdom_code or "") for s in user.scopes)
    changes = diff(before, snapshot(user), ignore=("updated_at", "password_hash", "failed_logins", "locked_until"))
    if body.password:
        changes["password"] = ["***", "reset"]
    if before_scopes != after_scopes:
        changes["scopes"] = [before_scopes, after_scopes]
    audit(db, admin, "user.update", "user", user.id, {"username": user.username, "changes": changes}, request)
    db.commit()
    db.refresh(user)
    return _user_out(user)


# ---- Roles and permissions ---------------------------------------------------


@router.get("/permissions", response_model=list[PermissionInfo])
def permissions(_: User = Depends(require_web)):
    return [PermissionInfo(code=c, group=g, description=d) for c, (g, d) in PERMISSIONS.items()]


@router.get("/roles", response_model=RoleMatrix)
def roles(db: Session = Depends(get_db), _: User = Depends(manage_roles)):
    return RoleMatrix(
        roles=permission_service.role_matrix(db),
        defaults={r.value: sorted(c) for r, c in DEFAULT_ROLE_PERMISSIONS.items()},
        permissions=[PermissionInfo(code=c, group=g, description=d) for c, (g, d) in PERMISSIONS.items()],
    )


@router.put("/roles/{role}", response_model=RoleMatrix)
def set_role(role: Role, body: RolePermissionsIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_roles)):
    if role == Role.ADMIN and admin.role == Role.ADMIN and ("roles.manage" not in body.codes or "users.manage" not in body.codes):
        raise HTTPException(400, "The Administrator role must keep users.manage and roles.manage")
    before = sorted(permission_service.role_permissions(db, role))
    try:
        after = permission_service.set_role_permissions(db, role, body.codes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(db, admin, "role.permissions", "role", role.value, {"added": sorted(set(after) - set(before)), "removed": sorted(set(before) - set(after))}, request)
    db.commit()
    return roles(db, admin)


@router.get("/users/{user_id}/permissions", response_model=UserPermissionsOut)
def user_permissions(user_id: int, db: Session = Depends(get_db), _: User = Depends(manage_roles)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    overrides = permission_service.user_overrides(db, user_id)
    return UserPermissionsOut(
        user_id=user_id, role=user.role, role_codes=sorted(permission_service.role_permissions(db, user.role)),
        grant=sorted(c for c, g in overrides.items() if g), revoke=sorted(c for c, g in overrides.items() if not g),
        effective=sorted(permission_service.effective_permissions(db, user)),
    )


@router.put("/users/{user_id}/permissions", response_model=UserPermissionsOut)
def set_user_permissions(user_id: int, body: UserPermissionsIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_roles)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if user.id == admin.id and "roles.manage" in body.revoke:
        raise HTTPException(400, "You cannot revoke your own roles.manage right")
    before = permission_service.user_overrides(db, user_id)
    try:
        after = permission_service.set_user_overrides(db, user_id, body.grant, body.revoke)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(db, admin, "user.permissions", "user", user_id, {"username": user.username, "before": before, "after": after}, request)
    db.commit()
    return user_permissions(user_id, db, admin)


# ---- Devices ---------------------------------------------------------------


@router.get("/devices", response_model=list[DeviceOut])
def list_devices(db: Session = Depends(get_db), _: User = Depends(require_web)):
    rows = db.execute(select(Device, User).join(User, User.id == Device.user_id).order_by(Device.last_sync_at.desc().nullslast())).all()
    out = []
    for device, user in rows:
        d = DeviceOut.model_validate(device)
        d.username = user.username
        d.full_name = user.full_name
        out.append(d)
    return out


@router.patch("/devices/{device_id}", response_model=DeviceOut)
def set_device_status(device_id: str, body: DeviceStatusUpdate, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_devices)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(404, "Device not found")
    previous = device.status
    device.status = body.status
    audit(db, admin, "device.status", "device", device_id, {"from": previous, "to": body.status, "model": device.model}, request)
    db.commit()
    db.refresh(device)
    user = db.get(User, device.user_id)
    d = DeviceOut.model_validate(device)
    d.username = user.username if user else None
    d.full_name = user.full_name if user else None
    return d


# ---- Reference lists -------------------------------------------------------


@router.get("/reference/regions", response_model=list[RegionOut])
def regions(db: Session = Depends(get_db), _: User = Depends(require_web)):
    return db.execute(select(Region).order_by(Region.name)).scalars().all()


@router.get("/reference/districts", response_model=list[DistrictOut])
def districts(db: Session = Depends(get_db), user: User = Depends(require_web)):
    """The districts the signed-in user may see: a district officer gets only their own district(s)."""
    q = select(District).order_by(District.name)
    scope = district_ids_for(db, user)
    if scope is not None:
        q = q.where(District.id.in_(scope))
    return db.execute(q).scalars().all()


def _in_area(db: Session, user: User, q):
    """Keep only the teams (SAs) the signed-in user may see. Staff lists carry names and phones, so they follow the same rule."""
    scope = district_ids_for(db, user)
    if scope is not None:
        q = q.where(Team.district_id.in_(scope))
    assigned = assigned_team_ids_for(db, user)
    if assigned is not None and "dashboard.whole_district" not in permission_service.effective_permissions(db, user):
        q = q.where(Team.id.in_(assigned))  # a district officer picks among their own SAs only
    return q


@router.get("/reference/teams", response_model=list[TeamOut])
def teams(district_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_web)):
    q = _in_area(db, user, select(Team).order_by(Team.code))
    if district_id:
        q = q.where(Team.district_id == district_id)
    return db.execute(q).scalars().all()


@router.get("/reference/workload", response_model=list[WorkloadRow])
def workload(district_id: int | None = None, search: str | None = None, db: Session = Depends(get_db), user: User = Depends(require_web)):
    """SAs with the Field Monitor and DQM responsible for each (from the workload frame), scoped like the rest of the dashboard."""
    q = select(Team).where(Team.active.is_(True)).order_by(Team.code)
    scope = district_ids_for(db, user)
    if scope is not None:
        q = q.where(Team.district_id.in_(scope))
    chiefdoms = chiefdom_codes_for(user)
    if chiefdoms is not None:
        q = q.where(in_chiefdoms(Team.code, chiefdoms))
    if district_id:
        q = q.where(Team.district_id == district_id)
    if search:
        like = f"%{search.strip()}%"
        q = q.where(or_(Team.code.ilike(like), Team.name.ilike(like), Team.monitor_code.ilike(like), Team.dqm_code.ilike(like), Team.chiefdom.ilike(like)))
    teams_rows = db.execute(q).scalars().all()
    districts = {d.id: d.name for d in db.execute(select(District)).scalars()}
    codes = {t.monitor_code for t in teams_rows if t.monitor_code} | {t.dqm_code for t in teams_rows if t.dqm_code}
    names: dict[str, str] = {}
    if codes:
        for u in db.execute(select(User).where(User.staff_code.in_(codes), User.active.is_(True))).scalars():
            names.setdefault(u.staff_code, u.full_name)
    return [
        WorkloadRow(
            team_id=t.id, district_id=t.district_id, district=districts.get(t.district_id, ""), code=t.code, name=t.name, chiefdom=t.chiefdom, ea_count=t.ea_count,
            monitor_code=t.monitor_code, monitor_name=names.get(t.monitor_code) if t.monitor_code else None,
            dqm_code=t.dqm_code, dqm_name=names.get(t.dqm_code) if t.dqm_code else None,
        )
        for t in teams_rows
    ]


@router.get("/reference/officers", response_model=list[OfficerOut])
def officers(district_id: int, db: Session = Depends(get_db), user: User = Depends(require_web)):
    """Field Monitors and DQM officers of one district: accounts with a staff code, plus codes that
    appear on the district's SAs without an account yet. Used to pick the new officer when reassigning."""
    scope = district_ids_for(db, user)
    if scope is not None and district_id not in scope:
        raise HTTPException(403, "District outside your scope")
    counts: dict[str, int] = {}
    for mc, dc in db.execute(select(Team.monitor_code, Team.dqm_code).where(Team.district_id == district_id, Team.active.is_(True))):
        for c in (mc, dc):
            if c:
                counts[c] = counts.get(c, 0) + 1
    out: dict[str, OfficerOut] = {}
    q = (
        select(User).join(UserScope, UserScope.user_id == User.id)
        .where(User.staff_code.is_not(None), User.active.is_(True), UserScope.district_id == district_id, User.role.in_([Role.FIELD_MONITOR, Role.DISTRICT_DQM]))
    )
    for u in db.execute(q).scalars():
        out[u.staff_code] = OfficerOut(staff_code=u.staff_code, role=u.role.value, district_id=district_id, full_name=u.full_name, user_id=u.id, sa_count=counts.get(u.staff_code, 0))
    for code, n in counts.items():
        if code not in out:
            out[code] = OfficerOut(staff_code=code, role=staff_code_role(code) or "FIELD_MONITOR", district_id=district_id, sa_count=n)
    return sorted(out.values(), key=lambda o: (o.role, o.staff_code))


@router.post("/reference/workload/accounts", response_model=WorkloadAccountsOut)
def create_workload_accounts(request: Request, district_id: int | None = None, db: Session = Depends(get_db), admin: User = Depends(manage_users)):
    """Create an account for every Field Monitor and DQM officer named in the workload who has none yet:
    username and name = the staff code, role from the code, scope = the SA's district, a generated
    initial password (returned once). Field Monitors get the tablet right, DQM officers the district
    dashboard rights, through their roles. Safe to repeat: existing accounts are left alone."""
    q = select(Team.district_id, Team.monitor_code, Team.dqm_code).where(Team.active.is_(True))
    scope = district_ids_for(db, admin)
    if scope is not None:
        q = q.where(Team.district_id.in_(scope))
    if district_id:
        q = q.where(Team.district_id == district_id)
    wanted: dict[str, int] = {}  # staff code -> district id
    for did, mc, dc in db.execute(q):
        for code in (mc, dc):
            if code:
                wanted.setdefault(code, did)
    if not wanted:
        raise HTTPException(400, "No workload loaded yet: import the workload frame on the Reference lists page first")
    have = set(db.execute(select(User.staff_code).where(User.staff_code.in_(list(wanted)))).scalars().all())
    taken = set(db.execute(select(User.username).where(User.username.in_([c.lower() for c in wanted]))).scalars().all())
    districts = {d.id: d for d in db.execute(select(District)).scalars()}
    created: list[CreatedAccount] = []
    for code in sorted(wanted):
        if code in have:
            continue
        role = staff_code_role(code)
        username = code.lower()
        if role is None or username in taken:
            continue
        password = _initial_password()
        user = User(username=username, password_hash=hash_password(password), full_name=code, role=Role(role), staff_code=code, must_change_password=True)
        user.scopes.append(UserScope(district_id=wanted[code]))
        db.add(user)
        created.append(CreatedAccount(username=username, staff_code=code, role=role, district=districts[wanted[code]].name, password=password))
    db.flush()
    audit(db, admin, "workload.accounts", "district", district_id, {"created": [c.username for c in created], "existing": len(have)}, request)
    db.commit()
    return WorkloadAccountsOut(created=created, existing=len(have))


@router.patch("/reference/workload/assign", response_model=list[WorkloadRow])
def assign_workload(body: WorkloadAssignIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(require_perm("workload.assign"))):
    """Reassign SAs to another Field Monitor and/or DQM officer of the same district, for example to
    share a heavy workload. The tablets concerned refresh their SAs at the next sync."""
    if not body.team_ids:
        raise HTTPException(400, "Choose at least one SA")
    teams_rows = db.execute(select(Team).where(Team.id.in_(body.team_ids))).scalars().all()
    if len(teams_rows) != len(set(body.team_ids)):
        raise HTTPException(404, "Some SAs were not found")
    district_ids = {t.district_id for t in teams_rows}
    if len(district_ids) != 1:
        raise HTTPException(400, "Choose SAs of one district at a time")
    district = db.get(District, district_ids.pop())
    scope = district_ids_for(db, admin)
    if scope is not None and district.id not in scope:
        raise HTTPException(403, "District outside your scope")

    def check(code: str | None, prefix: str, role: Role, label: str) -> str | None:
        if code is None:
            return None
        if code.strip() == "":
            return ""
        code = canonical_staff_code(code)
        if staff_code_role(code) != role.value:
            raise HTTPException(400, f"{code} is not a {label} code (expected {prefix}-{district_abbreviation(district.code)}-nnn)")
        account = db.execute(select(User).where(User.staff_code == code, User.active.is_(True))).scalars().first()
        if account is not None:
            if account.role != role:
                raise HTTPException(400, f"{code} belongs to {account.full_name}, who is not a {label}")
            if district.id not in (district_ids_for(db, account) or []):
                raise HTTPException(400, f"{account.full_name} ({code}) is not assigned to {district.name}; SAs stay within their district")
        elif staff_code_district(code) != district.code:
            raise HTTPException(400, f"{code} is a code of another district, not {district.name} ({district_abbreviation(district.code)}); SAs stay within their district")
        return code

    new_fm = check(body.monitor_code, "FM", Role.FIELD_MONITOR, "Field Monitor")
    new_dqm = check(body.dqm_code, "DQM", Role.DISTRICT_DQM, "DQM officer")
    if new_fm is None and new_dqm is None:
        raise HTTPException(400, "Choose a Field Monitor and/or a DQM officer")
    changes = []
    for t in teams_rows:
        before = (t.monitor_code, t.dqm_code)
        if new_fm is not None:
            t.monitor_code = new_fm or None
        if new_dqm is not None:
            t.dqm_code = new_dqm or None
        if before != (t.monitor_code, t.dqm_code):
            changes.append({"sa": t.code, "from": list(before), "to": [t.monitor_code, t.dqm_code]})
    audit(db, admin, "workload.assign", "district", district.id, {"district": district.name, "monitor_code": new_fm, "dqm_code": new_dqm, "sas": [t.code for t in teams_rows], "changes": changes[:200]}, request)
    db.commit()
    ids = [t.id for t in teams_rows]
    return [r for r in workload(district_id=district.id, search=None, db=db, user=admin) if r.team_id in ids]


@router.get("/reference/supervisors", response_model=list[SupervisorOut])
def supervisors(team_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_web)):
    q = _in_area(db, user, select(Supervisor).join(Team, Team.id == Supervisor.team_id)).order_by(Supervisor.name)
    if team_id:
        q = q.where(Supervisor.team_id == team_id)
    return db.execute(q).scalars().all()


@router.get("/reference/enumerators", response_model=list[EnumeratorOut])
def enumerators(team_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_web)):
    q = _in_area(db, user, select(Enumerator).join(Team, Team.id == Enumerator.team_id)).order_by(Enumerator.name)
    if team_id:
        q = q.where(Enumerator.team_id == team_id)
    return db.execute(q).scalars().all()


@router.get("/reference/eas", response_model=list[EAOut])
def eas(team_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_web)):
    q = _in_area(db, user, select(EnumerationArea).join(Team, Team.id == EnumerationArea.team_id)).order_by(EnumerationArea.code)
    if team_id:
        q = q.where(EnumerationArea.team_id == team_id)
    return db.execute(q).scalars().all()


@router.get("/reference/categories", response_model=list[PickListOut])
def categories(db: Session = Depends(get_db), _: User = Depends(require_web)):
    return db.execute(select(ErrorCategory).order_by(ErrorCategory.sort_order, ErrorCategory.name)).scalars().all()


@router.get("/reference/sources", response_model=list[PickListOut])
def sources(db: Session = Depends(get_db), _: User = Depends(require_web)):
    return db.execute(select(ErrorSource).order_by(ErrorSource.sort_order, ErrorSource.name)).scalars().all()


def _upsert_picklist(db: Session, model, body: PickListIn, admin: User, item_id: int | None, request: Request):
    if item_id is None:
        if db.execute(select(model).where(model.code == body.code)).scalars().first():
            raise HTTPException(409, "Code already exists")
        row = model(**body.model_dump())
        db.add(row)
        audit(db, admin, f"{model.__tablename__}.create", model.__tablename__, body.code, body.model_dump(), request)
    else:
        row = db.get(model, item_id)
        if row is None:
            raise HTTPException(404, "Not found")
        before = snapshot(row)
        for k, v in body.model_dump().items():
            setattr(row, k, v)
        audit(db, admin, f"{model.__tablename__}.update", model.__tablename__, body.code, {"changes": diff(before, snapshot(row))}, request)
    db.commit()
    db.refresh(row)
    return row


@router.post("/reference/categories", response_model=PickListOut, status_code=201)
def create_category(body: PickListIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_reference)):
    return _upsert_picklist(db, ErrorCategory, body, admin, None, request)


@router.put("/reference/categories/{item_id}", response_model=PickListOut)
def update_category(item_id: int, body: PickListIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_reference)):
    return _upsert_picklist(db, ErrorCategory, body, admin, item_id, request)


@router.post("/reference/sources", response_model=PickListOut, status_code=201)
def create_source(body: PickListIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_reference)):
    return _upsert_picklist(db, ErrorSource, body, admin, None, request)


@router.put("/reference/sources/{item_id}", response_model=PickListOut)
def update_source(item_id: int, body: PickListIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_reference)):
    return _upsert_picklist(db, ErrorSource, body, admin, item_id, request)


@router.post("/reference/import", response_model=ImportResult)
async def import_reference(
    request: Request,
    file: UploadFile = File(...),
    region: str | None = None,
    dry_run: bool = Query(default=False, description="Preview: report what the file would change without saving anything"),
    db: Session = Depends(get_db),
    admin: User = Depends(manage_reference),
):
    content = await file.read()
    result = import_service.import_reference(db, file.filename or "import.csv", content, region, dry_run=dry_run)
    if dry_run:
        return result
    import json as _json
    db.add(MefmFrameVersion(
        filename=file.filename or "import.csv", applied_by=admin.id, rows=result.rows,
        counts=_json.dumps({"regions": result.regions, "districts": result.districts, "chiefdoms": result.chiefdoms, "sections": result.sections, "teams": result.teams, "supervisors": result.supervisors, "enumerators": result.enumerators, "eas": result.eas, "assigned": result.assigned}),
        changes=_json.dumps({"updated": result.updated, "removed": result.removed, "warnings": len(result.warnings)}),
    ))
    audit(db, admin, "reference.import", "file", file.filename, f"rows={result.rows} teams={result.teams} eas={result.eas} chiefdoms={result.chiefdoms} sections={result.sections}", request)
    db.commit()
    return result


# ---- ToT class practice set (practice workload + shared-password practice accounts) ----------


@router.get("/reference/practice", response_model=PracticeStatus)
def practice_status(db: Session = Depends(get_db), _: User = Depends(manage_reference)):
    from app.services import tot_practice

    return PracticeStatus(**tot_practice.status(db))


manage_practice = require_perm("users.manage", "reference.manage")


@router.post("/reference/practice", response_model=PracticeLoadOut)
def practice_load(body: PracticeLoadIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_practice)):
    """Assign the shipped practice workload to the SAs and create every practice DQM / FM account."""
    import json as _json

    from app.services import tot_practice

    if not tot_practice.WORKBOOK.exists():
        raise HTTPException(status_code=404, detail="The practice workbook is not on this server")
    counts = tot_practice.load(db, body.dqm_password, body.fm_password, reset_passwords=body.reset_passwords)
    db.add(MefmFrameVersion(filename=tot_practice.WORKBOOK.name, applied_by=admin.id, rows=counts["rows"],
                            counts=_json.dumps({"assigned": counts["sas_assigned"]}), changes=_json.dumps({"practice_accounts": counts["accounts_created"]}), note="ToT practice set"))
    audit(db, admin, "practice.load", "system", None, {k: v for k, v in counts.items() if k != "warnings"}, request)
    db.commit()
    return PracticeLoadOut(**counts)


@router.delete("/reference/practice", response_model=PracticeRemoveOut)
def practice_remove(request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_practice)):
    """After the training: delete the practice accounts and clear the practice codes from the SAs."""
    from app.services import tot_practice

    counts = tot_practice.remove(db)
    audit(db, admin, "practice.remove", "system", None, counts, request)
    db.commit()
    return PracticeRemoveOut(**counts)


# ---- Clean all practice data before the fieldwork ----------


@router.get("/practice-data", response_model=dict[str, int])
def practice_data(db: Session = Depends(get_db), user: User = Depends(manage_practice)):
    from app.services import practice_cleanup

    if user.role != Role.ADMIN:
        raise HTTPException(status_code=403, detail="Administrators only")
    return practice_cleanup.counts(db)


@router.post("/practice-data/clean", response_model=dict[str, int])
def practice_data_clean(body: PracticeCleanIn, request: Request, db: Session = Depends(get_db), user: User = Depends(manage_practice)):
    """Delete the practice data for good. `seen` are the counts the administrator confirmed: anything added since stops it."""
    from app.services import practice_cleanup

    if user.role != Role.ADMIN:
        raise HTTPException(status_code=403, detail="Administrators only")
    if body.confirm != "DELETE":
        raise HTTPException(status_code=400, detail="Type DELETE to confirm")
    if practice_cleanup.counts(db) != body.seen:
        raise HTTPException(status_code=409, detail="The records have changed since the counts were shown. Check the new counts and confirm again.")
    out = practice_cleanup.clean(db)
    audit(db, user, "practice.clean", "system", None, out, request)
    db.commit()
    return out


@router.get("/reference/frame-versions", response_model=list[FrameVersionOut])
def frame_versions(db: Session = Depends(get_db), _: User = Depends(require_web)):
    import json as _json
    rows = db.execute(select(MefmFrameVersion).order_by(MefmFrameVersion.id.desc()).limit(50)).scalars().all()
    names = {u.id: u.full_name for u in db.execute(select(User).where(User.id.in_([r.applied_by for r in rows if r.applied_by]))).scalars()} if rows else {}
    return [FrameVersionOut(id=r.id, filename=r.filename, applied_by=names.get(r.applied_by), applied_at=r.created_at, rows=r.rows, counts=_json.loads(r.counts), changes=_json.loads(r.changes)) for r in rows]


# ---- Settings and audit ----------------------------------------------------


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), _: User = Depends(require_web)):
    return current_settings(db)


@router.put("/settings")
def put_settings(body: SettingsUpdate, request: Request, db: Session = Depends(get_db), admin: User = Depends(manage_settings)):
    before = current_settings(db)
    for key, value in body.model_dump(exclude_none=True).items():
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value=str(value)))
        else:
            row.value = str(value)
    db.flush()
    audit(db, admin, "settings.update", "setting", None, {"changes": diff(before, current_settings(db))}, request)
    db.commit()
    return current_settings(db)


@router.get("/audit", response_model=list[AuditOut])
def audit_log(
    user_id: int | None = None,
    action: str | None = None,
    entity: str | None = None,
    entity_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=200, le=2000),
    db: Session = Depends(get_db),
    _: User = Depends(view_audit),
):
    q = select(AuditLog, User).outerjoin(User, User.id == AuditLog.user_id).order_by(AuditLog.at.desc())
    if user_id:
        q = q.where(AuditLog.user_id == user_id)
    if action:
        q = q.where(AuditLog.action.ilike(f"{action}%"))
    if entity:
        q = q.where(AuditLog.entity == entity)
    if entity_id:
        q = q.where(AuditLog.entity_id == entity_id)
    if date_from:
        q = q.where(AuditLog.at >= datetime.combine(date_from, time.min, tzinfo=timezone.utc))
    if date_to:
        q = q.where(AuditLog.at <= datetime.combine(date_to, time.max, tzinfo=timezone.utc))
    out = []
    for row, user in db.execute(q.limit(limit)):
        a = AuditOut.model_validate(row)
        a.user_name = user.full_name if user else None
        a.username = user.username if user else None
        out.append(a)
    return out


@router.get("/audit/actions", response_model=list[str])
def audit_actions(db: Session = Depends(get_db), _: User = Depends(view_audit)):
    return sorted({a for (a,) in db.execute(select(AuditLog.action).distinct())})
