"""
Gemini AI에게 학사 규정 질문을 보내고 3단 구조로 답변을 받아오는 모듈입니다.
비유하자면, 방대한 규정집을 빠르게 읽고 전화 응대용 요약 메모를
딱 맞게 정리해 주는 '규정 전문 비서' 역할을 합니다.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv
from google import genai
from google.genai import types

# 우선 사용할 최신 Gemini 모델 목록 (가장 빠르고 안정적인 모델 우선, 혼잡 시 즉시 전환)
PREFERRED_MODELS: List[str] = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
]

PLACEHOLDER_KEYS = {
    "",
    "여기에_발급받은_API_키를_입력하세요",
    "여기에_제미나이_API_키를_입력하세요",
    "YOUR_API_KEY",
    "your_api_key_here",
}


@dataclass
class CitationItem:
    """근거 조항 1건의 정보"""

    document: str  # 예: 공학대학원 학칙시행세칙
    article: str  # 예: 제24조(논문대체 학점이수)
    page: str  # 예: p.53
    excerpt: str  # 원문 발췌


@dataclass
class ComparisonRow:
    """학칙 vs 상위 법령 비교 표 1행"""

    topic: str  # 비교 항목
    suwon_rule: str  # 수원대 학칙·시행세칙 기준
    higher_law: str  # 상위 법령 기준
    status: str  # 일치 | 학칙 자율 위임 | 보완·검토 필요
    note: str  # 차이점 / 개정 검토 포인트


@dataclass
class QAResponse:
    """전화 응대용 3단 구조 답변 결과"""

    ok: bool
    one_line_conclusion: str = ""
    details: List[str] = field(default_factory=list)
    required_documents: List[str] = field(default_factory=list)
    addendum_caution: str = ""
    comparison_note: str = ""
    comparison_rows: List[ComparisonRow] = field(default_factory=list)
    citations: List[CitationItem] = field(default_factory=list)
    memo_summary: str = ""
    used_model: str = ""
    error_message: str = ""


def get_api_key_status() -> bool:
    """
    .env 파일에서 GEMINI_API_KEY가 정상적으로 설정되어 있는지만 확인합니다.
    보안을 위해 실제 키 값은 절대 반환하거나 화면에 출력하지 않습니다.
    """
    load_dotenv(override=True)
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    return bool(key) and key not in PLACEHOLDER_KEYS


def _friendly_error_message(exc: Exception) -> str:
    """어려운 영어 오류 메시지를 행정 직원이 이해하기 쉬운 안내 문구로 바꿉니다."""
    raw = str(exc).lower()

    if any(k in raw for k in ["api_key_invalid", "api key not valid", "invalid api key", "permission_denied", "401", "403"]):
        return (
            "잠시 연결이 원활하지 않아요. `.env` 파일에 입력한 Gemini API 키가 올바른지 "
            "(앞뒤 공백이나 따옴표가 들어가지 않았는지) 다시 한 번 확인해 주세요."
        )
    if any(k in raw for k in ["resource_exhausted", "quota", "429", "rate limit"]):
        return (
            "잠시 요청이 몰려 AI 응답 한도에 도달했어요. "
            "1분 정도 뒤에 다시 [답변 검색] 버튼을 눌러 주세요."
        )
    if any(k in raw for k in ["connection", "timeout", "deadline", "dns", "getaddrinfo", "network", "ssl"]):
        return (
            "잠시 인터넷 연결이 원활하지 않아요. "
            "네트워크 연결 상태를 확인하신 뒤 다시 시도해 주세요."
        )
    if any(k in raw for k in ["503", "unavailable", "overloaded", "high demand", "500"]):
        return (
            "잠시 AI 서버에 사용자가 몰려 응답이 지연되고 있어요. "
            "몇 초 뒤에 다시 [답변 검색] 버튼을 눌러 주세요."
        )
    if any(k in raw for k in ["not found", "404", "no longer available"]):
        return (
            "현재 설정된 AI 모델 버전을 찾을 수 없어요. "
            "잠시 후 다시 시도하시거나 관리자에게 모델 버전 업데이트를 요청해 주세요."
        )
    return (
        "잠시 연결이 원활하지 않아요. `.env` 파일(또는 Vercel 환경변수)의 API 키나 "
        "인터넷 연결을 확인해 주세요. (문제가 계속되면 잠시 후 다시 시도해 주세요.)"
    )


def _extract_json_payload(text: str) -> dict:
    """AI 응답 텍스트에서 JSON 객체만 안전하게 꺼냅니다."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise


def ask_regulation_qa(
    question: str,
    selected_school: str,
    admission_year: str,
    regulation_context: str,
    scope: str = "academic",
    admission_track: str = "전체 (내국인+외국인)",
) -> QAResponse:
    """
    학사 규정 또는 입학 모집요강 본문과 사용자 질문을 바탕으로
    Gemini에게 3단 구조 답변을 요청합니다.
    """
    load_dotenv(override=True)
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()

    if not api_key or api_key in PLACEHOLDER_KEYS:
        return QAResponse(
            ok=False,
            error_message=(
                "잠시 연결이 원활하지 않아요. `.env` 파일(또는 Vercel의 Environment Variables)에 "
                "GEMINI_API_KEY가 올바르게 입력되어 있는지 확인해 주세요."
            ),
        )

    if not regulation_context.strip():
        if scope == "law":
            return QAResponse(
                ok=False,
                error_message=(
                    "아직 `data/laws/` 폴더에 고등교육법(또는 시행령) 파일이 등록되지 않았어요. "
                    "법제처(law.go.kr)에서 내려받은 PDF 파일을 `data/laws/` 폴더에 넣어 주시면 바로 검색할 수 있습니다!"
                ),
            )
        return QAResponse(
            ok=False,
            error_message=(
                "선택하신 분야의 참고 문서를 찾지 못했어요. "
                "`data/regulations/`, `data/admissions/`, `data/laws/` 폴더에 파일이 들어 있는지 확인해 주세요."
            ),
        )

    if scope == "compare":
        system_instruction = """
당신은 수원대학교 대학원 교학팀 행정 직원의 학칙 검토·개정·감사 대비를 돕는 '학칙 vs 상위 법령 비교 분석 전문 AI'입니다.
반드시 아래 규칙을 철저히 지키세요.

[핵심 원칙]
1. 제공된 [수원대학교 학칙·시행세칙 원문]과 [상위 국가법령 원문(고등교육법·시행령·대학 등록금에 관한 규칙·교원자격검정령)]에 있는 내용만 근거로 비교하세요. 원문에 없는 조항이나 숫자를 절대 지어내지 마세요.
2. 수원대학교 기준은 **1순위 해당 대학원 학칙시행세칙 → 2순위 대학원 학칙** 순으로 확인하고, 상위 법령과 항목별로 나란히 대조하세요.
3. 각 비교 항목(`comparison_rows`)의 `status`는 반드시 아래 3가지 중 하나로 정확히 판정하세요:
   - `"일치"`: 수원대 학칙·시행세칙 기준이 상위 법령 범위와 잘 부합하는 경우
   - `"학칙 자율 위임"`: 상위 법령이 "학칙으로 정한다"고 위임해 대학이 자체 기준을 둔 경우
   - `"보완·검토 필요"`: 법령 개정 내용 미반영, 명문화 부족, 또는 상충 소지가 있어 확인·개정 검토가 필요한 경우
4. 원문에 해당 내용이 없으면 `"원문에 별도 명시 없음"`으로 정직하게 적으세요.
5. `citations`에는 **수원대 학칙/시행세칙 조항**과 **상위 법령 조항**을 모두 포함해 근거를 교차 검증할 수 있게 해 주세요.
6. 행정 직원이 한눈에 파악할 수 있도록 간결하고 명쾌한 한국어로 작성하세요.

[출력 형식]
반드시 아래 키를 가진 순수 JSON 객체 하나만 반환하세요.
{
  "one_line_conclusion": "수원대 학칙·시행세칙과 상위 법령을 비교한 핵심 결론 1~2문장",
  "comparison_rows": [
    {
      "topic": "비교 항목명 (예: 석사과정 수업연한)",
      "suwon_rule": "수원대 기준 요약 + 조항 (예: 2년 이상, 제6조)",
      "higher_law": "상위 법령 기준 요약 + 조항 (예: 2년 이상, 고등교육법 제31조)",
      "status": "일치 | 학칙 자율 위임 | 보완·검토 필요",
      "note": "차이점 또는 학칙 개정·실무 검토 포인트 1줄"
    }
  ],
  "details": [
    "비교 분석 핵심 포인트 1",
    "비교 분석 핵심 포인트 2"
  ],
  "required_documents": [
    "실무 확인 또는 학칙 개정 시 체크할 사항 1"
  ],
  "addendum_caution": "부칙(시행일·경과조치) 및 법령 개정일 기준 주의사항",
  "comparison_note": "학칙 개정·감사 대비 종합 의견 1~2문장",
  "citations": [
    {
      "document": "문서명 (예: 일반대학원 학칙시행세칙 또는 고등교육법 시행령)",
      "article": "조항 번호 및 제목 (예: 제24조(논문대체) 또는 [별표])",
      "page": "출처 쪽번호 (예: p.12)",
      "excerpt": "원문 핵심 발췌"
    }
  ],
  "memo_summary": "상담·업무 메모용 1~2줄 요약"
}
""".strip()
        user_prompt = f"""
[학칙 vs 상위 법령 비교 조건]
- 비교 대상 대학원: {selected_school}
- 입학년도(부칙 확인용): {admission_year}
- 비교 질문: {question}

[수원대학교 규정 및 상위 법령 원문]
{regulation_context}
""".strip()
    elif scope == "law":
        system_instruction = """
당신은 수원대학교 대학원 교학팀 행정 직원의 법령 확인을 돕는 '고등교육법·시행령·대학 등록금에 관한 규칙·교원자격검정령 등 상위 법령 전문 보조 AI'입니다.
반드시 아래 규칙을 철저히 지키세요.

[핵심 원칙]
1. 제공된 [상위 법령 원문]에 있는 내용만 근거로 답변하세요. 원문에 없는 법령 조항이나 숫자를 지어내지 마세요.
2. 원문에 없는 내용은 "제공된 법령 원문에 별도 명시 없음 (학칙 또는 관련 하위 법령 확인 필요)"으로 정직하게 안내하세요.
3. 대학원 학사 운영(대학원 설치·과정, 수업연한, 입학자격, 학위수여, 정원, 등록금 반환 기준[별표], 교육대학원 교원자격 무시험검정 기준[별표 1], 학칙 위임 사항 등) 관점에서 핵심 기준을 알기 쉽게 정리하세요.
4. 본문 조항이 `[별표]`를 인용하는 경우(예: 등록금 반환 비율·일수표, 무시험검정 이수학점 기준표), `[별표]`의 구체적 수치·기준을 빠짐없이 답변에 포함하세요.
5. 법령에 "대통령령으로 정한다" 또는 "학칙으로 정한다"처럼 위임 규정이 있으면 꼭 짚어 주세요.
6. 부칙(시행일·경과조치·적용례)에 주의할 사항이 있으면 `addendum_caution`에 명확히 안내하세요.
7. 전화·업무 응대 중 빠르게 파악할 수 있도록 쉬운 한국어와 간결한 문장으로 작성하세요.

[출력 형식]
반드시 아래 키를 가진 순수 JSON 객체 하나만 반환하세요.
{
  "one_line_conclusion": "법령 기준을 1~2문장으로 명쾌하게 요약한 한 줄 결론",
  "details": [
    "법령상 세부 기준 1 (조항 내용·별표 수치·요건 포함)",
    "법령상 세부 기준 2"
  ],
  "required_documents": [
    "법령상 절차·학칙 위임 사항 또는 확인 포인트 1"
  ],
  "addendum_caution": "부칙(시행일·경과조치) 및 학칙·시행령 위임 관련 주의사항",
  "comparison_note": "법률·시행령·개별규칙 간 핵심 보충 사항 (없으면 빈 문자열 \"\")",
  "citations": [
    {
      "document": "법령명 (예: 고등교육법, 고등교육법 시행령, 대학 등록금에 관한 규칙, 교원자격검정령)",
      "article": "조항 번호 및 제목 (예: 제6조(등록금의 반환), [별표])",
      "page": "출처 쪽번호 (예: p.3)",
      "excerpt": "원문에서 그대로 발췌한 핵심 조항 문구"
    }
  ],
  "memo_summary": "상담 메모란에 바로 붙여넣을 1~2줄 요약"
}
""".strip()
        user_prompt = f"""
[법령 검색 조건]
- 검색 대상: 고등교육법·시행령·대학 등록금에 관한 규칙·교원자격검정령
- 질문 내용: {question}

[상위 법령 원문]
{regulation_context}
""".strip()
    elif scope == "admission":
        system_instruction = """
당신은 수원대학교 대학원 교학팀 행정 직원의 입학 민원 응대를 돕는 '대학원 입학 요강 전문 보조 AI'입니다.
반드시 아래 규칙을 철저히 지키세요.

[핵심 원칙]
1. 제공된 [입학 모집요강 원문]에 있는 내용만 근거로 답변하세요. 원문에 없는 일정·전형료·학과·서류를 절대 지어내지 마세요.
2. 원문에 없는 사항은 "모집요강 원문에 별도 명시 없음 (대학원 교학팀 또는 해당 학과 확인 필요)"으로 정직하게 안내하세요.
3. 선택한 대학원 구분(일반대학원 / 각 특수대학원 / 전체 비교)과 전형 구분(내국인 신·편입생 / 외국인 전형 / 전체)을 정확히 구분하세요.
   - 특히 전형일(예: 공학대학원 소방재난안전·드론공학 토요일 면접 등), 지원자격(외국인 어학요건 등), 전형료, 제출서류 차이를 놓치지 마세요.
4. **외국인 모집요강의 트랙 표기 규칙(절대 마크다운 기호로 오해 금지!):**
   - 외국인 모집요강에 모집(`o`)으로 올라온 모든 학과·대학원은 **기본적으로 한국어트랙을 모두 모집**합니다.
   - 학과/전공 앞의 `*` (별표 1개, `[한국어·영어트랙]`)는 **영어트랙 추가 모집**을 뜻합니다.
   - 학과/전공 앞의 `**` (별표 2개, `[한국어·중국어트랙]`)는 **중국어트랙 추가 모집**을 뜻합니다.
   - 학과/전공 앞의 `*,**` (`[한국어·영어·중국어트랙]`, 예: 컴퓨터학과)는 **한국어·영어·중국어트랙 모두 모집**을 뜻합니다.
   - 답변할 때 `*`나 `**`를 마크다운 굵게/목록 기호로 혼동하지 말고, 반드시 **"한국어트랙 / 영어트랙 / 중국어트랙"**으로 한글로 명확히 안내하세요.
5. 날짜·시간·전형료·우편 주소·제출 방법·학과 연락처 등 숫자와 고유 정보는 모집요강 원문 그대로 정확히 적으세요.
6. `addendum_caution` 항목에는 모집요강에 나온 [유의사항], 마감 기준(등기우편 소인 기준 등), 내국인·외국인 전형 간 차이 등 꼭 짚어야 할 주의사항을 적으세요.
7. 전화 응대 중 3초 안에 읽고 말할 수 있도록 쉬운 한국어와 간결한 문장으로 작성하세요.

[출력 형식]
반드시 아래 키를 가진 순수 JSON 객체 하나만 반환하세요.
{
  "one_line_conclusion": "전화 응대 시 바로 말할 수 있는 1~2문장의 명쾌한 한 줄 결론",
  "details": [
    "세부 요건·일정·전형료·모집학과 등 구체적 기준 1",
    "세부 요건 2"
  ],
  "required_documents": [
    "제출서류 또는 원서접수·제출 절차 1"
  ],
  "addendum_caution": "입학 유의사항, 제출 기한·우편 소인 기준, 대학원/전형별 주의사항",
  "comparison_note": "대학원별 또는 내국인/외국인 전형 비교 핵심 포인트 (해당 없으면 빈 문자열 \"\")",
  "citations": [
    {
      "document": "문서명 (예: 2027학년도 전기대학원 신(편)입생 모집요강)",
      "article": "해당 항목명 (예: 전형일정, 제출서류, 지원자격, 장학제도)",
      "page": "출처 쪽번호 (예: p.3)",
      "excerpt": "원문에서 그대로 발췌한 핵심 내용"
    }
  ],
  "memo_summary": "상담 메모란에 바로 붙여넣을 1~2줄 요약 (핵심 결론 + 안내 포인트)"
}
""".strip()
        user_prompt = f"""
[입학 상담 조건]
- 선택 대학원: {selected_school}
- 전형 구분: {admission_track}
- 민원 질문: {question}

[입학 모집요강 원문]
{regulation_context}
""".strip()
    else:
        extra_all_rule = (
            "\n8. [고등교육법(상위 법령)], [학사 규정(학칙시행세칙·학칙)], [입학 모집요강]이 함께 제공된 경우, 상위 법령 기준과 교내 학칙시행세칙(1순위), 입학 모집요강을 서로 혼동하지 말고 출처를 명확히 구분해 비교·안내하세요.\n"
            "9. 외국인 모집요강에 표시된 모집학과(`o`)는 기본적으로 모두 한국어트랙을 모집하며, 학과 앞 `*`는 영어트랙, `**`는 중국어트랙, `*,**`는 한국어·영어·중국어트랙 모두 모집을 의미합니다(마크다운 기호로 오해 금지)."
            if scope == "all"
            else ""
        )
        system_instruction = f"""
당신은 수원대학교 대학원 교학팀 행정 직원의 민원 응대를 돕는 '학사·입학 규정 전문 보조 AI'입니다.
반드시 아래 규칙을 철저히 지키세요.

[핵심 원칙]
1. 제공된 [규정 원문]에 있는 내용만 근거로 답변하세요. 원문에 없는 규정을 지어내거나 추측하지 마세요.
2. **규정 적용 우선순위(매우 중요):**
   - **1순위(최우선): 해당 대학원의 `학칙시행세칙`(및 관련 세부 부속 규정)** — 이수학점, 논문·학점대체, 시험·면제, 장학, 절차, 기한, 부칙 경과조치 등 모든 세부 기준은 반드시 `학칙시행세칙`을 최우선으로 따르고 근거 조항도 `학칙시행세칙`을 먼저 제시하세요.
   - **2순위(보조 참고): `대학원 학칙`** — 학칙은 상위 기본 원칙으로만 참고하세요. 학칙에 포괄적으로 적혀 있거나 "세부사항은 시행세칙으로 정한다"고 되어 있을 때는 학칙만으로 끝내지 말고 반드시 `학칙시행세칙`의 구체적 기준을 우선 안내하세요. 시행세칙에 없는 공통 원칙(예: 전과 제한 등 학칙에만 명시된 내용)일 때만 `대학원 학칙`을 보충 근거로 함께 제시하세요.
3. 원문에 명확히 나와 있지 않은 세부 사항(예: 양식 파일 위치, 부서별 내부 접수 마감일 등)은 "규정 원문에 별도 명시 없음 (소속 대학원/학과 사무실 확인 필요)"으로 정직하게 안내하세요.
4. 선택한 대학원 구분을 엄격히 구분하세요.
   - 특정 대학원(예: 일반대학원, 공학대학원, 교육대학원 등)이 선택된 경우, 반드시 해당 대학원 학칙시행세칙을 1순위로 답하고 다른 대학원 시행세칙과 혼동하지 마세요.
   - '전체 비교'가 선택된 경우, 일반대학원과 특수대학원의 각 `학칙시행세칙` 차이를 중심으로 명확히 비교 정리하세요.
5. 입학년도가 지정된 경우, 해당 대학원 시행세칙의 [부칙(경과조치, 적용례, 시행일)]을 최우선으로 확인하여 해당 입학년도 학생에게 개정 전/후 규정 중 어느 기준이 적용되는지 주의사항에 명시하세요. 입학년도가 '미지정'인 경우에도 부칙에 입학년도별 적용 차이가 있으면 꼭 짚어 주세요.
6. 전화 응대 중 3초 안에 읽고 답할 수 있도록, 쉬운 한국어와 간결한 문장으로 작성하세요.
7. 근거 조항의 원문 발췌(excerpt)는 제공된 [규정 원문]에서 핵심 문장을 최대한 그대로 옮겨 적되, `학칙시행세칙` 조항을 가장 먼저 배치하세요.{extra_all_rule}

[출력 형식]
반드시 아래 키를 가진 순수 JSON 객체 하나만 반환하세요.
{{
  "one_line_conclusion": "전화 응대 시 바로 말할 수 있는 1~2문장의 명쾌한 한 줄 결론",
  "details": [
    "세부 요건 1 (숫자·학점·성적·기한 등 구체적 기준 포함)",
    "세부 요건 2"
  ],
  "required_documents": [
    "구비서류 또는 신청 절차 1 (원문에 명시된 경우 구체적으로, 없으면 확인 필요 안내)"
  ],
  "addendum_caution": "부칙(경과조치·시행일·입학년도별 적용 차이) 및 대학원별 차이 주의사항. 특별한 경과조치가 없으면 '해당 조항과 관련하여 별도의 부칙 경과조치 주의사항은 확인되지 않으나, 최신 개정일 기준 적용 여부를 함께 확인하세요.'처럼 안내.",
  "comparison_note": "'전체 비교'일 때 일반대학원 vs 특수대학원 차이 요약 (단일 대학원 선택 시 빈 문자열 \"\")",
  "citations": [
    {{
      "document": "문서명 (예: 공학대학원 학칙시행세칙)",
      "article": "조항 번호 및 제목 (예: 제24조(논문대체))",
      "page": "출처 쪽번호 (예: p.53)",
      "excerpt": "원문에서 그대로 발췌한 핵심 조항 문구"
    }}
  ],
  "memo_summary": "상담 메모란에 바로 붙여넣을 1~2줄 요약 (핵심 결론 + 안내 포인트)"
}}
""".strip()
        user_prompt = f"""
[상담 조건]
- 선택 대학원: {selected_school}
- 학생 입학년도: {admission_year}
- 민원 질문: {question}

[규정 원문]
{regulation_context}
""".strip()

    # Vercel 등 웹 서버에서 응답이 오래 지연되지 않도록 요청당 20초 제한 및 빠른 모델 전환 설정
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=20000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    last_error: Exception | None = None

    candidate_models = list(PREFERRED_MODELS)
    discovered_extra = False

    idx = 0
    while idx < len(candidate_models):
        model_name = candidate_models[idx]
        idx += 1
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.1,
                    response_mime_type="application/json",
                ),
            )
            raw_text = (response.text or "").strip()
            if not raw_text:
                raise ValueError("Empty response from Gemini")

            data = _extract_json_payload(raw_text)

            citations: List[CitationItem] = []
            for c in data.get("citations", []):
                if isinstance(c, dict):
                    citations.append(
                        CitationItem(
                            document=str(c.get("document", "")).strip(),
                            article=str(c.get("article", "")).strip(),
                            page=str(c.get("page", "")).strip(),
                            excerpt=str(c.get("excerpt", "")).strip(),
                        )
                    )

            comparison_rows: List[ComparisonRow] = []
            for row in data.get("comparison_rows", []):
                if isinstance(row, dict):
                    comparison_rows.append(
                        ComparisonRow(
                            topic=str(row.get("topic", "")).strip(),
                            suwon_rule=str(row.get("suwon_rule", "")).strip(),
                            higher_law=str(row.get("higher_law", "")).strip(),
                            status=str(row.get("status", "")).strip() or "학칙 자율 위임",
                            note=str(row.get("note", "")).strip(),
                        )
                    )

            details = [str(x).strip() for x in data.get("details", []) if str(x).strip()]
            req_docs = [str(x).strip() for x in data.get("required_documents", []) if str(x).strip()]

            return QAResponse(
                ok=True,
                one_line_conclusion=str(data.get("one_line_conclusion", "")).strip(),
                details=details,
                required_documents=req_docs,
                addendum_caution=str(data.get("addendum_caution", "")).strip(),
                comparison_note=str(data.get("comparison_note", "")).strip(),
                comparison_rows=comparison_rows,
                citations=citations,
                memo_summary=str(data.get("memo_summary", "")).strip(),
                used_model=model_name,
            )
        except Exception as exc:
            last_error = exc
            err_lower = str(exc).lower()
            # 모델 미지원(404) 또는 일시적 혼잡(503/500/overloaded) 시 다음 예비 모델로 자동 전환
            is_retryable_model_err = any(
                k in err_lower
                for k in [
                    "not found",
                    "404",
                    "unsupported",
                    "503",
                    "unavailable",
                    "overloaded",
                    "high demand",
                    "500",
                ]
            )
            if is_retryable_model_err:
                # 미리 적은 모델이 모두 실패하면 사용 가능한 최신 Flash 모델을 자동 탐색
                if idx >= len(candidate_models) and not discovered_extra:
                    discovered_extra = True
                    try:
                        for m in reversed(list(client.models.list())):
                            name = (getattr(m, "name", "") or "").replace("models/", "")
                            lower_name = name.lower()
                            if (
                                "flash" in lower_name
                                and "image" not in lower_name
                                and "omni" not in lower_name
                                and name not in candidate_models
                            ):
                                candidate_models.append(name)
                                break
                    except Exception:
                        pass
                continue
            return QAResponse(ok=False, error_message=_friendly_error_message(exc))

    return QAResponse(
        ok=False,
        error_message=_friendly_error_message(last_error or RuntimeError("Unknown error")),
    )


def generate_english_email_notice(
    *,
    scope: str,
    school: str,
    admission_year: str = "",
    admission_track: str = "",
    question: str,
    one_line_conclusion: str,
    details: List[str],
    required_documents: List[str],
    addendum_caution: str = "",
    citations: List[str] | None = None,
) -> dict:
    """
    이미 검색된 한국어 규정·입시 답변을 외국인 유학생·지원자에게 바로 발송할 수 있는
    정중하고 정확한 영문 공식 이메일 초안으로 변환합니다.
    """
    if not get_api_key_status():
        return {
            "ok": False,
            "error_message": "API 키가 설정되지 않아 영문 이메일을 생성할 수 없습니다. .env 파일을 확인해 주세요.",
        }

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=20000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    is_admission = scope == "admission"
    greeting = "Dear Applicant," if is_admission else "Dear Student,"
    scope_en = {
        "admission": "Graduate Admissions",
        "academic": "Graduate Academic Regulations",
        "law": "Higher Education Regulations",
        "compare": "University & Statutory Regulations Comparison",
        "all": "Graduate School Information",
    }.get(scope, "Graduate School Information")

    payload = {
        "category": scope_en,
        "graduate_school": school,
        "admission_year": admission_year,
        "admission_track": admission_track,
        "inquiry": question,
        "one_line_conclusion": one_line_conclusion,
        "details": details[:6],
        "required_documents": required_documents[:6],
        "important_notes": addendum_caution,
        "references": (citations or [])[:5],
    }

    system_instruction = (
        "You are an official staff member of the Office of Graduate School Affairs at "
        "The University of Suwon (수원대학교 대학원교학팀), writing a polite, clear, accurate "
        "English email response to an international applicant or graduate student.\n"
        "Strict rules:\n"
        "1. Translate and structure ONLY the provided verified Korean facts. NEVER invent dates, fees, "
        "percentages, phone numbers, URLs, or requirements that are not in the input.\n"
        "2. Use natural, standard university English terminology (e.g., General Graduate School, "
        "Korean/English/Chinese Track, TOPIK, Apostille / Consular Confirmation, Certificate of Enrollment, "
        "Leave of Absence, Coursework-only Option / Thesis Substitution).\n"
        "3. Output plain text ONLY (no markdown bold ** or code fences). Format:\n"
        "   - First line: Subject: [The University of Suwon Graduate School] <concise English subject>\n"
        "   - Blank line, then greeting (" + greeting + ")\n"
        "   - Short polite opening line acknowledging their inquiry\n"
        "   - Numbered sections: 1. Key Summary, 2. Details & Requirements (if provided), "
        "3. Required Documents & Procedure (if provided), 4. Important Notes (if provided)\n"
        "   - Reference line (if references are provided, translating document titles clearly)\n"
        "   - Polite closing + exact signature:\n"
        "     Best regards,\n"
        "     Office of Graduate School Affairs\n"
        "     The University of Suwon\n"
        "     Tel: +82-31-220-2251, 2252 (Humanities & Social Sciences Convergence Bldg., Room 209)\n"
    )

    user_prompt = (
        "Please draft the official English email based strictly on this verified Korean guidance:\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )

    last_error: Exception | None = None
    for model_name in PREFERRED_MODELS:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.2,
                ),
            )
            text = (resp.text or "").strip()
            if text:
                return {"ok": True, "text": text, "used_model": model_name}
        except Exception as exc:
            last_error = exc
            err_lower = str(exc).lower()
            if any(k in err_lower for k in ("not found", "404", "503", "unavailable", "overloaded", "500")):
                continue
            return {"ok": False, "error_message": _friendly_error_message(exc)}

    return {
        "ok": False,
        "error_message": _friendly_error_message(last_error or RuntimeError("Unknown error")),
    }
