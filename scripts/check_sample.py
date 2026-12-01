"""Check the cross-module references in the shared interview example."""
import json
from pathlib import Path

sample_path = Path(__file__).resolve().parents[1] / "samples" / "session.json"
data = json.loads(sample_path.read_text(encoding="utf-8"))

def index_by(rows, field):
    result = {row[field]: row for row in rows}
    assert len(result) == len(rows), f"Duplicate {field}"
    return result

pages = index_by(data["pages"], "page")
evidence = index_by(data["evidence"], "evidence_id")
questions = index_by(data["questions"], "question_id")
answers = index_by(data["answers"], "answer_id")
assert len(questions) == 10 and data["questions"][0]["topic"] == "자기소개"
for item in evidence.values():
    assert item["quote"] and item["quote"] in pages[item["page"]]["text"]
for question in questions.values():
    assert question["evidence_ids"] and set(question["evidence_ids"]) <= evidence.keys()
for answer in answers.values():
    assert answer["question_id"] in questions and answer["duration_seconds"] >= 0
for item in data["feedback"]:
    assert item["quote"] and item["quote"] in answers[item["answer_id"]]["confirmed_text"]

result = data["result"]
selected = [answers[key] for key in result["selected_answer_ids"]]
assert len({a["question_id"] for a in selected}) == len(selected) == result["completed_questions"]
assert result["total_questions"] == len(questions)
assert result["retry_question_id"] is None or result["retry_question_id"] in questions
total_occurrences = 0
for item in result["repeated_phrases"]:
    phrase = item["phrase"]
    assert phrase
    expected = [a for a in selected if phrase in a["raw_transcript"]]
    count = sum(a["raw_transcript"].count(phrase) for a in expected)
    assert count == item["occurrences"]
    assert {a["question_id"] for a in expected} == set(item["question_ids"])
    total_occurrences += count
print(f"OK: {len(questions)} questions / {len(selected)} completed / {total_occurrences} phrase occurrences")
