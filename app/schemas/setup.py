from datetime import datetime

from pydantic import BaseModel, Field


def default_academic_year() -> str:
    year = datetime.now().year
    return f"{year}–{str(year + 1)[-2:]}"


class SchoolCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    academic_year: str = Field(default_factory=default_academic_year, max_length=30)


class SchoolUpdate(BaseModel):
    name: str | None = None
    academic_year: str | None = None
    setup: dict = Field(default_factory=dict)


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    type: str = Field(default="school", pattern="^(school|college)$")
    academic_year: str = Field(default_factory=default_academic_year, max_length=30)


class AbsenceTeacher(BaseModel):
    teacher: str = Field(min_length=1, max_length=200)
    reason: str = ""
    # Leave both empty for a whole-day absence.
    fromPeriod: int | None = Field(default=None, ge=1, le=20)
    toPeriod: int | None = Field(default=None, ge=1, le=20)


class AbsencePreview(BaseModel):
    date: str
    teacher: str | None = None
    reason: str = ""
    absences: list[AbsenceTeacher] = Field(default_factory=list)


class AbsenceCreate(AbsencePreview):
    substitutions: list[dict] = Field(default_factory=list)
    # Last date of a multi-day leave. Later days get an automatic plan.
    until: str | None = None


class SignupRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=6, max_length=200)
    full_name: str = Field(min_length=2, max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=200)


class StudentLoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    access_code: str = Field(min_length=4, max_length=40)


class OnlinePublishRequest(BaseModel):
    force: bool = False


class ReminderDispatchRequest(BaseModel):
    dry_run: bool = True
    limit: int = Field(default=10, ge=1, le=100)
