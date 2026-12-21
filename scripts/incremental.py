"""갱신 호출을 줄이는 공통 도구: '무엇을 다시 받을지'를 정한다.

- 새 노선: 무조건 받는다.   - 바뀐 노선(목록의 기점·종점·배차 등이 달라짐): 다시 받는다.
- 오래된 노선: 마지막으로 받은 지 max_age_days 가 지난 것을 오래된 순으로 budget 개까지만 돌려가며 다시 받는다.
- 나머지는 DB 값을 그대로 쓴다(API 를 부르지 않는다).
상태는 노선 id → {sig(변경 감지용 서명), at(마지막으로 받은 시각)} 로 data/refresh_state*.json 에 저장한다.
"""
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

HARD_CAP = 900  # 한 번에 받을 최대 노선 수(하루 호출 한도를 넘기지 않으려는 안전선)


def signature(*parts) -> str:
    return hashlib.md5("|".join(str(p).strip() for p in parts).encode()).hexdigest()[:12]


def load_state(path: Path) -> dict[str, dict]:
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(path: Path, state: dict[str, dict]) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False))


def make_plan(
    targets: dict[str, str], state: dict[str, dict], existing_ids: set[str], now: datetime,
    budget: int = 60, max_age_days: int = 30, hard_cap: int = HARD_CAP,
) -> list[tuple[str, str]]:
    """targets: {노선id: 현재 서명}. 반환: [(노선id, 이유 new|changed|stale)] 받을 순서대로.
    state 에 없지만 DB 에 이미 있는 노선은 '방금 받은 것'으로 보고 상태를 채운다(처음 한 번만 전체를 다시 받지 않도록)."""
    for rid in existing_ids:
        if rid in targets and rid not in state:
            state[rid] = {"sig": targets[rid], "at": now.isoformat()}
    new = [r for r in targets if r not in state]
    changed = [r for r in targets if r in state and state[r]["sig"] != targets[r]]
    cutoff = (now - timedelta(days=max_age_days)).isoformat()
    stale = sorted((r for r in targets if r in state and state[r]["sig"] == targets[r] and state[r]["at"] < cutoff),
                   key=lambda r: state[r]["at"])
    plan = ([(r, "new") for r in new] + [(r, "changed") for r in changed])[:hard_cap]
    room = max(0, min(budget, hard_cap - len(plan)))
    return plan + [(r, "stale") for r in stale[:room]]
