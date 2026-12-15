"""Request and response models for the tracker API.

Every request model rejects unknown fields (extra="forbid"), so a client cannot
set id, project_id, archived_at or timestamps through the body. Text is trimmed;
an empty optional text becomes null; a required field cannot be set to null.
"""
from datetime import datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.models import TITLE_MAX

DESCRIPTION_MAX = 5_000
CRITERIA_MAX = 10_000

Priority = Literal["low", "medium", "high", "critical"]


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


class EpicOut(ResponseModel):
    id: int
    project_id: int
    title: str
    description: str | None
    priority: Priority
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RequirementOut(ResponseModel):
    id: int
    project_id: int
    epic_id: int | None
    title: str
    description: str | None
    acceptance_criteria: str | None
    created_at: datetime
    updated_at: datetime


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_after: int | None = Field(
        description="Pass as ?after= to get the next page; null when this is the last page."
    )
