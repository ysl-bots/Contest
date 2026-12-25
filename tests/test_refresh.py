from datetime import date

import pytest

from contest_digest import cli
from contest_digest.config import Settings
from contest_digest.extract import metadata_only
from contest_digest.models import Listing
from contest_digest.pipeline import process, save_marks
from contest_digest.refresh import parse_body, refresh
from contest_digest.render import render
from contest_digest.state import State

URL = "https://www.wevity.com/?c=find&s=1&gbn=view&ix="


class Fake:
    """키별로 덮어쓸 필드를 받아 VLM 결과를 흉내 낸다."""

    def __init__(self, **over):
        self.over = over

    def extract(self, detail, today):
        c = metadata_only(detail)
        for k, v in self.over.get("k" + detail.listing.id, {}).items():
            setattr(c, k, v)
        return c


def pending(state, today, *ids, is_it=True):
    for i in ids:
        it = Listing("wevity", i, f"[특집] 제목 {i} | A~B", URL + i, "주최")
        state.mark(it.key, today, None, None, title=it.title, is_it=is_it, status="pending", listing=it)


@pytest.mark.parametrize("reward,listed", [("cash", True), ("goods", True), ("undecided", True), (None, True), ("none", False)])
def test_reward_decides_section(http, today, reward, listed):
    state = State()
    pending(state, today, "900001")
    r = process(Settings(), http, state, today, "it", extractor=Fake(k900001={"reward": reward}))
    assert (len(r.contests), len(r.excluded)) == ((1, 0) if listed else (0, 1))


def test_failed_extraction_stays_pending(http, today):
    state = State()
    pending(state, today, "900001", "900002")
    r = process(Settings(), http, state, today, "it", extractor=Fake(k900001={"extraction_failed": True}))
    assert [c.key for c in r.contests] == ["wevity:900002"] and (r.failed, r.attempted) == (1, 2)
    save_marks(state, r, today, issue=1)
    assert [it.key for it in state.pending(True)] == ["wevity:900001"]


def test_missing_key_aborts_without_touching_state(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    path = tmp_path / "state.json"
    monkeypatch.setenv("STATE_PATH", str(path))
    assert cli.main(["classify", "--offline"]) == 1
    assert cli.main(["run", "--offline"]) == 1
    assert not path.exists()


def test_refresh_rebuilds_both_issues(http, today):
    state = State()
    pending(state, today, "900001", "900002")
    pending(state, today, "900003", is_it=False)
    old = {}
    for n, track in ((10, "it"), (9, "non-it")):
        r = process(Settings(), http, state, today, track, extractor=Fake())
        sup = [Listing("linkareer", "77", "서포터즈 모집", "https://linkareer.com/activity/77", apply_end=date(2026, 11, 1))]
        old[track] = {"created_at": "2026-10-25T19:00:00Z", "body": render(r.contests, today, 7, track, sup)}
        save_marks(state, r, today, issue=n)
    listed, toggled = parse_body(old["it"]["body"], state)
    assert [it.key for it in listed] == ["wevity:900001", "wevity:900002"]
    assert listed[0].title == "[특집] 제목 900001 | A~B" and listed[0].apply_end
    assert [(it.key, it.apply_end) for it in toggled] == [("linkareer:77", date(2026, 11, 1))]

    fake = Fake(k900001={"reward": "none"}, k900002={"is_it": False, "category": "문학/글쓰기", "reward": "cash"},
                k900003={"extraction_failed": True})
    r = refresh(Settings(), http, state, old, fake)
    it_top, it_toggle = r.bodies["it"].split("<details>")
    assert "900001" not in it_top and "900001" in it_toggle and "서포터즈" in it_toggle
    assert "900002" not in r.bodies["it"] and "900002" in r.bodies["non-it"].split("<details>")[0]
    assert "900003" in r.bodies["non-it"]  # 실패한 건은 사라지지 않고 남는다
    r.apply(state, {"it": 10, "non-it": 9})
    assert state.items["wevity:900001"]["status"] == "skipped"
    assert (state.items["wevity:900002"]["it"], state.items["wevity:900002"]["issue"]) == (False, 9)
