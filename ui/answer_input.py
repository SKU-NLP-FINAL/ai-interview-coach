"""답변 한 건 입력 컴포넌트: 녹음(또는 텍스트) → 전사 → 교정 → 확정.

출처:
- 분담표 C 인수 조건 "고정 질문으로 기본·꼬리 답변을 각각 녹음하고 수정·확정한다.
  마이크 거부 시 텍스트 입력으로 진행한다."
- 분담표 D "확정 버튼을 두 번 눌러도 같은 질문을 두 번 추가하지 않는다."
- data-contract.md "재연습과 실패 처리" — 다시 답하면 question_id 유지 + 새 attempt_id·answer_id,
  전사가 실패하면 클립과 질문 번호를 보존하고 해당 단계만 재시도.

세션 상태 키는 모두 key_prefix와 시도 번호(ver)로 묶어, 같은 화면에 여러 답변 입력이 있어도 섞이지 않게 한다.
확정 전 입력(답변 방식, 전사 수정, 텍스트 입력)은 persist_state="page"로 문항 이동 후에도 유지한다.
st.audio_input은 persist_state를 지원하지 않으므로 녹음 바이트(_audio_bytes)와 원본 전사(_raw)를 따로 보관한다.
"""

from __future__ import annotations

import hashlib
from collections.abc import MutableMapping

import streamlit as st
from requests import HTTPError, RequestException

from services.speech import Transcriber, TranscriptionError
from ui.models import ConfirmedAnswer, InputMode, Question, make_confirmed_answer
from ui.ports import AnswerRecorder, AudioUploader

MODE_LABELS: dict[InputMode, str] = {
    "voice": ":material/mic: 음성으로 답하기",
    "text": ":material/keyboard: 텍스트로 답하기",
}


def _attempt_key(key_prefix: str) -> str:
    """입력: key_prefix / 출력: 현재 시도의 상태 키 접두어(예: "ans_Q01_v0")."""
    version = st.session_state.setdefault(f"{key_prefix}_ver", 0)
    return f"{key_prefix}_v{version}"


def _selected_mode(k: str) -> InputMode:
    """입력: 시도 키 / 출력: 선택한 입력 방식. 선택을 해제했으면 기본값 "voice"."""
    return st.session_state.get(f"{k}_mode") or "voice"


def _on_retry_transcription(k: str) -> None:
    """[콜백] 전사 다시 시도: 저장한 오디오 해시만 지워 다음 실행에서 같은 녹음을 다시 전사한다.

    녹음 위젯이 비어 있어도(문항 이동 후) render_answer_input()이 보관한 _audio_bytes로 다시 전사한다.

    입력: k — 시도 키 / 출력: 없음(세션 상태 변경)
    """
    st.session_state.pop(f"{k}_digest", None)


def error_detail(exc: Exception) -> str:
    """HTTPError 응답 JSON의 detail을 꺼내거나 예외 메시지를 반환한다."""
    if isinstance(exc, HTTPError) and exc.response is not None:
        try:
            payload = exc.response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("detail"), str) and payload["detail"].strip():
            return payload["detail"]
    return str(exc)


def _on_new_attempt(key_prefix: str) -> None:
    """[콜백] 다시 답하기: 시도 번호를 올려 새 위젯·새 ID로 다시 답하게 한다. 이전 답변은 D에 남는다.

    입력: key_prefix / 출력: 없음(세션 상태 변경)
    """
    st.session_state[f"{key_prefix}_ver"] = st.session_state.get(f"{key_prefix}_ver", 0) + 1


def _on_confirm(
    k: str,
    question: Question,
    recorder: AnswerRecorder,
    clip_store: MutableMapping[str, bytes],
    uploader: AudioUploader | None = None,
) -> None:
    """[콜백] 확정: 확정 답변을 만들어 D에 한 번만 제출한다.

    입력:
        k: 시도 키
        question: 답한 질문
        recorder: AnswerRecorder(issue_ids, submit_answer) 구현
        clip_store: clip_id → 녹음 바이트 저장소(결과 화면 재생용, st.session_state 안의 dict)
        uploader: 선택적 AudioUploader(로그인 보관 모드에서 WAV 업로드)
    출력: 없음. 성공 시 st.session_state[f"{k}_answer"]에 ConfirmedAnswer 저장.
    중복 방지: 이미 확정한 시도면 바로 반환하고, ID는 시도마다 한 번만 발급해 재사용한다.
    """
    state = st.session_state
    if state.get(f"{k}_answer") is not None:
        return
    mode = _selected_mode(k)
    if mode == "voice":
        if f"{k}_audio_bytes" not in state:
            state[f"{k}_missing_audio"] = True
            return
        raw = state.get(f"{k}_raw", "")
        confirmed = state.get(f"{k}_edit", "")
        seconds = state.get(f"{k}_seconds", 0.0)
    else:
        raw = confirmed = state.get(f"{k}_typed", "")
        seconds = 0.0
    if not confirmed.strip():
        state[f"{k}_empty"] = True
        return

    try:
        ids = state.get(f"{k}_ids")
        if ids is None:
            ids = recorder.issue_ids(question.question_id)
            state[f"{k}_ids"] = ids
        clip_id = f"CL-{ids.answer_id}" if mode == "voice" else None
        answer = make_confirmed_answer(
            question=question,
            ids=ids,
            input_mode=mode,
            raw_transcript=raw,
            confirmed_text=confirmed,
            audio_seconds=seconds,
            clip_id=clip_id,
        )
        recorder.submit_answer(answer)  # 같은 answer_id 재제출은 D가 무시한다
    except (ValueError, RequestException) as exc:
        if isinstance(exc, HTTPError) and exc.response is not None and exc.response.status_code == 401 and getattr(recorder, "token", None):
            state.clear()
            return
        state[f"{k}_confirm_error"] = error_detail(exc)
        return
    if clip_id is not None and f"{k}_audio_bytes" in state:
        data = state[f"{k}_audio_bytes"]
        if uploader is not None:
            try:
                uploader.upload_audio(ids.answer_id, data)
            except HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status == 401 and getattr(uploader, "token", None):
                    state.clear()
                    return
                state[f"{k}_pending_upload"] = (answer, data, status)
                return
            except RequestException:
                state[f"{k}_pending_upload"] = (answer, data, None)
                return
        clip_store[clip_id] = data
    state[f"{k}_answer"] = answer


def _transcribe_if_new(k: str, audio: bytes, transcriber: Transcriber) -> None:
    """새 녹음일 때만 전사한다(재실행마다 API를 다시 부르지 않도록).

    입력: k — 시도 키, audio — WAV 바이트, transcriber — Transcriber 구현
    출력: 없음. 세션 상태에 _raw, _seconds, _edit(교정 칸 초기값), _audio_bytes, _error 저장.
    """
    state = st.session_state
    digest = hashlib.sha256(audio).hexdigest()
    if state.get(f"{k}_digest") == digest:
        return
    state[f"{k}_digest"] = digest
    state[f"{k}_audio_bytes"] = audio  # 전사가 실패해도 클립은 보존한다
    try:
        with st.spinner("전사하는 중…"):
            transcript = transcriber.transcribe(audio)
    except TranscriptionError as exc:
        state[f"{k}_error"] = str(exc)
        return
    state.pop(f"{k}_error", None)
    state[f"{k}_raw"] = transcript.raw_text
    state[f"{k}_seconds"] = transcript.audio_seconds
    state[f"{k}_edit"] = transcript.raw_text  # 교정 칸을 원본 전사로 채운다(위젯 생성 전이라 안전)


def render_answer_input(
    question: Question,
    recorder: AnswerRecorder,
    transcriber: Transcriber,
    clip_store: MutableMapping[str, bytes],
    *,
    key_prefix: str,
    uploader: AudioUploader | None = None,
) -> ConfirmedAnswer | None:
    """질문 하나에 대한 답변 입력 UI를 그린다.

    입력:
        question: 답할 질문(기본 또는 꼬리질문)
        recorder: AnswerRecorder 구현(D 연동)
        transcriber: Transcriber 구현(services.speech)
        clip_store: clip_id → 녹음 바이트 저장소
        key_prefix: 화면 안에서 유일한 키 접두어(예: "ans_Q01")
        uploader: 선택적 AudioUploader 구현(보관 모드에서 녹음 업로드)
    출력: 현재 시도에서 확정한 ConfirmedAnswer, 아직 확정 전이면 None
    """
    k = _attempt_key(key_prefix)
    state = st.session_state
    answer: ConfirmedAnswer | None = state.get(f"{k}_answer")

    pending = state.get(f"{k}_pending_upload")
    if pending:
        saved, data, err_status = pending
        if err_status == 409:
            st.error("이미 종료된 회차이거나 다른 녹음이 저장되어 업로드할 수 없습니다.")
            return None
        if err_status == 404:
            st.error("서버에서 회차 또는 음성 답변 정보를 찾을 수 없습니다.")
            return None
        st.warning("답변은 저장됐지만 녹음 전송을 확인하지 못했습니다.")
        if st.button("녹음 다시 전송", key=f"{k}_retry_upload"):
            try:
                if uploader is None:
                    raise RequestException("녹음 업로더가 설정되지 않았습니다.")
                uploader.upload_audio(saved.answer_id, data)
            except HTTPError as exc:
                next_status = exc.response.status_code if exc.response is not None else None
                if next_status == 401 and getattr(uploader, "token", None):
                    state.clear()
                    st.rerun()
                state[f"{k}_pending_upload"] = (saved, data, next_status)
                st.rerun()
            except RequestException:
                st.error("녹음 전송에 실패했습니다. 연결을 확인하세요.")
            else:
                clip_store[saved.clip_id] = data
                state[f"{k}_answer"] = saved
                del state[f"{k}_pending_upload"]
                st.rerun()
        return None
    ids = state.get(f"{k}_ids")
    if ids and ids.practice_goal:
        goal = ids.practice_goal
        st.info(f"이번 연습 목표 · {goal['goal_text']}")
        for criterion in goal["criteria"]:
            st.write("• " + criterion["text"])
    if answer is not None:
        st.success(answer.confirmed_text, title="답변을 확정했습니다", icon=":material/check_circle:")
        if question.follow_up_of is None:
            st.button(
                "다시 답하기",
                key=f"{k}_retry",
                icon=":material/replay:",
                on_click=_on_new_attempt,
                args=(key_prefix,),
            )
        return answer

    mode = st.segmented_control(
        "답변 방식",
        options=list(MODE_LABELS),
        format_func=MODE_LABELS.get,
        default="voice",
        required=True,
        key=f"{k}_mode",
        help="마이크를 허용하지 않았거나 쓸 수 없으면 텍스트로 답하세요.",
        # 확정 전에 다른 문항으로 갔다 와도 선택을 유지한다(위젯이 안 그려지면 값이 지워지는 기본 동작 방지).
        # 출처: Streamlit 1.68 번들 문서 references/session-state.md "persist_state"
        persist_state="page",
    ) or "voice"

    if mode == "voice":
        recording = st.audio_input("답변 녹음", key=f"{k}_audio")
        # 녹음 위젯이 비어 있으면(문항 이동 후 복귀) 보관한 녹음을 쓴다. 같은 녹음은 해시가 같아 다시 전사하지 않고,
        # '전사 다시 시도'(_on_retry_transcription)가 해시를 지웠을 때만 보관한 녹음으로 다시 전사한다.
        # 출처: data-contract.md "전사가 실패하면 클립과 질문 번호를 보존하고 해당 단계만 재시도한다."
        audio = recording.getvalue() if recording is not None else state.get(f"{k}_audio_bytes")
        if audio is not None:
            _transcribe_if_new(k, audio, transcriber)
        if recording is None and f"{k}_audio_bytes" in state:
            # 문항을 옮겼다 돌아오면 st.audio_input은 비지만(persist_state 미지원) 보관한 녹음은 다시 들을 수 있게 한다.
            # 입력: st.session_state[f"{k}_audio_bytes"](WAV 바이트) / 출력: 재생 위젯. 새로 녹음하면 이 녹음을 대신한다.
            st.caption("저장된 녹음 — 새로 녹음하면 바뀝니다.")
            st.audio(
                state[f"{k}_audio_bytes"],
                format="audio/wav",
                alt=f"{question.question_id} 확정 전 답변 녹음 (원본 전사는 아래에 표시)",
            )
        if state.get(f"{k}_error"):
            st.error(
                f"녹음은 보존했습니다. 다시 시도해 주세요. ({state[f'{k}_error']})",
                title="전사에 실패했습니다",
            )
            st.button(
                "전사 다시 시도",
                key=f"{k}_retry_stt",
                icon=":material/refresh:",
                on_click=_on_retry_transcription,
                args=(k,),
            )
            return None
        if f"{k}_raw" not in state:
            st.caption("녹음을 마치면 원본 전사가 아래에 나타납니다.")
            return None
        st.badge("전사 확인 · 내용을 수정한 뒤 확정하세요", icon=":material/edit_note:", color="green")
        st.caption(f"원본 전사 ({state.get(f'{k}_seconds', 0.0):.0f}초) — 반복 표현 집계에 그대로 쓰입니다.")
        st.text(state[f"{k}_raw"])
        st.text_area(
            "전사 수정",
            key=f"{k}_edit",
            help="잘못 들린 부분을 고쳐 확정하세요. 원본 전사는 따로 보존됩니다.",
            persist_state="page",
        )
    else:
        st.text_area("답변 입력", key=f"{k}_typed", placeholder="답변을 입력하세요.", persist_state="page")

    if state.pop(f"{k}_missing_audio", False):
        st.warning("녹음 데이터를 찾지 못했습니다. 다시 녹음하거나 텍스트로 입력해 주세요.")
    if state.pop(f"{k}_empty", False):
        st.warning("확정할 답변 내용이 비어 있습니다.")
    if confirm_error := state.pop(f"{k}_confirm_error", None):
        st.error(f"답변을 확정하지 못했습니다. ({confirm_error})")
    st.button(
        "답변 확정",
        key=f"{k}_confirm",
        type="primary",
        icon=":material/check:",
        on_click=_on_confirm,
        args=(k, question, recorder, clip_store, uploader),
    )
    return None
