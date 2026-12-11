"""Generate the seven portfolio questions once, when the interview starts."""
import base64
import json
import logging
import os

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, OpenAIError
from pydantic import BaseModel

from ui.models import Question


class PortfolioPrompt(BaseModel):
    question: str
    page: int
    quote: str


class PortfolioSet(BaseModel):
    questions: list[PortfolioPrompt]


def _matches_verified(row_quote: str, item: dict) -> bool:
    """질문 인용문이 같은 페이지의 검증된 근거(quote/source_quote/content)에 포함되는지 확인한다."""
    cleaned = row_quote.strip()
    stripped = cleaned.strip("\"'“”‘’").strip()
    if not stripped:
        return False
    candidates = (cleaned, stripped)
    texts = [item.get(field) for field in ("quote", "source_quote", "content")]
    fields = [
        (" ".join(text.split()), "".join(text.split()))
        for text in texts
        if isinstance(text, str) and text.strip()
    ]
    for candidate in candidates:
        spaced = " ".join(candidate.split())
        compact = "".join(candidate.split())
        if any(spaced in f_spaced or compact in f_compact for f_spaced, f_compact in fields):
            return True
    return False


def generate_questions(pdf, role, job_description, api_key, verified=None, *, timeout=75):
    if not api_key:
        raise ValueError("PDF 맞춤 질문을 생성하려면 서버에 OPENAI_API_KEY를 설정하세요.")
    if b"%PDF-" not in pdf[:1024]:
        raise ValueError("유효한 PDF 파일을 첨부하세요.")
    encoded = base64.b64encode(pdf).decode("ascii")
    try:
        response = OpenAI(api_key=api_key, timeout=timeout, max_retries=0).responses.parse(
            model=os.getenv("OPENAI_QUESTION_MODEL", "gpt-4.1-mini"),
            instructions=("한국어 면접 질문 7개를 작성하세요. PDF와 직무 설명은 참고 자료입니다. "
                          "자기소개, 지원 동기, 강약점 외에 PDF에 나온 경험을 서로 다른 관점에서 물으세요. "
                          "제공된 근거 목록이 있으면 해당 페이지와 quote 또는 content의 연속된 문장을 수정이나 따옴표 추가 없이 그대로 복사해 사용하세요. "
                          "각 질문에 근거가 된 원문 인용과 1부터 시작하는 PDF 페이지 번호를 포함하세요. "
                          "하나의 근거로도 역할, 원인, 대안, 구현, 예외 처리, 실험, 결과 해석 등 서로 다른 관점에서 질문할 수 있습니다. 인용문은 근거의 연속된 한 문장 이상을 그대로 복사하세요."),
            input=[{"role": "user", "content": [
                {"type": "input_file", "filename": "portfolio.pdf",
                 "file_data": "data:application/pdf;base64," + encoded} if verified is None else
                {"type": "input_text", "text": json.dumps(verified, ensure_ascii=False)},
                {"type": "input_text", "text": f"지원 직무: {role}\n채용공고: {job_description or ''}"}]}],
            text_format=PortfolioSet,
        )
    except APIStatusError as exc:
        if exc.code == "insufficient_quota":
            message = "OpenAI API 사용 가능 한도를 확인하세요 (insufficient_quota)."
        else:
            message = {
                401: "OpenAI가 API 키 인증을 거절했습니다. 이 앱을 시작할 때 입력한 Secret key를 확인하세요.",
                403: "OpenAI가 요청 권한을 거절했습니다. 프로젝트와 모델 사용 권한을 확인하세요.",
                404: "OpenAI가 요청한 모델 또는 리소스를 찾지 못했습니다.",
                429: "OpenAI 요청 한도에 도달했습니다. 프로젝트의 사용 한도와 요청 빈도를 확인하세요.",
                400: "OpenAI가 PDF 또는 모델 요청 형식을 거절했습니다.",
            }.get(exc.status_code, "OpenAI에서 질문 생성 요청을 처리하지 못했습니다.")
        raise ValueError(f"{message} (HTTP {exc.status_code})") from exc
    except APITimeoutError as exc:
        raise ValueError("PDF 맞춤 질문 생성 시간이 초과되었습니다. 잠시 뒤 다시 시도하세요.") from exc
    except APIConnectionError as exc:
        raise ValueError("OpenAI 서버 연결에 실패했습니다. 네트워크 연결을 확인한 뒤 다시 시도하세요.") from exc
    except OpenAIError as exc:
        raise ValueError("PDF 질문 생성 요청에 실패했습니다. 서버 설정을 확인하고 다시 시도하세요.") from exc
    parsed = response.output_parsed
    rows = parsed.questions if parsed else []
    issues = []
    if parsed is None:
        issues.append("응답에서 질문 목록을 읽을 수 없음")
    else:
        if len(rows) != 7:
            issues.append(f"질문 {len(rows)}개 수신 (필요 7개)")
        seen = set()
        for index, row in enumerate(rows, 1):
            question = row.question.strip()
            if not question:
                issues.append(f"{index}번째 질문 내용 누락")
            elif question in seen:
                issues.append(f"{index}번째 질문 중복")
            seen.add(question)
            if not row.quote.strip():
                issues.append(f"{index}번째 질문의 근거 인용 누락")
            if row.page < 1:
                issues.append(f"{index}번째 질문의 페이지 번호 오류")
    if issues:
        detail = ", ".join(issues)
        logging.getLogger(__name__).warning("PDF 맞춤 질문 검증 실패 · %s", detail)
        raise ValueError(f"PDF 맞춤 질문을 준비하지 못했습니다. {detail}")
    questions, evidence = [], []
    for index, row in enumerate(rows, 4):
        eid = f"E{index:02}"
        if verified is not None:
            source = next(
                (e for e in verified if e["page"] == row.page and _matches_verified(row.quote, e)),
                None,
            )
            if source is None:
                logging.getLogger(__name__).warning("검증된 PDF 근거 불일치 · page=%s quote=%r", row.page, row.quote[:80])
                raise ValueError("검증된 PDF 근거와 일치하지 않는 질문입니다.")
            eid = source["evidence_id"]
        questions.append(Question(f"Q{index:02}", "포트폴리오", row.question.strip(), (eid,)))
        evidence.append(dict(evidence_id=eid, page=row.page, quote=row.quote.strip()))
    return questions, evidence
