"""Validate the shared v2 interview snapshot without third-party dependencies."""
import json
from pathlib import Path


def index_by(rows, field):
    result = {row[field]: row for row in rows}
    assert len(result) == len(rows), f"Duplicate {field}"
    return result


def validate(data):
    assert data["schema_version"] in ("2.0", "2.1")
    pages = index_by(data["pages"], "page")
    evidence = index_by(data["evidence"], "evidence_id")
    questions = index_by(data["questions"], "question_id")
    answers = index_by(data["answers"], "answer_id")
    attempts = index_by(data["attempts"], "attempt_id")
    bases = {k: q for k, q in questions.items() if q["follow_up_of"] is None}
    expected_count = 10 if data["schema_version"] == "2.1" else 3
    assert list(bases) == [f"Q{i:02}" for i in range(1, expected_count + 1)]
    assert [(k, q["topic"]) for k, q in bases.items()][:3] == [
        ("Q01", "1분 자기소개"), ("Q02", "지원 동기"), ("Q03", "강점과 약점")
    ]
    for item in evidence.values():
        assert item["quote"] and item["quote"] in pages[item["page"]]["text"]

    # Each confirmed answer can lead to at most one next question.
    next_question = {}
    for qid, question in questions.items():
        assert set(question["evidence_ids"]) <= evidence.keys()
        if qid in bases and int(qid[1:]) >= 4:
            assert question["evidence_ids"]
        parent = question["parent_answer_id"]
        if qid in bases:
            assert parent is None
        else:
            assert question["follow_up_of"] in bases and parent in answers
            assert parent not in next_question
            next_question[parent] = qid

    answers_by_question = {}
    for answer_id, answer in answers.items():
        key = (answer["attempt_id"], answer["question_id"])
        assert key not in answers_by_question
        assert key[0] in attempts and key[1] in questions
        answers_by_question[key] = answer_id
        assert answer["input_mode"] in ("voice", "text") and answer["duration_seconds"] >= 0
        if answer["input_mode"] == "text":
            assert answer["clip_id"] is None and answer["duration_seconds"] == 0

    assessments = index_by(data["assessments"], "answer_id")
    active_bases = set()
    latest_completed = {}
    visited_answers = set()
    visited_questions = set(bases)
    for tid, attempt in attempts.items():
        current = attempt["base_answer_id"]
        base = answers[current]["question_id"]
        assert base in bases and answers[current]["attempt_id"] == tid
        visited_answers.add(current)
        count = 0
        pending = None
        while current in next_question:
            qid = next_question[current]
            assert count < 2 and qid not in visited_questions
            assert questions[qid]["follow_up_of"] == base
            visited_questions.add(qid)
            current = answers_by_question.get((tid, qid))
            if current is None:
                pending = qid
                break
            visited_answers.add(current)
            count += 1
        assert attempt["followups_answered"] == count
        assert attempt["pending_question_id"] == pending
        status = attempt["status"]
        assert status in ("active", "paused", "completed")
        if status == "paused":
            assert attempt["end_reason"] == "another_attempt_started" or (pending and attempt["end_reason"] == "user_skipped")
        elif status == "completed":
            assert pending is None
            if attempt["end_reason"] == "sufficient":
                assert count == 1 and assessments[current]["is_sufficient"] is True
                assert assessments[current]["choice"] is None
            else:
                assert count == 2 and attempt["end_reason"] == "followup_limit"
            latest_completed[base] = attempt["base_answer_id"]
        else:
            assert base not in active_bases
            active_bases.add(base)
            assert attempt["end_reason"] is None
        assert count < 2 or status == "completed"
    assert visited_questions == questions.keys() and visited_answers == answers.keys()

    for aid, item in assessments.items():
        assert aid in answers and isinstance(item["is_sufficient"], bool)
        assert not item["is_sufficient"] or item["reason"].strip()
        assert item["choice"] in ("continue", "skip", None)
    for item in data["feedback"]:
        assert item["quote"] and item["quote"] in answers[item["answer_id"]]["confirmed_text"]
        assert item["retry_sentence"] is None or isinstance(item["retry_sentence"], str)

    result = data["result"]
    selected = result["selected_answer_ids"]
    assert len(selected) == len(latest_completed) == result["completed_questions"]
    assert set(selected) == set(latest_completed.values())
    assert result["total_questions"] == len(bases)
    assert result["retry_question_id"] is None or result["retry_question_id"] in bases
    selected_attempts = {answers[k]["attempt_id"] for k in selected}
    voice = [a for a in answers.values() if a["attempt_id"] in selected_attempts and a["input_mode"] == "voice"]
    total = 0
    for item in result["repeated_phrases"]:
        phrase = item["phrase"]
        assert phrase
        matching = [a for a in voice if phrase in a["raw_transcript"]]
        count = sum(a["raw_transcript"].count(phrase) for a in matching)
        assert count >= 2 and count == item["occurrences"]
        assert {a["question_id"] for a in matching} == set(item["question_ids"])
        total += count
    return f"OK: {len(bases)} base questions / {len(selected)} completed / {total} phrase occurrences"


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / "samples" / "session.json"
    print(validate(json.loads(path.read_text(encoding="utf-8"))))
