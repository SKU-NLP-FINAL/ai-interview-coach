
"""B 담당: 팀 데이터 계약 v2.0에 맞춘 기본 질문 생성."""

from typing import Any


def normalize_item(item: Any, category: str = "기타") -> dict:
    """A 담당자가 전달한 근거 하나를 공통 형식으로 정리한다."""
    if isinstance(item, dict):
        item_category = item.get("category") or item.get("type") or category
        if isinstance(item_category, list) and all(
            isinstance(value, str) for value in item_category
        ):
            item_category = " ".join(item_category)

        return {
            "evidence_id": item.get("evidence_id") or item.get("id"),
            "category": item_category,
            "content": str(
                item.get("content")
                or item.get("text")
                or item.get("summary")
                or item.get("quote")
                or ""
            ).strip(),
            "source_quote": str(
                item.get("source_quote") or item.get("quote") or ""
            ).strip(),
            "page": item.get("page", item.get("page_number")),
        }

    return {
        "evidence_id": None,
        "category": category,
        "content": str(item).strip(),
        "source_quote": "",
        "page": None,
    }


def normalize_evidence(evidence: Any) -> list[dict]:
    """근거의 ID, 원문, 페이지 정보를 보존한다."""
    if evidence is None:
        return []

    # A의 결과가 {"evidence": [...]} 형태인 경우도 지원
    if isinstance(evidence, dict) and "evidence" in evidence:
        evidence = evidence["evidence"]

    raw_items = []

    if isinstance(evidence, dict):
        for category, value in evidence.items():
            values = value if isinstance(value, list) else [value]
            for item in values:
                raw_items.append(normalize_item(item, str(category)))

    elif isinstance(evidence, list):
        for item in evidence:
            raw_items.append(normalize_item(item))

    else:
        raw_items.append(normalize_item(evidence))

    return [item for item in raw_items if item["content"]]


def clean_job(job: str) -> str:
    if not isinstance(job, str) or not job.strip():
        raise ValueError("지원 직무를 입력해야 합니다.")
    return job.strip()


def select_evidence(
    evidence: list[dict],
    keywords: tuple[str, ...],
) -> list[dict]:
    """질문 주제와 관련된 근거를 최대 2개 선택한다."""
    selected = []

    for item in evidence:
        searchable = (
            str(item["category"]) + " " + item["content"]
        ).casefold()

        if any(keyword.casefold() in searchable for keyword in keywords):
            selected.append(item)

        if len(selected) == 2:
            break

    return selected


def make_question(
    question_id: str,
    topic: str,
    question_text: str,
    intent: str,
    evidence: list[dict],
) -> dict:
    return {
        "question_id": question_id,
        "type": topic,
        "topic": topic,
        "question": question_text,
        "text": question_text,
        "intent": intent,
        "evaluation_criteria": [
            "질문의 핵심 요구에 답했는가",
            "본인이 직접 수행한 행동과 역할을 설명했는가",
            "실제 경험이나 구체적인 근거를 제시했는가",
        ],
        "evidence_ids": [
            item["evidence_id"]
            for item in evidence
            if item["evidence_id"]
        ],
        "evidence": [
            item["source_quote"] or item["content"]
            for item in evidence
        ],
        "evidence_pages": [
            item["page"]
            for item in evidence
            if item["page"] is not None
        ],
        "is_fallback": True,
    }


def create_fallback_questions(
    job: str,
    evidence: list[dict],
) -> list[dict]:
    """API 없이 기본 질문 3개를 생성한다."""
    job = clean_job(job)

    q01_evidence = select_evidence(
        evidence,
        (
            "experience", "achievement", "technical_skill",
            "problem_solving", "collaboration",
            "경험", "성과", "기술", "문제", "협업",
        ),
    ) or evidence[:2]

    q02_evidence = select_evidence(
        evidence,
        ("motivation", "지원", "동기", "목표", "관심", "고객", "선택"),
    )

    q03_evidence = select_evidence(
        evidence,
        (
            "experience", "problem_solving", "collaboration",
            "achievement", "technical_skill",
            "강점", "약점", "역량", "개선", "협업", "해결", "수행",
        ),
    )

    return [
        make_question(
            "Q01",
            "1분 자기소개",
            f"{job} 직무와 연결되는 본인의 강점과 경험을 중심으로 1분간 소개해 주세요.",
            "지원자의 직무 적합성과 핵심 강점을 확인한다.",
            q01_evidence,
        ),
        make_question(
            "Q02",
            "지원 동기",
            f"{job} 직무에 지원한 이유와 해당 직무를 선택한 계기를 설명해 주세요.",
            "지원 동기와 직무 선택 이유를 확인한다.",
            q02_evidence,
        ),
        make_question(
            "Q03",
            "강점과 약점",
            "본인의 강점과 보완해야 할 약점을 실제 경험과 함께 설명해 주세요.",
            "강점과 약점에 대한 자기 이해 및 개선 노력을 확인한다.",
            q03_evidence,
        ),
    ]


def generate_questions(
    job: str,
    evidence: Any,
    job_posting: str = "",
    client=None,
) -> list[dict]:
    """팀 프로젝트 기본 질문 생성 진입점.

    현재는 API 크레딧을 사용하지 않는 규칙 기반 모드다.
    """
    job = clean_job(job)
    normalized = normalize_evidence(evidence)

    return create_fallback_questions(job, normalized)