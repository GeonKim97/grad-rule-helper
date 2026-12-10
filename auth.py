"""
교학팀 전용 비밀번호 잠금 및 암호화 출입증(쿠키)을 관리하는 보안 모듈입니다.
비유하자면, 사무실 현관의 '전자 도어락'과 '12시간 출입증' 역할을 합니다.

※ 보안 원칙:
- 비밀번호는 코드에 적지 않고 .env(또는 Vercel 환경변수)의 APP_PASSWORD에서 읽습니다.
- 실제 비밀번호 값은 절대 출력하거나 브라우저로 내려보내지 않습니다.
- Vercel 서버리스 환경에서도 끊기지 않도록 HMAC-SHA256 서명 쿠키를 사용합니다.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time

from dotenv import load_dotenv
from fastapi import HTTPException, Request, Response

COOKIE_NAME = "grad_rule_session"
SESSION_TTL_SECONDS = 60 * 60 * 12  # 12시간 유지

PLACEHOLDER_PASSWORDS = {
    "",
    "교학팀_공용_비밀번호를_입력하세요",
    "여기에_비밀번호를_입력하세요",
    "YOUR_PASSWORD",
}


# 비밀번호 잠금 일시 해제 스위치 (다시 켜려면 False로 변경, .env의 비밀번호는 그대로 보존됨)
TEMP_DISABLE_PASSWORD = False


def _get_configured_password() -> str:
    """환경변수에서 설정된 앱 비밀번호를 안전하게 읽습니다."""
    if TEMP_DISABLE_PASSWORD:
        return ""
    load_dotenv(override=True)
    pwd = (os.getenv("APP_PASSWORD") or "").strip()
    if pwd in PLACEHOLDER_PASSWORDS:
        return ""
    return pwd


def is_password_enabled() -> bool:
    """APP_PASSWORD가 설정되어 잠금 기능이 켜져 있는지 확인합니다."""
    return bool(_get_configured_password())


def _signing_key(password: str) -> bytes:
    """비밀번호를 바탕으로 서명 전용 비밀키를 생성합니다."""
    salt = (os.getenv("SESSION_SECRET") or "suwon-grad-rule-helper-v1").encode("utf-8")
    return hashlib.sha256(salt + b":" + password.encode("utf-8")).digest()


def _create_session_token(password: str) -> str:
    """만료 시각과 HMAC 서명이 담긴 출입증 토큰을 만듭니다."""
    expires_at = str(int(time.time()) + SESSION_TTL_SECONDS)
    sig = hmac.new(_signing_key(password), expires_at.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{expires_at}.{sig}"


def _verify_session_token(token: str, password: str) -> bool:
    """출입증 토큰의 서명과 유효기간을 검증합니다."""
    if not token or "." not in token:
        return False
    expires_str, provided_sig = token.split(".", 1)
    if not expires_str.isdigit():
        return False
    if int(expires_str) < int(time.time()):
        return False
    expected_sig = hmac.new(
        _signing_key(password), expires_str.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def verify_password(submitted_password: str) -> bool:
    """입력된 비밀번호가 설정된 APP_PASSWORD와 일치하는지 안전하게 비교합니다."""
    configured = _get_configured_password()
    if not configured:
        return True
    ok = hmac.compare_digest(submitted_password.strip(), configured)
    if not ok:
        # 무차별 대입(브루트포스) 시도를 늦추기 위한 짧은 지연
        time.sleep(0.4)
    return ok


def is_request_authenticated(request: Request) -> bool:
    """현재 요청이 유효한 출입증 쿠키를 가지고 있는지 확인합니다."""
    configured = _get_configured_password()
    if not configured:
        return True
    token = request.cookies.get(COOKIE_NAME, "")
    return _verify_session_token(token, configured)


def set_session_cookie(request: Request, response: Response) -> None:
    """인증 통과 후 안전한 HttpOnly 출입증 쿠키를 발급합니다."""
    configured = _get_configured_password()
    if not configured:
        return
    token = _create_session_token(configured)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    """로그아웃 시 출입증 쿠키를 삭제합니다."""
    response.delete_cookie(key=COOKIE_NAME, path="/")


def require_auth(request: Request) -> None:
    """FastAPI 보호 API용 의존성: 미인증 요청을 서버 단계에서 차단합니다."""
    if not is_request_authenticated(request):
        raise HTTPException(
            status_code=401,
            detail="교학팀 비밀번호 인증이 필요합니다. 먼저 로그인해 주세요.",
        )
