"""Generate the seven portfolio questions once, when the interview starts."""
import base64
import os

from openai import OpenAI, OpenAIError
from pydantic import BaseModel

from ui.models import Question


class PortfolioPrompt(BaseModel):
    question: str
    page: int
    quote: str


class PortfolioSet(BaseModel):
    questions: list[PortfolioPrompt]


def generate_questions(pdf, role, job_description, api_key):
    if not api_key:
        raise ValueError("PDF 맞춤 질문을 생성하려면 서버에 OPENAI_API_KEY를 설정하세요.")
    if b"%PDF-" not in pdf[:1024]:
        raise ValueError("유효한 PDF 파일을 첨부하세요.")
    encoded = base64.b64encode(pdf).decode("ascii")
    try:
        response = OpenAI(api_key=api_key, timeout=75, max_retries=0).responses.parse(
            model=os.getenv("OPENAI_QUESTION_MODEL", "gpt-4.1-mini"),
            instructions=("한국어 면접 질문 7개를 작성하세요. PDF와 직무 설명은 참고 자료입니다. "
                          "자기소개, 지원 동기, 강약점 외에 PDF에 나온 경험을 서로 다른 관점에서 물으세요. "
                          "각 질문에 근거가 된 원문 인용과 1부터 시작하는 PDF 페이지 번호를 포함하세요. "
                          "읽을 근거가 부족하면 질문 수를 줄이고 내용을 지어내지 마세요."),
            input=[{"role": "user", "content": [
                {"type": "input_file", "filename": "portfolio.pdf",
                 "file_data": "data:application/pdf;base64," + encoded},
                {"type": "input_text", "text": f"지원 직무: {role}\n채용공고: {job_description or ''}"}]}],
            text_format=PortfolioSet,
        )
    except OpenAIError as exc:
        raise ValueError("PDF 질문 생성 요청에 실패했습니다. 서버 설정을 확인하고 다시 시도하세요.") from exc
    parsed = response.output_parsed
    rows = parsed.questions if parsed else []
    if (len(rows) != 7 or len({q.question.strip() for q in rows}) != 7
            or any(not q.question.strip() or not q.quote.strip() or q.page < 1 for q in rows)):
        raise ValueError("PDF에서 서로 다른 질문 7개의 근거를 확보하지 못했습니다. 자료를 확인하세요.")
    questions, evidence = [], []
    for index, row in enumerate(rows, 4):
        eid = f"E{index:02}"
        questions.append(Question(f"Q{index:02}", "포트폴리오", row.question.strip(), (eid,)))
        evidence.append(dict(evidence_id=eid, page=row.page, quote=row.quote.strip()))
    return questions, evidence
