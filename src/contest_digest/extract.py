"""extract 단계: Gemini(VLM)에 텍스트와 포스터를 넣어 구조화한다."""

from __future__ import annotations

import io
import json
import logging
from datetime import date

from PIL import Image
from pydantic import ValidationError as PydanticError

from .config import Settings
from .http import HttpClient
from .llm import call_json, make_client
from .models import Contest, Detail, Extraction
from .validate import ValidationError, check, finalize

log = logging.getLogger(__name__)

_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}
JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "title", "host", "category", "topic", "apply_start", "apply_end", "other_dates",
        "prize_total", "prize_details", "eligibility", "team_size", "submission", "is_competition", "reward", "is_it",
    ],
    "properties": {
        "title": {"type": "string"},
        "host": _STR,
        "category": _STR,
        "topic": _STR,
        "apply_start": _STR,
        "apply_end": _STR,
        "other_dates": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "date", "end_date", "note"],
                "properties": {"label": {"type": "string"}, "date": _STR, "end_date": _STR, "note": _STR},
            },
        },
        "prize_total": _STR,
        "prize_details": {"type": "array", "items": {"type": "string"}},
        "eligibility": _STR,
        "team_size": _STR,
        "submission": _STR,
        "is_competition": {"type": "boolean"},
        "reward": {"type": "string", "enum": ["cash", "goods", "undecided", "none"]},
        "is_it": {"type": "boolean"},
    },
}


def image_to_jpeg(raw: bytes, max_side: int) -> bytes:
    """포스터를 최대 변 max_side px JPEG로 줄인다 (base64 인코딩은 SDK가 한다)."""
    img = Image.open(io.BytesIO(raw))
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def load_posters(detail: Detail, http: HttpClient, settings: Settings) -> tuple[list[bytes], list[str]]:
    """포스터를 다운로드해 JPEG로 만든다. 실패한 건 사유만 남기고 건너뛴다."""
    images, errors = [], []
    for url in detail.poster_urls[: settings.max_posters]:
        try:
            resp = http.get(url, referer=detail.referer)
            images.append(image_to_jpeg(resp.content, settings.image_max_side))
        except Exception as exc:  # noqa: BLE001 - 포스터 실패는 치명적이지 않음
            errors.append(f"포스터 로드 실패: {url} ({type(exc).__name__})")
    return images, errors


def build_content(prompt: str, detail: Detail, images: list[bytes], char_limit: int, feedback: str | None = None):
    """이미지를 먼저, 지시·공고 텍스트를 뒤에 둔다."""
    content: list[dict] = [
        {"inline_data": {"mime_type": "image/jpeg", "data": jpeg}} for jpeg in images
    ]
    content.append({"text": f"{prompt}\n\n[공고 텍스트]\n{detail.text[:char_limit]}"})
    if feedback:
        content.append({"text": f"이전 출력이 검증에 실패했습니다: {feedback}\n규칙에 맞게 다시 출력하세요."})
    return content


class Extractor:
    def __init__(self, settings: Settings, http: HttpClient, client=None):
        self.settings = settings
        self.http = http
        self.prompt = settings.prompt_path.read_text(encoding="utf-8")
        self.client = client if client is not None else make_client()
        self.calls = 0

    def _call(self, model: str, content) -> Extraction:
        self.calls += 1
        data = call_json(self.client, model, self.settings.vlm_effort, content, JSON_SCHEMA)
        return Extraction.model_validate(data)

    def extract(self, detail: Detail, today: date) -> Contest:
        images, reasons = load_posters(detail, self.http, self.settings)
        if not detail.poster_urls:
            reasons.append("포스터 없음 (텍스트만 사용)")
        # 주모델 → 주모델 재시도(검증 피드백 포함) → 대체 모델
        plan = [self.settings.vlm_model, self.settings.vlm_model, self.settings.vlm_fallback_model]
        feedback = None
        for model in plan:
            try:
                ext = self._call(model, build_content(self.prompt, detail, images, self.settings.text_char_limit, feedback))
                check(ext, today)
                info = [r for r in reasons if not r.startswith("포스터 없음")]
                return finalize(ext, detail, info)
            except (ValidationError, PydanticError, json.JSONDecodeError) as exc:
                feedback = str(exc)[:500]
                log.warning("%s 추출 검증 실패 (%s): %s", detail.listing.key, model, feedback)
            except Exception as exc:  # noqa: BLE001 - API 오류도 다음 모델로 넘긴다
                feedback = None
                log.warning("%s 추출 호출 실패 (%s): %s", detail.listing.key, model, exc)
        contest = finalize(None, detail, reasons + ["VLM 추출 실패, 목록 메타데이터만 표시"])
        contest.extraction_failed = True
        return contest


def metadata_only(detail: Detail) -> Contest:
    """Gemini API 키 없이 실행할 때(로컬 dry-run 등) 쓰는 대체 경로."""
    return finalize(None, detail, ["VLM 미사용 (메타데이터만)"])
