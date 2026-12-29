import json
from datetime import date

import pytest

from app import batch


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    for name in ("STATE", "LOG", "STATIONS"):
        monkeypatch.setattr(batch, name, tmp_path / name)
    batch.STATIONS.touch()
    batch._stop.clear()


def run(day: date, fail: str = "") -> list[str]:
    calls = []
    batch.run_due(day, runner=lambda s, a: calls.append(s) or (3 if s == fail else 0), reload=lambda: calls.append("reload"))
    return calls


ALL = ["refresh_data.py", "refresh_gyeonggi.py", "refresh_subway.py", "reload"]


def test_시작일은_1일이고_휴일이면_첫_평일이다():
    assert batch.start_day(2027, 2) == date(2027, 2, 1)    # 평일
    assert batch.start_day(2027, 1) == date(2027, 1, 4)    # 1일 공휴일(금) → 월요일
    assert batch.start_day(2027, 3) == date(2027, 3, 2)    # 1일 공휴일(월)


def test_월중에_켜면_돌지_않고_다음_시작일에_돈다():
    assert run(date(2026, 12, 29)) == []
    assert run(date(2027, 1, 1)) == []
    assert run(date(2027, 1, 4)) == ALL
    assert run(date(2027, 1, 4)) == []                     # 같은 달에 두 번 돌지 않는다
    assert run(date(2027, 1, 5)) == []
    assert run(date(2027, 2, 1)) == ALL


def test_실패한_작업만_다음_평일에_다시_한다():
    assert run(date(2027, 1, 4), fail="refresh_gyeonggi.py") == ALL
    assert run(date(2027, 1, 9)) == []                     # 토요일
    assert run(date(2027, 1, 11)) == ["refresh_gyeonggi.py", "reload"]


def test_서버가_꺼져_중단된_작업은_다음_평일에_이어서_한다():
    batch.run_due(date(2027, 1, 4), runner=lambda s, a: batch._stop.set() or -1, reload=lambda: None)
    batch._stop.clear()
    assert json.loads(batch.STATE.read_text()) == {"started": "2027-01"}
    assert run(date(2027, 1, 5)) == ALL


def test_역_파일이_없으면_돌리지_않는다():
    batch.STATIONS.unlink()                                # 거점 태깅에서 역세권이 빠지는 것을 막는다
    assert run(date(2027, 1, 4)) == []
    batch.STATIONS.touch()
    assert run(date(2027, 1, 5)) == ALL
