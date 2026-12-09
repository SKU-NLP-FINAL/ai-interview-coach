# 팀 공통 JSON v2.1

`samples/session.json`은 Q01을 완료한 후 재연습에서 꼬리질문을 보류한 예시다. 화면은 완료 1/10과 첫 시도의 결과를 표시한다.

| 단계 | 필드와 의미 |
|---|---|
| 시작 C → D | C가 필수 직무 `target_role`과 선택 공고 `job_description`을 전달하면 D가 새 회차의 `session_id`를 반환한다. |
| PDF A → D → B | `pages`의 페이지는 1부터 시작한다. `evidence.quote`는 참조 페이지 원문에 있어야 한다. 근거가 부족하면 입력 보완 후 다시 시도한다. |
| 질문 B → D → C | Q01 1분 자기소개, Q02 지원 동기, Q03 강점과 약점 뒤에 PDF 원문에 근거한 Q04~Q10을 배치한다. 질문마다 고유 ID와 `evidence_ids`를 둔다. 기본 질문은 `follow_up_of`와 `parent_answer_id`가 null이다. 꼬리질문은 기본 질문 ID와 직전 확정 답변 ID를 참조한다. |
| 답변 C → D | D가 시도·답변 ID를 발급한다. 한 기본 문항의 연속 대화는 같은 시도 ID를 쓴다. 확정 이벤트 재전송은 같은 답변 ID를 재사용해 중복 저장·과금하지 않는다. `raw_transcript`와 `confirmed_text`를 별도 보관한다. 음성은 `input_mode=voice`, 길이는 오디오 초 단위다. 텍스트는 `input_mode=text`, 원문은 최초 입력, 길이는 0, 클립은 null이다. |
| 판단 B → D → C | `assessments`는 확정 답변별 충분 여부와 판단 이유를 담는다. 충분하면 이유를 화면에 표시한다. D는 사용자의 선택을 `choice`에 기록한다(계속 continue, 보류 skip, 선택 전 null). |
| 진행 D → C | `attempts`는 시도 생성순이다. 기본 답변 ID, 진행 상태(active/paused/completed), 확정된 꼬리 답변 수, 종료 사유와 이어 답할 질문 ID를 기록한다. 이어 답하기는 보류한 시도를 복원하고 재연습은 새 시도를 만든다. 같은 기본 문항에서 새 시도를 시작하거나 보류한 꼬리질문을 재개하면 다른 active 시도는 paused가 되고 종료 사유는 another_attempt_started가 된다. |
| 피드백 B → D → C | `answer_id`와 확정문 속 실제 인용 `quote`, 강점과 개선점을 전달한다. Q01 첫 문장은 확정문에서 가져온다. 전 문항의 `retry_sentence`는 근거가 부족하면 null이다. 전사·판단·코칭 실패 시 직전 기록을 보존하고 해당 단계만 재시도한다. |
| 결과 D → C | 분모는 10이다. 기본 문항별 최신 완료 시도의 기본 답변 ID를 `selected_answer_ids`에 담는다. `completed_questions`는 그 개수다. `retry_question_id`는 재연습을 추천하는 기본 문항 또는 null이다. 실제 이력은 attempts에서 조회한다. 선택된 시도의 기본·꼬리답변 중 음성 원문에서 같은 표현이 총 2회 이상 나오면 횟수와 실제 발화가 나온 질문 ID를 기록한다. 완료 0건이면 두 집계 배열은 비어 있다. |

**완료와 보류** 기본 답변만 제출하면 미완료다. 충분 여부와 관계없이 건너뛰면 미완료로 보류한다. 꼬리질문은 시도당 최대 2개이며 두 번째 답변까지 확정하면 완료한다. 첫 꼬리 답변이 충분하면 B가 해당 답변의 판단 이유를 반환하고 C가 이를 표시한다. D는 두 번째 질문 생성 전에 시도를 completed, end_reason=sufficient로 기록한다. 이때 choice는 null이다. 이미 제시된 질문을 건너뛰면 paused다.

v2.1은 기본 10문항과 문항별 꼬리질문 최대 2개를 사용한다. 기존 v2.0 기록은 당시 분모 3을 유지한다.

**버전 처리** v1 기록에는 시도별 꼬리 답변과 완료 근거가 없다. 기존 스냅샷은 v1로 유지하고 새 세션부터 v2를 사용한다. 소비자는 schema_version으로 구분한다. v1의 완료 수를 v2 진행률로 환산하지 않는다. 필드 변경 시 생산자·소비자를 확인하고 샘플과 검증기를 함께 수정한다.

### 재연습 전후 비교

`result.retry_comparisons`에는 같은 기본 문항을 두 번 이상 완료한 경우에만 항목이 생긴다. 화면은 `question_id`, `previous_answer_id`, `current_answer_id`로 최근 두 완료 시도의 기본 답변을 찾아 비교한다. 보류한 시도는 비교에서 제외한다.

두 기본 답변이 모두 음성이면 `voice_metrics`에 이전·현재 녹음 길이(`previous_seconds`, `current_seconds`)와 표현별 횟수(`phrases`의 `phrase`, `previous_count`, `current_count`)를 담는다. 후보 표현이 한쪽 기본 답변의 원본 전사에서 두 번 이상 등장하면 양쪽 횟수를 표시한다. 텍스트 답변이 포함되면 `voice_metrics`는 null이다.
