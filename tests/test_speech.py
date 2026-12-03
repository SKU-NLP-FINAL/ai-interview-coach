"""services/speech.py 단위 테스트.

출처: 개발계획서 2쪽 "발화 속도와 멈춤을 표시할 때는 오디오 시간을 측정", 분담표 D "API 키 없이 고정 응답".
대상 함수: wav_duration_seconds(bytes) → float, FakeTranscriber.transcribe(bytes) → Transcript,
          OpenAITranscriber.transcribe(bytes) → Transcript | TranscriptionError
"""

from __future__ import annotations

import pytest

from services.speech import (
    FAKE_TRANSCRIPT,
    FakeTranscriber,
    OpenAITranscriber,
    TranscriptionError,
    wav_duration_seconds,
)
from tests.helpers import make_wav


def test_wav_duration_matches_frames():
    assert wav_duration_seconds(make_wav(2.5)) == pytest.approx(2.5)


def test_wav_duration_is_zero_for_non_wav():
    assert wav_duration_seconds(b"not a wav") == 0.0


def test_fake_transcriber_returns_fixed_text_and_real_length():
    transcript = FakeTranscriber().transcribe(make_wav(1.0))
    assert transcript.raw_text == FAKE_TRANSCRIPT
    assert transcript.audio_seconds == pytest.approx(1.0)


def test_openai_transcriber_wraps_api_errors(monkeypatch):
    """API 오류는 TranscriptionError 하나로 감싸 화면이 '전사 다시 시도'를 보여 줄 수 있게 한다."""

    class BrokenTranscriptions:
        def create(self, **kwargs):
            raise RuntimeError("network down")

    class BrokenClient:
        class audio:  # noqa: N801 - openai 클라이언트 구조를 흉내 낸다
            transcriptions = BrokenTranscriptions()

    transcriber = OpenAITranscriber("test-key")
    transcriber._client = BrokenClient()
    with pytest.raises(TranscriptionError):
        transcriber.transcribe(make_wav(0.5))


def test_openai_transcriber_sends_model_language_prompt():
    captured: dict[str, object] = {}

    class Response:
        text = "저는 일단 고객 문의를 응대했습니다."

    class Transcriptions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return Response()

    class Client:
        class audio:  # noqa: N801
            transcriptions = Transcriptions()

    transcriber = OpenAITranscriber("test-key", model="gpt-transcribe")
    transcriber._client = Client()
    result = transcriber.transcribe(make_wav(3.0))

    assert result.raw_text == Response.text
    assert result.audio_seconds == pytest.approx(3.0)
    assert captured["model"] == "gpt-transcribe"
    assert captured["language"] == "ko"
    assert "저는 일단" in str(captured["prompt"])
