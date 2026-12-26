#!/usr/bin/env python3
"""Quals (see blog.beeminder.com/quals) for golemetry.py and guts.py. Run: python3 -W error quals.py

Each qual's docstring frames it as a bug report: replicata, expectata, resultata-if-red.
No qual touches the network or a real account: fetch_json is replaced by fixtures,
and fake `codex`, `agy`, and `gh` programs stand in for the real ones.
Quals that need the page's own script run it in headless Google Chrome (see browser_dom).
"""
import atexit
import contextlib
import dataclasses
import datetime as dt
import gc
import html.parser
import http.server
import io
import itertools
import json
import math
import os
from pathlib import Path
import platform
import re
import runpy
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.parse
import warnings
import xml.etree.ElementTree as ET
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import golemetry  # noqa: E402
import guts  # noqa: E402

# Whatever a qual forgets, none of them reaches a real login or the human's own page and history. Handlers
# under qual and the other lanes of a run (see SideBySide) load a copy of the source, so the real files can be saved
# in the middle of a run.
SANDBOX = tempfile.mkdtemp()
atexit.register(shutil.rmtree, SANDBOX)
for path in [*Path(guts.SOURCE).parent.glob("*.py"), *map(Path(guts.SOURCE).with_name, ("favicon.svg", "preview.png"))]:
    shutil.copy2(path, SANDBOX)
golemetry.LOADED_ONCE = [Path(SANDBOX, path.name) for path in golemetry.LOADED_ONCE]
guts.SOURCE = os.path.join(SANDBOX, "guts.py")
guts.data_dir = lambda: SANDBOX
guts.REVISION = guts.revision()
os.environ.update(HOME=SANDBOX, PATH="/usr/bin:/bin", TZ="America/Los_Angeles")
time.tzset()
platform.system = lambda: "Linux"


def local_only(host, *args, resolve=socket.getaddrinfo, **kwargs):
    assert host == "127.0.0.1", f"a qual reached for {host}"
    return resolve(host, *args, **kwargs)


socket.getaddrinfo = local_only

# Keep the illustrated two-login setup independent of the machine running these quals.
ACCOUNTS = dict(
    claude={
        "Claude plan": dict(config_dir=".claude-personal", org="org-personal", short="Claude"),
        "Claude Team": dict(config_dir=".claude-team", org="org-team", short="Team"),
    },
    codex={
        "OpenAI Codex": dict(home=".codex-personal", account="acct-personal", short="Codex"),
        "Codex Team": dict(home=".codex-team", account="acct-team", short="Team Codex"),
    },
    other=[*guts.SINGLE_SERVICES])
# The quals describe the view with separate Fable bars unless they say otherwise.
guts.configure_accounts(**ACCOUNTS, prefer_fable=True)

NON_FABLE = "Claude non-Fable"
UTC = dt.timezone.utc
PACIFIC = ZoneInfo(os.environ["TZ"])
# A fixed instant, so that no expected date or duration depends on when the quals run.
NOW = dt.datetime(2026, 12, 14, 8, tzinfo=UTC)


def iso(hours):
    return (NOW + dt.timedelta(hours=hours)).isoformat()


def epoch(hours):
    return int((NOW + dt.timedelta(hours=hours)).timestamp())


CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME_TIMEOUT_S = 180  # For one page. On a busy machine it can take over a minute.
CHROMES = {}  # The open ones, by the path of their program: the real one, and in some quals a stand-in.

# Conditions to show a page under: the media features that its CSS should find.
DARK = dict(name="prefers-color-scheme", value="dark")
HIGH_CONTRAST = dict(name="forced-colors", value="active")


class Chrome:
    """A headless Chrome that stays open for one page after the other, because its start takes several times as much work as a page.
    Every host name but 127.0.0.1 resolves to nothing, so its background services can't reach the network.
    Commands and answers of the DevTools protocol go through a socket: JSON, with a zero byte after each message. Chrome quits
    when the socket closes, and that happens even if this process is killed."""

    def __init__(self, program):
        self.folder = tempfile.mkdtemp()
        self.log = Path(self.folder, "stderr")
        self.socket, theirs = socket.socketpair()
        self.socket.settimeout(CHROME_TIMEOUT_S)
        with theirs, open(self.log, "wb") as log:
            self.process = subprocess.Popen(
                # Chrome reads its file descriptor 3 and writes to 4.
                ["/bin/sh", "-c", 'exec "$0" "$@" 3<&0 4<&0', program, "--headless", "--no-first-run",
                 "--disable-background-networking", "--disable-component-update", "--use-mock-keychain",
                 # Chrome's helper processes end themselves after 15 s without a connection, and the page is lost.
                 f"--ipc-connection-timeout={CHROME_TIMEOUT_S}",
                 # Without this, the helper process for the network often stays for minutes after a run that was killed.
                 "--enable-features=NetworkServiceInProcess2",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                 f"--user-data-dir={self.folder}/profile", "--no-startup-window", "--remote-debugging-pipe"],
                stdin=theirs, stdout=log, stderr=log, start_new_session=True)
        self.messages = self.listen()

    def quit(self):
        # Chrome's helper processes share its session, so they go down with it. Once all of them have
        # exited, macOS answers EPERM until Chrome itself is waited for.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()
        self.socket.close()
        # The helper processes outlive Chrome by up to 0.1 s and may still write to its profile.
        shutil.rmtree(self.folder, ignore_errors=True)

    def listen(self):
        """What Chrome says, message by message."""
        unread = b""
        while said := self.socket.recv(1 << 20):
            assert time.monotonic() < self.deadline, "The page never comes to rest."
            *messages, unread = (unread + said).split(b"\0")
            for message in map(json.loads, messages):
                assert "error" not in message and message.get("method") != "Inspector.targetCrashed", message
                yield message
        raise AssertionError(f"Chrome is gone: {self.log.read_text(errors='replace')[-2000:]}")

    def ask(self, method, page={}, **params):
        """The answer to a command for the whole browser, or for the `page` that Target.attachToTarget has named. The next command
        is sent only after it, so all can have the same number."""
        with contextlib.suppress(BrokenPipeError):  # Then the messages end with the reason.
            self.socket.sendall(json.dumps(dict(id=1, method=method, params=params, **page)).encode() + b"\0")
        return next(message["result"] for message in self.messages if "result" in message)

    def wait_for(self, event, fits=lambda params: True):
        """Returns once there is an event whose parameters fit."""
        next(message for message in self.messages if message.get("method") == event and fits(message["params"]))

    def dom(self, url, conditions, seconds):
        self.deadline = time.monotonic() + CHROME_TIMEOUT_S
        # A browser context is a profile of its own, so no page finds what another one has stored.
        context = self.ask("Target.createBrowserContext")
        page = self.ask("Target.attachToTarget", flatten=True, **self.ask("Target.createTarget", url="about:blank", **context))
        self.ask("Emulation.setFocusEmulationEnabled", page, enabled=True)  # Without the focus, .focus() would send no events.
        self.ask("Emulation.setTimezoneOverride", page, timezoneId=os.environ["TZ"])
        self.ask("Emulation.setEmulatedMedia", page, features=conditions)
        self.ask("Page.enable", page)
        there = self.ask("Page.navigate", page, url=url)
        assert "errorText" not in there, there
        # The empty page before it can have a load event, too, so first the page itself has to be there. The load event can be that
        # of a reload, because a page that reloads itself early never has one of its own.
        self.wait_for("Page.frameNavigated", lambda params: params["frame"]["loaderId"] == there["loaderId"])
        self.wait_for("Page.loadEventFired")
        # A budget of 0 ms would never expire.
        self.ask("Emulation.setVirtualTimePolicy", page, policy="pauseIfNetworkFetchesPending", budget=1000 * seconds + 1)
        self.wait_for("Emulation.virtualTimeBudgetExpired")
        dom = self.ask("Runtime.evaluate", page, expression="document.documentElement.outerHTML")["result"]["value"]
        self.ask("Target.disposeBrowserContext", **context)
        return dom


@atexit.register
def quit_chromes():
    while CHROMES:
        CHROMES.popitem()[1].quit()


def chrome_dom(url, *conditions, seconds=0):
    """The DOM of the page at `url` in headless Chrome, once it has loaded and `seconds` have passed. Until it has loaded, a page has
    the real clock. Then it gets one that jumps ahead when nothing is going on and stands still during a request. So a script that
    sends a request right away needs seconds of room before it looks at the outcome. They cost hardly any real time."""
    if CHROME not in CHROMES:
        CHROMES[CHROME] = Chrome(CHROME)
    try:
        return CHROMES[CHROME].dom(url, conditions, seconds)
    except BaseException:
        CHROMES.pop(CHROME).quit()  # The next page gets a new one.
        raise


@contextlib.contextmanager
def clock_set_to(zone):
    """This process, and any page it opens in Chrome, on a machine whose clock is set to `zone`."""
    try:
        with mock.patch.dict(os.environ, TZ=zone):
            time.tzset()
            yield
    finally:
        time.tzset()


@contextlib.contextmanager
def serving(handler):
    """The URL of a throwaway server on this machine whose requests `handler` answers."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


def freeze_clock(page, now):
    """The page with Date.now() frozen at `now` before its own script runs."""
    assert page.count("<script>") == 1, "expected exactly the page's own script"
    return page.replace("<script>", f"<script>Date.now = () => {int(now.timestamp() * 1000)};</script><script>")


def browser_dom(page, now, checks="", *conditions):
    """The page's DOM after its script, then the markup in `checks`, runs in headless Chrome,
    with Date.now() frozen at `now`."""
    assert page.count("</body>") == 1, "expected exactly one </body>"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "page.html")
        path.write_text(freeze_clock(page, now).replace("</body>", checks + "</body>"), encoding="utf-8")
        return chrome_dom(path.as_uri(), *conditions)


def reset_tooltip(reset, blurb):
    """What a countdown's tooltip says, with the blurb "reset_tip" before the reset and "idle_tip" after it."""
    return f"{guts.local(reset)}\n{guts.L[blurb]}".rstrip()


def browser_posts(page, now, seconds):
    """Paths the page POSTs in `seconds` of headless Chrome's virtual time, served over HTTP
    (the page disables its buttons under file:) with Date.now() frozen at `now`. Every POST fails."""
    return browser_session(page, now, seconds)[0]


def browser_session(page, now, seconds):
    """Collect the requests and the final page, including any reloads caused by the page script."""
    posts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            posts.append(self.path)
            self.send_error(500)

    page = freeze_clock(page, now)
    with serving(Handler) as url:
        return posts, chrome_dom(url, seconds=seconds)


CLAUDE_FIXTURE = {
    "five_hour": {"utilization": 31.0, "utilization_precise": 31.0, "resets_at": iso(2)},
    "seven_day": {"utilization": 58.0, "utilization_precise": 58.0, "resets_at": iso(70)},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False, "monthly_limit": None, "used_credits": None},
    "limits": [
        {"group": "weekly", "percent": 58, "resets_at": iso(70)},
        {"group": "weekly", "percent": 72, "percent_precise": 72.0, "resets_at": iso(70),
         "scope": {"model": {"display_name": "Fable"}}},
    ],
    "weekly_scoped_shares": [{"limit_index": 1, "used_percent_of_weekly": 36, "allowance_percent_of_weekly": 50}],
}

# A Team-plan reply of Dec 16, trimmed, with its times moved relative to NOW.
TEAM_FIXTURE = {
    "five_hour": {"utilization": 4.0, "utilization_precise": 4.0, "resets_at": iso(5), "limit_dollars": None,
                  "used_dollars": None, "remaining_dollars": None, "locked_reason": None},
    "seven_day": {"utilization": 1.0, "utilization_precise": 0.7, "resets_at": iso(20), "limit_dollars": None,
                  "used_dollars": None, "remaining_dollars": None, "locked_reason": None},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False, "monthly_limit": None, "used_credits": None, "utilization": None,
                    "currency": None, "decimal_places": None, "user_disabled": True},
    "limits": [
        {"kind": "session", "group": "session", "percent": 4, "severity": "normal", "resets_at": iso(5),
         "scope": None, "is_active": True, "percent_precise": 4.0},
        {"kind": "weekly_all", "group": "weekly", "percent": 1, "severity": "normal", "resets_at": iso(20),
         "scope": None, "is_active": False, "percent_precise": 0.7},
        {"kind": "weekly_scoped", "group": "weekly", "percent": 2, "severity": "normal", "resets_at": iso(20),
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "is_active": False,
         "percent_precise": 1.7, "scope_key": "fable"},
    ],
    "seven_day_breakdown": {
        "as_of": iso(0),
        "window_started_at": iso(20 - 168),
        "rows": [{"key": "claude_code", "display_name": "Claude Code", "percent": 0, "percent_of_limit": 0},
                 {"key": "chat", "display_name": "Chats", "percent": 100, "percent_of_limit": 1}],
    },
    "weekly_scoped_shares": [{"limit_index": 2, "used_percent_of_weekly": 1, "allowance_percent_of_weekly": 50}],
}

CODEX_FIXTURE = {
    "ordinaryUsageAllowed": True,
    "rateLimits": {
        "limitId": "codex",
        "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": epoch(3)},
        "secondary": {"usedPercent": 44, "windowDurationMins": 10080, "resetsAt": epoch(100)},
        "credits": {"hasCredits": False, "unlimited": False, "balance": "0"},
        "planType": "pro",
        "rateLimitReachedType": None,
        "spendControlReached": False,
    },
    "rateLimitResetCredits": {"availableCount": 1},
}
# The app-server repeats each metered limit by id. Both real accounts had just "codex" on Dec 20.
CODEX_FIXTURE["rateLimitsByLimitId"] = {"codex": CODEX_FIXTURE["rateLimits"]}

# A workspace seat's limits as the app-server of codex 0.177.3 reported them on Dec 16, trimmed.
# Both windows were at 0% then; here they are 3% and 7% so that a qual can tell them from nothing.
CODEX_TEAM_FIXTURE = {
    "ordinaryUsageAllowed": True,
    "rateLimits": {
        "limitId": "codex",
        "primary": {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": epoch(4)},
        "secondary": {"usedPercent": 7, "windowDurationMins": 10080, "resetsAt": epoch(120)},
        "credits": {"hasCredits": False, "unlimited": False, "balance": None},
        "individualLimit": None,
        "spendControlReached": False,
        "planType": "sci_plus",
        "rateLimitReachedType": None,
    },
    "rateLimitResetCredits": {"availableCount": 0, "credits": []},
    "rateLimitUpsell": None,
}
CODEX_TEAM_FIXTURE["rateLimitsByLimitId"] = {"codex": CODEX_TEAM_FIXTURE["rateLimits"]}


def codex_reply(service, limits):
    """The app-server's answer to the rate-limits question for the login the dashboard shows as `service`:
    `limits` plus the id of the account they belong to, which each real answer on Dec 16 carried."""
    return {"result": dict(limits, accountId=guts.CODEX_LOGINS[service].account)}


AGY_FIXTURE = {
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "description": "Models within this group: Gemini 4 Neon, Gemini 4 Carbon",
                    "buckets": [
                        {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                         "remaining_fraction": 0.25, "reset_time": iso(24)},
                        {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                         "remaining_fraction": 0.90, "reset_time": iso(4)},
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
                    "buckets": [
                        {"id": "3p-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                         "remaining_fraction": 0.70, "reset_time": iso(48)},
                        {"id": "3p-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                         "remaining_fraction": 0.50, "reset_time": iso(3)},
                    ],
                },
            ],
        },
    },
}

def next_month_first_utc(t):
    u = t.astimezone(UTC)
    ny, nm = (u.year + 1, 1) if u.month == 12 else (u.year, u.month + 1)
    return dt.datetime(ny, nm, 1, 0, 0, tzinfo=UTC)


COPILOT_RESET = next_month_first_utc(NOW)
COPILOT_FIXTURE = {
    "login": "someone",
    "access_type_sku": "monthly_subscriber_quota",
    "copilot_plan": "individual",
    "quota_reset_date_utc": COPILOT_RESET.isoformat().replace("+00:00", ".000Z"),
    "quota_snapshots": {
        "chat": {"unlimited": True, "percent_remaining": 100.0, "entitlement": 0, "remaining": 0,
                 "credits_used": 0, "timestamp_utc": NOW.isoformat()},
        "completions": {"unlimited": True, "percent_remaining": 100.0, "entitlement": 0, "remaining": 0,
                        "credits_used": 0, "timestamp_utc": NOW.isoformat()},
        "premium_interactions": {"unlimited": False, "percent_remaining": 99.4, "entitlement": 1500,
                                 "remaining": 1492, "credits_used": 7, "overage_count": 0, "timestamp_utc": NOW.isoformat()},
    },
}

# Stands in for `codex app-server`: logs the login folder it ran with (as with the real one, CODEX_HOME
# or else ~/.codex), then answers the rate-limits question with the reply stored for that folder.
# It must be started with Codex's plugin features off. With them on, a 3-second run of codex 0.177.3 left an
# unfinished 30 MB plugin download in its login folder (Dec 17), and the dashboard runs it every 5 minutes.
FAKE_CODEX = r'''#!PYTHON
import json, os, sys
assert sys.argv[1:] == ["app-server", "--disable", "plugins", "--disable", "remote_plugin"], sys.argv
folder = os.environ.get("CODEX_HOME", os.path.join(os.environ["HOME"], ".codex"))
with open(LOG, "a") as f:
    f.write(json.dumps(folder) + "\n")
reply = REPLIES.get(os.path.relpath(folder, os.environ["HOME"]), {
    "error": {"code": -32600, "message": "codex account authentication required to read rate limits"}})
usage = reply.pop("usage", {"result": {"summary": {"lifetimeTokens": None}, "dailyUsageBuckets": None}})
profile = reply.pop("profile", None)
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        print(json.dumps({"id": m["id"], "result": {"userAgent": "fake"}}), flush=True)
    if m.get("method") == "account/rateLimits/read":
        print(json.dumps({"method": "account/rateLimits/updated", "params": {}}), flush=True)
        print(json.dumps(dict(reply, id=m["id"])), flush=True)
    if m.get("method") == "account/read":
        assert m["params"] == {"refreshToken": False}
        print(json.dumps({"id": m["id"], "result": profile}), flush=True)
    if m.get("method") == "account/usage/read":
        assert not m.get("params")
        print(json.dumps(dict(usage, id=m["id"])), flush=True)
'''

FAKE_AGY = r'''#!PYTHON
import json, sys
assert sys.argv[1:] == ["usage", "--json"], sys.argv
print(json.dumps(RESULT))
'''

# Stands in for Claude Code asked for usage: logs the run, then updates the login in its config folder
# with REFRESHED, as a token refresh does. With nothing in REFRESHED the login stays as it was.
FAKE_CLAUDE = r'''#!PYTHON
import json, os, sys
assert sys.argv[1:] == ["-p", "/usage"], sys.argv
folder = os.environ["CLAUDE_CONFIG_DIR"]
with open(LOG, "a") as f:
    f.write(json.dumps([os.path.abspath(__file__), folder]) + "\n")
path = os.path.join(folder, ".credentials.json")
with open(path) as f:
    stored = json.load(f)
stored["claudeAiOauth"].update(REFRESHED)
with open(path, "w") as f:
    json.dump(stored, f)
print("You are currently using your subscription to power your Claude Code usage")
'''

# A login's expiresAt, in epoch milliseconds: the year 2100, and 1970.
FRESH, EXPIRED = 4102444800000, 0

FAKE_GH = r'''#!PYTHON
import json, sys
assert sys.argv[1:] == ["api", "copilot_internal/user"], sys.argv
print(json.dumps(RESULT))
'''


class Home:
    """A throwaway HOME and data_dir with whichever login files and fake CLIs a qual asks for."""

    def __init__(self, claude=True, team=True, codex=True, agy=True, gh=True, duet=None):
        self.dir = tempfile.mkdtemp()
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        # The dashboard's own two logins, made with CLAUDE_CONFIG_DIR=~/.claude-personal and ~/.claude-team.
        for wanted, folder, token, service in [(claude, ".claude-personal", "FAKE-CLAUDE", "Claude plan"),
                                               (team, ".claude-team", "FAKE-TEAM", "Claude Team")]:
            if wanted:
                self.write_login(folder, token, service)
        # The dashboard's own two Codex logins, made with CODEX_HOME=~/.codex-personal and ~/.codex-team.
        if codex:
            self.fake_codex({".codex-personal": codex_reply("OpenAI Codex", CODEX_FIXTURE),
                             ".codex-team": codex_reply("Codex Team", CODEX_TEAM_FIXTURE)})
        if agy:
            self._write_bin("agy", FAKE_AGY.replace("PYTHON", sys.executable).replace("RESULT", repr(AGY_FIXTURE)))
        if gh:
            self._write_bin("gh", FAKE_GH.replace("PYTHON", sys.executable).replace("RESULT", repr(COPILOT_FIXTURE)))
        if duet is not None:
            with open(os.path.join(self.dir, "duet.json"), "w") as f:
                json.dump(duet, f)

    def write_login(self, folder, token, service, expires_ms=FRESH, ends_ms=FRESH):
        """Store a login in `folder` as Claude Code does: a token beside its expiry, the end of the login itself
        and the organization it belongs to, here the one the dashboard shows as `service`."""
        os.makedirs(os.path.join(self.dir, folder))
        with open(os.path.join(self.dir, folder, ".credentials.json"), "w") as f:
            json.dump({"claudeAiOauth": {"accessToken": token, "expiresAt": expires_ms, "refreshTokenExpiresAt": ends_ms,
                                         "organizationUuid": guts.CLAUDE_LOGINS[service].org}}, f)

    def fake_claude(self, refreshed, folder=None):
        """Put a stand-in for Claude Code in `folder` (default: on PATH). Returns its path."""
        folder = self.bin if folder is None else os.path.join(self.dir, folder)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "claude")
        content = (FAKE_CLAUDE.replace("PYTHON", sys.executable).replace("REFRESHED", repr(refreshed))
                   .replace("LOG", repr(os.path.join(self.dir, "claude.log"))))
        with open(path, "w") as f:
            f.write(content)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return os.path.realpath(path)

    def claude_runs(self):
        """Each run of a stand-in for Claude Code: [its path, its CLAUDE_CONFIG_DIR]."""
        with open(os.path.join(self.dir, "claude.log")) as f:
            return [[os.path.realpath(exe), folder] for exe, folder in map(json.loads, f)]

    def fake_codex(self, replies):
        """Put a stand-in for `codex` on PATH and make each login folder in `replies`, which maps a
        CODEX_HOME (relative to HOME) to the JSON-RPC reply its app-server gives the rate-limits question.
        For any other folder it answers as the real one does when there is no login."""
        for folder in replies:
            os.makedirs(os.path.join(self.dir, folder), exist_ok=True)
        self._write_bin("codex", FAKE_CODEX.replace("PYTHON", sys.executable).replace("REPLIES", repr(replies))
                        .replace("LOG", repr(os.path.join(self.dir, "codex.log"))))

    def codex_script(self, script):
        """Put `script` on PATH as `codex`, with the dashboard's personal Codex login folder to run in."""
        os.makedirs(os.path.join(self.dir, ".codex-personal"))
        self._write_bin("codex", script)

    def codex_runs(self):
        """The login folder of each run of the stand-in for `codex`, relative to HOME."""
        with open(os.path.join(self.dir, "codex.log")) as f:
            return [os.path.relpath(folder, self.dir) for folder in map(json.loads, f)]

    def _write_bin(self, name, content):
        p = os.path.join(self.bin, name)
        with open(p, "w") as f:
            f.write(content)
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)

    @contextlib.contextmanager
    def env(self):
        """HOME, data_dir, and PATH point here; platform reads as Linux so no qual touches macOS Keychain."""
        try:
            with mock.patch.dict(os.environ, {"HOME": self.dir, "PATH": self.bin + os.pathsep + "/usr/bin:/bin"}), \
                    mock.patch("platform.system", return_value="Linux"), \
                    mock.patch.object(guts, "data_dir", return_value=self.dir):
                yield
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)


def fake_fetch(url, headers):
    """Stands in for the network. Asserts each request is the one the real service expects."""
    if url == guts.CLAUDE_USAGE_URL:
        plans = {"Bearer FAKE-CLAUDE": CLAUDE_FIXTURE, "Bearer FAKE-TEAM": TEAM_FIXTURE}
        assert headers["Authorization"] in plans, headers
        assert headers["anthropic-beta"] == "oauth-2025-04-20", headers
        return plans[headers["Authorization"]]
    raise AssertionError(url)


def by_name(card):
    return {w.name: w for w in card.windows}


class ClaudeQuals(unittest.TestCase):
    def test_windows_from_usage_payload(self):
        """Replicata: parse the Claude fixture. Expectata: one window per top-level usage object
        (named by its API key) plus one per model-scoped entry in `limits`; null and non-usage
        fields contribute none.
        Resultata if red: a limit has no bar, or something that isn't a limit gets one."""
        windows, _ = guts.parse_claude(CLAUDE_FIXTURE)
        names = [w.name for w in windows]
        self.assertEqual(names, ["five_hour", "seven_day", "Fable weekly"])
        self.assertEqual(windows[0].used_pct, 31.0)
        self.assertEqual(windows[2].used_pct, 72.0)
        self.assertEqual(windows[1].resets_at, dt.datetime.fromisoformat(iso(70)))

    def test_fable_share_and_seven_day_breakdown(self):
        """Replicata: live-shaped Claude payload with seven_day_breakdown and weekly_scoped_shares.
        Expectata: seven_day uses the full weekly total, Fable uses its own percentage,
        and only five_hour is a burst cap.
        Resultata if red: the week or Fable shows a wrong percentage, or the week counts as a short limit."""
        start = NOW - dt.timedelta(hours=48)
        reset = start + dt.timedelta(days=7)
        payload = {
            "five_hour": {"utilization": 12.0, "utilization_precise": 12.0, "resets_at": iso(3)},
            "seven_day": {"utilization": 9.0, "utilization_precise": 9.0, "resets_at": reset.isoformat()},
            "seven_day_breakdown": {
                "as_of": NOW.isoformat(),
                "window_started_at": start.isoformat(),
                "rows": [
                    {"key": "claude_code", "display_name": "Claude Code", "percent": 44, "percent_of_limit": 4},
                    {"key": "chat", "display_name": "Chats", "percent": 56, "percent_of_limit": 5},
                ],
            },
            "limits": [
                {"group": "weekly", "percent": 9, "resets_at": reset.isoformat(), "scope": None},
                {"group": "weekly", "percent": 16, "percent_precise": 16.0, "resets_at": reset.isoformat(),
                 "scope": {"model": {"display_name": "Fable"}}},
            ],
            "weekly_scoped_shares": [
                {"limit_index": 1, "used_percent_of_weekly": 8, "allowance_percent_of_weekly": 50},
            ],
        }
        windows, _ = guts.parse_claude(payload)
        w = {x.name: x for x in windows}
        self.assertTrue(w["five_hour"].burst)
        self.assertEqual(w["five_hour"].duration_s, 5 * 3600)
        self.assertFalse(w["seven_day"].burst)
        self.assertEqual(w["seven_day"].duration_s, 7 * 86400)
        self.assertEqual(w["seven_day"].used_pct, 9)
        self.assertFalse(w["Fable weekly"].burst)
        self.assertEqual(w["Fable weekly"].duration_s, 7 * 86400)
        self.assertEqual(w["Fable weekly"].used_pct, 16)

    def test_reply_without_limits_fails_loudly(self):
        """Replicata: Claude's reply lacks `limits`, which has held the Fable limit in every reply so far.
        Expectata: the read fails and names what is missing. An empty value, null, is fine.
        Resultata if red: the Fable limit vanishes from the dashboard without a word."""
        with self.assertRaisesRegex(KeyError, "limits"):
            guts.parse_claude({k: v for k, v in CLAUDE_FIXTURE.items() if k != "limits"})
        windows, _ = guts.parse_claude(dict(CLAUDE_FIXTURE, limits=None))
        self.assertEqual([w.name for w in windows], ["five_hour", "seven_day"])

    def test_breakdown_without_its_start_fails_loudly(self):
        """Replicata: Claude's reply breaks the week down by app and says when the week ends, but not when it started.
        Expectata: the read fails and names what is missing. A reply without any breakdown is fine, and so is a week that
        nobody has started, with neither a start nor an end.
        Resultata if red: a week that Claude has cut short counts as seven days, and nothing says so."""
        unstarted = {"rows": [], "window_started_at": None}
        for breakdown, error in ({"rows": []}, KeyError), (unstarted, AssertionError):
            with self.assertRaisesRegex(error, "window_started_at"):
                guts.parse_claude(dict(CLAUDE_FIXTURE, seven_day_breakdown=breakdown))
        guts.parse_claude(dict(CLAUDE_FIXTURE, seven_day_breakdown=None))
        guts.parse_claude(dict(CLAUDE_FIXTURE, seven_day_breakdown=unstarted, seven_day=dict(CLAUDE_FIXTURE["seven_day"], resets_at=None)))

    def test_malformed_utilization_fails_loudly(self):
        """Replicata: utilization is a string. Expectata: AssertionError, not a guessed number.
        Resultata if red: a bar shows a number that Claude never sent."""
        with self.assertRaises(AssertionError):
            guts.parse_claude({"five_hour": {"utilization": "31", "utilization_precise": 31.0, "resets_at": iso(1)}})

    def test_precise_percentages_are_required_and_agree_with_whole_ones(self):
        """Replicata: the weekly window or the Fable limit lacks its precise percentage, or gives it
        as a fraction (0.374 beside 38).
        Expectata: the Claude reader fails loudly.
        Resultata if red: a bar silently falls back to the rounded-up whole number or shows 0.4%."""
        def payload(week, fable):
            return {"seven_day": dict(week, resets_at=iso(70)),
                    "limits": [dict(fable, group="weekly", resets_at=iso(70),
                                    scope={"model": {"display_name": "Fable"}})],
                    "weekly_scoped_shares": [{"limit_index": 0, "used_percent_of_weekly": 19, "allowance_percent_of_weekly": 50}]}
        # The live reading of Dec 16, when the API rounded 37.4 up to 38 and 36.7 up to 37.
        week, fable = {"utilization": 38, "utilization_precise": 37.4}, {"percent": 37, "percent_precise": 36.7}
        self.assertEqual([w.used_pct for w in guts.parse_claude(payload(week, fable))[0]], [37.4, 36.7])
        for error, bad_week, bad_fable in [(KeyError, {"utilization": 38}, fable),
                                           (KeyError, week, {"percent": 37}),
                                           (AssertionError, dict(week, utilization_precise=0.374), fable),
                                           (AssertionError, week, dict(fable, percent_precise=0.367))]:
            with self.subTest(week=bad_week, fable=bad_fable), self.assertRaises(error):
                guts.parse_claude(payload(bad_week, bad_fable))

    def test_missing_login_is_an_error_card(self):
        """Replicata: no Claude Code credentials. Expectata: the card has an error and no windows.
        Resultata if red: the row doesn't say that the login is missing."""
        with Home(claude=False).env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            c = guts.claude_card("Claude plan")
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_extra_usage_utilization_and_null_scope(self):
        """Replicata: live Claude payload where extra_usage is enabled (has utilization, no resets_at)
        and an unscoped limits entry has scope: null. Expectata: extra_usage does not crash and
        only model-scoped limits are added.
        Resultata if red: turning on extra usage blanks the account's rows, or a limit is there twice."""
        payload = {
            "five_hour": None,
            "seven_day": {"utilization": 5.0, "utilization_precise": 5.0, "resets_at": iso(70)},
            "extra_usage": {"is_enabled": True, "monthly_limit": 10000, "used_credits": 2775.0, "utilization": 27.75},
            "limits": [
                {"group": "weekly", "percent": 5, "resets_at": iso(70), "scope": None},
                {"group": "weekly", "percent": 9, "percent_precise": 9.0, "resets_at": iso(70),
                 "scope": {"model": {"display_name": "Fable"}}},
            ],
            "weekly_scoped_shares": [{"limit_index": 1, "used_percent_of_weekly": 5, "allowance_percent_of_weekly": 50}],
        }
        windows, _ = guts.parse_claude(payload)
        self.assertEqual([(w.name, w.used_pct) for w in windows], [("seven_day", 5.0), ("Fable weekly", 9.0)])

    def test_extra_usage_is_separate_from_quota_windows(self):
        """Replicata: enabled spend with different currency precisions, uncapped spend, or no spend.
        Expectata: none adds a quota bar. Fractional decimal places still fail validation.
        Resultata if red: a spend percentage could be mistaken for a usage limit."""
        for extra in [
            {"is_enabled": True, "monthly_limit": 10000, "used_credits": 2775.0,
             "utilization": 27.750000000000004, "currency": "USD", "decimal_places": 2},
            {"is_enabled": True, "monthly_limit": None, "used_credits": 500, "utilization": None},
            {"is_enabled": True, "monthly_limit": 10000, "used_credits": 500, "utilization": 5.0,
             "currency": "JPY", "decimal_places": 0},
            {"is_enabled": True, "monthly_limit": 10000, "used_credits": 1234, "utilization": 12.34,
             "currency": "KWD", "decimal_places": 3},
            {"is_enabled": False},
        ]:
            with self.subTest(extra=extra):
                windows, _ = guts.parse_claude({"extra_usage": extra, "limits": None})
                self.assertEqual(windows, [])
        with self.assertRaises(AssertionError):
            guts.parse_claude({"extra_usage": {
                "is_enabled": True, "monthly_limit": 100, "used_credits": 10, "utilization": 10.0,
                "decimal_places": 2.5,
            }})

    def test_zero_duration_breakdown_and_bool_limit_index_fail_loudly(self):
        """Replicata: window_started_at == resets_at, non-list breakdown rows, null display_name,
        or weekly_scoped_shares has bool limit_index. Expectata: AssertionError inside parse_claude.
        Resultata if red: a reply that makes no sense is drawn as if it did."""
        ts = iso(10)
        with self.assertRaises(AssertionError):
            guts.parse_claude({
                "seven_day": {"utilization": 5.0, "utilization_precise": 5.0, "resets_at": ts},
                "seven_day_breakdown": {"window_started_at": ts, "rows": []},
            })
        with self.assertRaises(AssertionError):
            guts.parse_claude({"seven_day_breakdown": {"rows": ""}})
        with self.assertRaises(AssertionError):
            guts.parse_claude({"seven_day_breakdown": {"rows": [{"display_name": None, "percent_of_limit": 4}]}})
        with self.assertRaises(AssertionError):
            guts.parse_claude({
                "limits": [],
                "weekly_scoped_shares": [{"limit_index": True, "used_percent_of_weekly": 5, "allowance_percent_of_weekly": 50}],
            })

    def test_limits_null_is_allowed(self):
        """Replicata: Claude payload has limits: null. Expectata: top-level windows still parse.
        Resultata if red: an account without model-scoped limits has no bar."""
        windows, _ = guts.parse_claude({"seven_day": {"utilization": 5.0, "utilization_precise": 5.0, "resets_at": None},
                                        "limits": None})
        self.assertEqual([(w.name, w.used_pct, w.resets_at) for w in windows], [("seven_day", 5.0, None)])

    def test_fable_requires_shared_week_and_half_allowance(self):
        """Replicata: Fable appears without its parent or with a different cap.
        Expectata: reject the inconsistent plan at the Claude reader boundary.
        Resultata if red: rendering fails for all providers or silently misstates the budget."""
        with self.assertRaises(AssertionError):
            guts.parse_claude({"limits": CLAUDE_FIXTURE["limits"]})
        with self.assertRaises(AssertionError):
            guts.parse_claude(dict(CLAUDE_FIXTURE, weekly_scoped_shares=[
                {"limit_index": 1, "used_percent_of_weekly": 18, "allowance_percent_of_weekly": 25},
            ]))

    def test_empty_resets_at_fails_loudly(self):
        """Replicata: resets_at is empty string "". Expectata: ValueError, never leaked to renderer.
        Resultata if red: the row has no countdown and doesn't say why."""
        with self.assertRaises(ValueError):
            guts.parse_claude({"five_hour": {"utilization": 10, "utilization_precise": 10, "resets_at": ""}})

    def test_malformed_limits_and_scope_fail_loudly(self):
        """Replicata: limits is 0 or a limits entry has scope: "". Expectata: fails loudly
        instead of silently coercing falsy non-null values.
        Resultata if red: Fable's limit is left out without an error."""
        with self.assertRaises(AssertionError):
            guts.parse_claude({"limits": 0})
        with self.assertRaises(TypeError):
            guts.parse_claude({"limits": [{"group": "weekly", "percent": 5, "percent_precise": 5, "resets_at": None,
                                           "scope": ""}]})

    def test_empty_token_fails_loudly(self):
        """Replicata: Claude credentials have accessToken: None. Expectata: error card, no network call.
        Resultata if red: a request goes out without a login, and the row blames Claude's server."""
        h = Home(claude=False)
        h.write_login(".claude-personal", None, "Claude plan")
        def no_fetch(*a, **k):
            raise AssertionError("must not call the network with an empty token")
        with h.env(), mock.patch.object(guts, "fetch_json", no_fetch):
            c = guts.claude_card("Claude plan")
        self.assertTrue(c.error)
        self.assertNotIn("must not call", c.error)

    def test_each_login_has_its_own_card(self):
        """Replicata: HOME holds the logins made with CLAUDE_CONFIG_DIR=~/.claude-personal and
        ~/.claude-team, and the usage endpoint answers each token with its own plan.
        Expectata: the Claude plan card shows the personal login's week (58%) and the Claude Team card
        shows Team's (0.7%).
        Resultata if red: one account's numbers appear under both names, hiding the other account's quota."""
        with Home().env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            cards = {s: guts.readers()[s]() for s in ("Claude plan", "Claude Team")}
        self.assertEqual({s: (c.error, by_name(c)["seven_day"].used_pct) for s, c in cards.items()},
                         {"Claude plan": (None, 58.0), "Claude Team": (None, 0.7)})

    def test_missing_login_names_its_folder_and_spares_the_other(self):
        """Replicata: the personal login exists but ~/.claude-team holds none.
        Expectata: only the Claude Team card fails, and its error names the Team folder's credentials file.
        Resultata if red: one missing login blanks both Claude rows, or the error doesn't say which login to fix."""
        with Home(team=False).env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            plan, team = guts.readers()["Claude plan"](), guts.readers()["Claude Team"]()
        self.assertIsNone(plan.error)
        self.assertIn(os.path.join(".claude-team", ".credentials.json"), team.error)

    def test_login_of_another_organization_is_an_error_card(self):
        """Replicata: the personal folder's login belongs to the Team organization (the browser sign-in
        picked the wrong organization), and the usage endpoint answers its token with Team's plan.
        Expectata: the Claude plan card is an error with no windows. The Claude Team card reads Team's 0.7%.
        Resultata if red: Team's numbers appear under the personal plan's labels, as reported on Dec 16,
        when both accounts' non-Fable rows showed the same percentage."""
        h = Home(claude=False)
        h.write_login(".claude-personal", "FAKE-TEAM", "Claude Team")
        with h.env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            plan, team = guts.readers()["Claude plan"](), guts.readers()["Claude Team"]()
        self.assertTrue(plan.error)
        self.assertEqual(plan.windows, [])
        self.assertEqual((team.error, by_name(team)["seven_day"].used_pct), (None, 0.7))

    def test_login_goes_out_and_a_refusal_comes_back(self):
        """Replicata: ask a server for JSON with the right login, then with a wrong one.
        Expectata: its data, then an error with the status and the server's words.
        Resultata if red: every Claude row fails, or one whose login is refused doesn't say why."""
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                right = self.headers["Authorization"] == "Bearer right"
                self.send_response(200 if right else 401)
                self.end_headers()
                self.wfile.write(b'{"ok": 1}' if right else b"token expired")
        with serving(Handler) as url:
            self.assertEqual(guts.fetch_json(url, {"Authorization": "Bearer right"}), {"ok": 1})
            with self.assertRaisesRegex(RuntimeError, "401.*token expired"):
                guts.fetch_json(url, {"Authorization": "Bearer wrong"})

    def test_refusal_to_be_asked_so_often(self):
        """Replicata: ask a server that answers with 429, too many requests, and one that answers with 500.
        Expectata: both cards have the server's words. Only the first one is marked as throttled.
        Resultata if red: the page treats a wait of some minutes as a failure to look into, or a failure as a wait."""
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(int(self.path.strip("/")))
                self.end_headers()
                self.wfile.write(b"later")
        with serving(Handler) as url:
            cards = [guts.make_card("Claude plan", lambda: guts.fetch_json(f"{url.rstrip('/')}/{code}", {})) for code in (429, 500)]
        self.assertEqual([("later" in card.error, card.throttled) for card in cards], [(True, True), (True, False)])

    def test_keychain_items_are_the_ones_claude_code_made(self):
        """Replicata: on macOS, read the logins made with CLAUDE_CONFIG_DIR=/Users/dreeves/.claude-personal
        and /Users/dreeves/.claude-metu.
        Expectata: the Keychain items "Claude Code-credentials-b3dbe950" and "Claude Code-credentials-00d451fd",
        the names Claude Code 2.1.348 gave them on Dec 16. The suffix is the first 8 hex digits of the
        SHA-256 of the folder's exact path; with a trailing slash Claude Code finds no login.
        Resultata if red: a row reads the other account's login, VS Code's own, or finds no login at all."""
        items = []
        orgs = {"Claude Code-credentials-b3dbe950": guts.CLAUDE_LOGINS["Claude plan"].org,
                "Claude Code-credentials-00d451fd": guts.CLAUDE_LOGINS["Claude Team"].org}

        def security(cmd, **kwargs):
            assert cmd[:2] == ["security", "find-generic-password"], cmd
            items.append(cmd[cmd.index("-s") + 1])
            return SimpleNamespace(returncode=0, stdout=json.dumps(
                {"claudeAiOauth": {"accessToken": "FAKE-CLAUDE", "expiresAt": FRESH,
                                   "organizationUuid": orgs[items[-1]]}}))
        # The names depend on the paths of the real folders. The personal one has the same name in the samples.
        # Nothing is made there.
        real = {"Claude Team": dataclasses.replace(guts.CLAUDE_LOGINS["Claude Team"], config_dir=".claude-metu")}
        with mock.patch.dict(os.environ, {"HOME": "/Users/dreeves"}), mock.patch.object(guts, "login_folder", guts.home), \
                mock.patch.dict(guts.CLAUDE_LOGINS, real), \
                mock.patch("platform.system", return_value="Darwin"), \
                mock.patch.object(guts.subprocess, "run", security), \
                mock.patch.object(guts, "fetch_json", fake_fetch):
            cards = [guts.readers()[s]() for s in ("Claude plan", "Claude Team")]
        self.assertEqual([c.error for c in cards], [None, None])
        self.assertEqual(items, ["Claude Code-credentials-b3dbe950", "Claude Code-credentials-00d451fd"])

    def test_vs_code_login_is_never_read(self):
        """Replicata: `/` → Switch account in VS Code puts a Team login in Claude Code's default folder,
        ~/.claude, as on Dec 16. The dashboard's own two logins are as they were.
        Expectata: both cards read their own logins: the personal week at 58% and Team's at 0.7%.
        Resultata if red: switching accounts in VS Code blanks the personal rows or fills them with
        Team's numbers."""
        h = Home()
        h.write_login(".claude", "FAKE-TEAM", "Claude Team")
        with h.env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            cards = {s: guts.readers()[s]() for s in ("Claude plan", "Claude Team")}
        self.assertEqual({s: (c.error, by_name(c)["seven_day"].used_pct) for s, c in cards.items()},
                         {"Claude plan": (None, 58.0), "Claude Team": (None, 0.7)})

    def test_expired_login_is_refreshed_by_claude_code(self):
        """Replicata: the Team login's access token expired (they last 8 hours and nothing else uses this
        login). Claude Code is on PATH and, asked for usage, refreshes the login in its config folder.
        Expectata: the dashboard asks Claude Code once, with CLAUDE_CONFIG_DIR set to the Team folder,
        then reads Team's 0.7% with the new token. The personal login, still fresh, costs no run.
        Resultata if red: the Team rows turn into HTTP 401 errors 8 hours after their last refresh."""
        h = Home(team=False)
        h.write_login(".claude-team", "EXPIRED", "Claude Team", EXPIRED)
        exe = h.fake_claude({"accessToken": "FAKE-TEAM", "expiresAt": FRESH})
        with h.env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            cards = {s: guts.readers()[s]() for s in ("Claude plan", "Claude Team")}
            runs = h.claude_runs()
        self.assertEqual({s: (c.error, by_name(c)["seven_day"].used_pct) for s, c in cards.items()},
                         {"Claude plan": (None, 58.0), "Claude Team": (None, 0.7)})
        self.assertEqual(runs, [[exe, os.path.join(h.dir, ".claude-team")]])

    def test_login_claude_code_cannot_refresh_names_its_folder(self):
        """Replicata: the Team login expired and Claude Code, asked for usage, leaves it expired (the
        whole login has run out and needs a new browser sign-in).
        Expectata: only the Claude Team card fails, and its error names the Team folder's credentials file.
        Resultata if red: an HTTP 401 that doesn't say which login to sign in again, or both accounts' rows fail."""
        h = Home(team=False)
        h.write_login(".claude-team", "EXPIRED", "Claude Team", EXPIRED)
        h.fake_claude({})
        with h.env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            plan, team = guts.readers()["Claude plan"](), guts.readers()["Claude Team"]()
        self.assertIsNone(plan.error)
        self.assertEqual(team.windows, [])
        self.assertIn(os.path.join(".claude-team", ".credentials.json"), team.error)

    def test_claude_code_is_found_in_its_vs_code_extension(self):
        """Replicata: `claude` is not on PATH, as on the machine this runs on. The VS Code extension
        folder holds versions 2.1.99 and 2.1.348 of Claude Code. The Team login has expired.
        Expectata: the dashboard asks version 2.1.348 to refresh it and reads Team's 0.7%.
        Resultata if red: with no `claude` on PATH an expired login is never refreshed, or a version left
        behind by an update runs."""
        h = Home(team=False)
        h.write_login(".claude-team", "EXPIRED", "Claude Team", EXPIRED)
        old, new = (h.fake_claude({"accessToken": "FAKE-TEAM", "expiresAt": FRESH}, os.path.join(
            ".vscode", "extensions", f"anthropic.claude-code-{v}-darwin-arm64", "resources", "native-binary"))
            for v in ("2.1.99", "2.1.348"))
        with h.env(), mock.patch.object(guts, "fetch_json", fake_fetch):
            team = guts.readers()["Claude Team"]()
            runs = h.claude_runs()
        self.assertEqual((team.error, by_name(team)["seven_day"].used_pct), (None, 0.7))
        self.assertEqual([exe for exe, _ in runs], [new])


class CodexQuals(unittest.TestCase):
    def test_windows_from_app_server_result(self):
        """Replicata: parse the Codex fixture. Expectata: primary and secondary windows named by
        their length in hours, duration_s populated, 5h marked burst.
        Resultata if red: the five-hour limit takes the place of the week, or a bar has no pace."""
        windows, _ = guts.parse_codex(CODEX_FIXTURE)
        self.assertEqual([(w.name, w.used_pct, w.duration_s, w.burst) for w in windows],
                         [("5h", 12.0, 300 * 60, True), ("168h", 44.0, 10080 * 60, False)])

    def test_codex_edge_cases_null_windows_and_strict_types(self):
        """Replicata: both windows null (API key login), non-positive windowDurationMins, or falsy
        non-null credits (0). Expectata: null windows return []; bad duration or credits fail loudly.
        Resultata if red: an account without limits is an error, or a reply that makes no sense isn't."""
        def reply(limits):
            limits = dict(limits, limitId="codex")
            return {"ordinaryUsageAllowed": True, "rateLimits": limits, "rateLimitsByLimitId": {"codex": limits},
                    "rateLimitResetCredits": None}

        w, _ = guts.parse_codex(reply({"primary": None, "secondary": None, "planType": None, "credits": None}))
        self.assertEqual(w, [])
        with self.assertRaises(AssertionError) as bad_duration:
            guts.parse_codex(reply({"primary": {"usedPercent": 1, "windowDurationMins": 0, "resetsAt": epoch(1)},
                                    "secondary": None, "planType": "pro", "credits": None}))
        self.assertIn("windowDurationMins", str(bad_duration.exception))
        with self.assertRaises(AssertionError) as bad_credits:
            guts.parse_codex(reply({"primary": None, "secondary": None, "planType": "pro", "credits": 0}))
        self.assertIn("credits", str(bad_credits.exception))

    def test_limit_other_than_codex_fails_loudly(self):
        """Replicata: the account has no limit named "codex", so the app-server's single-limit view holds its
        first other limit, "codex_other" at 5%. (codex 0.177.3 fills that view with the "codex" limit, or
        else with the first limit it has.) Then the same view beside a map of limits that does have "codex".
        Expectata: the read fails and names the limit.
        Resultata if red: another limit's 5% shows under the Codex label."""
        limits = CODEX_FIXTURE["rateLimits"]
        other = dict(limits, limitId="codex_other", secondary=dict(limits["secondary"], usedPercent=5))
        for by_id in ({"codex_other": other}, {"codex": limits}):
            with self.subTest(by_id=list(by_id)), self.assertRaises(AssertionError) as ctx:
                guts.parse_codex(dict(CODEX_FIXTURE, rateLimits=other, rateLimitsByLimitId=by_id))
            self.assertIn("codex_other", str(ctx.exception))

    def test_second_codex_limit_fails_loudly(self):
        """Replicata: beside "codex", Codex reports a second metered limit, "codex_other", which the
        dashboard has no bar for.
        Expectata: the read fails and names the extra limit.
        Resultata if red: a quota can run out without ever appearing on the dashboard."""
        limits = CODEX_FIXTURE["rateLimits"]
        with self.assertRaises(AssertionError) as ctx:
            guts.parse_codex(dict(CODEX_FIXTURE, rateLimitsByLimitId={"codex": limits, "codex_other": limits}))
        self.assertIn("codex_other", str(ctx.exception))

    def test_block_reason_without_a_block_is_an_error_card(self):
        """Replicata: Codex names a reason usage is blocked (the workspace owner's credits are depleted, or a spending
        cap is reached) while saying ordinary usage is allowed, and again while not saying either way. A third time it
        names the reason and says usage is not allowed.
        Expectata: the first two are error cards that carry the reason. The third reads normally.
        Resultata if red: the bar looks usable while Codex refuses work."""
        for field, reason in (("rateLimitReachedType", "workspace_owner_credits_depleted"), ("spendControlReached", True)):
            limits = dict(CODEX_FIXTURE["rateLimits"], **{field: reason})
            cards = {}
            for allowed in (True, None, False):
                data = dict(CODEX_FIXTURE, ordinaryUsageAllowed=allowed, rateLimits=limits,
                            rateLimitsByLimitId={"codex": limits})
                h = Home(codex=False)
                h.fake_codex({".codex-personal": codex_reply("OpenAI Codex", data)})
                with h.env():
                    cards[allowed] = guts.codex_card("OpenAI Codex")
            with self.subTest(field=field):
                for allowed in (True, None):
                    self.assertEqual(cards[allowed].windows, [], allowed)
                    self.assertIn(f"{field} {reason!r}", cards[allowed].error)
                self.assertEqual((cards[False].error, by_name(cards[False])["168h"].used_pct), (None, 44))

    def test_fake_app_server_end_to_end(self):
        """Replicata: a fake `codex app-server` on PATH. Expectata: the card shows its windows and no error.
        Resultata if red: no Codex account can be read."""
        with Home().env():
            c = guts.codex_card("OpenAI Codex")
        self.assertIsNone(c.error)
        self.assertEqual(by_name(c)["168h"].used_pct, 44)

    def test_each_codex_login_has_its_own_card(self):
        """Replicata: HOME holds the logins made with CODEX_HOME=~/.codex-personal and ~/.codex-team, and
        `codex app-server` answers from each folder with that account's limits.
        Expectata: the OpenAI Codex card shows the personal login's week (44%) and the Codex Team card
        shows Team's (7%).
        Resultata if red: one account's numbers appear under both names, hiding the other account's quota."""
        with Home().env():
            cards = {s: guts.readers()[s]() for s in ("OpenAI Codex", "Codex Team")}
        self.assertEqual({s: (c.error, by_name(c)["168h"].used_pct) for s, c in cards.items()},
                         {"OpenAI Codex": (None, 44), "Codex Team": (None, 7)})

    def test_codex_default_folder_is_never_read(self):
        """Replicata: signing in to Team in the Codex CLI, its VS Code extension or the ChatGPT app puts a
        Team login in Codex's default folder, ~/.codex. The dashboard's own two folders are as before.
        Expectata: each card starts `codex` with its own folder as CODEX_HOME, and the personal card still
        shows the personal week (44%).
        Resultata if red: the personal bar follows whichever account Codex was last signed in to, the bug
        reported for Claude on Dec 16."""
        h = Home(codex=False)
        h.fake_codex({".codex": codex_reply("Codex Team", CODEX_TEAM_FIXTURE),
                      ".codex-personal": codex_reply("OpenAI Codex", CODEX_FIXTURE),
                      ".codex-team": codex_reply("Codex Team", CODEX_TEAM_FIXTURE)})
        with h.env():
            own, team = guts.readers()["OpenAI Codex"](), guts.readers()["Codex Team"]()
            runs = h.codex_runs()
        self.assertEqual(runs, [".codex-personal", ".codex-team"])
        self.assertEqual([(c.error, by_name(c)["168h"].used_pct) for c in (own, team)], [(None, 44), (None, 7)])

    def test_codex_login_of_another_account_is_an_error_card(self):
        """Replicata: the personal folder's login belongs to the Team account (the browser sign-in picked
        the wrong one), so its app-server answers with Team's limits and Team's account id.
        Expectata: the OpenAI Codex card is an error with no windows, and the error names the folder to
        sign in to again. The Codex Team card reads Team's 7%.
        Resultata if red: Team's numbers appear under the personal bar's label."""
        h = Home(codex=False)
        team = codex_reply("Codex Team", CODEX_TEAM_FIXTURE)
        h.fake_codex({".codex-personal": team, ".codex-team": team})
        with h.env():
            own, other = guts.readers()["OpenAI Codex"](), guts.readers()["Codex Team"]()
        self.assertEqual(own.windows, [])
        self.assertIn(os.path.join(h.dir, ".codex-personal"), own.error)
        self.assertEqual((other.error, by_name(other)["168h"].used_pct), (None, 7))

    def test_missing_codex_login_folder_is_named_and_spares_the_other(self):
        """Replicata: ~/.codex-personal holds a login but ~/.codex-team was never made.
        Expectata: only the Codex Team card fails, and its error names the missing folder.
        Resultata if red: one missing login blanks both Codex rows, or the error (codex refuses to start in a
        folder that doesn't exist, and doesn't say why) leaves open which login to make."""
        h = Home(codex=False)
        h.fake_codex({".codex-personal": codex_reply("OpenAI Codex", CODEX_FIXTURE)})
        with h.env():
            own, team = guts.readers()["OpenAI Codex"](), guts.readers()["Codex Team"]()
        self.assertIsNone(own.error)
        self.assertEqual(team.windows, [])
        self.assertIn(os.path.join(h.dir, ".codex-team"), team.error)

    def test_signed_out_codex_folder_is_named_with_the_app_servers_words(self):
        """Replicata: ~/.codex-team exists but holds no login, so its app-server refuses the rate-limits
        question the way codex 0.177.3 did on Dec 16: error -32600, "codex account authentication required
        to read rate limits".
        Expectata: only the Codex Team card fails. Its error carries the app-server's words and names the
        folder to sign in to.
        Resultata if red: the error doesn't say which of the two logins has lapsed."""
        said = "codex account authentication required to read rate limits"
        h = Home(codex=False)
        h.fake_codex({".codex-personal": codex_reply("OpenAI Codex", CODEX_FIXTURE),
                      ".codex-team": {"error": {"code": -32600, "message": said}}})
        with h.env():
            own, team = guts.readers()["OpenAI Codex"](), guts.readers()["Codex Team"]()
        self.assertIsNone(own.error)
        self.assertEqual(team.windows, [])
        self.assertIn(said, team.error)
        self.assertIn(os.path.join(h.dir, ".codex-team"), team.error)

    def test_no_silent_fallback_to_session_logs(self):
        """Replicata: no codex on PATH, but an old session log with rate limits exists.
        Expectata: an error card, not numbers from the stale log.
        Resultata if red: an old number passes for today's."""
        h = Home(codex=False)
        d = os.path.join(h.dir, ".codex", "sessions", "2026", "12", "11")
        os.makedirs(d)
        with open(os.path.join(d, "rollout-x.jsonl"), "w") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 9.0, "window_minutes": 300, "resets_at": epoch(1)}}}}) + "\n")
        with h.env():
            c = guts.codex_card("OpenAI Codex")
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_early_exit_fails_immediately_without_resource_warnings(self):
        """Replicata: codex exits 1 immediately. Expectata: error card well before CODEX_TIMEOUT_S,
        and no unclosed-pipe ResourceWarning.
        Resultata if red: a refresh hangs for a minute when Codex can't start, or leaks a pipe each time."""
        h = Home(codex=False)
        h.codex_script("#!/bin/sh\nexit 1\n")
        with warnings.catch_warnings(record=True) as caught, h.env(), mock.patch.object(guts, "CODEX_TIMEOUT_S", 5):
            warnings.simplefilter("always", ResourceWarning)
            t0 = time.monotonic()
            c = guts.codex_card("OpenAI Codex")
            elapsed = time.monotonic() - t0
            gc.collect()
        self.assertIn(guts.L["codex_eof"], c.error)
        self.assertLess(elapsed, 3.0)
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

    def test_app_servers_own_words_reach_the_error(self):
        """Replicata: codex quits before replying and says why on stderr, as codex 0.177.3 did on Dec 17 when
        given a feature flag it didn't know: "Error: Unknown feature flag: ...", exit code 1.
        Expectata: the card's error carries codex's words.
        Resultata if red: the error says only that the app-server quit without replying, not why. A Codex
        update that drops a flag the dashboard passes would fail both Codex rows with no explanation."""
        said = "Error: Unknown feature flag: remote_plugin"
        h = Home(codex=False)
        h.codex_script(f"#!/bin/sh\necho '{said}' >&2\nexit 1\n")
        with h.env():
            c = guts.codex_card("OpenAI Codex")
        self.assertEqual(c.windows, [])
        self.assertIn(said, c.error)

    def test_app_server_that_stops_listening_is_quoted(self):
        """Replicata: codex answers the first message, then says what is wrong on stderr and takes no more questions.
        Expectata: the card's error carries codex's words.
        Resultata if red: it says only "Broken pipe"."""
        said = "Error: config.toml: unknown key"
        h = Home(codex=False)
        h.codex_script(f"""#!/bin/sh
read hello
echo '{said}' >&2
exec 0<&-
echo '{{"id": 0, "result": {{}}}}'
exec sleep 5
""")
        with h.env():
            c = guts.codex_card("OpenAI Codex")
        self.assertIn(said, c.error)

    def test_launcher_whose_child_holds_the_pipes_still_returns(self):
        """Replicata: `codex` on PATH is a launcher that runs the app-server as a child sharing its stdin and
        stdout, as npm's Node launcher for Codex does. Ending the read kills the launcher but not the child.
        Expectata: the card comes back at once with the child's numbers.
        Resultata if red: the read never returns. The server reads under its lock, so the whole dashboard
        freezes."""
        h = Home()
        child = os.path.join(h.bin, "codex-child")
        os.replace(os.path.join(h.bin, "codex"), child)
        h._write_bin("codex", f'#!/bin/sh\n"{child}" "$@"\n')
        cards = []
        with h.env():
            reading = threading.Thread(target=lambda: cards.append(guts.codex_card("OpenAI Codex")), daemon=True)
            reading.start()
            reading.join(timeout=10)
        self.assertFalse(reading.is_alive(), "the read is still waiting on the app-server's child")
        [c] = cards
        self.assertEqual((c.error, by_name(c)["168h"].used_pct), (None, 44))

    def test_reply_without_an_account_id_is_an_error_card(self):
        """Replicata: the personal folder's app-server answers with `accountId: null`. The protocol marks the
        field optional ("when supplied by the backend"), and codex 0.177.3 passes an absent one on as null.
        Expectata: the OpenAI Codex card is an error that names the folder, with no windows.
        Resultata if red: numbers appear with nothing saying whose they are, e.g. after a change that lets a
        missing account id stand for the expected one."""
        h = Home(codex=False)
        h.fake_codex({".codex-personal": {"result": dict(CODEX_FIXTURE, accountId=None)}})
        with h.env():
            c = guts.codex_card("OpenAI Codex")
        self.assertEqual(c.windows, [])
        self.assertIn(os.path.join(h.dir, ".codex-personal"), c.error)

    def test_ignores_server_request_and_bool_id(self):
        """Replicata: server sends a JSON-RPC request with id=1 and a response with id=True before
        the real id=1 response. Expectata: both skipped, real response parsed.
        Resultata if red: the row shows an error although Codex answered."""
        script = (
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    m = json.loads(line)\n"
            "    if m.get('method') == 'initialize':\n"
            "        print(json.dumps({'id': m['id'], 'result': {}}), flush=True)\n"
            "    if m.get('method') == 'account/rateLimits/read':\n"
            "        print(json.dumps({'id': 1, 'method': 'server/ping', 'params': {}}), flush=True)\n"
            "        print(json.dumps({'id': True, 'result': {'wrong': 1}}), flush=True)\n"
            f"        print(json.dumps(dict({codex_reply('OpenAI Codex', CODEX_FIXTURE)!r}, id=1)), flush=True)\n"
            "    if m.get('method') == 'account/usage/read':\n"
            "        print(json.dumps({'id': m['id'], 'result': {'summary': {'lifetimeTokens': None}, "
            "'dailyUsageBuckets': None}}), flush=True)\n"
        )
        h = Home(codex=False)
        h.codex_script(script)
        with h.env():
            c = guts.codex_card("OpenAI Codex")
        self.assertIsNone(c.error)
        self.assertEqual(by_name(c)["168h"].used_pct, 44)

    def test_timeout_under_notification_burst(self):
        """Replicata: codex floods notifications past CODEX_TIMEOUT_S, then sends a late reply.
        Expectata: TimeoutError, not the late reply.
        Resultata if red: a Codex that never gets to the point blocks the refresh for good."""
        script = (
            f"#!{sys.executable}\n"
            "import json, sys, time\n"
            "chunk = (json.dumps({'method': 'notify', 'params': {}}) + '\\n') * 500\n"
            "for line in sys.stdin:\n"
            "    m = json.loads(line)\n"
            "    if m.get('method') == 'initialize':\n"
            "        print(json.dumps({'id': m['id'], 'result': {}}), flush=True)\n"
            "    if m.get('method') == 'account/rateLimits/read':\n"
            "        end = time.monotonic() + 0.5\n"
            "        while time.monotonic() < end:\n"
            "            sys.stdout.write(chunk)\n"
            "            sys.stdout.flush()\n"
            f"        print(json.dumps(dict({codex_reply('OpenAI Codex', CODEX_FIXTURE)!r}, id=1)), flush=True)\n"
        )
        h = Home(codex=False)
        h.codex_script(script)
        with h.env(), mock.patch.object(guts, "CODEX_TIMEOUT_S", 0.2):
            c = guts.codex_card("OpenAI Codex")
        self.assertIsNotNone(c.error)
        self.assertIn("TimeoutError", c.error)


class AntigravityQuals(unittest.TestCase):
    def test_parses_gemini_and_claude_gpt_groups(self):
        """Replicata: parse agy usage --json fixture with Gemini Models and Claude and GPT models.
        Expectata: 4 windows (weekly + 5h for each group), used = 100*(1-remaining), 5h marked burst.
        Resultata if red: a bar shows what is left as if it were used, or a five-hour limit counts as a week."""
        windows, _ = guts.parse_antigravity(AGY_FIXTURE)
        w = {x.name: x for x in windows}
        self.assertEqual(list(w.keys()), [
            "Gemini Models weekly", "Gemini Models 5h",
            "Claude and GPT models weekly", "Claude and GPT models 5h",
        ])
        self.assertAlmostEqual(w["Gemini Models weekly"].used_pct, 75.0)
        self.assertFalse(w["Gemini Models weekly"].burst)
        self.assertEqual(w["Gemini Models weekly"].duration_s, 168 * 3600)
        self.assertAlmostEqual(w["Gemini Models 5h"].used_pct, 10.0)
        self.assertTrue(w["Gemini Models 5h"].burst)
        self.assertEqual(w["Gemini Models 5h"].duration_s, 5 * 3600)
        self.assertAlmostEqual(w["Claude and GPT models weekly"].used_pct, 30.0)
        self.assertFalse(w["Claude and GPT models weekly"].burst)

    def test_fake_agy_end_to_end(self):
        """Replicata: fake `agy` on PATH. Expectata: Antigravity card succeeds with 4 windows.
        Resultata if red: neither Antigravity row can be read."""
        with Home().env():
            c = guts.antigravity_card()
        self.assertIsNone(c.error)
        self.assertEqual(len(c.windows), 4)
        self.assertAlmostEqual(by_name(c)["Claude and GPT models weekly"].used_pct, 30.0)

    def test_non_success_status_fails_loudly(self):
        """Replicata: agy returns status != SUCCESS. Expectata: AssertionError.
        Resultata if red: the numbers of a failed run pass for a reading."""
        with self.assertRaises(AssertionError):
            guts.parse_antigravity({"status": "ERROR", "command": {"data": {"groups": []}}})

    def test_missing_agy_is_error_card(self):
        """Replicata: no agy on PATH or ~/.gemini/bin. Expectata: error card with no windows.
        Resultata if red: the rows don't say that the program is missing."""
        with Home(agy=False).env():
            c = guts.antigravity_card()
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_missing_fraction_and_null_reset_time_preserved(self):
        """Replicata: agy bucket has no remaining_fraction and reset_time: None.
        Expectata: window kept with used_pct=None, resets_at=None (grayed, not hidden).
        Resultata if red: a bar disappears."""
        payload = {"status": "SUCCESS", "command": {"data": {"groups": [{
            "name": "G", "description": "desc",
            "buckets": [{"id": "b", "window": "5h", "reset_time": None}],
        }]}}}
        windows, _ = guts.parse_antigravity(payload)
        self.assertEqual(len(windows), 1)
        self.assertIsNone(windows[0].used_pct)
        self.assertIsNone(windows[0].resets_at)

    def test_missing_fraction_leaves_the_countdown(self):
        """Replicata: agy gives the reset time of a week, two days away, but no remaining_fraction.
        Expectata: the row has a — for the percentage and counts down to the reset.
        Resultata if red: a reset that is known is hidden because the percentage isn't."""
        payload = {"status": "SUCCESS", "command": {"data": {"groups": [{
            "name": "Gemini Models", "buckets": [{"window": "weekly", "reset_time": iso(48)}]}]}}}
        page = guts.html_page([guts.Card("Antigravity", guts.parse_antigravity(payload)[0], NOW)], at=NOW)
        [row] = OutputQuals.rows(browser_dom(page, NOW)).values()
        self.assertEqual([re.sub("<[^>]+>", "", label) for label in re.findall(r'class="(?:pct|reset)"[^>]*>(.*?)</span>', row)],
                         ["—", "2d 0h 0m 0s".replace(" ", "\u2009\u2007")])


class CopilotQuals(unittest.TestCase):
    def test_parses_premium_interactions_and_month_duration(self):
        """Replicata: parse live-shaped copilot_internal/user fixture.
        Expectata: premium_interactions window (0.6% used, 31d duration for Dec->Jan 1, not burst),
        unlimited chat/completions excluded, and as_of taken from timestamp_utc.
        Resultata if red: the bar shows what is left as if it were used, an unlimited quota gets a bar, or an
        old snapshot looks new."""
        windows, as_of = guts.parse_copilot(COPILOT_FIXTURE)
        self.assertEqual(len(windows), 1)
        w = windows[0]
        self.assertEqual(w.name, "premium_interactions")
        self.assertAlmostEqual(w.used_pct, 0.6)
        self.assertEqual(w.duration_s, guts.month_duration_s(COPILOT_RESET))
        self.assertFalse(w.burst)
        self.assertEqual(as_of, NOW)

    def test_month_duration_utc_dst_and_leap_year(self):
        """Replicata: month_duration_s across leap Feb, non-leap Feb, DST ZoneInfo, non-UTC offset
        representing UTC day 1, and non-day-1. Expectata: exact UTC calendar month durations.
        Resultata if red: Copilot's pace is off in some months or time zones."""
        from zoneinfo import ZoneInfo
        self.assertEqual(guts.month_duration_s(dt.datetime(2028, 3, 1, 0, 0, tzinfo=UTC)), 29 * 86400)
        self.assertEqual(guts.month_duration_s(dt.datetime(2027, 3, 1, 0, 0, tzinfo=UTC)), 28 * 86400)
        # Apr 1 in America/Los_Angeles (PDT, UTC-7) -> 2027-04-01T07:00Z (day 1 UTC); Mar has 31 days in UTC.
        la = ZoneInfo("America/Los_Angeles")
        self.assertEqual(guts.month_duration_s(dt.datetime(2027, 4, 1, 0, 0, tzinfo=la)), 31 * 86400)
        # 2026-12-31T16:00-08:00 == 2027-01-01T00:00Z (day 1 UTC) -> Dec has 31 days.
        self.assertEqual(guts.month_duration_s(dt.datetime(2026, 12, 31, 16, 0, tzinfo=la)), 31 * 86400)
        self.assertIsNone(guts.month_duration_s(dt.datetime(2027, 1, 15, 0, 0, tzinfo=UTC)))

    def test_non_bool_unlimited_fails_loudly(self):
        """Replicata: copilot snapshot has unlimited: 'false' (string). Expectata: AssertionError.
        Resultata if red: the text 'false' counts as true, and the quota has no bar."""
        bad = {
            "quota_reset_date_utc": "2027-01-01T00:00:00Z",
            "quota_snapshots": {"premium_interactions": {"unlimited": "false", "percent_remaining": 50,
                                                         "entitlement": 100, "remaining": 50}},
        }
        with self.assertRaises(AssertionError):
            guts.parse_copilot(bad)

    def test_fake_gh_end_to_end(self):
        """Replicata: fake `gh` on PATH. Expectata: GitHub Copilot card succeeds.
        Resultata if red: Copilot can't be read."""
        with Home().env():
            c = guts.copilot_card()
        self.assertIsNone(c.error)
        self.assertAlmostEqual(by_name(c)["premium_interactions"].used_pct, 0.6)

    def test_missing_gh_is_error_card(self):
        """Replicata: no gh on PATH. Expectata: error card.
        Resultata if red: the row doesn't say that the program is missing."""
        with Home(gh=False).env():
            c = guts.copilot_card()
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_nonzero_gh_exit_is_error_card(self):
        """Replicata: gh exits 1 with stderr. Expectata: error card containing stderr.
        Resultata if red: the row doesn't say why gh failed, for instance that it is signed out."""
        h = Home(gh=False)
        h._write_bin("gh", "#!/bin/sh\necho 'not logged in' >&2\nexit 1\n")
        with h.env():
            c = guts.copilot_card()
        self.assertIn("not logged in", c.error)
        self.assertEqual(c.windows, [])

    def test_long_gh_error_is_cut(self):
        """Replicata: gh exits 1 after 10,000 characters on stderr, or on stdout.
        Expectata: an error card with the first few hundred of them.
        Resultata if red: a failing tool's whole output fills the row's error banner."""
        for stream in ("stderr", "stdout"):
            with self.subTest(stream=stream):
                h = Home(gh=False)
                h._write_bin("gh", f"#!{sys.executable}\nimport sys\nsys.{stream}.write('x' * 10000)\nsys.exit(1)\n")
                with h.env():
                    c = guts.copilot_card()
                self.assertIn("x" * 100, c.error)
                self.assertLess(len(c.error), 500)


class ReplyQuals(unittest.TestCase):
    """Replies that break the format each undocumented source has kept so far."""

    @staticmethod
    def claude(reply):
        with Home().env(), mock.patch.object(guts, "fetch_json", return_value=reply):
            return guts.claude_card("Claude plan")

    @staticmethod
    def codex(**odd):
        reply = codex_reply("OpenAI Codex", dict(CODEX_FIXTURE, **odd))["result"]
        with mock.patch.object(guts, "codex_rate_limits", return_value=(reply, guts.TokenUsage())):
            return guts.codex_card("OpenAI Codex")

    def test_reply_without_its_numbers_is_an_error(self):
        """Replicata: a provider's reply lacks something its row shows. Claude: the week, the Fable limit's
        share of it, the extra usage. Antigravity: every group, or a window kind of known length. Copilot:
        premium requests with a limit, their reset date, the time they were counted, the paid overage.
        Expectata: an error row that names what is missing.
        Resultata if red: a gray dash, or a made-up $0, share or age, and nothing anywhere says why."""
        def less(reply, key):
            return {k: v for k, v in reply.items() if k != key}

        def agy(*groups):
            with mock.patch.object(guts, "agy_usage", return_value={"status": "SUCCESS", "command": {"data": {"groups": groups}}}):
                return guts.antigravity_card()

        def copilot(premium, **reply):
            reply = {**COPILOT_FIXTURE, "quota_snapshots": {"premium_interactions": premium}, **reply}
            with mock.patch.object(guts, "copilot_usage", return_value={k: v for k, v in reply.items() if v is not None}):
                return guts.copilot_card()

        unscoped = {**CLAUDE_FIXTURE, "limits": []}
        premium = COPILOT_FIXTURE["quota_snapshots"]["premium_interactions"]
        for missing, card in [
                ("seven_day", self.claude(less(unscoped, "seven_day"))),
                ("seven_day", self.claude({**unscoped, "seven_day": None})),
                (guts.L["bad_split"], self.claude(less(CLAUDE_FIXTURE, "weekly_scoped_shares"))),
                ("extra_usage", self.claude(less(CLAUDE_FIXTURE, "extra_usage"))),
                ("groups", agy()),
                ("7d", agy({"name": "G", "buckets": [{"window": "7d", "remaining_fraction": .5, "reset_time": iso(9)}]})),
                ("quota_snapshots", copilot({**premium, "unlimited": True})),
                ("quota_reset_date_utc", copilot(premium, quota_reset_date_utc=None)),
                ("timestamp_utc", copilot(less(premium, "timestamp_utc"))),
                ("overage_count", copilot(less(premium, "overage_count")))]:
            with self.subTest(missing=missing):
                self.assertIn(missing, card.error or "")

    def test_error_names_the_odd_value(self):
        """Replicata: Claude says extra usage is enabled "perhaps", or an unnamed account's cached profile
        belongs to another organization. Codex says ordinary use is allowed "perhaps", lists its free resets
        as text, or dates two of them while counting one.
        Expectata: each row's error shows the value that was wrong.
        Resultata if red: the row says AssertionError and nothing else."""
        dated = [{"resetType": "codexRateLimits", "status": "available", "expiresAt": epoch(h)} for h in (5, 6)]
        nameless = dataclasses.replace(guts.CLAUDE_LOGINS["Claude plan"], short=None)
        h = Home()
        Path(h.dir, ".claude-personal", ".claude.json").write_text(json.dumps(
            {"oauthAccount": {"organizationUuid": "org-elsewhere", "organizationName": "Elsewhere"}}))
        with h.env(), mock.patch.object(guts, "fetch_json", return_value=CLAUDE_FIXTURE), \
                mock.patch.dict(guts.CLAUDE_LOGINS, {"Claude plan": nameless}):
            elsewhere = guts.claude_card("Claude plan")
        for odd, card in [
                ("perhaps", self.claude({**CLAUDE_FIXTURE, "extra_usage": {"is_enabled": "perhaps"}})),
                ("org-elsewhere", elsewhere),
                ("perhaps", self.codex(ordinaryUsageAllowed="perhaps")),
                ("tomorrow", self.codex(rateLimitResetCredits={"availableCount": 1, "credits": "tomorrow"})),
                (str(epoch(6)), self.codex(rateLimitResetCredits={"availableCount": 1, "credits": dated}))]:
            with self.subTest(odd=odd):
                self.assertIn(odd, card.error or "")

    def test_week_whose_clock_has_not_started(self):
        """Replicata: Gemini's and Codex's weeks run out at their resets. Since then each reading says 0% used
        and a reset one week after that very reading, or rather after the reply to it five seconds earlier. (Gemini did so
        on 195 polls in a row from Dec 20 on, Codex for 7 hours on Dec 19.) The other Antigravity models are also at 0%,
        but their reset stays put.
        Expectata: Gemini and Codex lead the list and count up since the reset they last ran out at, the
        longer wait first. The others count down to their reset.
        Resultata if red: the weeks nobody has started sit low in the list, always a full week from reset."""
        def agy(at, used, gemini, other):
            bucket = lambda used, reset: [{"window": "weekly", "remaining_fraction": 1 - used, "reset_time": reset.isoformat()}]
            return {"status": "SUCCESS", "command": {"data": {"groups": [
                {"name": "Gemini Models", "buckets": bucket(used, gemini)},
                {"name": "Claude and GPT models", "buckets": bucket(0, other)}]}}}

        def codex(used, reset):
            week = {"usedPercent": used, "windowDurationMins": 10080, "resetsAt": int(reset.timestamp())}
            limits = {**CODEX_FIXTURE["rateLimits"], "primary": None, "secondary": week}
            return codex_reply("OpenAI Codex", {**CODEX_FIXTURE, "rateLimits": limits, "rateLimitsByLimitId": {"codex": limits},
                                                "rateLimitResetCredits": None})["result"]
        hour, week = dt.timedelta(hours=1), dt.timedelta(days=7)
        ends = {"Gemini": NOW + hour, "Codex": NOW + 2 * hour, "Antigravity Opus/GPT": NOW + 100 * hour}
        with Home().env():
            for at in (NOW, NOW + 3 * hour, NOW + 4 * hour):
                over, later = at > NOW, at + week - dt.timedelta(seconds=5)
                replies = (agy(at, 0 if over else .9, later if over else ends["Gemini"], ends["Antigravity Opus/GPT"]),
                           codex(0 if over else 80, later if over else ends["Codex"]), guts.TokenUsage())
                with mock.patch.multiple(guts, now=lambda: at, agy_usage=lambda: replies[0], codex_rate_limits=lambda login: replies[1:]):
                    page = guts.draw_dashboard([guts.antigravity_card(), guts.codex_card("OpenAI Codex")])
        rows = OutputQuals.rows(page)
        clocks = {label: int(re.search(r'class="reset"[^>]*><time data-resets-at="(\d+)"', row)[1]) for label, row in rows.items()}
        self.assertEqual(list(clocks.items()), [(label, int(end.timestamp() * 1000)) for label, end in ends.items()])

    def test_week_that_has_just_started_counts_down(self):
        """Replicata: a week starts with its first use. Read it five seconds later: 1% used, and a reset almost a week away.
        Expectata: that is its reset. Resultata if red: a week that runs passes for one that nobody has started."""
        reset = NOW + dt.timedelta(days=7, seconds=-5)
        [week], _ = guts.rolling([guts.Window("168h", 1, reset, 7 * 86400)], NOW)
        self.assertEqual(week.resets_at, reset)


class DuetQuals(unittest.TestCase):
    def test_missing_file_is_an_error_card(self):
        """Replicata: no duet.json. Expectata: error card.
        Resultata if red: the row doesn't say that nobody has entered a number yet."""
        with Home().env():
            c = guts.duet_card()
        self.assertTrue(c.error)

    def test_set_duet_then_read(self):
        """Replicata: parse_duet_input('56.40/500'), format_duet_edit on sub-cent/3dp/tiny values,
        and set_duet(219, 500) then build the card. Expectata: exact parsed floats, lossless non-scientific
        edit strings, 43.8% used, edit_value '219/500', and as-of set.
        Resultata if red: the row shows something else than what was typed, or offers something else for the
        next edit."""
        self.assertEqual(guts.parse_duet_input("56.40/500"), (56.4, 500.0))
        self.assertEqual(guts.parse_duet_input(" 0 / 500 "), (0.0, 500.0))
        self.assertEqual(guts.format_duet_edit(56.4, 500.0), "56.4/500")
        self.assertEqual(guts.format_duet_edit(0.001, 0.001), "0.001/0.001")
        self.assertEqual(guts.format_duet_edit(12.345, 500.0), "12.345/500")
        self.assertEqual(guts.format_duet_edit(1e-5, 1.0), "0.00001/1")
        self.assertEqual(guts.format_duet_edit(-0.0, 500.0), "0/500")
        # Every formatted edit value must round-trip losslessly through parse_duet_input.
        for u, lim in ((0.0, 500.0), (56.4, 500.0), (0.001, 0.001), (12.345, 500.0), (1e-5, 1.0)):
            self.assertEqual(guts.parse_duet_input(guts.format_duet_edit(u, lim)), (u, lim))
        h = Home()
        with h.env():
            guts.set_duet(219, 500)
            c = guts.duet_card()
        self.assertIsNone(c.error)
        self.assertAlmostEqual(c.windows[0].used_pct, 43.8)
        self.assertEqual(c.windows[0].edit_value, "219/500")
        self.assertIsNotNone(c.as_of)

    def test_set_duet_requires_limit(self):
        """Replicata: parse_duet_input with missing limit, extra slash, empty string, signs,
        underscores, scientific notation, or non-ASCII digits. Expectata: refused with AssertionError.
        Resultata if red: a slip of the finger is saved as a number."""
        for bad in ("219", "1/2/3", "", "-0/500", "+5/+500", "1_000/500", "1e9/500", "١٢/٥٠٠"):
            with self.assertRaises(AssertionError, msg=bad):
                guts.parse_duet_input(bad)

    def test_corrupt_json_is_an_error_card(self):
        """Replicata: corrupt duet.json. Expectata: error card, not an unhandled crash.
        Resultata if red: one damaged file takes the whole dashboard down."""
        h = Home()
        with open(os.path.join(h.dir, "duet.json"), "w") as f:
            f.write("{broken")
        with h.env():
            c = guts.duet_card()
        self.assertIn("JSONDecodeError", c.error)
        self.assertEqual(c.windows, [])

    def test_as_of_uses_saved_updated_time(self):
        """Replicata: duet.json saved 48h ago. Expectata: card.as_of equals saved timestamp, not now().
        Resultata if red: a number typed two days ago looks fresh."""
        old = (NOW - dt.timedelta(hours=48)).replace(microsecond=0)
        with Home(duet={"used_usd": 100, "limit_usd": 500, "updated": old.isoformat()}).env():
            c = guts.duet_card()
        self.assertIsNone(c.error)
        self.assertEqual(c.as_of, old)

    def test_nonpositive_limit_refused_and_is_error_card(self):
        """Replicata: set_duet/duet_validate/parse_duet_input with limit <= 0, used < 0, overflow
        ratio (100*used/limit == inf), NaN, or duet.json with limit_usd 0. Expectata: fails loudly,
        normalizes -0.0 to +0.0, and duet_card returns a validation error card, not ZeroDivisionError.
        Resultata if red: an impossible budget is saved, or one in the file takes the dashboard down."""
        self.assertEqual(str(guts.duet_validate(-0.0, 500.0)[0]), "0.0")
        with Home().env(), self.assertRaises(AssertionError):
            guts.set_duet(10, 0)
        with Home().env(), self.assertRaises(AssertionError):
            guts.set_duet(-1, 500)
        with Home().env(), self.assertRaises(AssertionError):
            guts.set_duet(1e307, 1.0)
        with Home().env(), self.assertRaises(AssertionError):
            guts.set_duet(1.0, 1e-308)
        for bad in ("10/0", "-1/500", "nan/500", "inf/500", "1e307/1", "1/1e-308"):
            with self.assertRaises(AssertionError, msg=bad):
                guts.parse_duet_input(bad)
        with Home(duet={"used_usd": 10, "limit_usd": 0, "updated": NOW.isoformat()}).env():
            c = guts.duet_card()
        self.assertIn("AssertionError", c.error)
        self.assertNotIn("ZeroDivisionError", c.error)
        self.assertEqual(c.windows, [])


class OutputQuals(unittest.TestCase):
    @staticmethod
    def claude_card(service, total, fable):
        """One Claude login's weekly snapshot with a Fable limit, whole numbers rounded up from the precise ones."""
        payload = {
            "seven_day": {"utilization": math.ceil(total), "utilization_precise": total, "resets_at": iso(84)},
            "limits": [{"group": "weekly", "percent": math.ceil(fable), "percent_precise": fable,
                        "resets_at": iso(84), "scope": {"model": {"display_name": "Fable"}}}],
            "weekly_scoped_shares": [
                {"limit_index": 0, "used_percent_of_weekly": math.ceil(fable / 2), "allowance_percent_of_weekly": 50},
            ],
        }
        windows, _ = guts.parse_claude(payload)
        return guts.Card(service, windows, NOW)

    @staticmethod
    def service_rows(page, service):
        """The rows whose refresh button rereads `service`, keyed by label."""
        path = html.escape(guts.refresh_path(service))
        return {label: row for label, row in OutputQuals.rows(page).items() if f'data-refresh="{path}"' in row}

    def claude_rows(self, total, fable):
        """Render a weekly snapshot alongside Codex, all with the same pace tick.
        As in the live payloads of Dec 16, each whole-number percentage is the precise one rounded up."""
        claude = self.claude_card("Claude plan", total, fable)
        codex = guts.Card("OpenAI Codex", [
            guts.Window("168h", 6, NOW + dt.timedelta(hours=84), duration_s=7 * 86400),
        ], NOW)
        page = guts.html_page([claude, codex], at=NOW)
        self.assertEqual(by_name(claude)["seven_day"].used_pct, total)
        return self.rows(page)

    @staticmethod
    def rows(page):
        # The public page has no footer.
        body = re.split("<footer|</main>", page.split("<body>")[1])[0]
        return {re.search(r'</span>([^<]+)</span>', row)[1]: row
                for row in re.split(r'<div class="row(?=[ "])', body)[1:]}

    @staticmethod
    def fetched_ms(page):
        """The page's date, its oldest fetch, in epoch milliseconds."""
        return int(re.search(r'<main [^>]*data-fetched-at="(\d+)"', page)[1])

    def test_source_precision_at_the_same_usage(self):
        """Replicata: Codex, Gemini and Copilot each land on 49 percent.
        Expectata: the three labels reflect whole points, hundredths and tenths respectively.
        Resultata if red: one format invents precision or discards it on whole values."""
        cards = [
            guts.Card(service, [guts.Window(name, 49.0, None)], NOW)
            for service, name in [("OpenAI Codex", "168h"), ("Antigravity", "Gemini Models weekly"),
                                  ("GitHub Copilot", "premium_interactions")]
        ]
        rows = self.rows(guts.html_page(cards, at=NOW))
        self.assertIn(">49%<", rows["Codex"])
        self.assertIn(">49.00%<", rows["Gemini"])
        self.assertIn(">49.0%<", rows["Copilot"])

    def test_fractional_usage_and_near_exhaustion(self):
        """Replicata: Gemini has about 31.5931% left and the other pool has 0.004% left.
        Expectata: the fills match the labels and neither pool looks exhausted.
        Resultata if red: a lost hundredth or a false full bar."""
        groups = AGY_FIXTURE["command"]["data"]["groups"]
        data = {"groups": [dict(g, buckets=[dict(g["buckets"][0], remaining_fraction=rem)])
                           for g, rem in zip(groups, (0.3159310519695282, 0.00004), strict=True)]}
        windows, _ = guts.parse_antigravity({"status": "SUCCESS", "command": {"data": data}})
        rows = self.rows(guts.html_page([guts.Card("Antigravity", windows, NOW)], at=NOW))
        for label, pct in [("Gemini", "68.41%"), ("Antigravity Opus/GPT", "99.99%")]:
            self.assertIn(f">{pct}<", rows[label])
            self.assertIn(f'class="fill" style="width:{pct}"', rows[label])
            self.assertNotIn("is-exhausted", rows[label])

    def test_claude_separate_budgets_and_order(self):
        """Replicata: 9 weekly points spent, including 8 on Fable. Codex is at 6%.
        Expectata: non-Fable is at 1% of the week and Fable at 16% of its limit. Other models have what the whole week has
        left, 91%, so they rank after Codex with 94% and before Fable with 84%.
        Resultata if red: non-Fable ranks as if the 8 points that Fable has used were still there."""
        rows = self.claude_rows(9, 16)
        self.assertEqual(list(rows), ["Codex", NON_FABLE, "Claude Fable"])
        for model, pct in [(NON_FABLE, 1), ("Claude Fable", 16)]:
            self.assertIn(f'>{pct}.0%<', rows[model])
            self.assertIn(f'class="fill" style="width:{pct}.0%"', rows[model])
            self.assertIn('class="now" style="left:50.0%"', rows[model])

    def test_claude_budget_hints(self):
        """Replicata: 10% used overall, 16% of Fable used.
        Expectata: both labels reveal the weekly total, the two parts that it is made of, and what Fable's part is of its
        limit, with the tenths that Claude reports even where they are zero.
        Resultata if red: 16% of Fable's limit can be mistaken for 16% of the week, or 10.0% reads like a rounded 10%."""
        # The others have used 8.85% in the end, and half of a tenth can go either way.
        for total, fable, other_shares, fable_share in [(10, 16, [2], 8), (80, 40, [60], 20), (9, 0.3, [8.8, 8.9], 0.15)]:
            with self.subTest(total=total):
                rows = self.claude_rows(total, fable)
                for label in (NON_FABLE, "Claude Fable"):
                    title = re.search(r'class="name"[^>]*title="([^"]+)"', rows[label])
                    self.assertIsNotNone(title)
                    amounts = re.findall(r'(\d+(?:\.\d+)?)%', title[1])
                    self.assertIn(sorted(map(float, amounts)),
                                  [sorted([total, share, fable_share, 50, fable]) for share in other_shares])
                    self.assertEqual([n for n in amounts if "." not in n], ["50"])

    def test_claude_bars_use_the_precise_percentages(self):
        """Replicata: the live reading of Dec 16: the week at 37.4% and Fable at 36.7%, which the API's
        whole-number fields round up to 38% and 37%.
        Expectata: Fable shows 36.7% and non-Fable 37.4 − 36.7 / 2 = 19.05%, to the tenths that Claude gives.
        Resultata if red: the bars use the rounded-up whole numbers, which put non-Fable at 19.5%, or claim hundredths that
        nobody has read."""
        rows = self.claude_rows(37.4, 36.7)
        self.assertRegex(rows[NON_FABLE], r">19\.[01]%<")
        self.assertIn(">36.7%<", rows["Claude Fable"])

    def test_non_fable_use_is_never_below_zero(self):
        """Replicata: nothing but Fable has been used, 16.28% of its limit, which is 8.14% of the week. Claude rounds these to 16.3%
        and 8.1%.
        Expectata: non-Fable is at 0.0%.
        Resultata if red: it's at −0.1%."""
        self.assertIn(">0.0%<", self.claude_rows(8.1, 16.3)[NON_FABLE])

    def test_claude_without_a_fable_reading(self):
        """Replicata: Claude supplies just the shared weekly total.
        Expectata: the entire 10% is shown as one pool, distinct from either half.
        Resultata if red: all usage is attributed to non-Fable models."""
        windows, _ = guts.parse_claude({"seven_day": {"utilization": 10, "utilization_precise": 10, "resets_at": iso(84)},
                                        "limits": None})
        card = guts.Card("Claude plan", windows, NOW)
        [(label, row)] = self.rows(guts.html_page([card], at=NOW)).items()
        self.assertNotIn(label, self.claude_rows(10, 16))
        self.assertIn(">10.0%<", row)
        self.assertNotIn("50%", "".join(re.findall(r'title="([^"]+)"', row)))
        self.assertNotIn('class="fable-limit"', row)

    def test_each_claude_login_gets_its_own_split_bars(self):
        """Replicata: the personal plan has used 9% of its week and 16% of Fable; Team 20% and 30%.
        Expectata: two Team bars named apart from the personal plan's: non-Fable at 20 − 30 / 2 = 5.0%
        with the Fable bracket, and Fable at 30.0%. The personal bars stay at 1.0% and 16.0%.
        Resultata if red: Team's weekly total shows as its non-Fable use (20%), or Team's bars are missing
        or share the personal plan's names."""
        page = guts.html_page([self.claude_card("Claude plan", 9, 16), self.claude_card("Claude Team", 20, 30)], at=NOW)
        plan, team = self.service_rows(page, "Claude plan"), self.service_rows(page, "Claude Team")
        self.assertEqual(sorted(plan), sorted([NON_FABLE, "Claude Fable"]))
        self.assertEqual(len(team), 2)
        self.assertFalse(plan.keys() & team.keys())
        [other] = [row for row in team.values() if 'class="fable-limit"' in row]
        [fable] = [row for row in team.values() if 'class="fable-limit"' not in row]
        self.assertIn(">5.0%<", other)
        self.assertIn(">30.0%<", fable)
        self.assertIn(">1.0%<", plan[NON_FABLE])
        self.assertIn(">16.0%<", plan["Claude Fable"])

    def test_claude_login_keeps_its_own_names_when_failed_or_unsplit(self):
        """Replicata: Team's fetch fails; separately, Team reports a weekly total with no Fable limit.
        Expectata: the failure marks Team's two bars, named as when it succeeds; the lone total is one
        bar named apart from all four split bars.
        Resultata if red: a failed or unsplit Team bar borrows the personal plan's name or the bare
        service name, so it can't be told apart."""
        split = self.service_rows(guts.html_page([self.claude_card("Claude Team", 20, 30)], at=NOW), "Claude Team")
        failed = self.service_rows(guts.html_page([guts.Card("Claude Team", [], NOW, error="HTTP 401")], at=NOW),
                                   "Claude Team")
        self.assertEqual(sorted(failed), sorted(split))
        windows, _ = guts.parse_claude({"seven_day": {"utilization": 10, "utilization_precise": 10, "resets_at": iso(84)},
                                        "limits": None})
        plan, team = (self.service_rows(guts.html_page([guts.Card(s, windows, NOW)], at=NOW), s)
                      for s in ("Claude plan", "Claude Team"))
        self.assertEqual(len(team), 1)
        self.assertFalse(team.keys() & (split.keys() | plan.keys() | {NON_FABLE, "Claude Fable"}))

    @staticmethod
    def codex_week(service, used):
        """One Codex login's week, halfway through."""
        return guts.Card(service, [guts.Window("168h", used, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400)], NOW)

    def test_each_codex_login_gets_its_own_bar(self):
        """Replicata: the personal Codex week is 44% used and Team's 7%; separately, Team's read fails.
        Expectata: one bar per login, named apart, each with its own whole-number percentage. The failed
        read marks a bar of the same name as the successful one.
        Resultata if red: Team's bar is missing, shares the personal bar's name, or goes by its raw window
        name (168h), so the two accounts can't be told apart."""
        page = guts.html_page([self.codex_week("OpenAI Codex", 44), self.codex_week("Codex Team", 7)], at=NOW)
        own, team = self.service_rows(page, "OpenAI Codex"), self.service_rows(page, "Codex Team")
        self.assertEqual(list(own), ["Codex"])
        [(label, row)] = team.items()
        self.assertNotIn(label, {"Codex", "168h"})
        self.assertIn(">44%<", own["Codex"])
        self.assertIn(">7%<", row)
        failed = self.service_rows(guts.html_page([guts.Card("Codex Team", [], NOW, error="HTTP 401")], at=NOW),
                                   "Codex Team")
        self.assertEqual(list(failed), [label])

    def test_codex_accounts_keep_their_own_token_counts(self):
        """Replicata: compare two accounts with very different lifetime totals, one missing daily usage.
        Expectata: Team leads on quota pace, each token total stays attached to its own account.
        Resultata if red: one login inherits another's totals or a lifetime count becomes a quota."""
        own, team = self.codex_week("OpenAI Codex", 50), self.codex_week("Codex Team", 40)
        own.tokens = guts.TokenUsage(123456789, {NOW.date() - dt.timedelta(days=1): 12345,
                                                 NOW.date() - dt.timedelta(days=7): 30,
                                                 NOW.date() - dt.timedelta(days=8): 40, NOW.date(): 50})
        team.tokens = guts.TokenUsage(0, None)
        page = guts.html_page([own, team], at=NOW)
        [label] = self.service_rows(page, "Codex Team")
        self.assertEqual(list(self.rows(page)), [label, "Codex"])
        footer = page[page.index("<footer"):page.index("<script>")]
        counts = dict(re.findall(r'<tr[^>]*><th[^>]*>([^<]+)</th>(.*?)</tr>', footer))
        self.assertEqual(re.findall(r'<td[^>]*>(.*?)</td>', counts["Codex"]),
                         ["12,375", "123,456,789"])
        self.assertEqual(re.findall(r'<td[^>]*>([^<]+)</td>', counts[label]), ["—", "0"])

    def test_fable_boundary_only_on_non_fable(self):
        """Replicata: non-Fable is behind, on pace, at the limit, over it, or Fable is spent.
        Expectata: the orange boundary bracket appears only on non-Fable, with no projected time.
        Resultata if red: a made-up crossing time or a bracket on the wrong row."""
        for other, fable in [(0, 20), (40, 20), (50, 20), (100, 20), (120, 20), (80, 100)]:
            with self.subTest(other=other, fable=fable):
                rows = self.claude_rows((other + fable) / 2, fable)
                pink = rows[NON_FABLE]
                limit = re.search(r'<div class="fable-limit"[^>]*>', pink)
                self.assertIsNotNone(limit)
                self.assertNotRegex(limit[0], r'\d+:\d\d')
                for sibling in ("Claude Fable", "Codex"):
                    self.assertNotIn('class="fable-limit"', rows[sibling])

    def test_fable_bracket_always_explains_itself(self):
        """Replicata: non-Fable is behind pace, ahead of it, at its limit, past it, or Fable is spent.
        Expectata: the bracket's one hover text explains it, the same in every case.
        Resultata if red: in some states the bracket has no explanation, or a pace readout replaces it."""
        hint = f' title="{html.escape(guts.L["fable_limit"])}"'
        for other, fable in [(0, 20), (80, 20), (100, 20), (120, 20), (80, 100)]:
            with self.subTest(other=other, fable=fable):
                pink = self.claude_rows((other + fable) / 2, fable)[NON_FABLE]
                self.assertEqual(re.findall(r'<div class="fable-limit"([^>]*)>', pink), [hint])

    def test_non_fable_at_budget_and_beyond(self):
        """Replicata: Fable has spent 20 points of the week and other models have spent 50, then 60.
        Expectata: the pink bar shows 50%, then 60%, and still counts as usable, because the week has something left. Beyond
        50% it takes quota from Fable, 20% of Fable's limit in the end, while Fable's orange bar still shows only the 40%
        that Fable has used.
        Resultata if red: lost quota disappears from math or counts as orange usage, or the pink row looks used up while
        its models still answer."""
        for total, lost in [(70, 0), (80, 20)]:
            with self.subTest(total=total):
                card = guts.dashboard_card(self.claude_card("Claude plan", total, 40))
                self.assertEqual({w.name: w.lost_pct for w in card.windows}, {"seven_day": 20, "Fable weekly": lost})
                rows = self.claude_rows(total, 40)
                pink, orange = rows[NON_FABLE], rows["Claude Fable"]
                self.assertIn(f'>{total - 20}.0%<', pink)
                self.assertNotIn('is-exhausted', pink)
                self.assertNotIn('is-exhausted', orange)
                self.assertIn('>40.0%<', orange)
                self.assertIn('class="fill" style="width:40.0%"', orange)

    def test_no_fable_left_when_shared_quota_runs_out(self):
        """Replicata: the last weekly point goes to a non-Fable model with Fable only 4% used.
        Expectata: Fable falls behind usable Codex, exhausted with 4% orange use and 96% lost_pct.
        Resultata if red: an unavailable model is the first recommendation."""
        card = guts.dashboard_card(self.claude_card("Claude plan", 100, 4))
        self.assertEqual(guts.fable_window(card).lost_pct, 96.0)
        rows = self.claude_rows(100, 4)
        self.assertEqual(next(iter(rows)), "Codex")
        self.assertIn('is-exhausted', rows[NON_FABLE])
        self.assertIn('is-exhausted', rows["Claude Fable"])
        self.assertIn('>4.0%<', rows["Claude Fable"])

    def test_fractional_fable_at_exhaustion(self):
        """Replicata: Fable has used 0.3% of its half when Claude runs out.
        Expectata: 99.7% lost_pct and no available Fable.
        Resultata if red: subtraction leaves a tiny positive balance and ranks Fable first."""
        card = guts.dashboard_card(self.claude_card("Claude plan", 100, 0.3))
        self.assertAlmostEqual(guts.fable_window(card).lost_pct, 99.7)
        rows = self.claude_rows(100, 0.3)
        self.assertIn('is-exhausted', rows["Claude Fable"])
        self.assertIn('>0.3%<', rows["Claude Fable"])

    def test_paths_live_in_project_directory(self):
        """Replicata: query data_dir and duet_path unpatched.
        Expectata: both are beside guts.py, not under ~/.config/usage-dashboard.
        Resultata if red: the history and the Duet entry are written where nobody looks for them."""
        app, proj = SimpleNamespace(**runpy.run_path(guts.SOURCE)), os.path.dirname(guts.SOURCE)
        self.assertEqual(app.data_dir(), proj)
        self.assertEqual(app.duet_path(), os.path.join(proj, "duet.json"))

    def test_priority_includes_long_windows_and_excludes_burst(self):
        """Replicata: compute priority_rows across all 5 services.
        Expectata: ordered by required pace, fastest first; excludes 5h burst caps;
        includes both Claude seven_day and Fable weekly, plus both Antigravity weekly groups;
        puts Duet (no resets_at) in unranked.
        Resultata if red: the top row isn't the quota most in danger of going to waste."""
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        c_claude = guts.Card("Claude plan", [
            guts.Window("five_hour", 0.0, at + dt.timedelta(hours=1), duration_s=5 * 3600, burst=True),
            guts.Window("seven_day", 10.0, at + dt.timedelta(days=5), duration_s=7 * 86400),  # elapsed 28.6%, gap +18.6%
            guts.Window("Fable weekly", 50.0, at + dt.timedelta(days=5), duration_s=7 * 86400),  # gap -21.4%
        ], at)
        c_agy = guts.Card("Antigravity", [
            guts.Window("Gemini Models weekly", 95.0, at + dt.timedelta(days=1), duration_s=7 * 86400),  # elapsed 85.7%, gap -9.3%
            guts.Window("Claude and GPT models weekly", 20.0, at + dt.timedelta(days=1), duration_s=7 * 86400),  # gap +65.7%
            guts.Window("Gemini Models 5h", 0.0, at + dt.timedelta(hours=1), duration_s=5 * 3600, burst=True),
        ], at)
        c_duet = guts.Card("Claude Duet", [
            guts.Window("credit", 44.0, None),
        ], at)
        ranked, unranked = guts.priority_rows([c_claude, c_agy, c_duet], at)
        names = [(r.card.service, r.window.name) for r in ranked]
        self.assertCountEqual(names, [
            ("Antigravity", "Claude and GPT models weekly"),
            ("Claude plan", "seven_day"),
            ("Antigravity", "Gemini Models weekly"),
            ("Claude plan", "Fable weekly"),
        ])
        rates = [guts.urgency(r.window, at) for r in ranked]
        self.assertEqual(rates, sorted(rates, reverse=True))
        self.assertEqual([(c.service, w.name) for c, w in unranked], [("Claude Duet", "credit")])

    def test_deadline_pressure(self):
        """Replicata: 10% left in the last 1% of a month vs 70% left halfway through a week.
        Expectata: the imminent 10× deadline (33.3/d urgency) outranks the 1.4× one (0.4/d).
        Resultata if red: a larger gap in percentage points masks the imminent reset."""
        week = guts.Window("week", 30, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400)
        month = guts.Window("month", 90, NOW + dt.timedelta(days=0.3), duration_s=30 * 86400)
        card = guts.Card("plan", [week, month], NOW)
        ranked, _ = guts.priority_rows([card], NOW)
        self.assertEqual(ranked[0].window.name, month.name)
        self.assertAlmostEqual(guts.urgency(month, NOW), 10 / 0.3)

    def test_imminent_window_outranks_distant_window(self):
        """Replicata: a half-finished week (50% left, 3.5d) vs a behind-pace month (60% left, 15d),
        plus live-shaped Gemini (91.21% used, 19.8h left) vs Team Fable (7.4% used, 5.65d left) vs
        Copilot (0.6% used, 12.8d left of 31d).
        Expectata: urgency (dp/dt = pace / days_left) ranks shorter remaining deadlines higher when
        pace escalates faster: week beats distant month, and Gemini beats Team Fable beats Copilot.
        Resultata if red: scale-free pace buries <24h resets beneath distant multi-day windows."""
        week = guts.Window("week", 50, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400)
        month = guts.Window("month", 40, NOW + dt.timedelta(days=15), duration_s=30 * 86400)
        ranked, _ = guts.priority_rows([guts.Card("plan", [month, week], NOW)], NOW)
        self.assertEqual(ranked[0].window.name, week.name)
        gemini = guts.Window("gemini", 91.21, NOW + dt.timedelta(hours=19.83), duration_s=7 * 86400)
        team = guts.Window("team", 7.4, NOW + dt.timedelta(days=5.65), duration_s=7 * 86400)
        copilot = guts.Window("copilot", 0.6, NOW + dt.timedelta(days=12.82), duration_s=31 * 86400)
        ranked2, _ = guts.priority_rows([guts.Card("plan", [copilot, team, gemini], NOW)], NOW)
        self.assertEqual([r.window.name for r in ranked2], ["gemini", "team", "copilot"])

    def test_count_refresh_changes_only_tokens(self):
        """Replicata: attach a new token reading to a half-spent Codex week alongside a Copilot month.
        Expectata: the new counts appear, with no effect on rankings, usage or pace ticks.
        Resultata if red: absolute token counts are treated as allowance weights."""
        cards = self.sized_cards()
        before = self.rows(guts.html_page(cards, at=NOW))
        cards[1].tokens = guts.TokenUsage(1000000, {})
        page = guts.html_page(cards, at=NOW)
        self.assertIn(">1,000,000<", page)
        after = self.rows(page)
        self.assertEqual(list(before), ["Codex", "Copilot"])
        self.assertEqual(list(after), list(before))
        for name in before:
            self.assertEqual(re.findall(r'class="(?:fill|now)" style="[^"]+"', before[name]),
                             re.findall(r'class="(?:fill|now)" style="[^"]+"', after[name]))
        self.assertIn(">10.0%<", after["Copilot"])

    @staticmethod
    def sized_cards():
        def card(service, name, pct, days):
            w = guts.Window(name, pct, NOW + dt.timedelta(days=days / 2), duration_s=days * 86400)
            return guts.Card(service, [w], NOW)
        return [card("GitHub Copilot", "premium_interactions", 10, 30),
                card("OpenAI Codex", "168h", 50, 7)]

    def test_token_counts_start_closed(self):
        """Replicata: a server returns a quota but refuses the supplementary usage request.
        Expectata: the closed footer contains the escaped diagnostic and two unknown totals.
        Resultata if red: failure looks like zero use or breaks the page."""
        cards = self.sized_cards()
        cards[1].tokens = guts.TokenUsage(error="<rpc>")
        page = guts.html_page(cards, at=NOW)
        footer = page[page.index("<footer"):page.index("<script>")]
        details = re.search(r'<details([^>]*)>.*?</details>', footer, re.S)
        self.assertIsNotNone(details)
        self.assertNotIn("open", details[1])
        self.assertIn("<summary", details[0])
        self.assertIn("&lt;rpc&gt;", details[0])
        self.assertEqual(details[0].count(">—<"), 2)

    def test_zero_tokens_still_beats_exhaustion(self):
        """Replicata: Codex reports zero lifetime tokens and Copilot is exhausted.
        Expectata: Codex remains usable. Resultata if red: an activity count becomes a quota size."""
        cards = self.sized_cards()
        cards[0].windows[0].used_pct = 100
        cards[1].tokens = guts.TokenUsage(0, {})
        self.assertEqual(next(iter(self.rows(guts.html_page(cards, at=NOW)))), "Codex")

    def test_unsplit_week_uses_full_pool(self):
        """Replicata: a Fable reading disappears as the week reaches 40%.
        Expectata: the full weekly pool keeps its original pace.
        Resultata if red: a budget for half the week is silently applied to the whole week."""
        weekly = guts.Window("seven_day", 40, NOW + dt.timedelta(days=3.5), duration_s=604800)
        card = guts.Card("Claude plan", [weekly], NOW)
        page = guts.html_page([card, self.sized_cards()[1]], at=NOW)
        self.assertEqual(list(self.rows(page))[-1], "Codex")
        self.assertIn(">40.0%<", next(iter(self.rows(page).values())))

    def test_same_pace_prefers_nearer_reset(self):
        """Replicata: a week and a month are both 70% spent and 70% elapsed.
        Expectata: both need exactly 1× and the week resets sooner.
        Resultata if red: a rounding error in the conversion to days puts the month first."""
        week = guts.Window("week", 70, NOW + dt.timedelta(days=2.1), duration_s=7 * 86400)
        month = guts.Window("month", 70, NOW + dt.timedelta(days=9), duration_s=30 * 86400)
        card = guts.Card("plan", [month, week], NOW)
        ranked, _ = guts.priority_rows([card], NOW)
        self.assertEqual(ranked[0].window.name, week.name)

    def test_only_spendable_quota_contributes_to_pace(self):
        """Replicata: halfway through the week, Fable is 40% used and 20% lost to other models;
        another window just hit its reset with 100% left, and a third hit reset exhausted (100% used).
        Expectata: Fable has urgency 0.8 / 3.5 per day, the non-exhausted elapsed window gets infinite
        urgency (ranked first), and the exhausted elapsed window has None (ranked last).
        Resultata if red: lost quota inflates urgency, elapsed idle quota drops to bottom, or exhausted rises."""
        fable = guts.Window("Fable weekly", 40, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400, lost_pct=20)
        old = guts.Window("old", 0, NOW, duration_s=7 * 86400)
        done = guts.Window("done", 100, NOW, duration_s=7 * 86400)
        self.assertAlmostEqual(guts.urgency(fable, NOW), 0.8 / 3.5)
        self.assertEqual(guts.urgency(old, NOW), math.inf)
        self.assertIsNone(guts.urgency(done, NOW))
        card = guts.Card("plan", [done, fable, old], NOW)
        ranked, _ = guts.priority_rows([card], NOW)
        self.assertEqual([r.window.name for r in ranked], ["old", "Fable weekly", "done"])

    def test_overdue_windows_rank_longest_idle_first_and_reject_past_expiries(self):
        """Replicata: two overdue windows (-5h and -2h), a shared-deadline pair (80% vs 20% used),
        and an almost-expiring running window (+10s, 50% used), plus an unfiltered past expiry.
        Expectata: overdue windows rank above running windows, longest-overdue first; identical overdue
        deadlines prefer more remaining quota; past expiry in urgency raises AssertionError.
        Resultata if red: overdue order inverts, shared-deadline tie ignores remaining quota, or dead credit passes."""
        idle5 = guts.Window("idle5", 0, NOW - dt.timedelta(hours=5), duration_s=7 * 86400)
        idle2_more = guts.Window("idle2_more", 20, NOW - dt.timedelta(hours=2), duration_s=7 * 86400)
        idle2_less = guts.Window("idle2_less", 80, NOW - dt.timedelta(hours=2), duration_s=7 * 86400)
        tight = guts.Window("tight", 50, NOW + dt.timedelta(seconds=10), duration_s=7 * 86400)
        card = guts.Card("plan", [tight, idle2_less, idle2_more, idle5], NOW)
        ranked, _ = guts.priority_rows([card], NOW)
        self.assertEqual([r.window.name for r in ranked], ["idle5", "idle2_more", "idle2_less", "tight"])
        with self.assertRaises(AssertionError):
            guts.urgency(tight, NOW, expiries=(NOW,))

    def test_ticks_share_a_clock_at_fetch(self):
        """Replicata: a 30-day bar, an untimed bar and a missing reading.
        Expectata: one solid marker and one live marker, both located using the exact 30-day window.
        Resultata if red: no moving tick, an initial rounding offset, or a spurious marker."""
        reset = NOW + dt.timedelta(days=20)
        windows = [guts.Window("month", 15, reset, duration_s=30 * 86400),
                   guts.Window("untimed", 15, None), guts.Window("missing", None, reset, duration_s=30 * 86400)]
        page = guts.html_page([guts.Card("plan", windows, NOW)], at=NOW)
        ticks = re.findall(r'class="now" style="left:([\d.]+)%"', page)
        self.assertEqual(len(ticks), 1)
        self.assertAlmostEqual(float(ticks[0]), 100 / 3)
        ghosts = re.findall(r'<div class="ghost" [^>]*>', page)
        self.assertEqual(len(ghosts), 1)
        self.assertIn(f'data-reset-ms="{int(reset.timestamp()*1000)}"', ghosts[0])
        self.assertIn(f'data-duration-ms="{30 * 86400 * 1000}"', ghosts[0])

    def test_reset_hover_distinguishes_repeated_hour(self):
        """Replicata: two resets straddle the Pacific fall-back.
        Expectata: the two countdowns expose their respective localized instants.
        Resultata if red: no day or clock time, or both 1:30s look identical."""
        for hour in (8, 9):
            reset = dt.datetime(2026, 11, 1, hour, 30, tzinfo=UTC)
            w = guts.Window("168h", 34, reset, duration_s=7 * 86400)
            c = guts.Card("OpenAI Codex", [w], reset - dt.timedelta(days=2))
            row = self.rows(browser_dom(guts.html_page([c], at=c.as_of), c.as_of))["Codex"]
            countdown = re.search(r'<span class="reset"[^>]*>', row)[0]
            self.assertIn(guts.local(reset), countdown)
            self.assertIn(reset.astimezone(PACIFIC).tzname(), countdown)

    def test_reset_tooltips(self):
        """Replicata: render both a future reset (with empty and non-empty reset_tip) and an elapsed idle
        reset.
        Expectata: future countdown uses L['reset_suffix'] with optional reset_tip on a new line when non-empty;
        elapsed countdown uses L['idle_suffix'] with idle_tip on a new line.
        Resultata if red: idle timer lacks copy/tooltip, or reset_tip is ignored."""
        future = guts.Window("168h", 20, NOW + dt.timedelta(hours=5), duration_s=7 * 86400)
        past = guts.Window("168h", 0, NOW - dt.timedelta(hours=3), duration_s=7 * 86400)
        page = guts.html_page([guts.Card("OpenAI Codex", [future], NOW), guts.Card("Codex Team", [past], NOW)], at=NOW)

        def shown(page):
            """Each row's countdown and its tooltip, as the page's script leaves them."""
            dom = browser_dom(page, NOW, """<output></output><script>
              document.querySelector("output").textContent = JSON.stringify(Object.fromEntries(
                Array.from(document.querySelectorAll(".row"), row => [row.querySelector(".name").textContent, row.querySelector(".reset")])
                  .map(([name, reset]) => [name, [reset.textContent, reset.dataset.tip]])));
            </script>""")
            return json.loads(html.unescape(re.search("<output>(.*?)</output>", dom, re.S)[1]))

        self.assertEqual(shown(page), {
            "Team Codex": [f'−3h\u2009\u20070m\u2009\u20070s {guts.L["idle_suffix"]}'.rstrip(), reset_tooltip(past.resets_at, "idle_tip")],
            "Codex": [f'5h\u2009\u20070m\u2009\u20070s {guts.L["reset_suffix"]}'.rstrip(), reset_tooltip(future.resets_at, "reset_tip")]})
        with mock.patch.dict(guts.L, {"reset_tip": ""}):
            bare = shown(guts.html_page([guts.Card("OpenAI Codex", [future], NOW)], at=NOW))["Codex"]
        self.assertEqual(bare[1], guts.local(future.resets_at))
        with mock.patch.dict(guts.L, {"reset_tip": "Custom reset note."}):
            custom = shown(guts.html_page([guts.Card("OpenAI Codex", [future], NOW)], at=NOW))["Codex"]
        self.assertEqual(custom[1], f"{guts.local(future.resets_at)}\nCustom reset note.")

    def test_active_services_highlights_signed_in_multi_account_rows(self):
        """Replicata: Claude Code's login in ~/.claude is Claude plan's and Codex's in ~/.codex/auth.json is Codex Team's.
        ~/.claude.json, where Claude Code caches its account's profile, still names Team, as it does after a switch
        until Claude Code next starts.
        Expectata: active_services() returns {'Claude plan', 'Codex Team'}; draw_dashboard() adds is-active
        only to Claude Fable, Claude non-Fable and Team Codex (not inactive siblings or single-account providers);
        a corrupt login fails loudly instead of silently swallowing JSON errors.
        Resultata if red: wrong rows are highlighted, single-account rows get highlighted, or errors vanish."""
        h = Home(duet={"used_usd": 100, "limit_usd": 500, "updated": NOW.isoformat()})
        h.write_login(".claude", "FAKE-CLAUDE", "Claude plan")
        with open(os.path.join(h.dir, ".claude.json"), "w", encoding="utf-8") as f:
            json.dump({"oauthAccount": {"organizationUuid": guts.CLAUDE_LOGINS["Claude Team"].org}}, f)
        os.makedirs(os.path.join(h.dir, ".codex"), exist_ok=True)
        with open(os.path.join(h.dir, ".codex", "auth.json"), "w", encoding="utf-8") as f:
            json.dump({"tokens": {"account_id": guts.CODEX_LOGINS["Codex Team"].account}}, f)
        with h.env(), mock.patch.object(guts, "fetch_json", lambda u, hdr: CLAUDE_FIXTURE):
            self.assertEqual(guts.active_services(), {"Claude plan", "Codex Team"})
            page = guts.draw_dashboard([read() for read in guts.readers().values()])
            with open(os.path.join(h.dir, ".claude", ".credentials.json"), "w", encoding="utf-8") as f:
                f.write("{bad json")
            with self.assertRaises(json.JSONDecodeError):
                guts.active_services()
        rows = self.rows(page)
        active = {label for label, html_row in rows.items() if re.match(r'[^"]*is-active', html_row)}
        self.assertEqual(active, {"Claude Fable", NON_FABLE, "Team Codex"})

    def test_age_and_solid_tick_belong_to_the_reading(self):
        """Replicata: redraw a minute and three seconds after a 2-hour reading at halfway.
        Expectata: the age counts from the reading, not the redraw, and the solid tick stays at 50%.
        Resultata if red: regenerating HTML makes untouched data look new."""
        w = guts.Window("168h", 17, NOW + dt.timedelta(hours=1), duration_s=7200)
        c = guts.Card("OpenAI Codex", [w], NOW)
        row = self.rows(guts.html_page([c], at=NOW + dt.timedelta(seconds=63)))["Codex"]
        self.assertIn(f'data-as-of="{int(NOW.timestamp() * 1000)}"', row)
        self.assertIn('class="now" style="left:50.0%"', row)

    def test_freshness_belongs_to_the_refresh_control(self):
        """Replicata: a long manual reading age alongside two Claude rows sharing a refresh.
        Expectata: each timestamp is inside its own button. Duet remains a separate edit target.
        Resultata if red: the age looks detached or clicking it does nothing."""
        old = NOW - dt.timedelta(hours=10, minutes=7, seconds=45)
        duet = guts.Card("Claude Duet", [
            guts.Window("credit", 11.3, None, edit_value="56.5/500"),
        ], old)
        rows = self.claude_rows(80, 40) | self.rows(guts.html_page([duet], at=NOW))
        for name, row in rows.items():
            button = re.search(r'<button [^>]*data-refresh="[^"]+"[^>]*>(.*?)</button>', row, re.S)
            self.assertIsNotNone(button, name)
            self.assertIn('data-as-of="', button[1], name)
            self.assertIn('<svg', button[1], name)
        self.assertRegex(rows["Claude Duet"], r'<button [^>]*data-duet="56.5/500"[^>]*>11\.30%</button>')

    def test_exhausted_window_always_ranks_below_usable_windows(self):
        """Replicata: exhausted windows (7d resetting in 1d, 31d resetting in 2d, plus two PEP 495
        fall-back fold=1/fold=0 windows at the same local wall-clock hour) vs usable ahead-of-pace window.
        Expectata: usable window ranks first, then exhausted windows ordered by true UTC instant.
        Resultata if red: the top row is a model that can't be used."""
        from zoneinfo import ZoneInfo
        at = dt.datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
        c = guts.Card("Test", [
            guts.Window("exhausted_31d_in_2d", 100.0, at + dt.timedelta(days=2), duration_s=31 * 86400),
            guts.Window("exhausted_7d_in_1d", 100.0, at + dt.timedelta(days=1), duration_s=7 * 86400),
            guts.Window("usable_ahead", 70.0, at + dt.timedelta(days=3, hours=12), duration_s=7 * 86400),
        ], at)
        ranked, _ = guts.priority_rows([c], at)
        self.assertEqual([r.window.name for r in ranked],
                         ["usable_ahead", "exhausted_7d_in_1d", "exhausted_31d_in_2d"])
        # PEP 495 DST fall-back: 2026-11-01 01:30 PDT (fold=0) is 1 real hour earlier than PST (fold=1).
        la = ZoneInfo("America/Los_Angeles")
        at_fb = dt.datetime(2026, 10, 31, 12, 0, tzinfo=la)
        r_fold1 = dt.datetime(2026, 11, 1, 1, 30, tzinfo=la, fold=1)
        r_fold0 = dt.datetime(2026, 11, 1, 1, 30, tzinfo=la, fold=0)
        c_fb = guts.Card("Test", [
            guts.Window("later_pst", 100.0, r_fold1, duration_s=7 * 86400),
            guts.Window("earlier_pdt", 100.0, r_fold0, duration_s=7 * 86400),
        ], at_fb)
        ranked_fb, _ = guts.priority_rows([c_fb], at_fb)
        self.assertEqual([r.window.name for r in ranked_fb], ["earlier_pdt", "later_pst"])

    def test_urgency_and_dst_window_start(self):
        """Replicata: a normal window, a zero duration, and a window across spring-forward.
        Expectata: accurate pace velocity (dp/dt in ×/day), rejection of zero duration,
        and an exact UTC span across DST.
        Resultata if red: rows are out of order, or the pace is an hour off in the week that the clocks change."""
        from zoneinfo import ZoneInfo
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        w = guts.Window("7d", 30.0, at + dt.timedelta(days=3.5), duration_s=7 * 86400)
        self.assertAlmostEqual(guts.urgency(w, at), 1.4 / 3.5)
        with self.assertRaises(AssertionError):
            guts.urgency(guts.Window("bad", 10.0, at + dt.timedelta(days=1), duration_s=0), at)
        la = ZoneInfo("America/Los_Angeles")
        resets_pdt = dt.datetime(2027, 4, 1, 0, 0, tzinfo=la)
        dur = 31 * 86400
        start = guts.window_start(guts.Window("m", 10.0, resets_pdt, duration_s=dur))
        self.assertEqual((resets_pdt.timestamp() - start.timestamp()), dur)
        # Across spring-forward (23 real hours between Mar 13 12:00 PST and Mar 14 12:00 PDT):
        t_pst = dt.datetime(2027, 3, 13, 12, 0, tzinfo=la)
        t_pdt = dt.datetime(2027, 3, 14, 12, 0, tzinfo=la)
        self.assertEqual(guts.diff_s(t_pdt, t_pst), 23 * 3600)
        w_dst = guts.Window("7d", 0.0, t_pdt, duration_s=7 * 86400)
        self.assertAlmostEqual(guts.ideal_pct(w_dst, t_pst), 100.0 * (1.0 - 23.0 / 168.0), places=4)
        self.assertAlmostEqual(guts.urgency(w_dst, t_pst), (168.0 / 23.0) / (23.0 / 24.0), places=4)

    def test_format_pct(self):
        """Replicata: format_pct across float noise, whole numbers, negative zero, [99.95, 100.0), and >100%.
        Expectata: exact clean percentages, and <100% never rounds up to 100%.
        Resultata if red: a quota that has something left reads 100%, or a whole number trails rounding noise."""
        self.assertEqual(guts.format_pct(100 - 99.4, "GitHub Copilot"), "0.6%")
        self.assertEqual(guts.format_pct(9.0, "GitHub Copilot"), "9.0%")
        self.assertEqual(guts.format_pct(16.0, "Claude Duet"), "16.00%")
        self.assertEqual(guts.format_pct(48.99, "Antigravity"), "48.99%")
        self.assertEqual(guts.format_pct(48.999, "Antigravity"), "49.00%")
        self.assertEqual(guts.format_pct(100 * (1 - 0.757), "Antigravity"), "24.30%")
        self.assertEqual(guts.format_pct(99.96, "OpenAI Codex"), "99.96%")
        self.assertEqual(guts.format_pct(100.0, "Antigravity"), "100.00%")
        self.assertEqual(guts.format_pct(-0.004, "Claude Duet"), "0.00%")
        self.assertEqual(guts.format_pct(125.4, "Claude plan"), "125.4%")
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        c = guts.Card("OpenAI Codex", [
            guts.Window("168h", 99.96, at + dt.timedelta(days=3.5), duration_s=7 * 86400),
        ], at)
        c_neg0 = guts.Card("Claude Duet", [
            guts.Window("credit", -0.004, None),
        ], at)
        page = guts.html_page([c, c_neg0], at=at)
        body = page[page.index("<body>"):page.index("<script>")]
        self.assertIn('class="row"', body)
        self.assertNotIn("is-exhausted", body)
        self.assertIn("width:99.96%", body)
        self.assertIn(">99.96%<", body)
        self.assertIn(">0.00%<", body)
        self.assertNotRegex(body, r">-0(?:\.0+)?%<")
        self.assertNotRegex(body, r">100(?:\.0+)?%<")

    def test_old_python_hears_which_version_it_takes(self):
        """Replicata: load the dashboard in the Mac's own Python, 3.9.
        Expectata: it stops at the check that names Python 3.11.
        Resultata if red: syntax newer than 3.11 stops Python before that check, and 3.11 itself, which the
        dashboard promises to run on, can't load the file either (seen Dec 22)."""
        run = subprocess.run(["/usr/bin/python3", "-B", "-c", "import guts"], cwd=os.path.dirname(guts.SOURCE),
                             capture_output=True, text=True, timeout=60)
        self.assertRegex(run.stderr, r"AssertionError: .*3\.11")

    def test_high_contrast_theme_keeps_shapes_apart(self):
        """Replicata: turn on a high-contrast theme, which replaces all colors by a few. Open the dashboard with a graph
        closed and another one open.
        Expectata: a five-hour bar still has an outline and shows how much is used, a triangle is still a triangle, and the
        switch that can be clicked has an edge like the other pills.
        Resultata if red: the thin bar is invisible, or both triangles are the same square, or the switch is loose text."""
        card = guts.Card("Claude Team", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW)
        page = guts.html_page([card], at=NOW).replace("</body>", """<output></output><script>
          const [thin, used, mark, live] = [['.burst i'], ['.burst i', '::before'], ['summary', '::before'], ['button.switch']].map(
            ([s, part]) => getComputedStyle(document.querySelector(s), part));
          document.querySelector('output').textContent = JSON.stringify([
            matchMedia('(forced-colors: active)').matches,
            [thin.borderTopStyle, thin.borderTopColor, thin.backgroundColor], [used.backgroundColor, used.width],
            mark.borderTopColor, mark.borderLeftColor, live.borderTopStyle, live.borderTopWidth]);
        </script></body>""")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "page.html")
            path.write_text(page, encoding="utf-8")
            dom = chrome_dom(path.as_uri(), HIGH_CONTRAST)
        forced, (outline, line, track), (fill, used), side, point, style, width = json.loads(html.unescape(re.search("<output>(.*?)</output>", dom)[1]))
        self.assertTrue(forced)
        self.assertEqual(outline, "solid")
        self.assertNotIn(track, (line, fill))
        self.assertGreater(float(used.removesuffix("px")), 3)
        self.assertNotEqual(side, point)
        self.assertEqual((style, width), ("solid", "1px"))

    def test_high_contrast_theme_colors_every_label(self):
        """Replicata: turn on a high-contrast theme. Open the dashboard with a quota in use, one that is used up, one that
        couldn't be read again, and one without a known reset.
        Expectata: every label on a bar has the theme's colors, that of text beside the fill, and that of the background
        on it. That stays so while the mouse or the keyboard is on
        the bar. The dash of an unknown reset is as gray as everything that is switched off.
        Resultata if red: some of the page's own colors are left, in the text of all places."""
        failed = guts.Card("Claude plan", [guts.Window("seven_day", 60, NOW + dt.timedelta(days=2), 7 * 86400)], NOW, error="HTTP 500")
        untimed = guts.Card("Claude Duet", [guts.Window("credit", 43.9, None)], NOW)
        page = guts.html_page([self.codex_week("OpenAI Codex", 40), self.codex_week("Codex Team", 100), failed, untimed], at=NOW)
        page = page.replace("</body>", """<output></output><script>
          const canvas = document.createElement('canvas').getContext('2d');
          const drawn = color => {
            canvas.fillStyle = color;
            canvas.fillRect(0, 0, 1, 1);
            return canvas.getImageData(0, 0, 1, 1).data.join();
          };
          const probe = document.body.appendChild(document.createElement('i'));
          const names = new Map(['GrayText', 'CanvasText', 'Canvas'].map(name => {
            probe.style.color = name;
            return [drawn(getComputedStyle(probe).color), name];
          }));
          const name = color => names.get(drawn(color)) ?? color;
          // A label's letters show its background: the first color of the gradient on the fill, the second one beside it.
          const colors = row => [name(getComputedStyle(row.querySelector('.fill')).backgroundColor), ...['.pct', '.reset'].map(label => {
            const {color, backgroundClip, backgroundImage} = getComputedStyle(row.querySelector(label));
            return [backgroundClip, color.endsWith(' 0)'), ...backgroundImage.match(/rgba?\\([^)]*\\)/g).map(name)];
          })];
          const rows = [...document.querySelectorAll('.row')], before = rows.map(colors);
          document.querySelector('output').textContent = JSON.stringify([before, rows.map(row => {
            row.querySelector('.reset').focus();
            return colors(row);
          })]);
        </script></body>""")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "page.html")
            path.write_text(page, encoding="utf-8")
            dom = chrome_dom(path.as_uri(), HIGH_CONTRAST)
        for rows in json.loads(html.unescape(re.search("<output>(.*?)</output>", dom)[1])):
            self.assertCountEqual(rows, [
                [fill, ["text", True, "Canvas", "CanvasText"], ["text", True, "Canvas", clock]]
                for fill, clock in (("CanvasText", "CanvasText"), ("GrayText", "CanvasText"), ("CanvasText", "CanvasText"),
                                    ("CanvasText", "GrayText"))])

    def test_css_cascade_and_no_cli_args(self):
        """Replicata: inspect CSS cascade order (dark mode + state modifiers + alignment/forced-colors +
        inline Duet edit) and pass unexpected CLI args.
        Expectata: CSS rules are sound and any CLI argument fails loudly with Latin L['no_cli_args'].
        Resultata if red: a row's state doesn't show in one of the themes, or an argument is ignored without a
        word."""
        c_err = guts.Card("Claude Duet", [], NOW, error="missing")
        page = guts.html_page([c_err], at=NOW)
        self.assertIn('<html lang="en">', page)
        style = page[page.index("<style>"):page.index("</style>")]
        self.assertIn("color-scheme: light dark;", style)
        for var in ("--c-orange", "--c-pink", "--c-blue", "--c-green", "--c-purple", "--c-yellow", "--c-teal"):
            self.assertEqual(style.count(f"{var}:"), 2, f"expected light+dark definition for {var}")
        self.assertRegex(style, r"\.name\s*\{[^}]*align-items:\s*baseline")
        self.assertRegex(style, r"\.dot\s*\{[^}]*align-self:\s*center")
        self.assertRegex(style, r"\.row\.is-exhausted\s+\.now\s*\{[^}]*background:\s*var\(--text-muted\)")
        self.assertNotRegex(style, r"\.row\.is-exhausted\s+\.now\s*\{[^}]*opacity:")
        self.assertRegex(style, r"\.refresh-btn\s*\{[^}]*border:\s*1px solid transparent")
        self.assertRegex(style, r"\.status\.is-refresh-error\s+\.refresh-btn\s*\{[^}]*border-color:\s*var\(--err-border\)")
        self.assertRegex(style, r"\.duet-input\s*\{[^}]*left:\s*0[^}]*width:\s*calc\(11ch \+ 12px\)[^}]*padding:\s*0 5px[^}]*box-shadow:\s*0 0 0 3px var\(--bg\)")
        fc = style[style.index("@media (forced-colors: active)"):]
        self.assertRegex(fc, r"\.clip\s*\{[^}]*border:")
        self.assertNotRegex(fc, r"\.fill\s*\{[^}]*border:")
        self.assertRegex(fc, r"\.row\.is-exhausted\s+\.now\s*\{[^}]*background:\s*CanvasText[^}]*Canvas")
        self.assertNotIn(".duet-btn", fc)
        self.assertRegex(fc, r"\.duet-input:focus\s*\{[^}]*outline:\s*2px solid Highlight")
        self.assertRegex(fc, r"\.duet-input:disabled,\s*\.refresh-btn:disabled\s*\{[^}]*opacity:\s*1")
        self.assertRegex(fc, r"\.duet-input\.is-duet-error,\s*\.status\.is-refresh-error\s+\.refresh-btn\s*\{[^}]*border-style:\s*dashed")
        with self.assertRaises(AssertionError) as ctx:
            golemetry.main(["--serve"])
        self.assertIn(guts.L["no_cli_args"], str(ctx.exception))

    def test_minimal_ui_models_colors_ordering_and_strict_visible_text(self):
        """Replicata: run draw_dashboard() with all seven services (including Claude seven_day_breakdown and 5h bursts).
        Expectata: exact 10 model names + color tokens, sorted behind-pace first, no <h1>/<h2>/subbars/bursts,
        live thin-space countdowns + refresh button + editable Claude Duet button, reading ages in their
        usual color right after a fetch, closed token section and ZERO extra visible words, but for the one on
        the golem's forehead.
        Resultata if red: a model is missing, miscolored or out of place, or the page has words that nobody
        asked for."""
        class VisibleText(html.parser.HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_body = False
                self.closed_details = False
                self.skip = 0
                self.texts = []
            def handle_starttag(self, tag, attrs):
                if tag == "body":
                    self.in_body = True
                elif tag == "details":
                    self.closed_details = "open" not in dict(attrs)
                elif tag in ("script", "style"):
                    self.skip += 1
            def handle_endtag(self, tag):
                if tag == "body":
                    self.in_body = False
                elif tag == "summary" and self.closed_details:
                    self.skip += 1
                elif tag == "details" and self.closed_details:
                    self.skip -= 1
                    self.closed_details = False
                elif tag in ("script", "style"):
                    self.skip -= 1
            def handle_data(self, data):
                if self.in_body and self.skip == 0 and data.strip():
                    self.texts.append(data.strip())

        h = Home(duet={"used_usd": 219, "limit_usd": 500, "updated": NOW.isoformat()})
        t_run = NOW - dt.timedelta(seconds=5)  # trails Copilot/Duet as_of to prove page `at` clamps >= as_of
        bd_start = dt.datetime.fromisoformat(iso(70)) - dt.timedelta(days=7)
        claude_with_bd = dict(CLAUDE_FIXTURE, seven_day_breakdown={
            "window_started_at": bd_start.isoformat(),
            "rows": [
                {"display_name": "Claude Code", "percent_of_limit": 20},
                {"display_name": "Chats", "percent_of_limit": 38},
            ],
        })
        with h.env(), mock.patch.object(guts, "fetch_json", lambda u, hdr: claude_with_bd):
            with mock.patch.object(guts, "now", return_value=t_run):
                cards = [read() for read in guts.readers().values()]
                page = guts.draw_dashboard(cards)
            self.assertFalse(any(c.error for c in cards))

        body = page[page.index("<body>"):page.index("<script>")]

        expected_models = {
            "Claude Fable": "--c-orange",
            NON_FABLE: "--c-pink",
            "Codex": "--c-blue",
            "Gemini": "--c-green",
            "Antigravity Opus/GPT": "--c-purple",
            "Claude Duet": "--c-yellow",
            "Copilot": "--c-teal",
            "Team Fable": "--c-orange",
            "Team non-Fable": "--c-pink",
            "Team Codex": "--c-blue",
        }
        for label, var in expected_models.items():
            self.assertRegex(
                body,
                rf'style="--accent:\s*var\({re.escape(var)}\)"[^>]*>.*?{re.escape(label)}',
                f"missing {label} with {var}",
            )
        # Behind-pace Antigravity Opus/GPT must appear before ahead-of-pace Claude Fable.
        self.assertLess(body.index("Antigravity Opus/GPT"), body.index("Claude Fable"))
        # Claude Duet percentage renders as an inline-editable button carrying current USED/LIMIT and accessible value.
        self.assertIn('class="pct duet-btn"', body)
        self.assertIn('data-duet="219/500"', body)
        self.assertRegex(body, r'<button [^>]*class="pct duet-btn"[^>]*>43\.80%</button>')
        # Fetched timestamp clamps >= NOW.
        self.assertGreaterEqual(self.fetched_ms(body), int(NOW.timestamp() * 1000))
        self.assertIn('class="refresh-btn"', body)
        self.assertCountEqual(re.findall('data-refresh="([^"]+)"', body),
                              [guts.refresh_path(svc) for svc, name in guts.BAR_META])
        self.assertIn("<svg", body)

        # Only reading ages can contribute bare durations to the approved visible text.
        rows = self.rows(page)
        self.assertEqual(set(rows), set(expected_models))
        for label, row in rows.items():
            self.assertEqual(row.count('data-as-of="'), 1, label)
            self.assertRegex(row, r'<button [^>]*data-refresh="[^"]+"')
        # The browser writes every duration, so the visible text is read after tick() has run.
        dom = browser_dom(page, NOW)
        ages = re.findall(r'<time [^>]*data-as-of="\d+"[^>]*>([^<]+)</time>', dom)
        self.assertEqual(len(ages), len(rows))
        # Every number but the first takes the room of two digits.
        span = r"(?:\d+[dhm](?:\u2009[\u2007\d]\d[hm])*\u2009[\u2007\d]\d|\d+)s"
        for age in ages:
            self.assertRegex(age, f"^{span}$")
        self.assertEqual(set(re.findall(r'<time class="([^"]*)" data-as-of=', dom)), {"age"})

        # Every single visible text node in <body> must belong exclusively to the approved set.
        vt = VisibleText()
        # Read each phrase whole, including the live duration a <time> holds.
        vt.feed(re.sub(r"</?(?:time|small)\b[^>]*>", "", dom))
        self.assertTrue(vt.texts)
        vt.texts.remove(guts.L["tokens"])
        vt.texts.remove(guts.L["settings"])
        # The graph of waste lists every account whose quota expires. Nothing has gone to waste yet. Dates have a year there.
        foot = VisibleText()
        foot.feed("<body>" + re.search('<section class="trend waste".*?</section>', dom, re.S)[0])
        accounts = ["Claude", "Team", "Codex", "Team Codex", "Gemini", "Antigravity Opus/GPT", "Copilot"]
        dates = [text for text in foot.texts if re.fullmatch(r"\d\d/\d\d/\d{4}( \d\d:\d\d)?", text)]
        self.assertEqual(len(dates), 3)
        nothing = "0.00"
        self.assertCountEqual(foot.texts, [*dates, *accounts, guts.L["weeks"].format(nothing), *[nothing] * (1 + len(accounts))])
        for text in foot.texts:
            vt.texts.remove(text)
        reset_pills = re.findall(r'<(?:span|a) [^>]*class="benefits-badge reset-credit[^"]*"[^>]*>([^<]+)</(?:span|a)>', dom)
        self.assertEqual(len(reset_pills), len(rows))
        self.assertEqual(reset_pills.count(f'↺ {CODEX_FIXTURE["rateLimitResetCredits"]["availableCount"]}'), 1)
        self.assertEqual(reset_pills.count("↺ 0"), 1)
        self.assertEqual(reset_pills.count("↺ —"), len(rows) - 2)
        for pill in reset_pills:
            vt.texts.remove(pill)
        extra_pills = re.findall(r'<(?:span|a) [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>([^<]+)</(?:span|a)>', dom)
        self.assertEqual(extra_pills, ["$0"] * len(rows))
        for pill in extra_pills:
            vt.texts.remove(pill)
        percentages = {NON_FABLE: "22.0%", "Claude Fable": "72.0%", "Codex": "44%", "Gemini": "75.00%",
                       "Antigravity Opus/GPT": "30.00%", "Copilot": "0.6%", "Claude Duet": "43.80%",
                       "Team non-Fable": "22.0%", "Team Fable": "72.0%", "Team Codex": "7%"}
        for label, pct in percentages.items():
            self.assertIn(f">{pct}<", rows[label])
            vt.texts.remove(pct)
        rs = f' {re.escape(guts.L["reset_suffix"])}' if guts.L["reset_suffix"] else ""
        isuf = f' {re.escape(guts.L["idle_suffix"])}' if guts.L["idle_suffix"] else ""
        allowed_re = re.compile(
            rf"^(?:"
            rf"—"
            rf"|(?:—|{span}){rs}"
            rf"|−{span}{isuf}"
            rf")$"
        )
        muted_reset = f'— {guts.L["reset_suffix"]}' if guts.L["reset_suffix"] else "—"
        self.assertIn(f'<span class="reset is-muted">{muted_reset}</span>', rows["Claude Duet"])
        for age in ages:
            vt.texts.remove(age)
        for text in vt.texts:
            self.assertTrue(
                text in expected_models or allowed_re.match(text),
                f"unapproved visible text in minimal UI: {text!r}",
            )
        # The stylesheet writes nowhere but on the forehead.
        self.assertEqual({selector.split("::")[0] for selector in re.findall(r'([^\s{}]+) \{[^{}]*content: "[^"]*\w', page)}, {".emet"})

    def test_exhausted_overage_and_error_rows_minimal_ui(self):
        """Replicata: render 100% exhausted row, >100% overage row, errored Claude Duet, and errored Claude plan.
        Expectata: exhausted/overage rows use is-exhausted with fill capped at 100.0% and exact pct text;
        errored services emit their exact model names with is-error, em-dash, data-error, no fill/now,
        and zero visible error prose.
        Resultata if red: a used-up row looks usable, a fill is wider than its bar, or an error spills onto the
        page."""
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        c_agy = guts.Card("Antigravity", [
            guts.Window("Claude and GPT models weekly", 100.0, at + dt.timedelta(days=5), duration_s=7 * 86400),
            guts.Window("Gemini Models weekly", 125.4, at + dt.timedelta(days=4), duration_s=7 * 86400),
        ], at)
        c_duet = guts.Card("Claude Duet", [], at, error="missing duet file")
        c_claude = guts.Card("Claude plan", [], at, error="HTTP 401")
        page = guts.html_page([c_agy, c_duet, c_claude], at=at)
        body = page[page.index("<body>"):page.index("<script>")]
        self.assertEqual(body.count('class="row is-exhausted"'), 2)
        self.assertIn(">100.00%<", body)
        self.assertIn(">125.40%<", body)
        self.assertNotIn("width:125.4%", body)
        self.assertIn("width:100.0%", body)
        self.assertEqual(body.count('class="row is-error"'), 3)  # Claude Duet, Claude Fable, Claude non-Fable
        self.assertIn("Claude Duet", body)
        self.assertIn("Claude Fable", body)
        self.assertIn(NON_FABLE, body)
        self.assertNotIn("Claude plan", body)
        self.assertIn('data-error="missing duet file"', body)
        self.assertIn('data-error="HTTP 401"', body)
        for label in ("Claude Fable", NON_FABLE, "Claude Duet"):
            self.assertIn('data-refresh="', self.rows(page)[label])
        self.assertNotIn(">missing duet file<", body)
        self.assertIn(">—<", body)

    def test_xss_and_script_breakout_escaped(self):
        """Replicata: hostile HTML/attribute/script strings in card fields and error.
        Expectata: no raw <script> or attribute injection into HTML or inline JS.
        Resultata if red: text from a provider can run code in the page."""
        xss = '</script><script>alert("x")</script>" onmouseover="x'
        w = guts.Window(xss, 50.0, NOW + dt.timedelta(days=2), duration_s=7 * 86400, budget_hint=xss)
        c = guts.Card(xss, [w], NOW)
        account = "work" + xss
        guts.configure_accounts(claude={}, codex={account: dict(home=".codex-work", account="acct-work", short=account)}, other=[],
                                prefer_fable=False)
        self.addCleanup(guts.configure_accounts, **ACCOUNTS, prefer_fable=True)
        c_err = guts.Card(account, [], NOW, error=xss)
        page = guts.html_page([c, c_err], at=NOW, waste={account: {"168h": {int(NOW.timestamp()) // 86400: 1.0}}})
        for start, end in (("<main", "<footer>"), ("<ul>", "</ul>"), ("<table>", "</table>")):
            self.assertIn(html.escape(account), page[page.index(start):page.index(end)], start)
        self.assertIn(f'data-error="{html.escape(xss)}"', page)
        self.assertEqual(page.count("<script>"), 1)
        self.assertEqual(page.count("</script>"), 1)
        self.assertNotIn("<script>alert", page)
        self.assertNotIn('" onmouseover="x', page)

    @staticmethod
    def send_bytes(handler_cls, raw):
        class FakeSocket:
            def __init__(self, raw):
                self._in = io.BytesIO(raw)
                self.out = io.BytesIO()
            def makefile(self, mode, *a, **k):
                return self._in if "r" in mode else self.out
            def sendall(self, data):
                self.out.write(data)

        sock = FakeSocket(raw)
        handler_cls(sock, ("127.0.0.1", 0), None)
        head, _, body = sock.out.getvalue().partition(b"\r\n\r\n")
        lines = head.decode("iso-8859-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {k.lower(): v.strip() for line in lines[1:] for k, _, v in [line.partition(":")]}
        return status, headers, body

    def send(self, handler_cls, raw):
        status, headers, body = self.send_bytes(handler_cls, raw)
        return status, headers, body.decode("utf-8", errors="replace")

    def test_favicon_and_link_preview(self):
        """Replicata: inspect the dashboard head without running JavaScript and follow its image links.
        Expectata: a square tab icon and a large preview with dimensions matching the PNG.
        Resultata if red: a missing icon, a broken link or a mis-sized preview."""
        head = guts.html_page([], at=NOW).split("</head>")[0]
        origin = f"http://127.0.0.1:{golemetry.DEFAULT_PORT}/"
        icon = re.search(r'<link rel="icon"[^>]* href="([^"]+)"', head)
        self.assertIsNotNone(icon)
        meta = dict(re.findall(r'<meta (?:property|name)="([^"]+)" content="([^"]+)"', head))
        self.assertEqual(meta["og:title"], re.search(r"<title>([^<]+)</title>", head)[1])
        self.assertEqual(meta["og:url"], origin)
        self.assertEqual(meta["twitter:card"], "summary_large_image")
        self.assertEqual(meta["og:image"], urllib.parse.urljoin(origin, "preview.png"))
        self.assertEqual(urllib.parse.urljoin(origin, icon[1]), origin + "favicon.svg")

        handler = golemetry.make_handler()

        def fetch(path, mime):
            code, headers, body = self.send_bytes(handler, f"GET {path} HTTP/1.0\r\n\r\n".encode())
            self.assertEqual(code, 200)
            self.assertEqual(headers["content-type"], mime)
            self.assertEqual(int(headers["content-length"]), len(body))
            return body

        svg = ET.fromstring(fetch("/favicon.svg", "image/svg+xml"))
        self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")
        _, _, w, h = svg.attrib["viewBox"].split()
        self.assertEqual(w, h)
        png = fetch("/preview.png", "image/png")
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        size = struct.unpack_from(">II", png, 16)
        self.assertEqual(size, (1200, 630))
        self.assertEqual(size, (int(meta["og:image:width"]), int(meta["og:image:height"])))

    def test_artwork_access(self):
        """Replicata: request the artwork with a foreign Host and probe neighboring files locally.
        Expectata: the Host guard still applies and only the intended images are available.
        Resultata if red: the file handler exposes local data or accepts a foreign Host."""
        handler = golemetry.make_handler()
        for path in ("/favicon.svg", "/preview.png"):
            self.assertEqual(self.send_bytes(handler, f"GET {path} HTTP/1.0\r\n\r\n".encode())[0], 200)
            request = f"GET {path} HTTP/1.1\r\nHost: evil.com\r\n\r\n".encode()
            self.assertEqual(self.send(handler, request)[0], 403)
        for path in ("/guts.py", "/duet.json", "/../golemetry/golemetry.py"):
            self.assertEqual(self.send(handler, f"GET {path} HTTP/1.0\r\n\r\n".encode())[0], 404)

    def test_save_reloads_the_page_and_readers_without_refetching(self):
        """Replicata: save two same-size edits within a second, then refresh just Duet.
        Expectata: the existing handler serves each new rendering with the original fetch time.
        Resultata if red: stale HTML, stale Python code, a new tab, or unnecessary provider reads."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch("webbrowser.open") as opened:
            script = Path(tmp, "guts.py")
            source = Path(guts.SOURCE).read_text(encoding="utf-8")
            # Move the exhaustion threshold past a cached 1% reading on the second save.
            source = source.replace(">= 100.0", ">= VALUE")
            fixture = """
def unexpected_read():
    raise AssertionError("unexpected full fetch")

def readers():
    return {"Claude Duet": lambda: Card("Claude Duet", [Window("credit", VALUE, None)], now()),
            "OpenAI Codex": unexpected_read}

BAR_META["Claude Duet", "credit"] = ("Claude Duet", "--shade" + str(VALUE))
"""

            def save(value):
                script.write_text(source + f"\nVALUE = {value}\n" + fixture, encoding="utf-8")
                stamp = 1700000000000000000 + value * 1000000
                os.utime(script, ns=(stamp, stamp))

            save(1)
            app = SimpleNamespace(**runpy.run_path(str(script)))
            cards, at = [app.readers()["Claude Duet"]()], app.now()
            handler = golemetry.make_handler(cards, at, app=app)
            revisions = set()
            for value in (1, 2, 3):
                save(value)
                code, _, page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")
                self.assertEqual(code, 200)
                self.assertIn(f"--shade{value}", self.rows(page)["Claude Duet"])
                self.assertIn(">1.00%<", page)
                self.assertEqual("is-exhausted" in self.rows(page)["Claude Duet"], value == 1)
                self.assertEqual(self.fetched_ms(page), int(at.timestamp() * 1000))
                code, headers, revision = self.send(handler, b"GET /revision HTTP/1.0\r\n\r\n")
                self.assertEqual(code, 200)
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertIn(revision, page)
                revisions.add(revision)
            self.assertEqual(len(revisions), 3)
            self.assertEqual(self.send(handler, b"GET /revision HTTP/1.0\r\nHost: evil.com\r\n\r\n")[0], 403)
            route = guts.refresh_path("Claude Duet")
            request = f"POST {route} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode()
            self.assertEqual(self.send(handler, request)[0], 204)
            self.assertIn(">3.00%<", self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2])

            # Replicata: a browser opens a connection, then a second tab picks up a save.
            # Expectata: the first tab's POST uses the new reader and renderer.
            # Resultata if red: the old page replaces the new one, causing a reload loop.
            base = guts.http.server.BaseHTTPRequestHandler
            parse = base.parse_request

            def save_during_request(connection):
                parsed = parse(connection)
                if connection.command == "POST":
                    save(4)
                    self.assertEqual(self.send(handler, b"GET /revision HTTP/1.0\r\n\r\n")[0], 200)
                return parsed

            with mock.patch.object(base, "parse_request", save_during_request):
                self.assertEqual(self.send(handler, request)[0], 204)
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            self.assertIn(">4.00%<", self.rows(page)["Claude Duet"])
            self.assertIn("--shade4", page)
            self.assertIn(self.send(handler, b"GET /revision HTTP/1.0\r\n\r\n")[2], page)
            opened.assert_not_called()

    def test_reload_recovers_after_a_broken_save(self):
        """Replicata: save an incomplete script, then fix it while the dashboard is open.
        Expectata: report the error once, keep serving the last page, and load the next save.
        Resultata if red: a dead server, a reload loop, or a stale page after the fix."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch("time.time", return_value=NOW.timestamp()):
            script = Path(tmp, "guts.py")
            source = Path(guts.SOURCE).read_text(encoding="utf-8")
            script.write_text(source, encoding="utf-8")
            app = SimpleNamespace(**runpy.run_path(str(script)))
            handler = golemetry.make_handler(app=app)
            get = b"GET / HTTP/1.0\r\n\r\n"
            before = self.send(handler, get)
            revision = b"GET /revision HTTP/1.0\r\n\r\n"
            original = self.send(handler, revision)
            script.write_text("(", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(self.send(handler, get), before)
                self.assertIn("SyntaxError", errors.getvalue())
                once = errors.getvalue()
                self.assertEqual(self.send(handler, revision), original)
                self.assertEqual(self.send(handler, get), before)
                self.assertEqual(errors.getvalue(), once)
            script.write_text(source + "\nPOLL_S = 123\n", encoding="utf-8")
            self.assertIn("123000", self.send(handler, get)[2])

    def test_save_that_takes_a_restart(self):
        """Replicata: while the dashboard runs from a folder with a space in its name, save golemetry.py, then sharing.py, then
        guts.py. After each, load the page twice.
        Expectata: the terminal has a command to run again that works, once per save. The page goes by the new guts.py.
        Resultata if red: the change to golemetry.py or sharing.py seems to do nothing. Or the shell can't find the file."""
        with tempfile.TemporaryDirectory() as tmp:
            app = SimpleNamespace(**runpy.run_path(shutil.copy2(guts.SOURCE, tmp)))
            said, started = [], f"{tmp}/my programs/golemetry.py"
            with mock.patch.object(golemetry, "LOADED_ONCE", [Path(shutil.copy2(path, tmp)) for path in golemetry.LOADED_ONCE]), \
                    mock.patch.object(golemetry, "__file__", started):
                handler = golemetry.make_handler(app=app)
                for name in ("golemetry.py", "sharing.py", "guts.py"):
                    path = Path(tmp, name)
                    path.write_text(path.read_text(encoding="utf-8") + "\nPOLL_S = 123\n", encoding="utf-8")
                    with contextlib.redirect_stderr(io.StringIO()) as terminal:
                        for _ in range(2):
                            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
                    said.append([line for line in terminal.getvalue().splitlines() if "Error: " in line])
        self.assertEqual([len(lines) for lines in said], [1, 1, 1])
        self.assertEqual(shlex.split(said[0][0])[-1], started)
        self.assertIn("123000", page)

    def test_start_through_a_link_or_without_uploads(self):
        """Replicata: start golemetry.py through a symbolic link in another folder, such as ~/bin. Then take sharing.py away,
        which only uploads need, and start it again.
        Expectata: it serves its page both times, and with the link it knows where sharing.py is.
        Resultata if red: a FileNotFoundError and no dashboard. Or a save of sharing.py goes unnoticed."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "golemetry").symlink_to(golemetry.__file__)
            linked = runpy.run_path(str(Path(tmp, "golemetry")))
            self.assertEqual([path.exists() for path in linked["LOADED_ONCE"]], [True, True])
            for watched in linked["LOADED_ONCE"], [linked["LOADED_ONCE"][0], Path(tmp, "sharing.py")]:
                with mock.patch.object(golemetry, "LOADED_ONCE", watched):
                    self.assertEqual(self.send(golemetry.make_handler(), b"GET / HTTP/1.0\r\n\r\n")[0], 200)

    def test_refresh_one_service_preserves_other_snapshots_and_poll_deadline(self):
        """Replicata: click Gemini just before a full poll, with Claude and Codex cached.
        Expectata: both Antigravity rows change once. The poll is still due on schedule.
        Resultata if red: unrelated reads, stale sibling, double-split weekly total or a postponed poll."""
        reset = NOW + dt.timedelta(days=4)

        def card(service, values, when):
            windows = [guts.Window(name, pct, reset, duration_s=604800) for name, pct in values]
            return guts.Card(service, windows, when)

        later = NOW + dt.timedelta(seconds=guts.POLL_S - 1)
        agy = ["Gemini Models weekly", "Claude and GPT models weekly"]
        initial = [card("Claude plan", [("seven_day", 9), ("Fable weekly", 16)], NOW),
                   card("OpenAI Codex", [("168h", 22)], NOW),
                   card("Antigravity", zip(agy, [90, 80]), NOW)]
        fresh = card("Antigravity", zip(agy, [0, 32]), later)
        # A full poll reads every service once. The click reads only Antigravity.
        others = {c.service: mock.Mock(return_value=c) for c in initial[:2]}
        read = mock.Mock(return_value=fresh)
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW) as clock, \
                mock.patch.object(guts, "fetch_json", fake_fetch), \
                mock.patch.object(guts, "readers", return_value=others | {"Antigravity": read}):
            handler = golemetry.make_handler(initial, NOW)
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            paths = {label: re.search('data-refresh="([^"]+)"', row)[1] for label, row in self.rows(page).items()}
            self.assertEqual(paths["Gemini"], paths["Antigravity Opus/GPT"])
            self.assertEqual(paths["Claude Fable"], paths[NON_FABLE])
            self.assertEqual(len(set(paths.values())), 3)
            clock.return_value = later
            request = f'POST {paths["Gemini"]} HTTP/1.0\r\n'.encode()
            self.assertEqual(self.send(handler, request + b"\r\n")[0], 403)
            auth = b"X-Refresh: 1\r\n\r\n"
            self.assertEqual(self.send(handler, request + b"Host: evil.com\r\n" + auth)[0], 403)
            self.assertEqual(self.send(handler, b"POST /refresh/unknown HTTP/1.0\r\n" + auth)[0], 404)
            read.assert_not_called()
            self.assertEqual(self.send(handler, request + auth)[0], 204)
            read.assert_called_once_with()
            for other in others.values():
                other.assert_not_called()
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            self.assertEqual(self.fetched_ms(page), int(NOW.timestamp() * 1000))
            rows = self.rows(page)
            self.assertEqual(next(iter(rows)), "Gemini")
            for label, pct, stamp in [("Gemini", "0.00%", later), ("Antigravity Opus/GPT", "32.00%", later),
                                      (NON_FABLE, "1.0%", NOW), ("Claude Fable", "16.0%", NOW), ("Codex", "22%", NOW)]:
                self.assertIn(f'>{pct}<', rows[label])
                self.assertIn(f'data-as-of="{int(stamp.timestamp() * 1000)}"', rows[label])
            clock.return_value = NOW + dt.timedelta(seconds=guts.POLL_S)
            self.assertEqual(self.send(handler, b"POST /poll HTTP/1.0\r\n" + auth)[0], 204)
            for other in others.values():
                other.assert_called_once_with()
            self.assertEqual(read.call_count, 2)

    def test_refreshing_every_row_counts_as_refreshing_all(self):
        """Replicata: let a full fetch go stale, then click each service's row refresh, one after another.
        Expectata: the page is dated by the earliest click, as a footer refresh then would have dated it,
        so the stale color clears and the next poll comes a full interval after that click.
        Resultata if red: every reading is fresh, but the page still looks stale and polls right away."""
        reset = NOW + dt.timedelta(days=4)
        names = {"OpenAI Codex": "168h", "GitHub Copilot": "premium_interactions"}

        def card(service):
            return guts.Card(service, [guts.Window(names[service], 10, reset, duration_s=604800)], guts.now())
        reads = {service: mock.Mock(side_effect=lambda s=service: card(s)) for service in names}
        clicks = [NOW + dt.timedelta(seconds=guts.STALE_S + i) for i in range(len(names))]
        auth = b"X-Refresh: 1\r\n\r\n"
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW) as clock, \
                mock.patch.object(guts, "readers", return_value=reads):
            handler = golemetry.make_handler([card(service) for service in names], NOW)
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            paths = [re.search('data-refresh="([^"]+)"', row)[1] for row in self.rows(page).values()]
            self.assertEqual(len(set(paths)), len(names))
            for when, path in zip(clicks, paths):
                clock.return_value = when
                self.assertEqual(self.send(handler, f"POST {path} HTTP/1.0\r\n".encode() + auth)[0], 204)
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            self.assertEqual(self.fetched_ms(page), int(clicks[0].timestamp() * 1000))
            for when, reads_each in [(clicks[0] + dt.timedelta(seconds=guts.POLL_S - 1), 1),
                                     (clicks[0] + dt.timedelta(seconds=guts.POLL_S), 2)]:
                clock.return_value = when
                self.assertEqual(self.send(handler, b"POST /poll HTTP/1.0\r\n" + auth)[0], 204)
                self.assertEqual([read.call_count for read in reads.values()], [reads_each] * len(names))

    def test_each_age_turns_stale_on_its_own_fetch(self):
        """Replicata: fetch Codex and Copilot together, then click Codex's row refresh STALE_S later.
        Expectata: Copilot's age shows the stale color, and Codex's, just refetched, doesn't.
        Resultata if red: both ages look stale because the oldest fetch colors every row."""
        reset = NOW + dt.timedelta(days=4)
        names = {"OpenAI Codex": "168h", "GitHub Copilot": "premium_interactions"}

        def card(service):
            return guts.Card(service, [guts.Window(names[service], 10, reset, duration_s=604800)], guts.now())
        click = NOW + dt.timedelta(seconds=guts.STALE_S)
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW) as clock, \
                mock.patch.object(guts, "readers", return_value={s: lambda s=s: card(s) for s in names}):
            handler = golemetry.make_handler([card(service) for service in names], NOW)
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            path = re.search('data-refresh="([^"]+)"', self.rows(page)["Codex"])[1]
            clock.return_value = click
            self.assertEqual(self.send(handler, f"POST {path} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode())[0], 204)
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
        ages = {label: re.search(r'<time class="([^"]*)" data-as-of=', row)[1]
                for label, row in self.rows(browser_dom(page, click)).items()}
        self.assertEqual(ages, {"Codex": "age", "Copilot": "age is-stale"})

    def test_duet_retry_uses_saved_time(self):
        """Replicata: Duet starts missing. Save an entry and click the row refresh an hour later.
        Expectata: the error clears and the reading is an hour old.
        Resultata if red: a local reread makes an old manual balance look current."""
        full = mock.Mock()
        reads = dict.fromkeys(guts.readers(), full) | {"Claude Duet": guts.duet_card}
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW) as clock, \
                mock.patch.object(guts, "readers", return_value=reads):
            handler = golemetry.make_handler([guts.duet_card()], NOW)
            before = self.rows(self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2])["Claude Duet"]
            self.assertIn("is-error", before)
            path = re.search('data-refresh="([^"]+)"', before)[1]
            guts.set_duet(7, 100)
            clock.return_value = NOW + dt.timedelta(hours=1)
            code, _, _ = self.send(handler, f"POST {path} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode())
            self.assertEqual(code, 204)
            after = self.rows(self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2])["Claude Duet"]
            self.assertIn(">7.00%<", after)
            self.assertIn(f'data-as-of="{int(NOW.timestamp() * 1000)}"', after)
            full.assert_not_called()

    def test_serve_get_post_refresh_and_post_duet(self):
        """Replicata: send raw HTTP wire requests through make_handler() for GET /, POST /refresh/OpenAI%20Codex,
        and POST /duet (with valid/invalid payloads, missing X-Refresh, non-loopback Host, and errors).
        Expectata: GET / returns 200 with Cache-Control: no-store; CSRF/Host guards return 403;
        POST /refresh/OpenAI%20Codex updates HTML (204); POST /duet rejects malformed input (400) and on valid
        '56.40/500' saves duet.json and redraws the page (204); unknown paths return 404.
        Resultata if red: a button does nothing, or any website open in the same browser can press it."""
        send = self.send

        def post_duet(handler_cls, payload, hdrs="X-Refresh: 1\r\n"):
            raw_body = payload.encode("utf-8")
            return send(handler_cls, (
                f"POST /duet HTTP/1.0\r\n{hdrs}Content-Length: {len(raw_body)}\r\n\r\n"
            ).encode("iso-8859-1") + raw_body)

        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        calls = [0]

        def fake_codex():
            # Count reads of this login, including polls.
            calls[0] += 1
            pct = 10.0 if calls[0] == 1 else 25.0
            return guts.Card("OpenAI Codex", [
                guts.Window("168h", pct, at + dt.timedelta(days=5), duration_s=7 * 86400),
            ], at)

        reads = {"Claude Duet": guts.duet_card, "OpenAI Codex": fake_codex}
        with Home().env(), mock.patch.object(guts, "readers", return_value=reads):
            handler_cls = golemetry.make_handler([read() for read in reads.values()], guts.now())
            code, hdrs, body = send(handler_cls, b"GET / HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 200)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertIn(">10%<", body)
            # Missing X-Refresh header must be rejected (CSRF guard).
            code, _, _ = send(handler_cls, b"POST /refresh/OpenAI%20Codex HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 403)
            code, _, _ = post_duet(handler_cls, "56.40/500", hdrs="")
            self.assertEqual(code, 403)
            self.assertEqual(calls[0], 1)
            # Valid POST /refresh/OpenAI%20Codex triggers re-fetch and updates the page.
            code, hdrs, _ = send(handler_cls, b"POST /refresh/OpenAI%20Codex HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
            self.assertEqual(code, 204)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertEqual(calls[0], 2)
            code, _, body = send(handler_cls, b"GET / HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 200)
            self.assertIn(">25%<", body)
            # POST /duet rejects bad payloads, truncated bodies, and non-digit/duplicate Content-Length (400).
            for bad in ("", "56.40", "10/0", "-1/500", "-0/500", "1_000/500", "abc/500", "1" * 65):
                code, _, _ = post_duet(handler_cls, bad)
                self.assertEqual(code, 400, bad)
            code, _, _ = send(handler_cls, b"POST /duet HTTP/1.0\r\nX-Refresh: 1\r\nContent-Length: 5\r\n\r\n1/5")
            self.assertEqual(code, 400)
            code, _, _ = send(handler_cls, b"POST /duet HTTP/1.0\r\nX-Refresh: 1\r\nContent-Length: +5\r\n\r\n1/500")
            self.assertEqual(code, 400)
            code, _, _ = send(handler_cls, b"POST /duet HTTP/1.0\r\nX-Refresh: 1\r\nContent-Length: 1_0\r\n\r\n12345/5000")
            self.assertEqual(code, 400)
            code, _, _ = send(handler_cls, b"POST /duet HTTP/1.0\r\nX-Refresh: 1\r\nContent-Length: 5\r\nContent-Length: 5\r\n\r\n1/500")
            self.assertEqual(code, 400)
            self.assertFalse(os.path.exists(guts.duet_path()))
            # Valid POST /duet saves duet.json, redraws the page, and returns 204.
            code, hdrs, _ = post_duet(handler_cls, "56.40/500")
            self.assertEqual(code, 204)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertEqual(calls[0], 2)
            code, _, body = send(handler_cls, b"GET / HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 200)
            self.assertIn(">11.28%<", body)
            self.assertIn('data-duet="56.4/500"', body)
            code, _, _ = send(handler_cls, b"GET /nope HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 404)
            code, _, _ = send(handler_cls, b"POST /nope HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
            self.assertEqual(code, 404)
            # Loopback Host headers allowed; non-loopback or duplicate Host headers rejected (DNS rebinding guard).
            for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765"):
                code, _, _ = send(handler_cls, f"GET / HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
                self.assertEqual(code, 200, host)
            code, _, _ = send(handler_cls, b"GET / HTTP/1.1\r\nHost: 127.0.0.1:8765\r\nHost: 127.0.0.1:8765\r\n\r\n")
            self.assertEqual(code, 403)
            for bad_host in ("evil.com:8765", "127.0.0.1.evil.com:8765", "[::1]evil:8765", ""):
                code, _, _ = send(handler_cls, f"GET / HTTP/1.1\r\nHost: {bad_host}\r\n\r\n".encode())
                self.assertEqual(code, 403, bad_host)
                code, _, _ = send(handler_cls, f"POST /refresh/OpenAI%20Codex HTTP/1.1\r\nHost: {bad_host}\r\nX-Refresh: 1\r\n\r\n".encode())
                self.assertEqual(code, 403, bad_host)
                code, _, _ = post_duet(handler_cls, "1/500", hdrs=f"Host: {bad_host}\r\nX-Refresh: 1\r\n")
                self.assertEqual(code, 403, bad_host)
            self.assertEqual(calls[0], 2)
            # Replicata: two visible tabs become due together. Only one provider fetch is needed.
            # A protected poll must use an existing fresh snapshot, unlike a manual refresh.
            poll = b"POST /poll HTTP/1.0\r\nX-Refresh: 1\r\n\r\n"
            self.assertEqual(send(handler_cls, b"POST /poll HTTP/1.0\r\n\r\n")[0], 403)
            self.assertEqual(send(handler_cls, poll)[0], 204)
            self.assertEqual(calls[0], 2)
            # A file touched after the fetch must not send a stale tab into a reload loop.
            due = guts.now() + dt.timedelta(seconds=guts.POLL_S + 1)
            with mock.patch.object(guts, "now", return_value=due):
                self.assertEqual(send(handler_cls, poll)[0], 204)
                self.assertEqual(send(handler_cls, poll)[0], 204)
                self.assertEqual(calls[0], 3)
            self.assertEqual(send(handler_cls, poll.replace(b"/poll", b"/refresh/OpenAI%20Codex"))[0], 204)
            self.assertEqual(calls[0], 4)
            # Refresh failure returns 500 (never 0-byte drop).
            with mock.patch.object(guts, "draw_dashboard", side_effect=OSError("disk full")), \
                    contextlib.redirect_stderr(io.StringIO()) as terminal:
                code, _, _ = send(handler_cls, b"POST /refresh/OpenAI%20Codex HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
            self.assertEqual(code, 500)
            self.assertIn("disk full", terminal.getvalue())

    def test_atomic_write_cleans_up_tmp_on_failure(self):
        """Replicata: os.replace raises OSError inside set_duet.
        Expectata: OSError propagates and no orphaned .tmp file remains in data_dir.
        Resultata if red: a full disk goes unnoticed, or each failed save leaves a file behind."""
        with Home().env(), mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                guts.set_duet(56.4, 500)
            leftovers = [n for n in os.listdir(guts.data_dir()) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_main_zero_cli_args_serves_and_opens_browser(self):
        """Replicata: run main([]) with zero CLI arguments and mocked server/browser.
        Expectata: serves a page, opens http://127.0.0.1:8765/ in the browser, prints
        one line with the serving URL, closes server on Ctrl-C, and returns 0 when all cards succeed.
        Resultata if red: a second usage report can disagree with the dashboard."""
        closed = [False]
        opened = []
        class FakeServer:
            def serve_forever(self):
                raise KeyboardInterrupt
            def server_close(self):
                closed[0] = True

        server, buf, errors = FakeServer(), io.StringIO(), io.StringIO()
        with Home(duet={"used_usd": 1, "limit_usd": 500, "updated": NOW.isoformat()}).env(), \
                mock.patch.object(guts, "fetch_json", fake_fetch), \
                mock.patch.object(golemetry, "make_server", return_value=server), \
                mock.patch("webbrowser.open", side_effect=opened.append), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(errors):
            code = golemetry.main([])
            served, _, _ = self.send(server.RequestHandlerClass, b"GET / HTTP/1.0\r\n\r\n")
        url = f"http://127.0.0.1:{golemetry.DEFAULT_PORT}/"
        self.assertEqual(code, 0)
        self.assertEqual(served, 200)
        self.assertTrue(closed[0])
        self.assertEqual(opened, [url])
        self.assertIn(url, buf.getvalue())
        self.assertEqual(len(buf.getvalue().splitlines()), 1)
        self.assertEqual(errors.getvalue(), "")
        # If webbrowser.open raises, server_close must still run (no listening socket leak).
        closed[0] = False
        with Home(duet={"used_usd": 1, "limit_usd": 500, "updated": NOW.isoformat()}).env(), \
                mock.patch.object(guts, "fetch_json", fake_fetch), \
                mock.patch.object(golemetry, "make_server", return_value=FakeServer()), \
                mock.patch("webbrowser.open", side_effect=RuntimeError("no browser")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                golemetry.main([])
        self.assertTrue(closed[0])

    def test_times_in_pacific(self):
        """Replicata: format 02:00 UTC Dec 12. Expectata: 6:00 PM PST Fri Dec 11.
        Resultata if red: a reset date is hours off."""
        t = dt.datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
        self.assertIn("6:00 PM", guts.local(t))  # 02:00 UTC = 18:00 PST the day before
        self.assertIn("Fri Dec 11", guts.local(t))

    def test_second_start_touches_nothing(self):
        """Replicata: start the dashboard while another one holds its port.
        Expectata: it fails before it reads any service or writes any file.
        Resultata if red: two dashboards write to one history. Or a full round of reads can
        refresh a login that the first dashboard is refreshing at the same moment."""
        read = mock.Mock()
        with Home().env(), socket.create_server(("127.0.0.1", 0)) as taken, \
                mock.patch.object(golemetry, "DEFAULT_PORT", taken.getsockname()[1]), \
                mock.patch.object(guts, "readers", return_value={"Claude Duet": read}), \
                mock.patch("webbrowser.open", side_effect=RuntimeError):
            before = os.listdir(guts.data_dir())
            with self.assertRaises(OSError):
                golemetry.main([])
            self.assertEqual(os.listdir(guts.data_dir()), before)
        read.assert_not_called()

    def test_epoch_rejects_bool(self):
        """Replicata: epoch(True). Expectata: AssertionError, not 1970-01-01T00:00:01Z.
        Resultata if red: a flag passes for a reset in 1970."""
        with self.assertRaises(AssertionError):
            guts.epoch(True)

    def test_countdown_subsecond_past_is_past(self):
        """Replicata: a reset 0.5s ago (one with 90% left, one exhausted at 100%).
        Expectata: the unspent window gets infinite urgency (and tick shows −1s); the exhausted one has None.
        Resultata if red: a just-past reset drops out of top urgency or raises ZeroDivisionError."""
        w = guts.Window("168h", 10, NOW - dt.timedelta(milliseconds=500), duration_s=7 * 86400)
        done = guts.Window("168h", 100, NOW - dt.timedelta(milliseconds=500), duration_s=7 * 86400)
        self.assertEqual(guts.urgency(w, NOW), math.inf)
        self.assertIsNone(guts.urgency(done, NOW))

    def test_server_leaves_durations_to_tick(self):
        """Replicata: render a timed bar, then look inside each element whose text tick() rewrites.
        Expectata: the server leaves each one empty; any words around it sit outside it.
        Resultata if red: Python formats durations again, which tick() overwrites as the page loads,
        so edits to that second formatter never reach the screen."""
        w = guts.Window("168h", 10, NOW + dt.timedelta(days=2), duration_s=7 * 86400)
        page = guts.html_page([guts.Card("OpenAI Codex", [w], NOW)], at=NOW)
        # The attributes tick() reads to rewrite an element's text: countdown, reading age.
        for attr in ("data-resets-at", "data-as-of"):
            texts = re.findall(rf'<(\w+) [^>]*{attr}="\d+"[^>]*>(.*?)</\1>', page)
            self.assertTrue(texts, attr)
            for _, text in texts:
                self.assertEqual(text, "", attr)

    def test_tick_writes_durations_and_staleness(self):
        """Replicata: freeze the browser clock the day before spring-forward, then load a page whose
        countdowns and reading age sit at known offsets, including resets in the past and a slightly-ahead
        reading timestamp, with the reading fetched STALE_S ago.
        Expectata: after tick(), each <time> shows its exact duration: thin spaces (\\u2009) between units,
        inner zeros kept after the leading unit, a blank as wide as a digit (\\u2007) where one of these has a single digit,
        signed negative countdowns once a reset has passed,
        non-negative reading age despite clock skew, and 23h across the switch to PDT.
        Every reading age is marked stale.
        Resultata if red: a countdown or age on screen is misformatted or off, or stale readings look current."""
        frozen = dt.datetime(2027, 3, 13, 12, tzinfo=PACIFIC).astimezone(UTC)
        countdowns = {  # seconds from the frozen clock to each reset: what its countdown shows
            6 * 86400 + 7 * 3600 + 8 * 60 + 9: "6d\u2009\u20077h\u2009\u20078m\u2009\u20079s",
            3605: "1h\u2009\u20070m\u2009\u20075s",
            60: "1m\u2009\u20070s",
            10: "10s",
            0: "0s",
            -0.5: "−1s",
            -5: "−5s",
            -3605: "−1h\u2009\u20070m\u2009\u20075s",
        }
        windows = [guts.Window(f"w{i}", 10, frozen + dt.timedelta(seconds=s), duration_s=30 * 86400)
                   for i, s in enumerate(countdowns)]
        spring = dt.datetime(2027, 3, 14, 12, tzinfo=PACIFIC)
        windows.append(guts.Window("spring", 10, spring, duration_s=30 * 86400))
        reading = frozen - dt.timedelta(seconds=63)
        ahead = frozen + dt.timedelta(seconds=2)
        fetched = frozen - dt.timedelta(seconds=guts.STALE_S)
        page = guts.html_page([
            guts.Card("plan", windows, reading),
            guts.Card("skew", [guts.Window("w", 10, frozen + dt.timedelta(hours=1), duration_s=3600)], ahead),
        ], at=frozen, fetched={"plan": fetched, "skew": fetched})

        def ms(t):
            return int(t.timestamp() * 1000)
        expected = {("data-resets-at", ms(frozen + dt.timedelta(seconds=s))): text for s, text in countdowns.items()}
        expected["data-resets-at", ms(spring)] = "23h\u2009\u20070m\u2009\u20070s"
        expected["data-resets-at", ms(frozen + dt.timedelta(hours=1))] = "1h\u2009\u20070m\u2009\u20070s"
        expected["data-as-of", ms(reading)] = "1m\u2009\u20073s"
        expected["data-as-of", ms(ahead)] = "0s"
        dom = re.sub("</?small>", "", browser_dom(page, frozen))
        shown = {}
        # The first data attribute holds the time a duration is measured from; data-fetched-at follows it.
        for attr, stamp, text in re.findall(r'<time [^>]*?(data-[a-z-]+)="(\d+)"[^>]*>([^<]*)</time>', dom):
            # Every row of the card repeats its age, so repeats must agree.
            self.assertEqual(shown.setdefault((attr, int(stamp)), text), text)
        self.assertEqual(shown, expected)
        self.assertEqual(set(re.findall(r'<time class="([^"]*)" data-as-of=', dom)), {"age is-stale"})

    def test_failed_poll_waits_a_full_interval(self):
        """Replicata: serve a page whose last fetch is a full interval old, fail every POST,
        and let ten seconds of browser time pass with the clock frozen.
        Expectata: exactly one POST /poll: the poll fires at once, and after it fails the next one waits.
        Resultata if red: the poll never fires, or a failed poll repeats every second."""
        reset = NOW + dt.timedelta(days=4)
        card = guts.Card("OpenAI Codex", [guts.Window("168h", 10, reset, duration_s=604800)], NOW)
        page = guts.html_page([card], at=NOW, fetched={"OpenAI Codex": NOW - dt.timedelta(seconds=guts.POLL_S)})
        posts, dom = browser_session(page, NOW, 10)
        self.assertEqual(posts, ["/poll"])
        self.assertIn("is-refresh-error", self.rows(dom)["Codex"])

    def test_negative_pct_bar_clamped_to_zero(self):
        """Replicata: window with negative used_pct. Expectata: bar width clamped to 0.0%.
        Resultata if red: the bar's width is negative, which the browser ignores."""
        c = guts.Card("Test", [guts.Window("w", -20.0, None)], NOW)
        page = guts.html_page([c], at=NOW)
        self.assertIn("width:0.0%", page)
        self.assertNotIn("width:-", page)


class HarnessQuals(unittest.TestCase):
    @contextlib.contextmanager
    def stand_in(self, script):
        """A shell script in Chrome's place."""
        with tempfile.TemporaryDirectory() as tmp:
            chrome = Path(tmp, "chrome")
            chrome.write_text(f"#!/bin/sh\n{script}\n")
            chrome.chmod(0o755)
            with mock.patch.dict(globals(), CHROME=str(chrome)):
                yield chrome

    def test_chrome_that_dies_says_why(self):
        """Replicata: Chrome dies before it has sent the DOM and leaves its reason on stderr.
        Expectata: the qual that needed the DOM fails with that reason.
        Resultata if red: an error from cleaning up after Chrome hides why it died (seen Dec 20 and 21)."""
        with self.stand_in("echo 'out of luck' >&2"), self.assertRaisesRegex(AssertionError, "out of luck"):
            chrome_dom("about:blank")

    def test_page_has_the_focus_when_its_scripts_run(self):
        """Replicata: on a busy machine, a page's script moves the focus to a button and looks at the result.
        Expectata: the button's focus handler has run.
        Resultata if red: Chrome gives the page the focus later, so quals about focus fail or pass by luck
        (seen Dec 21, when no tooltip opened)."""
        for _ in range(5):  # Without the emulation of the focus, about one page in three would still have it in time.
            self.assertIn("button: focused", browser_dom("""<!DOCTYPE html><html><body><button></button><script>
              const button = document.querySelector("button");
              button.onfocus = () => button.textContent = "focused";
              button.focus();
              document.body.append(`button: ${button.textContent}`);
            </script></body></html>""", NOW))

    def test_page_finds_nothing_that_another_one_stored(self):
        """Replicata: open a page that stores something in the browser, and then open it again.
        Expectata: both times it finds nothing there.
        Resultata if red: all quals share one Chrome, so whether one passes depends on those that ran before it."""
        for _ in range(2):
            self.assertIn("found: null", browser_dom("""<!DOCTYPE html><html><body><script>
              document.body.append(`found: ${localStorage.getItem("order")}`);
              localStorage.setItem("order", "something");
            </script></body></html>""", NOW))

    def test_chrome_that_died_spares_the_next_page(self):
        """Replicata: Chrome dies while a qual waits for its page. Another qual opens a page.
        Expectata: that one has a new Chrome.
        Resultata if red: one crash turns all browser quals after it red."""
        with self.stand_in('echo started >> "$0.log"') as chrome:
            for _ in range(2):
                with self.assertRaises(AssertionError):
                    chrome_dom("about:blank")
            self.assertEqual(Path(f"{chrome}.log").read_text(), "started\n" * 2)

    def test_page_that_crashes_is_given_up_at_once(self):
        """Replicata: the process that draws a page dies while a qual waits for the page. Chrome itself goes on, and reports it.
        Expectata: the qual is red at once and says why.
        Resultata if red: it is red only after three minutes, and says no more than "timed out"."""
        with self.stand_in("""printf '{"method": "Inspector.targetCrashed"}\\0' >&4"""), \
                self.assertRaisesRegex(AssertionError, "targetCrashed"):
            chrome_dom("about:blank")

    def test_page_that_never_comes_to_rest_is_given_up(self):
        """Replicata: the app has a fault that makes its page reload itself without end. Chrome reports each reload.
        Expectata: the qual that waits for the page is red once its time is up.
        Resultata if red: it waits forever, and all quals after it wait, too."""
        with self.stand_in("while [ $SECONDS -lt 5 ]; do printf '{}\\0' >&4; done; echo 'waited to the end' >&2"), \
                mock.patch.dict(globals(), CHROME_TIMEOUT_S=1), self.assertRaises((AssertionError, TimeoutError)) as c:
            chrome_dom("about:blank")
        self.assertNotIn("waited to the end", str(c.exception))

    class Sample(unittest.TestCase):
        """What the next two quals run. Each process that runs some of these leaves a file that says where its code is from.
        unittest doesn't find a class inside another one by itself."""

        def setUp(self):
            Path(os.environ["SAMPLES"], str(os.getpid())).write_text(str(Path(__file__).resolve().parent))

        def green(self):
            pass

        def red(self):
            with self.subTest("out of luck"):
                self.fail()

        def skipped(self):
            self.skipTest("")

        def in_company(self):
            """Waits until a second process runs one of these, too."""
            deadline = time.monotonic() + 60
            while len(os.listdir(os.environ["SAMPLES"])) == 1:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)

    def test_quals_run_side_by_side_where_there_is_room(self):
        """Replicata: run five quals, two of them red, on a machine with room for one at a time, and on one with room for three.
        Expectata: all five ran, and the report says what is wrong with each red one. On the first machine, all ran in this process.
        On the second, some ran in two other processes at the same time, from the files as they were when this one started.
        Resultata if red: the quals slow down everything else on the human's machine (Dec 25), or take longer than they need to.
        Or a run looks green although a qual is red."""
        here, copy = Path(__file__).resolve().parent, Path(SANDBOX).resolve()
        no_modules = SimpleNamespace(loadTestsFromModule=lambda module: [])
        for room, names, folders in ((1, ("green", "red", "green", "red", "green"), [here]),
                                     (3, ("in_company", "in_company", "red", "green", "red"), [copy, copy, here])):
            with self.subTest(room=room), tempfile.TemporaryDirectory() as samples, \
                    mock.patch.dict(os.environ, SAMPLES=samples), mock.patch.dict(globals(), lanes=lambda: room):
                five = unittest.TestSuite([unittest.TestSuite(map(self.Sample, names))])
                result = load_tests(no_modules, five, None).run(unittest.TestResult())
                self.assertCountEqual([path.read_text() for path in Path(samples).iterdir()], map(str, folders))
                self.assertEqual((result.testsRun, len(result.failures)), (5, 2))
                for said in (f"{qual} {text}" for qual, text in result.failures):
                    self.assertIn("out of luck", said)
                    self.assertNotIn("in_company", said)

    def test_skipped_qual_in_another_process_shows(self):
        """Replicata: run two quals side by side. The one in the other process is skipped.
        Expectata: the report shows it.
        Resultata if red: a run looks green although a qual didn't run."""
        with tempfile.TemporaryDirectory() as samples, mock.patch.dict(os.environ, SAMPLES=samples), \
                mock.patch.dict(globals(), lanes=lambda: 2):
            result = SideBySide(map(self.Sample, ("green", "skipped"))).run(unittest.TestResult())
        self.assertTrue(result.skipped or result.failures)

    def test_lanes_follow_idle_processors_and_free_memory(self):
        """Replicata: start a run while the processors have more or less to do, with and without memory pressure.
        Expectata: one qual at a time for each quarter of the processors that was idle in the last second, but at least one, and
        only one if macOS reports memory pressure.
        Resultata if red: a run is slower than it has to be, or slows down everything else."""
        for now, pressure, expected in (("  0  0 100", 1, 4), (" 30 20 50", 1, 2), (" 30 21 49", 1, 1), (" 70 30  0", 1, 1),
                                        ("  0  0 100", 2, 1)):
            # iostat's first report is the average since the Mac was started. The last argument is the number of reports.
            said = dict(iostat=lambda count: "\n".join(["      cpu", " us sy id", " 13 12 75", now][:2 + int(count)]),
                        sysctl=lambda name: str(pressure))
            with self.subTest(now=now, pressure=pressure), \
                    mock.patch.object(subprocess, "check_output", lambda command, text: said[Path(command[0]).name](command[-1])):
                self.assertEqual(lanes(), expected)


def lanes():
    """How many quals the machine can comfortably run at a time: one for each quarter of its processors' time that was idle over the
    last second, but one in any case, and only one while macOS reports memory pressure."""
    idle = subprocess.check_output(["/usr/sbin/iostat", "-dC", "-n", "0", "-w", "1", "-c", "2"], text=True).split()[-1]
    pressure = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"], text=True)
    return max(1, int(idle) // 25 * (int(pressure) == 1))  # 1 is no pressure, 2 a warning, and 4 is critical.


class SideBySide(unittest.TestSuite):
    """Quals that run in as many lanes as the machine has room for when the run starts. The first lane is this process, and each
    other one is a process of its own."""

    def run(self, result):
        quals, count = list(self), lanes()
        mine, *others = (quals[lane::count] for lane in range(count))
        # The other lanes load the copies of the files. The real ones may have been saved again by then.
        load = f"import sys, unittest; sys.path[0] = {SANDBOX!r}; unittest.main(None)"
        others = [(share, subprocess.Popen([sys.executable, "-W", "error", "-c", load, *(qual.id() for qual in share)],
                                           stderr=subprocess.PIPE, text=True)) for share in others if share]
        unittest.TestSuite(mine).run(result)
        for share, process in others:
            def in_another_process():
                said = process.communicate()[1]
                # A bare OK also says that all of them ran, and that none was skipped.
                assert process.returncode == 0 and "\n\nOK\n" in said, f"{process.returncode}\n{said}"
            unittest.FunctionTestCase(in_another_process, description=f"{len(share)} quals").run(result)
            result.testsRun += len(share) - 1  # unittest took them for one.
        return result


def load_tests(loader, suite, pattern):
    for module in ("graphs_quals", "benefits_quals", "tokens_quals", "dashboard_quals", "sharing_quals",
                   "switch_quals", "settings_quals"):
        # With loadTestsFromName, a module that can't be imported would fail below, without the reason.
        suite.addTests(loader.loadTestsFromModule(__import__(module)))
    return SideBySide(itertools.chain.from_iterable(suite))


if __name__ == "__main__":
    unittest.main("quals", verbosity=2)  # The other lanes wouldn't find these quals as parts of __main__.
