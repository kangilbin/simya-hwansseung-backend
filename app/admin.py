"""관리 기능. ADMIN_TOKEN 을 설정한 경우에만 켜지고, 헤더 X-Admin-Token 이 맞아야 한다."""
import hmac

from fastapi import APIRouter, Header, HTTPException

from app.bus import provider
from app.core import config

router = APIRouter(prefix="/v1/admin", tags=["admin"])


@router.post("/reload")
async def reload_data(x_admin_token: str = Header(default="")):
    """DB 의 최신 노선·정류장·거점 정보를 서버를 끄지 않고 다시 읽는다(refresh_data.py 가 갱신 뒤 호출)."""
    if not config.ADMIN_TOKEN:
        raise HTTPException(404)  # 기능 자체가 꺼져 있으면 존재하지 않는 것처럼 보인다
    if not hmac.compare_digest(x_admin_token, config.ADMIN_TOKEN):
        raise HTTPException(403, "토큰이 맞지 않습니다")
    try:
        n = await provider.reload_from_db()
    except Exception as e:  # 기존 데이터는 그대로 유지된다
        raise HTTPException(500, f"재로드 실패(기존 데이터 유지): {type(e).__name__}") from e
    return {"routes": n}
