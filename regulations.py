"""
학사 규정(학칙·시행세칙) 및 입학 모집요강 문서를 읽고
대학원별·전형별로 깔끔하게 정리해 주는 모듈입니다.
비유하자면, 책장에 꽂힌 [학사 규정집]과 [입학 모집요강]에서
필요한 쪽만 빠르게 찾아 펼쳐 주는 '사서 선생님' 역할을 합니다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from pypdf import PdfReader

# 수원대학교 학칙 제2조 기준 대학원 목록 (일반대학원 + 12개 특수대학원)
SPECIAL_GRAD_SCHOOLS: List[str] = [
    "경영대학원",
    "고용서비스대학원",
    "공공정책대학원",
    "공학대학원",
    "교육대학원",
    "글로벌창업대학원",
    "문화예술대학원",
    "미술대학원",
    "사회복지대학원",
    "스포츠과학대학원",
    "음악대학원",
    "호텔관광대학원",
]

GRAD_SCHOOL_OPTIONS: List[str] = [
    "전체 비교",
    "일반대학원",
    *SPECIAL_GRAD_SCHOOLS,
]

ADMISSION_TRACK_OPTIONS: List[str] = [
    "전체 (내국인+외국인)",
    "내국인 신(편)입생",
    "외국인 전형",
]

# '전체 비교' 질문 시 빠른 핵심 발췌를 돕는 일상어 -> 규정어 보조 키워드
SYNONYM_GROUPS: List[List[str]] = [
    ["논문", "학점", "대체", "비논문", "졸업", "학위수여", "청구논문", "추가학점", "이수학점"],
    ["휴학", "복학", "제적", "자퇴", "재입학", "등록", "수업연한"],
    ["수료", "연구등록", "이수학점", "졸업학점", "평점", "성적"],
    ["전과", "전공", "변경", "과정전환", "편입"],
    ["장학", "장학금", "성적", "감면", "지급"],
    ["외국어", "종합시험", "면제", "자격시험", "영어", "어학"],
    ["연계", "통합", "석박사", "학석사"],
    ["입학", "원서", "전형", "일정", "면접", "실기", "제출서류", "전형료", "모집", "외국인"],
    ["고등교육법", "시행령", "법령", "수업연한", "정원", "계약학과", "공동운영", "학위"],
]


@dataclass
class RegulationSection:
    """대학원별 또는 공통 규정/입학요강 한 묶음의 정보"""

    key: str
    title: str
    source_file: str
    pages: List[Tuple[int, str]]

    @property
    def full_text(self) -> str:
        chunks = []
        for page_no, text in self.pages:
            chunks.append(f"[출처: {self.source_file} / {self.title} / p.{page_no}]\n{text}")
        return "\n\n".join(chunks)


def _normalize_for_heading(line: str) -> str:
    return re.sub(r"[\s·ㆍ・]+", "", line)


def _detect_section_start(page_text: str) -> Tuple[str, str] | None:
    raw_lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    if not raw_lines:
        return None

    top_preview = " ".join(raw_lines[:6])
    if "목" in top_preview and "차" in top_preview and ("··" in page_text or ".." in page_text):
        return None

    candidate_lines = [
        line for line in raw_lines if not re.fullmatch(r"[-–—\s\d]+", line)
    ][:2]

    for line in candidate_lines:
        if line.startswith(("제", "①", "②", "③", "④", "⑤")) or line.endswith("다."):
            continue
        compact = _normalize_for_heading(line)

        for school in SPECIAL_GRAD_SCHOOLS:
            if compact in (f"{school}학칙시행세칙", f"{school}시행세칙"):
                return school, f"{school} 학칙시행세칙"

        if compact in ("대학원학칙시행세칙", "일반대학원학칙시행세칙"):
            return "일반대학원", "일반대학원 학칙시행세칙"

        if compact in ("장학금지급규정", "대학원장학금지급규정"):
            return "장학금 지급규정", "장학금 지급규정"
        if compact in ("학석사연계과정운영규정", "대학원학석사연계과정운영규정"):
            return "학·석사 연계과정 운영 규정", "학·석사 연계과정 운영 규정"
        if compact in ("석박사통합과정운영규정", "대학원석박사통합과정운영규정"):
            return "석·박사 통합과정 운영 규정", "석·박사 통합과정 운영 규정"

    return None


def _guess_key_from_filename(filename: str) -> Tuple[str, str]:
    stem = Path(filename).stem
    for school in SPECIAL_GRAD_SCHOOLS:
        if school in stem:
            return school, stem
    if "일반대학원" in stem:
        return "일반대학원", stem
    if "장학금" in stem:
        return "장학금 지급규정", stem
    if "연계과정" in stem:
        return "학·석사 연계과정 운영 규정", stem
    if "통합과정" in stem:
        return "석·박사 통합과정 운영 규정", stem
    if "학칙" in stem and "시행세칙" not in stem:
        return "대학원 학칙", stem
    return "기타 공통 규정", stem


def _guess_admission_key(filename: str) -> Tuple[str, str]:
    """입학 모집요강 파일 이름에서 전형 구분을 판별합니다."""
    stem = Path(filename).stem
    if "외국인" in stem:
        return "외국인 전형", stem
    return "내국인 신(편)입생", stem


def _list_doc_files(directory: Path) -> List[Path]:
    if not directory.exists():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in {".pdf", ".txt", ".md"} and not p.name.startswith(".")
    )


def _read_plain_or_pdf_pages(file_path: Path) -> List[Tuple[int, str]]:
    suffix = file_path.suffix.lower()
    pages: List[Tuple[int, str]] = []
    if suffix == ".pdf":
        try:
            reader = PdfReader(str(file_path))
        except Exception:
            return pages
        for idx, page in enumerate(reader.pages):
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append((idx + 1, txt))
    else:
        try:
            txt = file_path.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError:
            txt = file_path.read_text(encoding="cp949", errors="ignore").strip()
        if txt:
            pages.append((1, txt))
    return pages


def _save_sections_cache(
    cache_path: Path,
    sections: Dict[str, RegulationSection],
    loaded_files: List[str],
) -> None:
    payload = {
        "loaded_files": loaded_files,
        "sections": [
            {
                "key": sec.key,
                "title": sec.title,
                "source_file": sec.source_file,
                "pages": [[pno, txt] for pno, txt in sec.pages],
            }
            for sec in sections.values()
        ],
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _try_load_sections_cache(
    source_dir: Path,
    cache_path: Path | None,
) -> Tuple[Dict[str, RegulationSection], List[str]] | None:
    if cache_path is None or not cache_path.exists():
        return None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        cached_files = cached.get("loaded_files", [])
        current_files = [p.name for p in _list_doc_files(source_dir)]
        if not current_files or current_files == cached_files:
            sections: Dict[str, RegulationSection] = {}
            for item in cached.get("sections", []):
                sec = RegulationSection(
                    key=item["key"],
                    title=item["title"],
                    source_file=item["source_file"],
                    pages=[(int(p[0]), str(p[1])) for p in item.get("pages", [])],
                )
                sections[sec.key] = sec
            return sections, cached_files
    except Exception:
        return None
    return None


def parse_regulations_from_files(regulations_dir: Path) -> Tuple[Dict[str, RegulationSection], List[str]]:
    """data/regulations/ 폴더의 학칙·시행세칙 파일들을 대학원별 섹션으로 나눕니다."""
    sections: Dict[str, RegulationSection] = {}
    loaded_files: List[str] = []

    def add_page(key: str, title: str, source_file: str, page_no: int, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        if key not in sections:
            sections[key] = RegulationSection(
                key=key,
                title=title,
                source_file=source_file,
                pages=[],
            )
        sections[key].pages.append((page_no, cleaned))

    for file_path in _list_doc_files(regulations_dir):
        loaded_files.append(file_path.name)
        if file_path.suffix.lower() == ".pdf":
            try:
                reader = PdfReader(str(file_path))
            except Exception:
                continue

            detected_starts: Dict[int, Tuple[str, str]] = {}
            page_texts: List[str] = []
            for idx, page in enumerate(reader.pages):
                txt = (page.extract_text() or "").strip()
                page_texts.append(txt)
                found = _detect_section_start(txt)
                if found:
                    detected_starts[idx] = found

            if len(detected_starts) >= 2:
                current_key: str | None = None
                current_title: str = file_path.stem
                for idx, txt in enumerate(page_texts):
                    if idx in detected_starts:
                        current_key, current_title = detected_starts[idx]
                    if current_key is not None:
                        add_page(current_key, current_title, file_path.name, idx + 1, txt)
            else:
                key, title = _guess_key_from_filename(file_path.name)
                for idx, txt in enumerate(page_texts):
                    add_page(key, title, file_path.name, idx + 1, txt)
        else:
            key, title = _guess_key_from_filename(file_path.name)
            for pno, txt in _read_plain_or_pdf_pages(file_path):
                add_page(key, title, file_path.name, pno, txt)

    return sections, loaded_files


def load_regulation_sections(
    regulations_dir: Path,
    cache_path: Path | None = None,
) -> Tuple[Dict[str, RegulationSection], List[str]]:
    cached = _try_load_sections_cache(regulations_dir, cache_path)
    if cached is not None:
        return cached

    sections, loaded_files = parse_regulations_from_files(regulations_dir)
    if cache_path is not None and sections:
        try:
            _save_sections_cache(cache_path, sections, loaded_files)
        except OSError:
            pass
    return sections, loaded_files


def load_admission_sections(
    admissions_dir: Path,
    cache_path: Path | None = None,
) -> Tuple[Dict[str, RegulationSection], List[str]]:
    """data/admissions/ 폴더의 입학 모집요강 파일들을 전형별로 불러옵니다."""
    cached = _try_load_sections_cache(admissions_dir, cache_path)
    if cached is not None:
        return cached

    sections: Dict[str, RegulationSection] = {}
    loaded_files: List[str] = []

    for file_path in _list_doc_files(admissions_dir):
        loaded_files.append(file_path.name)
        pages = _read_plain_or_pdf_pages(file_path)
        if not pages:
            continue
        track_key, title = _guess_admission_key(file_path.name)
        # 같은 전형 파일이 여러 개여도 모두 보존되도록 고유 키 부여
        sec_key = track_key if track_key not in sections else f"{track_key}::{file_path.stem}"
        sections[sec_key] = RegulationSection(
            key=sec_key,
            title=title,
            source_file=file_path.name,
            pages=pages,
        )

    if cache_path is not None and sections:
        try:
            _save_sections_cache(cache_path, sections, loaded_files)
        except OSError:
            pass
    return sections, loaded_files


def load_law_sections(
    laws_dir: Path,
    cache_path: Path | None = None,
) -> Tuple[Dict[str, RegulationSection], List[str]]:
    """data/laws/ 폴더의 고등교육법 및 시행령 등 국가법령 문서를 불러옵니다."""
    cached = _try_load_sections_cache(laws_dir, cache_path)
    if cached is not None:
        return cached

    sections: Dict[str, RegulationSection] = {}
    loaded_files: List[str] = []

    for file_path in _list_doc_files(laws_dir):
        loaded_files.append(file_path.name)
        pages = _read_plain_or_pdf_pages(file_path)
        if not pages:
            continue
        stem = file_path.stem
        sec_key = stem if stem not in sections else f"{stem}::{len(sections)}"
        sections[sec_key] = RegulationSection(
            key=sec_key,
            title=stem,
            source_file=file_path.name,
            pages=pages,
        )

    if cache_path is not None and sections:
        try:
            _save_sections_cache(cache_path, sections, loaded_files)
        except OSError:
            pass
    return sections, loaded_files


def _expand_query_keywords(question: str) -> List[str]:
    tokens = [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", question) if len(t) >= 2]
    stopwords = {"있나요", "인가요", "가능한가요", "여부", "관련", "안내", "어떻게", "무엇", "대신", "할수"}
    keywords = [t for t in tokens if t not in stopwords]

    expanded = list(keywords)
    for group in SYNONYM_GROUPS:
        if any(any(g in kw or kw in g for kw in keywords) for g in group):
            for g in group:
                if g not in expanded:
                    expanded.append(g)
    return expanded


def build_context_for_school(
    sections: Dict[str, RegulationSection],
    selected_school: str,
    question: str = "",
) -> Tuple[str, List[RegulationSection]]:
    """
    학사 규정 본문을 구성합니다.
    ※ 우선순위: [1순위] 선택한 대학원의 학칙시행세칙 (세부 기준 최우선)
               → [보조] 질문 관련 부속 규정 (장학/연계/통합)
               → [2순위] 대학원 학칙 (상위 기본 규정 참고용)
    """
    chosen: List[RegulationSection] = []

    if selected_school == "전체 비교":
        keywords = _expand_query_keywords(question)
        parts = []

        for school in ["일반대학원", *SPECIAL_GRAD_SCHOOLS]:
            if school not in sections:
                continue
            sec = sections[school]
            chosen.append(sec)

            selected_pages = []
            for pno, txt in sec.pages:
                if not keywords or "부칙" in txt or any(kw in txt for kw in keywords):
                    selected_pages.append((pno, txt))
            if not selected_pages:
                selected_pages = sec.pages[:3]
            if len(selected_pages) > 3:
                scored = sorted(
                    selected_pages,
                    key=lambda item: sum(item[1].count(kw) for kw in keywords) + (2 if "부칙" in item[1] else 0),
                    reverse=True,
                )[:3]
                scored.sort(key=lambda item: item[0])
                selected_pages = scored

            chunks = [
                f"[출처: {sec.source_file} / {sec.title} / p.{pno}]\n{txt}"
                for pno, txt in selected_pages
            ]
            parts.append(
                f"====================\n[1순위 · 세부 시행세칙: {sec.title}]\n====================\n"
                + "\n\n".join(chunks)
            )

        for common_key in ["장학금 지급규정", "학·석사 연계과정 운영 규정", "석·박사 통합과정 운영 규정"]:
            if common_key in sections:
                sec = sections[common_key]
                if any(kw in sec.title or any(kw in t for _, t in sec.pages) for kw in keywords):
                    chosen.append(sec)
                    parts.append(f"====================\n[세부 부속 규정: {sec.title}]\n====================\n{sec.full_text}")

        if "대학원 학칙" in sections:
            sec = sections["대학원 학칙"]
            chosen.append(sec)
            parts.append(f"====================\n[2순위 · 상위 기본 규정(참고): {sec.title}]\n====================\n{sec.full_text}")

        return "\n\n".join(parts), chosen

    parts = []
    if selected_school in sections:
        sec = sections[selected_school]
        chosen.append(sec)
        parts.append(f"====================\n[1순위 · 최우선 세부 규정: {sec.title}]\n====================\n{sec.full_text}")

    q_lower = question.lower()
    conditional_commons = [
        ("장학금 지급규정", ["장학", "감면", "등록금", "성적", "평점"]),
        ("학·석사 연계과정 운영 규정", ["연계", "학석사", "학·석사", "조기"]),
        ("석·박사 통합과정 운영 규정", ["통합", "석박사", "석·박사", "전환"]),
    ]
    for common_key, triggers in conditional_commons:
        if common_key in sections and (not q_lower or any(t in q_lower for t in triggers)):
            sec = sections[common_key]
            chosen.append(sec)
            parts.append(f"====================\n[세부 부속 규정: {sec.title}]\n====================\n{sec.full_text}")

    if "기타 공통 규정" in sections:
        sec = sections["기타 공통 규정"]
        chosen.append(sec)
        parts.append(f"====================\n[기타 참고 규정: {sec.title}]\n====================\n{sec.full_text}")

    if "대학원 학칙" in sections:
        sec = sections["대학원 학칙"]
        chosen.append(sec)
        parts.append(f"====================\n[2순위 · 상위 기본 규정(참고): {sec.title}]\n====================\n{sec.full_text}")

    return "\n\n".join(parts), chosen


def _annotate_foreign_track_markers(text: str) -> str:
    """
    외국인 모집요강의 학과/전공 앞 '*', '**', '*,**' 기호를
    AI가 마크다운 기호로 오해하지 않도록 명확한 트랙 표기로 주석을 붙여 전달합니다.
    (원문 뷰어에는 원본 PDF 텍스트가 그대로 유지됩니다.)
    """
    annotated = re.sub(r"(?m)(^|\s)\*,\*\*([가-힣A-Za-z])", r"\1[한국어·영어·중국어트랙] \2", text)
    annotated = re.sub(r"(?m)(^|\s)\*\*([가-힣A-Za-z])", r"\1[한국어·중국어트랙] \2", annotated)
    annotated = re.sub(r"(?m)(^|\s)\*([가-힣A-Za-z])", r"\1[한국어·영어트랙] \2", annotated)
    return annotated


def build_context_for_admission(
    admission_sections: Dict[str, RegulationSection],
    admission_track: str = "전체 (내국인+외국인)",
) -> Tuple[str, List[RegulationSection]]:
    """선택한 입학 전형(전체 / 내국인 신·편입생 / 외국인 전형)에 맞춰 모집요강 본문을 구성합니다."""
    chosen: List[RegulationSection] = []
    for key, sec in admission_sections.items():
        if admission_track == "내국인 신(편)입생":
            if key.startswith("내국인"):
                chosen.append(sec)
        elif admission_track == "외국인 전형":
            if key.startswith("외국인"):
                chosen.append(sec)
        else:
            chosen.append(sec)

    # 일치하는 전형이 없으면 전체 요강 사용
    if not chosen:
        chosen = list(admission_sections.values())

    # 내국인 요강 -> 외국인 요강 순으로 보기 좋게 정렬
    chosen.sort(key=lambda s: (1 if "외국인" in s.title else 0, s.title))

    parts = []
    for sec in chosen:
        body = _annotate_foreign_track_markers(sec.full_text) if "외국인" in sec.title else sec.full_text
        parts.append(f"====================\n[입학 모집요강: {sec.title}]\n====================\n{body}")
    return "\n\n".join(parts), chosen


def build_context_for_laws(
    law_sections: Dict[str, RegulationSection],
    question: str = "",
) -> Tuple[str, List[RegulationSection]]:
    """
    고등교육법·시행령 등 법령 본문을 구성합니다.
    문서가 길 경우(예: 40쪽 이상) 질문 키워드 및 '대학원'·'부칙' 관련 쪽을 우선 선별해
    빠른 응답 속도를 유지합니다.
    """
    chosen = list(law_sections.values())
    if not chosen:
        return "", []

    keywords = _expand_query_keywords(question)
    parts: List[str] = []

    for sec in chosen:
        total_chars = sum(len(txt) for _, txt in sec.pages)
        if total_chars <= 38000 or not keywords:
            parts.append(f"====================\n[상위 법령: {sec.title}]\n====================\n{sec.full_text}")
            continue

        scored = sorted(
            sec.pages,
            key=lambda item: (
                sum(item[1].count(kw) for kw in keywords) * 3
                + (2 if "대학원" in item[1] else 0)
                + (1 if "부칙" in item[1] else 0)
            ),
            reverse=True,
        )[:18]
        scored.sort(key=lambda item: item[0])
        chunks = [f"[출처: {sec.source_file} / {sec.title} / p.{pno}]\n{txt}" for pno, txt in scored]
        parts.append(
            f"====================\n[상위 법령: {sec.title}]\n====================\n"
            + "\n\n".join(chunks)
        )

    return "\n\n".join(parts), chosen


def extract_matching_original_clauses(
    target_sections: List[RegulationSection],
    article_numbers: List[str],
    keyword: str = "",
    max_items: int = 8,
) -> List[Dict[str, str]]:
    """
    [근거 조항 원문 펼쳐보기]에서 실제 PDF 원문을 그대로 대조할 수 있도록
    언급된 조항 번호(예: 제24조, 부칙), 입학요강 항목명(예: 전형일정, 제출서류),
    또는 검색어가 포함된 실제 원문 단락을 찾아 반환합니다.
    """
    results: List[Dict[str, str]] = []
    seen = set()

    # 1) 학칙·시행세칙 조항 패턴 추출
    patterns: List[str] = []
    for item in article_numbers:
        for m in re.findall(r"제\s*\d+\s*조(?:의\s*\d+)?|부\s*칙", item):
            compact = re.sub(r"\s+", "", m)
            if compact not in patterns:
                patterns.append(compact)

    # 2) 입학요강 항목명(예: 전형일정, 지원자격, 제출서류, 장학제도 등)도 함께 매칭 후보로 추가
    topic_hints: List[str] = []
    for item in article_numbers:
        for tok in re.findall(r"[가-힣]{2,}", item):
            if tok not in {"관련", "조항", "항목", "안내", "대학원", "모집요강"} and tok not in topic_hints:
                topic_hints.append(tok)

    kw = keyword.strip()

    for sec in target_sections:
        for page_no, page_text in sec.pages:
            # 조항이 있는 문서는 조항 단위로, 입학요강처럼 조항이 없는 문서는 쪽 단위로 분리
            has_articles = bool(re.search(r"(?:^|\n)\s*제\s*\d+\s*조", page_text))
            blocks = (
                re.split(r"(?=(?:^|\n)\s*(?:제\s*\d+\s*조(?:의\s*\d+)?|부\s*칙))", page_text)
                if has_articles
                else [page_text]
            )
            for block in blocks:
                cleaned = block.strip()
                if len(cleaned) < 10:
                    continue
                compact_block = re.sub(r"\s+", "", cleaned)

                matched_label = None
                if kw:
                    if kw in cleaned:
                        matched_label = f"검색어 '{kw}'"
                else:
                    for pat in patterns:
                        if pat in compact_block:
                            matched_label = pat
                            break
                    if not matched_label and not has_articles:
                        for hint in topic_hints:
                            if hint in cleaned:
                                matched_label = hint
                                break

                if matched_label:
                    uid = (sec.title, page_no, cleaned[:60])
                    if uid in seen:
                        continue
                    seen.add(uid)
                    results.append(
                        {
                            "section": sec.title,
                            "source_file": sec.source_file,
                            "page": str(page_no),
                            "match": matched_label,
                            "text": cleaned,
                        }
                    )
                    if len(results) >= max_items:
                        return results

    return results
