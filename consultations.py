"""
상담 메모를 CSV 파일로 읽고 저장·수정하며,
엑셀(Excel)에서 한글이 깨지지 않게 내려받도록 도와주는 모듈입니다.
(무거운 외부 라이브러리 없이 파이썬 기본 csv 도구만 사용해 Vercel 배포에도 가볍습니다.)
"""

from __future__ import annotations

import csv
import io
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List

COLUMNS: List[str] = [
    "상담일시",
    "처리상태",
    "담당상담원",
    "업무담당자",
    "대학원구분",
    "입학년도",
    "상담자이름",
    "학과",
    "질문내용",
    "답변요약",
    "근거조항",
    "특이사항",
]


def _normalize_row(raw: Dict[str, str]) -> Dict[str, str]:
    row = {col: str(raw.get(col) or "").strip() for col in COLUMNS}
    if row["처리상태"] not in {"회신 필요", "확인 중", "완료"}:
        row["처리상태"] = "완료"
    return row


def _read_csv_rows(path: Path) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    rows: List[Dict[str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            rows.append(_normalize_row(raw))
    return rows


def load_consultations(sample_path: Path, working_path: Path) -> List[Dict[str, str]]:
    """
    상담 이력을 불러옵니다.
    로컬에서는 data/consultations.csv를 우선 사용하고,
    읽기 전용 웹 서버(Vercel)에서는 sample_consultations.csv를 안전하게 읽어옵니다.
    """
    if working_path.exists():
        return _read_csv_rows(working_path)
    if sample_path.exists():
        try:
            working_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(sample_path, working_path)
            return _read_csv_rows(working_path)
        except OSError:
            return _read_csv_rows(sample_path)
    return []


def save_all_consultations(working_path: Path, rows: List[Dict[str, str]]) -> None:
    """
    수정·삭제된 전체 상담 목록을 로컬 CSV에 반영합니다.
    Vercel(읽기 전용 파일 시스템)에서는 오류 없이 안전하게 건너뜁니다.
    """
    try:
        working_path.parent.mkdir(parents=True, exist_ok=True)
        with working_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow(_normalize_row(row))
    except OSError:
        pass


def append_consultation(
    sample_path: Path,
    working_path: Path,
    record: Dict[str, str],
) -> Dict[str, str]:
    """새 상담 내역 1건을 추가하고 생성된 항목을 반환합니다."""
    new_row = _normalize_row(record)
    if not new_row["상담일시"]:
        new_row["상담일시"] = datetime.now().strftime("%Y-%m-%d %H:%M")

    try:
        existing = load_consultations(sample_path, working_path)
        save_all_consultations(working_path, [new_row, *existing])
    except OSError:
        pass

    return new_row


def rows_to_excel_csv_bytes(rows: List[Dict[str, str]]) -> bytes:
    """윈도우 엑셀에서 한글이 깨지지 않도록 UTF-8 BOM(utf-8-sig) CSV를 만듭니다."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
    writer.writeheader()
    for row in rows:
        writer.writerow(_normalize_row(row))
    return buffer.getvalue().encode("utf-8-sig")
