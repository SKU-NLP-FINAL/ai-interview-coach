import json
import os
import re
import unicodedata
from time import monotonic
import pymupdf

from difflib import SequenceMatcher
from bisect import bisect_right
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI


# =========================================================
# 기본 설정
# =========================================================

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

OPENAI_EVIDENCE_MODEL = os.getenv(
    "OPENAI_EVIDENCE_MODEL",
    "gpt-4.1-mini"
)


# =========================================================
# 1. 페이지별 원문 추출
# =========================================================

def extract_pages(pdf_path: str | bytes | Path) -> dict:
    """
    PDF 파일 경로 또는 bytes 데이터를 받아
    페이지별 원문을 추출한다.
    """

    if isinstance(pdf_path, bytes):
        pdf_document = pymupdf.open(
            stream=pdf_path,
            filetype="pdf"
        )
    else:
        pdf_document = pymupdf.open(pdf_path)

    pages = []

    with pdf_document as doc:
        for page_number, page in enumerate(doc, start=1):

            # PDF 원문을 NFC로 통일
            text = unicodedata.normalize(
                "NFC",
                page.get_text()
            )

            pages.append({
                "page": page_number,
                "text": text
            })

    return {
        "pages": pages,
        "evidence": []
    }


# =========================================================
# 2. content 줄바꿈 정리
# =========================================================

def clean_content(text: str) -> str:
    """
    PDF 추출 과정에서 발생한 줄바꿈을 정리한다.

    - 문장 종결부호 뒤의 줄바꿈: 공백으로 변경
    - 나머지 줄바꿈: 제거
    - 연속 공백: 하나로 통일

    quote와 source_quote에는 적용하지 않는다.
    """

    # Windows 및 일반 줄바꿈 통일
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # 문장 종결부호 뒤의 줄바꿈은 공백으로 변경
    text = re.sub(
        r"""([.!?。！？…"'”’)」』】])[ \t]*\n""",
        r"\1 ",
        text
    )

    # 나머지 줄바꿈은 제거
    text = text.replace("\n", "")

    # 연속 공백 정리
    return re.sub(r"\s+", " ", text).strip()


# =========================================================
# 3. 근거 추출
# =========================================================

def remaining_seconds(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise ValueError("PDF 질문 준비 시간이 초과되었습니다. 다시 시도하세요.")
    return seconds


def response_object(response):
    try:
        result = json.loads(response.output_text)
    except (TypeError, ValueError, AttributeError):
        result = None
    if not isinstance(result, dict):
        raise ValueError("PDF 근거 분석 응답 형식을 확인할 수 없습니다. 다시 시도하세요.")
    return result


def extract_evidence(
    pages: list[dict],
    client=None, *, deadline=None
) -> list[dict]:

    if not pages:
        return []

    # 외부에서 client를 전달하지 않으면 지연 생성
    if deadline is None:
        deadline = monotonic() + 50
    if client is None:
        client = OpenAI(timeout=remaining_seconds(deadline), max_retries=0)

    # extract_pages()를 거치지 않은 입력도 NFC로 통일
    pages = [
        {
            **page,
            "text": unicodedata.normalize("NFC", page["text"])
        }
        for page in pages
    ]

    print("LLM 근거 추출 시작...")

    # -----------------------------------------------------
    # 시스템 프롬프트 불러오기
    # -----------------------------------------------------

    prompt_path = BASE_DIR / "prompts" / "evidence_system.md"
    system_prompt = prompt_path.read_text(encoding="utf-8")

    # -----------------------------------------------------
    # 페이지별 원문을 LLM 입력 형식으로 변환
    # -----------------------------------------------------

    formatted_pages = "\n\n".join(
        f'<page number="{page["page"]}">\n'
        f'{page["text"]}\n'
        f'</page>'
        for page in pages
    )

    # -----------------------------------------------------
    # API 호출
    # -----------------------------------------------------

    response = client.responses.create(
        timeout=remaining_seconds(deadline),
        model=OPENAI_EVIDENCE_MODEL,
        input=[
            {
                "role": "system",
                "content": system_prompt
            },
            {
                "role": "user",
                "content": f"""
다음은 자기소개서 페이지별 원문이다.

{formatted_pages}

위 원문에서 근거 문장을 추출하라.
"""
            }
        ],
        text={
            "format": {"type": "json_object"}
        }
    )

    # -----------------------------------------------------
    # JSON 응답 파싱
    # -----------------------------------------------------

    result = response_object(response)
    candidates = result.get("candidates")

    if not isinstance(candidates, list):
        raise ValueError("PDF 근거 목록 형식을 확인할 수 없습니다. 다시 시도하세요.")

    # =====================================================
    # 4. 원문 비교용 정규화
    # =====================================================

    def normalize(text: str) -> str:
        """
        전체 문자열을 NFC로 정규화한 뒤 공백 제거.
        """

        text = unicodedata.normalize("NFC", text)

        return re.sub(r"\s+", "", text)

    # 정규화된 문자열과 원문 위치 매핑
    # pages의 text는 이미 NFC 상태
    def build_normalized_text(text: str):

        normalized_chars = []
        normalized_to_raw = []

        for index, char in enumerate(text):

            if not char.isspace():

                normalized_chars.append(char)
                normalized_to_raw.append(index)

        return "".join(normalized_chars), normalized_to_raw

    # =====================================================
    # 5. 문장 종결부호 및 닫는 기호
    # =====================================================

    TERMINAL = ".!?。！？…"
    CLOSERS = "\"'”’」』】)"

    CONNECTIVE_ENDINGS = re.compile(
        r"(?:"
        r"했으며|하였으며|되었으며|"
        r"했고|하였고|되었고|"
        r"했으나|하였으나|되었으나|"
        r"하면서|하며|하여|해서|하고|으며|"
        r"했던|하였던|되었던|"
        r"하려고|이므로|"
        r"하는과정에서|"
        r"기위해|도록|지만|는데|은데"
        r")$"
    )

    # -----------------------------------------------------
    # 소수점 판별
    # -----------------------------------------------------

    def is_decimal(text: str, i: int) -> bool:

        return (
            text[i] == "."
            and 0 < i < len(text) - 1
            and text[i - 1].isdigit()
            and text[i + 1].isdigit()
        )

    # -----------------------------------------------------
    # 문장 끝 완결 여부 확인
    # -----------------------------------------------------

    def is_complete_end(text: str, end: int) -> bool:

        i = end - 1

        while i >= 0 and text[i] in CLOSERS:
            i -= 1

        if i >= 0 and text[i] in TERMINAL:
            return True

        j = end

        while j < len(text) and text[j] in CLOSERS:
            j += 1

        return j < len(text) and text[j] in TERMINAL

    # -----------------------------------------------------
    # 연결형 어미로 끝나는지 확인
    # -----------------------------------------------------

    def is_connective_ending(quote: str) -> bool:

        quote = quote.rstrip(".,!?。！？…,:;")

        return CONNECTIVE_ENDINGS.search(quote) is not None

    # -----------------------------------------------------
    # 다음 문장 종결부호까지 확장
    # -----------------------------------------------------

    def extend_to_sentence_end(
        text: str,
        end: int,
        max_len: int = 200
    ):

        search_end = min(len(text), end + max_len)

        for k in range(end, search_end):

            if text[k] in TERMINAL:

                if is_decimal(text, k):
                    continue

                k += 1

                while k < len(text) and text[k] in CLOSERS:
                    k += 1

                return k

        return None

    # -----------------------------------------------------
    # 원문 인용 범위를 문장 경계에 맞춤
    # -----------------------------------------------------

    def snap_to_sentence(
        text: str,
        start: int,
        end: int
    ) -> str:

        left = -1

        for i in range(start - 1, -1, -1):

            if text[i] in TERMINAL and not is_decimal(text, i):
                left = i
                break

        right = len(text)

        for i in range(end, len(text)):

            if text[i] in TERMINAL and not is_decimal(text, i):
                right = i + 1
                break

        while right < len(text) and text[right] in CLOSERS:
            right += 1

        return text[left + 1:right].strip()

    # =====================================================
    # 6. 원문과 정규화 문자열의 위치 매핑
    # =====================================================

    raw_parts = []
    normalized_chars = []
    normalized_to_raw = []
    page_starts = []

    # 페이지별 원문 시작 및 끝 위치 기록
    page_raw_ranges = {}

    raw_offset = 0

    for page in pages:

        page_text = page["text"]

        page_starts.append(len(normalized_chars))

        normalized_page, page_to_raw = build_normalized_text(
            page_text
        )

        normalized_chars.extend(normalized_page)

        normalized_to_raw.extend(
            raw_offset + index
            for index in page_to_raw
        )

        raw_parts.append(page_text)

        # 해당 페이지의 전체 원문 범위 기록
        page_raw_ranges[page["page"]] = (
            raw_offset,
            raw_offset + len(page_text)
        )

        raw_offset += len(page_text)

    raw_text = "".join(raw_parts)
    combined_text = "".join(normalized_chars)

    # =====================================================
    # 7. 의미 검증용 원문 후보 추출
    # =====================================================

    def find_original_candidate(quote: str):

        normalized_quote = normalize(quote)

        if not normalized_quote:
            return None

        best_candidate = None
        best_score = 0

        CONTEXT_SIZE = 120

        MIN_MATCHED_CHARS = 60
        MIN_MATCH_RATIO = 0.45
        MIN_CANDIDATE_CHARS = 100

        for page in pages:

            page_text = page["text"]

            source, source_to_raw = build_normalized_text(
                page_text
            )

            if not source:
                continue

            matcher = SequenceMatcher(
                None,
                normalized_quote,
                source,
                autojunk=False
            )

            blocks = [
                block
                for block in matcher.get_matching_blocks()
                if block.size >= 3
            ]

            if not blocks:
                continue

            matched_length = sum(
                block.size for block in blocks
            )

            match_ratio = matched_length / len(normalized_quote)

            match_start = min(
                block.b for block in blocks
            )

            match_end = max(
                block.b + block.size for block in blocks
            )

            # 충분히 긴 일치 블록만 최종 저장용으로 사용
            strong_blocks = [
                block
                for block in blocks
                if block.size >= 10
            ]

            if not strong_blocks:
                continue

            source_match_start = min(
                block.b for block in strong_blocks
            )

            source_match_end = max(
                block.b + block.size for block in strong_blocks
            )

            # 의미 검증용 문맥 범위
            candidate_start = max(
                0,
                match_start - CONTEXT_SIZE
            )

            candidate_end = min(
                len(source),
                match_end + CONTEXT_SIZE
            )

            candidate_length = candidate_end - candidate_start

            if matched_length < MIN_MATCHED_CHARS:
                continue

            if match_ratio < MIN_MATCH_RATIO:
                continue

            if candidate_length < MIN_CANDIDATE_CHARS:
                continue

            raw_start = source_to_raw[candidate_start]

            raw_end = (
                source_to_raw[candidate_end - 1] + 1
            )

            original_candidate = page_text[
                raw_start:raw_end
            ].strip()

            # PDF 원문에서 일치한 영역
            source_raw_start = source_to_raw[source_match_start]

            source_raw_end = (
                source_to_raw[source_match_end - 1] + 1
            )

            # 저장할 PDF 원문 인용문
            source_quote = snap_to_sentence(
                page_text,
                source_raw_start,
                source_raw_end
            )

            if not source_quote:
                continue

            # 페이지 원문 부분문자열인지 확인
            if source_quote not in page_text:
                continue

            if match_ratio > best_score:

                best_score = match_ratio

                best_candidate = {
                    "page": page["page"],
                    "quote": original_candidate,
                    "source_quote": source_quote,
                    "matched_length": matched_length,
                    "match_ratio": match_ratio
                }

        return best_candidate

    # =====================================================
    # 8. 의미 검증
    # =====================================================

    def check_semantic_similarity(
        original_quote: str,
        llm_quote: str
    ) -> tuple[bool, str]:

        response = client.responses.create(
            timeout=remaining_seconds(deadline),
            model=OPENAI_EVIDENCE_MODEL,
            input=[
                {
                    "role": "system",
                    "content": """
너는 자기소개서 근거 검증기다.

PDF 원문과 LLM이 추출한 인용문을 비교하라.

원문 후보에는 인용문 앞뒤의 문맥이 포함되어 있을 수 있다.
따라서 원문 후보 전체와 인용문의 문장 길이가 달라도 된다.

[통과 기준]
- 원문에 존재하는 경험을 표현만 다르게 작성한 경우
- 조사, 어미, 단어 선택이 달라진 경우
- 문장 구조가 변경되었지만 사실관계와 의미가 동일한 경우
- 원문에 있는 내용을 요약하거나 재구성한 경우

[탈락 기준]
- 원문에 없는 행동이나 경험을 추가한 경우
- 수치, 성과, 인물, 결과 등을 변경한 경우
- 원문에 없는 사실을 만들어낸 경우
- 원문의 의미를 과장하거나 왜곡한 경우
- 원문과 인용문의 핵심 경험이 다른 경우

원문 후보의 일부 내용과 인용문이 일치하는지만 보지 말고,
인용문 전체가 원문에 근거하고 있는지 판단하라.

반드시 JSON으로만 응답하라.

{
    "same_meaning": true,
    "reason": "판단 이유"
}
"""
                },
                {
                    "role": "user",
                    "content": f"""
[PDF 원문 후보]
{original_quote}

[LLM 추출 인용문]
{llm_quote}
"""
                }
            ],
            text={
                "format": {"type": "json_object"}
            }
        )

        result = response_object(response)

        same_meaning = (
            result.get("same_meaning") is True
        )

        reason = result.get("reason", "")

        return same_meaning, reason

    # =====================================================
    # 9. 전체 문서 기준 원문 검증
    # =====================================================

    valid_candidates = []

    for candidate in candidates:

        if not isinstance(candidate, dict):
            continue

        quote = candidate.get("quote", "")

        # -------------------------------------------------
        # type 정보 검증 및 보존
        # -------------------------------------------------

        candidate_types = candidate.get("type", [])

        if not isinstance(candidate_types, list):
            candidate_types = []

        candidate_types = list(dict.fromkeys(
            item.strip()
            for item in candidate_types
            if isinstance(item, str) and item.strip()
        ))

        if not isinstance(quote, str) or not quote.strip():
            continue

        normalized_quote = normalize(quote)

        if not normalized_quote:
            continue

        # -------------------------------------------------
        # 1차 검증: 정확한 문자열 일치
        # -------------------------------------------------

        start_index = combined_text.find(normalized_quote)

        if start_index == -1:

            print("\n" + "=" * 60)
            print("[문자열 검증 실패] 의미 검증 시작")
            print("=" * 60)

            print(f"\n탈락 후보 인용문:\n{quote}")

            original_candidate = find_original_candidate(quote)

            if original_candidate is None:

                print("\n[최종 탈락] 비교 가능한 원문 후보가 부족함")
                continue

            print(
                f"\n원문 페이지: {original_candidate['page']}"
            )

            print(
                f"원문 일치 비율: "
                f"{original_candidate['match_ratio']:.2%}"
            )

            print(
                f"일치 문자 수: "
                f"{original_candidate['matched_length']}"
            )

            print("\n비교할 원문 후보:")
            print(original_candidate["quote"])

            same_meaning, reason = check_semantic_similarity(
                original_candidate["quote"],
                quote
            )

            print(f"\n[의미 검증 결과] {reason}")

            if same_meaning:

                print("[의미 검증 통과] PDF 원문 보존")

                source_quote = original_candidate["source_quote"]

                valid_candidates.append({
                    "page": original_candidate["page"],

                    # A 공통 계약: PDF 원문
                    "quote": source_quote,

                    # B 기능: LLM이 추출한 의역문
                    "content": quote.strip(),

                    # 기존 분류 정보
                    "type": candidate_types,

                    "normalized_quote": normalize(source_quote),

                    "flags": ["semantic_verified"]
                })

            else:

                print("[최종 탈락] 원문과 의미가 다름")

            print("=" * 60)

            continue

        # -------------------------------------------------
        # 정확한 문자열 일치
        # -------------------------------------------------

        end_index = start_index + len(normalized_quote)

        raw_start = normalized_to_raw[start_index]
        raw_end = normalized_to_raw[end_index - 1] + 1

        final_quote = raw_text[raw_start:raw_end]

        flags = []

        # -------------------------------------------------
        # 문장 끝부분 검증
        # -------------------------------------------------

        if not is_complete_end(combined_text, end_index):

            if is_connective_ending(normalized_quote):

                new_end = extend_to_sentence_end(
                    combined_text,
                    end_index,
                    max_len=200
                )

                if new_end is not None:

                    raw_end = normalized_to_raw[new_end - 1] + 1

                    final_quote = raw_text[raw_start:raw_end]

                    normalized_quote = normalize(final_quote)

                    flags.append("extended")

                else:

                    flags.append("suspect_truncated")

        # -------------------------------------------------
        # 페이지 번호 계산
        # -------------------------------------------------

        page_index = bisect_right(
            page_starts,
            start_index
        ) - 1

        if page_index < 0 or page_index >= len(pages):
            continue

        page_number = pages[page_index]["page"]

        # -------------------------------------------------
        # 페이지 경계 처리
        # -------------------------------------------------

        page_end = page_raw_ranges[page_number][1]

        # 페이지 경계를 넘어가는 경우에도 전체 문장은 보존
        full_quote = final_quote

        if raw_end > page_end:

            # quote는 시작 페이지에 실제로 존재하는 부분까지만 저장
            final_quote = raw_text[raw_start:page_end]

            normalized_quote = normalize(final_quote)

            # 페이지 경계에서 잘린 quote가 너무 짧으면
            # 다른 근거와 중복으로 오인되어 type이 잘못 병합될 수 있으므로 제외
            if len(normalized_quote) < 20:
                print(
                    f"[페이지 경계 탈락] 페이지 {page_number}: "
                    f"잘린 근거가 20자 미만"
                )
                continue

            flags.append("page_clipped")

        # -------------------------------------------------
        # 검증된 후보 저장
        # -------------------------------------------------

        valid_candidates.append({
            "page": page_number,

            # A 공통 계약: PDF 원문
            "quote": final_quote,

            # content에는 페이지 경계를 넘어가는 전체 문장을 보존
            "content": clean_content(full_quote),

            # 기존 분류 정보
            "type": candidate_types,

            "normalized_quote": normalized_quote,

            "flags": flags
        })

    # =====================================================
    # 10. 검증 결과 출력
    # =====================================================

    for candidate in valid_candidates:

        if candidate["flags"]:

            print(
                f"\n[근거 검증] 페이지 {candidate['page']} "
                f"{candidate['flags']}"
            )

            print(candidate["quote"])
            print()

    # =====================================================
    # 11. 중복 근거 제거
    # =====================================================

    unique_candidates = []

    for candidate in valid_candidates:

        page_number = candidate["page"]
        normalized_quote = candidate["normalized_quote"]

        duplicate_index = None

        for i, other in enumerate(unique_candidates):

            if page_number != other["page"]:
                continue

            other_quote = other["normalized_quote"]

            if (
                normalized_quote in other_quote
                or other_quote in normalized_quote
            ):

                duplicate_index = i
                break

        if duplicate_index is None:

            unique_candidates.append(candidate)

        else:

            existing = unique_candidates[duplicate_index]

            # 중복 후보의 type 정보 병합
            merged_types = list(dict.fromkeys(
                existing["type"] + candidate["type"]
            ))

            if len(normalized_quote) > len(existing["normalized_quote"]):

                candidate["type"] = merged_types
                unique_candidates[duplicate_index] = candidate

            else:

                existing["type"] = merged_types

    # =====================================================
    # 12. 최종 evidence 생성
    # =====================================================

    evidence = []

    page_texts = {
        page["page"]: page["text"]
        for page in pages
    }

    for candidate in unique_candidates:

        quote = candidate["quote"].strip()
        page_number = candidate["page"]

        # -------------------------------------------------
        # 페이지별 원문 부분문자열 계약 검사
        # -------------------------------------------------

        if (
            page_number not in page_texts
            or quote not in page_texts[page_number]
        ):

            print(
                f"[계약 위반 탈락] 페이지 {page_number}: "
                f"{quote[:40]}..."
            )

            continue

        # -------------------------------------------------
        # 최종 결과
        # -------------------------------------------------

        evidence.append({
            "evidence_id": f"E{len(evidence) + 1:02d}",

            # 공통 계약
            "page": page_number,
            "quote": quote,

            # B 기능 데이터 형식
            "source_quote": quote,
            "content": candidate["content"],

            # 기존 분류 및 B 분류
            "type": candidate["type"],
            "category": candidate["type"],

            # 검증 결과
            "verification": (
                "semantic_verified"
                if "semantic_verified" in candidate["flags"]
                else "exact_match"
            )
        })

        if len(evidence) >= 10:
            break

    return evidence


# =========================================================
# 13. PDF 근거 추출 실행
# =========================================================

if __name__ == "__main__":

    import sys

    if len(sys.argv) < 2:
        print("사용법: python portfolio.py <PDF 파일 경로>")
        sys.exit(1)

    pdf_path = Path(sys.argv[1])

    if not pdf_path.exists() or pdf_path.suffix.lower() != ".pdf":
        print(f"올바른 PDF 파일이 아닙니다: {pdf_path}")
        sys.exit(1)

    try:

        print("=" * 60)
        print(f"자기소개서 근거 추출: {pdf_path.name}")
        print("=" * 60)

        result = extract_pages(str(pdf_path))

        print(f"PDF 페이지 수: {len(result['pages'])}")

        evidence = extract_evidence(result["pages"])

        print(f"\n추출된 근거: {len(evidence)}개\n")

        for item in evidence:

            print(
                f"[{item['evidence_id']}] "
                f"페이지 {item['page']}"
            )

            print(f"분류: {item['category']}")
            print(f"검증: {item['verification']}")
            print(f"원문: {item['source_quote']}")
            print(f"내용: {item['content']}")
            print()

    except Exception as e:

        print(
            f"오류 발생: {type(e).__name__}: {e}"
        )
