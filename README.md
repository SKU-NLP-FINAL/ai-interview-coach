# 자기소개서 기반 AI 모의면접

## Windows · macOS에서 처음 실행하기

Git과 [uv](https://docs.astral.sh/uv/getting-started/installation/)를 설치하고 저장소 루트에서 실행한다. PR 검증은 통합 브랜치를 선택한다.

```sh
git clone -b integration/team-runtime-dec11 https://github.com/SKU-NLP-FINAL/ai-interview-coach.git
cd ai-interview-coach
uv sync --locked --python 3.11
```

Windows PowerShell은 `Copy-Item .env.example .env`, macOS는 `cp .env.example .env`로 설정 파일을 만든다. 실제 PDF 질문·음성 전사·재연습 목표 평가를 사용하려면 .env의 OPENAI_API_KEY에 본인 키를 입력한다. PDF와 전사 음성은 해당 기능을 사용할 때 모델 공급자로 전송된다. 키 없이 PDF를 생략하면 샘플 질문, 텍스트 답변, 고정 전사 예시, 기록 저장·복습을 확인할 수 있다. 일반 답변 코칭과 꼬리질문 판단은 규칙 기반이다. 카메라 영상은 후속 범위다.

**터미널 1**에서 계정을 처음 한 번 생성하고 API를 실행한다. 계정을 만들 때 비밀번호를 직접 입력한다.

```sh
uv run --locked python -m core.archive demo
uv run --locked uvicorn api.app:app --host 127.0.0.1 --port 8011
```

**터미널 2**를 같은 저장소에서 열고 화면을 실행한다.

```sh
uv run --locked streamlit run app.py --server.address 127.0.0.1 --server.port 8511
```

브라우저에서 http://127.0.0.1:8511 에 접속한다. API 문서는 http://127.0.0.1:8011/docs 에 있다. 로그인 → 내 연습 자료에 직무와 `samples/interview.pdf` 등록 → 연습 시작 → Q04 이후 PDF 페이지·인용 확인 → 녹음 후 전사 수정·확정 또는 텍스트 입력 → 꼬리질문 → 완료 문항 다시 답하기 → 면접 종료 순으로 확인한다. 복습 화면에서 두 시도의 답변과 녹음을 확인한다. 두 터미널에서 Ctrl+C로 종료한 뒤 같은 폴더에서 다시 실행하면 종료한 기록이 남는다. 진행 중 기록은 종료 버튼으로 먼저 저장한다.

자동 검증은 `uv run --locked python scripts/check_sample.py`와 `uv run --locked python -m pytest -q`로 실행한다. 테스트는 합성 WAV와 대체 모델 응답을 사용한다.

## 종료한 면접 파일 받기

로그인 → 내 연습 자료 → 종료한 연습 → **기록 다운로드**에서 PDF 또는 MP4를 선택한다. **파일 준비** 후 다운로드 버튼을 누른다. 질문별 확정 답변과 저장된 피드백, 이전·최근 시도, 평가를 받은 재연습 목표가 포함된다. MP4는 각 답변의 복습 화면을 보여주면서 해당 답변의 원본 녹음을 재생한다. 텍스트 답변 구간은 무음이다. 내보내기는 저장한 데이터를 읽으므로 모델 호출이 필요하지 않다.

## 팀 협업 기록

## 역할과 모듈 경계

| 담당 | 구현할 모듈 경로 | 다른 파트에 전달하는 값 |
|---|---|---|
| A 경철님 | services/portfolio.py | PDF 페이지 목록과 확인된 자기소개서 인용. 근거가 된 페이지는 1부터 센다. |
| B 석현님 | services/questions.py, services/feedback.py | 직무와 A의 근거를 반영한 질문 10개. 답변별 강점, 개선점, 확정 전사문의 실제 인용. |
| C 동욱님 | app.py, ui/, services/speech.py | 카메라·마이크 녹화, 원본 전사와 교정 화면, 확정 답변 이벤트. D의 결과를 받아 영상·코칭·다시 연습 화면을 표시한다. |
| D 정현님 | core/session.py, core/schemas.py, evals/ | 세션·시도·답변 ID, 함수 호출 연결, 반복 표현 집계, 결과 화면용 데이터. 중복 확정과 재연습 기록을 관리한다. |

표의 경로는 향후 구현 위치다. 공통 데이터 예시는 [samples/session.json](samples/session.json), 필드 규칙은 [docs/data-contract.md](docs/data-contract.md)에 있다. 각자 같은 샘플로 먼저 개발한 뒤 함수를 교체한다.

## 4인 GitHub 협업과 병합 규칙

모든 기능은 최신 `develop`에서 새 작업 브랜치를 만들어 개발한다. 본인 계정으로 커밋하고 push한 뒤 다른 팀원에게 PR 리뷰를 요청한다. `develop`에는 리뷰를 통과한 기능을 합치고, `main`에는 통합 시연을 마친 버전을 병합한다.

| 작성자 | 첫 기능 브랜치 예시 | PR에서 확인할 결과 | 추천 리뷰어 |
|---|---|---|---|
| 경철님 | feat/pdf-evidence | 원문 근거와 페이지 번호가 연결된다. | 석현님 |
| 석현님 | feat/interview-coaching | 공통 3개에 더할 맞춤 질문 7개를 생성하고 확정 발언을 인용해 코칭한다. | 정현님 |
| 동욱님 | feat/video-answer | 기본·꼬리 답변을 녹음하고 전사를 수정·확정한다. 마이크 거부 시 텍스트로 진행한다. 영상 촬영·재생은 후속 PR에서 확인한다. | 정현님 |
| 정현님 | feat/session-results | 답변과 영상을 연결하고 반복 표현 집계와 재연습 결과를 반환한다. | 동욱님 |

### 최초 한 번만 하는 설정

정현님은 팀 Organization에 저장소 하나를 만들고 README로 main을 초기화한다. 방금 새로 clone한 저장소에서 아래 명령으로 develop을 먼저 게시한다. 이미 원격 develop이 있다면 `git switch develop`으로 이동해 최신 상태를 받는다.

```bash
git switch main
git pull --ff-only origin main
git switch -c develop
git push -u origin develop
git switch -c docs/team-setup
```

기존 docs/team-setup 브랜치나 PR이 있으면 해당 브랜치를 재사용하고 첫 PR의 base를 develop으로 지정한다. 새 docs/team-setup에서 시작하는 경우 ZIP을 내려받아 다음 명령을 실행한다.

```bash
unzip -o ~/Downloads/interview-repo-starter.zip
python3 scripts/check_sample.py
git add README.md docs samples scripts .github .gitignore
git diff --cached --stat
git commit -m "docs: 4인 브랜치 협업 규칙과 공통 JSON 추가"
git push -u origin docs/team-setup
```

첫 PR의 **base는 develop, compare는 docs/team-setup**이다. 제목은 `docs: 4인 브랜치 협업 규칙과 공통 JSON 추가`로 쓴다. 본문에는 “담당별 입력·출력과 기능 브랜치 병합 절차를 정의했습니다. 검증 명령은 python3 scripts/check_sample.py입니다. 각 파트에서 샘플 필드를 사용할 수 있는지 확인해 주세요.”를 넣고, 실행 결과를 첨부한다. 다른 팀원 1명이 승인하면 작성자가 병합한다.

### 각자 새 기능을 시작할 때

공통 규칙 PR이 develop에 들어간 뒤 아래처럼 작업을 시작한다. 경철님 예시이며 다른 팀원은 표의 브랜치 이름을 사용한다.

```bash
git fetch origin
git switch develop
git pull --ff-only origin develop
git switch -c feat/pdf-evidence
# 구현과 로컬 검증을 마친 뒤
git add services/portfolio.py
git commit -m "feat: 자기소개서 원문과 페이지 근거 추출"
git push -u origin feat/pdf-evidence
```

1. **이슈와 범위** — 한 이슈에 담당자·입력·출력·완료 기준을 적고, 작업 한 건마다 새 브랜치를 연다. PR에 관련 이슈를 `Refs #번호`로 연결한다. 통합 확인 뒤 이슈를 완료 처리한다.
2. **기능 PR** — base는 develop, compare는 본인의 작업 브랜치다. PR에 재현 명령이나 화면 조작, 실제 결과를 적는다. 코드 변경은 기능 경로에, 개인정보가 없는 가상 입력만 samples/에 둔다. 데이터 키는 snake_case, JSON은 UTF-8로 맞춘다.
3. **상호 리뷰** — 작성자 외 1명이 확인한다. 공통 JSON이 바뀌면 그 필드를 읽는 담당자를 리뷰어로 지정하고 샘플·계약·검증기를 함께 수정한다. 수정 요청은 같은 브랜치에 추가 커밋으로 반영한다.
4. **충돌 해결** — 충돌이 생기면 작성자가 작업 브랜치에서 `git fetch origin`, `git merge origin/develop`을 실행하고 충돌 파일을 두 담당자가 함께 확인한다. 해결한 파일을 add·commit하고 검증 뒤 같은 브랜치에 push한다.
5. **기능 병합** — 승인과 검증이 끝나면 작성자가 자신의 PR을 develop에 병합한다. 네 명 모두 작성·리뷰·병합에 참여한다. 다음 작업은 최신 develop에서 분기한다.
6. **시연·제출 병합** — 정현님은 develop에서 ‘PDF → 질문 10개 → 녹화 → 인용 피드백 → 재생’을 점검한다. develop → main 릴리스 PR에 기능 PR 링크와 시연 결과를 적고 타 팀원 승인 후 Create a merge commit으로 병합한다. 진행 중 오류는 fix 브랜치에서 수정하고 develop으로 먼저 병합한다.

실제 PDF·영상·전사문은 private_inputs/ 또는 recordings/에 두며 API 키는 로컬 .env 또는 .streamlit/secrets.toml에 둔다.

## 첫 통합 목표

샘플 PDF로 기본 10문항을 준비하고, Q01의 기본·꼬리 답변을 음성 또는 텍스트로 확정한다. 같은 문항을 다시 연습하다 보류해도 첫 완료 결과와 진행률 1/10이 유지되는지 확인한다. 이후 나머지 문항과 회차 집계, 재연습을 연결해 12월 14일 GitHub 코드·PPT·3분 이내 시연 영상을 제출한다.

## 로컬 REST API로 실행하기

저장소 루트에서 `uv sync --locked` 후 두 터미널을 연다.

```sh
# 터미널 1 · FastAPI
uv run uvicorn api.app:app --host 127.0.0.1 --port 8011
```

```sh
# 터미널 2 · Streamlit (macOS/Linux)
INTERVIEW_API_URL=http://127.0.0.1:8011 uv run streamlit run app.py --server.port 8511
```

API 문서는 http://127.0.0.1:8011/docs 에서 열 수 있다. 환경 변수를 생략하면 기존 단일 프로세스 모드로 실행된다. API는 단일 워커 메모리에 회차와 PDF를 보관한다. 서버 재시작 후 새 회차를 시작한다. PDF를 첨부하면 질문 생성 서버의 OPENAI_API_KEY로 PDF를 OpenAI에 보내 맞춤 질문 7개를 생성한다. 기본 모델은 gpt-4.1-mini이며 OPENAI_QUESTION_MODEL로 변경할 수 있다. PDF 없이 시작하면 고정 샘플로 연습한다. 꼬리질문과 충분성 판단은 B 연결 전 샘플이다. 기본 문항 완료 수는 10개까지, 한 번씩 진행할 때 전체 질문 수는 최대 30개다.

| 요청 | 기능 |
|---|---|
| POST /sessions | 폼으로 target_role, 선택 job_description·pdf를 받고 회차와 기본 10문항 반환 |
| POST /sessions/{sid}/attempts | question_id를 받아 새 시도와 기본 답변 ID 발급 |
| PUT /sessions/{sid}/attempts/{tid}/answers/{aid} | 발급된 답변 확정. 동일 내용 재전송은 saved=false, 확정 내용 변경은 409 |
| POST /sessions/{sid}/attempts/{tid}/answers/{aid}/assessment | 판단 이유·다음 질문과 슬롯 또는 완료 결과 반환. 동일 요청 처리 중에는 202, 완료 후에는 기존 응답 반환 |
| PATCH /sessions/{sid}/attempts/{tid} | parent_answer_id와 상태(paused/active)로 보류·복원 |
| GET /sessions/{sid}/result | 현재 진행률·반복 표현·답변 이력과 코칭 조회 |

### 팀 계정으로 연습 기록 보관하기

FastAPI가 실행될 컴퓨터에서 프로젝트 루트를 열고 다음 명령을 실행한다. 두 계정의 비밀번호는 각각 프롬프트에 입력한다. 계정 생성은 처음 한 번만 필요하다.

```sh
export INTERVIEW_DATA_DIR="$HOME/.local/share/interview-coach"
.venv/bin/python -m core.archive demo1
.venv/bin/python -m core.archive demo2
.venv/bin/python -m uvicorn api.app:app --port 8011
```

새 터미널에서 같은 프로젝트를 열고 화면을 실행한다.

```sh
INTERVIEW_API_URL=http://127.0.0.1:8011 .venv/bin/python -m streamlit run app.py
```

로그인 후 **내 연습 자료**에서 공고명·직무·본문·자기소개서 버전을 입력한다. 다른 버전으로 연습할 때는 새 자료를 추가한다. PDF는 선택 사항이다. 음성 답변을 확정하면 녹음이 서버에 업로드된다. **면접 종료**를 누르면 일부 문항만 답한 회차도 저장된다. 다시 로그인하면 자료별 종료 날짜를 골라 질문·확정문·녹음·피드백을 복습할 수 있다. 꼬리답변 피드백과 전후 평가는 복습 화면에서도 요청할 수 있다. 저장된 기록을 열거나 다시 듣는 데에는 모델 호출이 발생하지 않는다.

자료·녹음은 서버의 지정 디렉터리에 보관한다. 재시작할 때 같은 경로를 사용한다. 이 모드도 단일 워커로 실행하며 진행 중인 회차는 서버 재시작 후 이어갈 수 없다. PDF 맞춤 질문 및 실제 피드백을 시연하려면 FastAPI 프로세스에 `OPENAI_API_KEY`를 설정한다. 실시간 음성 전사에도 실제 모델을 쓰려면 Streamlit 프로세스에도 키를 설정한다. 저장 경로를 설정하지 않은 서버와 기존 로컬 샘플 모드는 임시 연습용이다. 로그인 시도 횟수 제한이 없으므로 외부 공개 서비스가 아닌 단일 서버 팀 데모 용도로만 사용한다.
