# Contest

공모전을 매주 모아 IT·Non-IT로 나눠 GitHub Issue로 발행하는 봇입니다.

- IT·데이터·AI 공모전 구독: **[ysl-bots/Contest-Subscribe-IT](https://github.com/ysl-bots/Contest-Subscribe-IT)** ← Watch
- 그 외 분야 공모전 구독: **[ysl-bots/Contest-Subscribe-Non-IT](https://github.com/ysl-bots/Contest-Subscribe-Non-IT)** ← Watch
- 이 저장소: 수집·분류·추출 코드, 주간 워크플로, 처리 이력 (`data/state.json`)

## 동작 방식
```
[classify job]  collect(위비티·링커리어 전체 분야) → dedupe(마감·처리 이력·소스 간 같은 공모전: 제목 유사도+주최+마감)
                → classify(Gemini Flash 결정 모델로 IT 판정, 애매한 건만 LLM 재판정)
                → 신규 건을 트랙(IT/Non-IT)별 대기열(pending)에 저장 → state.json 커밋

[publish-it]    IT 대기열 마감순 최대 50건 → fetch(상세·포스터) → extract(VLM) → validate
                → render → Contest-Subscribe-IT에 Issue → state.json 커밋
                (VLM이 비IT 분야로 판정한 건은 Non-IT 대기열로 전달)

[publish-non-it] Non-IT 대기열로 같은 과정 → Contest-Subscribe-Non-IT에 Issue → state.json 커밋
```
트랙마다 VLM 추출이 최대 50건이기 때문에 job을 3개로 나눴습니다. 설계 문서는 [SPEC.md](SPEC.md)에 있습니다.  

## 설정
Settings → Secrets and variables → Actions

| 종류 | 이름 | 필수 | 설명 |
|---|---|---|---|
| Secret | `GEMINI_API_KEY` | ✅ | Gemini API 키. 없으면 발행하지 않고 실패 (`--no-llm`·`--dry-run` 제외) |
| Secret | `ISSUE_TOKEN` | ✅ | fine-grained PAT (Permissions: `Issues: Read and write`, `Administration: Read and write` |
| Secret | `CLAUDE_CODE_OAUTH_TOKEN` | 선택 | PR 자동 리뷰(`claude-review.yml`)용 Claude 구독 토큰. `claude setup-token`으로 발급. 없으면 리뷰 job만 실패 |
| Variable | `ISSUE_REPO` | 선택 | IT 발행 저장소 (기본 `ysl-bots/Contest-Subscribe-IT`) |
| Variable | `NON_IT_ISSUE_REPO` | 선택 | Non-IT 발행 저장소 (기본 `ysl-bots/Contest-Subscribe-Non-IT`) |
| Variable | `VLM_MODEL` / `VLM_FALLBACK_MODEL` | 선택 | 추출 주·대체 모델 (기본 `gemini-3.8-flash`) |
| Variable | `VLM_EFFORT` | 선택 | 추출 effort (기본 `low`) |
| Variable | `CLASSIFIER_MODEL` / `CLASSIFIER_EFFORT` | 선택 | IT 분류 1차 결정 모델 (기본 `gemini-3.8-flash` / `low`) |
| Variable | `CLASSIFIER_FALLBACK_MODEL` / `CLASSIFIER_FALLBACK_EFFORT` | 선택 | 1차가 unsure·실패한 건 2차 분류 LLM (기본 `gemini-3.8-flash` / `low`) |

Settings → Actions → General → Workflow permissions는 **Read and write**여야 처리 이력을 커밋할 수 있습니다.

### Gemini API 연결
1. [Google AI Studio](https://aistudio.google.com/apikey)에서 API 키를 만듭니다.
2. `gh secret set GEMINI_API_KEY -R <owner>/<repo>`를 실행하고 프롬프트에 키를 붙여넣습니다.
3. Actions → weekly-digest를 `dry_run`으로 실행해 확인합니다.

## 수동 실행
Actions → **weekly-digest** → Run workflow
- `dry_run` 체크(기본값): Issue를 만들지 않고 트랙별 결과 마크다운을 각 job의 Summary에 출력
- `dry_run` 해제: 실제 Issue 생성 + 처리 이력 커밋

Actions → **refresh-issue** → Run workflow: 이미 발행한 Issue 번호를 넣으면 다시 추출해 본문을 고칩니다.

## 로컬 실행
```bash
pip install -e ".[dev]"
export GEMINI_API_KEY=...                                # LLM을 쓸 때
pytest -q                                                # 오프라인 단위 테스트
python -m contest_digest run --dry-run --offline         # fixture로 실행 (분류 + IT·Non-IT 둘 다)
python -m contest_digest classify                        # 수집·분류만 하고 대기열 저장
python -m contest_digest run --track it --no-classify    # 저장된 IT 대기열만 처리·발행
python -m contest_digest run --dry-run --no-llm          # 실제 소스, LLM 없이
python -m contest_digest -v run --dry-run --max-items 3  # 분류 판정 근거(모델·사유)까지 로그로 확인
python -m contest_digest collect --sources wevity        # 목록 수집 결과만
python -m contest_digest check-model                     # Gemini API 인증·모델 ID 확인 (과금 없음)
```

## 구독자 메일 오염 방지
- 두 발행 저장소 모두 상호작용 제한이 걸려 있어 외부인이 Issue/Comment를 쓸 수 없습니다. 
- 발행한 Issue는 바로 잠가서 댓글을 막습니다.
- 갱신이나 잠금에 실패하면 발행은 계속하고 로그에 경고만 남깁니다. 토큰 권한을 확인하세요.

## 처리 이력 (`data/state.json`)
- `status`: `sent`(발송) · `skipped`(마감) · `pending`(분류 끝, 발행 대기·상한·오류로 이월)
- `it`: 트랙. `true`면 IT, `false`면 Non-IT
- `pending`은 목록 정보를 함께 저장해 다음 실행에서 재분류 없이 마감순으로 처리합니다.
- 마감 후 90일이 지난 항목은 자동으로 지웁니다.

## 수집 원칙
- 각 소스의 robots.txt를 준수하며 같은 호스트에는 요청 사이에 2초 이상 간격을 둡니다. 수집은 주 1회입니다.
- 원문 본문과 포스터는 재게시하지 않고 구조화된 요약과 원문 링크만 게시합니다.
