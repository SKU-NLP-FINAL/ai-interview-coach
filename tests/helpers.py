"""테스트 공용 도우미.

출처: Python 표준 라이브러리 wave 모듈 문서(쓰기 모드로 PCM WAV 생성).
"""

from __future__ import annotations

import io
import wave


def make_wav(seconds: float, rate: int = 16000) -> bytes:
    """무음 WAV 바이트를 만든다.

    입력: seconds(길이, 초), rate(샘플링 주파수, 기본 16000 — st.audio_input 기본값과 같음)
    출력: 16비트 모노 PCM WAV 바이트
    관련 함수: services.speech.wav_duration_seconds()가 이 길이를 다시 계산하는지 검증할 때 쓴다.
    """
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()
