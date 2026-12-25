"""Gemini API JSON 출력 호출 공통부.

structured outputs(`response_json_schema`)로 스키마에 맞는 JSON만 받는다. 결과는 호출부에서 다시 검증한다.
인증은 `GEMINI_API_KEY` 환경변수 하나만 쓴다 (GitHub Actions에서는 같은 이름의 secret).
"""

from __future__ import annotations

import json
import os

_TIMEOUT_MS = 180_000
_ATTEMPTS = 3  # SDK는 기본으로 재시도하지 않으므로 429·5xx 재시도를 직접 켠다


class LLMError(RuntimeError):
    """모델이 거절했거나 출력이 잘려 JSON을 얻지 못함."""


def _api_key() -> str:
    return os.environ.get("GEMINI_API_KEY", "").strip()


def has_credentials() -> bool:
    """Gemini API 키가 환경에 있는지. 없으면 LLM 없이 키워드·메타데이터 경로로 간다."""
    return bool(_api_key())


def make_client():
    from google import genai
    from google.genai import types

    # 키를 직접 넘긴다. SDK에 맡기면 GOOGLE_API_KEY가 GEMINI_API_KEY보다 우선한다
    return genai.Client(
        api_key=_api_key(),
        http_options=types.HttpOptions(timeout=_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=_ATTEMPTS)),
    )


def call_json(client, model: str, effort: str, parts: list[dict], schema: dict, max_tokens: int = 16000) -> dict:
    # max_output_tokens에는 thinking 토큰도 포함된다.
    # temperature 등 샘플링 파라미터는 Gemini 3.8에서 지원 중단이므로 보내지 않는다.
    resp = client.models.generate_content(
        model=model,
        contents=[{"role": "user", "parts": parts}],
        config={
            "max_output_tokens": max_tokens,
            "thinking_config": {"thinking_level": effort.upper()},
            "response_mime_type": "application/json",
            "response_json_schema": schema,
        },
    )
    if not resp.candidates:  # 프롬프트 자체가 차단되면 후보가 없다
        reason = getattr(resp.prompt_feedback, "block_reason", None)
        raise LLMError(f"모델이 응답을 거절함 (block_reason={reason})")
    finish = resp.candidates[0].finish_reason
    if finish == "MAX_TOKENS":
        raise LLMError(f"max_output_tokens({max_tokens}) 도달로 출력이 잘림")
    if finish != "STOP":  # SAFETY, RECITATION, PROHIBITED_CONTENT 등
        raise LLMError(f"비정상 종료 (finish_reason={finish})")
    if not resp.text:
        raise LLMError("text 응답 없음")
    return json.loads(resp.text)
