from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.user import Role
from app.schemas.common import ORMModel


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    device_id: str | None = Field(default=None, max_length=36)


class RefreshRequest(BaseModel):
    refresh_token: str


class ScopeOut(ORMModel):
    region_id: int | None = None
    district_id: int | None = None
    chiefdom_code: str | None = None  # limits the district to one chiefdom (Zonal DQM)
    chiefdom: str | None = None


class UserOut(ORMModel):
    id: int
    username: str
    full_name: str
    phone: str | None = None
    role: Role
    active: bool
    last_login_at: datetime | None = None
    staff_code: str | None = None
    tier: str | None = None
    designation: str | None = None
    must_change_password: bool | None = False  # choose a new password before doing anything else (empty on old accounts = no)
    active_from: date | None = None
    active_until: date | None = None
    assigned_sas: int = 0  # SAs in this officer's workload (0 = none assigned, district scope applies)
    assigned_district_ids: list[int] = []  # the district(s) of those SAs
    district_ids: list[int] | None = None
    scopes: list[ScopeOut] = []
    permissions: list[str] = []


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut
    settings: dict[str, str]
