"""음성 → 원본 전사 변환 서비스.

출처:
- 분담표 C "음성 → 교정 가능한 전사 → 확정 답변 이벤트"
- 개발계획서 3쪽 "음성 전사 GPT-Transcribe · 10분 × $0.0045", "영상은 복습용, AI 분석에는 음성과 전사문"
- 개발계획서 2쪽 "반복 표현은 원본 전사에서 집계", "발화 속도와 멈춤은 오디오 시간을 측정"
- 분담표 D "API 키 없이 고정 응답으로 실행"

SOLID:
- 개방·폐쇄(O)/리스코프 치환(L): Transcriber Protocol 뒤에 FakeTranscriber와 OpenAITranscriber를 같은 자리에 끼운다.
- 단일 책임(S): 이 모듈은 Streamlit을 쓰지 않는다. 화면은 ui.answer_input이 맡는다.
"""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass
from typing import Protocol

# OpenAI SDK의 AudioModel 목록에 있는 "gpt-transcribe" = 개발계획서의 GPT-Transcribe.
DEFAULT_TRANSCRIBE_MODEL = "gpt-transcribe"
# 반복 표현·추임새 집계를 위해 말버릇을 지우지 말라고 요청한다(실제 효과는 녹음으로 확인 필요).
DEFAULT_TRANSCRIBE_PROMPT = "면접 답변 녹음입니다. '음', '어', '저는 일단' 같은 말버릇과 반복도 지우지 말고 들린 그대로 적어 주세요."
FAKE_TRANSCRIPT = "저는 일단 고객 문의를 응대했습니다. 저는 일단 고객의 말을 먼저 듣습니다."


class TranscriptionError(Exception):
    """전사 실패. 화면은 클립과 질문을 보존하고 전사 단계만 다시 시도한다(data-contract.md "재연습과 실패 처리")."""


@dataclass(frozen=True)
class Transcript:
    """전사 결과.

    raw_text: 원본 전사(교정 전). ConfirmedAnswer.raw_transcript가 된다.
    audio_seconds: 오디오 길이(초). ConfirmedAnswer.duration_seconds와 비용 기록에 쓴다.
        TODO(D·B 합의): 데이터 계약에 오디오 길이 전용 필드가 아직 없다.
    """

    raw_text: str
    audio_seconds: float


class Transcriber(Protocol):
    """전사기 추상. 사용처: ui.answer_input.render_answer_input()."""

    def transcribe(self, audio: bytes, *, filename: str = "answer.wav") -> Transcript:
        """입력: WAV 바이트(st.audio_input 반환값) / 출력: Transcript. 실패 시 TranscriptionError."""
        ...


def wav_duration_seconds(audio: bytes) -> float:
    """WAV 바이트의 재생 길이를 계산한다(표준 라이브러리 wave 사용).

    입력: audio — WAV 형식 바이트
    출력: 초 단위 길이(float). WAV가 아니거나 손상되면 0.0
    """
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            rate = wav.getframerate()
            return wav.getnframes() / rate if rate else 0.0
    except (wave.Error, EOFError):
        return 0.0


class FakeTranscriber:
    """API 키 없이 고정 문장을 돌려주는 전사기(개발·테스트용)."""

    def __init__(self, text: str = FAKE_TRANSCRIPT) -> None:
        """입력: text — 항상 돌려줄 원본 전사 / 출력: 없음."""
        self._text = text

    def transcribe(self, audio: bytes, *, filename: str = "answer.wav") -> Transcript:
        """입력: WAV 바이트 / 출력: Transcript(고정 문장, 실제 WAV 길이)."""
        return Transcript(raw_text=self._text, audio_seconds=wav_duration_seconds(audio))


class OpenAITranscriber:
    """OpenAI 전사 API(GPT-Transcribe)로 원본 전사를 만든다."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_TRANSCRIBE_MODEL,
        language: str = "ko",
        prompt: str | None = DEFAULT_TRANSCRIBE_PROMPT,
    ) -> None:
        """입력: api_key(.streamlit/secrets.toml 또는 환경 변수), model, language, prompt / 출력: 없음.

        openai 패키지는 실제로 전사할 때 불러온다(키 없는 환경에서도 앱이 뜨도록).
        """
        self._api_key = api_key
        self._model = model
        self._language = language
        self._prompt = prompt
        self._client = None

    def transcribe(self, audio: bytes, *, filename: str = "answer.wav") -> Transcript:
        """입력: WAV 바이트 / 출력: Transcript(API 원본 텍스트, WAV 길이). API 오류는 TranscriptionError.

        관련 API: openai.OpenAI().audio.transcriptions.create(file, model, language, prompt)
        """
        try:
            if self._client is None:
                from openai import OpenAI

                self._client = OpenAI(api_key=self._api_key)
            kwargs: dict[str, object] = {"model": self._model, "file": (filename, audio)}
            if self._language:
                kwargs["language"] = self._language
            if self._prompt:
                kwargs["prompt"] = self._prompt
            response = self._client.audio.transcriptions.create(**kwargs)
        except Exception as exc:  # 네트워크·인증·형식 오류를 한 종류로 화면에 알린다
            raise TranscriptionError(str(exc)) from exc
        return Transcript(raw_text=response.text, audio_seconds=wav_duration_seconds(audio))
