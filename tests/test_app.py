"""app.py 화면 흐름 테스트(streamlit.testing.v1.AppTest, 브라우저 없이 실행).

출처:
- Streamlit 1.68 번들 문서 references/testing.md — AppTest, audio_input.upload(".wav")
- 분담표 C 인수 조건 — 기본·꼬리 답변 녹음·수정·확정, 마이크 거부 시 텍스트 입력
- 분담표 D — 확정 버튼을 두 번 눌러도 한 번만 저장, 중간 종료
대상 흐름: render_intake() → render_interview() → render_answer_input() → render_results()
"""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from services.speech import FAKE_TRANSCRIPT
from tests.helpers import make_wav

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
