# 팀 공통 JSON v1.0

samples/session.json은 질문 10개를 생성한 뒤 사용자가 처음 두 문항을 완료한 가상 스냅샷이다. 함수끼리는 그 단계에 필요한 필드만 전달하고, D가 최종 스냅샷을 조립한다.

| 단계 | 필드와 형식 | 합의한 의미 |
|---|---|---|
| 입력 C → D | session_id, target_role은 문자열. job_description은 문자열 또는 null | 지원 직무 필수, 채용공고 내용은 선택. |
| 문서 A → D → B | pages는 page(양의 정수), text(문자열)의 배열. evidence는 evidence_id, page, quote의 배열 | 인용은 해당 페이지의 텍스트에서 확인된 구절이다. 필수 근거가 없으면 보완 안내 후에 질문 생성을 다시 시도한다. |
| 질문 B → D → C | questions는 question_id, topic, text, evidence_ids의 배열 | 기본 질문 10개. 첫 항목은 1분 자기소개. evidence_ids는 근거 목록의 ID를 참조한다. |
| 답변 C → D | answers는 question_id, attempt_id, answer_id, clip_id, duration_seconds, raw_transcript, confirmed_text의 배열 | D가 발급한 식별자를 제출 시 재사용한다. clip_id는 브라우저에서 실제 클립을 찾는 문자열이며 클립이 없으면 null. 시간 단위는 초. 원본 전사는 보존하고 확정문은 별도 필드에 둔다. |
| 코칭 B → D → C | feedback은 answer_id, quote, strength, improvement의 배열 | quote는 해당 confirmed_text의 연속 구절이다. 검증 실패 시 성공한 코칭으로 저장하지 않는다. |
| 집계 D → C | result에는 selected_answer_ids, completed_questions, total_questions, repeated_phrases, retry_question_id | 한 질문에 재연습이 여러 개면 기본 집계에는 최신 확정 답변 하나만 선택한다. retry_question_id는 없으면 null. |
| 반복 표현 D → C | phrase, occurrences, question_ids | 횟수는 선택된 raw_transcript들에서 센다. 같은 문항 안에서 두 번 나오면 횟수 2회, 문항 ID 1개다. 샘플은 ‘저는 일단’의 정확히 일치하는 문자열 기준이다. |

**재연습과 실패 처리**　같은 질문을 다시 녹화하면 question_id를 유지하고 새 attempt_id와 answer_id를 만든다. 이미 처리한 answer_id가 다시 오면 중복 저장·과금을 방지한다. 전사가 실패하면 클립과 질문 번호를 보존하고 해당 단계만 재시도한다. 진행 중에는 미확정 답변을 집계하지 않는다. 0건 완료 시 selected_answer_ids와 repeated_phrases는 빈 배열이다.

**변경 방법**　필드를 바꾸는 PR에는 생산자와 소비자를 명시하고 샘플을 실제로 검증한다. 필드 삭제·의미 변경 시 schema_version 변경과 기존 기록 처리 방법을 함께 적는다.
