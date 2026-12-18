# Gemini 앱을 주력으로 쓰거나 인터넷 기능을 넓히기(이 Mac 설정 안내)

> 영어로 된 자세한 기술 설명(Gemini App v1.153+ `RegisterDevice code=13` 해결 원리와 작업 모드 한계 실측 포함)은 [docs/network-mcp.md](docs/network-mcp.md)를 보세요.

---

## 1. 이 Mac의 폴더 연결하기(연결한 폴더만 읽고 쓸 수 있음)

- **연결 방법**: `/Applications/Gemini.app` → **Settings → Tasks → Connected folders**에서 작업 폴더들의 상위 폴더(예: `~/projects`, `~/work`)를 추가합니다.
  - 확인 명령: `gemini-app-run resolve-mount --dir ~/projects`
- **권장**: 맨 위 상위 폴더를 연결하면 아래 저장소는 모두 자동으로 포함되니 프로젝트마다 따로 연결하지 않아도 됩니다.

---

## 2. 인터넷 검색과 이 Mac의 `desktop-commander` 연결 통로

- **인터넷 검색은 기본으로 됨**: Gemini 앱 작업 모드에는 `google:search`와 `google:browse`가 들어 있어 자료 조사에는 따로 설정할 것이 없습니다.
- **이 Mac의 명령과 인터넷 연결 통로(`setup-mcp.sh`)**:
  LaunchAgent로 `http://127.0.0.1:18765/mcp` 통로를 계속 띄워 두려면(내 PATH, 네트워크, 키체인 환경에서 실행됨) Node.js 18+를 설치한 뒤 실행하세요.
  ```bash
  bash setup-mcp.sh
  ```
  스크립트가 자동으로 하는 일:
  1. `~/.local/share/geminidock/mcp-gateway`에 `supergateway`와 `@wonderwhy-er/desktop-commander`를 설치합니다.
  2. `0600` 권한의 무작위 Bearer Key(`apikey`)를 만듭니다.
  3. **JSON Schema를 정리하는** `dc-nohint.mjs`를 씁니다(핵심 터미널/파일 도구 17개만 남기고 약 9.6KB로 줄이며, `$schema` / `additionalProperties` / `anyOf` / 빈 `{}`를 빼서 Gemini 앱의 `RegisterDevice code=13` 오류를 없앰).
  4. `run-gateway.sh`와 stdio 연결 스크립트 `dc-bridge.sh`를 만듭니다(Gemini 앱 주 창의 「Customize → 연결된 앱 → 커넥터 → 사용자 지정 → 로컬 MCP」에서 쓸 수 있음).
  5. LaunchAgent `~/Library/LaunchAgents/com.gemini-app.mcp-gateway.plist`를 등록하고 HTTP 200 연결을 자동으로 확인합니다.
  6. `~/.gemini/config/mcp_config.json`에 합쳐 씁니다(원래 있던 다른 MCP는 그대로 두고 `.bak` 백업을 남김).

> **실측에서 확인한 중요한 점(Gemini App v1.153+)**: 도구 17개가 정상 등록되어도(`Device registered successfully`) 일부 계정은 작업 모드에서 서버 쪽 설정 `enableLocalMcpDirectTools`가 아직 `false`라, 작업 하위 에이전트가 외부 로컬 MCP를 스스로 쓰지 못합니다. 지금 가장 안정적인 역할 나누기는 **Antigravity / Codex 주 에이전트**가 `npm install` / `git push` / `gh` / `ssh` 같은 인터넷 명령을 실행하고, 코딩·리팩터링·로컬 테스트·웹 검색(`google:search`)은 **Gemini 앱 하위 에이전트**에 맡기는 것입니다.

---

## 3. 규칙과 스킬 파일을 두는 곳

- **주 에이전트(Antigravity / Codex)가 쓰는 `gemini-app` Skill**: `~/.agents/skills/gemini-app/`에 둡니다(`bash scripts/setup-agent.sh --agent all`이 자동으로 처리). `~/.gemini/config/skills/`에는 **두지 마세요**. Gemini 앱이 스스로 읽고 자기 자신에게 다시 일을 맡길 수 있습니다.
- **Gemini 앱이 쓰는 스킬**: `~/.gemini/config/skills/`에 둡니다.
- **프로젝트 규칙**: 해당 프로젝트 맨 위 폴더에 `GEMINI.md`나 `AGENTS.md`를 둡니다.
