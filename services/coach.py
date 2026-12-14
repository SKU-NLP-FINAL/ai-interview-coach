
"""B 담당: 답변 평가, 코칭, 꼬리질문 생성."""

import re

from ui.models import Feedback


ACTION_WORDS = (
    "담당", "진행", "개발", "분석", "설계", "제작",
    "해결", "협업", "응대", "설명", "개선", "기획",
    "관리", "수행", "조율", "확인",
)


def extract_first_sentence(text: str) -> str:
    """답변의 첫 문장을 추출한다."""
    text = text.strip()

    if not text:
        return ""

    first_line = text.splitlines()[0].strip()
    match = re.search(r"[.!?。！？](?:\s|$)", first_line)

    if match:
        return first_line[:match.end()].strip()

    return first_line


def has_action(text: str) -> bool:
    """답변에 행동을 나타내는 표현이 있는지 확인한다."""
    return any(word in text for word in ACTION_WORDS)


def fallback_coaching(question: dict, answer: str) -> dict:
    """API 없이 실행하는 규칙 기반 코칭."""

    text = answer.strip()

    if not text:
        raise ValueError("면접 답변을 입력해야 합니다.")

    question_id = question.get("question_id", "")
    first_sentence = extract_first_sentence(text)
    action_found = has_action(text)

    if action_found:
        specificity_feedback = (
            "행동을 나타내는 표현이 있습니다. "
            "본인의 구체적인 역할과 결과를 덧붙여 보세요."
        )
    else:
        specificity_feedback = (
            "본인이 직접 수행한 행동과 역할을 "
            "구체적으로 설명해 주세요."
        )

    first_sentence_feedback = ""

    if question_id == "Q01":
        first_sentence_feedback = (
            "첫 문장에 지원 직무와 핵심 강점이 "
            "드러나는지 확인해 보세요."
        )

    return {
        "question_id": question_id,
        "question_intent": question.get("intent", ""),
        "overall_score": None,
        "score_note": (
            "현재는 규칙 기반 결과입니다. "
            "실제 AI 평가 점수가 아닙니다."
        ),
        "answered_question": {
            "status": "확인 필요",
            "feedback": (
                "질문의 핵심 요구에 직접 답했는지 "
                "확인해 주세요."
            ),
        },
        "specificity": {
            "status": "부분 확인" if action_found else "보완 필요",
            "feedback": specificity_feedback,
        },
        "strength": {
            "feedback": (
                "답변에 포함된 경험과 행동을 "
                "강점의 근거로 검토해 보세요."
            ),
            "evidence_quote": first_sentence,
        },
        "improvement": {
            "feedback": (
                "상황, 본인의 행동, 결과 순서로 "
                "답변을 구체화해 보세요."
            ),
            "evidence_quote": "",
        },
        "first_sentence_review": {
            "required": question_id == "Q01",
            "first_sentence": (
                first_sentence if question_id == "Q01" else ""
            ),
            "feedback": first_sentence_feedback,
        },
        "suggested_revision": (
            "기존 답변에 포함된 상황과 행동을 구체화하고, "
            "확인 가능한 결과를 덧붙여 보세요. "
            "답변에 없는 경험이나 성과는 추가하지 마세요."
        ),
        "follow_up_question": (
            "그 경험에서 본인이 직접 맡은 역할과 "
            "구체적으로 취한 행동은 무엇이었나요?"
        ),
        "evidence_warning": (
            "규칙 기반 임시 결과이며 실제 AI 평가가 아닙니다."
        ),
        "is_fallback": True,
    }


def validate_quotes(result: dict, answer: str) -> dict:
    """인용문이 실제 답변에 포함된 경우에만 유지한다."""

    for key in ("strength", "improvement"):
        section = result.get(key, {})

        if not isinstance(section, dict):
            result[key] = {
                "feedback": "",
                "evidence_quote": "",
            }
            continue

        quote = section.get("evidence_quote", "")

        if not isinstance(quote, str) or (
            quote and quote not in answer
        ):
            section["evidence_quote"] = ""

    return result


def validate_coaching_result(
    result: dict,
    question: dict,
    answer: str,
) -> dict:
    """코칭 결과의 필수 항목과 인용문을 검증한다."""

    if not isinstance(result, dict):
        raise ValueError("코칭 결과 형식이 올바르지 않습니다.")

    required_fields = (
        "overall_score",
        "answered_question",
        "specificity",
        "strength",
        "improvement",
        "first_sentence_review",
        "suggested_revision",
        "follow_up_question",
    )

    for field in required_fields:
        if field not in result:
            raise ValueError(
                f"코칭 결과에 필수 항목이 없습니다: {field}"
            )

    score = result["overall_score"]

    if score is not None:
        if (
            not isinstance(score, (int, float))
            or not 0 <= score <= 100
        ):
            raise ValueError("점수는 0~100 사이여야 합니다.")

    question_id = question.get("question_id", "")
    review = result["first_sentence_review"]

    if not isinstance(review, dict):
        raise ValueError("첫 문장 평가 형식이 올바르지 않습니다.")

    if question_id == "Q01":
        review["required"] = True
        sentence = review.get("first_sentence", "")

        if sentence and sentence not in answer:
            review["first_sentence"] = ""
    else:
        review["required"] = False
        review["first_sentence"] = ""
        review["feedback"] = ""

    result["question_id"] = question_id

    return validate_quotes(result, answer)


def coach_answer(question: dict, answer: str, client=None) -> dict:
    """답변 코칭 진입점. 현재 API는 사용하지 않는다."""

    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("면접 답변을 입력해야 합니다.")

    result = fallback_coaching(question, answer.strip())

    return validate_coaching_result(
        result,
        question,
        answer.strip(),
    )


def assess_answer(question: dict, answer: str) -> dict:
    """팀 데이터 계약의 Assessment 형태로 답변을 평가한다.

    choice:
    - insufficient: continue
    - sufficient: None
    """

    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("면접 답변을 입력해야 합니다.")

    text = answer.strip()
    word_count = len(re.findall(r"\S+", text))
    action_found = has_action(text)

    # 임시 규칙: 일정 길이 이상이고 행동 표현이 있으면
    # 추가 질문으로 더 확인할 수 있는 답변으로 판단한다.
    sufficient = word_count >= 12 and action_found

    if sufficient:
        reason = (
            "답변에 구체적인 행동 표현이 포함되어 있습니다. "
            "현재 답변을 바탕으로 추가 확인이 가능합니다."
        )
        choice = None
    else:
        reason = (
            "답변이 짧거나 본인이 직접 수행한 행동이 "
            "충분히 드러나지 않아 구체적인 설명이 필요합니다."
        )
        choice = None

    return {
        "answer_id": None,
        "is_sufficient": sufficient,
        "reason": reason,
        "choice": choice,
    }


def to_feedback(
    answer_id: str,
    coaching: dict,
    confirmed_text: str,
) -> Feedback:
    """코칭 결과를 팀의 Feedback 모델로 변환한다."""

    strength = coaching.get("strength") or {}
    improvement = coaching.get("improvement") or {}

    quote = strength.get("evidence_quote", "")

    if (
        not isinstance(quote, str)
        or not quote
        or quote not in confirmed_text
    ):
        quote = extract_first_sentence(confirmed_text)

    strength_text = str(
        strength.get("feedback")
        or "답변의 강점을 추가로 확인해야 합니다."
    )

    improvement_text = str(
        improvement.get("feedback")
        or "본인의 행동과 결과를 구체화해 주세요."
    )

    # Feedback 모델에는 첫 문장 전용 필드가 없으므로
    # Q01의 첫 문장 평가를 improvement에 포함한다.
    first_review = coaching.get("first_sentence_review", {})

    if first_review.get("required") and first_review.get("feedback"):
        improvement_text += (
            " 첫 문장 점검: " + first_review["feedback"]
        )

    return Feedback(
        answer_id=answer_id,
        quote=quote,
        strength=strength_text,
        improvement=improvement_text,
        retry_sentence=None,
    )


def generate_follow_up(
    question: dict,
    answer: str,
    client=None,
    follow_up_count: int = 0,
) -> str:
    """꼬리질문 생성. 최대 2개까지만 허용한다."""

    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("면접 답변을 입력해야 합니다.")

    if follow_up_count >= 2:
        raise ValueError(
            "꼬리질문은 기본 질문당 최대 2개까지 생성할 수 있습니다."
        )

    if follow_up_count == 0:
        return (
            "그 경험에서 본인이 맡은 역할은 무엇이며, 직접 어떤 행동을 했고 "
            "그 방법을 선택한 이유는 무엇인가요?"
        )

    return (
        "그 행동의 결과를 어떻게 확인했으며, 그 경험에서 배운 점과 "
        "다음에 개선할 점은 무엇인가요?"
    )