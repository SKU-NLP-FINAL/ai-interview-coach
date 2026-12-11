import json
import os
import re
import unicodedata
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




# =========================================================
# 1. 페이지별 원문 추출
# =========================================================

def extract_pages(pdf_path: str) -> dict:

    pages = []

    with (pymupdf.open(stream=pdf_path, filetype="pdf") if isinstance(pdf_path, bytes) else pymupdf.open(pdf_path)) as doc:

        for page_number, page in enumerate(doc, start=1):

            text = page.get_text()

            pages.append({
                "page": page_number,
                "text": text
            })

    return {
        "pages": pages,
        "evidence": []
    }


# =========================================================
# 2. 근거 추출
# =========================================================

def extract_evidence(pages: list[dict], client=None) -> list[dict]:

    if not pages:
        return []

    print("LLM 근거 추출 시작...")

    # 시스템 프롬프트 불러오기
    prompt_path = BASE_DIR / "prompts" / "evidence_system.md"
    system_prompt = prompt_path.read_text(encoding="utf-8")

    # 페이지별 원문을 LLM 입력 형식으로 변환
    formatted_pages = "\n\n".join(
        f'<page number="{page["page"]}">\n{page["text"]}\n</page>'
        for page in pages
    )

    client = client or OpenAI()
    # API 호출
    response = client.responses.create(
        model=os.getenv("OPENAI_EVIDENCE_MODEL", "gpt-4.1-mini"),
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

    # JSON 응답 파싱
    result = json.loads(response.output_text)
    candidates = result.get("candidates", [])

    if not isinstance(candidates, list):
        return []

    # -----------------------------------------------------
    # 원문 비교용 정규화
    # -----------------------------------------------------

    def normalize(text: str) -> str:

        text = unicodedata.normalize("NFC", text)
        return re.sub(r"\s+", "", text)

    # 정규화된 텍스트와 원문 위치 매핑
    def build_normalized_text(text: str):

        normalized_chars = []
        normalized_to_raw = []

        text = unicodedata.normalize("NFC", text)

        for index, char in enumerate(text):

            if not char.isspace():

                normalized_chars.append(char)
                normalized_to_raw.append(index)

        return "".join(normalized_chars), normalized_to_raw

    # -----------------------------------------------------
    # 문장 종결부호 및 닫는 기호
    # -----------------------------------------------------

    TERMINAL = ".!?。！？…"
    CLOSERS = "\"'”’」』】)"

    # 연결형 어미 판별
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

    # 연결형 어미로 끝나는지 확인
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

                # 소수점은 제외
                if (
                    text[k] == "."
                    and k > 0
                    and k + 1 < len(text)
                    and text[k - 1].isdigit()
                    and text[k + 1].isdigit()
                ):
                    continue

                k += 1

                while k < len(text) and text[k] in CLOSERS:
                    k += 1

                return k

        return None

    # -----------------------------------------------------
    # 원문과 정규화 문자열의 위치 매핑
    # -----------------------------------------------------

    raw_parts = []
    normalized_chars = []
    normalized_to_raw = []
    page_starts = []

    raw_offset = 0

    for page in pages:

        page_text = unicodedata.normalize("NFC", page["text"])

        page_starts.append(len(normalized_chars))

        for index, char in enumerate(page_text):

            if not char.isspace():

                normalized_chars.append(char)
                normalized_to_raw.append(raw_offset + index)

        raw_parts.append(page_text)
        raw_offset += len(page_text)

    raw_text = "".join(raw_parts)
    combined_text = "".join(normalized_chars)

    # =====================================================
    # 3. 의미 검증용 원문 후보 추출
    # =====================================================

    def find_original_candidate(quote: str):

        normalized_quote = normalize(quote)

        best_candidate = None
        best_score = 0

        # 후보 문단 앞뒤 문맥
        CONTEXT_SIZE = 120

        # 최소 검증 기준
        MIN_MATCHED_CHARS = 60
        MIN_MATCH_RATIO = 0.45
        MIN_CANDIDATE_CHARS = 100

        for page in pages:

            page_text = unicodedata.normalize(
                "NFC",
                page["text"]
            )

            source, source_to_raw = build_normalized_text(page_text)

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

            # 일치하는 구간의 총 길이
            matched_length = sum(
                block.size for block in blocks
            )

            match_ratio = matched_length / len(normalized_quote)

            # 가장 먼저 일치한 위치와 마지막 일치 위치
            match_start = min(
                block.b for block in blocks
            )

            match_end = max(
                block.b + block.size for block in blocks
            )

            # 일치 구간 앞뒤 문맥 포함
            candidate_start = max(
                0,
                match_start - CONTEXT_SIZE
            )

            candidate_end = min(
                len(source),
                match_end + CONTEXT_SIZE
            )

            candidate_length = candidate_end - candidate_start

            # 비교 후보가 너무 짧으면 제외
            if matched_length < MIN_MATCHED_CHARS:
                continue

            if match_ratio < MIN_MATCH_RATIO:
                continue

            if candidate_length < MIN_CANDIDATE_CHARS:
                continue

            # 정규화 위치를 원문 위치로 변환
            raw_start = source_to_raw[candidate_start]

            raw_end = (
                source_to_raw[candidate_end - 1] + 1
            )

            original_candidate = page_text[
                raw_start:raw_end
            ].strip()

            # 가장 높은 일치 비율의 후보 선택
            if match_ratio > best_score:

                best_score = match_ratio

                best_candidate = {
                    "page": page["page"],
                    "quote": original_candidate,
                    "matched_length": matched_length,
                    "match_ratio": match_ratio
                }

        return best_candidate

    # =====================================================
    # 4. 의미 검증
    # =====================================================

    def check_semantic_similarity(
        original_quote: str,
        llm_quote: str
    ) -> tuple[bool, str]:

        response = client.responses.create(
            model=os.getenv("OPENAI_EVIDENCE_MODEL", "gpt-4.1-mini"),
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

        result = json.loads(response.output_text)

        same_meaning = (
            result.get("same_meaning") is True
        )

        reason = result.get("reason", "")

        return same_meaning, reason

    # =====================================================
    # 5. 전체 문서 기준 원문 검증
    # =====================================================

    valid_candidates = []

    for candidate in candidates:

        if not isinstance(candidate, dict):
            continue

        quote = candidate.get("quote", "")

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

            # -------------------------------------------------
            # 2차 검증을 위한 원문 후보 추출
            # -------------------------------------------------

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

            # -------------------------------------------------
            # 원문 후보와 LLM 인용문 의미 비교
            # -------------------------------------------------

            same_meaning, reason = check_semantic_similarity(
                original_candidate["quote"],
                quote
            )

            print(f"\n[의미 검증 결과] {reason}")

            if same_meaning:

                print("[의미 검증 통과] 인용문 유지")

                valid_candidates.append({
                    "page": original_candidate["page"],
                    "quote": quote,
                    "normalized_quote": normalized_quote,
                    "flags": ["semantic_verified"]
                })

            else:

                print("[최종 탈락] 원문과 의미가 다름")

            print("=" * 60)

            continue

        # -------------------------------------------------
        # 정확한 문자열 일치: 기존 검증 통과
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

        page_number = pages[page_index]["page"]

        valid_candidates.append({
            "page": page_number,
            "quote": final_quote,
            "normalized_quote": normalized_quote,
            "flags": flags
        })

    # =====================================================
    # 6. 검증 결과 출력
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
    # 7. 중복 근거 제거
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

            if len(normalized_quote) > len(existing["normalized_quote"]):

                unique_candidates[duplicate_index] = candidate

    # =====================================================
    # 8. 최종 evidence 생성
    # =====================================================

    evidence = []

    for candidate in unique_candidates:

        quote = re.sub(
            r"\s+",
            " ",
            candidate["quote"]
        ).strip()

        evidence.append({
            "evidence_id": f"E{len(evidence) + 1:02d}",
            "page": candidate["page"],
            "quote": quote,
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
# 9. PDF 근거 추출 실행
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
            print(f"[{item['evidence_id']}] 페이지 {item['page']}")
            print(item["quote"])
            print()

    except Exception as e:
        print(f"오류 발생: {type(e).__name__}: {e}")
