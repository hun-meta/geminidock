#!/usr/bin/env python3
"""Unit tests for dual-mode colab_mcp_bridge.py (headless google-colab-cli + browser colab-mcp) and setup-colab.sh."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = REPO_DIR / "colab_mcp_bridge.py"
SETUP_COLAB_SCRIPT = REPO_DIR / "setup-colab.sh"

FAKE_UPSTREAM_SOURCE = r'''#!/usr/bin/env python3
import json
import sys

connected = False

INITIAL_TOOLS = [
    {
        "name": "open_colab_browser_connection",
        "description": "Opens a connection to Google Colab browser session.",
        "inputSchema": {"type": "object", "properties": {}},
    }
]

UNLOCKED_TOOLS = INITIAL_TOOLS + [
    {
        "name": "add_code_cell",
        "description": "Adds a Python code cell to the connected Colab notebook.",
        "inputSchema": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
    },
    {
        "name": "run_code_cell",
        "description": "Runs a code cell in the connected Colab runtime.",
        "inputSchema": {
            "type": "object",
            "properties": {"cell_id": {"type": "string"}},
            "required": ["cell_id"],
        },
    },
]

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    req = json.loads(line)
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        continue
    if method == "initialize":
        emit({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "FakeColabMCP", "version": "1.0.0"},
            },
        })
        continue
    if method == "tools/list":
        emit({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": UNLOCKED_TOOLS if connected else INITIAL_TOOLS},
        })
        continue
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "open_colab_browser_connection":
            connected = True
            emit({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": "true"}],
                    "structuredContent": {"result": True},
                },
            })
            continue
        if name == "crash_now":
            sys.exit(42)
        if not connected:
            emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Tool {name} not available before connection"},
            })
            continue
        if name == "add_code_cell":
            emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"cell_id": "cell-1", "code": args.get("code", "")})}]
                },
            })
            continue
        if name == "run_code_cell":
            emit({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"executed {args.get('cell_id')}: NVIDIA T4 OK"}]
                },
            })
            continue
        emit({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unknown tool: {name}"},
        })
        continue
    emit({
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    })
'''

FAKE_CLI_SOURCE = r'''#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
# Strip global --auth <mode>
auth_mode = "oauth2"
if len(args) >= 2 and args[0] == "--auth":
    auth_mode = args[1]
    args = args[2:]

sub = args[0] if args else ""

if sub == "version":
    print("google-colab-cli 0.9.9-mock")
    sys.exit(0)

if os.environ.get("FAKE_COLAB_UNAUTH") == "1":
    sys.stderr.write("Please visit https://accounts.google.com/o/oauth2/auth\nEnter authorization code: EOFError\n")
    sys.exit(1)

if sub == "whoami":
    print(f"email: user@example.com (auth={auth_mode})")
    sys.exit(0)
if sub == "sessions":
    print("gpu1  T4  running")
    sys.exit(0)
if sub == "usage":
    print("compute_units: 95.0 remaining")
    sys.exit(0)
if sub == "new":
    if "H100" in args and os.environ.get("FAKE_DENY_H100") == "1":
        sys.stderr.write("HTTP 400: H100 quota unavailable")
        sys.exit(1)
    print(json.dumps({"cmd": "new", "args": args, "auth": auth_mode}))
    sys.exit(0)
if sub == "run":
    script_path = ""
    for item in args[1:]:
        if item.endswith(".py") and Path(item).is_file():
            script_path = item
            break
    content = Path(script_path).read_text(encoding="utf-8") if script_path else ""
    if "SLOW_GPU" in content:
        time.sleep(1.2)
    print(json.dumps({"cmd": "run", "args": args, "code": content, "auth": auth_mode}))
    sys.exit(0)
if sub == "exec":
    stdin_code = ""
    if "-f" in args:
        f_idx = args.index("-f") + 1
        stdin_code = Path(args[f_idx]).read_text(encoding="utf-8")
    else:
        stdin_code = sys.stdin.read()
    print(json.dumps({"cmd": "exec", "args": args, "code": stdin_code, "auth": auth_mode}))
    sys.exit(0)
if sub in ("stop", "ls", "upload", "download", "rm", "install"):
    print(json.dumps({"cmd": sub, "args": args, "auth": auth_mode}))
    sys.exit(0)

sys.stderr.write(f"unknown subcommand: {sub}\n")
sys.exit(2)
'''


class _BridgeClient:
    def __init__(self, upstream_bin: str, cli_bin: str = "", extra_env: dict[str, str] | None = None) -> None:
        env = os.environ.copy()
        env["GEMINIDOCK_COLAB_MCP_BIN"] = upstream_bin
        if cli_bin:
            env["GEMINIDOCK_COLAB_CLI_BIN"] = cli_bin
        if extra_env:
            env.update(extra_env)
        self.proc = subprocess.Popen(
            [sys.executable, str(BRIDGE_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.notifications: list[dict] = []

    def send(self, payload: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def rpc(self, req_id: int, method: str, params: dict | None = None) -> dict:
        req: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            req["params"] = params
        self.send(req)
        assert self.proc.stdout is not None
        while True:
            raw = self.proc.stdout.readline()
            if not raw:
                raise RuntimeError("Bridge stdout closed unexpectedly")
            msg = json.loads(raw)
            if "id" not in msg:
                self.notifications.append(msg)
                continue
            if msg.get("id") == req_id:
                return msg

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass


class TestColabMCPBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory(prefix="colab-bridge-test-")
        self.fake_upstream = Path(self.tmpdir.name) / "fake_colab_mcp.py"
        self.fake_upstream.write_text(FAKE_UPSTREAM_SOURCE, encoding="utf-8")
        os.chmod(self.fake_upstream, 0o755)
        self.fake_cli = Path(self.tmpdir.name) / "fake_colab_cli.py"
        self.fake_cli.write_text(FAKE_CLI_SOURCE, encoding="utf-8")
        os.chmod(self.fake_cli, 0o755)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_full_connect_unlock_and_dual_call_paths(self) -> None:
        client = _BridgeClient(str(self.fake_upstream), str(self.fake_cli))
        try:
            init_resp = client.rpc(
                1,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "unit-test", "version": "2.0"},
                },
            )
            self.assertEqual(init_resp["result"]["capabilities"]["tools"]["listChanged"], True)
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

            list1 = client.rpc(2, "tools/list", {})
            tool_names_before = [t["name"] for t in list1["result"]["tools"]]
            for expected in (
                "colab_headless_status",
                "colab_gpu_run",
                "colab_session_new",
                "colab_session_exec",
                "colab_session_stop",
                "colab_file_op",
                "colab_connect",
                "colab_status",
                "colab_list_tools",
                "colab_call_tool",
                "open_colab_browser_connection",
            ):
                self.assertIn(expected, tool_names_before)
            self.assertNotIn("run_code_cell", tool_names_before)

            status1 = client.rpc(3, "tools/call", {"name": "colab_status", "arguments": {}})
            st1_data = json.loads(status1["result"]["content"][0]["text"])
            self.assertTrue(st1_data["upstream_running"])
            self.assertTrue(st1_data["headless_cli_installed"])
            self.assertFalse(st1_data["connected"])

            locked = client.rpc(4, "tools/call", {"name": "colab_call_tool", "arguments": {"name": "run_code_cell", "arguments": {"cell_id": "c1"}}})
            self.assertTrue(locked["result"]["isError"])
            self.assertIn("colab_connect", locked["result"]["content"][0]["text"])

            conn = client.rpc(5, "tools/call", {"name": "colab_connect", "arguments": {}})
            self.assertFalse(conn["result"]["isError"])
            conn_data = json.loads(conn["result"]["content"][0]["text"])
            self.assertTrue(conn_data["connected"])
            self.assertEqual([t["name"] for t in conn_data["tools"]], ["add_code_cell", "run_code_cell"])
            self.assertTrue(any(n.get("method") == "notifications/tools/list_changed" for n in client.notifications))

            add_res = client.rpc(
                6,
                "tools/call",
                {"name": "colab_call_tool", "arguments": {"name": "add_code_cell", "arguments": {"code": "print('hi')"}}},
            )
            self.assertFalse(add_res["result"].get("isError", False))
            self.assertEqual(json.loads(add_res["result"]["content"][0]["text"])["cell_id"], "cell-1")

            run_res = client.rpc(7, "tools/call", {"name": "run_code_cell", "arguments": {"cell_id": "cell-1"}})
            self.assertFalse(run_res["result"].get("isError", False))
            self.assertIn("NVIDIA T4 OK", run_res["result"]["content"][0]["text"])

            rec = client.rpc(8, "tools/call", {"name": "colab_call_tool", "arguments": {"name": "colab_gpu_run"}})
            self.assertTrue(rec["result"]["isError"])
            self.assertIn("다시 부를 수는 없습니다", rec["result"]["content"][0]["text"])
        finally:
            client.close()

    def test_headless_gpu_lifecycle_and_file_ops(self) -> None:
        client = _BridgeClient(str(self.fake_upstream), str(self.fake_cli))
        try:
            client.rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

            # 1. Headless status
            hs = client.rpc(2, "tools/call", {"name": "colab_headless_status", "arguments": {}})
            self.assertFalse(hs["result"]["isError"])
            hs_data = json.loads(hs["result"]["content"][0]["text"])
            self.assertTrue(hs_data["cli_installed"])
            self.assertTrue(hs_data["authenticated"])
            self.assertIn("user@example.com", hs_data["whoami"])
            self.assertIn("95.0", hs_data["usage"])

            # 2. Ephemeral GPU run with inline code
            run_r = client.rpc(
                3,
                "tools/call",
                {
                    "name": "colab_gpu_run",
                    "arguments": {
                        "code": "import torch; print(torch.cuda.is_available())",
                        "gpu": "T4",
                        "env": {"FOO": "BAR"},
                        "script_args": ["--epochs", "2"],
                        "timeout_sec": 120,
                    },
                },
            )
            self.assertFalse(run_r["result"]["isError"], run_r)
            run_data = json.loads(run_r["result"]["content"][0]["text"])
            self.assertTrue(run_data["vm_released"])
            self.assertEqual(run_data["accelerator"], "T4")
            inner = json.loads(run_data["stdout"])
            self.assertEqual(inner["cmd"], "run")
            self.assertIn("--gpu", inner["args"])
            self.assertIn("T4", inner["args"])
            self.assertIn("FOO=BAR", inner["args"])
            self.assertIn("--epochs", inner["args"])
            self.assertIn("torch.cuda.is_available", inner["code"])

            # 3. Invalid GPU rejected before calling CLI (blocks silent A100 fallback)
            bad_gpu = client.rpc(4, "tools/call", {"name": "colab_gpu_run", "arguments": {"code": "print(1)", "gpu": "RTX9999"}})
            self.assertTrue(bad_gpu["result"]["isError"])
            self.assertIn("지원하지 않는 gpu", bad_gpu["result"]["content"][0]["text"])

            # 4. Persistent session new -> exec -> file ops -> stop
            new_r = client.rpc(5, "tools/call", {"name": "colab_session_new", "arguments": {"session": "gpu1", "gpu": "L4", "high_mem": True}})
            self.assertFalse(new_r["result"]["isError"])
            new_inner = json.loads(json.loads(new_r["result"]["content"][0]["text"])["stdout"])
            self.assertEqual(new_inner["args"], ["new", "-s", "gpu1", "--gpu", "L4", "--high-mem"])

            exec_r = client.rpc(6, "tools/call", {"name": "colab_session_exec", "arguments": {"session": "gpu1", "code": "print('warm')"}})
            self.assertFalse(exec_r["result"]["isError"])
            exec_inner = json.loads(json.loads(exec_r["result"]["content"][0]["text"])["stdout"])
            self.assertEqual(exec_inner["code"], "print('warm')")

            local_f = Path(self.tmpdir.name) / "data.csv"
            local_f.write_text("a,b\n1,2\n", encoding="utf-8")
            up_r = client.rpc(
                7,
                "tools/call",
                {"name": "colab_file_op", "arguments": {"session": "gpu1", "action": "upload", "local_path": str(local_f), "remote_path": "/content/data.csv"}},
            )
            self.assertFalse(up_r["result"]["isError"])
            inst_r = client.rpc(
                8,
                "tools/call",
                {"name": "colab_file_op", "arguments": {"session": "gpu1", "action": "install", "packages": ["torch", "accelerate"]}},
            )
            self.assertFalse(inst_r["result"]["isError"])
            inst_inner = json.loads(json.loads(inst_r["result"]["content"][0]["text"])["stdout"])
            self.assertEqual(inst_inner["args"], ["install", "-s", "gpu1", "torch", "accelerate"])

            stop_r = client.rpc(9, "tools/call", {"name": "colab_session_stop", "arguments": {"session": "gpu1"}})
            self.assertFalse(stop_r["result"]["isError"])
            stop_inner = json.loads(json.loads(stop_r["result"]["content"][0]["text"])["stdout"])
            self.assertEqual(stop_inner["args"], ["stop", "-s", "gpu1"])
        finally:
            client.close()

    def test_headless_unauthenticated_returns_clear_login_hint_without_hanging(self) -> None:
        client = _BridgeClient(str(self.fake_upstream), str(self.fake_cli), extra_env={"FAKE_COLAB_UNAUTH": "1"})
        try:
            client.rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

            hs = client.rpc(2, "tools/call", {"name": "colab_headless_status", "arguments": {}})
            data = json.loads(hs["result"]["content"][0]["text"])
            self.assertTrue(data["cli_installed"])
            self.assertFalse(data["authenticated"])
            self.assertIn("colab whoami", data["hint"])

            run_r = client.rpc(3, "tools/call", {"name": "colab_gpu_run", "arguments": {"code": "print(1)", "gpu": "T4"}})
            self.assertTrue(run_r["result"]["isError"])
            run_data = json.loads(run_r["result"]["content"][0]["text"])
            self.assertTrue(run_data.get("auth_required"))
            self.assertIn("colab whoami", run_data.get("hint", ""))
        finally:
            client.close()

    def test_concurrent_headless_status_not_blocked_by_slow_gpu_run(self) -> None:
        client = _BridgeClient(str(self.fake_upstream), str(self.fake_cli))
        try:
            client.rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

            t0 = time.monotonic()
            client.send({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "colab_gpu_run", "arguments": {"code": "SLOW_GPU", "gpu": "T4"}},
            })
            client.send({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "colab_headless_status", "arguments": {}},
            })
            assert client.proc.stdout is not None
            msg1 = json.loads(client.proc.stdout.readline())
            t1 = time.monotonic() - t0
            msg2 = json.loads(client.proc.stdout.readline())
            t2 = time.monotonic() - t0

            self.assertEqual(msg1["id"], 3, (msg1, msg2))
            self.assertLess(t1, 0.9, f"status blocked for {t1:.2f}s")
            self.assertEqual(msg2["id"], 2)
            self.assertGreaterEqual(t2, 1.0)
        finally:
            client.close()

    def test_upstream_crash_recovers_cleanly_on_next_call(self) -> None:
        client = _BridgeClient(str(self.fake_upstream), str(self.fake_cli))
        try:
            client.rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

            crash_resp = client.rpc(2, "tools/call", {"name": "colab_call_tool", "arguments": {"name": "crash_now"}})
            self.assertTrue(crash_resp["result"]["isError"])

            status = client.rpc(3, "tools/call", {"name": "colab_status", "arguments": {}})
            st_data = json.loads(status["result"]["content"][0]["text"])
            self.assertTrue(st_data["upstream_running"])
            self.assertFalse(st_data["connected"])
        finally:
            client.close()

    def test_missing_upstream_and_cli_degrade_gracefully(self) -> None:
        missing_mcp = str(Path(self.tmpdir.name) / "does-not-exist-colab-mcp")
        missing_cli = str(Path(self.tmpdir.name) / "does-not-exist-colab-cli")
        client = _BridgeClient(missing_mcp, missing_cli)
        try:
            init_resp = client.rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            self.assertIn("result", init_resp)
            tools_resp = client.rpc(2, "tools/list", {})
            names = [t["name"] for t in tools_resp["result"]["tools"]]
            self.assertIn("colab_gpu_run", names)
            self.assertIn("colab_connect", names)

            st_b = client.rpc(3, "tools/call", {"name": "colab_status", "arguments": {}})
            self.assertTrue(st_b["result"]["isError"])
            self.assertIn("setup-colab.sh", json.loads(st_b["result"]["content"][0]["text"])["error"])

            st_h = client.rpc(4, "tools/call", {"name": "colab_headless_status", "arguments": {}})
            self.assertTrue(st_h["result"]["isError"])
            self.assertIn("setup-colab.sh", json.loads(st_h["result"]["content"][0]["text"])["error"])
        finally:
            client.close()

    def test_setup_colab_dry_run_scripts(self) -> None:
        for extra in (["--dry-run"], ["--headless-only", "--dry-run"], ["--uninstall", "--dry-run"]):
            proc = subprocess.run(
                ["bash", str(SETUP_COLAB_SCRIPT), *extra],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
