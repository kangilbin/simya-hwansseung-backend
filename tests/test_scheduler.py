import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scheduler  # noqa: E402


def test_1일부터_첫_평일에_실행한다():
    assert scheduler.is_due(datetime(2027, 2, 1, 11))       # 1일이 평일(월)
    assert not scheduler.is_due(datetime(2027, 1, 1, 11))   # 1일이 공휴일
    assert not scheduler.is_due(datetime(2027, 1, 2, 11))   # 토요일
    assert scheduler.is_due(datetime(2027, 1, 4, 11))       # 그 뒤 첫 평일
    assert not scheduler.is_due(datetime(2027, 3, 1, 11))   # 1일이 공휴일(월)
    assert not scheduler.is_due(datetime(2027, 2, 1, 3))    # 새벽


def test_실패한_작업만_다시_하고_성공한_작업은_그_달에_건너뛴다(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(scheduler, "LOG", tmp_path / "log.txt")
    monkeypatch.setattr(scheduler, "STATIONS", tmp_path / "stations.csv")
    calls = []

    scheduler.run_due(datetime(2027, 1, 8, 11), runner=lambda s, a: calls.append(s) or 0)
    assert calls == []                                       # 역 파일이 없으면 거점이 망가지므로 돌리지 않는다
    scheduler.STATIONS.touch()

    def runner(script, args):
        calls.append(script)
        return 3 if script == "refresh_gyeonggi.py" else 0

    scheduler.run_due(datetime(2027, 1, 8, 11), runner=runner)
    assert calls == ["refresh_data.py", "refresh_gyeonggi.py", "refresh_subway.py"]
    calls.clear()
    scheduler.run_due(datetime(2027, 1, 11, 11), runner=runner)
    assert calls == ["refresh_gyeonggi.py"]
    calls.clear()
    scheduler.run_due(datetime(2027, 2, 10, 11), runner=lambda s, a: calls.append(s) or 0)
    assert len(calls) == 3                                   # 달이 바뀌면 전부 다시
