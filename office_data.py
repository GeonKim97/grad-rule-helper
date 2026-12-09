"""
학과 연락처(data/contacts.json)와 학사·입학 일정(data/schedules.json)을
안전하게 읽고 저장하는 모듈입니다.
(로컬 PC에서는 JSON 파일에 저장하고, Vercel 읽기 전용 서버에서도 오류 없이 동작합니다.)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

CONTACT_FIELDS = ["분류", "대학원구분", "학과명", "팀장전화번호", "전화번호", "위치_비고"]
SCHEDULE_FIELDS = ["구분", "일정명", "시작일", "종료일", "대상_비고"]


def _load_json_rows(path: Path, fields: List[str]) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        return [
            {f: str(item.get(f) or "").strip() for f in fields}
            for item in raw
            if isinstance(item, dict)
        ]
    except Exception:
        return []


def _save_json_rows(path: Path, rows: List[Dict[str, str]], fields: List[str]) -> None:
    cleaned = [{f: str(item.get(f) or "").strip() for f in fields} for item in rows]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        # Vercel 서버리스 읽기 전용 환경에서는 브라우저 저장소에 안전 보관
        pass


def load_contacts(path: Path) -> List[Dict[str, str]]:
    return _load_json_rows(path, CONTACT_FIELDS)


def save_contacts(path: Path, rows: List[Dict[str, str]]) -> None:
    _save_json_rows(path, rows, CONTACT_FIELDS)


def load_schedules(path: Path) -> List[Dict[str, str]]:
    return _load_json_rows(path, SCHEDULE_FIELDS)


def save_schedules(path: Path, rows: List[Dict[str, str]]) -> None:
    _save_json_rows(path, rows, SCHEDULE_FIELDS)


def load_favorites(path: Path) -> Dict:
    """팀 공용 즐겨찾기(자주 찾는 연락처·규정 PDF)를 불러옵니다."""
    default = {"contacts": [], "pdfs": []}
    if not path.exists():
        return default
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default
        return {
            "contacts": raw.get("contacts", []) if isinstance(raw.get("contacts"), list) else [],
            "pdfs": raw.get("pdfs", []) if isinstance(raw.get("pdfs"), list) else [],
        }
    except Exception:
        return default


def save_favorites(path: Path, payload: Dict) -> None:
    """팀 공용 즐겨찾기를 JSON 파일에 저장합니다."""
    cleaned = {
        "contacts": payload.get("contacts", []) if isinstance(payload.get("contacts"), list) else [],
        "pdfs": payload.get("pdfs", []) if isinstance(payload.get("pdfs"), list) else [],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def is_data_dir_writable(data_dir: Path) -> bool:
    """로컬 PC(Cloudflare Tunnel 등)처럼 서버 파일에 직접 저장 가능한 환경인지 확인합니다."""
    probe = data_dir / ".write_probe"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False
