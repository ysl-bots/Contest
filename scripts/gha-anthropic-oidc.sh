#!/usr/bin/env bash
# GitHub Actions OIDC 토큰을 ANTHROPIC_IDENTITY_TOKEN_FILE에 쓰고, 백그라운드에서 계속 갱신한다.
# GitHub 토큰은 약 5분 만에 만료되고, SDK는 Anthropic 토큰을 갱신할 때마다 이 파일을 다시 읽으므로
# 긴 job(VLM 추출 최대 40분)에서도 인증이 끊기지 않게 3분마다 새로 받는다.
# job에 permissions: id-token: write 가 있어야 한다.
set -euo pipefail
: "${ANTHROPIC_IDENTITY_TOKEN_FILE:?ANTHROPIC_IDENTITY_TOKEN_FILE 필요}"
: "${ACTIONS_ID_TOKEN_REQUEST_URL:?id-token: write 권한 필요}"

# 백그라운드 루프(bash -c)에는 이 셸의 set -e/pipefail이 이어지지 않으므로 함수 안에서 직접 실패를 판정한다.
# 받기·파싱이 모두 성공했을 때만 교체하고, 실패하면 아직 유효한 기존 토큰 파일을 그대로 둔다.
fetch() {
  local tmp="$ANTHROPIC_IDENTITY_TOKEN_FILE.tmp"
  if ( umask 077; set -o pipefail
       curl -sSf --retry 3 -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
         "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=https://api.anthropic.com" | jq -er .value > "$tmp" ) \
     && [ -s "$tmp" ]; then
    mv "$tmp" "$ANTHROPIC_IDENTITY_TOKEN_FILE"  # 반쯤 쓴 파일을 SDK가 읽지 않도록 원자적으로 교체
  else
    rm -f "$tmp"
    return 1
  fi
}

fetch
nohup bash -c "$(declare -f fetch); while sleep 180; do fetch || true; done" >/dev/null 2>&1 &
