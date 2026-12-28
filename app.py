"""
수원대학교 대학원 학사·입학 AI 어시스턴스 (Vercel & 로컬 겸용 FastAPI 서버)

- Vercel 배포 시: 이 파일(app.py)의 최상위 `app` 변수를 자동으로 인식해 실행됩니다.
- 내 컴퓨터 실행 시:
      .venv\\Scripts\\uvicorn.exe app:app --reload
  실행 후 브라우저에서 http://127.0.0.1:8000 접속
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
from typing import Dict, List
from urllib.parse import quote
import re

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from auth import (
    authenticate_user,
    change_own_password,
    clear_session_cookie,
    create_user,
    delete_user,
    get_current_user,
    is_password_enabled,
    list_users,
    require_admin,
    require_auth,
    set_session_cookie,
    update_user,
)
from consultations import (
    append_consultation,
    load_consultations,
    rows_to_excel_csv_bytes,
    save_all_consultations,
)
from gemini_helper import ask_regulation_qa, generate_english_email_notice, get_api_key_status
from law_rag import build_law_index, clear_law_index_cache, retrieve_law_context
from office_data import (
    is_data_dir_writable,
    load_contacts,
    load_favorites,
    load_schedules,
    save_contacts,
    save_favorites,
    save_schedules,
)
from regulations import (
    ADMISSION_TRACK_OPTIONS,
    GRAD_SCHOOL_OPTIONS,
    build_context_for_admission,
    build_context_for_laws,
    build_context_for_school,
    extract_matching_original_clauses,
    load_admission_sections,
    load_law_sections,
    load_regulation_sections,
)

# 경로 설정 (항상 작업 폴더 grad-rule-helper 내부만 사용)
BASE_DIR = Path(__file__).resolve().parent
REGULATIONS_DIR = BASE_DIR / "data" / "regulations"
REGULATIONS_CACHE_PATH = BASE_DIR / "data" / "regulations_cache.json"
ADMISSIONS_DIR = BASE_DIR / "data" / "admissions"
ADMISSIONS_CACHE_PATH = BASE_DIR / "data" / "admissions_cache.json"
LAWS_DIR = BASE_DIR / "data" / "laws"
LAWS_CACHE_PATH = BASE_DIR / "data" / "laws_cache.json"
LAWS_INDEX_PATH = BASE_DIR / "data" / "laws_index.json"
SAMPLE_CSV_PATH = BASE_DIR / "data" / "sample_consultations.csv"
WORKING_CSV_PATH = BASE_DIR / "data" / "consultations.csv"
CONTACTS_DIR = BASE_DIR / "data" / "contacts"
FORMS_DIR = BASE_DIR / "data" / "forms"
FORMS_META_PATH = BASE_DIR / "data" / "forms_meta.json"
CONTACTS_JSON_PATH = BASE_DIR / "data" / "contacts.json"
SCHEDULES_JSON_PATH = BASE_DIR / "data" / "schedules.json"
FAVORITES_JSON_PATH = BASE_DIR / "data" / "favorites.json"
STATIC_DIR = BASE_DIR / "static"
STATIC_INDEX_PATH = STATIC_DIR / "index.html"
STATIC_LOGO_PATH = STATIC_DIR / "suwon-logo.png"
STATIC_MANIFEST_PATH = STATIC_DIR / "manifest.json"
STATIC_SW_PATH = STATIC_DIR / "sw.js"

ACADEMIC_QUICK_QUESTIONS: List[str] = [
    "논문 대신 학점 대체 가능 여부",
    "휴학 가능 기간 및 신청 절차",
    "수료 기준 학점과 연구등록 안내",
    "전과 또는 전공 변경 가능 여부",
    "장학금 지급 기준 및 성적 요건",
    "외국어시험·종합시험 응시 및 면제 조건",
]

ADMISSION_QUICK_QUESTIONS: List[str] = [
    "정시·추가·최종모집 전형 일정",
    "신입학·편입학 지원 자격",
    "필수 제출서류 및 서류 제출 방법",
    "전형 방법(면접·실기) 및 전형료",
    "모집 학과(전공) 및 학과 연락처",
    "신입생 장학제도 안내",
]

LAW_QUICK_QUESTIONS: List[str] = [
    "자퇴·휴학 시 등록금 반환 기준",
    "교육대학원 교원자격증 무시험검정 기준",
    "대학원 수업연한 및 학위 수여 기준",
    "석·박사 통합과정 및 학·석사 연계과정 기준",
    "대학원 입학 자격 및 정원 외 모집 기준",
    "학칙 위임 사항 및 부칙 확인",
]

COMPARE_QUICK_QUESTIONS: List[str] = [
    "석사·박사 수업연한 및 조기수료 기준 비교",
    "논문 대체 학점이수 및 학위 수여 요건 비교",
    "자퇴·휴학 시 등록금 반환 기준 비교",
    "입학 자격 및 정원 외 모집 기준 비교",
    "학·석사 연계과정 및 석·박사 통합과정 비교",
    "교육대학원 교원자격증 이수 기준 비교",
]

ALL_QUICK_QUESTIONS: List[str] = [
    "정시·추가·최종모집 전형 일정",
    "논문 대신 학점 대체 가능 여부",
    "신입학·편입학 지원 자격 및 제출서류",
    "휴학 가능 기간 및 신청 절차",
    "대학원 수업연한 및 학위 수여 기준",
    "수료 기준 학점과 연구등록 안내",
]

ADMISSION_YEAR_OPTIONS: List[str] = [
    "미지정 (전체 기준)",
    "2026학년도",
    "2025학년도",
    "2024학년도",
    "2023학년도",
    "2022학년도",
    "2021학년도",
    "2020학년도",
    "직접 입력",
]

# Vercel이 자동으로 인식하는 최상위 FastAPI 앱 변수
app = FastAPI(title="대학원 AI 어시스턴스")

# 메모리 캐시 (규정·입학요강·법령 문서를 한 번만 불러와 빠르게 재사용)
_REGULATION_CACHE = None
_ADMISSION_CACHE = None
_LAW_CACHE = None


def _get_regulations():
    global _REGULATION_CACHE
    if _REGULATION_CACHE is None:
        _REGULATION_CACHE = load_regulation_sections(REGULATIONS_DIR, REGULATIONS_CACHE_PATH)
    return _REGULATION_CACHE


def _get_admissions():
    global _ADMISSION_CACHE
    if _ADMISSION_CACHE is None:
        _ADMISSION_CACHE = load_admission_sections(ADMISSIONS_DIR, ADMISSIONS_CACHE_PATH)
    return _ADMISSION_CACHE


def _get_laws():
    global _LAW_CACHE
    if _LAW_CACHE is None:
        _LAW_CACHE = load_law_sections(LAWS_DIR, LAWS_CACHE_PATH)
    return _LAW_CACHE


class LoginRequest(BaseModel):
    username: str = ""
    password: str = ""


class CreateUserRequest(BaseModel):
    username: str = ""
    name: str = ""
    department: str = "대학원교학팀"
    position: str = "직원"  # 팀장 | 직원 | 조교
    role: str = "staff"
    password: str = ""


class UpdateUserRequest(BaseModel):
    name: str | None = None
    department: str | None = None
    position: str | None = None
    role: str | None = None
    password: str | None = None


class ChangePasswordRequest(BaseModel):
    current_password: str = ""
    new_password: str = ""


class SearchRequest(BaseModel):
    scope: str = "academic"  # "academic" | "admission" | "all"
    school: str = "일반대학원"
    admission_year: str = "미지정 (전체 기준)"
    admission_track: str = "전체 (내국인+외국인)"
    question: str = ""


class RawVerifyRequest(BaseModel):
    scope: str = "academic"
    school: str = "일반대학원"
    admission_track: str = "전체 (내국인+외국인)"
    articles: List[str] = []
    keyword: str = ""


class EnglishNoticeRequest(BaseModel):
    scope: str = "admission"
    school: str = "일반대학원"
    admission_year: str = ""
    admission_track: str = ""
    question: str = ""
    one_line_conclusion: str = ""
    details: List[str] = []
    required_documents: List[str] = []
    addendum_caution: str = ""
    citations: List[str] = []


class ConsultationRequest(BaseModel):
    상담일시: str = ""
    처리상태: str = "완료"
    담당상담원: str = ""
    업무담당자: str = ""
    대학원구분: str = ""
    입학년도: str = ""
    상담자이름: str = ""
    학과: str = ""
    질문내용: str = ""
    답변요약: str = ""
    근거조항: str = ""
    특이사항: str = ""


class SyncConsultationsRequest(BaseModel):
    rows: List[Dict[str, str]] = []


class SyncRowsRequest(BaseModel):
    rows: List[Dict[str, str]] = []


class SyncFavoritesRequest(BaseModel):
    contacts: List[str] = []
    pdfs: List[Dict] = []


class ExportCsvRequest(BaseModel):
    rows: List[Dict[str, str]] = []


def _get_target_sections_by_scope(scope: str, school: str, admission_track: str, keyword: str = ""):
    """원문 뷰어(/api/verify-raw, /api/raw-browse)용으로 API 호출 없이 대상 규정 섹션만 빠르게 반환합니다."""
    if scope == "law":
        law_sections, _ = _get_laws()
        return list(law_sections.values())

    if scope == "admission":
        adm_sections, _ = _get_admissions()
        _, adm_targets = build_context_for_admission(adm_sections, admission_track)
        return adm_targets

    reg_sections, _ = _get_regulations()
    _, reg_targets = build_context_for_school(reg_sections, school, keyword)
    if scope == "compare":
        law_sections, _ = _get_laws()
        return [*reg_targets, *list(law_sections.values())]
    if scope == "all":
        adm_sections, _ = _get_admissions()
        _, adm_targets = build_context_for_admission(adm_sections, admission_track)
        law_sections, _ = _get_laws()
        return [*reg_targets, *adm_targets, *list(law_sections.values())]
    return reg_targets


def _build_context_by_scope(scope: str, school: str, admission_track: str, question: str):
    if scope == "law":
        law_sections, _ = _get_laws()
        rag_ctx, rag_chunks, rag_meta = retrieve_law_context(question, LAWS_INDEX_PATH)
        if rag_ctx:
            return rag_ctx, list(law_sections.values()), rag_chunks, rag_meta
        ctx, targets = build_context_for_laws(law_sections, question)
        return ctx, targets, [], {"used_rag": False}

    if scope == "compare":
        reg_sections, _ = _get_regulations()
        reg_ctx, reg_targets = build_context_for_school(reg_sections, school, question)
        law_sections, _ = _get_laws()
        rag_ctx, rag_chunks, rag_meta = retrieve_law_context(question, LAWS_INDEX_PATH, recall_k=16, rerank_k=6)
        if rag_ctx:
            law_ctx, law_targets = rag_ctx, list(law_sections.values())
        else:
            law_ctx, law_targets = build_context_for_laws(law_sections, question)
        combined_ctx = "\n\n".join(part for part in [reg_ctx, law_ctx] if part.strip())
        return combined_ctx, [*reg_targets, *law_targets], rag_chunks, rag_meta

    if scope == "admission":
        adm_sections, _ = _get_admissions()
        ctx, targets = build_context_for_admission(adm_sections, admission_track)
        return ctx, targets, [], {"used_rag": False}

    reg_sections, _ = _get_regulations()
    if scope == "all":
        reg_ctx, reg_targets = build_context_for_school(reg_sections, school, question)
        adm_sections, _ = _get_admissions()
        adm_ctx, adm_targets = build_context_for_admission(adm_sections, admission_track)
        law_sections, _ = _get_laws()
        rag_ctx, rag_chunks, rag_meta = retrieve_law_context(question, LAWS_INDEX_PATH, recall_k=14, rerank_k=5)
        if rag_ctx:
            law_ctx, law_targets = rag_ctx, list(law_sections.values())
        else:
            law_ctx, law_targets = build_context_for_laws(law_sections, question)
        combined_ctx = "\n\n".join(part for part in [reg_ctx, adm_ctx, law_ctx] if part.strip())
        return combined_ctx, [*reg_targets, *adm_targets, *law_targets], rag_chunks, rag_meta

    ctx, targets = build_context_for_school(reg_sections, school, question)
    return ctx, targets, [], {"used_rag": False}


@app.get("/")
def serve_home():
    """메인 웹 화면을 보여줍니다."""
    return FileResponse(STATIC_INDEX_PATH)


@app.get("/static/suwon-logo.png")
def serve_logo():
    """수원대학교 공식 로고 이미지를 반환합니다."""
    return FileResponse(STATIC_LOGO_PATH, media_type="image/png")


@app.get("/manifest.json")
def serve_manifest():
    """PC·모바일 앱 설치(PWA)를 위한 매니페스트 파일을 반환합니다."""
    return FileResponse(STATIC_MANIFEST_PATH, media_type="application/manifest+json")


@app.get("/sw.js")
def serve_service_worker():
    """PWA 앱 설치용 서비스 워커를 반환합니다."""
    return FileResponse(
        STATIC_SW_PATH,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/static/{icon_name}")
def serve_pwa_icon(icon_name: str):
    """PWA 앱 아이콘 및 공식 마스코트 이미지(PNG)를 안전하게 반환합니다."""
    allowed = {
        "icon-192.png",
        "icon-512.png",
        "apple-touch-icon.png",
        "mascot-left.png",
        "mascot-right.png",
    }
    if icon_name not in allowed:
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    return FileResponse(STATIC_DIR / icon_name, media_type="image/png")


def _resolve_pdf_path(filename: str) -> Path | None:
    """허용된 data 하위 4개 폴더에서만 안전한 PDF 파일 경로를 찾습니다."""
    clean = (filename or "").strip()
    if not clean or Path(clean).name != clean or not clean.lower().endswith(".pdf"):
        return None
    for folder in (REGULATIONS_DIR, ADMISSIONS_DIR, LAWS_DIR, CONTACTS_DIR):
        candidate = folder / clean
        if candidate.is_file():
            return candidate
    return None


def _parse_first_page_num(page_str: str) -> int:
    m = re.search(r"\d+", str(page_str or ""))
    return int(m.group(0)) if m else 1


def _guess_source_file_for_doc(doc_name: str, target_sections, raw_matches: List[Dict]) -> str:
    """AI가 인용한 문서명(예: 공학대학원 학칙시행세칙, 대학원 학칙, 대학 등록금에 관한 규칙)으로 실제 PDF 파일명을 정확히 찾습니다."""
    dn = re.sub(r"\s+", "", doc_name or "")
    all_files: List[str] = []
    for sec in target_sections:
        if sec.source_file and sec.source_file not in all_files:
            all_files.append(sec.source_file)
    for rm in raw_matches:
        sf = rm.get("source_file", "")
        if sf and sf not in all_files:
            all_files.append(sf)

    if dn:
        # 1) 혼동되기 쉬운 핵심 문서 쌍을 최우선으로 정확히 구분
        if "시행세칙" in dn:
            for sf in all_files:
                if "시행세칙" in sf:
                    return sf
        elif "학칙" in dn:
            for sf in all_files:
                if "학칙" in sf and "시행세칙" not in sf:
                    return sf

        if "고등교육법시행령" in dn or ("시행령" in dn and "고등교육법" in dn):
            for sf in all_files:
                if "시행령" in sf and "고등교육법" in sf:
                    return sf
        elif "고등교육법" in dn and "시행령" not in dn:
            for sf in all_files:
                if "고등교육법" in sf and "시행령" not in sf:
                    return sf

        if "등록금" in dn:
            for sf in all_files:
                if "등록금" in sf:
                    return sf
        if "교원자격" in dn:
            for sf in all_files:
                if "교원자격" in sf:
                    return sf

        if "외국인" in dn:
            for sf in all_files:
                if "외국인" in sf:
                    return sf
        elif "모집요강" in dn:
            for sf in all_files:
                if "모집요강" in sf and "외국인" not in sf:
                    return sf

        # 2) 일반 섹션명 / 파일명 매칭
        for sec in target_sections:
            title_c = re.sub(r"\s+", "", sec.title)
            file_c = re.sub(r"\s+", "", sec.source_file)
            if dn == title_c or dn in title_c or title_c in dn or dn in file_c:
                return sec.source_file
        for rm in raw_matches:
            sec = re.sub(r"\s+", "", rm.get("section", ""))
            sf = rm.get("source_file", "")
            if sf and (dn == sec or dn in sec or sec in dn):
                return sf

    if raw_matches and raw_matches[0].get("source_file"):
        return raw_matches[0]["source_file"]
    if target_sections:
        return target_sections[0].source_file
    return ""


@app.get("/api/pdf", dependencies=[Depends(require_auth)])
def serve_original_pdf(file: str):
    """오른쪽 원문 뷰어에서 실제 원본 PDF 화면을 바로 띄워 줍니다."""
    pdf_path = _resolve_pdf_path(file)
    if pdf_path is None:
        return JSONResponse(status_code=404, content={"detail": "PDF file not found"})
    encoded = quote(pdf_path.name)
    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{encoded}",
            "Cache-Control": "private, max-age=3600",
        },
    )


@app.get("/api/auth/status")
def auth_status(request: Request):
    """잠금 기능 활성화 여부와 현재 로그인된 사용자 정보를 반환합니다. (비밀번호는 절대 노출 안 함)"""
    user = get_current_user(request)
    return JSONResponse(
        content={
            "password_enabled": is_password_enabled(),
            "authenticated": user is not None,
            "user": user,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/login")
def auth_login(req: LoginRequest, request: Request, response: Response):
    """아이디와 비밀번호를 검증하고 맞으면 사용자 정보가 서명된 안전한 출입증 쿠키를 발급합니다."""
    if not req.username.strip():
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_message": "아이디를 입력해 주세요."},
        )
    if not req.password.strip():
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_message": "비밀번호를 입력해 주세요."},
        )
    user = authenticate_user(req.username, req.password)
    if not user:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "error_message": "아이디 또는 비밀번호가 일치하지 않아요. 다시 확인해 주세요."},
        )
    set_session_cookie(request, response, user)
    return {"ok": True, "user": user}


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    """출입증 쿠키를 삭제해 로그아웃합니다."""
    clear_session_cookie(response)
    return {"ok": True}


@app.post("/api/auth/change-password")
def auth_change_password(req: ChangePasswordRequest, current_user: Dict = Depends(require_auth)):
    """로그인한 본인의 비밀번호를 변경합니다."""
    ok, msg = change_own_password(current_user["username"], req.current_password, req.new_password)
    if not ok:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": msg})
    return {"ok": True, "message": msg}


@app.get("/api/admin/users")
def admin_list_users(_admin: Dict = Depends(require_admin)):
    """관리자 전용: 등록된 모든 사용자 계정 목록을 반환합니다."""
    return JSONResponse(
        content={"ok": True, "users": list_users()},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/admin/users")
def admin_create_user(req: CreateUserRequest, _admin: Dict = Depends(require_admin)):
    """관리자 전용: 새 사용자 계정을 생성합니다."""
    ok, msg, user = create_user(
        username=req.username,
        name=req.name,
        password=req.password,
        role=req.role,
        department=req.department,
        position=req.position,
    )
    if not ok:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": msg})
    return {"ok": True, "message": msg, "user": user, "users": list_users()}


@app.put("/api/admin/users/{username}")
def admin_update_user(username: str, req: UpdateUserRequest, admin_user: Dict = Depends(require_admin)):
    """관리자 전용: 사용자 이름·부서·직급·권한·비밀번호를 수정합니다."""
    ok, msg, user = update_user(
        username=username,
        name=req.name,
        password=req.password,
        role=req.role,
        department=req.department,
        position=req.position,
        actor_username=admin_user["username"],
    )
    if not ok:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": msg})
    return {"ok": True, "message": msg, "user": user, "users": list_users()}


@app.delete("/api/admin/users/{username}")
def admin_delete_user(username: str, admin_user: Dict = Depends(require_admin)):
    """관리자 전용: 사용자 계정을 삭제합니다."""
    ok, msg = delete_user(username=username, actor_username=admin_user["username"])
    if not ok:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": msg})
    return {"ok": True, "message": msg, "users": list_users()}


def _get_staff_directory() -> List[Dict[str, str]]:
    """업무담당자 선택 드롭다운용 교학팀 직원 목록(이름·직급·소속만, 비밀번호 미포함)을 반환합니다."""
    return [
        {
            "name": str(u.get("name", "")).strip(),
            "position": str(u.get("position", "직원")).strip() or "직원",
            "department": str(u.get("department", "")).strip(),
        }
        for u in list_users()
        if str(u.get("name", "")).strip()
    ]


@app.get("/api/meta", dependencies=[Depends(require_auth)])
def get_meta():
    """화면 초기 구성에 필요한 대학원 목록, 퀵 질문(학사/입학/법령/전체)을 반환합니다."""
    reg_sections, reg_files = _get_regulations()
    adm_sections, adm_files = _get_admissions()
    law_sections, law_files = _get_laws()
    return {
        "api_key_ready": get_api_key_status(),
        "schools": GRAD_SCHOOL_OPTIONS,
        "admission_years": ADMISSION_YEAR_OPTIONS,
        "admission_tracks": ADMISSION_TRACK_OPTIONS,
        "quick_questions": {
            "academic": ACADEMIC_QUICK_QUESTIONS,
            "admission": ADMISSION_QUICK_QUESTIONS,
            "law": LAW_QUICK_QUESTIONS,
            "compare": COMPARE_QUICK_QUESTIONS,
            "all": ALL_QUICK_QUESTIONS,
        },
        "law_file_count": len(law_files),
        "loaded_files": reg_files + adm_files + law_files,
        "section_count": len(reg_sections) + len(adm_sections) + len(law_sections),
        "server_writable": is_data_dir_writable(BASE_DIR / "data"),
        "staff_list": _get_staff_directory(),
    }


@app.post("/api/search", dependencies=[Depends(require_auth)])
def search_regulation(req: SearchRequest):
    """선택한 분야(학사/입학/법령/전체)·대학원·조건에 맞춰 3단 답변과 원문 대조 단락을 반환합니다."""
    question = req.question.strip()
    if not question:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_message": "질문이나 키워드를 먼저 입력해 주세요."},
        )

    scope = req.scope if req.scope in {"academic", "admission", "law", "compare", "all"} else "academic"
    context_text, target_sections, rag_chunks, rag_meta = _build_context_by_scope(
        scope=scope,
        school=req.school,
        admission_track=req.admission_track,
        question=question,
    )

    result = ask_regulation_qa(
        question=question,
        selected_school=req.school,
        admission_year=req.admission_year,
        regulation_context=context_text,
        scope=scope,
        admission_track=req.admission_track,
    )

    if not result.ok:
        return {"ok": False, "error_message": result.error_message}

    article_hints = [c.article for c in result.citations]
    if scope == "law" and rag_chunks:
        # 임베딩+리랭크로 정밀 선별된 법령 조항·별표·부칙 원문을 오른쪽 뷰어에 그대로 표시
        raw_matches = [
            {
                "section": ch["law_name"],
                "source_file": ch["source_file"],
                "page": str(ch["page_start"])
                if ch["page_start"] == ch["page_end"]
                else f"{ch['page_start']}-{ch['page_end']}",
                "match": ch["article_title"],
                "text": ch["text"],
            }
            for ch in rag_chunks[:8]
        ]
    elif scope == "compare":
        reg_raw = extract_matching_original_clauses(
            target_sections=[s for s in target_sections if "laws" not in str(s.source_file)],
            article_numbers=article_hints,
            keyword="",
            max_items=5,
        )
        law_raw = [
            {
                "section": ch["law_name"],
                "source_file": ch["source_file"],
                "page": str(ch["page_start"])
                if ch["page_start"] == ch["page_end"]
                else f"{ch['page_start']}-{ch['page_end']}",
                "match": ch["article_title"],
                "text": ch["text"],
            }
            for ch in rag_chunks[:4]
        ]
        raw_matches = [*reg_raw, *law_raw]
    else:
        raw_matches = extract_matching_original_clauses(
            target_sections=target_sections,
            article_numbers=article_hints,
            keyword="",
            max_items=8,
        )

    enriched_citations = []
    for c in result.citations:
        cd = asdict(c)
        cd["source_file"] = _guess_source_file_for_doc(cd.get("document", ""), target_sections, raw_matches)
        cd["page_num"] = _parse_first_page_num(cd.get("page", ""))
        enriched_citations.append(cd)

    for rm in raw_matches:
        rm["page_num"] = _parse_first_page_num(rm.get("page", ""))

    return {
        "ok": True,
        "scope": scope,
        "school": req.school,
        "admission_year": req.admission_year,
        "admission_track": req.admission_track,
        "question": question,
        "one_line_conclusion": result.one_line_conclusion,
        "details": result.details,
        "required_documents": result.required_documents,
        "addendum_caution": result.addendum_caution,
        "comparison_note": result.comparison_note,
        "comparison_rows": [asdict(r) for r in result.comparison_rows],
        "citations": enriched_citations,
        "memo_summary": result.memo_summary or result.one_line_conclusion,
        "raw_matches": raw_matches,
        "rag_meta": rag_meta,
    }


@app.post("/api/notice/english", dependencies=[Depends(require_auth)])
def create_english_email_notice(req: EnglishNoticeRequest):
    """검색된 입시·학사 안내 내용을 외국인 유학생용 공식 영문 이메일 초안으로 생성합니다."""
    return generate_english_email_notice(
        scope=req.scope,
        school=req.school,
        admission_year=req.admission_year,
        admission_track=req.admission_track,
        question=req.question,
        one_line_conclusion=req.one_line_conclusion,
        details=req.details,
        required_documents=req.required_documents,
        addendum_caution=req.addendum_caution,
        citations=req.citations,
    )


@app.post("/api/verify-raw", dependencies=[Depends(require_auth)])
def verify_raw_clauses(req: RawVerifyRequest):
    """[규정 원문 뷰어] 안에서 조항·키워드로 실제 PDF 원문을 직접 검색합니다."""
    scope = req.scope if req.scope in {"academic", "admission", "law", "compare", "all"} else "academic"
    target_sections = _get_target_sections_by_scope(
        scope=scope,
        school=req.school,
        admission_track=req.admission_track,
        keyword=req.keyword,
    )
    matches = extract_matching_original_clauses(
        target_sections=target_sections,
        article_numbers=req.articles,
        keyword=req.keyword,
        max_items=12,
    )
    for rm in matches:
        rm["page_num"] = _parse_first_page_num(rm.get("page", ""))
    return {"matches": matches}


@app.post("/api/raw-browse", dependencies=[Depends(require_auth)])
def browse_raw_document(req: RawVerifyRequest):
    """
    검색 전에도 오른쪽 [규정 원문 뷰어]가 비어 있지 않도록,
    선택한 분야·대학원의 실제 규정 원문(또는 키워드 검색 결과)을 바로 불러옵니다.
    """
    scope = req.scope if req.scope in {"academic", "admission", "law", "all"} else "academic"
    target_sections = _get_target_sections_by_scope(
        scope=scope,
        school=req.school,
        admission_track=req.admission_track,
        keyword=req.keyword,
    )

    if req.keyword.strip() or req.articles:
        matches = extract_matching_original_clauses(
            target_sections=target_sections,
            article_numbers=req.articles,
            keyword=req.keyword,
            max_items=12,
        )
        return {"matches": matches, "mode": "search"}

    # 키워드가 없으면 최우선 규정(예: 선택 대학원 시행세칙 / 모집요강 / 고등교육법) 앞쪽 원문을 바로 표시
    preview_items: List[Dict[str, str]] = []
    for sec in target_sections[:2]:
        for pno, txt in sec.pages[:5]:
            preview_items.append(
                {
                    "section": sec.title,
                    "source_file": sec.source_file,
                    "page": str(pno),
                    "match": "원문 미리보기",
                    "text": txt,
                }
            )
            if len(preview_items) >= 8:
                break
        if len(preview_items) >= 8:
            break
    return {"matches": preview_items, "mode": "preview"}


@app.get("/api/sync", dependencies=[Depends(require_auth)])
def get_shared_sync():
    """
    서버 파일에 저장된 최신 팀 공유 데이터(상담기록·연락망·학사일정·즐겨찾기)를
    한 번에 불러옵니다. (Cloudflare Tunnel 다중 PC 실시간 공유용)
    """
    payload = {
        "server_writable": is_data_dir_writable(BASE_DIR / "data"),
        "consultations": load_consultations(SAMPLE_CSV_PATH, WORKING_CSV_PATH),
        "contacts": load_contacts(CONTACTS_JSON_PATH),
        "schedules": load_schedules(SCHEDULES_JSON_PATH),
        "favorites": load_favorites(FAVORITES_JSON_PATH),
        "staff_list": _get_staff_directory(),
    }
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


@app.get("/api/favorites", dependencies=[Depends(require_auth)])
def get_favorites():
    """팀 공용 즐겨찾기를 반환합니다."""
    return JSONResponse(
        content=load_favorites(FAVORITES_JSON_PATH),
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/favorites", dependencies=[Depends(require_auth)])
def update_favorites(req: SyncFavoritesRequest):
    """팀 공용 즐겨찾기를 서버 파일에 저장합니다."""
    save_favorites(FAVORITES_JSON_PATH, req.model_dump())
    return {"ok": True}


@app.get("/api/contacts", dependencies=[Depends(require_auth)])
def get_contacts():
    """학과 연락처 목록을 반환합니다."""
    return {"rows": load_contacts(CONTACTS_JSON_PATH)}


@app.put("/api/contacts", dependencies=[Depends(require_auth)])
def update_contacts(req: SyncRowsRequest):
    """추가·수정·삭제된 학과 연락처 목록을 저장합니다."""
    save_contacts(CONTACTS_JSON_PATH, req.rows)
    return {"ok": True, "count": len(req.rows)}


@app.get("/api/schedules", dependencies=[Depends(require_auth)])
def get_schedules():
    """학사·입학 일정 목록을 반환합니다."""
    return {"rows": load_schedules(SCHEDULES_JSON_PATH)}


@app.put("/api/schedules", dependencies=[Depends(require_auth)])
def update_schedules(req: SyncRowsRequest):
    """추가·수정·삭제된 학사·입학 일정 목록을 저장합니다."""
    save_schedules(SCHEDULES_JSON_PATH, req.rows)
    return {"ok": True, "count": len(req.rows)}


@app.get("/api/consultations", dependencies=[Depends(require_auth)])
def get_consultations():
    """초기(샘플 또는 로컬 저장) 상담 이력 목록을 반환합니다."""
    rows = load_consultations(SAMPLE_CSV_PATH, WORKING_CSV_PATH)
    return {"rows": rows}


@app.post("/api/consultations")
def save_consultation(req: ConsultationRequest, current_user: Dict = Depends(require_auth)):
    """새 상담 메모를 저장하고(로컬 CSV 반영), 생성된 항목을 반환합니다."""
    record = req.model_dump()
    if not (record.get("담당상담원") or "").strip() or record.get("담당상담원") == "미입력":
        record["담당상담원"] = current_user.get("name") or "미입력"
    new_row = append_consultation(
        sample_path=SAMPLE_CSV_PATH,
        working_path=WORKING_CSV_PATH,
        record=record,
    )
    return {"ok": True, "row": new_row}


@app.put("/api/consultations", dependencies=[Depends(require_auth)])
def sync_consultations(req: SyncConsultationsRequest):
    """상담 목록에서 수정·삭제된 내역을 로컬 CSV에 동기화합니다."""
    save_all_consultations(WORKING_CSV_PATH, req.rows)
    return {"ok": True, "count": len(req.rows)}


@app.post("/api/export-csv", dependencies=[Depends(require_auth)])
def export_csv(req: ExportCsvRequest):
    """전달받은 상담 목록을 엑셀용 UTF-8 BOM CSV 파일로 내려받습니다."""
    csv_bytes = rows_to_excel_csv_bytes(req.rows)
    today = datetime.now().strftime("%Y%m%d")
    filename = f"grad_consultations_{today}.csv"
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ================= 📂 서식함 (업무 지원 → 서식) =================
ALLOWED_FORM_EXTS = {".hwp", ".hwpx", ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".zip"}
MAX_FORM_BYTES = 30 * 1024 * 1024
MAX_PDF_BYTES = 50 * 1024 * 1024


def _sanitize_upload_filename(raw_name: str, allowed_exts: set[str]) -> str | None:
    """경로 탈출(../)과 금지 문자를 차단하고 허용된 확장자만 통과시킵니다."""
    base = Path((raw_name or "").replace("\\", "/")).name.strip()
    if not base or base in {".", ".."} or "/" in base or "\\" in base:
        return None
    base = re.sub(r'[<>:"|?*\x00-\x1f]', "_", base).strip()
    ext = Path(base).suffix.lower()
    if ext not in allowed_exts:
        return None
    return base


def _load_forms_meta() -> Dict[str, Dict[str, str]]:
    if not FORMS_META_PATH.is_file():
        return {}
    try:
        data = json.loads(FORMS_META_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_forms_meta(meta: Dict[str, Dict[str, str]]) -> None:
    FORMS_META_PATH.parent.mkdir(parents=True, exist_ok=True)
    FORMS_META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _list_forms_payload() -> List[Dict]:
    FORMS_DIR.mkdir(parents=True, exist_ok=True)
    meta = _load_forms_meta()
    items: List[Dict] = []
    for f in sorted(FORMS_DIR.iterdir(), key=lambda p: p.stat().st_mtime if p.is_file() else 0, reverse=True):
        if not f.is_file() or f.name.startswith("."):
            continue
        ext = f.suffix.lower()
        if ext not in ALLOWED_FORM_EXTS:
            continue
        m = meta.get(f.name, {})
        st = f.stat()
        items.append(
            {
                "filename": f.name,
                "title": (m.get("title") or f.stem).strip(),
                "category": (m.get("category") or "학적(휴·복학·자퇴)").strip(),
                "description": (m.get("description") or "").strip(),
                "ext": ext.lstrip(".").upper(),
                "size_kb": max(1, round(st.st_size / 1024)),
                "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            }
        )
    return items


@app.get("/api/forms", dependencies=[Depends(require_auth)])
def list_forms():
    """업무 지원 → 서식함에 등록된 신청서·양식 목록을 반환합니다."""
    return JSONResponse(
        content={
            "forms": _list_forms_payload(),
            "server_writable": is_data_dir_writable(BASE_DIR / "data"),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/forms/upload", dependencies=[Depends(require_auth)])
async def upload_form(
    file: UploadFile = File(...),
    category: str = Form("학적(휴·복학·자퇴)"),
    title: str = Form(""),
    description: str = Form(""),
):
    """새 신청서·양식 파일(.hwp, .pdf, .docx, .xlsx 등)을 data/forms/에 업로드합니다."""
    if not is_data_dir_writable(BASE_DIR / "data"):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_message": "읽기 전용 서버 환경에서는 파일 업로드가 제한됩니다. 로컬/공유 PC 서버에서 이용해 주세요."},
        )
    safe_name = _sanitize_upload_filename(file.filename or "", ALLOWED_FORM_EXTS)
    if not safe_name:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_message": "허용된 서식 파일 형식(.hwp, .hwpx, .pdf, .docx, .xlsx, .pptx, .zip)만 올릴 수 있어요."},
        )
    raw = await file.read()
    if not raw:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "비어 있는 파일은 업로드할 수 없어요."})
    if len(raw) > MAX_FORM_BYTES:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "파일 크기는 30MB 이하만 업로드할 수 있어요."})

    FORMS_DIR.mkdir(parents=True, exist_ok=True)
    target = FORMS_DIR / safe_name
    target.write_bytes(raw)

    meta = _load_forms_meta()
    meta[safe_name] = {
        "title": (title or Path(safe_name).stem).strip(),
        "category": (category or "학적(휴·복학·자퇴)").strip(),
        "description": (description or "").strip(),
    }
    _save_forms_meta(meta)
    return {"ok": True, "message": f"'{meta[safe_name]['title']}' 서식이 등록되었습니다!", "forms": _list_forms_payload()}


@app.get("/api/forms/download", dependencies=[Depends(require_auth)])
def download_form(file: str):
    """서식 파일 다운로드 (한글 파일명 안전 인코딩)"""
    safe_name = _sanitize_upload_filename(file, ALLOWED_FORM_EXTS)
    if not safe_name:
        return JSONResponse(status_code=404, content={"detail": "Form not found"})
    target = FORMS_DIR / safe_name
    if not target.is_file():
        return JSONResponse(status_code=404, content={"detail": "Form not found"})
    encoded = quote(target.name)
    return FileResponse(
        target,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
    )


@app.delete("/api/forms", dependencies=[Depends(require_auth)])
def delete_form(file: str):
    """서식함에서 선택한 서식 파일을 삭제합니다."""
    if not is_data_dir_writable(BASE_DIR / "data"):
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "읽기 전용 서버에서는 삭제할 수 없습니다."})
    safe_name = _sanitize_upload_filename(file, ALLOWED_FORM_EXTS)
    if not safe_name:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "올바른 파일명이 아닙니다."})
    target = FORMS_DIR / safe_name
    if target.is_file():
        target.unlink()
    meta = _load_forms_meta()
    if safe_name in meta:
        del meta[safe_name]
        _save_forms_meta(meta)
    return {"ok": True, "message": f"'{safe_name}' 서식이 삭제되었습니다.", "forms": _list_forms_payload()}


# ================= 📤 데이터 → 탭별 PDF 업로드 관리 =================
PDF_CATEGORIES = {
    "regulations": ("학사 규정", REGULATIONS_DIR, REGULATIONS_CACHE_PATH),
    "admissions": ("입시", ADMISSIONS_DIR, ADMISSIONS_CACHE_PATH),
    "laws": ("고등교육법·법령", LAWS_DIR, LAWS_CACHE_PATH),
    "contacts": ("내부 연락망 PDF", CONTACTS_DIR, None),
}


def _refresh_category_cache(category: str) -> None:
    """PDF가 추가·교체·삭제되면 해당 분야의 디스크·메모리 캐시를 즉시 갱신합니다."""
    global _REGULATION_CACHE, _ADMISSION_CACHE, _LAW_CACHE
    if category == "regulations":
        if REGULATIONS_CACHE_PATH.is_file():
            REGULATIONS_CACHE_PATH.unlink()
        _REGULATION_CACHE = None
        _get_regulations()
    elif category == "admissions":
        if ADMISSIONS_CACHE_PATH.is_file():
            ADMISSIONS_CACHE_PATH.unlink()
        _ADMISSION_CACHE = None
        _get_admissions()
    elif category == "laws":
        if LAWS_CACHE_PATH.is_file():
            LAWS_CACHE_PATH.unlink()
        _LAW_CACHE = None
        clear_law_index_cache()
        _get_laws()


def _list_pdfs_by_category() -> Dict[str, List[Dict]]:
    grouped: Dict[str, List[Dict]] = {}
    for key, (_, folder, _) in PDF_CATEGORIES.items():
        folder.mkdir(parents=True, exist_ok=True)
        rows: List[Dict] = []
        for pdf in sorted(folder.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True):
            st = pdf.stat()
            rows.append(
                {
                    "filename": pdf.name,
                    "size_kb": max(1, round(st.st_size / 1024)),
                    "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                }
            )
        grouped[key] = rows
    return grouped


@app.get("/api/data/pdfs", dependencies=[Depends(require_auth)])
def list_data_pdfs():
    """데이터 → PDF 업로드 화면용 4개 탭별 PDF 목록을 반환합니다."""
    return JSONResponse(
        content={
            "categories": _list_pdfs_by_category(),
            "server_writable": is_data_dir_writable(BASE_DIR / "data"),
            "laws_indexed": LAWS_INDEX_PATH.is_file(),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/data/pdfs/upload", dependencies=[Depends(require_auth)])
async def upload_data_pdf(
    category: str = Form(...),
    file: UploadFile = File(...),
):
    """선택한 탭(학사 규정 / 입시 / 고등교육법 / 연락망)에 PDF 파일을 업로드하고 캐시를 자동 갱신합니다."""
    if not is_data_dir_writable(BASE_DIR / "data"):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error_message": "읽기 전용 서버 환경에서는 PDF 업로드가 제한됩니다. 로컬/공유 PC 서버에서 이용해 주세요."},
        )
    if category not in PDF_CATEGORIES:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "올바른 분류 탭을 선택해 주세요."})

    safe_name = _sanitize_upload_filename(file.filename or "", {".pdf"})
    if not safe_name:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "PDF 파일(.pdf)만 업로드할 수 있어요."})

    raw = await file.read()
    if not raw or not raw.startswith(b"%PDF"):
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "올바른 PDF 파일이 아닙니다. 파일을 다시 확인해 주세요."})
    if len(raw) > MAX_PDF_BYTES:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "PDF 파일은 50MB 이하만 업로드할 수 있어요."})

    label, folder, _ = PDF_CATEGORIES[category]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / safe_name
    existed = target.is_file()
    target.write_bytes(raw)
    _refresh_category_cache(category)

    extra_note = " (법령 RAG 정밀검색 반영을 위해 아래 [⚡ 법령 색인 갱신] 버튼을 눌러 주세요!)" if category == "laws" else " 검색에 즉시 반영되었습니다!"
    action_word = "교체(업데이트)" if existed else "업로드"
    return {
        "ok": True,
        "message": f"[{label}] '{safe_name}' 파일이 {action_word}되었습니다.{extra_note}",
        "categories": _list_pdfs_by_category(),
    }


@app.delete("/api/data/pdfs", dependencies=[Depends(require_auth)])
def delete_data_pdf(category: str, file: str):
    """선택한 분류의 PDF 파일을 삭제하고 캐시를 자동 갱신합니다."""
    if not is_data_dir_writable(BASE_DIR / "data"):
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "읽기 전용 서버에서는 삭제할 수 없습니다."})
    if category not in PDF_CATEGORIES:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "올바른 분류 탭이 아닙니다."})
    safe_name = _sanitize_upload_filename(file, {".pdf"})
    if not safe_name:
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "올바른 PDF 파일명이 아닙니다."})
    label, folder, _ = PDF_CATEGORIES[category]
    target = folder / safe_name
    if not target.is_file():
        return JSONResponse(status_code=404, content={"ok": False, "error_message": "해당 PDF 파일을 찾을 수 없습니다."})
    target.unlink()
    _refresh_category_cache(category)
    return {
        "ok": True,
        "message": f"[{label}] '{safe_name}' 파일이 삭제되었고 캐시가 갱신되었습니다.",
        "categories": _list_pdfs_by_category(),
    }


@app.post("/api/data/laws/reindex", dependencies=[Depends(require_auth)])
def reindex_laws_rag():
    """고등교육법·법령 PDF 변경 후 임베딩 RAG 색인(data/laws_index.json)을 다시 생성합니다."""
    if not is_data_dir_writable(BASE_DIR / "data"):
        return JSONResponse(status_code=400, content={"ok": False, "error_message": "읽기 전용 서버에서는 색인을 갱신할 수 없습니다."})
    try:
        payload = build_law_index(LAWS_DIR, LAWS_INDEX_PATH, LAWS_CACHE_PATH)
        clear_law_index_cache()
        global _LAW_CACHE
        _LAW_CACHE = None
        _get_laws()
        return {
            "ok": True,
            "message": f"법령 RAG 색인이 완료되었습니다! (총 {len(payload.get('chunks', []))}개 조항·별표 반영)",
            "chunk_count": len(payload.get("chunks", [])),
        }
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error_message": f"법령 색인 생성 중 오류가 발생했습니다: {exc}"},
        )
