import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_kric  # noqa: E402

HEADER = ["열차번호", "노선명", "운행구간기점명", "운행구간종점명", "요일구분", "운행구간정거장", "정거장도착시각", "정가장출발시각"]


def test_파일_행을_API_형식으로_바꾸고_서울역_지선은_뺀다(monkeypatch):
    monkeypatch.setattr(import_kric, "station_codes", lambda: {"경의중앙선": {"화전": "1268", "판교": "9"}, "경강선": {"판교": "1501"}})
    rows = [HEADER,
            ["K1", "경강선", "신판교", "여주", "평일", "신판교", "0.5", "0.5"],
            ["K2", "경의중앙선", "문산", "용문", "휴일", "항공대", "", "0.001"],
            ["K3", "경의중앙선", "문산", "서울", "평일", "항공대", "0.5", "0.5"],    # 서울역 지선
            ["K4", "경의중앙선", "문산", "용문", "평일", "없는역", "0.5", "0.5"]]
    monkeypatch.setattr(import_kric, "ALIAS", {"신판교": "판교", "항공대": "화전"})
    out, unknown = import_kric.convert(iter(rows))
    assert (out["평일"]["경강선"][0]["stnCd"], out["평일"]["경강선"][0]["trainDptreTm"]) == ("1501", "12:00:00")
    holiday = out["주말"]["경의중앙선"][0]
    assert (holiday["stnNm"], holiday["trainArvlTm"], holiday["trainDptreTm"]) == ("한국항공대", None, "00:01:26")
    assert out["평일"]["경의중앙선"] == []
    assert unknown == {"경의중앙선 없는역"}
