"""Streamlit 진입점이자 조립 루트(Composition Root).

출처:
- README.md "역할과 모듈 경계" — C 담당 app.py, "최초 Streamlit 앱 PR"
- 개발계획서 1쪽 "사용자가 경험하는 한 회차" — 자료 입력 → 질문 준비 → 답변 → 코칭 → 결과
- 분담표 D "API 키 없이 고정 응답으로 실행"

SOLID 의존 역전: 화면 모듈(ui/)은 Protocol(ui.ports, services.speech.Transcriber)에만 의존하고,
여기서만 구현체를 고른다. D 세션과 B의 샘플 응답을 조립한다.

실행: uv run streamlit run app.py
설정: .streamlit/secrets.toml 또는 환경 변수 OPENAI_API_KEY, OPENAI_TRANSCRIBE_MODEL(선택)
"""

from __future__ import annotations

import os

import streamlit as st
import requests
from ui import library

from services.speech import DEFAULT_TRANSCRIBE_MODEL, FakeTranscriber, OpenAITranscriber, Transcriber
from ui.answer_input import error_detail
from ui.http_gateway import HttpSessionGateway
from ui.intake import render_intake
from ui.interview import render_interview
from ui.ports import SessionGateway
from ui.results import render_results
from ui.sample_gateway import SampleSessionGateway


from dotenv import load_dotenv

load_dotenv()


def read_setting(name: str) -> str | None:
    """설정값을 읽는다.

    입력: name — 키 이름(예: "OPENAI_API_KEY")
    출력: st.secrets 값, 없으면 환경 변수 값, 둘 다 없으면 None
    """
    try:
        value = st.secrets.get(name)
    except Exception:  # secrets.toml이 없으면 st.secrets 접근이 실패할 수 있다
        value = None
    return value or os.environ.get(name) or None


@st.cache_resource
def build_transcriber(api_key: str | None, model: str) -> Transcriber:
    """전사기 구현을 고른다(사용자 간 공유되는 클라이언트라 cache_resource).

    입력: api_key(없으면 None), model(전사 모델 이름)
    출력: API 키가 있으면 OpenAITranscriber, 없으면 FakeTranscriber
    """
    if api_key:
        return OpenAITranscriber(api_key, model=model)
    return FakeTranscriber()


def build_gateway() -> SessionGateway:
    """입력: 없음 / 출력: D 연동 구현. D 세션 저장과 샘플 질문을 연결한다."""
    url = os.environ.get("INTERVIEW_API_URL")
    return HttpSessionGateway(url) if url else SampleSessionGateway(api_key=read_setting("OPENAI_API_KEY"))


def go_to(stage: str) -> None:
    """[콜백] 화면 단계 전환. 입력: stage("intake" | "interview" | "results") / 출력: 없음."""
    st.session_state["stage"] = stage


def reset_session() -> None:
    """[콜백] 처음부터 다시: 세션 상태를 모두 지운다. 입력·출력: 없음."""
    st.session_state.clear()


st.set_page_config(page_title="AI 모의면접", page_icon=":material/record_voice_over:")

# 세션 상태 초기화는 한곳에서 한다(사용자별 상태, 모듈 전역 상태 금지).
if "gateway" not in st.session_state:
    st.session_state["gateway"] = build_gateway()
st.session_state.setdefault("stage", "intake")
st.session_state.setdefault("clip_store", {})

gateway: SessionGateway = st.session_state["gateway"]
def archive_screen(action):
    try:
        action()
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 401 and gateway.token:
            st.session_state.clear()
            st.rerun()
        detail = ""
        if exc.response is not None:
            try:
                payload = exc.response.json()
                detail = payload.get("detail", "") if isinstance(payload, dict) else ""
            except ValueError:
                detail = ""
        st.error(detail if isinstance(detail, str) and detail else "입력값과 계정을 확인하세요.")
    except (ValueError, requests.RequestException) as exc:
        st.error(str(exc))


def back_to_library():
    token, url = gateway.token, gateway.base_url
    st.session_state.clear()
    client = HttpSessionGateway(url)
    client.token = token
    st.session_state.update(gateway=client, stage="library")


def abort_practice():
    if getattr(gateway, "path", None):
        try:
            gateway.request("DELETE", gateway.path)
        except requests.RequestException:
            pass
    back_to_library()


history_mode = False
if isinstance(gateway, HttpSessionGateway):
    if "archive_enabled" not in st.session_state:
        try:
            st.session_state["archive_enabled"] = gateway.request("GET", "/features").json()["history"]
        except requests.RequestException:
            st.error("면접 API에 연결할 수 없습니다.")
            st.stop()
    history_mode = st.session_state["archive_enabled"]
if history_mode:
    if not gateway.token:
        archive_screen(lambda: library.login(gateway))
        st.stop()
    if st.sidebar.button("로그아웃"):
        def sign_out():
            gateway.request("POST", "/logout")
            st.session_state.clear()
            st.rerun()
        archive_screen(sign_out)
        st.stop()
    stage = st.session_state["stage"]
    if stage in ("intake", "library"):
        archive_screen(lambda: library.library(gateway))
        st.stop()
    if stage == "history":
        st.sidebar.button("내 연습 자료", on_click=back_to_library)
        archive_screen(lambda: library.review(gateway, st.session_state["history_id"]))
        st.stop()


def finish_interview():
    if history_mode:
        def save():
            sid = gateway.request("POST", gateway.path + "/finish").json()["id"]
            library.open_record(sid)
        archive_screen(save)
    else:
        go_to("results")


api_key = read_setting("OPENAI_API_KEY")
transcribe_model = read_setting("OPENAI_TRANSCRIBE_MODEL") or DEFAULT_TRANSCRIBE_MODEL
transcriber = build_transcriber(api_key, transcribe_model)

with st.sidebar:
    # 실제로 쓰는 전사 모델 이름을 보여 준다(설정으로 바꾼 경우 포함).
    st.caption(f"전사: OpenAI {transcribe_model}" if api_key else "전사: 고정 응답 (API 키 없음)")
    session_input = st.session_state.get("session_input")
    if session_input is not None:
        # 회차 UUID 대신 직무와 현재 위치(질문 - 몇 번째 꼬리질문)를 보여 준다(동욱님 요청, 2026-12-08).
        # 위치는 아래 render_interview()가 돌려준 뒤에 채우므로 자리만 먼저 잡는다.
        st.caption(session_input.target_role)
        position_slot = st.empty()
    if history_mode:
        st.button("연습 중단 후 내 자료로", on_click=abort_practice)
        st.caption("중단하면 현재 회차와 녹음은 저장되지 않습니다. 저장하려면 면접 종료를 누르세요.")
    else:
        st.button("처음부터 다시", key="reset", icon=":material/restart_alt:", on_click=reset_session)

stage = st.session_state["stage"]
if stage == "intake":
    submission = render_intake()
    if submission is not None:
        try:
            with st.spinner("면접 질문을 준비하고 있습니다."):
                st.session_state["session_id"] = gateway.start_session(submission.session_input, submission.pdf_bytes)
        except (ValueError, requests.RequestException) as exc:
            st.error(error_detail(exc))
            st.stop()
        st.session_state["session_input"] = submission.session_input
        st.session_state["pdf_bytes"] = submission.pdf_bytes  # TODO(A 연결): services/portfolio.py로 전달
        go_to("interview")
        st.rerun()
elif stage == "interview":
    uploader = gateway if history_mode and isinstance(gateway, HttpSessionGateway) and gateway.token else None
    position = render_interview(
        gateway,
        gateway,
        transcriber,
        st.session_state["clip_store"],
        # 기록 보관 모드면 보관 화면, 아니면 결과 화면으로 간다(archive 브랜치 finish_interview, 출력 없음).
        on_finish=finish_interview,
        coaching=gateway,
        results=gateway,
        uploader=uploader,
        # 샘플 질문 안내는 샘플 질문으로 진행할 때만(PR #8 리뷰 1번). 속성이 없는 게이트웨이(HTTP 등)는 숨긴다.
        # 연관: ui.sample_gateway.SampleSessionGateway.uses_sample_questions(입력 없음 → bool,
        #       start_session(pdf_bytes=None)이면 True) → ui.interview.render_interview(sample_notice: bool)
        sample_notice=getattr(gateway, "uses_sample_questions", False),
    )
    if position:
        position_slot.caption(f"현재 {position}")
else:
    render_results(
        gateway,
        gateway.list_questions(),
        st.session_state["clip_store"],
        on_back=lambda: go_to("interview"),
        # 1분 자기소개 카드 머리글의 직무(개발계획서 2쪽 "01 1분 자기소개 · 58초 · IT 기술영업")
        target_role=getattr(st.session_state.get("session_input"), "target_role", None),
    )
