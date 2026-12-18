#!/usr/bin/env python3
"""Dual-mode stdio MCP bridge for Google Colab (zero third-party deps, Python 3.9+).

Supports two official Google Colab backends in one unified MCP server:
1. Headless GPU/TPU CLI Mode (recommended, zero browser tabs after one-time login):
   Wraps Google's official `googlecolab/google-colab-cli` (`colab`), exposing:
   - `colab_headless_status`: check auth (`whoami`), active sessions (`sessions`), and compute balance (`usage`)
   - `colab_gpu_run`: ephemeral `colab run` (provision GPU/TPU -> execute -> auto-release VM)
   - `colab_session_new` / `colab_session_exec` / `colab_session_stop`: persistent warm GPU kernel lifecycle
   - `colab_file_op`: `ls` / `upload` / `download` / `rm` / `install` (remote `uv`)
2. Browser Notebook Proxy Mode (backward-compatible visual `.ipynb` editing):
   Wraps Google's official `googlecolab/colab-mcp`, forwarding native tools &
   `notifications/tools/list_changed` while statically exposing `colab_connect`,
   `colab_status`, `colab_list_tools`, `colab_call_tool` so strict MCP hosts work reliably.
"""

from __future__ import annotations

import collections
import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SERVER_INFO = {"name": "geminidock-colab-mcp", "version": "2.0.0"}
PROTOCOL_VERSION = "2024-11-05"

_STANDARD_PATHS = [
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    str(Path.home() / ".local" / "bin"),
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
]

VALID_GPUS = frozenset({"T4", "L4", "G4", "A100", "H100"})
VALID_TPUS = frozenset({"V5E1", "V6E1"})
VALID_AUTH_MODES = frozenset({"oauth2", "adc"})
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

HEADLESS_TOOL_NAMES = frozenset({
    "colab_headless_status",
    "colab_gpu_run",
    "colab_session_new",
    "colab_session_exec",
    "colab_session_stop",
    "colab_file_op",
})

BROWSER_TOOL_NAMES = frozenset({
    "colab_connect",
    "colab_status",
    "colab_list_tools",
    "colab_call_tool",
})

BRIDGE_TOOL_NAMES = HEADLESS_TOOL_NAMES | BROWSER_TOOL_NAMES

BRIDGE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "colab_headless_status",
        "description": (
            "화면 없는 GPU 모드 점검: 공식 google-colab-cli 설치 상태, 로그인한 계정(colab whoami), "
            "실행 중인 클라우드 세션(colab sessions), 남은 컴퓨팅 단위(colab usage)를 봅니다. 브라우저를 열지 않습니다."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "auth": {
                    "type": "string",
                    "enum": ["oauth2", "adc"],
                    "description": "선택: 인증 방식(기본은 GEMINIDOCK_COLAB_AUTH 값 또는 oauth2)",
                },
            },
        },
    },
    {
        "name": "colab_gpu_run",
        "description": (
            "화면 없이 클라우드에서 한 번 실행합니다(공식 colab run 사용). 지정한 CPU/GPU/TPU 런타임을 자동으로 받아 "
            "넘겨받은 Python 코드나 이 Mac의 스크립트를 실행하고, stdout/stderr를 돌려준 뒤 VM을 자동으로 반납합니다(컴퓨팅 단위 낭비 방지). "
            "학습·평가, 대량 OCR/ASR, 데이터 분석처럼 따로 떨어진 작업에 알맞습니다."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "실행할 Python 코드 본문(script_path와 둘 중 하나만)",
                },
                "script_path": {
                    "type": "string",
                    "description": "이 Mac에 있는 Python 스크립트의 절대 경로(code와 둘 중 하나만)",
                },
                "gpu": {
                    "type": "string",
                    "enum": ["T4", "L4", "G4", "A100", "H100"],
                    "description": "선택: GPU 종류(gpu와 tpu를 모두 빼면 CPU 사용. 쓸 수 있는 종류는 Colab 계정 등급에 따라 다름)",
                },
                "tpu": {
                    "type": "string",
                    "enum": ["V5E1", "V6E1"],
                    "description": "선택: TPU 종류(gpu와 함께 쓸 수 없음)",
                },
                "high_mem": {
                    "type": "boolean",
                    "description": "메모리가 큰 사양을 요청할지 여부(Colab Pro/Pro+만 가능), 기본 false",
                    "default": False,
                },
                "keep": {
                    "type": "boolean",
                    "description": "실행이 끝난 뒤 VM을 남겨 둘지 여부(기본 false면 자동 반납. true면 session도 함께 정하는 것을 권장)",
                    "default": False,
                },
                "session": {
                    "type": "string",
                    "description": "선택: 세션 이름(keep=true와 함께 쓰면 나중에 colab_session_exec로 다시 쓰기 쉬움)",
                },
                "script_args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "선택: 스크립트에 넘길 명령줄 인자 목록",
                },
                "env": {
                    "type": "object",
                    "description": "선택: 원격 커널에 넣을 환경 변수(KEY: VALUE)",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "전체 제한 시간(초)(기본 600, 범위 15-3600)",
                    "default": 600,
                },
                "auth": {
                    "type": "string",
                    "enum": ["oauth2", "adc"],
                    "description": "선택: 인증 방식(oauth2 또는 adc)",
                },
            },
        },
    },
    {
        "name": "colab_session_new",
        "description": (
            "화면 없이 이름 있는 Colab 런타임을 만들어 유지합니다(colab new -s <session> 사용). "
            "여러 번의 colab_session_exec 사이에 Python import, 변수, GPU 메모리 상태가 그대로 남습니다. 다 쓰면 반드시 colab_session_stop으로 반납하세요."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "세션 이름(필수. 예: gpu1. 나중에 다시 쓰거나 없앨 때 사용)",
                },
                "gpu": {
                    "type": "string",
                    "enum": ["T4", "L4", "G4", "A100", "H100"],
                    "description": "선택: GPU 종류(gpu와 tpu를 모두 빼면 CPU 세션을 만듦)",
                },
                "tpu": {
                    "type": "string",
                    "enum": ["V5E1", "V6E1"],
                    "description": "선택: TPU 종류(gpu와 함께 쓸 수 없음)",
                },
                "high_mem": {
                    "type": "boolean",
                    "description": "메모리가 큰 사양을 요청할지 여부(Colab Pro/Pro+ 필요), 기본 false",
                    "default": False,
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "세션 만들기 제한 시간(초)(기본 180, 범위 15-600)",
                    "default": 180,
                },
                "auth": {
                    "type": "string",
                    "enum": ["oauth2", "adc"],
                    "description": "선택: 인증 방식(oauth2 또는 adc)",
                },
            },
            "required": ["session"],
        },
    },
    {
        "name": "colab_session_exec",
        "description": (
            "이미 만든 Colab 세션에서 Python 코드나 이 Mac의 .py/.ipynb 파일을 실행합니다(colab exec 사용). "
            "같은 커널 상태를 이어 쓰므로 모델이나 가중치를 다시 불러올 필요가 없습니다."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "대상 세션 이름(colab_session_new로 만든 것)",
                },
                "code": {
                    "type": "string",
                    "description": "stdin으로 실행할 Python / IPython 코드(file_path와 둘 중 하나만)",
                },
                "file_path": {
                    "type": "string",
                    "description": "이 Mac에 있는 .py 또는 .ipynb 파일 경로(읽어서 원격으로 보내 실행. code와 둘 중 하나만)",
                },
                "output_image": {
                    "type": "string",
                    "description": "선택: 원격에서 만든 이미지나 그래프를 이 Mac에 저장할 경로",
                },
                "env": {
                    "type": "object",
                    "description": "선택: 원격 커널에 넣을 환경 변수",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "실행 제한 시간(초)(기본 600, 범위 15-3600)",
                    "default": 600,
                },
                "auth": {
                    "type": "string",
                    "enum": ["oauth2", "adc"],
                    "description": "선택: 인증 방식(oauth2 또는 adc)",
                },
            },
            "required": ["session"],
        },
    },
    {
        "name": "colab_session_stop",
        "description": "지정한 Colab 세션을 멈추고 반납합니다(all=true면 실행 중인 세션을 모두 멈춤). 컴퓨팅 단위가 계속 쓰이는 것을 막습니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "멈출 세션 이름(all=false일 때 필수)",
                },
                "all": {
                    "type": "boolean",
                    "description": "실행 중인 세션을 모두 멈출지 여부(colab stop --all에 해당), 기본 false",
                    "default": False,
                },
                "auth": {
                    "type": "string",
                    "enum": ["oauth2", "adc"],
                    "description": "선택: 인증 방식(oauth2 또는 adc)",
                },
            },
        },
    },
    {
        "name": "colab_file_op",
        "description": (
            "Colab 세션의 원격 파일과 패키지를 다룹니다: ls(파일 목록), upload(이 Mac의 파일 올리기), "
            "download(원격 결과물 내려받기), rm(원격 파일 삭제), install(원격에서 uv/pip로 패키지 설치)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "대상 세션 이름",
                },
                "action": {
                    "type": "string",
                    "enum": ["ls", "upload", "download", "rm", "install"],
                    "description": "작업 종류: ls | upload | download | rm | install",
                },
                "local_path": {
                    "type": "string",
                    "description": "이 Mac의 파일 경로(upload / download일 때 필수)",
                },
                "remote_path": {
                    "type": "string",
                    "description": "원격 경로(ls는 기본 /content. upload / download / rm일 때 필수)",
                },
                "packages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "설치할 Python 패키지 목록(action=install일 때 필수. 예: ['torch', 'transformers'])",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "제한 시간(초)(기본 300, 범위 15-1800)",
                    "default": 300,
                },
                "auth": {
                    "type": "string",
                    "enum": ["oauth2", "adc"],
                    "description": "선택: 인증 방식(oauth2 또는 adc)",
                },
            },
            "required": ["session", "action"],
        },
    },
    {
        "name": "colab_connect",
        "description": (
            "[브라우저 모드] 브라우저의 Google Colab 세션을 열고 연결합니다(공식 colab-mcp의 "
            "open_colab_browser_connection 사용). 사용자가 브라우저에서 연결을 허용하면, 쓸 수 있게 된 "
            "Colab Notebook 도구와 인자 Schema를 모두 가져와 돌려줍니다. 평소 스크립트 실행은 화면 없는 도구 colab_gpu_run / colab_session_*를 먼저 쓰세요."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_sec": {
                    "type": "integer",
                    "description": "브라우저에서 연결을 허용할 때까지 기다릴 시간(초)(기본 75, 범위 15-180)",
                    "default": 75,
                },
            },
        },
    },
    {
        "name": "colab_status",
        "description": "[브라우저 모드] 공식 colab-mcp 하위 프로세스 상태, 브라우저 Colab 세션 연결 여부, 지금 쓸 수 있는 도구 이름 목록을 봅니다.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "colab_list_tools",
        "description": (
            "[브라우저 모드] 공식 colab-mcp에서 지금 쓸 수 있는 도구와 전체 인자 Schema를 바로 조회합니다"
            "(쓰고 있는 클라이언트가 notifications/tools/list_changed로 도구 목록을 자동 갱신하지 못할 때 사용)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "colab_call_tool",
        "description": (
            "[브라우저 모드] 공식 colab-mcp에서 쓸 수 있게 된 Notebook 도구를 부릅니다(예: add_code_cell, run_code_cell, "
            "get_cells, update_cell, delete_cell 등). 아직 연결하지 않았다면 먼저 colab_connect를 부르세요."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "부를 Colab 도구 이름(colab_connect나 colab_list_tools에서 확인)",
                },
                "arguments": {
                    "type": "object",
                    "description": "그 도구에 넘길 인자 객체(기본은 빈 객체 {})",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "도구 한 번 호출의 제한 시간(초)(기본 300, 범위 5-1800)",
                    "default": 300,
                },
            },
            "required": ["name"],
        },
    },
]


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    cur = [p for p in env.get("PATH", "").split(":") if p]
    for p in _STANDARD_PATHS:
        if p not in cur:
            cur.append(p)
    env["PATH"] = ":".join(cur)
    env.setdefault("NO_COLOR", "1")
    env.setdefault("TERM", "dumb")
    return env


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def resolve_colab_mcp_cmd() -> list[str]:
    """Resolve the official browser-mode colab-mcp executable command."""
    env_bin = (
        os.environ.get("GEMINIDOCK_COLAB_MCP_BIN")
        or os.environ.get("COLAB_MCP_BIN")
        or ""
    ).strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.suffix == ".py":
            return [sys.executable, str(p)]
        return [str(p)]

    candidates = [
        SCRIPT_DIR / "colab-mcp" / ".venv" / "bin" / "colab-mcp",
        Path.home() / ".local" / "share" / "geminidock" / "colab-mcp" / ".venv" / "bin" / "colab-mcp",
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return [str(cand)]

    which_bin = shutil.which("colab-mcp", path=_subprocess_env().get("PATH"))
    if which_bin:
        return [which_bin]

    return [str(candidates[0])]


def resolve_colab_cli_cmd() -> list[str]:
    """Resolve the official headless google-colab-cli (`colab`) executable command."""
    env_bin = (
        os.environ.get("GEMINIDOCK_COLAB_CLI_BIN")
        or os.environ.get("COLAB_CLI_BIN")
        or ""
    ).strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.suffix == ".py":
            return [sys.executable, str(p)]
        return [str(p)]

    candidates = [
        SCRIPT_DIR / "colab-mcp" / ".cli-venv" / "bin" / "colab",
        Path.home() / ".local" / "share" / "geminidock" / "colab-mcp" / ".cli-venv" / "bin" / "colab",
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return [str(cand)]

    which_bin = shutil.which("colab", path=_subprocess_env().get("PATH"))
    if which_bin:
        return [which_bin]

    return [str(candidates[0])]


def _looks_like_auth_needed(text: str) -> bool:
    low = (text or "").lower()
    markers = (
        "enter authorization code",
        "accounts.google.com/o/oauth2",
        "applicationdefaultauthcode",
        "eoferror",
        "eof when reading a line",
        "401 unauthorized",
        "403 forbidden",
        "invalid_grant",
        "could not automatically determine credentials",
        "no credentials",
        "not authenticated",
        "reauthentication is needed",
    )
    return any(m in low for m in markers)


def _auth_recovery_hint(auth_mode: str) -> str:
    if auth_mode == "adc":
        return (
            "쓸 수 있는 Google ADC 인증 정보가 없습니다. 터미널에서 한 번 실행하세요:\n"
            "gcloud auth application-default login "
            "--scopes=openid,https://www.googleapis.com/auth/cloud-platform,"
            "https://www.googleapis.com/auth/userinfo.email,"
            "https://www.googleapis.com/auth/colaboratory"
        )
    return (
        "Colab CLI의 최초 로그인 인증이 아직 끝나지 않았습니다. 터미널에서 `colab whoami`를 한 번 실행하고, "
        "터미널에 나온 Google 인증 링크를 열어 로그인한 뒤 인증 코드를 터미널에 붙여 넣으세요. "
        "Token이 시스템 키체인에 저장되면 그다음부터는 화면 없이 뒤에서 실행됩니다."
    )


class _PendingRPC:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.response: dict[str, Any] | None = None
        self.error: str | None = None


class ColabMCPBridge:
    """Thread-safe dual-mode MCP server: headless google-colab-cli + browser colab-mcp."""

    def __init__(
        self,
        upstream_cmd: list[str] | None = None,
        cli_cmd: list[str] | None = None,
        client_out=None,
    ) -> None:
        self.upstream_cmd = upstream_cmd or resolve_colab_mcp_cmd()
        self.cli_cmd = cli_cmd or resolve_colab_cli_cmd()
        self._client_out = client_out or sys.stdout
        self._client_write_lock = threading.Lock()
        self._upstream_write_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._pending_lock = threading.Lock()

        self._proc: subprocess.Popen[str] | None = None
        self._started = False
        self._last_start_error = ""
        self._next_rpc_id = 100000
        self._pending: dict[int, _PendingRPC] = {}
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=40)
        self._cached_upstream_tools: list[dict[str, Any]] = []
        self._list_changed_event = threading.Event()

    def _emit_client(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._client_write_lock:
            self._client_out.write(line)
            self._client_out.flush()

    def _is_proc_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _fail_all_pending(self, reason: str) -> None:
        with self._pending_lock:
            items = list(self._pending.values())
            self._pending.clear()
        for slot in items:
            slot.error = reason
            slot.event.set()

    def _stderr_reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stderr is not None
        try:
            for raw in proc.stderr:
                text = raw.rstrip("\r\n")
                if text:
                    self._stderr_tail.append(text)
        except Exception:
            pass

    def _stdout_reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    self._stderr_tail.append(f"[non-json stdout] {line[:200]}")
                    continue
                if not isinstance(msg, dict):
                    continue

                if "id" in msg and ("result" in msg or "error" in msg):
                    rpc_id = msg.get("id")
                    with self._pending_lock:
                        slot = self._pending.pop(rpc_id, None) if isinstance(rpc_id, int) else None
                    if slot is not None:
                        slot.response = msg
                        slot.event.set()
                    continue

                method = msg.get("method")
                if "id" in msg and method:
                    try:
                        self._send_upstream_raw({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                    except Exception:
                        pass
                    continue

                if method:
                    if method == "notifications/tools/list_changed":
                        self._list_changed_event.set()
                        self._emit_client({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
                    elif method in ("notifications/progress", "notifications/message"):
                        self._emit_client(msg)
        finally:
            with self._lifecycle_lock:
                if self._proc is proc:
                    self._started = False
            rc = proc.poll()
            self._fail_all_pending(f"colab-mcp 프로세스가 종료되었습니다(exit={rc})")

    def _send_upstream_raw(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise RuntimeError("colab-mcp가 실행 중이 아닙니다")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._upstream_write_lock:
            proc.stdin.write(line)
            proc.stdin.flush()

    def _rpc_upstream(self, method: str, params: dict[str, Any] | None = None, timeout_sec: float = 30.0) -> dict[str, Any]:
        with self._pending_lock:
            self._next_rpc_id += 1
            rpc_id = self._next_rpc_id
            slot = _PendingRPC()
            self._pending[rpc_id] = slot

        req: dict[str, Any] = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
        if params is not None:
            req["params"] = params

        try:
            self._send_upstream_raw(req)
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(rpc_id, None)
            raise RuntimeError(f"colab-mcp에 요청을 보내지 못했습니다({method}): {exc}") from exc

        if not slot.event.wait(timeout=timeout_sec):
            with self._pending_lock:
                self._pending.pop(rpc_id, None)
            raise TimeoutError(f"colab-mcp 응답 대기 시간 초과({method}, {timeout_sec:.0f}초 넘음)")

        if slot.error is not None:
            raise RuntimeError(slot.error)
        assert slot.response is not None
        return slot.response

    def ensure_started(self, timeout_sec: float | None = None) -> tuple[bool, str]:
        if timeout_sec is None:
            try:
                timeout_sec = float(os.environ.get("GEMINIDOCK_COLAB_STARTUP_TIMEOUT_SEC", "20"))
            except ValueError:
                timeout_sec = 20.0

        with self._lifecycle_lock:
            if self._started and self._is_proc_alive():
                return True, ""

            self._cleanup_proc_locked()
            exe = self.upstream_cmd[0]
            if "/" in exe and not Path(exe).exists():
                self._last_start_error = (
                    f"공식 colab-mcp 실행 파일이 없습니다: {exe}. "
                    "먼저 bash setup-colab.sh를 실행해 설치하세요."
                )
                return False, self._last_start_error

            try:
                proc = subprocess.Popen(
                    self.upstream_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                    env=_subprocess_env(),
                )
            except OSError as exc:
                self._last_start_error = (
                    f"공식 colab-mcp 실행 실패({' '.join(self.upstream_cmd)}): {exc}. "
                    "bash setup-colab.sh를 실행해 다시 설치하세요."
                )
                return False, self._last_start_error

            self._proc = proc
            self._stderr_tail.clear()
            threading.Thread(target=self._stdout_reader_loop, args=(proc,), daemon=True).start()
            threading.Thread(target=self._stderr_reader_loop, args=(proc,), daemon=True).start()

        try:
            init_resp = self._rpc_upstream(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": SERVER_INFO,
                },
                timeout_sec=timeout_sec,
            )
            if "error" in init_resp:
                raise RuntimeError(f"colab-mcp initialize 실패: {init_resp['error']}")
            self._send_upstream_raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
            with self._lifecycle_lock:
                self._started = True
                self._last_start_error = ""
            try:
                self._refresh_upstream_tools(timeout_sec=5.0)
            except Exception:
                pass
            return True, ""
        except Exception as exc:
            tail = " | ".join(list(self._stderr_tail)[-5:])
            err = f"공식 colab-mcp 초기화 실패: {exc}" + (f" (stderr: {tail})" if tail else "")
            with self._lifecycle_lock:
                self._last_start_error = err
                self._cleanup_proc_locked()
            return False, err

    def _cleanup_proc_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._started = False
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lifecycle_lock:
            self._cleanup_proc_locked()

    # ------------------------------------------------------------------
    # Headless google-colab-cli helpers & tool handlers
    # ------------------------------------------------------------------

    def _cli_exists(self) -> bool:
        if len(self.cli_cmd) >= 2 and self.cli_cmd[0] == sys.executable:
            return Path(self.cli_cmd[1]).is_file()
        exe = self.cli_cmd[0]
        if "/" in exe:
            return Path(exe).is_file() and os.access(exe, os.X_OK)
        return shutil.which(exe, path=_subprocess_env().get("PATH")) is not None

    @staticmethod
    def _resolve_auth_mode(args: dict[str, Any]) -> str:
        raw = str(args.get("auth") or os.environ.get("GEMINIDOCK_COLAB_AUTH") or "oauth2").strip().lower()
        return raw if raw in VALID_AUTH_MODES else "oauth2"

    @staticmethod
    def _validate_accelerator(args: dict[str, Any]) -> tuple[str, str, str | None]:
        gpu = str(args.get("gpu") or "").strip().upper()
        tpu = str(args.get("tpu") or "").strip().upper()
        if gpu and tpu:
            return "", "", "gpu와 tpu는 함께 쓸 수 없습니다. 하나만 지정하세요."
        if gpu and gpu not in VALID_GPUS:
            return "", "", f"지원하지 않는 gpu 종류: {gpu}(가능한 값: {', '.join(sorted(VALID_GPUS))})."
        if tpu and tpu not in VALID_TPUS:
            return "", "", f"지원하지 않는 tpu 종류: {tpu}(가능한 값: {', '.join(sorted(VALID_TPUS))})."
        return gpu, tpu, None

    @staticmethod
    def _clamp_timeout(raw: Any, default_sec: float, min_sec: float = 15.0, max_sec: float = 3600.0) -> float:
        try:
            return max(min_sec, min(max_sec, float(default_sec if raw is None else raw)))
        except (TypeError, ValueError):
            return default_sec

    def _run_colab_cli(
        self,
        subargs: list[str],
        *,
        auth_mode: str = "oauth2",
        stdin_text: str | None = None,
        timeout_sec: float = 120.0,
    ) -> dict[str, Any]:
        if not self._cli_exists():
            return {
                "ok": False,
                "exit_code": 127,
                "stdout": "",
                "stderr": f"공식 google-colab-cli 실행 파일이 없습니다: {self.cli_cmd[-1]}. bash setup-colab.sh를 실행해 설치하세요.",
                "auth_required": False,
            }

        full_cmd = list(self.cli_cmd) + ["--auth", auth_mode] + list(subargs)
        try:
            proc = subprocess.run(
                full_cmd,
                input=stdin_text,
                stdin=None if stdin_text is not None else subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=_subprocess_env(),
            )
            stdout = _strip_ansi(proc.stdout).strip()
            stderr = _strip_ansi(proc.stderr).strip()
            combined = f"{stdout}\n{stderr}"
            auth_needed = proc.returncode != 0 and _looks_like_auth_needed(combined)
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "auth_required": auth_needed,
            }
        except subprocess.TimeoutExpired as exc:
            stdout = _strip_ansi((exc.stdout or "") if isinstance(exc.stdout, str) else "").strip()
            stderr = _strip_ansi((exc.stderr or "") if isinstance(exc.stderr, str) else "").strip()
            return {
                "ok": False,
                "exit_code": 124,
                "stdout": stdout,
                "stderr": f"실행 시간 초과({timeout_sec:.0f}초 넘음)" + (f": {stderr}" if stderr else ""),
                "auth_required": False,
            }
        except OSError as exc:
            return {
                "ok": False,
                "exit_code": 126,
                "stdout": "",
                "stderr": f"colab CLI 호출 실패: {exc}",
                "auth_required": False,
            }

    def _format_cli_tool_result(
        self,
        res: dict[str, Any],
        *,
        auth_mode: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": res["ok"],
            "exit_code": res["exit_code"],
            "stdout": res["stdout"],
            "stderr": res["stderr"],
        }
        if extra:
            payload.update(extra)
        if res.get("auth_required"):
            payload["auth_required"] = True
            payload["hint"] = _auth_recovery_hint(auth_mode)
        return {
            "isError": not res["ok"],
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        }

    def _handle_colab_headless_status(self, args: dict[str, Any]) -> dict[str, Any]:
        auth_mode = self._resolve_auth_mode(args)
        installed = self._cli_exists()
        if not installed:
            payload = {
                "cli_installed": False,
                "cli_cmd": self.cli_cmd,
                "auth_mode": auth_mode,
                "authenticated": False,
                "error": "공식 google-colab-cli가 설치되어 있지 않습니다. bash setup-colab.sh를 실행해 설치하세요.",
            }
            return {"isError": True, "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]}

        ver_res = self._run_colab_cli(["version"], auth_mode=auth_mode, timeout_sec=15.0)
        who_res = self._run_colab_cli(["whoami"], auth_mode=auth_mode, timeout_sec=20.0)
        authenticated = bool(who_res["ok"] and not who_res["auth_required"])
        sessions_text = ""
        usage_text = ""
        if authenticated:
            sess_res = self._run_colab_cli(["sessions"], auth_mode=auth_mode, timeout_sec=20.0)
            sessions_text = sess_res["stdout"] or sess_res["stderr"]
            usage_res = self._run_colab_cli(["usage"], auth_mode=auth_mode, timeout_sec=20.0)
            usage_text = usage_res["stdout"] or usage_res["stderr"]

        payload = {
            "cli_installed": True,
            "cli_cmd": self.cli_cmd,
            "cli_version": ver_res["stdout"] if ver_res["ok"] else "",
            "auth_mode": auth_mode,
            "authenticated": authenticated,
            "whoami": who_res["stdout"] if authenticated else "",
            "sessions": sessions_text,
            "usage": usage_text,
            "hint": "" if authenticated else _auth_recovery_hint(auth_mode),
        }
        if not authenticated and who_res["stderr"]:
            payload["auth_detail"] = who_res["stderr"][:400]
        return {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        }

    def _handle_colab_gpu_run(self, args: dict[str, Any]) -> dict[str, Any]:
        auth_mode = self._resolve_auth_mode(args)
        code = args.get("code")
        script_path_raw = str(args.get("script_path") or "").strip()
        if (code is None or str(code) == "") and not script_path_raw:
            return {"isError": True, "content": [{"type": "text", "text": "colab_gpu_run에는 code나 script_path 중 하나가 필요합니다."}]}
        if code and script_path_raw:
            return {"isError": True, "content": [{"type": "text", "text": "code와 script_path는 하나만 주세요."}]}

        gpu, tpu, accel_err = self._validate_accelerator(args)
        if accel_err:
            return {"isError": True, "content": [{"type": "text", "text": accel_err}]}

        timeout_sec = self._clamp_timeout(args.get("timeout_sec"), default_sec=600.0, min_sec=15.0, max_sec=3600.0)
        keep = bool(args.get("keep", False))
        high_mem = bool(args.get("high_mem", False))
        session = str(args.get("session") or "").strip()

        subargs = ["run", "--timeout", str(int(timeout_sec))]
        if session:
            subargs.extend(["-s", session])
        if gpu:
            subargs.extend(["--gpu", gpu])
        if tpu:
            subargs.extend(["--tpu", tpu])
        if high_mem:
            subargs.append("--high-mem")
        if keep:
            subargs.append("--keep")

        env_map = args.get("env")
        if isinstance(env_map, dict):
            for k, v in env_map.items():
                ks = str(k).strip()
                if ks:
                    subargs.extend(["--env", f"{ks}={v}"])

        temp_script: Path | None = None
        try:
            if script_path_raw:
                script_p = Path(script_path_raw).expanduser()
                if not script_p.is_file():
                    return {"isError": True, "content": [{"type": "text", "text": f"이 Mac에 스크립트가 없습니다: {script_p}"}]}
                target_script = str(script_p)
            else:
                fd, tmp_name = tempfile.mkstemp(prefix="geminidock-colab-", suffix=".py")
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(str(code))
                temp_script = Path(tmp_name)
                target_script = tmp_name

            subargs.append(target_script)
            script_args = args.get("script_args")
            if isinstance(script_args, list):
                subargs.extend(str(x) for x in script_args)

            res = self._run_colab_cli(subargs, auth_mode=auth_mode, timeout_sec=timeout_sec + 60.0)
            extra = {
                "accelerator": gpu or tpu or "CPU",
                "vm_released": (not keep) and res["ok"],
            }
            if session:
                extra["session"] = session
            return self._format_cli_tool_result(res, auth_mode=auth_mode, extra=extra)
        finally:
            if temp_script is not None:
                try:
                    temp_script.unlink(missing_ok=True)
                except OSError:
                    pass

    def _handle_colab_session_new(self, args: dict[str, Any]) -> dict[str, Any]:
        auth_mode = self._resolve_auth_mode(args)
        session = str(args.get("session") or "").strip()
        if not session:
            return {"isError": True, "content": [{"type": "text", "text": "필수 인자 session이 없습니다(gpu1처럼 짧은 이름을 권장)."}]}
        gpu, tpu, accel_err = self._validate_accelerator(args)
        if accel_err:
            return {"isError": True, "content": [{"type": "text", "text": accel_err}]}

        timeout_sec = self._clamp_timeout(args.get("timeout_sec"), default_sec=180.0, min_sec=15.0, max_sec=600.0)
        subargs = ["new", "-s", session]
        if gpu:
            subargs.extend(["--gpu", gpu])
        if tpu:
            subargs.extend(["--tpu", tpu])
        if bool(args.get("high_mem", False)):
            subargs.append("--high-mem")

        res = self._run_colab_cli(subargs, auth_mode=auth_mode, timeout_sec=timeout_sec)
        extra: dict[str, Any] = {"session": session, "accelerator": gpu or tpu or "CPU"}
        if not res["ok"] and ("400" in res["stderr"] or "400" in res["stdout"]) and (gpu or tpu):
            extra["hint"] = f"이 계정에서는 아직 {gpu or tpu}를 쓸 수 없는 것 같습니다. gpu='T4'로 바꾸거나 gpu를 빼고 CPU를 쓰세요."
        return self._format_cli_tool_result(res, auth_mode=auth_mode, extra=extra)

    def _handle_colab_session_exec(self, args: dict[str, Any]) -> dict[str, Any]:
        auth_mode = self._resolve_auth_mode(args)
        session = str(args.get("session") or "").strip()
        if not session:
            return {"isError": True, "content": [{"type": "text", "text": "필수 인자 session이 없습니다."}]}
        code = args.get("code")
        file_path_raw = str(args.get("file_path") or "").strip()
        if (code is None or str(code) == "") and not file_path_raw:
            return {"isError": True, "content": [{"type": "text", "text": "colab_session_exec에는 code나 file_path 중 하나가 필요합니다."}]}
        if code and file_path_raw:
            return {"isError": True, "content": [{"type": "text", "text": "code와 file_path는 하나만 주세요."}]}

        timeout_sec = self._clamp_timeout(args.get("timeout_sec"), default_sec=600.0, min_sec=15.0, max_sec=3600.0)
        subargs = ["exec", "-s", session, "--timeout", str(int(timeout_sec))]
        stdin_text: str | None = None
        if file_path_raw:
            fp = Path(file_path_raw).expanduser()
            if not fp.is_file():
                return {"isError": True, "content": [{"type": "text", "text": f"이 Mac에 파일이 없습니다: {fp}"}]}
            subargs.extend(["-f", str(fp)])
        else:
            stdin_text = str(code)

        output_image = str(args.get("output_image") or "").strip()
        if output_image:
            subargs.extend(["--output-image", str(Path(output_image).expanduser())])

        env_map = args.get("env")
        if isinstance(env_map, dict):
            for k, v in env_map.items():
                ks = str(k).strip()
                if ks:
                    subargs.extend(["--env", f"{ks}={v}"])

        res = self._run_colab_cli(subargs, auth_mode=auth_mode, stdin_text=stdin_text, timeout_sec=timeout_sec + 30.0)
        return self._format_cli_tool_result(res, auth_mode=auth_mode, extra={"session": session})

    def _handle_colab_session_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        auth_mode = self._resolve_auth_mode(args)
        stop_all = bool(args.get("all", False))
        session = str(args.get("session") or "").strip()
        if not stop_all and not session:
            return {"isError": True, "content": [{"type": "text", "text": "session 이름을 주거나, all=true로 실행 중인 세션을 모두 멈추세요."}]}
        subargs = ["stop", "--all"] if stop_all else ["stop", "-s", session]
        res = self._run_colab_cli(subargs, auth_mode=auth_mode, timeout_sec=60.0)
        return self._format_cli_tool_result(res, auth_mode=auth_mode, extra={"session": session, "all": stop_all})

    def _handle_colab_file_op(self, args: dict[str, Any]) -> dict[str, Any]:
        auth_mode = self._resolve_auth_mode(args)
        session = str(args.get("session") or "").strip()
        action = str(args.get("action") or "").strip().lower()
        if not session:
            return {"isError": True, "content": [{"type": "text", "text": "필수 인자 session이 없습니다."}]}
        if action not in ("ls", "upload", "download", "rm", "install"):
            return {"isError": True, "content": [{"type": "text", "text": f"지원하지 않는 action: {action}(가능한 값: ls/upload/download/rm/install)."}]}

        timeout_sec = self._clamp_timeout(args.get("timeout_sec"), default_sec=300.0, min_sec=15.0, max_sec=1800.0)
        local_path = str(args.get("local_path") or "").strip()
        remote_path = str(args.get("remote_path") or "").strip()

        if action == "ls":
            subargs = ["ls", "-s", session]
            if remote_path:
                subargs.append(remote_path)
        elif action == "upload":
            if not local_path or not remote_path:
                return {"isError": True, "content": [{"type": "text", "text": "upload에는 local_path와 remote_path가 모두 필요합니다."}]}
            lp = Path(local_path).expanduser()
            if not lp.is_file():
                return {"isError": True, "content": [{"type": "text", "text": f"올릴 파일이 이 Mac에 없습니다: {lp}"}]}
            subargs = ["upload", "-s", session, str(lp), remote_path]
        elif action == "download":
            if not remote_path or not local_path:
                return {"isError": True, "content": [{"type": "text", "text": "download에는 remote_path와 local_path가 모두 필요합니다."}]}
            subargs = ["download", "-s", session, remote_path, str(Path(local_path).expanduser())]
        elif action == "rm":
            if not remote_path:
                return {"isError": True, "content": [{"type": "text", "text": "rm에는 remote_path가 필요합니다."}]}
            subargs = ["rm", "-s", session, remote_path]
        else:  # install
            pkgs = args.get("packages")
            if not isinstance(pkgs, list) or not [str(p).strip() for p in pkgs if str(p).strip()]:
                return {"isError": True, "content": [{"type": "text", "text": "install에는 비어 있지 않은 packages 목록이 필요합니다."}]}
            subargs = ["install", "-s", session] + [str(p).strip() for p in pkgs if str(p).strip()]

        res = self._run_colab_cli(subargs, auth_mode=auth_mode, timeout_sec=timeout_sec)
        return self._format_cli_tool_result(res, auth_mode=auth_mode, extra={"session": session, "action": action})

    # ------------------------------------------------------------------
    # Browser colab-mcp helpers & tool handlers (backward-compatible)
    # ------------------------------------------------------------------

    def _refresh_upstream_tools(self, timeout_sec: float = 8.0) -> list[dict[str, Any]]:
        resp = self._rpc_upstream("tools/list", {}, timeout_sec=timeout_sec)
        if "error" in resp:
            raise RuntimeError(f"colab-mcp tools/list 실패: {resp['error']}")
        tools = (resp.get("result") or {}).get("tools") or []
        if isinstance(tools, list):
            self._cached_upstream_tools = [t for t in tools if isinstance(t, dict) and t.get("name")]
        return list(self._cached_upstream_tools)

    @staticmethod
    def _unlocked_tools_from(upstream_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [t for t in upstream_tools if t.get("name") != "open_colab_browser_connection"]

    @staticmethod
    def _summarize_tool(tool: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "inputSchema": tool.get("inputSchema") or {"type": "object", "properties": {}},
        }

    def _merged_tools_list(self) -> list[dict[str, Any]]:
        ok, _ = self.ensure_started()
        upstream_tools: list[dict[str, Any]] = []
        if ok:
            try:
                upstream_tools = self._refresh_upstream_tools(timeout_sec=5.0)
            except Exception:
                upstream_tools = list(self._cached_upstream_tools)
        merged = list(BRIDGE_TOOLS)
        seen = set(BRIDGE_TOOL_NAMES)
        for tool in upstream_tools:
            name = str(tool.get("name") or "")
            if name and name not in seen:
                merged.append(tool)
                seen.add(name)
        return merged

    def _handle_colab_status(self) -> dict[str, Any]:
        ok, err = self.ensure_started()
        upstream_tools: list[dict[str, Any]] = []
        if ok:
            try:
                upstream_tools = self._refresh_upstream_tools(timeout_sec=5.0)
            except Exception as exc:
                err = str(exc)
        unlocked = self._unlocked_tools_from(upstream_tools)
        payload = {
            "upstream_running": ok and self._is_proc_alive(),
            "upstream_cmd": self.upstream_cmd,
            "headless_cli_installed": self._cli_exists(),
            "headless_cli_cmd": self.cli_cmd,
            "connected": len(unlocked) > 0,
            "unlocked_tool_count": len(unlocked),
            "unlocked_tools": [t["name"] for t in unlocked],
            "all_upstream_tools": [t["name"] for t in upstream_tools],
            "error": err or self._last_start_error,
        }
        return {
            "isError": not ok,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        }

    def _handle_colab_list_tools(self) -> dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"isError": True, "content": [{"type": "text", "text": err}]}
        try:
            upstream_tools = self._refresh_upstream_tools(timeout_sec=10.0)
        except Exception as exc:
            return {"isError": True, "content": [{"type": "text", "text": f"Colab 도구 목록을 가져오지 못했습니다: {exc}"}]}
        unlocked = self._unlocked_tools_from(upstream_tools)
        payload = {
            "connected": len(unlocked) > 0,
            "unlocked_tool_count": len(unlocked),
            "tools": [self._summarize_tool(t) for t in upstream_tools],
            "hint": (
                "Colab 브라우저 세션에 연결되어 있습니다. colab_call_tool(name=..., arguments=...)로 위의 도구를 부를 수 있습니다."
                if unlocked
                else "아직 Colab 브라우저 세션에 연결되어 있지 않습니다. GPU 스크립트만 실행하려면 colab_gpu_run을 먼저 쓰고, 웹 Notebook을 편집하려면 colab_connect를 부르세요."
            ),
        }
        return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]}

    def _handle_colab_connect(self, args: dict[str, Any]) -> dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"isError": True, "content": [{"type": "text", "text": err}]}

        timeout_sec = self._clamp_timeout(args.get("timeout_sec"), default_sec=75.0, min_sec=15.0, max_sec=180.0)

        self._list_changed_event.clear()
        try:
            resp = self._rpc_upstream(
                "tools/call",
                {"name": "open_colab_browser_connection", "arguments": {}},
                timeout_sec=timeout_sec,
            )
        except Exception as exc:
            return {"isError": True, "content": [{"type": "text", "text": f"Colab 연결 실패: {exc}"}]}

        if "error" in resp:
            return {"isError": True, "content": [{"type": "text", "text": f"open_colab_browser_connection이 오류를 돌려줬습니다: {resp['error']}"}]}

        call_result = resp.get("result") or {}
        self._list_changed_event.wait(timeout=1.0)
        upstream_tools: list[dict[str, Any]] = []
        try:
            upstream_tools = self._refresh_upstream_tools(timeout_sec=8.0)
        except Exception:
            upstream_tools = list(self._cached_upstream_tools)

        unlocked = self._unlocked_tools_from(upstream_tools)
        raw_text = ""
        for item in call_result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                raw_text += str(item.get("text") or "")
        structured = call_result.get("structuredContent") or {}
        reported_ok = (structured.get("result") is True) or (raw_text.strip().lower() == "true")
        connected = len(unlocked) > 0 or reported_ok

        payload = {
            "connected": connected,
            "message": (
                f"브라우저의 Google Colab 세션에 연결했고, Notebook 도구 {len(unlocked)}개를 쓸 수 있습니다. "
                "colab_call_tool(name=..., arguments=...)로 바로 부르세요."
                if connected
                else "제한 시간 안에 Colab 브라우저 연결이 끝나지 않았습니다. 방금 열린 Colab 탭에서 Google 계정으로 로그인하고 연결을 허용한 뒤 colab_connect를 다시 부르세요."
            ),
            "unlocked_tool_count": len(unlocked),
            "tools": [self._summarize_tool(t) for t in unlocked],
        }
        return {
            "isError": not connected,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        }

    def _handle_colab_call_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(args.get("name") or "").strip()
        if not tool_name:
            return {"isError": True, "content": [{"type": "text", "text": "필수 인자 name(부를 Colab 도구 이름)이 없습니다."}]}
        if tool_name in BRIDGE_TOOL_NAMES:
            return {"isError": True, "content": [{"type": "text", "text": f"colab_call_tool로 이 연결 프로그램의 도구 {tool_name}을 다시 부를 수는 없습니다."}]}

        tool_args = args.get("arguments")
        if tool_args is None:
            tool_args = {}
        if not isinstance(tool_args, dict):
            return {"isError": True, "content": [{"type": "text", "text": "arguments는 JSON 객체여야 합니다."}]}

        timeout_sec = self._clamp_timeout(args.get("timeout_sec"), default_sec=300.0, min_sec=5.0, max_sec=1800.0)
        return self._forward_upstream_tool(tool_name, tool_args, timeout_sec=timeout_sec)

    def _forward_upstream_tool(self, tool_name: str, tool_args: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
        ok, err = self.ensure_started()
        if not ok:
            return {"isError": True, "content": [{"type": "text", "text": err}]}
        try:
            resp = self._rpc_upstream(
                "tools/call",
                {"name": tool_name, "arguments": tool_args},
                timeout_sec=timeout_sec,
            )
        except Exception as exc:
            return {"isError": True, "content": [{"type": "text", "text": f"Colab 도구 {tool_name} 호출 실패: {exc}"}]}

        if "error" in resp:
            err_msg = resp["error"].get("message") if isinstance(resp["error"], dict) else str(resp["error"])
            return {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"Colab 도구 {tool_name} 호출 실패: {err_msg}\n"
                            "참고: 브라우저에 아직 연결하지 않았거나 탭이 끊겼다면 먼저 colab_connect를 부르고, colab_list_tools로 쓸 수 있는 도구 이름을 확인하세요."
                        ),
                    }
                ],
            }
        result = resp.get("result")
        if isinstance(result, dict):
            return result
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        if method == "notifications/initialized" or req_id is None:
            return None

        if method == "initialize":
            self.ensure_started()
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": SERVER_INFO,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self._merged_tools_list()},
            }

        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                args = {}

            if name == "colab_headless_status":
                res = self._handle_colab_headless_status(args)
            elif name == "colab_gpu_run":
                res = self._handle_colab_gpu_run(args)
            elif name == "colab_session_new":
                res = self._handle_colab_session_new(args)
            elif name == "colab_session_exec":
                res = self._handle_colab_session_exec(args)
            elif name == "colab_session_stop":
                res = self._handle_colab_session_stop(args)
            elif name == "colab_file_op":
                res = self._handle_colab_file_op(args)
            elif name == "colab_connect":
                res = self._handle_colab_connect(args)
            elif name == "colab_status":
                res = self._handle_colab_status()
            elif name == "colab_list_tools":
                res = self._handle_colab_list_tools()
            elif name == "colab_call_tool":
                res = self._handle_colab_call_tool(args)
            elif name:
                t_sec = 75.0 if name == "open_colab_browser_connection" else 300.0
                res = self._forward_upstream_tool(name, args, timeout_sec=t_sec)
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Missing tool name"}}
            return {"jsonrpc": "2.0", "id": req_id, "result": res}

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main() -> int:
    bridge = ColabMCPBridge()

    def _on_signal(_signum, _frame):
        bridge.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    def _dispatch_worker(req: dict[str, Any]) -> None:
        try:
            resp = bridge.handle_request(req)
        except Exception as exc:
            req_id = req.get("id")
            if req_id is None:
                return
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": f"Internal error: {exc}"}}
        if resp is not None:
            bridge._emit_client(resp)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="colab-mcp-worker") as pool:
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                except json.JSONDecodeError as exc:
                    bridge._emit_client({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
                    continue
                if req.get("method") == "tools/call":
                    pool.submit(_dispatch_worker, req)
                else:
                    _dispatch_worker(req)
    finally:
        bridge.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
