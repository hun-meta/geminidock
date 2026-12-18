# 예시와 설정 조각

바로 쓸 수 있는 작업 지시서 틀과 에이전트별 MCP 설정 조각입니다.

- [`brief-template.md`](brief-template.md) — 핵심만 담는 작업 지시서 틀(`gemini-app-run --brief`나 MCP `dispatch`에 사용)
- [`antigravity-mcp.json`](antigravity-mcp.json) — Antigravity 설정 조각(`~/.gemini/config/mcp_config.json`)
- [`codex-config.toml`](codex-config.toml) — Codex 설정 조각(`~/.codex/config.toml`)
- [`cursor-mcp.json`](cursor-mcp.json) — Cursor 설정 조각(`~/.cursor/mcp.json`)

> 참고: 직접 복사해 붙이지 않아도 됩니다. `bash scripts/setup-agent.sh --agent all`을 실행하면 이 Mac의 Python 경로를 찾아 설정을 써 줍니다.
