"""
교학팀 사용자별 아이디·비밀번호 로그인, 관리자 계정 관리 및 암호화 출입증(쿠키) 모듈입니다.
비유하자면, '공용 현관 도어락'에서 '직원별 개인 사원증(아이디·비밀번호) + 관리자 인사 시스템'으로
업그레이드된 보안 모듈입니다.

※ 보안 원칙:
- 모든 사용자 비밀번호는 원문이 아닌 PBKDF2-HMAC-SHA256(솔트 포함) 해시로만 저장됩니다.
- 초기 관리자 비밀번호는 .env(또는 Vercel 환경변수)의 APP_PASSWORD에서 자동 연동되며,
  실제 비밀번호나 해시 값은 절대 브라우저로 내려보내지 않습니다.
- data/users.json은 .gitignore에 등록되어 GitHub에 올라가지 않습니다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from dotenv import load_dotenv
from fastapi import HTTPException, Request, Response

BASE_DIR = Path(__file__).resolve().parent
USERS_JSON_PATH = BASE_DIR / "data" / "users.json"

COOKIE_NAME = "grad_rule_session"
SESSION_TTL_SECONDS = 60 * 60 * 12  # 12시간 유지
PBKDF2_ITERATIONS = 120_000

PLACEHOLDER_PASSWORDS = {
    "",
    "교학팀_공용_비밀번호를_입력하세요",
    "여기에_비밀번호를_입력하세요",
    "YOUR_PASSWORD",
}

USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{2,30}$")


def _load_env_once() -> None:
    env_path = BASE_DIR / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=True)


def _get_bootstrap_admin_config() -> Tuple[str, str, str]:
    """환경변수에서 초기 관리자 아이디·이름·초기 비밀번호를 안전하게 읽습니다."""
    _load_env_once()
    username = (os.getenv("ADMIN_USERNAME") or "admin").strip().lower()
    name = (os.getenv("ADMIN_NAME") or "관리자").strip() or "관리자"
    pwd = (os.getenv("APP_PASSWORD") or "").strip()
    if pwd in PLACEHOLDER_PASSWORDS:
        pwd = ""
    return username, name, pwd


def _hash_password(password: str, salt_hex: Optional[str] = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${salt.hex()}${dk.hex()}"


def _verify_password_hash(password: str, stored_hash: str) -> bool:
    if not stored_hash or not stored_hash.startswith("pbkdf2_sha256$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    _, salt_hex, expected_hex = parts
    try:
        candidate = _hash_password(password, salt_hex=salt_hex).split("$")[2]
    except Exception:
        return False
    return hmac.compare_digest(candidate, expected_hex)


def _save_users_raw(users: List[Dict]) -> bool:
    try:
        USERS_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
        USERS_JSON_PATH.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError:
        return False


VALID_POSITIONS = {"팀장", "직원", "조교"}


def _normalize_position(pos: Optional[str]) -> str:
    p = (pos or "").strip()
    return p if p in VALID_POSITIONS else "직원"


def _load_users_raw() -> List[Dict]:
    """
    data/users.json에서 사용자 목록을 불러옵니다.
    파일이 아직 없으면 .env의 APP_PASSWORD로 초기 관리자(admin) 계정을 자동 생성합니다.
    """
    if USERS_JSON_PATH.exists():
        try:
            raw = json.loads(USERS_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list) and raw:
                return raw
        except Exception:
            pass

    admin_user, admin_name, admin_pwd = _get_bootstrap_admin_config()
    if not admin_pwd:
        return []

    bootstrap = [
        {
            "username": admin_user,
            "name": admin_name,
            "department": "대학원교학팀",
            "position": "팀장",
            "role": "admin",
            "password_hash": _hash_password(admin_pwd),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
    ]
    _save_users_raw(bootstrap)
    return bootstrap


def _public_user(user: Dict) -> Dict[str, str]:
    """비밀번호 해시를 완전히 제거한 안전한 사용자 공개 정보만 반환합니다."""
    return {
        "username": str(user.get("username") or ""),
        "name": str(user.get("name") or ""),
        "department": str(user.get("department") or ""),
        "position": _normalize_position(user.get("position")),
        "role": "admin" if user.get("role") == "admin" else "staff",
        "created_at": str(user.get("created_at") or ""),
    }


def is_password_enabled() -> bool:
    """등록된 사용자(또는 초기 관리자 비밀번호)가 있어 로그인 잠금이 활성화되어 있는지 확인합니다."""
    return len(_load_users_raw()) > 0


def _signing_key() -> bytes:
    """세션 쿠키 서명용 비밀키를 생성합니다."""
    _load_env_once()
    secret = (os.getenv("SESSION_SECRET") or os.getenv("APP_PASSWORD") or "suwon-grad-rule-helper-v2").strip()
    return hashlib.sha256(f"suwon-grad-session-v2:{secret}".encode("utf-8")).digest()


def _create_session_token(user: Dict[str, str]) -> str:
    payload = {
        "u": user["username"],
        "n": user["name"],
        "r": user["role"],
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    b64 = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _decode_session_token(token: str) -> Optional[Dict[str, str]]:
    if not token or "." not in token:
        return None
    b64, provided_sig = token.split(".", 1)
    expected_sig = hmac.new(_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        username = str(data.get("u") or "").strip().lower()
        if not username:
            return None
        # 최신 사용자 정보(삭제·이름 변경·권한 변경 즉시 반영)
        users = _load_users_raw()
        matched = next((u for u in users if str(u.get("username", "")).lower() == username), None)
        if matched is None:
            return None
        return _public_user(matched)
    except Exception:
        return None


def authenticate_user(username: str, password: str) -> Optional[Dict[str, str]]:
    """아이디와 비밀번호를 검증하고 성공 시 안전한 사용자 정보를 반환합니다."""
    uname = (username or "").strip().lower()
    pwd = (password or "").strip()
    users = _load_users_raw()
    if not users:
        return {"username": "guest", "name": "교학팀", "department": "대학원교학팀", "role": "admin", "created_at": ""}

    matched = next((u for u in users if str(u.get("username", "")).lower() == uname), None)
    if matched and _verify_password_hash(pwd, str(matched.get("password_hash") or "")):
        return _public_user(matched)

    # 무차별 대입 시도 지연
    time.sleep(0.35)
    return None


def get_current_user(request: Request) -> Optional[Dict[str, str]]:
    """현재 요청 쿠키에서 로그인된 사용자 정보를 추출합니다."""
    if not is_password_enabled():
        return {"username": "admin", "name": "관리자", "department": "대학원교학팀", "role": "admin", "created_at": ""}
    token = request.cookies.get(COOKIE_NAME, "")
    return _decode_session_token(token)


def is_request_authenticated(request: Request) -> bool:
    return get_current_user(request) is not None


def set_session_cookie(request: Request, response: Response, user: Dict[str, str]) -> None:
    """인증 통과 후 사용자 정보가 서명된 안전한 HttpOnly 출입증 쿠키를 발급합니다."""
    if not is_password_enabled():
        return
    token = _create_session_token(user)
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
    response.delete_cookie(key=COOKIE_NAME, path="/")


def require_auth(request: Request) -> Dict[str, str]:
    """FastAPI 보호 API용 의존성: 로그인한 사용자 정보를 반환하고 미인증 요청을 차단합니다."""
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="로그인이 필요합니다. 아이디와 비밀번호를 입력해 주세요.",
        )
    return user


def require_admin(request: Request) -> Dict[str, str]:
    """관리자 전용 API 의존성: 관리자가 아니면 403 권한 오류를 반환합니다."""
    user = require_auth(request)
    if user.get("role") != "admin":
        raise HTTPException(
            status_code=403,
            detail="관리자 권한이 필요한 기능입니다.",
        )
    return user


# ========== 관리자용 계정 관리 CRUD ==========
def list_users() -> List[Dict[str, str]]:
    return [_public_user(u) for u in _load_users_raw()]


def create_user(
    username: str,
    name: str,
    password: str,
    role: str = "staff",
    department: str = "대학원교학팀",
    position: str = "직원",
) -> Tuple[bool, str, Optional[Dict[str, str]]]:
    uname = (username or "").strip().lower()
    display_name = (name or "").strip()
    pwd = (password or "").strip()
    dept = (department or "").strip() or "대학원교학팀"
    norm_pos = _normalize_position(position)
    norm_role = "admin" if role == "admin" else "staff"

    if not USERNAME_RE.match(uname):
        return False, "아이디는 영문·숫자·밑줄(_)·마침표(.) 2~30자로 입력해 주세요.", None
    if not display_name:
        return False, "사용자 이름(상담 기록에 자동 표시될 이름)을 입력해 주세요.", None
    if len(pwd) < 4:
        return False, "비밀번호는 4자 이상으로 입력해 주세요.", None

    users = _load_users_raw()
    if any(str(u.get("username", "")).lower() == uname for u in users):
        return False, f"이미 사용 중인 아이디('{uname}')입니다.", None

    new_user = {
        "username": uname,
        "name": display_name,
        "department": dept,
        "position": norm_pos,
        "role": norm_role,
        "password_hash": _hash_password(pwd),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    users.append(new_user)
    if not _save_users_raw(users):
        return False, "현재 서버는 읽기 전용 환경(Vercel)이라 계정을 추가할 수 없습니다. 로컬 PC/Cloudflare 서버에서 관리해 주세요.", None
    return True, f"'{display_name}({uname} · {norm_pos})' 계정이 생성되었습니다!", _public_user(new_user)


def update_user(
    username: str,
    name: Optional[str] = None,
    password: Optional[str] = None,
    role: Optional[str] = None,
    department: Optional[str] = None,
    position: Optional[str] = None,
    actor_username: str = "",
) -> Tuple[bool, str, Optional[Dict[str, str]]]:
    uname = (username or "").strip().lower()
    users = _load_users_raw()
    target = next((u for u in users if str(u.get("username", "")).lower() == uname), None)
    if target is None:
        return False, "해당 계정을 찾을 수 없습니다.", None

    if role is not None:
        norm_role = "admin" if role == "admin" else "staff"
        if target.get("role") == "admin" and norm_role != "admin":
            admin_count = sum(1 for u in users if u.get("role") == "admin")
            if admin_count <= 1:
                return False, "마지막 관리자 계정은 일반 권한으로 변경할 수 없습니다.", None
            if uname == (actor_username or "").strip().lower():
                return False, "현재 로그인한 본인 계정의 관리자 권한은 직접 해제할 수 없습니다.", None
        target["role"] = norm_role

    if name is not None and name.strip():
        target["name"] = name.strip()
    if department is not None:
        target["department"] = department.strip() or "대학원교학팀"
    if position is not None:
        target["position"] = _normalize_position(position)
    if password is not None and password.strip():
        if len(password.strip()) < 4:
            return False, "새 비밀번호는 4자 이상으로 입력해 주세요.", None
        target["password_hash"] = _hash_password(password.strip())

    if not _save_users_raw(users):
        return False, "현재 서버는 읽기 전용 환경이라 계정 정보를 저장할 수 없습니다.", None
    return True, f"'{target['name']}({uname})' 계정 정보가 수정되었습니다!", _public_user(target)


def delete_user(username: str, actor_username: str) -> Tuple[bool, str]:
    uname = (username or "").strip().lower()
    if uname == (actor_username or "").strip().lower():
        return False, "현재 로그인 중인 본인 계정은 삭제할 수 없습니다."

    users = _load_users_raw()
    target = next((u for u in users if str(u.get("username", "")).lower() == uname), None)
    if target is None:
        return False, "삭제할 계정을 찾을 수 없습니다."

    if target.get("role") == "admin":
        admin_count = sum(1 for u in users if u.get("role") == "admin")
        if admin_count <= 1:
            return False, "최소 1명의 관리자 계정은 남아 있어야 합니다."

    users = [u for u in users if str(u.get("username", "")).lower() != uname]
    if not _save_users_raw(users):
        return False, "현재 서버는 읽기 전용 환경이라 계정을 삭제할 수 없습니다."
    return True, f"'{target.get('name', uname)}({uname})' 계정이 삭제되었습니다."


def change_own_password(username: str, current_password: str, new_password: str) -> Tuple[bool, str]:
    uname = (username or "").strip().lower()
    cur = (current_password or "").strip()
    nxt = (new_password or "").strip()
    if len(nxt) < 4:
        return False, "새 비밀번호는 4자 이상으로 입력해 주세요."

    users = _load_users_raw()
    target = next((u for u in users if str(u.get("username", "")).lower() == uname), None)
    if target is None or not _verify_password_hash(cur, str(target.get("password_hash") or "")):
        return False, "현재 비밀번호가 일치하지 않습니다."

    target["password_hash"] = _hash_password(nxt)
    if not _save_users_raw(users):
        return False, "현재 서버는 읽기 전용 환경이라 비밀번호를 변경할 수 없습니다."
    return True, "비밀번호가 안전하게 변경되었습니다!"
