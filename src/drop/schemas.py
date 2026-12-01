from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field


class DropCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    total_units: int = Field(gt=0, le=1_000_000)
    strategy: str = "naive"
    hold_seconds: int = Field(default=120, gt=0, le=3600)
    price_cents: int = Field(default=1000, ge=0)
    # Waiting room: leave admit_per_second out and the drop has none.
    admit_per_second: int | None = Field(default=None, gt=0, le=100_000)
    admit_seconds: int = Field(default=60, gt=0, le=3600)
    queue_mode: Literal["fifo", "lottery"] = "fifo"
    # When the sale opens. Must carry a time zone. Leave out to open immediately.
    starts_at: AwareDatetime | None = None
    # Made by the live demo: hidden from the list, paid from the demo's own queue.
    demo: bool = False


class DropOut(BaseModel):
    id: UUID
    name: str
    total_units: int
    strategy: str
    hold_seconds: int
    price_cents: int
    available: int
    admit_per_second: int | None
    admit_seconds: int
    queue_mode: str
    starts_at: datetime | None
    created_at: datetime


class QueuePlace(BaseModel):
    status: Literal["waiting", "admitted", "not_in_line"]
    # 1 means you are next. Only set while waiting.
    position: int | None = None
    # Only set once admitted: reserve before this time or lose your turn.
    admitted_until: datetime | None = None


class HoldOut(BaseModel):
    hold_id: UUID
    drop_id: UUID
    user_id: UUID
    expires_at: datetime


class OrderOut(BaseModel):
    id: UUID
    hold_id: UUID
    drop_id: UUID
    user_id: UUID
    status: str
    amount_cents: int
    created_at: datetime
