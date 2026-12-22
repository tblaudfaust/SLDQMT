from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.exit_checkout import CheckoutStatus, ClearanceDecision, StaffRole

CHECKLIST = [
    (1, "Assigned workload completed at 80 - 100%."),
    (2, "All assigned areas, structures, buildings and households covered."),
    (3, "Listed households reconciled with enumerated households."),
    (4, "Listed population reconciled with enumerated population."),
    (5, "Any household or population reduction/spike explained and validated."),
    (6, "All partial and incomplete cases are completed or given an approved final status."),
    (7, "All required household revisits and supervisor follow-ups completed."),
    (8, "All applicable CAPI sections are completed in line with census methodology."),
    (9, "All supervisor corrections and DQMT issues resolved."),
    (10, "Final enumerator-to-supervisor synchronisation completed."),
    (11, "Paradata sync status and backup census data."),
    (12, "Comment on the integrity, conduct and attitude of the enumerator."),
]

ITEMS = [
    ("FINAL_SYNC", "Final supervisor to central server synchronisation completed."),
    ("TABLET", "Tablet and its accessories"),
    ("POWER_SIM", "Power bank and charger, SIM card"),
    ("PARADATA", "Paradata sync status and backup census data"),
]

ITEM_CODES = {code for code, _ in ITEMS}  # rows of items no longer on the form are dropped

# The steps in order: the Zonal officer certifies, the District DQM and the Deputy confirm (either may be first),
# the Regional DQM confirms last.
APPROVALS = [
    ("ZONAL_DQM", "Zonal Data Quality Manager"),
    ("DISTRICT_DQM", "District DQM (1)"),
    ("DEPUTY_DQM", "Deputy Data Quality Manager (2)"),
    ("REGIONAL_DQM", "Regional Data Quality Manager"),
]
# Rows typed on check-outs from before the four steps; shown only where they carry a name.
OLD_APPROVALS = [
    ("NATIONAL_DQM", "National Data Quality Manager"),
    ("DISTRICT_FC", "District Field Coordinator"),
    ("NATIONAL_FC", "National Field Coordinator"),
]
RECIPIENTS = ["District Statistician (DS)", "National Data Quality Manager", "National Field Coordinator"]

DECISIONS = {
    "CLEARED_PAYMENT": "Cleared for final payment / contract closure",
    "CLEARED_REDEPLOYMENT": "Cleared for redeployment",
    "CONDITIONAL": "Conditionally cleared, pending minor follow-up",
    "NOT_CLEARED": "Not cleared, pending resolution of outstanding issues",
}


class ChecklistRow(BaseModel):
    n: int = Field(ge=1, le=12)
    answer: str | None = Field(default=None, pattern="^(YES|NO)$")
    remarks: str = ""


class EaChecklist(BaseModel):
    code: str = Field(min_length=1, max_length=32)  # the 10-digit EA code
    name: str = ""
    checklist: list[ChecklistRow] = []


class TeamEa(BaseModel):
    code: str
    name: str = ""
    enumerator: str | None = None


class TeamStaff(BaseModel):
    role: StaffRole
    name: str
    login_id: str | None = None
    ea_code: str | None = None  # the enumerator's EA
    post: str | None = None  # the supervisor or enumerator ID


class StaffPerson(BaseModel):
    role: StaffRole
    name: str
    login_id: str | None = None  # the PHC code
    phone: str | None = None
    ea_code: str | None = None


class CertifiedPerson(StaffPerson):
    key: str = ""  # names the person when returning them for correction
    has_no: bool = False  # a No in the checklist of their EA: must be returned, not signed for
    returned_to: int | None = None  # the check-out with their correction
    payment: str | None = None


class ItemRow(BaseModel):
    item: str = Field(pattern="^(FINAL_SYNC|NO_UNSYNCED|TABLET|POWER_SIM|ID_LETTER|SD_CARD|PARADATA)$")
    returned: bool | None = None
    condition: str = ""
    clearance: str = ""


class PackRow(BaseModel):
    """One tablet of the SA pack: the post it belongs to, its serial number and what the officers check."""
    post: str = Field(min_length=1, max_length=32)  # the supervisor or enumerator ID
    role: StaffRole
    serial: str = Field(default="", max_length=64)
    no_password: bool = False
    returned: bool = False


class ApprovalRow(BaseModel):
    role: str = Field(pattern="^(ZONAL_DQM|DISTRICT_DQM|DEPUTY_DQM|REGIONAL_DQM|NATIONAL_DQM|DISTRICT_FC|NATIONAL_FC)$")
    name: str = ""
    comment: str = ""
    signed_on: date | None = None
    signed_by: int | None = None  # the account that signed; never taken from the form
    designation: str = ""  # the officer's post when they signed


class CheckoutIn(BaseModel):
    district_id: int | None = None
    team_id: int | None = None
    staff_name: str = Field(min_length=1, max_length=160)
    login_id: str | None = None
    role: StaffRole
    sa_ea_codes: str | None = None
    checklist: list[ChecklistRow] = []
    ea_checklists: list[EaChecklist] = []  # one per ticked EA of the team
    enumerator_conduct: str | None = None
    items: list[ItemRow] = []
    supervisor_conduct: str | None = None
    pack: list[PackRow] = []
    approvals: list[ApprovalRow] = []  # only the Zonal comment is read; the rest comes from who signs


class ClearanceIn(BaseModel):
    decision: ClearanceDecision
    outstanding_issues: str | None = None
    deadline: date | None = None
    decided_name: str | None = None


class SignIn(BaseModel):
    comment: str | None = None


class ReturnIn(BaseModel):
    reason: str = Field(min_length=1)
    staff: list[str] | None = None  # keys of the people to return; none = the whole check-out


class Recipient(BaseModel):
    title: str
    people: list[str] = []  # the accounts that hold the post, for this district


class CheckoutOut(BaseModel):
    id: int
    district_id: int
    district: str = ""
    region_id: int | None = None
    region: str = ""
    team_id: int | None
    team: str | None = None
    status: CheckoutStatus
    staff_name: str
    login_id: str | None
    role: StaffRole
    sa_ea_codes: str | None
    checklist: list[ChecklistRow] = []
    ea_checklists: list[EaChecklist] = []
    enumerator_conduct: str | None
    items: list[ItemRow] = []
    supervisor_conduct: str | None
    pack: list[PackRow] = []
    approvals: list[ApprovalRow] = []
    submitted_by: int | None
    submitted_at: datetime | None
    national_signed_by: int | None
    national_signed_name: str | None
    national_signed_at: datetime | None
    national_comment: str | None
    approved_at: datetime | None
    returned_name: str | None
    returned_at: datetime | None
    return_reason: str | None
    staff: list[CertifiedPerson] = []  # everybody this certification covers, once certified
    split_from: int | None = None
    recipients: list[Recipient] = []
    payment: str | None = None  # QUALIFIED, ON_HOLD, IN_CERTIFICATION
    waiting_for: list[str] = []  # the steps that can sign now
    can_confirm: bool = False  # the reader's own step is one of them
    can_return: bool = False
    decision: ClearanceDecision | None
    outstanding_issues: str | None
    deadline: date | None
    decided_name: str | None
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    delete_reason: str | None = None


class CheckoutListRow(BaseModel):
    id: int
    district_id: int
    district: str
    region: str
    team: str | None
    staff_name: str
    login_id: str | None
    role: StaffRole
    status: CheckoutStatus
    checklist_no: int
    items_missing: int
    waiting_for: list[str] = []
    my_turn: bool = False
    payment: str | None = None
    returned: bool = False
    decision: ClearanceDecision | None
    deadline: date | None
    submitted_at: datetime | None
    updated_at: datetime
    deleted_at: datetime | None = None


class StaffReportRow(StaffPerson):
    checkout_id: int
    sa_code: str | None
    sa_name: str | None
    district: str
    region: str
    payment: str
    approved_at: datetime | None
    approvals: list[ApprovalRow]
    district_id: int | None = None
    comment: str = ""  # census property not handed back, to deduct from the pay


class StaffReport(BaseModel):
    rows: list[StaffReportRow]
    total: int  # rows of the chosen status, before paging
    supervisors: int
    enumerators: int
    counts: dict[str, int]  # per payment status
    officer: str | None = None  # the officer whose certifications are listed


class BulkClearIn(BaseModel):
    district_id: int
    ids: list[int] | None = None  # none = every check-out of the district that is ready


class DeleteIn(BaseModel):
    reason: str


class ExitSummaryRow(BaseModel):
    key: int
    label: str
    total: int
    enumerators: int
    supervisors: int
    draft: int
    submitted: int
    national_signed: int
    cleared: int
    cleared_payment: int
    cleared_redeployment: int
    conditional: int
    not_cleared: int
    checklist_no: list[int]  # 12 counts, one per requirement
    items_missing: list[int]  # one count per item
    overdue_conditions: int  # NOT_CLEARED/CONDITIONAL with deadline passed


class PaymentSummaryRow(BaseModel):
    """Per district: the field staff by payment status, and the teams (SAs) whose check-out is complete."""
    key: int
    label: str
    staff_qualified: int = 0
    staff_in_certification: int = 0
    staff_on_hold: int = 0
    staff_owing: int = 0  # qualified, with census property not handed back
    teams: int = 0  # SAs of the district
    teams_complete: int = 0  # the supervisor's check-out carries all four signatures and nothing holds it
    teams_in_certification: int = 0


class ExitSummary(BaseModel):
    level: str
    unit_label: str
    title: str
    rows: list[ExitSummaryRow]
    districts: list[ExitSummaryRow]
    totals: ExitSummaryRow
    checklist_labels: list[str]
    item_labels: list[str]
    expected_staff: int | None  # supervisors + enumerators in the reference roster
    payment: list[PaymentSummaryRow] = []  # one line per district
    payment_total: PaymentSummaryRow | None = None
