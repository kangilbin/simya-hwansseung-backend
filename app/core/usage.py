"""외부 API 월·일 사용량 카운터. 파일에 저장해 재시작해도 이어지고, 자체 상한에 닿으면 호출을 막는다."""
import json
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


class MonthlyCounter:
    def __init__(self, usage_file: Path, monthly_limit: int):
        self._file = usage_file
        self._limit = monthly_limit
        self._lock = threading.Lock()

    @staticmethod
    def _month() -> str:
        return datetime.now().strftime("%Y-%m")

    def _period(self) -> str:
        return self._month()

    def _used(self) -> int:
        try:
            d = json.loads(self._file.read_text())
        except (OSError, ValueError):
            return 0
        return d.get("count", 0) if d.get("month") == self._period() else 0

    def take(self) -> bool:
        """호출 1회를 센다. 상한에 닿았으면 False(호출하지 않는다)."""
        with self._lock:
            used = self._used()
            if used >= self._limit:
                return False
            try:
                self._file.parent.mkdir(parents=True, exist_ok=True)
                self._file.write_text(json.dumps({"month": self._period(), "count": used + 1}))
            except OSError:
                pass
            return True


class DailyCounter(MonthlyCounter):
    """하루 상한(서울 열린데이터광장 실시간 지하철). 저장 형식은 같고 기간만 날짜다."""

    def _period(self) -> str:
        return datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
