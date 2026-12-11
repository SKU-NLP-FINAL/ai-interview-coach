"""2~3단계 면접 진행 화면: 질문 → 기본 답변 → 꼬리질문 → 답변, 문항 이동, 중간 종료.

출처:
- 개발계획서 1쪽 "2 질문 준비"(1번은 1분 자기소개), "3 영상 답변"
- 분담표 C "고정 질문으로 기본·꼬리 답변을 각각 녹음하고 수정·확정한다."
- 공통 JSON v2의 기본 10문항과 중간 종료
"""

from __future__ import annotations

from pathlib import Path
from collections.abc import Callable, MutableMapping

import streamlit as st
from requests import HTTPError, RequestException

from services.speech import Transcriber
from ui.answer_input import error_detail, render_answer_input
from ui.models import ConfirmedAnswer, Question
from ui.ports import AnswerRecorder, AudioUploader, CoachingProvider, QuestionProvider, ResultProvider
from ui.self_intro import SELF_INTRO_SECONDS, self_intro_question, time_status

INDEX_KEY = "iv_index"


def _move(delta: int, total: int) -> None:
    """[콜백] 문항 이동. 입력: delta(+1/-1), total(문항 수) / 출력: 없음(st.session_state[INDEX_KEY] 변경)."""
    current = st.session_state.get(INDEX_KEY, 0)
    st.session_state[INDEX_KEY] = min(max(current + delta, 0), total - 1)


def position_label(question_id: str, depth: int, *, paused: bool = False, completed: bool = False) -> str:
    """사이드바에 보여 줄 현재 위치 라벨을 만든다(순수 함수). 회차 UUID 대신 사용자가 알아볼 수 있는 위치를 보여 준다.

    출처: 동욱님 요청(2026-12-08) "회차 신호 대신 질문-몇번째 꼬리 질문", data-contract "완료와 보류"(꼬리질문은 시도당 최대 2개).
    연관 함수: render_interview()가 문항 카드·꼬리질문 루프에서 부르고, 그 반환값을 app.py가 사이드바에 표시한다.
    입력: question_id(기본 질문 ID), depth(0=기본 질문, 1·2=꼬리질문 순번), paused(보류 중), completed(문항 완료)
    출력: "Q01 - 기본 질문" / "Q01 - 꼬리질문 1" / "Q01 - 꼬리질문 2 (보류)" / "Q01 - 완료"
    """
    if completed:
        return f"{question_id} - 완료"
    label = f"{question_id} - 기본 질문" if depth == 0 else f"{question_id} - 꼬리질문 {depth}"
    return f"{label} (보류)" if paused else label


def _follow_up_for(answer_id: str, provider: QuestionProvider) -> Question | None:
    """확정 답변의 꼬리질문을 한 번만 받아 보관한다(B 연결 후 LLM 호출이 재실행마다 반복되지 않도록).

    입력: answer_id, provider(QuestionProvider) / 출력: 꼬리질문 Question 또는 None
    """
    cache_key = f"fu_{answer_id}"
    if cache_key not in st.session_state:
        st.session_state[cache_key] = provider.next_follow_up(answer_id)
    return st.session_state[cache_key]


def _handle_auth_expired(exc: Exception, *objects: object) -> None:
    """로그인 토큰이 만료(401)되면 세션을 비우고 다시 로그인하도록 재실행한다."""
    if isinstance(exc, HTTPError) and exc.response is not None and exc.response.status_code == 401 and any(
        getattr(obj, "token", None) for obj in objects
    ):
        st.session_state.clear()
        st.rerun()


def _render_intro_header(question: Question) -> None:
    """1분 자기소개 문항을 일반 문항과 구별되게 보여 준다.

    출처: 개발계획서 1쪽 "2 질문 준비"(1번은 1분 자기소개).
    연관 함수: ui.self_intro.self_intro_question()이 고른 문항일 때 render_interview()가 부른다.
    입력: question — 1분 자기소개 Question / 출력: 없음(제목·배지·안내 표시)
    """
    st.subheader(f"{question.question_id} · {question.topic}", icon=":material/timer:")
    st.badge(f"권장 {SELF_INTRO_SECONDS}초", icon=":material/schedule:", color="blue")
    st.markdown(question.text)
    st.caption("지원 직무와 강점을 담아 1분 안에 소개해 보세요.")


def _render_intro_check(answer: ConfirmedAnswer) -> None:
    """확정한 1분 자기소개의 답변 시간을 바로 보여 준다. (첫 문장 표시는 동욱님 요청으로 제거, 2026-12-08)

    출처: 개발계획서 2쪽 "문항별 결과 예시"(58초).
    연관 함수: ui.answer_input.render_answer_input()이 돌려준 확정 답변,
    ui.self_intro.time_status(seconds) → (라벨, 색)
    입력: answer — 1분 자기소개의 확정 ConfirmedAnswer / 출력: 없음(시간 배지 또는 텍스트 답변 안내)
    """
    if answer.input_mode == "voice":
        label, color = time_status(answer.duration_seconds)
        st.badge(f"답변 시간 {answer.duration_seconds}초 · {label}", icon=":material/timer:", color=color)
    else:
        st.caption("텍스트 답변 · 시간 측정 없음")


def render_interview(
    provider: QuestionProvider,
    recorder: AnswerRecorder,
    transcriber: Transcriber,
    clip_store: MutableMapping[str, bytes],
    *,
    on_finish: Callable[[], None],
    coaching: CoachingProvider,
    results: ResultProvider,
    uploader: AudioUploader | None = None,
    sample_notice: bool = False,
) -> str | None:
    """면접 진행 화면을 그린다.

    입력:
        provider: QuestionProvider(list_questions, next_follow_up, choose_follow_up, completion_reason)
        recorder: AnswerRecorder(issue_ids, submit_answer)
        transcriber: Transcriber
        clip_store: clip_id → 녹음 바이트 저장소
        on_finish: "면접 종료"를 누르면 부를 콜백(app.py가 결과 화면으로 전환)
        coaching: CoachingProvider(prepare_coaching, get_feedback)
        results: ResultProvider(get_result 등)
        uploader: 선택적 AudioUploader(보관 모드에서 녹음 업로드)
        sample_notice: True면 꼬리질문 카드 아래 "샘플 질문으로 연습 중입니다." 안내를 보여 준다.
            출처: PR #8 리뷰 1번(2026-12-10) — PDF·B 연동 모드에서는 숨긴다.
            app.py가 게이트웨이의 uses_sample_questions(예: ui.sample_gateway.SampleSessionGateway)로 정한다.
            기본값 False: 질문 출처를 모르는 구현에서 "샘플"이라고 잘못 안내하지 않는다.
    출력: 현재 위치 라벨(position_label 결과, 예: "Q01 - 꼬리질문 1") — app.py가 사이드바에 표시.
          질문이 없으면 None
    """
    questions = provider.list_questions()
    if not questions:
        st.error("준비된 질문이 없습니다.", title="질문을 불러오지 못했습니다")
        return None
    total = len(questions)
    index = min(st.session_state.setdefault(INDEX_KEY, 0), total - 1)
    question = questions[index]

    st.html(Path(__file__).with_name("interview_design.html"), unsafe_allow_javascript=True)
    st.html(
        f'<div class="iv-progress"><div><small>현재 질문</small>'
        f'<strong>{index + 1:02d}</strong> <span>/ {total:02d}</span></div>'
        f'<meter aria-label="현재 질문" min="0" max="{total}" value="{index + 1}"></meter></div>'
    )
    progress = st.empty()
    intro = self_intro_question(questions)
    is_intro = intro is not None and question.question_id == intro.question_id
    with st.container(border=True, key=f"iv_card_{question.question_id}"):
        if is_intro:
            _render_intro_header(question)
        else:
            st.subheader(f"{question.question_id} · {question.topic}")
            st.markdown(question.text)
            for source in getattr(provider, "evidence", []):
                if source["evidence_id"] in question.evidence_ids:
                    st.caption(f"PDF {source['page']}쪽 · {source['quote']}")
        base = render_answer_input(
            question, recorder, transcriber, clip_store, key_prefix=f"ans_{question.question_id}", uploader=uploader
        )
        if is_intro and base is not None:
            _render_intro_check(base)

    parent = base
    position = position_label(question.question_id, 0)
    for depth in range(1, 3):
        if parent is None:
            break
        try:
            follow_up = _follow_up_for(parent.answer_id, provider)
        except (ValueError, TimeoutError, RequestException) as exc:
            _handle_auth_expired(exc, provider, recorder)
            st.error(f"꼬리질문을 불러오지 못했습니다. 잠시 뒤 다시 시도하세요. ({error_detail(exc)})")
            st.button("꼬리질문 다시 불러오기", key=f"retry_fu_{parent.answer_id}")
            break
        if follow_up is None:
            try:
                reason = provider.completion_reason(parent.answer_id)
            except (ValueError, RequestException) as exc:
                _handle_auth_expired(exc, provider, recorder)
                reason = None
            if reason:
                st.success(f"문항 완료 · {reason}")
            position = position_label(question.question_id, depth - 1, completed=True)
            break
        parent_id = parent.answer_id
        paused_key = f"paused_{parent_id}"
        position = position_label(question.question_id, depth)
        with st.container(border=True):
            st.subheader(f"꼬리질문 {depth} · {question.question_id}")
            st.markdown(follow_up.text)
            if sample_notice:
                st.caption("샘플 질문으로 연습 중입니다.")
            if st.session_state.get(paused_key):
                position = position_label(question.question_id, depth, paused=True)
                if st.button("이어 답하기", key=f"resume_{parent_id}"):
                    try:
                        provider.choose_follow_up(parent_id, "continue")
                    except (ValueError, RequestException) as exc:
                        _handle_auth_expired(exc, provider, recorder)
                        st.error(f"꼬리질문을 이어서 진행하지 못했습니다. ({error_detail(exc)})")
                    else:
                        st.session_state[paused_key] = False
                        st.rerun()
                break
            parent = render_answer_input(follow_up, recorder, transcriber, clip_store,
                                         key_prefix=f"ans_{parent_id}_fu", uploader=uploader)
            if parent is None and st.button("건너뛰기", key=f"skip_{parent_id}"):
                try:
                    provider.choose_follow_up(parent_id, "skip")
                except (ValueError, RequestException) as exc:
                    _handle_auth_expired(exc, provider, recorder)
                    st.error(f"꼬리질문을 건너뛰지 못했습니다. ({error_detail(exc)})")
                else:
                    st.session_state[paused_key] = True
                    _move(1, total)
                    st.rerun()
    else:
        if parent is not None:  # 꼬리질문 두 개까지 확정 → 완료(data-contract "완료와 보류")
            position = position_label(question.question_id, 2, completed=True)

    try:
        result = results.get_result()
    except (ValueError, RequestException) as exc:
        _handle_auth_expired(exc, results, provider, recorder)
        st.error(f"진행 상태를 불러오지 못했습니다. ({error_detail(exc)})")
        result = None

    if result is not None:
        if base and base.answer_id in result.selected_answer_ids:
            source = base.answer_id
            prepared_key = f"coaching_{source}"
            retry_label = "피드백 다시 받기" if prepared_key in st.session_state else "답변 피드백 받기"
            if not st.session_state.get(prepared_key) and st.button(retry_label, key=f"prepare_{source}"):
                try:
                    st.session_state[prepared_key] = coaching.prepare_coaching(source)
                except (ValueError, RequestException) as exc:
                    _handle_auth_expired(exc, coaching, provider, recorder)
                    st.warning(f"코칭을 준비하지 못했습니다. 일반 다시 답하기를 이용할 수 있습니다. {error_detail(exc)}")
                else:
                    if st.session_state[prepared_key] is None:
                        st.rerun()
            if prepared_key in st.session_state:
                if st.session_state[prepared_key]:
                    try:
                        feedback = next((f for f in coaching.get_feedback() if f.answer_id == source), None)
                    except (ValueError, RequestException) as exc:
                        _handle_auth_expired(exc, coaching, provider, recorder)
                        st.warning(f"피드백을 불러오지 못했습니다. {error_detail(exc)}")
                        feedback = None
                    if feedback is not None:
                        st.text(feedback.quote)
                        st.write(feedback.strength, feedback.improvement)
                    if st.button("이 피드백으로 다시 연습", key=f"practice_{source}"):
                        try:
                            ids = recorder.issue_ids(question.question_id, source)
                        except (ValueError, RequestException) as exc:
                            _handle_auth_expired(exc, recorder, coaching, provider)
                            st.warning(f"재연습을 시작하지 못했습니다. {error_detail(exc)}")
                        else:
                            prefix = f"ans_{question.question_id}"
                            version = st.session_state.get(f"{prefix}_ver", 0) + 1
                            st.session_state[f"{prefix}_ver"] = version
                            st.session_state[f"{prefix}_v{version}_ids"] = ids
                            st.rerun()
                else:
                    st.caption("구체적인 목표를 정할 근거가 부족합니다. 다시 답하기로 연습하세요.")
        progress.progress(result.completed_questions / total, text=f"완료 {result.completed_questions} / {total}")

    with st.container(horizontal=True):
        st.button(
            "이전 문항",
            key="iv_prev",
            icon=":material/arrow_back:",
            disabled=index == 0,
            on_click=_move,
            args=(-1, total),
        )
        st.button(
            "다음 문항",
            key="iv_next",
            icon=":material/arrow_forward:",
            disabled=index == total - 1,
            on_click=_move,
            args=(1, total),
        )
        st.button("면접 종료", key="iv_finish", icon=":material/flag:", on_click=on_finish)
    return position
