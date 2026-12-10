"""app.py 화면 흐름 테스트(streamlit.testing.v1.AppTest, 브라우저 없이 실행).

출처:
- Streamlit 1.68 번들 문서 references/testing.md — AppTest, audio_input.upload(".wav")
- 분담표 C 인수 조건 — 기본·꼬리 답변 녹음·수정·확정, 마이크 거부 시 텍스트 입력
- 분담표 D — 확정 버튼을 두 번 눌러도 한 번만 저장, 중간 종료
대상 흐름: render_intake() → render_interview() → render_answer_input() → render_results()
"""

from __future__ import annotations

import re

from streamlit.testing.v1 import AppTest

from services.speech import FAKE_TRANSCRIPT
from tests.helpers import make_wav
from ui.results import COUNTED_ELSEWHERE_NOTE, PREVIOUS_ATTEMPTS_NOTICE
from ui.sample_gateway import SampleSessionGateway

APP = "../app.py"


def _submit_button(at: AppTest):
    """입력: AppTest / 출력: 입력 폼의 "질문 준비" 제출 버튼."""
    return next(b for b in at.button if b.label == "질문 준비")


def _start_interview() -> AppTest:
    """입력: 없음 / 출력: 직무를 입력해 면접 화면까지 진행한 AppTest."""
    at = AppTest.from_file(APP, default_timeout=15).run()
    assert not at.exception
    at.text_input(key="intake_role").set_value("IT 기술영업")
    _submit_button(at).click().run()
    assert not at.exception
    return at


def test_intake_requires_role():
    at = AppTest.from_file(APP, default_timeout=15).run()
    _submit_button(at).click().run()
    assert at.error
    assert at.session_state["stage"] == "intake"


def test_text_answer_confirm_once_then_follow_up_and_results():
    at = _start_interview()
    assert at.session_state["stage"] == "interview"
    assert any("Q01" in s.value for s in at.subheader)

    # 마이크를 쓰지 않는 경우: 텍스트로 답하기
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("저는 고객의 말을 먼저 듣습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not at.exception
    assert at.success

    gateway = at.session_state["gateway"]
    assert len(gateway.list_answers()) == 1
    at.run()  # 확정 후 재실행해도 다시 저장되지 않는다
    assert len(gateway.list_answers()) == 1

    # 꼬리질문이 나타나고 따로 확정할 수 있다
    assert any("꼬리질문" in s.value for s in at.subheader)
    base_id = gateway.list_answers()[0].answer_id
    prefix = f"ans_{base_id}_fu_v0"
    at.button(key=f"skip_{base_id}").click().run()
    at.button(key="iv_prev").click().run()
    at.button(key=f"resume_{base_id}").click().run()
    assert gateway.get_result().completed_questions == 0
    at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
    at.text_area(key=f"{prefix}_typed").set_value("시연 일정표를 직접 만들었습니다.").run()
    at.button(key=f"{prefix}_confirm").click().run()
    assert len(gateway.list_answers()) == 2
    assert any("문항 완료" in msg.value for msg in at.success)

    # 중간 종료 → 결과 화면
    at.button(key="iv_finish").click().run()
    assert not at.exception
    assert at.session_state["stage"] == "results"
    assert at.metric[0].value == "1 / 10"


def test_voice_answer_is_transcribed_and_editable():
    at = _start_interview()
    at.audio_input(key="ans_Q01_v0_audio").upload("answer.wav", make_wav(2.0)).run()
    assert not at.exception
    assert at.text_area(key="ans_Q01_v0_edit").value == FAKE_TRANSCRIPT

    at.text_area(key="ans_Q01_v0_edit").set_value("저는 고객 문의를 응대했습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    answer = at.session_state["gateway"].list_answers()[0]
    assert answer.raw_transcript == FAKE_TRANSCRIPT  # 원본 전사는 보존
    assert answer.confirmed_text == "저는 고객 문의를 응대했습니다."
    assert answer.duration_seconds == 2
    assert answer.clip_id in at.session_state["clip_store"]


def test_unconfirmed_input_survives_question_navigation():
    """검토 1번 회귀: 확정 전 문항을 옮겼다 돌아와도 수정 중인 전사와 답변 방식이 유지된다."""
    at = _start_interview()
    at.audio_input(key="ans_Q01_v0_audio").upload("answer.wav", make_wav(1.0)).run()
    at.text_area(key="ans_Q01_v0_edit").set_value("수정 중인 문장").run()
    assert not at.get("audio")  # 녹음 위젯에 값이 있을 때는 따로 재생 칸을 두지 않는다
    at.button(key="iv_next").click().run()
    at.button(key="iv_prev").click().run()
    assert at.text_area(key="ans_Q01_v0_edit").value == "수정 중인 문장"
    # 2차 검토 3번 회귀: 녹음 위젯은 비지만 보관한 녹음을 다시 들을 수 있다
    assert len(at.get("audio")) == 1

    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("입력 중").run()
    at.button(key="iv_next").click().run()
    at.button(key="iv_prev").click().run()
    assert at.segmented_control(key="ans_Q01_v0_mode").value == "text"
    assert at.text_area(key="ans_Q01_v0_typed").value == "입력 중"


def test_results_hide_single_phrase_and_do_not_mark_follow_up_as_previous():
    """검토 2·3번 회귀: 1회 나온 표현은 반복으로 보이지 않고, 꼬리질문 답변은 '이전 시도'가 아니다."""
    at = _start_interview()
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("저는 일단 고객의 말을 듣습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    base_id = at.session_state["gateway"].list_answers()[0].answer_id
    prefix = f"ans_{base_id}_fu_v0"
    at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
    at.text_area(key=f"{prefix}_typed").set_value("일정표를 만들었습니다.").run()
    at.button(key=f"{prefix}_confirm").click().run()
    at.button(key="iv_finish").click().run()

    assert not at.exception
    assert not at.table  # "저는 일단" 1회 → 반복 표현 표 없음
    captions = [c.value for c in at.caption]
    assert "반복된 표현이 없습니다." in captions
    assert not any("이전 시도" in c for c in captions)


def test_sidebar_shows_configured_transcribe_model(monkeypatch):
    """검토 4번 회귀: 설정한 전사 모델 이름을 사이드바에 그대로 보여 준다(전사 API는 호출하지 않음)."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
    at = AppTest.from_file(APP, default_timeout=15).run()
    assert any(c.value == "전사: OpenAI gpt-4o-mini-transcribe" for c in at.sidebar.caption)


def test_retry_transcription_uses_preserved_audio_after_navigation():
    """3차 검토 회귀: 전사 실패 → 문항 이동 후 복귀(녹음 위젯 비어 있음) → '전사 다시 시도'가 보관한 녹음으로 전사한다.

    출처: data-contract.md "전사가 실패하면 클립과 질문 번호를 보존하고 해당 단계만 재시도한다."
    관련 함수: ui.answer_input._on_retry_transcription(), _transcribe_if_new()
    """
    from unittest.mock import patch

    from services.speech import TranscriptionError

    def fail(self, audio, *, filename="answer.wav"):
        raise TranscriptionError("network down")

    at = _start_interview()
    with patch("services.speech.FakeTranscriber.transcribe", fail):
        at.audio_input(key="ans_Q01_v0_audio").upload("answer.wav", make_wav(2.0)).run()
    assert at.error
    at.button(key="iv_next").click().run()
    at.button(key="iv_prev").click().run()

    calls = []
    original = __import__("services.speech", fromlist=["FakeTranscriber"]).FakeTranscriber.transcribe

    def counting(self, audio, *, filename="answer.wav"):
        calls.append(len(audio))
        return original(self, audio, filename=filename)

    with patch("services.speech.FakeTranscriber.transcribe", counting):
        at.button(key="ans_Q01_v0_retry_stt").click().run()
        assert not at.error
        assert at.text_area(key="ans_Q01_v0_edit").value == FAKE_TRANSCRIPT
        assert at.session_state["ans_Q01_v0_seconds"] == 2.0
        at.run()  # 재실행해도 같은 녹음을 다시 전사하지 않는다
    assert len(calls) == 1

def test_second_follow_up_completion_and_retry_isolation():
    at = _start_interview()
    at.button(key="iv_next").click().run()
    gateway = at.session_state["gateway"]

    def confirm(prefix, message):
        at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
        at.text_area(key=f"{prefix}_typed").set_value(message).run()
        at.button(key=f"{prefix}_confirm").click().run()
        assert not at.exception
        return gateway.list_answers()[-1].answer_id

    base = confirm("ans_Q02_v0", "고객 문제를 해결하고 싶습니다.")
    first = confirm(f"ans_{base}_fu_v0", "제품을 비교했습니다.")
    assert gateway.get_result().completed_questions == 0
    confirm(f"ans_{first}_fu_v0", "고객의 선택을 확인했습니다.")
    assert gateway.get_result().selected_answer_ids == (base,)

    at.button(key="ans_Q02_v0_retry").click().run()
    retry = confirm("ans_Q02_v1", "새 지원 동기입니다.")
    assert retry != base
    at.button(key=f"skip_{retry}").click().run()
    assert gateway.get_result().selected_answer_ids == (base,)


def test_self_intro_card_on_interview_and_results():
    """1분 자기소개 전용 표시: 면접 화면 강조 카드 → 확정 후 시간 안내(첫 문장 표시 없음) → 결과 화면 카드.

    출처: 개발계획서 1쪽 "2 질문 준비"·"4 문항별 코칭", 2쪽 "문항별 결과 예시".
    대상 함수: ui.interview._render_intro_header(question) / _render_intro_check(answer) → 화면,
              ui.results._render_intro_card(...) → 화면. 입력은 직무 "IT 기술영업"과 Q01 텍스트 답변.
    """
    at = _start_interview()
    assert any("권장 60초" in m.value for m in at.markdown)  # st.badge는 AppTest에서 markdown(:blue-badge[…])으로 보인다
    assert "지원 직무와 강점을 담아 1분 안에 소개해 보세요." in [c.value for c in at.caption]

    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("저는 고객의 말을 먼저 듣습니다. 매장에서 일했습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not any("첫 문장" in m.value for m in at.markdown)  # 첫 문장 표시는 제거(동욱님 요청, 2026-12-08)
    assert "텍스트 답변 · 시간 측정 없음" in [c.value for c in at.caption]

    # 다른 문항에는 1분 자기소개 배지가 없다
    at.button(key="iv_next").click().run()
    assert not any("권장 60초" in m.value for m in at.markdown)

    at.button(key="iv_finish").click().run()
    assert not at.exception
    card = at.get_by_key(f"res_card_{at.session_state['gateway'].list_answers()[0].answer_id}")
    assert card.markdown[0].value == "**Q01 · 1분 자기소개**"
    assert card.caption[0].value == "0초 · 텍스트 · 집계 제외 · 권장 60초 · IT 기술영업"
    # 1분 자기소개 답변은 한 번만 나온다(다른 답변 카드와 같은 형태, 중복 없음)
    assert sum(m.value == "**Q01 · 1분 자기소개**" for m in at.markdown) == 1


def test_sidebar_shows_question_and_follow_up_position_instead_of_session_id():
    """사이드바 위치 표시: 회차 UUID 대신 "질문 - 몇 번째 꼬리질문"을 보여 준다(동욱님 요청, 2026-12-08).

    대상 함수: ui.interview.render_interview(...) → 위치 라벨, app.py 사이드바 표시.
    입력 흐름: Q01 기본 답변 확정 → 꼬리질문 1 건너뛰기 → Q01로 돌아오기. 출력: 단계별 사이드바 캡션.
    """
    at = _start_interview()
    captions = [c.value for c in at.sidebar.caption]
    assert "현재 Q01 - 기본 질문" in captions
    assert "IT 기술영업" in captions
    assert not any(at.session_state["session_id"] in c for c in captions)

    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("저는 고객의 말을 먼저 듣습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert "현재 Q01 - 꼬리질문 1" in [c.value for c in at.sidebar.caption]

    base_id = at.session_state["gateway"].list_answers()[0].answer_id
    at.button(key=f"skip_{base_id}").click().run()
    assert "현재 Q02 - 기본 질문" in [c.value for c in at.sidebar.caption]
    at.button(key="iv_prev").click().run()
    assert "현재 Q01 - 꼬리질문 1 (보류)" in [c.value for c in at.sidebar.caption]

    # 이어 답하기 → 꼬리질문 1 확정 → 샘플에서 Q01은 첫 꼬리 답변이 충분하면 완료
    at.button(key=f"resume_{base_id}").click().run()
    prefix = f"ans_{base_id}_fu_v0"
    at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
    at.text_area(key=f"{prefix}_typed").set_value("시연 일정표를 직접 만들었습니다.").run()
    at.button(key=f"{prefix}_confirm").click().run()
    assert "현재 Q01 - 완료" in [c.value for c in at.sidebar.caption]


SAMPLE_NOTICE = "샘플 질문으로 연습 중입니다."
"""꼬리질문 카드 아래 샘플 안내 문구(ui.interview.render_interview, sample_notice=True일 때만)."""


class _NonSampleGateway(SampleSessionGateway):
    """샘플이 아닌 질문 출처(PDF·B 연동)를 흉내 내는 테스트용 게이트웨이. 질문 흐름은 샘플과 같고 안내 속성만 끈다."""

    uses_sample_questions = False


def _confirm_q01_text(at: AppTest) -> None:
    """입력: 면접 화면의 AppTest / 출력: 없음(Q01 기본 답변을 텍스트로 확정해 꼬리질문 1을 띄운다)."""
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("저는 고객의 말을 먼저 듣습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not at.exception
    assert any("꼬리질문 1" in s.value for s in at.subheader)


def test_follow_up_shows_sample_notice_in_sample_mode():
    """PR #8 리뷰 1번: 샘플 게이트웨이(uses_sample_questions=True)면 꼬리질문 카드에 샘플 안내가 보인다.

    대상 함수: app.py → ui.interview.render_interview(sample_notice=True).
    입력 흐름: 기본 SampleSessionGateway로 Q01 기본 답변 확정. 출력: 화면 캡션에 SAMPLE_NOTICE 포함.
    """
    at = _start_interview()
    _confirm_q01_text(at)
    assert SAMPLE_NOTICE in [c.value for c in at.caption]


def test_follow_up_hides_sample_notice_for_non_sample_gateway():
    """PR #8 리뷰 1번: PDF·B 연동처럼 샘플이 아닌 게이트웨이면 꼬리질문 카드에 샘플 안내가 없다.

    대상 함수: app.py → getattr(gateway, "uses_sample_questions", False) → render_interview(sample_notice=False).
    입력 흐름: 앱 시작 전 session_state["gateway"]를 _NonSampleGateway로 바꾸고 Q01 기본 답변 확정.
    출력: 화면 캡션에 SAMPLE_NOTICE 없음.
    """
    at = AppTest.from_file(APP, default_timeout=15)
    at.session_state["gateway"] = _NonSampleGateway()
    at.run()
    at.text_input(key="intake_role").set_value("IT 기술영업")
    _submit_button(at).click().run()
    _confirm_q01_text(at)
    assert SAMPLE_NOTICE not in [c.value for c in at.caption]


UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-")
"""D가 발급하는 uuid4 ID의 앞부분. 화면 어디에도 이 형식이 보이면 안 된다(동욱님 요청, 2026-12-08)."""


def test_results_show_follow_up_order_instead_of_uuid():
    """결과 화면 꼬리 답변 제목: UUID 대신 "Q02 - 꼬리질문 1/2".

    원인: core.session.InterviewSession.add_follow_up()이 꼬리질문 question_id를 uuid4()로 발급한다.
    대상 함수: ui.results.answer_labels(answers, topics) → answer_id별 표시 이름, render_results() → 화면.
    입력 흐름: Q02 기본 답변 → 꼬리질문 1 → 꼬리질문 2 확정 → 면접 종료. 출력: 카드 제목과 화면 문자열.
    """
    at = _start_interview()
    at.button(key="iv_next").click().run()
    gateway = at.session_state["gateway"]

    def confirm(prefix, message):
        """입력: 답변 입력 키 접두어, 확정할 문장 / 출력: 방금 확정한 answer_id(텍스트 모드로 입력·확정)."""
        at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
        at.text_area(key=f"{prefix}_typed").set_value(message).run()
        at.button(key=f"{prefix}_confirm").click().run()
        return gateway.list_answers()[-1].answer_id

    base = confirm("ans_Q02_v0", "고객 문제를 해결하고 싶습니다.")
    first = confirm(f"ans_{base}_fu_v0", "제품을 비교했습니다.")
    confirm(f"ans_{first}_fu_v0", "고객의 선택을 확인했습니다.")
    assert any(UUID_PATTERN.search(a.question_id) for a in gateway.list_answers())  # 데이터의 ID는 그대로

    at.button(key="iv_finish").click().run()
    assert not at.exception
    titles = [m.value for m in at.markdown]
    assert "**Q02 · 지원 동기**" in titles
    assert "**Q02 - 꼬리질문 1**" in titles
    assert "**Q02 - 꼬리질문 2**" in titles
    shown = [e.value for e in [*at.markdown, *at.caption, *at.subheader, *at.info]]
    assert not any(UUID_PATTERN.search(str(v)) for v in shown)


def test_repeated_phrase_table_shows_follow_up_order_instead_of_uuid():
    """반복 표현 표 "문항" 칸에도 꼬리질문 UUID가 보이지 않는다(통합 브랜치 반영 후 회귀, 2026-12-09).

    배경: D 집계가 선택된 시도의 꼬리답변 발화까지 세고, 그 질문 ID(uuid4)를 question_ids에 담는다.
    대상 함수: ui.results.phrase_question_labels(question_ids, answers, topics) → render_results() 반복 표현 표.
    입력 흐름: Q02 기본 → 꼬리1 → 꼬리2를 모두 음성으로 확정(고정 전사에 "저는 일단" 2회씩) → 면접 종료.
    출력: 표의 "문항" 칸 = "Q02, Q02 - 꼬리질문 1, Q02 - 꼬리질문 2", UUID 형식 없음.
    """
    at = _start_interview()
    at.button(key="iv_next").click().run()
    gateway = at.session_state["gateway"]

    def confirm_voice(prefix):
        """입력: 답변 입력 키 접두어 / 출력: 방금 확정한 answer_id(녹음 업로드 → 고정 전사 → 확정)."""
        at.audio_input(key=f"{prefix}_audio").upload("answer.wav", make_wav(2.0)).run()
        at.button(key=f"{prefix}_confirm").click().run()
        assert not at.exception
        return gateway.list_answers()[-1].answer_id

    base = confirm_voice("ans_Q02_v0")
    first = confirm_voice(f"ans_{base}_fu_v0")
    confirm_voice(f"ans_{first}_fu_v0")
    at.button(key="iv_finish").click().run()
    assert not at.exception

    rows = at.table[0].value
    cell = str(rows.iloc[0]["문항"])
    assert cell == "Q02, Q02 - 꼬리질문 1, Q02 - 꼬리질문 2"
    assert not UUID_PATTERN.search(rows.to_string())


def test_results_layout_order():
    """결과 화면 배치: 답변별 기록(1분 자기소개 카드 → 나머지 답변) → 여러 답변에서 반복된 표현(하단).

    출처: 동욱님 요청(2026-12-08) "1분 자기소개도 답변별 기록으로 이동, 반복된 표현은 하단".
    대상 함수: ui.results.render_results(...) → 화면. 입력 흐름: Q01·Q02 기본 답변(텍스트) → 면접 종료.
    출력: main 영역의 subheader 순서와 Q02 카드 위치.
    """
    at = _start_interview()
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("저는 고객의 말을 먼저 듣습니다.").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    at.button(key="iv_next").click().run()
    at.segmented_control(key="ans_Q02_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q02_v0_typed").set_value("고객 문제를 해결하고 싶습니다.").run()
    at.button(key="ans_Q02_v0_confirm").click().run()
    at.button(key="iv_finish").click().run()
    assert not at.exception

    assert [s.value for s in at.main.subheader] == ["답변별 기록", "여러 답변에서 반복된 표현"]
    # 트리 순서: 답변별 기록 → Q01 1분 자기소개 카드 → Q02 카드 → 반복 표현 (카드는 모두 같은 굵은 제목 형태)
    order = [e.value for e in at.main if getattr(e, "type", "") in ("subheader", "markdown")]
    assert (order.index("답변별 기록") < order.index("**Q01 · 1분 자기소개**")
            < order.index("**Q02 · 지원 동기**") < order.index("여러 답변에서 반복된 표현"))
    assert not at.expander  # 다시 답한 문항이 없으면 "이전 시도 보기" 창도 없다


def test_results_show_latest_attempt_only_and_previous_in_expander():
    """다시 답하기: 텍스트 확정 → 다시 답하기 → 음성 확정 → 결과 본문에는 음성 답변 하나, 이전 텍스트 답변은 접힌 창에.

    출처: 동욱님 요청(2026-12-09) "출력 시 최근에 입력한 하나만", "저장 위치 안내 창".
    대상 함수: ui.results.render_results(...) → split_attempts()·_render_previous_attempts() → 화면.
    입력 흐름: Q01 텍스트 "d" 확정 → 다시 답하기 → 음성 녹음 확정 → 면접 종료.
    출력: Q01 본문 카드 1개(음성), "이전 시도 1건 보기" expander 안에 텍스트 답변 카드.
    """
    at = _start_interview()
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("d").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    at.button(key="ans_Q01_v0_retry").click().run()
    at.audio_input(key="ans_Q01_v1_audio").upload("answer.wav", make_wav(1.0)).run()
    at.button(key="ans_Q01_v1_confirm").click().run()
    old, new = at.session_state["gateway"].list_answers()  # D에는 두 시도 모두 저장된다
    at.button(key="iv_finish").click().run()
    assert not at.exception

    assert sum(m.value == "**Q01 · 1분 자기소개**" for m in at.main.markdown) == 2  # 본문 1 + 이전 시도 창 1
    expander = at.expander[0]
    assert expander.label == "이전 시도 1건 보기"
    assert any(c.value == PREVIOUS_ATTEMPTS_NOTICE for c in expander.caption)
    assert at.get_by_key(f"res_card_{new.answer_id}").caption[0].value.startswith("1초 · 음성")
    old_card = expander.get_by_key(f"res_card_{old.answer_id}")
    assert old_card.caption[0].value == "0초 · 텍스트 · 집계 제외"


def test_results_keep_counted_previous_attempt_visible_after_unfinished_retry():
    """리뷰(2026-12-09) 1·2·3번 회귀: 완료한 Q02를 다시 답하다 멈추면 D는 이전 완료 시도를 집계한다.

    출처: data-contract "결과 D → C"(기본 문항별 최신 완료 시도), core.session.InterviewSession.get_result().
    대상 함수: ui.results.render_results(...) → split_attempts()·is_excluded()·_render_previous_attempts() → 화면.
    입력 흐름: Q02 기본 → 꼬리1 → 꼬리2 확정(완료) → 다시 답하기 → 새 기본만 확정 → 면접 종료.
    출력: 본문 새 Q02 카드 캡션 "집계 제외" + 아래 줄 COUNTED_ELSEWHERE_NOTE, 이전 시도 창의 이전 Q02 기본 카드 "집계 반영",
          꼬리 카드에는 집계 표시 없음.
    """
    at = _start_interview()
    at.button(key="iv_next").click().run()
    gateway = at.session_state["gateway"]

    def confirm(prefix, message):
        """입력: 답변 입력 키 접두어, 확정할 문장 / 출력: 방금 확정한 answer_id(텍스트 모드로 입력·확정)."""
        at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
        at.text_area(key=f"{prefix}_typed").set_value(message).run()
        at.button(key=f"{prefix}_confirm").click().run()
        return gateway.list_answers()[-1].answer_id

    base = confirm("ans_Q02_v0", "고객 문제를 해결하고 싶습니다.")
    first = confirm(f"ans_{base}_fu_v0", "제품을 비교했습니다.")
    second = confirm(f"ans_{first}_fu_v0", "고객의 선택을 확인했습니다.")
    at.button(key="ans_Q02_v0_retry").click().run()
    retry = confirm("ans_Q02_v1", "새 지원 동기입니다.")
    assert gateway.get_result().selected_answer_ids == (base,)  # D는 이전 완료 시도를 집계한다

    at.button(key="iv_finish").click().run()
    assert not at.exception
    assert at.metric[0].value == "1 / 10"
    # 재리뷰 1번·3차 리뷰 3번: 본문 카드가 별도 줄로 집계된 이전 시도를 가리킨다
    # (창 펼침은 test_results.py::test_previous_window_passes_expanded_to_expander에서 검사)
    card = at.get_by_key(f"res_card_{retry}")
    assert [c.value for c in card.caption[:2]] == ["0초 · 텍스트 · 집계 제외", COUNTED_ELSEWHERE_NOTE]

    expander = at.expander[0]
    assert expander.label == "이전 시도 1건 보기"  # 이전 시도 1번(기본 1 + 꼬리 2) → 꼬리 답변은 세지 않는다
    assert any(c.value == PREVIOUS_ATTEMPTS_NOTICE for c in expander.caption)
    assert expander.get_by_key(f"res_card_{base}").caption[0].value == "0초 · 텍스트 · 집계 반영"
    for follow_up in (first, second):
        assert expander.get_by_key(f"res_card_{follow_up}").caption[0].value == "0초 · 텍스트"


def test_intro_card_points_to_counted_previous_attempt_after_unfinished_retry():
    """3차 리뷰(2026-12-09) 2번: 1분 자기소개 카드(별도 경로 _render_intro_card)도 집계된 이전 시도를 안내한다.

    출처: data-contract "결과 D → C"(기본 문항별 최신 완료 시도), 동욱님 결정(2026-12-09) "본문은 최근 시도".
    대상 함수: ui.results.render_results(...) → latest_intro_answer()·count_status()·counted_elsewhere_note()
              → _render_intro_card(status=, note=) → 화면.
    입력 흐름: Q01 기본 → 꼬리1 확정(샘플에서 충분하면 완료) → 다시 답하기 → 새 기본만 확정 → 면접 종료.
    출력: 본문 Q01 카드는 새 답변, 캡션 "0초 · 텍스트 · 집계 제외 · 권장 60초 · IT 기술영업" + 아래 줄 안내,
          이전 시도 창의 이전 Q01 기본 카드 "집계 반영".
    """
    at = _start_interview()
    gateway = at.session_state["gateway"]

    def confirm(prefix, message):
        """입력: 답변 입력 키 접두어, 확정할 문장 / 출력: 방금 확정한 answer_id(텍스트 모드로 입력·확정)."""
        at.segmented_control(key=f"{prefix}_mode").set_value("text").run()
        at.text_area(key=f"{prefix}_typed").set_value(message).run()
        at.button(key=f"{prefix}_confirm").click().run()
        return gateway.list_answers()[-1].answer_id

    base = confirm("ans_Q01_v0", "저는 고객의 말을 먼저 듣습니다.")
    confirm(f"ans_{base}_fu_v0", "시연 일정표를 직접 만들었습니다.")
    assert gateway.get_result().selected_answer_ids == (base,)  # Q01 완료
    at.button(key="ans_Q01_v0_retry").click().run()
    retry = confirm("ans_Q01_v1", "새 자기소개입니다.")

    at.button(key="iv_finish").click().run()
    assert not at.exception
    card = at.get_by_key(f"res_card_{retry}")
    assert card.markdown[0].value == "**Q01 · 1분 자기소개**"
    assert [c.value for c in card.caption[:2]] == ["0초 · 텍스트 · 집계 제외 · 권장 60초 · IT 기술영업",
                                                    COUNTED_ELSEWHERE_NOTE]
    assert at.expander[0].get_by_key(f"res_card_{base}").caption[0].value.startswith("0초 · 텍스트 · 집계 반영")
