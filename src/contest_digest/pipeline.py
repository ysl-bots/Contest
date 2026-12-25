"""collect → dedupe → classify(트랙 배정) / 트랙별 fetch → extract/validate → render 오케스트레이션.

classify 단계는 신규 건을 IT·Non-IT로 나눠 모두 pending으로 상태에 넣는다.
process 단계는 트랙 하나의 pending을 처리하므로 트랙마다 별도 job으로 나눠 돌릴 수 있다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from .classify import Classifier, Verdict, classify_by_keyword
from .config import NON_IT_CATEGORIES, NOT_COMPETITION_KEYWORDS, Settings
from .extract import Extractor, metadata_only
from .filters import is_same_contest, select_new
from .http import HttpClient
from .models import Contest, Listing
from .render import render, title
from .sources import SOURCES
from .state import PENDING, State

log = logging.getLogger(__name__)


@dataclass
class Mark:
    """상태 파일에 기록할 항목. 발송한 건은 Issue 번호가 나중에 채워진다."""

    listing: Listing
    is_it: bool
    apply_end: date | None = None
    status: str = "skipped"  # sent · skipped · pending
    moved: bool = False  # 상세를 보고 다른 트랙으로 옮긴 건
    both: bool = False  # 융합 공모전: 이 트랙에서 보낸 뒤 다른 트랙에도 보낸다


@dataclass
class ClassifyResult:
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    titles: dict[str, str] = field(default_factory=dict)
    collected: int = 0
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def it(self) -> int:
        return sum(1 for v in self.verdicts.values() if v.is_it)

    @property
    def non_it(self) -> int:
        return len(self.verdicts) - self.it


@dataclass
class RunResult:
    track: str = "it"
    contests: list[Contest] = field(default_factory=list)
    excluded: list[Listing] = field(default_factory=list)  # 공모전 기준 미달. 본문 맨 아래 접어서 보여준다
    marks: list[Mark] = field(default_factory=list)
    title: str = ""
    body: str = ""
    attempted: int = 0  # VLM 추출을 시도한 건수
    failed: int = 0  # 그중 모두 실패해 다음 실행으로 넘긴 건수

    @property
    def deferred(self) -> int:
        return sum(1 for m in self.marks if m.status == PENDING and m.is_it == (self.track == "it"))

    @property
    def moved(self) -> int:
        """상세를 보고 다른 트랙으로 넘긴 건수."""
        return sum(1 for m in self.marks if m.status == PENDING and m.is_it != (self.track == "it"))


def collect(http: HttpClient, settings: Settings, names: list[str],
            today: date | None = None) -> tuple[list[Listing], dict[str, str]]:
    listings, failures = [], {}
    for name in names:
        try:
            got = SOURCES[name](http, settings.max_pages, today).collect()
            log.info("%s: %d건 수집", name, len(got))
            listings += got
        except Exception as exc:  # noqa: BLE001 - 소스 하나가 실패해도 계속
            log.exception("%s 수집 실패", name)
            failures[name] = f"{type(exc).__name__}: {exc}"
    return listings, failures


def _by_deadline(items: list[Listing]) -> list[Listing]:
    return sorted(items, key=lambda x: (x.apply_end or date.max, x.key))


def _detail_says_other_track(contest: Contest, is_it: bool) -> bool:
    if is_it:
        return contest.category in NON_IT_CATEGORIES
    # Non-IT → IT는 VLM의 is_it 판단과 IT 분야 category가 모두 맞을 때만 (오탐으로 IT 이슈가 오염되지 않게)
    return contest.is_it is True and bool(contest.category) and contest.category not in NON_IT_CATEGORIES


def duplicate_pending(state: State) -> set[str]:
    """대기열 안에서 이미 처리한 건이나 다른 대기 건과 같은 공모전인 pending 키.

    수집 시점 dedupe 이후(또는 판정 규칙 개선 전)에 쌓인 중복을 발행 직전에 한 번 더 거른다.
    전체 state 기준이고 키 순서로 남길 건을 정하므로 IT·Non-IT job이 같은 결론을 낸다.
    """
    fps = state.fingerprints()
    known = [fp for k, fp in fps.items() if state.items[k].get("status") != PENDING]
    dup = set()
    for key in sorted(k for k in fps if state.items[k].get("status") == PENDING):
        if state.sent_in(key):  # 융합 공모전이 다른 트랙 차례를 기다리는 중. 그 사이 생긴 중복과 비교하지 않는다
            known.append(fps[key])
        elif any(is_same_contest(fps[key], k) for k in known):
            dup.add(key)
        else:
            known.append(fps[key])
    return dup


def classify_new(settings: Settings, http: HttpClient, state: State, today: date, names: list[str],
                 use_llm: bool = True, classifier: Classifier | None = None) -> ClassifyResult:
    """신규 건을 수집·분류해 트랙(it 여부)과 함께 pending으로 state에 넣는다."""
    result = ClassifyResult()
    listings, result.failures = collect(http, settings, names, today)
    result.collected = len(listings)
    pending_keys = {it.key for it in state.pending()}
    new = select_new(listings, state.seen() | pending_keys, today, list(state.fingerprints().values()))

    if use_llm and classifier is None:
        classifier = Classifier(settings)
    result.verdicts = classifier.classify(new) if classifier else classify_by_keyword(new)
    result.titles = {it.key: it.title for it in new}
    for listing in new:
        v = result.verdicts[listing.key]
        state.mark(listing.key, today, listing.apply_end, None, title=listing.title,
                   is_it=v.is_it, status=PENDING, listing=listing, both=v.both)
    for src, err in result.failures.items():
        log.warning("소스 수집 실패 %s: %s", src, err)
    log.info("수집 %d건 → 신규 %d건 (IT %d, Non-IT %d)", result.collected, len(new), result.it, result.non_it)
    return result


def process(settings: Settings, http: HttpClient, state: State, today: date, track: str,
            use_llm: bool = True, extractor: Extractor | None = None) -> RunResult:
    """트랙 하나의 pending을 마감순으로 최대 max_items건 상세 수집·추출·렌더링한다."""
    is_it = track == "it"
    result = RunResult(track)
    queue = []
    dups = duplicate_pending(state)
    for it in _by_deadline(state.pending(is_it)):
        if it.key in dups:
            log.info("[%s] 중복 제외: %s", track, it.title)
            result.marks.append(Mark(it, is_it, it.apply_end))  # 이미 처리했거나 대기 중인 같은 공모전
        elif it.apply_end and it.apply_end < today:
            result.marks.append(Mark(it, is_it, it.apply_end))  # 대기 중 마감
        elif any(w in it.title for w in NOT_COMPETITION_KEYWORDS):
            result.excluded.append(it)  # 서포터즈 등 활동형 모집
            result.marks.append(Mark(it, is_it, it.apply_end))
        else:
            queue.append(it)
    todo, overflow = queue[: settings.max_items], queue[settings.max_items:]
    for listing in overflow:
        result.marks.append(Mark(listing, is_it, listing.apply_end, PENDING))
    log.info("[%s] 대기 %d건 → 처리 %d건, 다음으로 이월 %d건", track, len(queue), len(todo), len(overflow))

    if use_llm and extractor is None:
        extractor = Extractor(settings, http)
    sources: dict = {}
    for listing in todo:
        try:
            if listing.source not in sources:
                sources[listing.source] = SOURCES[listing.source](http, settings.max_pages, today)
            detail = sources[listing.source].fetch(listing)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s 상세 수집 실패: %s", listing.key, exc)
            result.marks.append(Mark(listing, is_it, listing.apply_end, PENDING))  # 다음 실행에서 재시도
            continue
        end = detail.apply_end or listing.apply_end
        if end and end < today:
            result.marks.append(Mark(listing, is_it, end))
            continue
        contest = extractor.extract(detail, today) if extractor else metadata_only(detail)
        result.attempted += 1
        if contest.extraction_failed:
            # 공모전 여부·보상을 확인하지 못했으므로 싣지 않고 다음 실행에서 재시도한다
            result.failed += 1
            result.marks.append(Mark(listing, is_it, end, PENDING))
            continue
        both = state.is_both(listing.key)
        if not both and not state.was_moved(listing.key) and _detail_says_other_track(contest, is_it):
            if not is_it or contest.is_it:
                # 목록 판정과 상세 판정이 엇갈리는 애매한 건: 이 트랙에서 보내고 다른 트랙에도 보낸다
                log.info("%s 융합/애매로 두 트랙 발송: %s", listing.key, listing.title[:40])
                both = True
            else:
                # 상세를 보고 나서야 분명한 비IT로 드러난 경우 넘긴다. 한 번 옮긴 건은 다시 옮기지 않아 왕복을 막는다
                log.info("%s 트랙 이동 (%s → %s): %s", listing.key, track, "non-it" if is_it else "it", listing.title[:40])
                result.marks.append(Mark(listing, not is_it, end, PENDING, moved=True))
                continue
        if not contest.is_listed:
            # 상세를 보고 단발성 대회·현금성 보상 기준에 맞지 않는 모집으로 드러난 경우
            log.info("%s 공모전 아님·현금성 보상 없음으로 제외: %s", listing.key, listing.title[:40])
            result.excluded.append(listing)
            result.marks.append(Mark(listing, is_it, end))
            continue
        result.contests.append(contest)
        result.marks.append(Mark(listing, is_it, end, "sent", both=both))

    result.title = title(result.contests, today, track)
    result.body = render(result.contests, today, settings.urgent_days, track, result.excluded)
    return result


def run(settings: Settings, http: HttpClient, state: State, today: date, names: list[str],
        use_llm: bool = True, extractor: Extractor | None = None,
        classifier: Classifier | None = None, track: str = "it") -> RunResult:
    """classify + 트랙 하나 처리 (테스트·단일 실행용)."""
    classify_new(settings, http, state, today, names, use_llm, classifier)
    return process(settings, http, state, today, track, use_llm, extractor)


def save_marks(state: State, result: RunResult, today: date, issue: int | None) -> None:
    for m in result.marks:
        sent = m.status == "sent"
        state.mark(m.listing.key, today, m.apply_end, issue if sent else None, title=m.listing.title, host=m.listing.host,
                   is_it=m.is_it, status=m.status if not sent or issue else PENDING, listing=m.listing,
                   moved=m.moved, both=m.both)
        other = "non-it" if m.is_it else "it"
        if sent and issue and m.both and other not in state.sent_in(m.listing.key):
            # 융합 공모전: 다른 트랙 대기열에 넣는다. moved로 표시해 그 트랙에서 다시 되돌리지 않게 한다
            state.mark(m.listing.key, today, m.apply_end, None, title=m.listing.title, host=m.listing.host,
                       is_it=not m.is_it, status=PENDING, listing=m.listing, moved=True)
