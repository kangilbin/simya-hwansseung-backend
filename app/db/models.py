import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from .session import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Device(Base):
    """익명 기기. 개인정보 없이 토큰 해시만 저장한다."""

    __tablename__ = "devices"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Favorite(Base):
    __tablename__ = "favorites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # home | work | place
    name: Mapped[str] = mapped_column(String(80))
    lat: Mapped[float]
    lng: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    __table_args__ = (
        # 집/회사는 기기당 1개
        Index("uq_fav_home_work", "device_id", "kind", unique=True,
              postgresql_where=text("kind in ('home','work')"),
              sqlite_where=text("kind in ('home','work')")),
    )


class SearchHistory(Base):
    __tablename__ = "search_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    origin_name: Mapped[str] = mapped_column(String(80))
    origin_lat: Mapped[float]
    origin_lng: Mapped[float]
    dest_name: Mapped[str] = mapped_column(String(80))
    dest_lat: Mapped[float]
    dest_lng: Mapped[float]
    best_saved: Mapped[int | None]  # 그때 안내한 최대 절약 금액(통계용)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class FareReport(Base):
    """실제 택시 요금 제보 → 요금 추정 보정용. 좌표는 약 100m 단위로 뭉갠다."""

    __tablename__ = "fare_reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    origin_lat: Mapped[float]
    origin_lng: Mapped[float]
    dest_lat: Mapped[float]
    dest_lng: Mapped[float]
    estimated_fare: Mapped[int]
    actual_fare: Mapped[int]
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # 탄 시각(할증 구간 보정)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
