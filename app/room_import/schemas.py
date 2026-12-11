from typing import Literal

from pydantic import BaseModel, Field


class RoomImportRequest(BaseModel):
    csv_text: str = Field(min_length=1, max_length=2_000_000)
    mode: Literal["merge", "replace"] = "merge"
    skip_error_rows: bool = False
