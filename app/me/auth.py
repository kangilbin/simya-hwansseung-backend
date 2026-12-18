"""익명 기기 인증. 토큰은 서버에 해시로만 저장하고, 원문은 발급 시 한 번만 내려준다."""
import hashlib
import secrets

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session as db
from app.db.models import Device


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


async def session_dep():
    if db.engine is None:
        raise HTTPException(503, "DB 가 설정되지 않았습니다")
    async for s in db.get_session():
        yield s


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


async def current_device(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(session_dep),
) -> Device:
    token = _bearer(authorization)
    if token:
        dev = await session.scalar(select(Device).where(Device.token_hash == hash_token(token)))
        if dev:
            return dev
    raise HTTPException(401, "유효하지 않은 기기 토큰입니다")
