import httpx
from fastapi import APIRouter, Depends, Query, Request

from app.bus.provider import BusProvider, get_provider

from .geocode import NaverGeocoder, get_geocoder
from .naver_local import NaverLocalSearch, get_naver_search
from .schemas import PlaceHit
from .search import search_places

router = APIRouter(prefix="/v1/places", tags=["place"])


@router.get("/search", response_model=list[PlaceHit])
async def search(
    request: Request,
    q: str = Query("", max_length=40),
    provider: BusProvider = Depends(get_provider),
    naver: NaverLocalSearch | None = Depends(get_naver_search),
    geocoder: NaverGeocoder | None = Depends(get_geocoder),
):
    client: httpx.AsyncClient = request.app.state.http
    return await search_places(q, provider, client, naver, geocoder)
