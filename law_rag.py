"""
법령 문서(고등교육법, 시행령, 대학 등록금에 관한 규칙, 교원자격검정령 등)를
조항·별표·부칙 단위로 분할하고,
  1단계: Gemini 임베딩(Embedding)으로 의미 유사 조항 20건 1차 추출
  2단계: AI 리랭크(Rerank)로 핵심 근거 조항 7건 정밀 선별
을 수행하는 경량 RAG 엔진입니다. (Vercel 무료 서버에서도 외부 DB 없이 동작)

새 법령 PDF를 `data/laws/`에 추가·교체한 뒤에는 아래 명령으로 색인을 갱신합니다:
    .venv\\Scripts\\python.exe law_rag.py
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pypdf import PdfReader

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIM = 512
RERANK_MODELS: List[str] = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.7-flash",
]

# 법령 본문 조항·부칙·별표 구분 정규식
ARTICLE_START_RE = re.compile(
    r"^(제\s*\d+\s*조(?:의\s*\d+)?\s*(?:\([^)\n]{1,40}\)|삭제))"
)
ADDENDUM_START_RE = re.compile(r"^(부\s*칙\s*<[^>\n]+>|부\s*칙\s*$)")
BYEOLPYO_START_RE = re.compile(r"^(?:■\s*[^\n]*?\[별표[^\]]*\]|\[별표[^\]]*\])")
CHAPTER_LINE_RE = re.compile(r"^제\s*\d+\s*장(?:\s+[^\n]+)?$")
HEADER_NOISE_RE = re.compile(r"^법제처\s+\d+\s+국가법령정보센터$")


@dataclass
class LawChunk:
    chunk_id: int
    law_name: str
    source_file: str
    article_title: str
    kind: str  # "article" | "byeolpyo" | "addendum"
    page_start: int
    page_end: int
    text: str
    embedding: List[float]


def clean_law_name(filename: str) -> str:
    """'고등교육법 시행령(대통령령)(제36508호)(20261203).pdf' -> '고등교육법 시행령'"""
    stem = Path(filename).stem
    # 국가법령정보센터 저장 파일의 괄호 메타정보 제거
    cleaned = re.sub(r"\([^)]*\)", "", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or stem


def _clean_page_lines(raw_text: str, law_name: str) -> List[str]:
    """쪽 머릿글('법제처 ... 국가법령정보센터' 및 반복 법령명)을 정리합니다."""
    lines: List[str] = []
    compact_law = re.sub(r"\s+", "", law_name)
    for idx, line in enumerate(raw_text.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        if HEADER_NOISE_RE.match(stripped):
            continue
        # 각 페이지 상단 1~2줄에 반복되는 법령 제목 단독 줄 제거
        if idx <= 2 and re.sub(r"\s+", "", stripped) == compact_law:
            continue
        lines.append(stripped)
    return lines


def _split_long_text(text: str, header_prefix: str, max_chars: int = 2100, overlap: int = 220) -> List[str]:
    """조항이나 별표가 지나치게 길 경우 문맥이 끊기지 않게 분할합니다."""
    if len(text) <= max_chars:
        return [text]

    parts: List[str] = []
    start = 0
    total = len(text)
    part_no = 1
    while start < total:
        end = min(total, start + max_chars)
        if end < total:
            # 줄바꿈 경계에서 자연스럽게 자르기
            nl = text.rfind("\n", start + int(max_chars * 0.6), end)
            if nl > start:
                end = nl
        snippet = text[start:end].strip()
        if snippet:
            if part_no > 1 and not snippet.startswith(header_prefix[:12]):
                snippet = f"{header_prefix} (계속 {part_no})\n{snippet}"
            parts.append(snippet)
            part_no += 1
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return parts


def parse_law_pdf_to_chunks(pdf_path: Path) -> Tuple[str, List[Dict]]:
    """
    법령 PDF 1개를 읽어 조항(제○조), 별표([별표]), 부칙 단위의 딕셔너리 목록으로 분할합니다.
    """
    law_name = clean_law_name(pdf_path.name)
    reader = PdfReader(str(pdf_path))

    # (page_no, line) 시퀀스 생성
    page_lines: List[Tuple[int, str]] = []
    for pno, page in enumerate(reader.pages, start=1):
        raw = (page.extract_text() or "").strip()
        if not raw:
            continue
        for ln in _clean_page_lines(raw, law_name):
            page_lines.append((pno, ln))

    raw_blocks: List[Dict] = []
    current: Optional[Dict] = None
    in_addendum = False
    in_byeolpyo = False
    current_chapter = ""

    def flush_current():
        nonlocal current
        if current and current["lines"]:
            text = "\n".join(current["lines"]).strip()
            # 삭제된 빈 조항("제12조 삭제 <2012. 11. 6.>")은 색인에서 제외
            if not re.fullmatch(r"제\s*\d+\s*조(?:의\s*\d+)?\s*삭제(?:\s*<[^>]+>)?\.?", text):
                if len(text) >= 18:
                    raw_blocks.append(
                        {
                            "law_name": law_name,
                            "source_file": pdf_path.name,
                            "article_title": current["title"],
                            "kind": current["kind"],
                            "page_start": current["page_start"],
                            "page_end": current["page_end"],
                            "text": text,
                        }
                    )
        current = None

    for pno, ln in page_lines:
        # 1) 별표 시작
        if BYEOLPYO_START_RE.match(ln):
            flush_current()
            in_byeolpyo = True
            in_addendum = False
            m_tag = re.search(r"\[별표[^\]]*\]", ln)
            title = m_tag.group(0) if m_tag else "[별표]"
            current = {
                "title": title,
                "kind": "byeolpyo",
                "page_start": pno,
                "page_end": pno,
                "lines": [ln],
            }
            continue

        # 2) 부칙 시작
        if ADDENDUM_START_RE.match(ln):
            flush_current()
            in_addendum = True
            in_byeolpyo = False
            title = re.sub(r"\s+", " ", ln).strip()[:60]
            current = {
                "title": title,
                "kind": "addendum",
                "page_start": pno,
                "page_end": pno,
                "lines": [ln],
            }
            continue

        # 3) 장(Chapter) 제목 (부칙·별표가 아닐 때만 추적)
        if not in_addendum and not in_byeolpyo and CHAPTER_LINE_RE.match(ln):
            current_chapter = ln
            continue

        # 4) 본문 조항 시작 (부칙 내부의 제1조(시행일) 등은 해당 부칙 블록 안에 유지!)
        m_art = ARTICLE_START_RE.match(ln)
        if m_art and not in_addendum and not in_byeolpyo:
            flush_current()
            art_title = re.sub(r"\s+", "", m_art.group(1))
            prefix_lines = [f"[{current_chapter}]"] if current_chapter else []
            prefix_lines.append(ln)
            current = {
                "title": art_title,
                "kind": "article",
                "page_start": pno,
                "page_end": pno,
                "lines": prefix_lines,
            }
            continue

        # 5) 현재 블록에 이어 붙이기
        if current is None:
            # 문서 첫머리(시행일·법령번호·소관부처) 메타 블록
            current = {
                "title": "법령 개요 및 시행정보",
                "kind": "article",
                "page_start": pno,
                "page_end": pno,
                "lines": [ln],
            }
        else:
            current["lines"].append(ln)
            current["page_end"] = pno

    flush_current()

    # 긴 조항·별표·부칙 분할 처리 (부칙이 지나치게 많은 경우 최근 4개 부칙 우선 유지)
    addenda = [b for b in raw_blocks if b["kind"] == "addendum"]
    keep_addenda = set(id(b) for b in addenda[-5:]) if len(addenda) > 5 else set(id(b) for b in addenda)

    final_chunks: List[Dict] = []
    for blk in raw_blocks:
        if blk["kind"] == "addendum" and id(blk) not in keep_addenda:
            continue
        header_prefix = f"[{blk['law_name']} {blk['article_title']}]"
        pieces = _split_long_text(blk["text"], header_prefix=header_prefix)
        for idx, piece in enumerate(pieces):
            title = blk["article_title"] if len(pieces) == 1 else f"{blk['article_title']} ({idx + 1}/{len(pieces)})"
            final_chunks.append(
                {
                    "law_name": blk["law_name"],
                    "source_file": blk["source_file"],
                    "article_title": title,
                    "kind": blk["kind"],
                    "page_start": blk["page_start"],
                    "page_end": blk["page_end"],
                    "text": piece,
                }
            )

    return law_name, final_chunks


def _normalize_vec(values: List[float]) -> List[float]:
    norm = math.sqrt(sum(v * v for v in values))
    if norm <= 1e-12:
        return [0.0] * len(values)
    return [round(v / norm, 5) for v in values]


def _dot(a: List[float], b: List[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _get_api_key() -> str:
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=True)
    return (os.getenv("GEMINI_API_KEY") or "").strip()


def build_law_index(laws_dir: Path, index_path: Path, cache_path: Optional[Path] = None) -> Dict:
    """
    `data/laws/` 폴더의 모든 PDF를 조항·별표·부칙으로 나누고,
    Gemini 임베딩(gemini-embedding-001, 512차원)을 계산해 `data/laws_index.json`으로 저장합니다.
    """
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY가 .env에 설정되어 있어야 임베딩 색인을 생성할 수 있습니다.")

    pdf_files = sorted(laws_dir.glob("*.pdf"))
    all_chunks: List[Dict] = []
    file_summary: List[Dict] = []

    for pdf in pdf_files:
        law_name, chunks = parse_law_pdf_to_chunks(pdf)
        all_chunks.extend(chunks)
        file_summary.append(
            {
                "file": pdf.name,
                "law_name": law_name,
                "chunks": len(chunks),
                "size": pdf.stat().st_size,
            }
        )

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=30000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    # 무료 티어 분당 토큰 한도(30,000 tokens/min)를 넘지 않도록 배치 분할 + 자동 대기 재시도
    batch_size = 20
    texts_to_embed = [
        f"법령명: {c['law_name']}\n조항: {c['article_title']}\n내용:\n{c['text'][:1300]}"
        for c in all_chunks
    ]

    embeddings: List[List[float]] = []
    total_batches = (len(texts_to_embed) + batch_size - 1) // batch_size
    for b_idx, start in enumerate(range(0, len(texts_to_embed), batch_size), start=1):
        batch = texts_to_embed[start : start + batch_size]
        for attempt in range(5):
            try:
                res = client.models.embed_content(
                    model=EMBEDDING_MODEL,
                    contents=batch,
                    config=types.EmbedContentConfig(
                        task_type="RETRIEVAL_DOCUMENT",
                        output_dimensionality=EMBEDDING_DIM,
                    ),
                )
                for emb in res.embeddings:
                    embeddings.append(_normalize_vec(list(emb.values)))
                print(f"   진행 중... ({b_idx}/{total_batches} 배치 완료, 누적 {len(embeddings)}/{len(texts_to_embed)}개)", flush=True)
                break
            except Exception as exc:
                msg = str(exc)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    m_wait = re.search(r"retry in (\d+(?:\.\d+)?)s", msg, re.IGNORECASE)
                    wait_sec = int(float(m_wait.group(1))) + 3 if m_wait else 35
                    print(f"   ⏳ 무료 한도 조절을 위해 {wait_sec}초 대기 후 이어서 진행합니다...", flush=True)
                    time.sleep(wait_sec)
                else:
                    raise
        else:
            raise RuntimeError("임베딩 생성 재시도 횟수를 초과했습니다.")

        # 연속 호출 시 분당 한도를 부드럽게 넘기지 않도록 소폭 간격 유지
        if b_idx < total_batches:
            time.sleep(4)

    indexed_rows: List[Dict] = []
    for idx, (chunk, vec) in enumerate(zip(all_chunks, embeddings)):
        indexed_rows.append(
            {
                "id": idx,
                **chunk,
                "embedding": vec,
            }
        )

    payload = {
        "version": 1,
        "embedding_model": EMBEDDING_MODEL,
        "embedding_dim": EMBEDDING_DIM,
        "files": file_summary,
        "total_chunks": len(indexed_rows),
        "chunks": indexed_rows,
    }
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    # 원문 뷰어용 laws_cache.json도 함께 갱신
    if cache_path is not None:
        from regulations import load_law_sections

        if cache_path.exists():
            cache_path.unlink()
        load_law_sections(laws_dir, cache_path)

    return payload


_INDEX_MEMORY_CACHE: Optional[Dict] = None


def clear_law_index_cache() -> None:
    """법령 PDF가 새로 업로드·재색인되었을 때 메모리 색인 캐시를 비웁니다."""
    global _INDEX_MEMORY_CACHE
    _INDEX_MEMORY_CACHE = None


def load_law_index(index_path: Path) -> Optional[Dict]:
    """미리 만들어 둔 임베딩 색인 파일(`data/laws_index.json`)을 메모리로 불러옵니다."""
    global _INDEX_MEMORY_CACHE
    if _INDEX_MEMORY_CACHE is not None:
        return _INDEX_MEMORY_CACHE
    if not index_path.exists():
        return None
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("chunks"):
            _INDEX_MEMORY_CACHE = data
            return _INDEX_MEMORY_CACHE
    except Exception:
        return None
    return None


def _keyword_score(query: str, chunk: Dict) -> float:
    """정확한 조항 번호(예: 제29조), 별표, 핵심 한글 키워드 일치 보너스 점수"""
    q = query.strip()
    if not q:
        return 0.0

    title = chunk.get("article_title", "")
    law = chunk.get("law_name", "")
    body = chunk.get("text", "")
    score = 0.0

    # 1) 정확한 조항 번호 매칭 (예: 제6조, 제29조의2)
    q_articles = [re.sub(r"\s+", "", m) for m in re.findall(r"제\s*\d+\s*조(?:의\s*\d+)?", q)]
    for art in q_articles:
        if art in re.sub(r"\s+", "", title):
            score += 0.45
        elif art in re.sub(r"\s+", "", body):
            score += 0.15

    # 2) 법령명 직접 언급 보너스
    for tok in ["고등교육법", "시행령", "등록금", "교원자격", "무시험검정", "부칙", "별표"]:
        if tok in q and (tok in law or tok in title):
            score += 0.14

    # 3) 일반 한글 2글자 이상 키워드 일치
    stopwords = {"대학원", "관련", "기준", "여부", "안내", "어떻게", "무엇", "알려줘", "설명", "경우", "규정", "법령"}
    tokens = [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", q) if t not in stopwords]
    if tokens:
        hits = 0
        for tok in set(tokens):
            if tok in title:
                hits += 2
            elif tok in body:
                hits += 1
        score += min(0.32, hits * 0.045)

    return score


def _embed_query(client: genai.Client, question: str) -> Optional[List[float]]:
    try:
        res = client.models.embed_content(
            model=EMBEDDING_MODEL,
            contents=question,
            config=types.EmbedContentConfig(
                task_type="RETRIEVAL_QUERY",
                output_dimensionality=EMBEDDING_DIM,
            ),
        )
        if res.embeddings:
            return _normalize_vec(list(res.embeddings[0].values))
    except Exception:
        return None
    return None


def _rerank_candidates(
    client: genai.Client,
    question: str,
    candidates: List[Dict],
    top_k: int = 7,
) -> Tuple[List[Dict], bool]:
    """
    2단계 리랭크(Rerank):
    1차 임베딩 후보 20개 조항을 질문과 대조해 가장 직접적인 정답 조항 top_k개만 정밀 선별합니다.
    """
    if len(candidates) <= top_k:
        return candidates, False

    lines: List[str] = []
    for idx, ch in enumerate(candidates):
        preview = re.sub(r"\s+", " ", ch["text"]).strip()[:270]
        p_label = f"p.{ch['page_start']}" if ch["page_start"] == ch["page_end"] else f"p.{ch['page_start']}-{ch['page_end']}"
        lines.append(f"[{idx}] {ch['law_name']} | {ch['article_title']} ({p_label}): {preview}")

    prompt = (
        f"질문: {question}\n\n"
        f"아래는 1차 임베딩 검색으로 뽑힌 법령 조항 후보 {len(candidates)}개입니다.\n"
        f"질문에 정확하게 답하기 위해 반드시 읽어야 할 가장 관련 높은 조항 번호를 "
        f"중요도 순서대로 최대 {top_k}개 골라 JSON으로 반환하세요.\n"
        f"(본문 조항이 '[별표]'를 인용하면 해당 별표도 함께 고르고, 시행일/경과조치가 중요하면 부칙도 포함하세요.)\n\n"
        + "\n".join(lines)
        + '\n\n출력 형식(순수 JSON): {"selected_ids": [0, 3, 1]}'
    )

    for model_name in RERANK_MODELS:
        try:
            res = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                ),
            )
            raw = (res.text or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
            parsed = json.loads(raw)
            ids = parsed.get("selected_ids", [])
            chosen: List[Dict] = []
            seen = set()
            for i in ids:
                if isinstance(i, int) and 0 <= i < len(candidates) and i not in seen:
                    seen.add(i)
                    chosen.append(candidates[i])
                    if len(chosen) >= top_k:
                        break
            if chosen:
                return chosen, True
        except Exception:
            continue

    return candidates[:top_k], False


def retrieve_law_context(
    question: str,
    index_path: Path,
    recall_k: int = 20,
    rerank_k: int = 7,
) -> Tuple[str, List[Dict], Dict]:
    """
    임베딩(1차 20건 추출) + 리랭크(2차 7건 정밀 선별) 파이프라인으로
    질문에 가장 적합한 법령 조항 원문 컨텍스트를 구성합니다.
    """
    index_data = load_law_index(index_path)
    if not index_data or not index_data.get("chunks"):
        return "", [], {"used_rag": False}

    chunks: List[Dict] = index_data["chunks"]
    api_key = _get_api_key()
    client: Optional[genai.Client] = None
    if api_key:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=10000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    # 1단계: 임베딩 유사도 + 키워드 보너스 결합 (Hybrid Recall)
    q_vec = _embed_query(client, question) if client else None
    used_embedding = q_vec is not None

    scored: List[Tuple[float, Dict]] = []
    for ch in chunks:
        dense_score = _dot(q_vec, ch["embedding"]) if q_vec is not None else 0.0
        kw_score = _keyword_score(question, ch)
        total_score = dense_score + kw_score
        scored.append((total_score, ch))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    candidates = [ch for _, ch in scored[:recall_k]]

    # 2단계: AI 리랭크로 핵심 조항 정밀 선별
    selected, used_rerank = (
        _rerank_candidates(client, question, candidates, top_k=rerank_k)
        if client is not None
        else (candidates[:rerank_k], False)
    )

    # 보너스 안전장치: 선택된 조항이 '별표'를 언급하면 같은 법령의 [별표] 조항 자동 동봉!
    selected_ids = {c["id"] for c in selected}
    for ch in list(selected):
        if ch["kind"] == "article" and "별표" in ch["text"]:
            for other in chunks:
                if (
                    other["law_name"] == ch["law_name"]
                    and other["kind"] == "byeolpyo"
                    and other["id"] not in selected_ids
                ):
                    # 예: "별표 1" 언급 시 [별표 1] 우선 매칭, 일반 "별표"면 해당 법령의 첫 별표 포함
                    if "[별표]" in other["article_title"] or any(
                        m in other["article_title"] for m in re.findall(r"별표\s*\d+", ch["text"])
                    ):
                        selected.append(other)
                        selected_ids.add(other["id"])
                        if len(selected) >= rerank_k + 2:
                            break

    # Gemini에 전달할 깔끔한 원문 컨텍스트 조합
    parts: List[str] = []
    for rank, ch in enumerate(selected, start=1):
        p_label = f"p.{ch['page_start']}" if ch["page_start"] == ch["page_end"] else f"p.{ch['page_start']}-{ch['page_end']}"
        parts.append(
            f"[선별 법령 조항 #{rank} | 출처: {ch['source_file']} / {ch['law_name']} / {ch['article_title']} / {p_label}]\n"
            f"{ch['text']}"
        )

    context_text = (
        "====================\n"
        f"[임베딩·리랭크 선별 상위 법령 조항 (총 {len(chunks)}개 조항 중 핵심 {len(selected)}건 추출)]\n"
        "====================\n"
        + "\n\n".join(parts)
    )

    rag_meta = {
        "used_rag": True,
        "used_embedding": used_embedding,
        "used_rerank": used_rerank,
        "total_chunks": len(chunks),
        "recall_count": len(candidates),
        "selected_count": len(selected),
        "selected_titles": [f"{c['law_name']} {c['article_title']}" for c in selected],
    }
    return context_text, selected, rag_meta


if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    laws_dir = base / "data" / "laws"
    index_path = base / "data" / "laws_index.json"
    cache_path = base / "data" / "laws_cache.json"

    print("📚 data/laws/ PDF 조항 분할 및 Gemini 임베딩 색인 생성을 시작합니다...")
    result = build_law_index(laws_dir, index_path, cache_path)
    print(f"✅ 완료! 총 {result['total_chunks']}개 조항·별표·부칙 색인 생성됨 -> {index_path.name}")
    for f in result["files"]:
        print(f"   - {f['law_name']}: {f['chunks']}개 조항 ({f['file']})")
    size_kb = index_path.stat().st_size / 1024
    print(f"📦 색인 파일 크기: {size_kb:.1f} KB")
