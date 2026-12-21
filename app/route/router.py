from fastapi import APIRouter, Depends

from app.bus.provider import BusProvider, get_provider

from .schemas import SearchRequest, SearchResponse
from .search_night_route import search_night_route

router = APIRouter(prefix="/v1/routes", tags=["route"])


@router.post("/search", response_model=SearchResponse)
async def search(req: SearchRequest, provider: BusProvider = Depends(get_provider)):
    return search_night_route(req.origin, req.destination, req.depart_at, provider, req.sort)
