"""Claude API JSON 출력 호출 공통부.

structured outputs(`output_config.format`)로 스키마에 맞는 JSON만 받는다. 결과는 호출부에서 다시 검증한다.
인증은 SDK가 환경에서 찾는다: GitHub Actions에서는 Workload Identity Federation(OIDC),
로컬에서는 `ANTHROPIC_API_KEY` 또는 `ant auth login` 프로필.
"""

from __future__ import annotations

import json
import os

# SDK가 Workload Identity Federation을 켜는 조건 (셋 다 있어야 함)
_WIF_VARS = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID")
_WIF_TOKEN_VARS = ("ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_IDENTITY_TOKEN")


class LLMError(RuntimeError):
    """모델이 거절했거나 출력이 잘려 JSON을 얻지 못함."""


def has_credentials() -> bool:
    """Claude API 자격 증명이 환경에 있는지. 없으면 LLM 없이 키워드·메타데이터 경로로 간다."""
    env = os.environ
    if any(env.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")):
        return True
    return all(env.get(k) for k in _WIF_VARS) and any(env.get(k) for k in _WIF_TOKEN_VARS)


def make_client():
    import anthropic

    return anthropic.Anthropic()


def call_json(client, model: str, effort: str, content: list[dict], schema: dict, max_tokens: int = 16000) -> dict:
    # Haiku 5.5는 thinking이 기본으로 켜져 있어 응답이 thinking 블록으로 시작할 수 있다. text 블록만 읽는다.
    # temperature 등 샘플링 파라미터는 Haiku 5.5에서 400이므로 보내지 않는다.
    resp = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": content}],
    )
    if resp.stop_reason == "refusal":
        category = getattr(resp.stop_details, "category", None)
        raise LLMError(f"모델이 응답을 거절함 (category={category})")
    if resp.stop_reason == "max_tokens":
        raise LLMError(f"max_tokens({max_tokens}) 도달로 출력이 잘림")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        raise LLMError(f"text 블록 없음 (stop_reason={resp.stop_reason})")
    return json.loads(text)
