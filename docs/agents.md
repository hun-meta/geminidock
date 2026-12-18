# 宿主 Agent 接入指南（Antigravity / Codex / Claude Code / Cursor）

[← 返回中文 README](../README.md) | [English README](../README.en.md)

项目内置了一键幂等接入脚本 [scripts/setup-agent.sh](../scripts/setup-agent.sh)，可自动完成 **零依赖 stdio MCP Server**（`dispatch` / `followup` / `status`）、**`gemini-app` Skill** 与 **规则片段** 的配置。

---

## 一键自动接入

```bash
# 自动检测本机已安装的全部宿主并一次性接入：
bash scripts/setup-agent.sh --agent all

# 仅演练不写入：
bash scripts/setup-agent.sh --agent all --dry-run

# 单独接入指定宿主：
bash scripts/setup-agent.sh --agent antigravity
bash scripts/setup-agent.sh --agent codex
bash scripts/setup-agent.sh --agent claude
bash scripts/setup-agent.sh --agent cursor
```

所有被修改的配置文件均会提前备份为 `.bak`，重复执行安全幂等，不会产生重复配置块。

---

## 为什么必须锁定 `python3` 绝对路径与 `PATH`？

macOS 下的 GUI 桌面应用（Antigravity、ChatGPT/Codex 桌面端、Cursor）拉起 stdio MCP 子进程时，默认往往只带极简 `PATH`（`/usr/bin:/bin`）：
- 如果只写 `"command": "python3"`，GUI 应用容易找不到 Homebrew Python 或 `~/.local/bin/gemini-app-run`。
- `setup-agent.sh` 会自动探测本机最优 `python3` 绝对路径并注入完整 macOS `PATH`（`/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin`）；同时 `mcp_server.py` 与 `gemini-app-run` 本身也原生兼容 macOS 系统自带 Python 3.9+。

---

## 各宿主配置详情

### 1. Antigravity

- **MCP 配置文件**：`~/.gemini/config/mcp_config.json`（参考 [examples/antigravity-mcp.json](../examples/antigravity-mcp.json)）
- **Skill 目录**：`~/.agents/skills/gemini-app/SKILL.md`
  > [!IMPORTANT]
  > **切勿把 `gemini-app` Skill 放到 `~/.gemini/config/skills/`！**
  > Antigravity 与 Gemini App 共用 `~/.gemini/config/skills/`。把 `gemini-app` 放在 `~/.agents/skills/gemini-app/` 可以让 Antigravity（和 Codex）自动发现，同时避免 Gemini App 自己读到“把任务派给 Gemini App”的 Skill 导致套娃。
- **生效方式**：按 `⌘Q` 完全退出并重开 Antigravity。
- **辅助功能**：在系统设置里勾选 `/Applications/Antigravity.app` 与 `~/.local/share/geminidock/gemini-ax-helper`。

### 2. Codex（CLI 与 ChatGPT 桌面端）

- **MCP 配置文件**：`~/.codex/config.toml`（参考 [examples/codex-config.toml](../examples/codex-config.toml)）
- **Skill 软链**：`~/.codex/skills/gemini-app` → `~/.agents/skills/gemini-app`
- **全局规则**：自动将 [AGENTS-snippet.md](../AGENTS-snippet.md) 追加到 `~/.codex/AGENTS.md`（若不想修改可加 `--no-agents-md`）
- **验证加载**：
  ```bash
  codex mcp list | grep gemini-app
  ```
  状态为 `enabled` 即生效。
- **生效方式**：重启 ChatGPT 桌面端（Codex 桌面版）或新开一个 `codex` CLI 会话。
- **辅助功能**：
  - 使用 Codex 桌面端：勾选 `/Applications/ChatGPT.app`；
  - 使用 Codex CLI：勾选对应终端（`Warp.app` / `iTerm.app` / `Terminal.app` / `Visual Studio Code.app`）。

### 3. Claude Code

- **Skill 目录**：`~/.claude/skills/gemini-app/SKILL.md`
- **MCP 注册**：
  ```bash
  claude mcp add -s user gemini-app -- /opt/homebrew/bin/python3 ~/.local/share/geminidock/mcp_server.py
  ```
- **辅助功能**：勾选运行 Claude Code 所在的终端或 IDE。

### 4. Cursor

- **MCP 配置文件**：`~/.cursor/mcp.json`（参考 [examples/cursor-mcp.json](../examples/cursor-mcp.json)）
- **生效方式**：重启 Cursor 或在 **Cursor Settings → MCP** 里点刷新。
- **辅助功能**：勾选 `/Applications/Cursor.app`。

---

## 작업을 맡기는 프롬프트 쓰는 법

주 에이전트에게 Gemini 앱에 일을 맡기라고 할 때는 다음 세 가지를 넣으세요([examples/brief-template.md](../examples/brief-template.md)를 그대로 써도 됩니다).
1. **프로젝트의 절대 경로**(Gemini에 연결된 상위 폴더 안이어야 함. 예: `/Users/<나>/projects/my-app`)
2. **바꿔도 되는 범위와 하면 안 되는 일**
3. **이 Mac에서 돌릴 확인 명령**(예: `pytest` / `npm test`)과, 실제 출력을 `result.md`에 적고 마지막 줄에 `DONE`을 적으라는 요구
