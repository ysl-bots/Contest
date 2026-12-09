"""설정값. 환경변수가 있으면 우선하고, 없으면 기본값을 쓴다."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[2]


def today_kst() -> datetime:
    return datetime.now(KST)


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


# Claude API 자격 증명이 없거나 분류 모델이 모두 실패했을 때 쓰는 대체 규칙.
# IT·데이터·AI 판단용 제목 키워드. 영문은 단어 경계로, 한글은 부분 문자열로 매칭한다
IT_KEYWORDS = [
    "ai", "data", "hackathon", "sw", "software", "app", "web", "it", "ict", "iot", "llm",
    "security", "ml", "dx", "ax", "인공지능", "데이터", "해커톤", "소프트웨어", "개발", "코딩",
    "프로그래밍", "알고리즘", "앱", "웹", "디지털", "보안", "클라우드", "블록체인", "메타버스",
    "로봇", "생성형", "머신러닝", "딥러닝", "오픈소스", "아이디어톤", "자율주행", "반도체",
]

# IT 키워드와 함께 나오면 융합 공모전으로 보고 IT·Non-IT 두 트랙에 모두 보내는 비IT 전문 분야 키워드
MIXED_KEYWORDS = [
    "재무", "금융", "투자", "자산", "회계", "세무", "보험", "경영", "마케팅", "광고", "브랜드", "디자인",
    "영상", "사진", "웹툰", "일러스트", "음악", "문학", "에세이", "정책", "법률", "의료",
]

# 키워드 대체 경로의 AI 창작 공모 판정 (classify.AI_CREATIVE_RULE과 같은 기준).
# 제목에 AI 키워드와 창작물 키워드가 함께 있고 기술 작업 키워드가 없으면 비IT·비융합으로 본다
AI_KEYWORDS = ["ai", "인공지능", "생성형"]
CREATIVE_KEYWORDS = [
    "영상", "숏폼", "쇼츠", "이미지", "사진", "음악", "뮤직", "노래", "cm송", "광고", "포스터", "웹툰",
    "굿즈", "일러스트", "그림", "애니메이션", "콘텐츠", "컨텐츠",
]
# "웹"은 "웹툰"에 부분 일치하므로 넣지 않는다
TECH_WORK_KEYWORDS = [
    "hackathon", "sw", "software", "data", "llm", "ml", "해커톤", "아이디어톤", "개발", "데이터", "소프트웨어",
    "코딩", "프로그래밍", "알고리즘", "앱", "보안", "클라우드", "블록체인", "머신러닝", "딥러닝",
]

# 이 카테고리만으로 구성된 공모전은 키워드가 없어도 IT로 본다
IT_ONLY_CATEGORIES = {"웹/모바일/IT", "웹/모바일/플래시", "게임/소프트웨어", "과학/공학", "학술", "기타"}

# 발행 트랙. classify 결과(it 여부)로 나뉘어 각자의 저장소에 Issue를 낸다
TRACKS = ("it", "non-it")

# 제목만으로 경진대회·공모전이 아님이 분명한 활동형 모집 (VLM 추출 전에 제외 목록으로 보낸다)
NOT_COMPETITION_KEYWORDS = ["서포터즈", "서포터스", "기자단", "앰배서더", "홍보대사", "체험단", "봉사단", "원정대", "멘토링"]

# VLM category 중 비IT 분야. IT 트랙에서 이 값이 나오면 Non-IT 트랙으로 넘긴다
NON_IT_CATEGORIES = {"기획/마케팅", "디자인/영상", "문학/글쓰기", "창업/경영", "학술/정책", "예체능/기타", "비IT"}


@dataclass
class Settings:
    # Claude 모델 ID와 effort(low/medium/high/xhigh/max). effort가 thinking 깊이와 비용을 정한다
    vlm_model: str = field(default_factory=lambda: _env("VLM_MODEL", "claude-haiku-5-5"))
    vlm_fallback_model: str = field(default_factory=lambda: _env("VLM_FALLBACK_MODEL", "claude-haiku-5-5"))
    vlm_effort: str = field(default_factory=lambda: _env("VLM_EFFORT", "medium"))
    # 1차 결정 모델: 목록 배치를 it / non_it / unsure로 빠르게 가른다
    classifier_model: str = field(default_factory=lambda: _env("CLASSIFIER_MODEL", "claude-haiku-5-5"))
    classifier_effort: str = field(default_factory=lambda: _env("CLASSIFIER_EFFORT", "low"))
    # 2차 LLM: 1차가 unsure로 두었거나 실패한 건만 다시 판정한다
    classifier_fallback_model: str = field(default_factory=lambda: _env("CLASSIFIER_FALLBACK_MODEL", "claude-haiku-5-5"))
    classifier_fallback_effort: str = field(default_factory=lambda: _env("CLASSIFIER_FALLBACK_EFFORT", "medium"))
    classify_batch: int = field(default_factory=lambda: int(_env("CLASSIFY_BATCH", "40")))
    max_items: int = field(default_factory=lambda: int(_env("MAX_ITEMS", "50")))
    max_posters: int = field(default_factory=lambda: int(_env("MAX_POSTERS", "2")))
    max_pages: int = field(default_factory=lambda: int(_env("MAX_PAGES", "5")))
    request_delay: float = field(default_factory=lambda: float(_env("REQUEST_DELAY", "2.0")))
    urgent_days: int = 7
    state_retention_days: int = 90
    text_char_limit: int = 6000
    image_max_side: int = 1568
    user_agent: str = "Contest-Subscribe/0.1 (+https://github.com/ysl-bots/Contest)"
    # 다른 저장소에 Issue를 쓰므로 GITHUB_TOKEN이 아닌 PAT/App 토큰이 필요하다
    github_token: str = field(default_factory=lambda: os.environ.get("ISSUE_TOKEN", ""))
    # Issue를 발행할 저장소 (코드 저장소와 분리). 구독자는 이 저장소를 Watch한다
    issue_repo: str = field(default_factory=lambda: _env("ISSUE_REPO", "ysl-bots/Contest-Subscribe-IT"))
    non_it_issue_repo: str = field(default_factory=lambda: _env("NON_IT_ISSUE_REPO", "ysl-bots/Contest-Subscribe-Non-IT"))
    issue_label: str = "digest"
    state_path: Path = field(default_factory=lambda: Path(_env("STATE_PATH", str(ROOT / "data" / "state.json"))))
    prompt_path: Path = ROOT / "prompts" / "extract.md"

    def repo_for(self, track: str) -> str:
        return self.issue_repo if track == "it" else self.non_it_issue_repo
