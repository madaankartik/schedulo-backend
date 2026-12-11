from typing import Literal

from pydantic import BaseModel, Field


class SubjectImportRequest(BaseModel):
    csv_text: str = Field(min_length=1, max_length=2_000_000)
    mode: Literal["merge", "replace"] = "merge"
    auto_add_missing: bool = True
    skip_error_rows: bool = False
