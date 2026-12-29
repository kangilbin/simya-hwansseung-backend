"""지하철 API 에 없는 코레일 노선(경의중앙선·경강선)의 열차 시각을 KRIC 파일에서 뽑아 data/kric_rows.json 으로 저장한다.

  .venv/bin/python scripts/import_kric.py                    # 파일을 내려받아 변환
  .venv/bin/python scripts/import_kric.py --file 파일.xlsx    # 직접 받은 파일로 변환

원본: KRIC 「전체_도시철도운행정보」(https://data.kric.go.kr, 파일데이터 id=900, 로그인·키 불필요). 반기마다 새 파일이 올라오므로 그때 다시 실행한다.
변환 뒤 `scripts/refresh_subway.py` 를 실행하면 DB 에 반영된다. 결과는 서울교통공사 API 와 같은 행 형식이다.
"""
import argparse
import csv
import io
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

DATA = Path(__file__).resolve().parents[1] / "data"
OUT = DATA / "kric_rows.json"
URL = "https://data.kric.go.kr/rips/dataset/download.file?type=filedata&id=900&operation=1"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
# 노선 → 역 코드를 찾을 때 볼 역사마스터의 호선(앞이 우선). 같은 이름의 다른 역(5호선 양평 등)에 붙지 않게 한다
LINES = {"경의중앙선": ["경의중앙선", "중앙선", "경원선", "경부선", "일산선"], "경강선": ["경강선"]}
ALIAS = {"디엠시": "디지털미디어시티", "홍대입": "홍대입구", "1양원": "양원", "1양정": "양정", "세종릉": "세종대왕릉",
         "신판교": "판교", "경광주": "경기광주", "도예촌": "신둔도예촌", "신이매": "이매", "효창공": "효창공원앞", "항공대": "화전"}
DAYS = {"평일": "평일", "휴일": "주말"}   # 파일의 요일구분 → 지하철 시간표의 요일
RENAMED = {"화전": "한국항공대"}             # 역사마스터에는 옛 이름으로 있다(코드는 이 이름으로 찾고, 표시는 새 이름)
SKIP_ENDS = {"서울"}                       # 서울역 지선은 API 의 '경의선'에 이미 있다


def base_name(name: str) -> str:
    name = ALIAS.get(name, name)
    return re.sub(r"\(.*\)|역$", "", name).strip()


def sheet_rows(path: Path):
    with zipfile.ZipFile(path) as z:
        shared = []
        for _, e in ET.iterparse(z.open("xl/sharedStrings.xml")):
            if e.tag == NS + "si":
                shared.append("".join(t.text or "" for t in e.iter(NS + "t")))
                e.clear()
        for _, e in ET.iterparse(z.open("xl/worksheets/sheet1.xml")):
            if e.tag != NS + "row":
                continue
            cells = {}
            for c in e.findall(NS + "c"):
                v = c.find(NS + "v")
                if v is not None:
                    col = 0
                    for ch in re.match(r"[A-Z]+", c.get("r")).group():
                        col = col * 26 + ord(ch) - 64
                    cells[col - 1] = shared[int(v.text)] if c.get("t") == "s" else v.text
            yield [cells.get(i, "") for i in range(max(cells, default=-1) + 1)]
            e.clear()


def clock(v: str) -> str | None:
    """엑셀 시각(하루=1) → 'HH:MM:SS'."""
    if not v:
        return None
    s = round(float(v) % 1 * 86400)
    return f"{s // 3600 % 24:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def station_codes() -> dict[str, dict[str, str]]:
    by_line: dict[str, dict[str, str]] = {}
    for r in csv.DictReader(open(DATA / "subway_stations.csv", encoding="utf-8-sig")):
        by_line.setdefault(r["호선명칭"], {}).setdefault(base_name(r["역한글명칭"]), r["외구간_역_수"].strip())
    return {line: {k: v for src in reversed(srcs) for k, v in by_line.get(src, {}).items()} for line, srcs in LINES.items()}


def convert(rows) -> tuple[dict, set[str]]:
    """{요일: {노선: [API 형식 행]}} 와 역 코드를 못 찾은 이름."""
    codes = station_codes()
    out: dict = {day: {line: [] for line in LINES} for day in DAYS.values()}
    unknown: set[str] = set()
    header = next(rows)
    col = {name: i for i, name in enumerate(header)}
    for r in rows:
        r = r + [""] * (len(header) - len(r))
        line, day = r[col["노선명"]], DAYS.get(r[col["요일구분"]])
        origin, dest = r[col["운행구간기점명"]], r[col["운행구간종점명"]]
        if line not in LINES or not day or origin in SKIP_ENDS or dest in SKIP_ENDS:
            continue
        raw = r[col["운행구간정거장"]]
        name = base_name(raw)
        code = codes[line].get(name)
        if not code:
            unknown.add(f"{line} {raw}")
            continue
        out[day][line].append({
            "trainno": r[col["열차번호"]], "stnCd": code, "stnNm": RENAMED.get(name, name),
            "dptreStnCd": origin, "arvlStnCd": dest,
            "trainArvlTm": clock(r[col["정거장도착시각"]]), "trainDptreTm": clock(r[col["정가장출발시각"]]),   # '정가장' 은 원본 열 이름
        })
    return out, unknown


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    a = ap.parse_args()
    if a.file:
        source = Path(a.file)
    else:
        r = httpx.get(URL, timeout=300)
        r.raise_for_status()
        source = io.BytesIO(r.content)
    out, unknown = convert(sheet_rows(source))
    counts = {day: {line: len(v) for line, v in lines.items()} for day, lines in out.items()}
    print(f"행 수: {counts}")
    if unknown:
        print(f"역 코드를 못 찾아 뺀 역: {sorted(unknown)}")
    if not all(n for lines in counts.values() for n in lines.values()):
        print("비어 있는 노선이 있어 저장하지 않았습니다(파일 형식이 바뀌었는지 확인하세요).")
        return 4
    OUT.write_text(json.dumps(out, ensure_ascii=False))
    print(f"저장: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
