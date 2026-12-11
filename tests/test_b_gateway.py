
import unittest
from unittest.mock import patch

from services.b_gateway import BSessionGateway
from services.questions import generate_questions, normalize_evidence
from ui.models import SessionInput, ConfirmedAnswer, Question, SessionResult


class BGatewayTests(unittest.TestCase):

    def setUp(self):
        self.gateway = BSessionGateway(
            evidence=[
                {
                    "evidence_id": "E01",
                    "content": "고객 문의를 응대하고 해결 방법을 설명했다.",
                    "page": 1,
                }
            ]
        )

        self.gateway.start_session(
            SessionInput(target_role="IT 기술영업")
        )

    def submit_text(self, question, text):
        ids = self.gateway.issue_ids(question.question_id)

        answer = ConfirmedAnswer(
            question_id=question.question_id,
            attempt_id=ids.attempt_id,
            answer_id=ids.answer_id,
            clip_id=None,
            duration_seconds=0,
            raw_transcript=text,
            confirmed_text=text,
            input_mode="text",
        )

        self.assertTrue(self.gateway.submit_answer(answer))
        return ids.answer_id

    def test_only_three_base_questions(self):
        questions = self.gateway.list_questions()

        self.assertEqual(len(questions), 3)
        self.assertEqual(
            [q.question_id for q in questions],
            ["Q01", "Q02", "Q03"],
        )

    def test_q02_topic_matches_shared_contract(self):
        question = self.gateway.list_questions()[1]

        self.assertEqual(question.topic, "지원 동기")

    def test_english_type_array_preserves_original_evidence_fields(self):
        evidence = normalize_evidence({
            "evidence": [
                {
                    "evidence_id": "E01",
                    "page": 1,
                    "quote": "원문 인용",
                    "type": ["experience", "motivation"],
                }
            ]
        })

        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["category"], "experience motivation")
        self.assertEqual(evidence[0]["content"], "원문 인용")
        self.assertEqual(evidence[0]["source_quote"], "원문 인용")
        self.assertEqual(evidence[0]["evidence_id"], "E01")
        self.assertEqual(evidence[0]["page"], 1)

    def test_english_evidence_types_are_selected_for_related_questions(self):
        questions = generate_questions(
            "기술영업",
            {
                "evidence": [
                    {
                        "evidence_id": "E01",
                        "page": 1,
                        "quote": "프로젝트에서 기능을 개발했다.",
                        "type": "experience",
                    },
                    {
                        "evidence_id": "E02",
                        "page": 2,
                        "quote": "이 직무에 지원한 이유가 있다.",
                        "type": ["motivation"],
                    },
                ]
            },
        )

        self.assertEqual(questions[0]["evidence_ids"], ["E01"])
        self.assertEqual(questions[1]["evidence_ids"], ["E02"])

    def test_custom_questions_are_registered_in_contract_order(self):
        custom_questions = [
            {
                "question_id": "Q04",
                "topic": "문제 해결",
                "text": "어떤 방식으로 문제를 해결했나요?",
                "evidence_ids": ["E01"],
            },
            Question(
                question_id="Q10",
                topic="동기",
                text="이 직무를 선택한 이유는 무엇인가요?",
                evidence_ids=("E02",),
            ),
        ]

        self.gateway.start_session(
            SessionInput(target_role="IT 기술영업"),
            custom_questions=custom_questions,
        )

        questions = self.gateway.list_questions()
        self.assertEqual(
            [question.question_id for question in questions],
            ["Q01", "Q02", "Q03", "Q04", "Q10"],
        )
        self.assertEqual(questions[3].evidence_ids, ("E01",))
        self.assertEqual(questions[4].text, custom_questions[1].text)
        with self.assertRaisesRegex(ValueError, "현재 InterviewSession"):
            self.gateway.issue_ids("Q04")

    def test_duplicate_custom_question_ids_are_rejected(self):
        question = {
            "question_id": "Q04",
            "topic": "경험",
            "text": "경험을 설명해 주세요.",
            "evidence_ids": [],
        }

        with self.assertRaisesRegex(ValueError, "중복"):
            self.gateway.start_session(
                SessionInput(target_role="IT 기술영업"),
                custom_questions=[question, question],
            )

    def test_retry_comparisons_are_preserved_on_result(self):
        comparison = {"question_id": "Q01", "attempt_ids": ["A01", "A02"]}
        result_data = {
            "selected_answer_ids": [],
            "completed_questions": 0,
            "total_questions": 3,
            "repeated_phrases": [],
            "retry_question_id": None,
            "retry_comparisons": [comparison],
        }

        with patch.object(self.gateway.session, "get_result", return_value=result_data):
            result = self.gateway.get_result()

        self.assertIsInstance(result, SessionResult)
        self.assertEqual(result.retry_comparisons, (comparison,))

    def test_retry_comparisons_default_to_empty(self):
        result = self.gateway.get_result()

        self.assertEqual(result.retry_comparisons, ())

    def test_first_follow_up_is_generated(self):
        question = self.gateway.list_questions()[0]

        answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대하고 해결 방법을 설명했습니다.",
        )

        follow_up = self.gateway.next_follow_up(answer_id)

        self.assertIsNotNone(follow_up)
        self.assertEqual(follow_up.topic, "꼬리질문")
        self.assertEqual(follow_up.follow_up_of, "Q01")

    def test_sufficient_first_follow_up_completes_attempt(self):
        question = self.gateway.list_questions()[0]

        base_answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대하고 해결 방법을 설명했습니다.",
        )

        follow_up = self.gateway.next_follow_up(base_answer_id)

        follow_up_answer_id = self.submit_text(
            follow_up,
            "저는 고객 요청을 분석하고 해결 방법을 직접 제안했습니다. "
            "이후 고객에게 처리 결과를 설명하고 확인까지 진행했습니다.",
        )

        next_question = self.gateway.next_follow_up(
            follow_up_answer_id
        )

        self.assertIsNone(next_question)

        reason = self.gateway.completion_reason(
            follow_up_answer_id
        )

        assessment = next(
            item for item in self.gateway.session.records()["assessments"]
            if item["answer_id"] == follow_up_answer_id
        )
        self.assertEqual(reason, assessment["reason"])

    def test_insufficient_first_follow_up_allows_second(self):
        question = self.gateway.list_questions()[0]

        base_answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대했습니다.",
        )

        first_follow_up = self.gateway.next_follow_up(
            base_answer_id
        )

        first_follow_up_answer_id = self.submit_text(
            first_follow_up,
            "고객을 도왔습니다.",
        )

        second_follow_up = self.gateway.next_follow_up(
            first_follow_up_answer_id
        )

        self.assertIsNotNone(second_follow_up)
        self.assertNotEqual(first_follow_up.text, second_follow_up.text)
        self.assertIn("결과", second_follow_up.text)
        self.assertIn("배운 점", second_follow_up.text)

        second_answer_id = self.submit_text(
            second_follow_up,
            "저는 고객 요청을 분석하고 해결 방법을 직접 제안했습니다. "
            "이후 처리 결과를 설명하고 고객의 확인을 받았습니다.",
        )

        self.assertIsNone(
            self.gateway.next_follow_up(second_answer_id)
        )

    def test_feedback_is_created(self):
        question = self.gateway.list_questions()[0]

        answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대하고 해결 방법을 설명했습니다.",
        )

        feedback_list = self.gateway.get_feedback()

        self.assertEqual(len(feedback_list), 1)
        self.assertEqual(feedback_list[0].answer_id, answer_id)
        self.assertIn(
            feedback_list[0].quote,
            self.gateway.confirmed_answers[answer_id].confirmed_text,
        )

    def test_skip_pauses_attempt(self):
        question = self.gateway.list_questions()[0]

        answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대했습니다.",
        )

        follow_up = self.gateway.next_follow_up(answer_id)

        self.gateway.choose_follow_up(answer_id, "skip")

        records = self.gateway.session.records()

        self.assertEqual(records["attempts"][0]["status"], "paused")


if __name__ == "__main__":
    unittest.main()