import sys
from pathlib import Path

from sqlalchemy import create_engine, insert, select, text, update

from app.db.models import RouteRow, RouteStopRow, StopRow
from app.db.session import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from copy_db import replace_all, row_counts  # noqa: E402


def make(path: Path, lat: float):
    con = create_engine(f"sqlite:///{path}").connect()
    Base.metadata.create_all(con)
    con.execute(insert(RouteRow).values(id="r", name="N1", fare=2500, service_start_min=1380, service_end_min=240))
    con.execute(insert(StopRow), [{"id": "a", "name": "강남역", "lat": lat, "lng": 127.0276368}, {"id": "b", "name": "역삼역", "lat": lat, "lng": 127.0}])
    con.execute(insert(RouteStopRow), [{"route_id": "r", "seq": 1, "stop_id": "a", "departs": "1380,1441"}, {"route_id": "r", "seq": 2, "stop_id": "b", "departs": None}])
    con.commit()
    return con


def test_옛_파일도_옮겨지고_사람이_지정한_거점은_남는다(tmp_path):
    src, dst = make(tmp_path / "src.db", 37.4979502), make(tmp_path / "dst.db", 1.0)
    src.execute(text("alter table bus_route_stops drop column day_windows"))   # 요일 컬럼이 생기기 전 파일
    dst.execute(update(StopRow).where(StopRow.id == "b").values(is_major_hub=False, hub_note="택시 없음"))
    assert replace_all(src, dst) == row_counts(dst) == {"bus_routes": 1, "bus_stops": 2, "bus_route_stops": 2}
    rows = dst.execute(select(StopRow.id, StopRow.lat, StopRow.is_major_hub, StopRow.hub_note).order_by(StopRow.id)).all()
    assert [tuple(r) for r in rows] == [("a", 37.4979502, None, ""), ("b", 37.4979502, False, "택시 없음")]
    assert dst.execute(select(RouteStopRow.departs, RouteStopRow.day_windows).order_by(RouteStopRow.seq)).first() == ("1380,1441", None)
