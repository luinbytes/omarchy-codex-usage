#!/usr/bin/env python3
"""Codex and Claude usage for the Omarchy Shell widget."""

import fcntl
import hashlib
import json
import math
import os
import queue
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

APP_NAME = "codex-quickshell-usage"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_STALE_SECONDS = 3600
CLAUDE_RENEW_SECONDS = 900
CLAUDE_LOGIN_REASON = "Claude login expired; open Claude Code to refresh"
CLAUDE_SIGNIN_REASON = "Claude is not signed in; open Claude Code to sign in"
CLAUDE_RETRY_REASON = "Claude usage unavailable; right-click to retry"
NO_WEEKLY_REASON = "No weekly limit reported for this account"
# Only these statuses reach the log; nothing server-supplied is ever printed.
LOGGED_HTTP_STATUSES = (301, 302, 303, 307, 308, 400, 401, 403, 404, 408, 429, 500, 502, 503, 504)
# Exception names outside this set are logged as "Error". Panel.qml keeps the same lists.
LOGGED_ERROR_TYPES = (
    "AttributeError", "BrokenPipeError", "ClaudeAuthError", "ClaudeExpiredError", "ClaudeHTTPError",
    "ConnectionError", "EOFError", "Error", "FileNotFoundError", "JSONDecodeError",
    "KeyError", "OSError", "PermissionError", "RuntimeError", "TimeoutError",
    "TypeError", "UnicodeDecodeError", "ValueError",
)


def env_int(name, default, minimum=0, maximum=10_000):
    try:
        return max(minimum, min(maximum, int(os.environ.get(name, default))))
    except ValueError:
        return default


def number(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def rounded(value):
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def percent(value):
    value = number(value)
    return None if value is None else max(0, min(100, rounded(value)))


def window_label(window):
    seconds = number(window.get("limit_window_seconds"), 0)
    if seconds <= 6 * 60 * 60:
        return "5h"
    if seconds <= 8 * 24 * 60 * 60:
        return "weekly"
    return f"{round(seconds / 86400)}d"


def duration_text(seconds):
    seconds = max(0, int(seconds))
    if seconds == 0:
        return "now"
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def pace(window, used, now):
    duration = number(window.get("limit_window_seconds"), 0)
    if duration <= 0:
        return None

    used = max(0.0, min(100.0, number(used, 0)))
    reset = number(window.get("reset_at"))
    elapsed = (
        used / 100 if reset is None else (duration - max(0, reset - now)) / duration
    )
    elapsed = max(0.001, min(0.999, elapsed))
    remaining = 100 - used
    margin = remaining - 100 * (1 - elapsed)

    if margin > 4:
        state, status, glyph = "ahead", "under pace", "▲"
    elif margin < -4:
        state, status, glyph = "behind", "over pace", "▼"
    else:
        state, status, glyph = "onpace", "on pace", "●"
    if remaining <= 0.5:
        status, glyph = "spent", "■"
    elif remaining >= 99.5:
        status, glyph = "full", "◆"

    slope = (remaining - 100) / elapsed
    show_projection = slope < -0.01
    projection_elapsed = 1.0
    projected_remaining = remaining
    runs_out = False
    if show_projection:
        runout = elapsed + remaining / -slope
        if runout <= 1:
            projection_elapsed, projected_remaining, runs_out = runout, 0.0, True
        else:
            projected_remaining = max(0.0, remaining + slope * (1 - elapsed))

    effective_reset = (
        reset if reset is not None and reset > now else now + (1 - elapsed) * duration
    )
    return {
        "used": used,
        "status": status,
        "glyph": glyph,
        "pace_state": state,
        "margin": margin,
        "elapsed": elapsed,
        "projection_elapsed": projection_elapsed,
        "projected": 100 - projected_remaining,
        "show_projection": show_projection,
        "runs_out": runs_out,
        "effective_reset": effective_reset,
    }


def request_rate_limits(timeout=None):
    timeout = timeout or env_int("CODEX_QUICKSHELL_TIMEOUT", 12, 1, 60)
    codex = os.environ.get("CODEX_BIN") or shutil.which("codex")
    if not codex:
        bundled = Path("/usr/lib/chatgpt/resources/codex")
        if bundled.is_file() and os.access(bundled, os.X_OK):
            codex = str(bundled)
        else:
            raise RuntimeError("Codex executable not found; set CODEX_BIN")
    process = subprocess.Popen(
        [codex, "app-server", "--stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    messages = queue.Queue()

    def read():
        # Hand every failure to the waiting caller; a thread traceback would reach stderr.
        try:
            for line in process.stdout:
                messages.put(json.loads(line))
        except Exception as error:
            messages.put(error)
        messages.put(EOFError("Codex app-server closed its output"))

    threading.Thread(target=read, daemon=True).start()

    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def receive(request_id):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Codex app-server did not respond")
            try:
                message = messages.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError("Codex app-server did not respond") from None
            if isinstance(message, BaseException):
                raise message
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            if "error" in message or not isinstance(message.get("result"), dict):
                raise RuntimeError("Codex app-server error")
            return message["result"]

    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": APP_NAME, "version": "1"}},
            }
        )
        receive(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        return receive(2)
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        try:
            process.stdin.close()  # flushing to an exited child raises BrokenPipeError
        except (OSError, ValueError):
            pass


class ClaudeAuthError(RuntimeError):
    """Claude credentials are missing or expired. The message is a fixed,
    user-facing reason; it never contains credential data."""


class ClaudeExpiredError(ClaudeAuthError):
    """The saved login has expired. Claude Code may be able to renew it."""


def claude_credentials(now=None):
    """Read Claude Code's OAuth token without ever writing the credentials
    file; Claude Code owns token renewal. Returns the token and a hash that
    identifies the account for the usage cache."""
    now = time.time() if now is None else now
    path = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / ".credentials.json"
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError):
        raise ClaudeAuthError(CLAUDE_SIGNIN_REASON) from None
    oauth = document.get("claudeAiOauth") if isinstance(document, dict) else None
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise ClaudeAuthError(CLAUDE_SIGNIN_REASON)
    expires = epoch_seconds(oauth.get("expiresAt"))
    if expires is not None and expires <= now:
        raise ClaudeExpiredError(CLAUDE_LOGIN_REASON)
    account = oauth.get("accountUuid")
    identity = f"{account}:{oauth.get('organizationUuid')}" if isinstance(account, str) and account else token
    return token.strip(), hashlib.sha256(f"{APP_NAME}:{identity}".encode()).hexdigest()


def run_claude_renewal():
    """Have Claude Code renew its own saved login. `/usage` is answered without
    a model request, so this spends no quota; `claude auth status` does not
    renew. The flags keep the user's hooks, MCP servers and history out of it."""
    claude = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    try:
        subprocess.run(
            [claude, "-p", "/usage", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        log_failure("claude renewal", error)


def renewed_claude_credentials():
    """claude_credentials() after a renewal. The lock makes a second bar wait
    for the first one's renewal; its mtime spaces out attempts that fail."""
    path = claude_cache_path().with_name("renew.lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return claude_credentials()
        except ClaudeExpiredError:
            stat = os.fstat(lock.fileno())
            if stat.st_size and time.time() - stat.st_mtime < CLAUDE_RENEW_SECONDS:
                raise
        lock.truncate(0)
        lock.write("attempted\n")
        lock.flush()
        run_claude_renewal()
        return claude_credentials()


class ClaudeHTTPError(RuntimeError):
    def __init__(self, code, retry_after=None):
        reason = {401: "token rejected", 403: "forbidden", 429: "rate limited"}.get(
            code, "error"
        )
        super().__init__(f"Claude usage HTTP {code} ({reason})")
        self.code = code
        self.retry_after = retry_after


class RejectRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect with the Authorization header attached."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect rejected", headers, fp)


CLAUDE_OPENER = urllib.request.build_opener(RejectRedirect)


def request_claude_usage(token, timeout=None):
    timeout = timeout or env_int("CLAUDE_USAGE_TIMEOUT", 12, 1, 60)
    request = urllib.request.Request(
        CLAUDE_USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
            "User-Agent": APP_NAME,
        },
    )
    try:
        with CLAUDE_OPENER.open(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        retry_after = number(error.headers.get("Retry-After") if error.headers else None)
        raise ClaudeHTTPError(error.code, retry_after) from None
    except urllib.error.URLError as error:
        raise RuntimeError("Claude usage did not respond") from error
    if not isinstance(payload, dict):
        raise RuntimeError("Claude usage response was not an object")
    return payload


def claude_cache_path():
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache / "lu.codex-usage" / "claude.json"


def read_claude_cache():
    try:
        cache = json.loads(claude_cache_path().read_text())
    except (OSError, ValueError):
        return {}
    return cache if isinstance(cache, dict) else {}


def write_claude_cache(cache):
    path = claude_cache_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".claude.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(cache, handle)
            os.replace(temporary, path)
        except OSError:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as error:
        log_failure("claude cache write", error)


def clear_claude_cache():
    try:
        claude_cache_path().unlink(missing_ok=True)
    except OSError as error:
        log_failure("claude cache clear", error)


def cached_claude_usage(now=None):
    """The usage endpoint rate-limits hard (Retry-After of minutes), so every
    hover cannot hit it. Serve the last good payload for CLAUDE_USAGE_INTERVAL
    seconds, honour Retry-After on 429, and fall back to a cached payload up to
    an hour old while the endpoint is refusing requests or unreachable. The
    cache belongs to one account and is dropped when credentials are missing,
    rejected, or expired and not renewable."""
    now = time.time() if now is None else now
    interval = env_int("CLAUDE_USAGE_INTERVAL", 300, 30, 3600)
    try:
        try:
            token, account = claude_credentials(now)
        except ClaudeExpiredError:
            token, account = renewed_claude_credentials()
    except ClaudeAuthError:
        clear_claude_cache()
        raise
    cache = read_claude_cache()
    if cache.get("account") != account:
        if cache:
            clear_claude_cache()  # never leave another account's usage on disk
        cache = {"account": account}
    payload = cache.get("payload") if isinstance(cache.get("payload"), dict) else None
    fetched = number(cache.get("fetched_at"), 0)
    stale_ok = payload is not None and now - fetched < CLAUDE_STALE_SECONDS
    if payload is not None and now - fetched < interval:
        return payload
    if now < number(cache.get("blocked_until"), 0):
        if stale_ok:
            return payload
        raise RuntimeError("Claude usage rate limited; waiting for Retry-After")
    try:
        fresh = request_claude_usage(token)
    except Exception as error:
        code = getattr(error, "code", None)
        if code in (401, 403):
            clear_claude_cache()
            raise
        if code == 429:
            delay = error.retry_after if error.retry_after else interval
            cache["blocked_until"] = now + max(30, min(3600, delay))
            write_claude_cache(cache)
        if stale_ok:
            log_failure("claude refresh", error, "; using cached usage")
            return payload
        raise
    write_claude_cache(
        {
            "account": account,
            "fetched_at": now,
            "payload": {key: fresh.get(key) for key in ("seven_day",)},
        }
    )
    return fresh


def iso_epoch(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def windows_from_claude(payload):
    windows = []
    # Claude plan has no 5-hour limit; only the weekly window applies.
    for key, seconds in (("seven_day", 604800),):
        source = payload.get(key) if isinstance(payload, dict) else None
        if not isinstance(source, dict):
            continue
        used = percent(source.get("utilization"))
        if used is None:
            continue
        window = {"used_percent": used, "limit_window_seconds": seconds}
        reset = iso_epoch(source.get("resets_at"))
        if reset is not None:
            window["reset_at"] = reset
        windows.append(window)
    return windows


def epoch_seconds(value):
    value = number(value)
    if value is None:
        return None
    return value / 1000 if value > 1e12 else value


def normalize_windows(result):
    by_id = result.get("rateLimitsByLimitId") or {}
    snapshot = by_id.get("codex") if isinstance(by_id, dict) else None
    if not isinstance(snapshot, dict) or not any(snapshot.get(key) for key in ("primary", "secondary")):
        snapshot = result.get("rateLimits")
    if not isinstance(snapshot, dict):
        return []

    windows = []
    for key in ("primary", "secondary"):
        source = snapshot.get(key)
        if not isinstance(source, dict):
            continue
        minutes = number(source.get("windowDurationMins"), 0)
        used = percent(source.get("usedPercent"))
        if used is None or minutes <= 0:
            continue
        window = {"used_percent": used, "limit_window_seconds": minutes * 60}
        if number(source.get("resetsAt")) is not None:
            window["reset_at"] = number(source["resetsAt"])
        windows.append(window)
    return windows


def fetch_windows():
    return normalize_windows(request_rate_limits())


def select_windows(windows):
    valid = [
        window
        for window in windows
        if percent(window.get("used_percent")) is not None
        and number(window.get("limit_window_seconds"), 0) > 0
    ]
    if not valid:
        return None, None
    session = next((window for window in valid if window_label(window) == "5h"), None)
    # The card is labelled weekly/7D; any other window is not shown in its place.
    weekly = next(
        (window for window in valid if window_label(window) == "weekly"), None
    )
    return session, weekly


def session_reset_text(reset, now):
    reset = number(reset)
    if reset is None:
        return None
    clock = datetime.fromtimestamp(reset, UTC).astimezone().strftime("%H:%M")
    return f"{duration_text(reset - now)}  ·  {clock}"


def derive_state(windows, now=None):
    now = time.time() if now is None else now
    session, weekly = select_windows(windows)
    if weekly is None:
        return None
    pacing = pace(weekly, number(weekly.get("used_percent"), 0), now)
    if pacing is None:
        return None
    reset = pacing["effective_reset"]
    seconds = max(0, int(reset - now))
    days, remainder = divmod(seconds, 86400)
    relative = f"{days}d {remainder // 3600}h" if days else duration_text(seconds)
    return {
        **pacing,
        "session_used": None
        if session is None
        else percent(session.get("used_percent")),
        "weekly_reset_at": number(weekly.get("reset_at")),
        "session_reset_at": None if session is None else number(session.get("reset_at")),
        "session_reset": None if session is None else session_reset_text(session.get("reset_at"), now),
        "reset": f"{relative}  ·  {datetime.fromtimestamp(reset, UTC).astimezone().strftime('%a %H:%M')}",
    }


def quickshell_output(windows, now=None):
    state = derive_state(windows, now)
    if state is None:
        return {"available": False, "remaining": None}
    return {
        "available": True,
        "remaining": 100 - percent(state["used"]),
        "session_used": state["session_used"],
        "weekly_reset_at": state["weekly_reset_at"],
        "session_reset_at": state["session_reset_at"],
        "session_reset": state["session_reset"],
        "used": state["used"],
        "status": state["status"],
        "glyph": state["glyph"],
        "pace_state": state["pace_state"],
        "margin": abs(rounded(state["margin"])),
        "elapsed": state["elapsed"],
        "projection_elapsed": state["projection_elapsed"],
        "projected": state["projected"],
        "show_projection": state["show_projection"],
        "reset": state["reset"],
        "segments": burn_segments(state["used"], state["elapsed"]),
    }


def burn_segments(used, elapsed, periods=7):
    burn_rate = used / elapsed if elapsed > 0.001 else 0
    ideal = 100 / periods
    segments = []
    for index in range(periods):
        start, end = index / periods, (index + 1) / periods
        if end <= elapsed:
            width, alpha, consumed = 1.0, 0.17, burn_rate * (end - start)
        elif start < elapsed:
            width = (elapsed - start) / (end - start)
            alpha, consumed = 0.13, burn_rate * (elapsed - start)
        else:
            segments.append((1.0, 1.0, None))
            continue
        segments.append((width, consumed / ideal, alpha))
    return segments


def self_test():
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as directory, patch.dict(
        os.environ,
        {
            "XDG_CACHE_HOME": directory,
            "CLAUDE_CONFIG_DIR": str(Path(directory) / "claude"),
            "CLAUDE_BIN": str(Path(directory) / "no-claude"),  # never run the real one
        },
    ):
        os.mkdir(os.environ["CLAUDE_CONFIG_DIR"])
        run_self_test()


def run_self_test():
    payload = {
        "rateLimits": {"primary": None, "secondary": None},
        "rateLimitsByLimitId": {
            "codex": {
                "primary": {
                    "usedPercent": 20,
                    "windowDurationMins": 300,
                    "resetsAt": 13167,
                },
                "secondary": {
                    "usedPercent": 15,
                    "windowDurationMins": 10080,
                    "resetsAt": 441531,
                },
            }
        },
    }
    windows = normalize_windows(payload)
    assert len(windows) == 2 and windows[0]["limit_window_seconds"] == 18000
    state = derive_state(windows, now=27)
    assert state["status"] == "under pace" and abs(rounded(state["margin"])) == 12
    assert state["session_used"] == 20 and round(state["projected"]) == 56
    quickshell = quickshell_output(windows, now=27)
    assert quickshell["remaining"] == 85 and len(quickshell["segments"]) == 7
    assert normalize_windows({"rateLimits": {"primary": None, "secondary": None}}) == []
    runout = pace({"limit_window_seconds": 100, "reset_at": 100}, 70, 50)
    assert runout["runs_out"] and abs(runout["projection_elapsed"] - 5 / 7) < 1e-9
    segments = burn_segments(50, 0.5)
    assert len(segments) == 7 and segments[0][2] == 0.17 and segments[3][2] == 0.13
    assert segments[4][2] is None
    assert rounded(0.5) == 1 and rounded(-0.5) == -1
    from contextlib import redirect_stderr
    from io import BytesIO, StringIO
    from unittest.mock import patch

    claude_payload = {
        "five_hour": {"utilization": 20.0, "resets_at": "1970-01-01T03:39:27+00:00"},
        "seven_day": {"utilization": 15.0, "resets_at": "1970-01-06T02:38:51Z"},
        "seven_day_opus": None,
    }
    claude_windows = windows_from_claude(claude_payload)
    assert [w["limit_window_seconds"] for w in claude_windows] == [604800]
    assert claude_windows[0]["reset_at"] == 441531
    claude_state = quickshell_output(claude_windows, now=27)
    assert claude_state["remaining"] == 85 and claude_state["session_used"] is None
    assert claude_state["status"] == "under pace" and claude_state["margin"] == 12
    assert claude_state["session_reset"] is None
    session_windows = [{"used_percent": 20, "limit_window_seconds": 18000, "reset_at": 13167}] + claude_windows
    clock = datetime.fromtimestamp(13167, UTC).astimezone().strftime("%H:%M")
    assert quickshell_output(session_windows, now=27)["session_reset"] == f"3h 39m  ·  {clock}"
    assert quickshell_output(session_windows, now=13167)["session_reset"].startswith("now")
    assert windows_from_claude({}) == [] and windows_from_claude(None) == []
    assert windows_from_claude({"five_hour": None, "seven_day": {"utilization": None}}) == []
    assert not quickshell_output(windows_from_claude({"error": "x"}))["available"]
    assert iso_epoch("garbage") is None and iso_epoch(None) is None
    credentials = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".credentials.json"

    def write_credentials(document):
        credentials.write_text(document if isinstance(document, str) else json.dumps(document))

    def claude_dir_state():
        return {path.name: path.stat().st_mtime_ns for path in credentials.parent.iterdir()}

    write_credentials({"claudeAiOauth": {"accessToken": "t", "expiresAt": 2_000_000_000_000}})
    token, account = claude_credentials(now=1_999_999_000)
    assert token == "t" and len(account) == 64
    for now in (2_000_000_000, 3_000_000_000):
        try:
            claude_credentials(now=now)
            raise AssertionError("expired token accepted")
        except ClaudeAuthError as error:
            assert str(error) == CLAUDE_LOGIN_REASON
    for document in ("{}", "[]", "null", "not json", {"claudeAiOauth": []}, {"claudeAiOauth": {"accessToken": 5}}):
        write_credentials(document)
        try:
            claude_credentials()
            raise AssertionError("missing token accepted")
        except ClaudeAuthError as error:
            assert str(error) == CLAUDE_SIGNIN_REASON
        with redirect_stderr(StringIO()), patch(__name__ + ".request_rate_limits", return_value=payload):
            output = fetch_usage()
        assert output["remaining"] == 85
        assert output["claude"] == {"available": False, "remaining": None, "reason": CLAUDE_SIGNIN_REASON}
    oauth = {"accessToken": "a", "accountUuid": "u", "organizationUuid": "o"}
    write_credentials({"claudeAiOauth": oauth})
    first = claude_credentials()[1]
    write_credentials({"claudeAiOauth": {**oauth, "accessToken": "b"}})
    assert claude_credentials()[1] == first
    write_credentials({"claudeAiOauth": {**oauth, "accountUuid": "v"}})
    assert claude_credentials()[1] != first

    # The helper must never write to the Claude config directory or renew tokens.
    write_credentials({"claudeAiOauth": {"accessToken": "t", "refreshToken": "r", "expiresAt": 1000}})
    before = claude_dir_state()
    with redirect_stderr(StringIO()), patch.object(
        CLAUDE_OPENER, "open", side_effect=AssertionError("network used for expired token")
    ):
        assert fetch_provider("claude")["reason"] == CLAUDE_LOGIN_REASON
    assert claude_dir_state() == before
    write_credentials({"claudeAiOauth": {"accessToken": "t", "refreshToken": "r"}})
    before = claude_dir_state()
    with patch.object(CLAUDE_OPENER, "open", return_value=BytesIO(json.dumps(claude_payload).encode())):
        assert fetch_provider("claude")["remaining"] is not None
    assert claude_dir_state() == before and set(before) == {".credentials.json"}
    clear_claude_cache()

    import http.server

    hits = []

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with patch(__name__ + ".CLAUDE_USAGE_URL", f"http://127.0.0.1:{server.server_port}/usage"):
            try:
                request_claude_usage("secret-token")
                raise AssertionError("redirect followed")
            except ClaudeHTTPError as error:
                assert error.code == 302
    finally:
        server.shutdown()
        server.server_close()
    assert hits == ["/usage"]

    for code, reason in ((401, CLAUDE_LOGIN_REASON), (403, CLAUDE_LOGIN_REASON), (429, CLAUDE_RETRY_REASON)):
        error = urllib.error.HTTPError(CLAUDE_USAGE_URL, code, "secret-message", {}, None)
        with patch.object(CLAUDE_OPENER, "open", side_effect=error):
            try:
                request_claude_usage("secret-token")
                raise AssertionError("http error swallowed")
            except ClaudeHTTPError as failure:
                assert failure.code == code and "secret-token" not in str(failure)
        stderr = StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"XDG_CACHE_HOME": directory}
        ), redirect_stderr(stderr), patch(
            __name__ + ".claude_credentials", return_value=("secret-token", "account")
        ), patch.object(CLAUDE_OPENER, "open", side_effect=error):
            assert fetch_provider("claude") == {"available": False, "remaining": None, "reason": reason}
            assert "secret-token" not in claude_cache_path().read_text() if claude_cache_path().exists() else True
        assert stderr.getvalue() == f"{APP_NAME}: claude refresh failed: ClaudeHTTPError HTTP {code}\n"
    stderr = StringIO()
    with redirect_stderr(stderr), patch(
        __name__ + ".request_rate_limits", side_effect=RuntimeError("server said secret-token")
    ):
        assert not fetch_provider("codex")["available"]
    assert stderr.getvalue() == f"{APP_NAME}: codex refresh failed: RuntimeError\n"

    with tempfile.TemporaryDirectory() as directory, patch.dict(
        os.environ, {"XDG_CACHE_HOME": directory, "CLAUDE_USAGE_INTERVAL": "300"}
    ), redirect_stderr(StringIO()):
        calls = []

        def fake_request(token, timeout=None):
            calls.append(token)
            return claude_payload

        def as_account(name):
            return patch(__name__ + ".claude_credentials", return_value=(f"secret-{name}", f"account-{name}"))

        with as_account("a"), patch(__name__ + ".request_claude_usage", side_effect=fake_request):
            assert cached_claude_usage(now=1000) == claude_payload
            cached_claude_usage(now=1200)
            assert calls == ["secret-a"]
            assert claude_cache_path().stat().st_mode & 0o777 == 0o600
            assert "secret-a" not in claude_cache_path().read_text()
            assert [path.name for path in claude_cache_path().parent.iterdir()] == ["claude.json"]
        with as_account("b"), patch(__name__ + ".request_claude_usage", side_effect=fake_request):
            cached_claude_usage(now=1250)
            assert calls == ["secret-a", "secret-b"] and read_claude_cache()["account"] == "account-b"
        for failure in (ClaudeHTTPError(401), ClaudeHTTPError(403)):
            with as_account("b"), patch(__name__ + ".request_claude_usage", side_effect=failure):
                try:
                    cached_claude_usage(now=1600)
                    raise AssertionError("rejected credentials served cached usage")
                except ClaudeHTTPError:
                    assert not claude_cache_path().exists()
            with as_account("b"), patch(__name__ + ".request_claude_usage", side_effect=fake_request):
                cached_claude_usage(now=1250)
        with patch(
            __name__ + ".claude_credentials", side_effect=ClaudeAuthError(CLAUDE_SIGNIN_REASON)
        ):
            try:
                cached_claude_usage(now=1300)
                raise AssertionError("missing credentials served cached usage")
            except ClaudeAuthError:
                assert not claude_cache_path().exists()
        with as_account("a"), patch(
            __name__ + ".request_claude_usage", side_effect=fake_request
        ), patch("tempfile.mkstemp", side_effect=PermissionError):
            assert cached_claude_usage(now=1300) == claude_payload
            assert not claude_cache_path().exists()

    with tempfile.TemporaryDirectory() as directory, patch.dict(
        os.environ, {"XDG_CACHE_HOME": directory, "CLAUDE_USAGE_INTERVAL": "300"}
    ), redirect_stderr(StringIO()), patch(
        __name__ + ".claude_credentials", return_value=("t", "account")
    ):
        calls = []

        def fake_request(token, timeout=None):
            calls.append(1)
            return claude_payload

        with patch(__name__ + ".request_claude_usage", side_effect=fake_request):
            assert cached_claude_usage(now=1000) == claude_payload
            cached_claude_usage(now=1200)
            assert len(calls) == 1
        limited = ClaudeHTTPError(429, 500)
        with patch(__name__ + ".request_claude_usage", side_effect=limited):
            assert cached_claude_usage(now=1400)["seven_day"]["utilization"] == 15.0
            assert read_claude_cache()["blocked_until"] == 1900
        with patch(__name__ + ".request_claude_usage", side_effect=AssertionError("called while blocked")):
            assert cached_claude_usage(now=1800)["seven_day"]["utilization"] == 15.0
        with patch(__name__ + ".request_claude_usage", side_effect=limited):
            try:
                cached_claude_usage(now=1000 + CLAUDE_STALE_SECONDS + 1000)
                raise AssertionError("stale cache served")
            except ClaudeHTTPError:
                pass
    with patch(__name__ + ".request_rate_limits", return_value=payload), patch(
        __name__ + ".cached_claude_usage", return_value=claude_payload
    ):
        output = fetch_usage()
        assert output["remaining"] == 85
        assert output["claude"]["remaining"] == 85 and output["claude"]["session_used"] is None
    with redirect_stderr(StringIO()), patch(
        __name__ + ".request_rate_limits", side_effect=TimeoutError("unavailable")
    ), patch(__name__ + ".cached_claude_usage", return_value=claude_payload):
        output = fetch_usage()
        assert not output["available"]
        assert output["claude"]["available"]
    with redirect_stderr(StringIO()), patch(
        __name__ + ".request_rate_limits", side_effect=Exception("unexpected")
    ), patch(__name__ + ".cached_claude_usage", side_effect=Exception("unexpected")):
        output = fetch_usage()
        assert not output["available"] and output["claude"]["reason"] == CLAUDE_RETRY_REASON
    with redirect_stderr(StringIO()), patch(
        __name__ + ".request_rate_limits", return_value=payload
    ), patch(__name__ + ".cached_claude_usage", side_effect=ClaudeHTTPError(429)):
        output = fetch_usage()
        assert output["remaining"] == 85
        assert not output["claude"]["available"] and output["claude"]["reason"] == CLAUDE_RETRY_REASON

    # A Codex account with only a five-hour window has no weekly figure to show.
    five_hour_only = {"rateLimits": {"primary": payload["rateLimitsByLimitId"]["codex"]["primary"]}}
    assert select_windows(normalize_windows(five_hour_only))[1] is None
    with patch(__name__ + ".request_rate_limits", return_value=five_hour_only):
        assert fetch_provider("codex") == {"available": False, "remaining": None, "reason": NO_WEEKLY_REASON}
    month = [{"used_percent": 10, "limit_window_seconds": 30 * 86400}]
    assert not quickshell_output(month)["available"]
    # Claude answering 200 without a weekly window still says why.
    for body in ({"seven_day": None}, {}, {"seven_day": {"utilization": None}}):
        with patch(__name__ + ".cached_claude_usage", return_value=body):
            assert fetch_provider("claude") == {"available": False, "remaining": None, "reason": NO_WEEKLY_REASON}

    # Another account's cached usage is deleted even when the new account's request fails.
    with tempfile.TemporaryDirectory() as directory, patch.dict(
        os.environ, {"XDG_CACHE_HOME": directory, "CLAUDE_USAGE_INTERVAL": "300"}
    ), redirect_stderr(StringIO()):
        def as_account(name):
            return patch(__name__ + ".claude_credentials", return_value=(f"secret-{name}", f"account-{name}"))

        for failure, survives in ((RuntimeError("down"), False), (ClaudeHTTPError(429, 60), True)):
            with as_account("a"), patch(__name__ + ".request_claude_usage", return_value=claude_payload):
                cached_claude_usage(now=1000)
            assert read_claude_cache()["account"] == "account-a"
            with as_account("b"), patch(__name__ + ".request_claude_usage", side_effect=failure):
                try:
                    cached_claude_usage(now=1100)
                    raise AssertionError("failed request returned usage")
                except type(failure):
                    pass
            assert claude_cache_path().exists() == survives
            if survives:  # only b's rate-limit marker remains, never a's usage
                assert set(read_claude_cache()) == {"account", "blocked_until"}
                assert read_claude_cache()["account"] == "account-b"

    test_claude_renewal(claude_payload)
    test_claude_outage(claude_payload)
    test_helper_stderr()
    print(f"{APP_NAME} self-test: ok")


def test_claude_renewal(payload):
    """An expired login is renewed by running Claude Code, not reported as an outage."""
    from contextlib import redirect_stderr
    from io import StringIO
    from unittest.mock import patch

    def login(token, expires):
        return json.dumps({"claudeAiOauth": {"accessToken": token, "accountUuid": "u", "expiresAt": expires}})

    with tempfile.TemporaryDirectory() as directory, patch.dict(
        os.environ,
        {"XDG_CACHE_HOME": directory, "CLAUDE_CONFIG_DIR": directory, "CLAUDE_BIN": f"{directory}/claude"},
    ), redirect_stderr(StringIO()):
        credentials = Path(directory) / ".credentials.json"
        runs = Path(directory) / "runs"

        def fake_claude(body):
            Path(os.environ["CLAUDE_BIN"]).write_text(f"#!/bin/sh\necho \"$@\" >> {runs}\n{body}\n")
            Path(os.environ["CLAUDE_BIN"]).chmod(0o700)

        def expire():
            credentials.write_text(login("old", 1000))
            runs.unlink(missing_ok=True)

        # Two bars poll at once: both get usage and Claude Code runs once.
        fake_claude(f"sleep 0.3; cat > {credentials} <<'END'\n{login('new', 4_000_000_000_000)}\nEND")
        expire()
        with patch(__name__ + ".request_claude_usage", return_value=payload) as request:
            with ThreadPoolExecutor(max_workers=2) as executor:
                outputs = list(executor.map(fetch_provider, ["claude", "claude"]))
            assert all(output["available"] for output in outputs), outputs
            assert {call.args[0] for call in request.call_args_list} == {"new"}
        assert len(runs.read_text().splitlines()) == 1 and "/usage" in runs.read_text()

        # A renewal that does not work is reported, and not retried on every poll.
        fake_claude("exit 1")
        (claude_cache_path().parent / "renew.lock").unlink()
        expire()
        for _ in range(3):
            assert fetch_provider("claude")["reason"] == CLAUDE_LOGIN_REASON
        assert len(runs.read_text().splitlines()) == 1


def test_claude_outage(payload):
    """A network failure keeps showing the last reading while it is recent."""
    from contextlib import redirect_stderr
    from io import StringIO
    from unittest.mock import patch

    for failure in (RuntimeError("down"), TimeoutError(), json.JSONDecodeError("bad", "", 0)):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"XDG_CACHE_HOME": directory}
        ), redirect_stderr(StringIO()), patch(
            __name__ + ".claude_credentials", return_value=("secret-token", "account")
        ):
            with patch(__name__ + ".request_claude_usage", return_value=payload):
                cached_claude_usage(now=1000)
            with patch(__name__ + ".request_claude_usage", side_effect=failure):
                assert cached_claude_usage(now=1400)["seven_day"] == payload["seven_day"]
                try:
                    cached_claude_usage(now=1000 + CLAUDE_STALE_SECONDS)
                    raise AssertionError("hour-old usage served")
                except type(failure):
                    pass


def qml_warning(texts):
    """Run Panel.qml's helperWarning() under node; None when node is absent."""
    node = shutil.which("node")
    if not node:
        return None
    source = (Path(__file__).resolve().parent / "Panel.qml").read_text()
    source = source.split("// log-filter:begin", 1)[1].split("// log-filter:end", 1)[0]
    script = (
        "let d='';process.stdin.on('data',c=>d+=c).on('end',()=>{"
        "const i=JSON.parse(d);const f=new Function(i.source+'\\nreturn helperWarning')();"
        "process.stdout.write(JSON.stringify(i.texts.map(t=>f(t))))})"
    )
    result = subprocess.run(
        [node, "-e", script],
        input=json.dumps({"source": source, "texts": texts}),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def test_helper_stderr():
    from contextlib import redirect_stderr
    from io import StringIO

    # Every line log_failure can produce survives the QML filter unchanged.
    valid = []
    for what in ("codex refresh", "claude refresh", "claude cache write", "claude cache clear", "claude renewal", "helper"):
        for name in LOGGED_ERROR_TYPES + ("SomethingElse",):
            for code in (None, 429, 999):
                error = type(name, (Exception,), {"code": code})()
                stderr = StringIO()
                with redirect_stderr(stderr):
                    log_failure(what, error, "; using cached usage" if code == 429 else "")
                valid.append(stderr.getvalue().rstrip("\n"))
    hostile = [
        "Traceback (most recent call last):",
        '  File "/home/someone/usage.py", line 1, in <module>',
        f"{APP_NAME}: codex refresh failed: RuntimeError secret-token",
        f"{APP_NAME}: secret token here failed: RuntimeError",
        f"{APP_NAME}: codex refresh failed: SecretToken",
        f"{APP_NAME}: codex refresh failed: constructor",
        f"{APP_NAME}: codex refresh failed: RuntimeError HTTP 999",
        f"{APP_NAME}: codex refresh failed: RuntimeError; leaked",
        f"{valid[0]}\nsecret-token",
    ]
    warnings = qml_warning(valid + hostile + ["", "\n".join(valid[:2])])
    if warnings is None:
        print(f"{APP_NAME} self-test: QML filter check skipped (node not found)")
    else:
        assert warnings[: len(valid)] == [f"AI usage: {line.split(': ', 1)[1]}" for line in valid]
        assert warnings[len(valid) : -2] == ["AI usage: helper failed"] * len(hostile)
        assert warnings[-2] == "" and warnings[-1].count(" failed: ") == 2

    # Malformed or vanishing Codex app-servers never put a traceback on stderr.
    servers = {
        "garbage": "printf 'not json\\n'; sleep 5",
        "exits": "exec 0<&-; exit 0",
        "exits-after-init": "read line; printf '{\"id\":1,\"result\":{}}\\n'; exec 0<&-; exit 0",
        "not-object": "printf '5\\n[]\\nnull\\n'; sleep 5",
        "bad-utf8": "printf '\\377\\376\\n'; sleep 5",
        "error-string": "read line; printf '{\"id\":1,\"error\":\"x\"}\\n'; sleep 5",
        "result-null": "read line; printf '{\"id\":1,\"result\":null}\\n'; sleep 5",
    }
    with tempfile.TemporaryDirectory() as directory:
        claude_dir = Path(directory) / "claude"
        claude_dir.mkdir()
        runs = {}
        for name, body in servers.items():
            server = Path(directory) / name
            server.write_text(f"#!/bin/sh\n{body}\n")
            server.chmod(0o700)
            env = {
                **os.environ,
                "CODEX_BIN": str(server),
                "CODEX_QUICKSHELL_TIMEOUT": "2",
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "XDG_CACHE_HOME": directory,
            }
            runs[name] = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--quickshell"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        for name, run in runs.items():
            stdout, stderr = run.communicate(timeout=30)
            output = json.loads(stdout)
            assert not output["available"] and not output["claude"]["available"], name
            lines = stderr.splitlines()
            assert lines and all(line.startswith(f"{APP_NAME}: ") for line in lines), (name, stderr)
            assert "Traceback" not in stderr and "/" not in stderr, (name, stderr)
            if warnings is not None:
                assert "helper failed" not in qml_warning([stderr])[0], (name, stderr)


def log_failure(what, error, note=""):
    code = getattr(error, "code", None)
    status = f" HTTP {code}" if type(code) is int and code in LOGGED_HTTP_STATUSES else ""
    name = type(error).__name__
    name = name if name in LOGGED_ERROR_TYPES else "Error"
    try:
        print(f"{APP_NAME}: {what} failed: {name}{status}{note}", file=sys.stderr)
    except (OSError, ValueError):
        pass


def fetch_provider(provider):
    try:
        if provider == "codex":
            windows = fetch_windows()
        else:
            windows = windows_from_claude(cached_claude_usage())
        output = quickshell_output(windows)
        if not output["available"]:
            output["reason"] = NO_WEEKLY_REASON
        return output
    except Exception as error:  # one provider failing must never blank the other
        log_failure(f"{provider} refresh", error)
        output = quickshell_output([])
        if provider == "claude":
            output["reason"] = CLAUDE_RETRY_REASON
            if isinstance(error, ClaudeAuthError):
                output["reason"] = str(error)
            elif isinstance(error, ClaudeHTTPError) and error.code in (401, 403):
                output["reason"] = CLAUDE_LOGIN_REASON
        return output


def fetch_usage():
    with ThreadPoolExecutor(max_workers=2) as executor:
        codex = executor.submit(fetch_provider, "codex")
        claude = executor.submit(fetch_provider, "claude")
        return {**codex.result(), "claude": claude.result()}


FALLBACK_OUTPUT = {
    "available": False,
    "remaining": None,
    "claude": {"available": False, "remaining": None, "reason": CLAUDE_RETRY_REASON},
}


def main():
    """Print usage JSON. Any failure becomes one log_failure line and the
    fallback JSON; no traceback or source path ever reaches stderr."""
    threading.excepthook = lambda args: log_failure("helper", args.exc_value)
    sys.unraisablehook = lambda unraisable: log_failure("helper", unraisable.exc_value)
    try:
        output = fetch_usage()
    except BaseException as error:
        log_failure("helper", error)
        output = FALLBACK_OUTPUT
    try:
        print(json.dumps(output), flush=True)
    except (OSError, ValueError) as error:
        log_failure("helper", error)
        # Keep the interpreter's exit-time flush from printing to stderr.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
    else:
        main()
