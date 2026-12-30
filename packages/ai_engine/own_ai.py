"""
AI Video Flow - the editor's own AI account for Smart AI.

Smart AI runs on the AI the editor already has: Claude (Claude Code), ChatGPT (Codex), Google Antigravity, or
their own Claude API key. For the first three the app starts the vendor's own, unmodified command line program,
which is signed in by the editor through the vendor's own sign-in. The app never sees, asks for or stores those
sign-ins. The AI works through the app's Director tools only: a small local bridge (MCP) hands it the tools and the
frames it asks to see. Its own shell and file tools are switched off (the app's own `run_code` runs scripts in a
sandbox instead); in AI Chat, Claude may also search the web.
"""

from __future__ import annotations

import atexit
import base64
import glob
import json
import logging
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("ai_video_flow.own_ai")

DATA_DIR = os.path.join(os.path.expanduser("~"), ".ai-video-flow")
SETTINGS_FILE = os.path.join(DATA_DIR, "own_ai.json")
SERVER = "avf"                       # name of our tool server inside the AI program
AGENT_TIMEOUT = 3 * 3600             # one full edit
CALL_TIMEOUT = 900                   # one structured answer
TOOL_TEXT_LIMIT = 60000

IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "claude": {
        "name": "Claude", "by": "Anthropic", "kind": "cli",
        "needs": "Claude Pro, Max or Team plan",
        "get_url": "https://claude.com/pricing",
        "install": {"mac": "curl -fsSL https://claude.ai/install.sh | bash",
                    "win": "irm https://claude.ai/install.ps1 | iex"},
        "login": ["auth", "login"],
    },
    "chatgpt": {
        "name": "ChatGPT", "by": "OpenAI", "kind": "cli",
        "needs": "ChatGPT account with Codex",
        "get_url": "https://chatgpt.com/codex",
        "install": {"mac": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
                    "win": "irm https://chatgpt.com/codex/install.ps1 | iex"},
        "login": ["login"],
    },
    "antigravity": {
        "name": "Antigravity", "by": "Google", "kind": "cli",
        "needs": "Google account (free limit, more with Google AI plans)",
        "get_url": "https://antigravity.google",
        "install": {"mac": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
                    "win": "irm https://antigravity.google/cli/install.ps1 | iex"},
        "login": ["login"],
    },
    "claude_api": {
        "name": "Claude API key", "by": "Anthropic", "kind": "key",
        "needs": "Your own key, pay per use",
        "get_url": "https://platform.claude.com/settings/keys",
    },
}

CLAUDE_MODELS = [
    {"id": "", "name": "Automatic (recommended)"},
    {"id": "opus", "name": "Claude Opus - best editing"},
    {"id": "sonnet", "name": "Claude Sonnet - faster, uses less of your limit"},
    {"id": "fable", "name": "Claude Fable - most capable, uses the most"},
]
CLAUDE_API_MODELS = [
    {"id": "", "name": "Claude Opus 5.6 (recommended)"},
    {"id": "claude-sonnet-5-6", "name": "Claude Sonnet 5.6 - cheaper"},
    {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5 - cheapest"},
    {"id": "claude-fable-5-2", "name": "Claude Fable 5.2 - most capable"},
]
CLAUDE_API_DEFAULT = "claude-opus-5-6"


class OwnAIError(RuntimeError):
    pass


class OwnAISignedOut(OwnAIError):
    """The AI program is there, but nobody is signed in to it."""


class OwnAIStopped(OwnAIError):
    """The editor pressed Stop."""


class OwnAISessionLost(OwnAIError):
    """The AI program no longer has the earlier part of this chat."""


# ----------------------------------------------------------------------
# Settings (which AI, which model; a Claude API key only if the editor entered one)
# ----------------------------------------------------------------------
_LOCK = threading.Lock()


def _load() -> Dict[str, Any]:
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
    tmp = SETTINGS_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_FILE)


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows: encrypts for this Windows user only."""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, out = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("Windows could not protect the key.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _seal(key: str) -> str:
    if IS_WIN:
        return "dpapi:" + base64.b64encode(_dpapi(key.encode("utf-8"), True)).decode("ascii")
    return "plain:" + key   # the settings file is readable by this user only (0600)


def _unseal(stored: str) -> str:
    kind, _, value = (stored or "").partition(":")
    try:
        if kind == "dpapi":
            return _dpapi(base64.b64decode(value), False).decode("utf-8")
        return value if kind == "plain" else ""
    except Exception:
        return ""


def api_key() -> str:
    return _unseal(_load().get("api_key", ""))


# ----------------------------------------------------------------------
# Finding the vendor's program
# ----------------------------------------------------------------------
def _version_key(path: str) -> List[int]:
    return [int(x) for x in re.findall(r"\d+", path)]


def _candidates(provider: str) -> List[str]:
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    exe = ".exe" if IS_WIN else ""
    ext = [os.path.join(home, d, "extensions") for d in (".vscode", ".cursor", ".vscode-insiders", ".windsurf")]
    newest = lambda pattern: sorted(glob.glob(pattern), key=_version_key, reverse=True)   # noqa: E731
    out: List[str] = []
    if provider == "claude":
        out += [shutil.which("claude") or "", os.path.join(home, ".local", "bin", "claude" + exe)]
        if IS_WIN:
            out += [os.path.join(local, "Microsoft", "WinGet", "Links", "claude.exe")]
            out += newest(os.path.join(roaming, "npm", "node_modules", "@anthropic-ai", "claude-code*", "**", "claude.exe"))
            out += newest(os.path.join(roaming, "Claude", "claude-code", "*", "claude.exe"))
        else:
            out += ["/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
            out += newest(os.path.join(home, "Library", "Application Support", "Claude", "claude-code", "*", "claude.app",
                                       "Contents", "MacOS", "claude"))
        for d in ext:
            out += newest(os.path.join(d, "anthropic.claude-code-*", "resources", "native-binary", "claude" + exe))
    elif provider == "chatgpt":
        out += [shutil.which("codex") or "", os.path.join(home, ".local", "bin", "codex" + exe)]
        if IS_WIN:
            out += [os.path.join(local, "Programs", "OpenAI", "Codex", "bin", "codex.exe"),
                    os.path.join(local, "Microsoft", "WinGet", "Links", "codex.exe")]
            for root in (os.path.join(roaming, "npm", "node_modules", "@openai"),):
                out += sorted(glob.glob(os.path.join(root, "**", "codex.exe"), recursive=True))
        else:
            out += ["/opt/homebrew/bin/codex", "/usr/local/bin/codex",
                    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
                    "/Applications/Codex.app/Contents/Resources/codex",
                    os.path.join(home, "Applications", "ChatGPT.app", "Contents", "Resources", "codex-cli", "bin", "codex")]
        for d in ext:
            out += newest(os.path.join(d, "openai.chatgpt-*", "bin", "*", "codex" + exe))
    elif provider == "antigravity":
        out += [shutil.which("agy") or "", os.path.join(home, ".local", "bin", "agy" + exe),
                os.path.join(home, ".gemini", "bin", "agy" + exe)]
        if IS_WIN:
            out += [os.path.join(local, "agy", "bin", "agy.exe")]
        else:
            out += ["/opt/homebrew/bin/agy", "/usr/local/bin/agy"]
    return out


def find_program(provider: str) -> str:
    for path in _candidates(provider):
        if not path or not os.path.isfile(path):
            continue
        if IS_WIN and not path.lower().endswith(".exe"):
            continue   # .cmd shims re-parse quotes; the real .exe is in the list too
        if os.access(path, os.X_OK):
            return path
    return ""


def _env() -> Dict[str, str]:
    """The editor's own environment, without leftovers of a program that may have started this app."""
    drop = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_SDK", "CLAUDE_EFFORT", "CLAUDE_PID", "_PYI_", "_MEIPASS")
    # A stray API key on the computer would win over the editor's own plan: an old key stops Smart AI, a good one is billed
    keys = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop) and k not in keys}
    env["MCP_TIMEOUT"] = "60000"               # Claude Code: tool server start (ms)
    env["MCP_TOOL_TIMEOUT"] = "3600000"        # ... one tool call, renders take minutes
    env["MAX_MCP_OUTPUT_TOKENS"] = "120000"    # ... contact sheets are bigger than the default limit
    return env


def _run(cmd: List[str], timeout: float = 25.0) -> Tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace",
                           env=_env(), stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except OSError as e:
        return 126, str(e)


# ----------------------------------------------------------------------
# Status
# ----------------------------------------------------------------------
_CHECK: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def check(provider: str, fresh: bool = False) -> Dict[str, Any]:
    """{"installed", "signed_in", "plan"} of one AI on this computer (cached for a minute)."""
    hit = _CHECK.get(provider)
    if hit and not fresh and time.time() - hit[0] < 60:
        return hit[1]
    if provider == "claude_api":
        out = {"installed": True, "signed_in": bool(api_key()), "plan": ""}
    else:
        path = find_program(provider)
        out = {"installed": bool(path), "signed_in": False, "plan": ""}
        if path and provider == "claude":
            code, text = _run([path, "--setting-sources", "", "auth", "status"])   # the plan, not an API key in its settings
            try:
                info = json.loads(text[text.index("{"):text.rindex("}") + 1])
                out["signed_in"] = bool(info.get("loggedIn"))
                out["plan"] = str(info.get("subscriptionType") or "").title()
            except ValueError:
                out["signed_in"] = code == 0
        elif path and provider == "chatgpt":
            out["signed_in"] = _run([path, "login", "status"])[0] == 0
        elif path and provider == "antigravity":
            out["signed_in"] = _run([path, "login", "--status"])[0] == 0
    _CHECK[provider] = (time.time(), out)
    return out


def models(provider: str) -> List[Dict[str, str]]:
    auto = {"id": "", "name": "Automatic (recommended)"}
    if provider == "claude":
        return CLAUDE_MODELS
    if provider == "claude_api":
        return CLAUDE_API_MODELS
    path = find_program(provider)
    if not path:
        return [auto]
    found = []
    if provider == "chatgpt":
        code, text = _run([path, "debug", "models"])
        try:
            data = json.loads(text[text.index("{"):text.rindex("}") + 1])
            found = [{"id": m["slug"], "name": m.get("display_name") or m["slug"]}
                     for m in data.get("models", []) if m.get("visibility") == "list" and m.get("slug")]
        except (ValueError, KeyError, TypeError):
            found = []
    elif provider == "antigravity":
        code, text = _run([path, "models"])
        for line in text.splitlines():
            m = re.match(r"^([a-z0-9][\w.\-]+)\s{1,}(\S.*)$", line)
            if m and "\t" in line:
                found.append({"id": m.group(1), "name": m.group(2).strip()})
    return [auto] + found


def current() -> Dict[str, str]:
    d = _load()
    p = d.get("provider") or ""
    if p not in PROVIDERS:
        return {"provider": "", "model": ""}
    return {"provider": p, "model": (d.get("models") or {}).get(p, "")}


def ready() -> bool:
    """An AI was connected in the app (its connection test passed) and its program or key is still there."""
    p = current()["provider"]
    if not p:
        return False
    return bool(api_key()) if p == "claude_api" else bool(find_program(p))


def kind() -> str:
    p = current()["provider"]
    return PROVIDERS[p]["kind"] if p else ""


def label() -> str:
    p = current()["provider"]
    return PROVIDERS[p]["name"] if p else ""


def status(fresh: bool = False) -> Dict[str, Any]:
    cur = current()
    names = [p for p in PROVIDERS]
    if fresh:   # the three programs answer independently
        threads = [threading.Thread(target=check, args=(p, True), daemon=True) for p in names]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
    items = []
    for p in names:
        meta, st = PROVIDERS[p], check(p)
        items.append({"id": p, "name": meta["name"], "by": meta["by"], "kind": meta["kind"], "needs": meta["needs"],
                      "get_url": meta["get_url"], "connected": p == cur["provider"] and ready(), **st})
    return {"connected": ready(), "provider": cur["provider"] if ready() else "", "name": label() if ready() else "",
            "model": cur["model"], "providers": items}


def set_model(model: str) -> None:
    if model and not re.fullmatch(r"[\w.\-:\[\]]{1,80}", model):
        raise OwnAIError("Unknown model.")
    with _LOCK:
        d = _load()
        if d.get("provider") not in PROVIDERS:
            raise OwnAIError("Connect an AI first.")
        d.setdefault("models", {})[d["provider"]] = model
        _save(d)


def disconnect() -> None:
    """Forgets the choice (and the API key) in this app. The vendor's own sign-in is left alone."""
    with _LOCK:
        d = _load()
        d["provider"] = ""
        d.pop("api_key", None)
        _save(d)
    _CHECK.clear()


# ----------------------------------------------------------------------
# Connect: install + sign in happen in a normal terminal window with the vendor's own commands
# ----------------------------------------------------------------------
def open_setup(provider: str) -> Dict[str, Any]:
    """Opens one terminal window that installs the vendor's program (if missing) and starts its sign-in."""
    meta = PROVIDERS.get(provider)
    if not meta or meta["kind"] != "cli":
        raise OwnAIError("Unknown AI.")
    path = find_program(provider)
    login = " ".join(meta["login"])
    folder = os.path.join(DATA_DIR, "connect")
    os.makedirs(folder, exist_ok=True)
    exe_name = {"claude": "claude", "chatgpt": "codex", "antigravity": "agy"}[provider]
    if IS_WIN:
        q = lambda s: "'" + s.replace("'", "''") + "'"   # noqa: E731
        dirs = {"claude": r"$env:USERPROFILE\.local\bin", "chatgpt": r"$env:LOCALAPPDATA\Programs\OpenAI\Codex\bin",
                "antigravity": r"$env:LOCALAPPDATA\agy\bin"}[provider]
        lines = [f"$Host.UI.RawUI.WindowTitle = 'Connect {meta['name']} to AI Video Flow'",
                 f"Write-Host 'Connecting {meta['name']} to AI Video Flow' -ForegroundColor Cyan"]
        if path:
            lines.append(f"$exe = {q(path)}")
        else:
            lines += [f"Write-Host 'Step 1 of 2: installing the official {meta['name']} program...'",
                      meta["install"]["win"], f'$exe = Join-Path "{dirs}" "{exe_name}.exe"',
                      f"if (-not (Test-Path $exe)) {{ $exe = '{exe_name}' }}"]
        lines += [f"Write-Host 'Sign in in the browser window that opens now.'", f"& $exe {login}",
                  "Write-Host 'Done. Go back to AI Video Flow.' -ForegroundColor Green", "Start-Sleep -Seconds 6"]
        script = os.path.join(folder, f"connect-{provider}.ps1")
        with open(script, "w", encoding="utf-8-sig") as f:
            f.write("\r\n".join(lines) + "\r\n")
        subprocess.Popen(["powershell.exe", "-NoLogo", "-ExecutionPolicy", "Bypass", "-File", script], env=_env(),
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10))
    else:
        import shlex
        lines = ["#!/bin/bash", "clear", f"echo 'Connecting {meta['name']} to AI Video Flow'", "echo"]
        if path:
            lines.append(f"EXE={shlex.quote(path)}")
        else:
            lines += [f"echo 'Step 1 of 2: installing the official {meta['name']} program...'", meta["install"]["mac"],
                      f'EXE="$HOME/.local/bin/{exe_name}"', f'[ -x "$EXE" ] || EXE={exe_name}']
        lines += ["echo 'Sign in in the browser window that opens now.'", f'"$EXE" {login}', "echo",
                  "echo 'Done. Go back to AI Video Flow. You can close this window.'"]
        script = os.path.join(folder, f"connect-{provider}.command")
        with open(script, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(script, 0o700)
        subprocess.Popen(["open", script] if IS_MAC else ["x-terminal-emulator", "-e", script], env=_env())
    _CHECK.pop(provider, None)
    return {"success": True, "installing": not path}


def connect(provider: str, key: str = "") -> Dict[str, Any]:
    """Chooses this AI for Smart AI after one tiny real request, so 'connected' means it truly answers."""
    if provider not in PROVIDERS:
        raise OwnAIError("Unknown AI.")
    model = (_load().get("models") or {}).get(provider, "")
    if provider == "claude_api":
        key = (key or "").strip() or api_key()
        if not key:
            raise OwnAIError("Paste your Claude API key first.")
        test_api_key(key)
    else:
        st = check(provider, fresh=True)
        if not st["installed"] or not st["signed_in"]:
            return {"success": False, "needs_setup": True, **st}
        try:
            ask("Reply with the single word OK.", {"type": "object", "properties": {"reply": {"type": "string"}},
                                                   "required": ["reply"], "additionalProperties": False},
                provider=provider, model=model, timeout=150)
        except OwnAISignedOut:      # the status said signed in (an API key somewhere), the plan itself is not
            return {"success": False, "needs_setup": True, **st}
    with _LOCK:
        d = _load()
        d["provider"] = provider
        if provider == "claude_api":
            d["api_key"] = _seal(key)
        else:
            d.pop("api_key", None)
        _save(d)
    _CHECK.pop(provider, None)
    return {"success": True}


def test_api_key(key: str) -> None:
    import anthropic
    try:
        anthropic.Anthropic(api_key=key, timeout=30.0, max_retries=1).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise OwnAIError("This Claude API key is not valid.")
    except anthropic.PermissionDeniedError:
        raise OwnAIError("This Claude API key has no permission to use the models.")
    except anthropic.APIStatusError as e:
        raise OwnAIError(f"Claude API error ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError:
        raise OwnAIError("No internet connection to the Claude API.")


# ----------------------------------------------------------------------
# Tool bridge: the AI program starts `--avf-tool-bridge` (stdio MCP), which forwards to this process
# ----------------------------------------------------------------------
def bridge_command() -> List[str]:
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        for name in ("ai-video-flow-mcp.exe", "ai-video-flow-mcp"):
            helper = os.path.join(exe_dir, name)
            if os.path.isfile(helper):
                return [helper, "--avf-tool-bridge"]
        return [sys.executable, "--avf-tool-bridge"]
    return [sys.executable, os.path.abspath(__file__), "--avf-tool-bridge"]


def _mcp_content(out: Any) -> List[Dict[str, Any]]:
    """A tool result as MCP content blocks; {"_content": [...]} carries frames the AI asked to see."""
    if isinstance(out, dict) and isinstance(out.get("_content"), list):
        blocks = []
        for b in out["_content"]:
            if b.get("type") == "image":
                src = b.get("source") or {}
                blocks.append({"type": "image", "data": src.get("data", ""), "mimeType": src.get("media_type", "image/jpeg")})
            else:
                blocks.append({"type": "text", "text": str(b.get("text", ""))})
        return blocks
    return [{"type": "text", "text": json.dumps(out, ensure_ascii=False, default=str)[:TOOL_TEXT_LIMIT]}]


class ToolBridge:
    """Local HTTP endpoint (this computer only, one-time secret) that runs the app's tools for one AI session."""

    def __init__(self, tools: List[Dict[str, Any]], execute: Callable[[str, Dict[str, Any]], Any],
                 on_tool: Optional[Callable[[str], None]] = None):
        self.token = secrets.token_urlsafe(32)
        listing = [{"name": t["name"], "description": t.get("description", ""),
                    "inputSchema": t.get("input_schema") or {"type": "object", "properties": {}}} for t in tools]
        names = {t["name"] for t in tools}
        one_at_a_time = threading.Lock()   # the project file is read and written by many tools
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if not secrets.compare_digest(self.headers.get("X-AVF-Bridge") or "", bridge.token):
                    self.send_error(403)
                    return
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/tools":
                    out: Dict[str, Any] = {"tools": listing}
                else:
                    name, args = str(req.get("name") or ""), req.get("arguments") or {}
                    try:
                        if name not in names:
                            raise ValueError(f"Unknown tool: {name}")
                        with one_at_a_time:
                            if on_tool:
                                on_tool(name)
                            out = {"content": _mcp_content(execute(name, dict(args)))}
                    except Exception as e:
                        out = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
                body = json.dumps(out, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def env(self) -> Dict[str, str]:
        return {"AVF_BRIDGE_URL": self.url, "AVF_BRIDGE_TOKEN": self.token}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def run_tool_bridge() -> None:
    """The stdio side: speaks MCP with the AI program, forwards tool calls to the running app."""
    import urllib.request
    url, token = os.environ.get("AVF_BRIDGE_URL", ""), os.environ.get("AVF_BRIDGE_TOKEN", "")
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never send localhost calls to a proxy
    lock = threading.Lock()

    def send(msg: Dict[str, Any]) -> None:
        with lock:
            stdout.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
            stdout.flush()

    def post(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        req = urllib.request.Request(url + path, data=json.dumps(payload).encode("utf-8"),
                                     headers={"X-AVF-Bridge": token, "Content-Type": "application/json"})
        with opener.open(req, timeout=3600) as r:
            return json.loads(r.read().decode("utf-8"))

    def handle(req: Dict[str, Any]) -> None:
        mid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        try:
            if method == "initialize":
                result: Dict[str, Any] = {"protocolVersion": params.get("protocolVersion") or "2024-11-05",
                                          "capabilities": {"tools": {}},
                                          "serverInfo": {"name": "ai-video-flow", "version": "1.0.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = post("/tools", {})
            elif method == "tools/call":
                result = post("/call", {"name": params.get("name"), "arguments": params.get("arguments") or {}})
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}})
                return
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"AI Video Flow is not answering: {e}"}})

    workers = []
    for line in stdin:
        try:
            req = json.loads(line.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(req, dict) or req.get("id") is None:   # notifications need no answer
            continue
        t = threading.Thread(target=handle, args=(req,), daemon=True)
        t.start()
        workers.append(t)
    for t in workers:   # stdin closed: finish what is running
        t.join(5)


# ----------------------------------------------------------------------
# Running the vendor's program
# ----------------------------------------------------------------------
_RUNNING: set = set()


@atexit.register
def stop_all() -> None:
    for p in list(_RUNNING):
        try:
            p.kill()
        except OSError:
            pass


def _toml(value: Any) -> str:
    return json.dumps(value)   # JSON strings / string arrays are valid TOML


AGY_PERMISSIONS = {"permissions": {"allow": [f"mcp({SERVER}/*)"],
                                   "deny": ["command(*)", "write_file(*)", "read_url(*)", "execute_url(*)"]}}


def _friendly(provider: str, message: str) -> str:
    name, low = PROVIDERS[provider]["name"], (message or "").lower()
    if any(w in low for w in ("usage limit", "rate limit", "rate_limit", "quota", "limit reached", "hit your limit", "out of credits",
                              "resource_exhausted", "too many requests")):
        return f"Your {name} limit is used up for now. Try again later, choose a lighter model, or connect another AI. ({message[:200]})"
    if any(w in low for w in ("not logged in", "please run /login", "unauthorized", "401", "sign in", "login required", "authentication")):
        return f"{name} is signed out on this computer. Open Settings → Your AI and connect it again."
    return f"{name}: {message[:400] or 'stopped without an answer'}"


def _kill(proc: "subprocess.Popen") -> None:
    """Ends the program at once. On Windows the helpers it started would live on (and keep our pipe open), so the
    whole tree goes."""
    if os.name == "nt" and proc.poll() is None:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _pump(cmd: List[str], cwd: str, stdin_data: str, on_line: Callable[[Dict[str, Any]], None], timeout: float,
          env: Optional[Dict[str, str]] = None, stop: Optional[threading.Event] = None) -> Tuple[int, str]:
    """Starts the program, feeds stdin, hands every JSON line to on_line. Returns (exit code, stderr tail).
    `stop` ends the program at once (the editor pressed Stop)."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env or _env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _RUNNING.add(proc)
    err: List[bytes] = []
    timed_out = threading.Event()

    def feed():
        try:
            proc.stdin.write(stdin_data.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass

    def drain():
        for line in proc.stderr:
            err.append(line)
            del err[:-60]

    def expire():
        timed_out.set()
        _kill(proc)

    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    def watch():
        while proc.poll() is None:
            if stop.wait(0.3):
                _kill(proc)
                return

    threads = [threading.Thread(target=f, daemon=True) for f in ((feed, drain, watch) if stop is not None else (feed, drain))]
    [t.start() for t in threads]
    try:
        for raw in proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                on_line(msg)
        code = proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            _kill(proc)
        _RUNNING.discard(proc)
    threads[1].join(2)
    if stop is not None and stop.is_set():
        raise OwnAIStopped("Stopped.")
    if timed_out.is_set():
        raise OwnAIError("The AI took too long and was stopped.")
    return code, b"".join(err).decode("utf-8", "replace")[-1500:]


class _Reader:
    """Turns the three programs' event streams into: progress notes, the final text, the JSON answer, an error."""

    def __init__(self, provider: str, on_text: Optional[Callable[[str], None]] = None,
                 on_tool: Optional[Callable[[str], None]] = None):
        self.provider, self.on_text, self.on_tool = provider, on_text, on_tool
        self.text, self.pending, self.error, self.data, self.done = "", "", "", None, False
        self.said, self.session = "", ""

    def _say(self, text: str) -> None:
        """A message is progress until the next one arrives (or a tool is used); the last one is the answer."""
        if self.pending and self.on_text and self.pending != self.said:
            self.on_text(self.pending[:1500])
        self.said = ""
        self.pending = text.strip()

    def _working(self) -> None:
        """A tool is used after the last message, so that message was progress: show it now, not minutes later."""
        if self.pending and self.on_text and self.pending != self.said:
            self.on_text(self.pending[:1500])
            self.said = self.pending

    def __call__(self, m: Dict[str, Any]) -> None:
        getattr(self, f"_{self.provider}")(m)

    def _claude(self, m: Dict[str, Any]) -> None:
        self.session = str(m.get("session_id") or self.session)
        if m.get("type") == "assistant" and not m.get("parent_tool_use_id"):
            for b in (m.get("message") or {}).get("content") or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    self._say(b["text"])
                elif b.get("type") == "tool_use":
                    self._working()
                    if self.on_tool and not str(b.get("name", "")).startswith("mcp__"):   # ours are reported by the bridge
                        self.on_tool(str(b.get("name")))
        elif m.get("type") == "result":
            self.done = True
            if m.get("is_error") or str(m.get("subtype", "")).startswith("error"):
                self.error = str(m.get("result") or m.get("error") or "; ".join(map(str, m.get("errors") or [])) or m.get("subtype") or "error")
            else:
                self.text = str(m.get("result") or self.pending)
                self.data = m.get("structured_output")

    def _chatgpt(self, m: Dict[str, Any]) -> None:
        t, item = m.get("type"), m.get("item") or {}
        if t == "item.completed" and item.get("type") == "agent_message" and str(item.get("text", "")).strip():
            self._say(item["text"])
        elif t == "item.started" and item.get("type") == "mcp_tool_call":
            self._working()
        elif t == "turn.completed":
            self.done, self.text = True, self.pending
            self.error = ""
        elif t == "turn.failed":
            self.error = str((m.get("error") or {}).get("message") or "error")
        elif t == "error":   # may be a retry notice; turn.completed clears it
            self.error = str(m.get("message") or "error")

    def _antigravity(self, m: Dict[str, Any]) -> None:
        if m.get("event") == "step_update":
            s = m.get("step_update") or {}
            if s.get("step_type") == "agent_response":
                self._buf = getattr(self, "_buf", "") + str(s.get("text_delta") or "")
                if s.get("state") == "DONE":
                    if self._buf.strip():
                        self._say(self._buf)
                    self._buf = ""
        elif m.get("event") == "result":
            r = m.get("result") or {}
            self.done = True
            if r.get("status") != "SUCCESS":
                self.error = str(r.get("error") or r.get("status") or "error")
            else:
                self.text, self.data = str(r.get("response") or self.pending), r.get("structured_output")


def _workspace() -> str:
    """A private, empty folder per run: no project files or instructions of other work reach the AI."""
    base = os.path.join(DATA_DIR, "ai-sessions")
    os.makedirs(base, exist_ok=True)
    return tempfile.mkdtemp(prefix="run-", dir=base)


def _need_program(provider: str) -> str:
    path = find_program(provider)
    if not path:
        raise OwnAIError(f"{PROVIDERS[provider]['name']} is not installed on this computer any more. Connect it again in Settings → Your AI.")
    return path


def _finish(provider: str, reader: _Reader, code: int, err: str) -> None:
    if reader.error or not reader.done:
        text = _friendly(provider, reader.error or err.strip() or f"stopped (exit {code})")
        raise (OwnAISignedOut if "is signed out" in text else OwnAIError)(text)


def run_agent(system: str, prompt: str, tools: List[Dict[str, Any]], execute: Callable[[str, Dict[str, Any]], Any],
              on_event: Optional[Callable[[str, str], None]] = None, provider: str = "", model: Optional[str] = None,
              effort: str = "high", timeout: float = AGENT_TIMEOUT, stop: Optional[threading.Event] = None,
              web: bool = False, session: Optional[Dict[str, str]] = None) -> str:
    """One complete piece of work: the AI looks, listens, decides and edits with the app's tools until it is done.
    `session` ({} for a new chat) lets Claude carry on where the last message ended, with everything it has already
    seen and heard; it is kept up to date here. `web` allows Claude's own web search."""
    cur = current()
    provider = provider or cur["provider"]
    model = cur["model"] if model is None else model
    path = _need_program(provider)
    note = (f"\n\nYour tools come from the MCP server '{SERVER}' (names may be shown with a prefix such as mcp__{SERVER}__). "
            "They are the only way to reach the footage, the timeline and this computer. Work until the job is complete.")
    bridge = ToolBridge(tools, execute, on_tool=(lambda n: on_event("tool", n)) if on_event else None)
    reader = _Reader(provider, on_text=(lambda t: on_event("text", t)) if on_event else None,
                     on_tool=(lambda n: on_event("tool", n)) if on_event else None)
    keep = session is not None and provider == "claude"
    resume = session.get("id", "") if keep else ""
    if keep and not os.path.isdir(session.get("dir", "")):
        session["dir"], session["id"], resume = _workspace(), "", ""
    cwd = session["dir"] if keep else _workspace()
    cmd_bridge = bridge_command()
    try:
        servers = {"mcpServers": {SERVER: {"command": cmd_bridge[0], "args": cmd_bridge[1:], "env": bridge.env()}}}
        if provider == "claude":
            cfg, sysfile = os.path.join(cwd, "tools.json"), os.path.join(cwd, "system.txt")
            _write(cfg, json.dumps(servers))
            _write(sysfile, system + note)
            cmd = [path, "-p", "--output-format", "stream-json", "--verbose", "--mcp-config", cfg, "--strict-mcp-config",
                   "--tools", "WebSearch" if web else "", "--allowedTools", f"mcp__{SERVER}__*" + (",WebSearch" if web else ""),
                   "--permission-mode", "dontAsk", "--setting-sources", "", "--system-prompt-file", sysfile, "--effort", effort]
            cmd += (["--resume", resume] if resume else []) if keep else ["--no-session-persistence"]
            cmd += ["--model", model] if model else []
            stdin = prompt
        elif provider == "chatgpt":
            c = f"mcp_servers.{SERVER}"
            cmd = [path, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "-s", "read-only",
                   "-c", 'approval_policy="never"', "-c", f"{c}.command={_toml(cmd_bridge[0])}", "-c", f"{c}.args={_toml(cmd_bridge[1:])}",
                   "-c", f'{c}.env_vars=["AVF_BRIDGE_URL","AVF_BRIDGE_TOKEN"]', "-c", f'{c}.default_tools_approval_mode="approve"',
                   "-c", f"{c}.startup_timeout_sec=60", "-c", f"{c}.tool_timeout_sec=3600", "--effort", effort,
                   *_CODEX_OFF, *(["-m", model] if model else []), "-"]
            stdin = f"{system}{note}\n\n=== YOUR TASK ===\n{prompt}"
        else:
            os.makedirs(os.path.join(cwd, ".agents"), exist_ok=True)
            _write(os.path.join(cwd, ".agents", "mcp_config.json"), json.dumps(servers))
            cmd = [path, "-p", "", "--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands",
                   "--settings", _agy_settings(cwd), *(["--model", model] if model else ["--effort", effort])]
            stdin = json.dumps({"event": "user", "message": {"content": f"{system}{note}\n\n=== YOUR TASK ===\n{prompt}"}}) + "\n"
        env = _env()
        env.update(bridge.env())
        try:
            code, err = _pump(cmd, cwd, stdin, reader, timeout, env, stop)
        finally:
            if keep and reader.session:
                session["id"] = reader.session
        if resume and "no conversation found" in f"{reader.error} {err}".lower():
            session["id"] = ""
            raise OwnAISessionLost("The earlier chat is gone.")
        _finish(provider, reader, code, err)
        return reader.text.strip()
    finally:
        bridge.close()
        if not keep:
            shutil.rmtree(cwd, ignore_errors=True)


def end_session(session: Dict[str, str]) -> None:
    """A chat is over: its private folder goes away."""
    folder = session.get("dir", "")
    if folder and os.path.dirname(folder) == os.path.join(DATA_DIR, "ai-sessions"):
        shutil.rmtree(folder, ignore_errors=True)
    session.clear()


_CODEX_OFF = [x for f in ("shell_tool", "apps", "plugins", "browser_use", "computer_use") for x in ("--disable", f)]


def _write(path: str, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def _agy_settings(cwd: str) -> str:
    path = os.path.join(cwd, "settings.json")
    _write(path, json.dumps(AGY_PERMISSIONS))
    return path


def ask(content: Any, schema: Dict[str, Any], provider: str = "", model: Optional[str] = None, effort: str = "medium",
        timeout: float = CALL_TIMEOUT) -> Dict[str, Any]:
    """One question with optional images (Anthropic-style blocks), answered as JSON that follows `schema`."""
    cur = current()
    provider = provider or cur["provider"]
    model = cur["model"] if model is None else model
    path = _need_program(provider)
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    reader = _Reader(provider)
    cwd = _workspace()
    try:
        if provider == "claude":
            cmd = [path, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
                   "--tools", "", "--permission-mode", "dontAsk", "--setting-sources", "", "--no-session-persistence",
                   "--json-schema", json.dumps(schema, separators=(",", ":")), "--effort", effort]
            cmd += ["--model", model] if model else []
            stdin = json.dumps({"type": "user", "message": {"role": "user", "content": blocks}}) + "\n"
        else:
            text, images = [], []
            for b in blocks:   # these two take pictures as files; the text keeps their order
                if b.get("type") == "image":
                    img = os.path.join(cwd, f"image_{len(images) + 1}.jpg")
                    with open(img, "wb") as f:
                        f.write(base64.b64decode((b.get("source") or {}).get("data", "")))
                    images.append(img)
                    text.append(f"[image {len(images)}: {os.path.basename(img)}]")
                else:
                    text.append(str(b.get("text", "")))
            schema_file = os.path.join(cwd, "schema.json")
            _write(schema_file, json.dumps(schema))
            body = "\n".join(text)
            if provider == "chatgpt":
                cmd = [path, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "-s", "read-only",
                       "-c", 'approval_policy="never"', "--effort", effort, *_CODEX_OFF]
                for img in images:
                    cmd += ["-i", img]
                cmd += ["--output-schema", schema_file, *(["-m", model] if model else []), "-"]
                stdin = body
            else:
                if images:
                    body = "The pictures named below are files in the current folder: open and look at every one of them first.\n\n" + body
                cmd = [path, "-p", "", "--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands",
                       "--json-schema", schema_file, "--settings", _agy_settings(cwd),
                       *(["--model", model] if model else ["--effort", effort])]
                stdin = json.dumps({"event": "user", "message": {"content": body}}) + "\n"
        code, err = _pump(cmd, cwd, stdin, reader, timeout)
        _finish(provider, reader, code, err)
        data = reader.data
        if data is None:
            raw = reader.text.strip()
            m = re.search(r"\{.*\}", raw, re.S)
            data = json.loads(m.group(0) if m else raw)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        return data
    except ValueError:
        raise OwnAIError(f"{PROVIDERS[provider]['name']} returned an unreadable answer.")
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


if __name__ == "__main__":
    if "--avf-tool-bridge" in sys.argv:
        run_tool_bridge()
