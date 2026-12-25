"""refresh 단계: 이미 발행한 Issue의 공모전을 다시 추출해 본문을 고친다."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from .config import KST, Settings
from .extract import Extractor
from .http import HttpClient
from .models import Contest, Detail, Listing
from .pipeline import _detail_says_other_track
from .render import render
from .sources import SOURCES
from .state import State
from .validate import finalize

log = logging.getLogger(__name__)

_LINK = re.compile(r"^(### |- )\[(.*)\]\((https://(?:linkareer\.com/activity/(\d+)|www\.wevity\.com/\S*?[?&]ix=(\d+)))\)(.*)$", re.M)
_END = re.compile(r"마감(?:\*\*)? (\d{4}-\d{2}-\d{2})")


def parse_body(body: str, state: State) -> tuple[list[Listing], list[Listing]]:
    """발행된 본문에서 (상단 공모전, 토글 항목)을 되살린다. 발송이 끝난 건은 state에 URL이 없다."""
    listed, excluded = [], []
    for m in _LINK.finditer(body):
        source, id_ = ("linkareer", m[4]) if m[4] else ("wevity", m[5])
        item = state.items.get(f"{source}:{id_}", {})
        head = m[1] == "### "
        # 상단 항목의 마감일은 제목 다음 줄, 토글 항목은 같은 줄에 있다
        end = _END.search(body[m.end():].lstrip("\n").split("\n", 1)[0] if head else m[6])
        title = item.get("title") or m[2].replace("\\|", "|").replace("\\~", "~")
        (listed if head else excluded).append(
            Listing(source, id_, title, m[3], item.get("host"), date.fromisoformat(end[1]) if end else None))
    return listed, excluded


@dataclass
class RefreshResult:
    bodies: dict[str, str] = field(default_factory=dict)
    tracks: dict[str, list[str]] = field(default_factory=dict)  # 키 → 실린 트랙. 비어 있으면 토글로 내려간 건
    attempted: int = 0
    failed: int = 0

    def apply(self, state: State, issues: dict[str, int]) -> None:
        for key, tracks in self.tracks.items():
            item = state.items.get(key)
            if not item or item.get("status") != "sent":
                continue
            if tracks:
                item.update(it=tracks[0] == "it", issue=issues[tracks[0]],
                            sent_in=list(dict.fromkeys([*(item.get("sent_in") or []), *tracks])))
            else:
                item.update(status="skipped", issue=None)


def refresh(settings: Settings, http: HttpClient, state: State, published: dict[str, dict],
            extractor: Extractor) -> RefreshResult:
    """트랙별 Issue(GitHub API 응답)를 다시 추출한다. D-day와 섹션은 발행일 기준을 유지한다."""
    result = RefreshResult()
    days = {t: datetime.fromisoformat(i["created_at"].replace("Z", "+00:00")).astimezone(KST).date()
            for t, i in published.items()}
    contests: dict[str, list[Contest]] = {t: [] for t in published}
    excluded: dict[str, list[Listing]] = {t: [] for t in published}
    origin: dict[str, tuple[Listing, list[str]]] = {}
    for track, issue in published.items():
        listed, excluded[track] = parse_body(issue["body"], state)
        for it in listed:
            origin.setdefault(it.key, (it, []))[1].append(track)

    sources: dict = {}
    for key, (listing, tracks) in origin.items():
        today = days[tracks[0]]
        result.attempted += 1
        try:
            if listing.source not in sources:
                sources[listing.source] = SOURCES[listing.source](http, settings.max_pages, today)
            contest = extractor.extract(sources[listing.source].fetch(listing), today)
        except Exception as exc:  # noqa: BLE001 - 원문이 내려간 건은 기존 메타데이터로 남긴다
            log.warning("%s 상세 수집 실패: %s", key, exc)
            contest = finalize(None, Detail(listing, ""), ["원문을 다시 불러오지 못함 (메타데이터만)"])
            contest.extraction_failed = True
        if contest.extraction_failed:
            result.failed += 1
        elif len(tracks) == 1 and _detail_says_other_track(contest, tracks[0] == "it"):
            other = "non-it" if tracks[0] == "it" else "it"
            if other in published:  # process와 같은 기준: 애매하면 두 트랙, 분명한 비IT면 이동
                tracks = [*tracks, other] if tracks[0] == "non-it" or contest.is_it else [other]
        if not contest.is_listed:
            log.info("%s 토글로 이동: %s", key, listing.title[:40])
        for t in tracks:
            if contest.is_listed:
                contests[t].append(contest)
            else:
                excluded[t].append(listing)
        result.tracks[key] = tracks if contest.is_listed else []

    for t in published:
        result.bodies[t] = render(contests[t], days[t], settings.urgent_days, t, excluded[t])
    return result
