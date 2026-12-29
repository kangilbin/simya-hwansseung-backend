from sqlalchemy import Boolean, Double, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .session import Base


class RouteRow(Base):
    """심야버스 노선(고정 데이터). 서울시 API → scripts/sync 로 적재."""

    __tablename__ = "bus_routes"
    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(40))
    fare: Mapped[int] = mapped_column(Integer)
    interval_min: Mapped[int] = mapped_column(Integer, default=30)
    avg_stop_minutes: Mapped[float | None] = mapped_column(Double, nullable=True)  # 정류장(역) 사이 평균 분. 없으면 기본값
    service_start_min: Mapped[int] = mapped_column(Integer)
    service_end_min: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(10), default="night")  # night(심야) / regular(일반)
    route_type: Mapped[str] = mapped_column(String(10), default="")   # 서울 API routeType (간선·지선·마을·광역…)


class StopRow(Base):
    """정류장. is_major_hub 는 사람이 덮어쓰는 값(NULL=이름 규칙으로 자동 판단, sync 가 건드리지 않음)."""

    __tablename__ = "bus_stops"
    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    lat: Mapped[float] = mapped_column(Double)  # MariaDB 의 FLOAT 은 7자리라 좌표가 어긋난다
    lng: Mapped[float] = mapped_column(Double)
    # 사람이 직접 지정(최우선). NULL=지정 안 함. 어떤 스크립트도 이 값을 덮어쓰지 않는다.
    is_major_hub: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    hub_note: Mapped[str] = mapped_column(String(80), default="")
    # 스크립트(scripts/tag_hubs.py)가 공공데이터로 자동 판별한 값. 다시 돌리면 갱신된다.
    auto_hub: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    auto_note: Mapped[str] = mapped_column(String(80), default="")


class RouteStopRow(Base):
    """노선-정류장 순번(운행 순서)."""

    __tablename__ = "bus_route_stops"
    route_id: Mapped[str] = mapped_column(ForeignKey("bus_routes.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    stop_id: Mapped[str] = mapped_column(ForeignKey("bus_stops.id"), index=True)
    direction: Mapped[str] = mapped_column(String(80), default="")
    is_turn: Mapped[bool] = mapped_column(Boolean, default=False)
    first_min: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 이 정류소 첫차(분)
    last_min: Mapped[int | None] = mapped_column(Integer, nullable=True)   # 이 정류소 막차(분)
    departs: Mapped[str | None] = mapped_column(Text, nullable=True)       # 이 정류소 출발 시각들(분, 쉼표로 구분, 새벽은 +1440). 열차 시간표가 있는 지하철만(평일)
    departs_we: Mapped[str | None] = mapped_column(Text, nullable=True)    # 주말·공휴일 출발 시각들(같은 형식)
    day_windows: Mapped[str | None] = mapped_column(Text, nullable=True)  # 요일별 첫차·막차 JSON {"sat":[첫,막],...}
