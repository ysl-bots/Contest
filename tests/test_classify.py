import json

from contest_digest.classify import Classifier
from contest_digest.config import Settings
from contest_digest.models import Listing
from test_extract import fake_client


def L(id, title, cats=()):
    return Listing("wevity", id, title, f"u/{id}", categories=list(cats))


def decide(*rows):
    """1차 결정 모델 응답. 값은 decision 또는 (decision, mixed)."""
    return json.dumps({"results": [{"key": k, "decision": v[0] if isinstance(v, tuple) else v,
                                    "mixed": v[1] if isinstance(v, tuple) else False, "reason": "r"} for k, v in rows]})


def answer(*rows):
    """2차 LLM 응답. 값은 is_it 또는 (is_it, mixed)."""
    return json.dumps({"results": [{"key": k, "is_it": v[0] if isinstance(v, tuple) else v,
                                    "mixed": v[1] if isinstance(v, tuple) else False, "reason": "r"} for k, v in rows]})


def make(outputs, batch=40):
    s = Settings()
    s.classifier_model, s.classifier_effort = "decider", "low"
    s.classifier_fallback_model, s.classifier_fallback_effort = "llm", "medium"
    s.classify_batch = batch
    client, msgs = fake_client(list(outputs))
    return Classifier(s, client), msgs


def sent_text(req):
    return req["contents"][0]["parts"][0]["text"]


def test_confident_decisions_skip_llm():
    clf, msgs = make([decide(("wevity:1", "it"), ("wevity:2", "non_it"))])
    out = clf.classify([L("1", "빅데이터 경진대회"), L("2", "슬로건 공모")])
    assert out["wevity:1"].is_it and out["wevity:1"].by == "decider@low"
    assert not out["wevity:2"].is_it
    assert len(msgs.requests) == 1  # 2차 호출 없음
    req = msgs.requests[0]
    assert req["model"] == "decider" and req["config"]["thinking_config"]["thinking_level"] == "LOW"
    item = req["config"]["response_json_schema"]["properties"]["results"]["items"]
    assert item["properties"]["decision"]["enum"] == ["it", "non_it", "unsure"]


def test_unsure_and_missing_go_to_llm_then_keyword():
    # 2번은 1차 답이 없음, 1·3번은 unsure → 2차. 2차는 1번만 답함 → 2·3번은 키워드 규칙
    clf, msgs = make([decide(("wevity:1", "unsure"), ("wevity:3", "unsure"), ("wevity:4", "it")),
                      answer(("wevity:1", False))])
    items = [L("1", "창업 IR"), L("2", "앱 개발 챌린지"), L("3", "사진 공모"), L("4", "AI 해커톤")]
    out = clf.classify(items)
    assert out["wevity:1"].is_it is False and out["wevity:1"].by == "llm@medium"
    assert out["wevity:2"].is_it is True and out["wevity:2"].by == "keyword"
    assert out["wevity:3"].is_it is False and out["wevity:3"].by == "keyword"
    assert out["wevity:4"].by == "decider@low"
    second = msgs.requests[1]
    assert second["model"] == "llm" and second["config"]["thinking_config"]["thinking_level"] == "MEDIUM"
    assert "창업 IR" in sent_text(second) and "AI 해커톤" not in sent_text(second)


def test_decider_failure_goes_to_llm():
    clf, _ = make([RuntimeError("503"), answer(("wevity:1", True))])
    out = clf.classify([L("1", "데이터 분석 대회")])
    assert out["wevity:1"].is_it and out["wevity:1"].by == "llm@medium"


def test_all_failures_fall_back_to_keyword():
    clf, _ = make([RuntimeError("503"), RuntimeError("down")])
    assert clf.classify([L("1", "데이터 분석 대회")])["wevity:1"].by == "keyword"


def test_batches_by_classify_batch():
    clf, msgs = make([decide(("wevity:1", "it"), ("wevity:2", "it")), decide(("wevity:3", "non_it"))], batch=2)
    out = clf.classify([L("1", "AI 해커톤"), L("2", "앱 개발"), L("3", "사진 공모")])
    assert len(msgs.requests) == 2 and len(out) == 3


def test_mixed_contests_go_to_both_tracks():
    # 1: IT 확신이지만 융합 → both / 2: 비IT여도 융합이면 2차로 / 3: 순수 IT
    clf, msgs = make([decide(("wevity:1", ("it", True)), ("wevity:2", ("non_it", True)), ("wevity:3", "it")),
                      answer(("wevity:2", (False, True)))])
    out = clf.classify([L("1", "AI 재무설계 콘테스트"), L("2", "AI 활용 광고 공모전"), L("3", "AI 해커톤")])
    assert out["wevity:1"].is_it and out["wevity:1"].both
    assert out["wevity:2"].is_it and out["wevity:2"].both and out["wevity:2"].by == "llm@medium"
    assert out["wevity:3"].is_it and not out["wevity:3"].both
    assert "AI 재무설계" not in sent_text(msgs.requests[1])


def test_keyword_rule_marks_mixed():
    from contest_digest.classify import keyword_verdict

    assert keyword_verdict(L("1", "제1회 전국 대학생 AI 재무설계 콘테스트")).both
    assert not keyword_verdict(L("2", "AI 해커톤")).both
    assert not keyword_verdict(L("3", "재무설계 사례 공모전")).is_it


def test_ai_creative_rule_comes_first_in_both_prompts():
    # 회귀 방지: AI 창작 공모(AI 숏폼·CM송·이미지)가 it+mixed(both)로 IT 트랙에 섞이던 문제 (2026-12-09)
    from contest_digest.classify import AI_CREATIVE_RULE, DECIDE_PROMPT, MIXED_CRITERIA, PROMPT

    for prompt in (DECIDE_PROMPT, PROMPT):
        assert AI_CREATIVE_RULE in prompt
        assert prompt.index(AI_CREATIVE_RULE) < prompt.index("mixed=true")
    assert "디자인" not in MIXED_CRITERIA["true"]  # 작품(디자인·영상) 산출물만으로는 융합이 아님


def test_ai_creative_non_it_stays_out_of_it_track():
    clf, msgs = make([decide(("wevity:1", "non_it"), ("wevity:2", "it"))])
    out = clf.classify([L("1", "AI CM송 SNS 홍보 공모전"), L("2", "한국인공지능올림피아드")])
    assert not out["wevity:1"].is_it and not out["wevity:1"].both
    assert out["wevity:2"].is_it and len(msgs.requests) == 1


def test_keyword_fallback_excludes_ai_creative():
    # 두 모델이 모두 실패해 키워드 규칙으로 내려가도 AI 창작 공모는 IT·융합이 아니어야 한다 (Codex 리뷰, PR #8)
    from contest_digest.classify import keyword_verdict

    for title in ("AI 숏폼 영상 공모전", "제1회 착한전국꽃배달 AI CM송 SNS 홍보 공모전", "제1회 CLIIP AI 웹툰 영상화 공모전",
                  "생성형 AI를 활용한 사학연금 ESG경영 콘텐츠 공모전"):
        v = keyword_verdict(L("1", title))
        assert not v.is_it and not v.both, title
    for title in ("AI 해커톤", "AI 데이터 시각화 경진대회", "AI 영상 분석 알고리즘 경진대회"):
        assert keyword_verdict(L("1", title)).is_it, title
    assert keyword_verdict(L("1", "제1회 전국 대학생 AI 재무설계 콘테스트")).both


def test_both_models_fail_on_ai_creative_goes_non_it():
    clf, _ = make([RuntimeError("503"), RuntimeError("down")])
    v = clf.classify([L("1", "AI 숏폼 영상 공모전")])["wevity:1"]
    assert v.by == "keyword" and not v.is_it and not v.both
