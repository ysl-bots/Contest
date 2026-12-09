"""classify 단계: 전체 공모전 중 IT·데이터·AI 주제만 고른다.

1차: 결정 모델(Claude Haiku, effort low)이 목록을 배치로 받아 건별로 it / non_it / unsure를 정한다.
2차: 1차가 unsure로 두었거나 호출이 실패한 건만 LLM(effort medium)에 배치로 다시 묻는다.
3차: 그래도 답이 없으면 키워드 규칙.
IT 기술과 다른 분야(금융·경영·디자인 등) 지식이 함께 핵심인 융합·애매한 건은 both로 두어 두 트랙 모두에 보낸다.
목록 메타데이터(제목·주최·분야)만 쓰므로 상세 페이지·포스터 요청 전에 걸러진다.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from .config import Settings
from .filters import is_ai_creative, is_it_related, is_mixed_related
from .llm import call_json, make_client
from .models import Listing

log = logging.getLogger(__name__)

IT_CRITERIA = {
    "true": "AI/ML, AX(AI 전환), 데이터 분석, SW·앱·웹 개발, 해커톤, 보안, 디지털 서비스 기획처럼 기술이 공모의 핵심이다.",
    "false": "슬로건, 영상·사진, 디자인, 문학, 마케팅, 일반 창업처럼 기술이 핵심이 아니거나 AI 도구를 써서 창작물만 만드는 공모다.",
}

# 생성형 AI 창작 공모는 "AI"와 "디자인·영상 작품"이 함께 나와 IT 기준과 융합 기준에 동시에 걸리기 쉽다.
# 이전 결정 모델(Jev)은 이런 공모를 비IT로 보냈으므로 두 기준보다 먼저 적용되는 규칙으로 못 박는다 (2026-12-09)
AI_CREATIVE_RULE = (
    "AI 도구(영상·이미지·음악 생성 AI 등)로 영상·숏폼·이미지·사진·음악·CM송·광고·포스터·웹툰·굿즈 같은 창작물을 "
    "만들어 내는 공모는 제목에 AI가 있어도 IT가 아니고 융합도 아닙니다. "
    "예: AI 숏폼 영상 공모전, AI CM송 SNS 홍보 공모전, AI로 디저트를 표현하는 이미지 공모전, AI 광고 영상제."
)

MIXED_CRITERIA = {
    "true": "참가자가 AI·데이터 분석이나 디지털 서비스 기획 같은 기술 작업을 실제로 하면서, 금융·재무설계·경영·마케팅 전략·정책 같은 비IT 전문 지식이 담긴 보고서·기획서가 평가의 핵심이다. 예: AI 활용 재무설계 콘테스트, 데이터 기반 정책 제안 공모전.",
    "false": "기술 구현·분석이 핵심이고 다른 분야는 주제·소재일 뿐이다(예: 관광 서비스 해커톤), AI 도구로 창작물만 만든다, 또는 기술과 무관하다.",
}

DECIDE_PROMPT = f"""다음 공모전 목록의 각 항목이 IT·데이터·AI 분야인지 빠르게 판정하세요.
참가자가 기술을 구현·분석·기획하는 것이 핵심인지가 기준입니다.

가장 먼저 적용하는 규칙: {AI_CREATIVE_RULE} 이런 공모는 decision="non_it", mixed=false입니다.

decision="it": {IT_CRITERIA["true"]}
decision="non_it": {IT_CRITERIA["false"]}
decision="unsure": 제목·분야 태그·주최만으로는 판단하기 어렵다. 확신이 없으면 추측하지 말고 unsure로 두세요.

mixed=true: {MIXED_CRITERIA["true"]}
mixed=false: {MIXED_CRITERIA["false"]}

모든 key에 대해 결과를 하나씩 반환하세요. reason은 15자 이내."""

PROMPT = f"""다음 공모전 목록에서 각 항목이 IT·데이터·AI 분야인지 판정하세요.

가장 먼저 적용하는 규칙: {AI_CREATIVE_RULE} 이런 공모는 is_it=false, mixed=false입니다.

IT로 본다(is_it=true): {IT_CRITERIA["true"]}
IT가 아니다(is_it=false): {IT_CRITERIA["false"]}
제목만으로 애매하면 분야 태그와 주최를 참고하고, 그래도 애매하면 false로 둡니다.

mixed=true: {MIXED_CRITERIA["true"]} 위 규칙에 해당하지 않으면서 IT인지 아닌지 애매한 경우도 mixed=true로 둡니다.
mixed=false: {MIXED_CRITERIA["false"]}

모든 key에 대해 결과를 하나씩 반환하세요. reason은 15자 이내."""


def _results_schema(item_props: dict) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["results"],
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["key", *item_props, "reason"],
                    "properties": {"key": {"type": "string"}, **item_props, "reason": {"type": "string"}},
                },
            }
        },
    }


DECIDE_SCHEMA = _results_schema({"decision": {"type": "string", "enum": ["it", "non_it", "unsure"]},
                                 "mixed": {"type": "boolean"}})
SCHEMA = _results_schema({"is_it": {"type": "boolean"}, "mixed": {"type": "boolean"}})


@dataclass
class Verdict:
    is_it: bool
    reason: str
    by: str  # 판정한 "모델@effort" 또는 "keyword"
    both: bool = False  # 융합·애매: IT·Non-IT 두 트랙 모두에 발송


def _state(it: Listing) -> dict:
    return {"title": it.title, "host": it.host, "categories": it.categories}


def _ask(client, model: str, effort: str, prompt: str, schema: dict, batch: list[Listing]) -> dict[str, dict]:
    rows = [{"key": it.key, **_state(it)} for it in batch]
    content = [{"type": "text", "text": f"{prompt}\n\n[목록]\n{json.dumps(rows, ensure_ascii=False)}"}]
    keys = {it.key for it in batch}
    data = call_json(client, model, effort, content, schema)
    return {r["key"]: r for r in data.get("results", []) if r.get("key") in keys}


class Classifier:
    def __init__(self, settings: Settings, client=None):
        self.settings = settings
        self.client = client if client is not None else make_client()

    def _batches(self, listings: list[Listing]):
        size = self.settings.classify_batch
        for i in range(0, len(listings), size):
            yield listings[i:i + size]

    def _decide(self, listings: list[Listing]) -> tuple[dict[str, Verdict], list[Listing]]:
        """1차 판정. unsure거나 답이 없거나 호출이 실패한 건은 두 번째 값으로 돌려준다.

        IT면 mixed에 따라 both. 비IT여도 융합 가능성이 있으면 2차 판정에 넘긴다.
        """
        s = self.settings
        by = f"{s.classifier_model}@{s.classifier_effort}"
        out, unsure = {}, []
        for batch in self._batches(listings):
            try:
                answers = _ask(self.client, s.classifier_model, s.classifier_effort, DECIDE_PROMPT, DECIDE_SCHEMA, batch)
            except Exception as exc:  # noqa: BLE001 - 2차 판정으로 넘긴다
                log.warning("1차 분류 실패 (%s): %s", by, exc)
                answers = {}
            for it in batch:
                r = answers.get(it.key)
                decision = r.get("decision") if r else None
                mixed = bool(r.get("mixed")) if r else False
                if decision == "it":
                    out[it.key] = Verdict(True, r.get("reason", ""), by, both=mixed)
                elif decision == "non_it" and not mixed:
                    out[it.key] = Verdict(False, r.get("reason", ""), by)
                else:
                    unsure.append(it)
        return out, unsure

    def _llm_batch(self, batch: list[Listing]) -> dict[str, Verdict]:
        s = self.settings
        by = f"{s.classifier_fallback_model}@{s.classifier_fallback_effort}"
        answers = _ask(self.client, s.classifier_fallback_model, s.classifier_fallback_effort, PROMPT, SCHEMA, batch)
        return {k: Verdict(bool(r["is_it"]) or bool(r.get("mixed")), r.get("reason", ""), by, both=bool(r.get("mixed")))
                for k, r in answers.items()}

    def classify(self, listings: list[Listing]) -> dict[str, Verdict]:
        out, unsure = self._decide(listings)
        log.info("1차 판정 %d건, 2차 판정 대상 %d건", len(out), len(unsure))
        for batch in self._batches(unsure):
            try:
                out.update(self._llm_batch(batch))
            except Exception as exc:  # noqa: BLE001
                log.warning("2차 분류 실패 (%s): %s", self.settings.classifier_fallback_model, exc)
            for it in batch:  # 2차에서도 답이 없으면 키워드 규칙
                out.setdefault(it.key, keyword_verdict(it))
        return out


def keyword_verdict(listing: Listing) -> Verdict:
    if is_ai_creative(listing):  # 프롬프트의 AI_CREATIVE_RULE과 같은 기준
        return Verdict(False, "키워드 규칙 (AI 창작)", "keyword")
    is_it = is_it_related(listing)
    return Verdict(is_it, "키워드 규칙", "keyword", both=is_it and is_mixed_related(listing))


def classify_by_keyword(listings: list[Listing]) -> dict[str, Verdict]:
    return {it.key: keyword_verdict(it) for it in listings}
