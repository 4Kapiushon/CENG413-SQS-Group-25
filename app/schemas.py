"""Request and response models for the tracker API.

Every request model rejects unknown fields (extra="forbid"), so a client cannot
set id, project_id, archived_at or timestamps through the body. Text is trimmed;
an empty optional text becomes null; a required field cannot be set to null.
"""
from datetime import date, datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from app.models import TESTER_NAME_MAX, TITLE_MAX
from app.status import RequirementStatus, TestStatus

DESCRIPTION_MAX = 5_000
CRITERIA_MAX = 10_000
STEP_TEXT_MAX = 2_000
STEPS_MAX = 100

Priority = Literal["low", "medium", "high", "critical"]
StepResult = Literal["passed", "failed", "not_run"]
SprintState = Literal["planned", "active", "closed"]
Role = Literal["pm", "ba", "qa"]


def _strip(value):
    return value.strip() if isinstance(value, str) else value


def _strip_or_none(value):
    value = _strip(value)
    return None if value == "" else value


Title = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=TITLE_MAX)]
# The length limit sits on the str part, so a blank text that became None is not length-checked.
Description = Annotated[
    Annotated[str, Field(max_length=DESCRIPTION_MAX)] | None, BeforeValidator(_strip_or_none)
]
Criteria = Annotated[
    Annotated[str, Field(max_length=CRITERIA_MAX)] | None, BeforeValidator(_strip_or_none)
]
TesterName = Annotated[
    Annotated[str, Field(max_length=TESTER_NAME_MAX)] | None, BeforeValidator(_strip_or_none)
]
StepText = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=STEP_TEXT_MAX)]


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _not_null(value):
    if value is None:
        raise ValueError("must not be null")
    return value


# --- Projects -----------------------------------------------------------------

class ProjectCreate(RequestModel):
    name: Title
    description: Description = None


class ProjectUpdate(RequestModel):
    name: Title | None = None
    description: Description = None

    _name_not_null = field_validator("name")(_not_null)


# --- Epics --------------------------------------------------------------------

class EpicCreate(RequestModel):
    title: Title
    description: Description = None
    priority: Priority = "medium"


class EpicUpdate(RequestModel):
    title: Title | None = None
    description: Description = None
    priority: Priority | None = None

    _title_not_null = field_validator("title")(_not_null)
    _priority_not_null = field_validator("priority")(_not_null)


# --- Requirements -------------------------------------------------------------

class RequirementCreate(RequestModel):
    title: Title
    description: Description = None
    acceptance_criteria: Criteria = None
    epic_id: int | None = Field(default=None, gt=0)


class RequirementUpdate(RequestModel):
    title: Title | None = None
    description: Description = None
    acceptance_criteria: Criteria = None
    epic_id: int | None = Field(default=None, gt=0)  # null removes the requirement from its epic

    _title_not_null = field_validator("title")(_not_null)


# --- Test cases, steps, links, runs ----------------------------------------------

class StepIn(RequestModel):
    action: StepText
    expected_result: StepText


Steps = Annotated[list[StepIn], Field(max_length=STEPS_MAX)]


class TestCaseCreate(RequestModel):
    __test__ = False
    title: Title
    description: Description = None
    steps: Steps = []


class TestCaseUpdate(RequestModel):
    __test__ = False
    title: Title | None = None
    description: Description = None

    _title_not_null = field_validator("title")(_not_null)


class StepsReplace(RequestModel):
    """The whole ordered step list. Steps not in it are removed (ADR-003)."""
    steps: Steps


class RequirementLink(RequestModel):
    requirement_id: int = Field(gt=0)


class RunCreate(RequestModel):
    tester_name: TesterName = None
    note: Description = None


class StepResultUpdate(RequestModel):
    result: StepResult | None = None
    actual_result: Description = None

    _result_not_null = field_validator("result")(_not_null)


# --- Sprints ------------------------------------------------------------------

class SprintCreate(RequestModel):
    name: Title
    goal: Description = None
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def _dates_in_order(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        return self


class SprintUpdate(SprintCreate):
    """Name, goal and dates. The state changes only through start and close."""
    name: Title | None = None

    _name_not_null = field_validator("name")(_not_null)


# --- Login and members (phase 5a) ------------------------------------------------
# Passwords and the registration code are plain str with no length constraint here:
# app/api_auth.py checks them itself, so a validation error never echoes them back.

class RegisterRequest(RequestModel):
    username: str
    password: str
    registration_code: str
    display_name: str | None = None


class LoginRequest(RequestModel):
    username: str
    password: str


class MemberAdd(RequestModel):
    username: str
    role: Role


class MemberUpdate(RequestModel):
    role: Role


# --- Responses ----------------------------------------------------------------

class ResponseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectOut(ResponseModel):
    id: int
    name: str
    description: str | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    my_role: Role = Field(description="Your role in this project.")


class MeOut(BaseModel):
    id: int
    username: str
    display_name: str | None
    csrf_token: str = Field(description="Send as the X-CSRF-Token header on every write.")


class MemberOut(BaseModel):
    user_id: int
    username: str
    display_name: str | None
    role: Role


class EpicOut(ResponseModel):
    id: int
    project_id: int
    title: str
    description: str | None
    priority: Priority
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TestSummary(BaseModel):
    """Counts over the requirement's linked, non-archived test cases."""
    __test__ = False
    linked: int
    passed: int
    failed: int
    not_run: int


class SprintRef(BaseModel):
    id: int
    name: str
    state: SprintState


class RequirementOut(ResponseModel):
    id: int
    project_id: int
    epic_id: int | None
    title: str
    description: str | None
    acceptance_criteria: str | None
    created_at: datetime
    updated_at: datetime
    status: RequirementStatus = Field(description="Derived from linked tests; never stored.")
    tests: TestSummary
    sprint: SprintRef | None = Field(description="The planned or active sprint it is in, if any.")


class StepOut(ResponseModel):
    position: int
    action: str
    expected_result: str


class TestCaseOut(ResponseModel):
    __test__ = False
    id: int
    project_id: int
    title: str
    description: str | None
    copied_from_id: int | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    status: TestStatus = Field(description="Status of the latest run; never stored.")
    step_count: int
    last_run_at: datetime | None


class TestCaseDetail(TestCaseOut):
    __test__ = False
    steps: list[StepOut]


class RunOut(ResponseModel):
    id: int
    test_case_id: int
    tester_name: str | None
    note: str | None
    created_at: datetime
    status: TestStatus = Field(description="Derived from the step results; never stored.")
    passed: int
    failed: int
    not_run: int


class StepResultOut(ResponseModel):
    position: int
    action: str
    expected_result: str
    result: StepResult
    actual_result: str | None
    updated_at: datetime


class EvidenceOut(ResponseModel):
    """An evidence file's metadata. Never its contents: those come only from
    GET /api/evidence/{id}/file."""
    id: int
    run_id: int
    position: int
    filename: str
    content_type: Literal["image/png", "image/jpeg", "application/pdf"]
    size_bytes: int
    sha256: str
    uploaded_by: str = Field(description="Username of the QA analyst who attached it.")
    created_at: datetime


class SprintSummary(BaseModel):
    """Requirements per board column: live while open, as at close once closed."""
    total: int
    waiting_for_tests: int
    failed: int
    verified: int


class RequirementCounts(BaseModel):
    """A project's requirements (not deleted) per derived status."""
    total: int
    waiting_for_tests: int
    failed: int
    verified: int


class TestCaseCounts(BaseModel):
    """A project's test cases (not archived) per derived status."""
    total: int
    passed: int
    failed: int
    not_run: int


class EpicCounts(RequirementCounts):
    """One epic's requirements (not deleted) per derived status."""
    epic_id: int


class ActiveSprint(BaseModel):
    id: int
    name: str


class ProjectOverview(BaseModel):
    """Counts for the project's overview tiles: `GET /api/projects/{id}/overview`."""
    requirements: RequirementCounts
    test_cases: TestCaseCounts
    active_sprint: ActiveSprint | None
    epics: list[EpicCounts] = Field(
        description="Per epic (archived ones too) with at least one requirement; requirements without an epic are left out.")


class SprintOut(ResponseModel):
    id: int
    project_id: int
    name: str
    goal: str | None
    start_date: date | None
    end_date: date | None
    state: SprintState
    started_at: datetime | None
    closed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    summary: SprintSummary


class BoardCard(BaseModel):
    id: int
    title: str
    epic_id: int | None
    epic_title: str | None
    epic_priority: Priority | None
    status: RequirementStatus = Field(description="The card's column (as at close for a closed sprint).")
    live_status: RequirementStatus = Field(description="The requirement's status now.")
    tests: TestSummary
    deleted: bool = Field(description="Deleted since; only closed sprints keep such cards.")


class BoardColumns(BaseModel):
    waiting_for_tests: list[BoardCard]
    failed: list[BoardCard]
    verified: list[BoardCard]


class Board(BaseModel):
    sprint: SprintOut
    columns: BoardColumns


class RunDetail(RunOut):
    is_latest: bool = Field(description="Only the latest run of a test case takes results.")
    results: list[StepResultOut]


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_after: int | None = Field(
        description="Pass as ?after= to get the next page; null when this is the last page."
    )
