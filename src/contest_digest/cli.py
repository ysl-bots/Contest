"""명령행 진입점: collect / classify / run / check-model."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys

from .config import TRACKS, Settings, today_kst
from .extract import Extractor
from .http import HttpClient
from .llm import has_credentials, make_client
from .offline import FixtureHttp
from .pipeline import classify_new, collect, process, save_marks
from .publish import create_issue, get_issue, lock_issue, renew_interaction_limit, update_issue
from .refresh import refresh
from .sources import SOURCES
from .state import State


def _http(args, settings: Settings):
    if args.offline:
        return FixtureHttp()
    return HttpClient(settings.user_agent, delay=settings.request_delay)


def cmd_collect(args, settings: Settings) -> int:
    listings, failures = collect(_http(args, settings), settings, args.sources)
    for it in listings:
        print(json.dumps({**it.__dict__, "apply_end": str(it.apply_end)}, ensure_ascii=False))
    for name, err in failures.items():
        print(f"[실패] {name}: {err}", file=sys.stderr)
    return 1 if failures and not listings else 0


def _missing_credentials(args) -> bool:
    """발행·상태 저장을 하는 실행인데 API 키가 없는가. 메타데이터만으로 조용히 발행되는 것을 막는다."""
    if args.no_llm or getattr(args, "dry_run", False) or has_credentials():
        return False
    logging.error("Gemini API 키 없음 (GEMINI_API_KEY) → 중단. LLM 없이 실행하려면 --no-llm을 지정하세요")
    return True


def _use_llm(args, settings: Settings) -> bool:
    if args.no_llm:
        return False
    if not has_credentials():
        logging.warning("Gemini API 키 없음 (GEMINI_API_KEY) "
                        "→ LLM 없이 키워드 분류·메타데이터만 사용")
        return False
    return True


def _classify(args, settings: Settings, http, state: State, today, use_llm: bool) -> bool:
    """수집·분류해 신규 건을 트랙별 pending으로 넣는다. 모든 소스가 실패하면 False."""
    cr = classify_new(settings, http, state, today, args.sources, use_llm=use_llm)
    if args.verbose:
        for key, v in cr.verdicts.items():
            logging.debug("분류 %s %s %s (%s, %s)", "IT    " if v.is_it else "Non-IT", key,
                          cr.titles.get(key, "")[:40], v.reason, v.by)
    if len(cr.failures) == len(args.sources):
        logging.error("모든 소스 수집 실패")
        return False
    return True


def _publish(settings: Settings, result) -> int | None:
    repo = settings.repo_for(result.track)
    issue = None
    if result.contests:
        issue = create_issue(settings.github_token, repo, result.title, result.body, [settings.issue_label])
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            Path("manual-published.txt").write_text(f"{repo}#{issue}\n")
        logging.info("[%s] %s Issue #%d 생성", result.track, repo, issue)
        try:
            lock_issue(settings.github_token, repo, issue)
        except Exception as exc:  # noqa: BLE001 - 이미 발행됐으므로 상태 저장은 계속한다
            logging.warning("Issue #%d 잠금 실패: %s", issue, exc)
    else:
        logging.info("[%s] 신규 0건: Issue 생성 생략", result.track)
    try:
        expires = renew_interaction_limit(settings.github_token, repo)
        logging.info("%s 상호작용 제한(협업자만) 갱신, 만료 %s", repo, expires)
    except Exception as exc:  # noqa: BLE001 - 토큰에 Administration 권한이 없으면 실패
        logging.warning("%s 상호작용 제한 갱신 실패 (ISSUE_TOKEN에 Administration 쓰기 권한 필요): %s", repo, exc)
    return issue


def _save(state: State, settings: Settings, today) -> None:
    state.prune(today, settings.state_retention_days)
    state.save(settings.state_path, today)


def cmd_classify(args, settings: Settings) -> int:
    """수집·분류만 하고 상태를 저장한다. 발행은 트랙별 run --no-classify가 맡는다."""
    if _missing_credentials(args):
        return 1
    today = today_kst().date()
    state = State.load(settings.state_path)
    if not _classify(args, settings, _http(args, settings), state, today, _use_llm(args, settings)):
        return 1
    _save(state, settings, today)
    return 0


def cmd_run(args, settings: Settings) -> int:
    if _missing_credentials(args):
        return 1
    if args.max_items is not None:
        settings.max_items = args.max_items
    use_llm = _use_llm(args, settings)
    today = today_kst().date()
    state = State.load(settings.state_path)
    http = _http(args, settings)
    if not args.no_classify and not _classify(args, settings, http, state, today, use_llm):
        if not args.dry_run:
            return 1

    code = 0
    tracks = list(TRACKS) if args.track == "all" else [args.track]
    for track in tracks:
        result = process(settings, http, state, today, track, use_llm=use_llm)
        if result.failed:
            logging.warning("[%s] VLM 추출 실패 %d/%d건 → 다음 실행으로 이월", track, result.failed, result.attempted)
            if result.failed == result.attempted:
                logging.error("[%s] VLM 추출이 모두 실패해 발행하지 않음", track)
                code = 1
                continue
        if args.dry_run:
            print(f"# {result.title}\n")
            print(result.body)
            print()
            logging.info("dry-run [%s]: 발송 대상 %d건, 이월 %d건, 트랙 이동 %d건",
                         track, len(result.contests), result.deferred, result.moved)
            continue
        issue = _publish(settings, result)
        save_marks(state, result, today, issue)
    if args.dry_run:
        logging.info("dry-run: Issue 생성·상태 저장 생략")
        return code
    _save(state, settings, today)
    return code


def cmd_refresh(args, settings: Settings) -> int:
    """이미 발행한 Issue를 VLM으로 다시 추출해 본문을 고친다."""
    issues = {t: n for t, n in (("it", args.it_issue), ("non-it", args.non_it_issue)) if n}
    if not issues or not has_credentials():
        logging.error("Issue 번호(--it-issue·--non-it-issue)와 GEMINI_API_KEY가 필요합니다")
        return 1
    state = State.load(settings.state_path)
    published = {t: get_issue(settings.github_token, settings.repo_for(t), n) for t, n in issues.items()}
    http = _http(args, settings)
    result = refresh(settings, http, state, published, Extractor(settings, http))
    logging.info("재추출 %d건, 실패 %d건", result.attempted, result.failed)
    if result.failed == result.attempted:
        logging.error("모두 실패해 Issue를 고치지 않음")
        return 1
    for track, body in result.bodies.items():
        if args.dry_run:
            print(f"# {settings.repo_for(track)}#{issues[track]}\n\n{body}\n")
        else:
            update_issue(settings.github_token, settings.repo_for(track), issues[track], body)
            logging.info("%s Issue #%d 본문 수정", settings.repo_for(track), issues[track])
    if not args.dry_run:
        result.apply(state, issues)
        state.save(settings.state_path, today_kst().date())
    return 0


def cmd_check_model(args, settings: Settings) -> int:
    """API 키로 Models API를 호출해 인증과 설정된 모델 ID를 확인한다 (토큰 과금 없음)."""
    from google.genai import errors

    if not has_credentials():
        print("✗ Gemini API 키 없음 (GEMINI_API_KEY)")
        return 1
    client = make_client()
    roles = [("VLM", settings.vlm_model, settings.vlm_effort),
             ("VLM 대체", settings.vlm_fallback_model, settings.vlm_effort),
             ("분류 1차", settings.classifier_model, settings.classifier_effort),
             ("분류 2차", settings.classifier_fallback_model, settings.classifier_fallback_effort)]
    ok = True
    for role, model, effort in roles:
        try:
            m = client.models.get(model=model)
        except errors.ClientError as exc:
            if exc.code == 404:
                print(f"✗ [{role}] {model}: 모델 없음")
                ok = False
                continue
            print(f"✗ 요청 실패 (API 키·권한 확인): {exc}")  # 잘못된 키는 400, 권한 문제는 401·403
            return 1
        print(f"✓ [{role}] {model} ({m.display_name}) effort={effort}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="contest_digest")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--sources", nargs="+", default=list(SOURCES), choices=list(SOURCES))
        p.add_argument("--offline", action="store_true", help="tests/fixtures HTML로 실행")

    p_collect = sub.add_parser("collect", help="목록 수집 결과를 JSON Lines로 출력")
    common(p_collect)
    p_classify = sub.add_parser("classify", help="수집·분류해 신규 건을 트랙별 대기열(pending)에 저장")
    common(p_classify)
    p_classify.add_argument("--no-llm", action="store_true", help="LLM 없이 키워드로 분류")
    p_run = sub.add_parser("run", help="(분류 후) 트랙별 추출·발행")
    common(p_run)
    p_run.add_argument("--track", choices=[*TRACKS, "all"], default="all", help="발행할 트랙 (기본 all)")
    p_run.add_argument("--no-classify", action="store_true", help="수집·분류 없이 저장된 대기열만 처리")
    p_run.add_argument("--dry-run", action="store_true", help="Issue 생성·상태 저장 없이 마크다운만 출력")
    p_run.add_argument("--no-llm", action="store_true", help="VLM 없이 메타데이터만 사용")
    p_run.add_argument("--max-items", type=int, help="트랙별 처리 상한")
    p_refresh = sub.add_parser("refresh", help="이미 발행한 Issue를 다시 추출해 본문 수정")
    p_refresh.add_argument("--it-issue", type=int, help="IT 발행 저장소의 Issue 번호")
    p_refresh.add_argument("--non-it-issue", type=int, help="Non-IT 발행 저장소의 Issue 번호")
    p_refresh.add_argument("--dry-run", action="store_true", help="Issue·상태를 바꾸지 않고 결과만 출력")
    p_refresh.set_defaults(offline=False)
    sub.add_parser("check-model", help="Gemini API 인증과 설정된 모델 ID 확인 (과금 없음)")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    settings = Settings()
    handlers = {"collect": cmd_collect, "classify": cmd_classify, "run": cmd_run, "refresh": cmd_refresh,
                "check-model": cmd_check_model}
    return handlers[args.cmd](args, settings)
