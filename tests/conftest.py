import json
import os
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient


# Keep personal .env configuration out of tests, including module initialization.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for name in ("OPENAI_API_KEY", "INTERVIEW_DATA_DIR", "INTERVIEW_API_URL"):
    os.environ.pop(name, None)

from services import portfolio, portfolio_questions
@pytest.fixture
def pdf_model(monkeypatch):
    quote = "I designed an interview service and measured its response time."
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 80), quote)
        pdf = doc.tobytes()

    def create(**kw):
        assert quote in kw["input"][1]["content"]
        return SimpleNamespace(output_text=json.dumps({"candidates": [{"quote": quote}]}))

    def parse(**kw):
        evidence = json.loads(kw["input"][0]["content"][0]["text"])
        assert evidence[0]["quote"] == quote and evidence[0]["verification"] == "exact_match"
        rows = [portfolio_questions.PortfolioPrompt(question=f"프로젝트 경험 {i}?", page=1, quote=quote)
                for i in range(7)]
        return SimpleNamespace(output_parsed=portfolio_questions.PortfolioSet(questions=rows))

    def client(**kwargs):
        return SimpleNamespace(responses=SimpleNamespace(create=create, parse=parse))

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setattr(portfolio, "OpenAI", client)
    monkeypatch.setattr(portfolio_questions, "OpenAI", client)
    return pdf
