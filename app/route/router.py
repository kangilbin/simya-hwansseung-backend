from fastapi import APIRouter, Depends

from app.bus.provider import BusProvider, get_provider
from app.taxi.directions import Directions, get_directions

from .schemas import SearchRequest, SearchResponse
from .search_night_route import search_night_route

router = APIRouter(prefix="/v1/routes", tags=["route"])


@router.post("/search", response_model=SearchResponse)
def search(
    req: SearchRequest,
    provider: BusProvider = Depends(get_provider),
    directions: Directions | None = Depends(get_directions),
):
    # 일반 def 라서 FastAPI 가 스레드풀에서 실행한다(길찾기 HTTP 호출이 서버 전체를 막지 않는다)
    return search_night_route(req.origin, req.destination, req.depart_at, provider, directions)
