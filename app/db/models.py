from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer
from sqlalchemy.orm import Mapped, mapped_column

from .session import Base


class FareReport(Base):
    """실제 택시 요금 제보 → 요금 추정 보정용. 사용자 식별 정보 없음, 좌표는 약 100m 단위로 뭉갠다."""

    __tablename__ = "fare_reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    origin_lat: Mapped[float]
    origin_lng: Mapped[float]
    dest_lat: Mapped[float]
    dest_lng: Mapped[float]
    estimated_fare: Mapped[int]
    actual_fare: Mapped[int]
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
