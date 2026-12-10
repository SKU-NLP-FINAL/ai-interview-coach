"""ui/sample_gateway.py와 ui/models.py 단위 테스트.

출처:
- 분담표 D "확정 버튼을 두 번 눌러도 같은 질문을 두 번 추가하지 않는다."
- data-contract.md "답변 C → D"(7개 필드), "집계 D → C"(최신 확정 답변만 선택), "반복 표현 D → C"
대상 함수: SampleSessionGateway.issue_ids / submit_answer / next_follow_up / get_result,
          make_confirmed_answer(...) → ConfirmedAnswer, ConfirmedAnswer.to_contract() → dict
"""

from __future__ import annotations

from dataclasses import replace

from ui.models import SessionInput, make_confirmed_answer
from ui.sample_gateway import SampleSessionGateway


def _gateway() -> SampleSessionGateway:
    gateway = SampleSessionGateway()
    gateway.start_session(SessionInput(target_role="IT 기술영업"))
    return gateway


def _answer(gateway, question, raw, confirmed=None, mode="voice"):
    ids = gateway.issue_ids(question.question_id)
    return make_confirmed_answer(
        question=question,
        ids=ids,
        input_mode=mode,
        raw_transcript=raw,
        confirmed_text=confirmed or raw,
        audio_seconds=12.4,
        clip_id=f"CL-{ids.answer_id}",
    )


def test_sample_has_ten_questions_starting_with_self_intro():
    questions = _gateway().list_questions()
    assert len(questions) == 10
    assert questions[0].topic == "1분 자기소개"


def test_v2_sample_lists_only_base_questions_and_parses_feedback():
    """PR #2 리뷰(2026-12-09, 정현님) 인수 기준 회귀: #1의 v2 공통 JSON으로 앱이 열리고 꼬리질문이 기본 목록에 섞이지 않는다.

    출처: data-contract "질문 B → D → C"(기본 질문은 follow_up_of가 null), "피드백 B → D → C"(retry_sentence는 null 가능),
          samples/session.json(#1 docs/team-setup과 동일한 v2 샘플).
    대상 함수: SampleSessionGateway.__init__ / list_questions / get_result, ui.models.Feedback(**row)
    입력: 저장소 samples/session.json(꼬리질문 F01~F03 포함)
    출력: list_questions() = follow_up_of가 null인 Q01~Q10, total_questions 10, feedback 행이 retry_sentence까지 그대로 생성됨
    """
    import json

    from ui.models import Feedback
    from ui.sample_gateway import DEFAULT_SAMPLE_PATH

    data = json.loads(DEFAULT_SAMPLE_PATH.read_text(encoding="utf-8"))
    follow_up_ids = {q["question_id"] for q in data["questions"] if q["follow_up_of"] is not None}
    assert follow_up_ids  # v2 샘플에는 꼬리질문이 들어 있다(이 테스트가 의미 있으려면 필요)

    gateway = _gateway()
    listed = [q.question_id for q in gateway.list_questions()]
    assert listed == [f"Q{i:02}" for i in range(1, 11)]
    assert not follow_up_ids & set(listed)
    assert gateway.get_result().total_questions == 10

    rows = data["feedback"]
    feedback = [Feedback(**row) for row in rows]  # retry_sentence 키 때문에 TypeError가 나면 안 된다
    assert [f.retry_sentence for f in feedback] == [row["retry_sentence"] for row in rows]


def test_issue_ids_are_new_every_time():
    gateway = _gateway()
    first = gateway.issue_ids("Q01")
    second = gateway.issue_ids("Q01")
    assert first.answer_id != second.answer_id
    assert first.attempt_id != second.attempt_id


def test_duplicate_submit_is_saved_once():
    gateway = _gateway()
    answer = _answer(gateway, gateway.list_questions()[0], "저는 고객 문의를 응대했습니다.")
    assert gateway.submit_answer(answer) is True
    assert gateway.submit_answer(answer) is False
    assert len(gateway.list_answers()) == 1


def test_follow_up_only_after_base_answer():
    gateway = _gateway()
    q01 = gateway.list_questions()[0]
    base = _answer(gateway, q01, "기본 답변")
    gateway.submit_answer(base)

    follow_up = gateway.next_follow_up(base.answer_id)
    assert follow_up is not None and follow_up.follow_up_of == "Q01"

    follow_answer = _answer(gateway, follow_up, "꼬리 답변")
    gateway.submit_answer(follow_answer)
    assert gateway.next_follow_up(follow_answer.answer_id) is None
    assert gateway.next_follow_up("unknown") is None


def test_result_keeps_latest_answer_and_counts_raw_phrases():
    gateway = _gateway()
    q01, q02 = gateway.list_questions()[:2]
    old = _answer(gateway, q01, "저는 일단 첫 시도입니다.")
    gateway.submit_answer(old)
    new = _answer(gateway, q01, "저는 일단 다시 답합니다. 저는 일단 경청합니다.", confirmed="다시 답합니다.")
    other = _answer(gateway, q02, "저는 일단 선택지를 비교했습니다.")
    for answer in (new, other):
        gateway.submit_answer(answer)
    matched_ids = ["Q01", "Q02"]
    for base in (new, other):
        parent = base
        while (question := gateway.next_follow_up(parent.answer_id)) is not None:
            matched_ids.append(question.question_id)
            parent = _answer(gateway, question, "저는 일단 꼬리 답변")
            gateway.submit_answer(parent)

    result = gateway.get_result()
    assert result.selected_answer_ids == (new.answer_id, other.answer_id)
    assert result.completed_questions == 2  # 꼬리질문 답변은 기본 문항 완료 수에 넣지 않는다
    assert result.total_questions == 10
    phrase = result.repeated_phrases[0]
    assert (phrase.phrase, phrase.occurrences, phrase.question_ids) == ("저는 일단", 6, tuple(matched_ids))


def test_contract_dict_includes_input_mode():
    gateway = _gateway()
    answer = _answer(gateway, gateway.list_questions()[0], "원본", confirmed="  확정문  ")
    data = answer.to_contract()
    assert set(data) == {
        "question_id", "attempt_id", "answer_id", "clip_id",
        "duration_seconds", "raw_transcript", "confirmed_text", "input_mode",
    }
    assert data["confirmed_text"] == "확정문"
    assert data["duration_seconds"] == 12


def test_text_mode_answer_has_no_clip_and_zero_duration():
    gateway = _gateway()
    answer = _answer(gateway, gateway.list_questions()[0], "텍스트 답변", mode="text")
    assert answer.clip_id is None
    assert answer.duration_seconds == 0


def test_feedback_shown_only_when_quote_is_in_confirmed_text():
    """data-contract.md "코칭": quote가 confirmed_text의 연속 구절이 아니면 코칭으로 내보내지 않는다."""
    gateway = _gateway()
    q01 = gateway.list_questions()[0]
    gateway.submit_answer(_answer(gateway, q01, "원본", confirmed="저는 고객의 말을 먼저 듣는 지원자입니다."))
    assert gateway.get_feedback() == []  # 샘플 A01 코칭의 quote "고객의 말을 먼저 듣습니다."가 없다

    gateway = _gateway()
    gateway.submit_answer(_answer(gateway, q01, "원본", confirmed="저는 고객 문의를 응대했습니다. 고객의 말을 먼저 듣습니다."))
    assert gateway.get_feedback() == []  # B 연결 전 샘플 코칭을 실제 답변으로 표시하지 않는다


def test_is_follow_up_uses_question_list_not_id_suffix():
    """검토 2번: 꼬리질문 판단이 샘플 구현의 '-F1' 규칙에 기대지 않는다."""
    from ui.results import is_follow_up

    gateway = _gateway()
    q01 = gateway.list_questions()[0]
    topics = {q.question_id: q.topic for q in gateway.list_questions()}
    base = _answer(gateway, q01, "기본")
    other_id_scheme = replace(base, question_id="FU-7")  # D가 다른 ID 규칙을 써도
    assert is_follow_up(base, topics) is False
    assert is_follow_up(other_id_scheme, topics) is True


def test_result_excludes_phrase_seen_only_once():
    """2차 검토 2번: 반복 기준(2회 이상)은 화면이 아니라 집계(get_result)에서 적용한다."""
    gateway = _gateway()
    gateway.submit_answer(_answer(gateway, gateway.list_questions()[0], "저는 일단 한 번만 말했습니다."))
    assert gateway.get_result().repeated_phrases == ()


def test_uses_sample_questions_true_before_and_after_sample_start():
    """PR #8 리뷰 1번: 샘플 질문으로 진행하면 꼬리질문 샘플 안내를 켠다.

    대상 함수: SampleSessionGateway.uses_sample_questions(입력 없음 → bool).
    입력 흐름: start_session 전 / start_session(SessionInput, pdf_bytes=None) 후. 출력: 둘 다 True.
    """
    gateway = SampleSessionGateway()
    assert gateway.uses_sample_questions is True
    gateway.start_session(SessionInput(target_role="IT 기술영업"))
    assert gateway.uses_sample_questions is True


def test_uses_sample_questions_false_when_started_with_pdf(monkeypatch):
    """PR #8 리뷰 1번 + archive 브랜치 PDF 질문 생성: PDF로 시작하면 샘플 안내를 끈다.

    대상 함수: SampleSessionGateway.start_session(session_input, pdf_bytes) → sample_mode=False
              → uses_sample_questions(입력 없음 → bool).
    입력 흐름: services.portfolio_questions.generate_questions(pdf, role, job_description, api_key)
              → (질문 목록, 근거 목록)을 OpenAI 호출 없이 빈 결과로 바꿔 끼운다. 출력: False.
    """
    monkeypatch.setattr("ui.sample_gateway.generate_questions", lambda *args: ([], []))
    gateway = SampleSessionGateway(api_key="test-key")
    gateway.start_session(SessionInput(target_role="IT 기술영업"), b"%PDF-1.4 fake")
    assert gateway.uses_sample_questions is False
