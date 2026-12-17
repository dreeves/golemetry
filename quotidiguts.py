"""Guts of Quotidian -- what quotidian.py is a wrapper for

Terminology:
  card    = one service's fetch result: its windows, error, and as-of time.
  window  = one usage limit with optional reset time and duration (e.g. Claude seven_day).
  burst   = short-term nested throttle cap (e.g. 5h inside 7d); excluded from waste-priority ranking.
  as-of   = when the service's numbers were true: fetch/snapshot time for live sources, entry time for Duet.
  pace    = rate needed to use the remaining quota by reset, as a multiple of the normal rate over the full window.
"""
import contextlib
import dataclasses
import datetime as dt
import decimal
import functools
import glob
import hashlib
import html
import http.server
import json
import math
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

assert sys.version_info >= (3, 11), "needs Python 3.11+ (for datetime.fromisoformat on ISO 8601 with Z)"

TZ = ZoneInfo("America/Los_Angeles")
DEFAULT_PORT = 8765
DASHBOARD_URL = f"http://127.0.0.1:{DEFAULT_PORT}/"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CODEX_TIMEOUT_S = 25
CLI_TIMEOUT_S = 25
CLAUDE_WINDOW_S = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
AGY_WINDOW_S = {"5h": 5 * 3600, "weekly": 7 * 86400}
STALE_S = 900
POLL_S = 5 * 60
SOURCE = os.path.abspath(__file__)
REVISION = os.stat(SOURCE).st_mtime_ns

L = { # stringles
    "preview_alt": "A Q-shaped clock with progress bars",
    "fable_limit": "Exceeding this eats into Fable's quota (this is wasteful if we prefer Fable to Opus)",
    "assumptions": "Settings",
    "size_help": "Estimates of relative amounts of total tokens in each quota.",
    "save": "Save",
    "weekly_total": "{total:g}% of total weekly quota used",
    "bad_split": "Some kind of error about how Fable should be allocated half the weekly Claude quota.",
    # "No number yet. Click the — to enter used/limit."
    "duet_missing": "Nullus numerus adhuc. Preme — in linea Claude Duet ut CONSUMPTUM/LIMES scribas.",
    # "Bad Duet numbers (need used >= 0 and limit > 0): {used}, {limit}"
    "duet_bad_numbers": "Numeri Duet vitiosi (consumptum >= 0, limes > 0): {used}, {limit}",
    # "No Claude Code login found ({where})."
    "claude_no_login": "Nulla tessera Claude Code inventa: {where}",
    # "The Claude Code login at {where} belongs to organization {found}, not {expected}."
    "claude_wrong_org": "Tessera Claude Code ({where}) societatis {found} est, non {expected}.",
    # "The Claude Code login at {where} has expired and Claude Code did not refresh it. Sign in again:
    # CLAUDE_CONFIG_DIR={folder} {exe} auth login. Claude Code said: {said}"
    "claude_stale_login": ("Tessera Claude Code ({where}) exspiravit nec a Claude Code renovata est. Iterum intra: "
                           "CLAUDE_CONFIG_DIR={folder} {exe} auth login. Claude Code dixit: {said}"),
    # "Can't find Claude Code (`claude`) on PATH or in its VS Code extension."
    "claude_missing": "Programma `claude` nec in PATH nec in extensione VS Code inventum.",
    # "Can't find `codex` on PATH."
    "codex_missing": "Programma `codex` in PATH non inventum.",
    # "codex app-server didn't respond in {s} seconds."
    "codex_timeout": "codex app-server non respondit intra {s} secundas.",
    # "codex app-server quit without replying."
    "codex_eof": "codex app-server sine responso exiit.",
    # "No Codex login found: {folder} is missing. To make one: mkdir {folder} && CODEX_HOME={folder} codex login"
    "codex_no_folder": ("Nulla tessera Codex inventa: {folder} deest. Ut fiat: "
                        "mkdir {folder} && CODEX_HOME={folder} codex login"),
    # "codex app-server, run with CODEX_HOME={folder}, answered: {error}. If the login is missing or has
    # lapsed, sign in again: CODEX_HOME={folder} codex login"
    "codex_refused": ("codex app-server, cui CODEX_HOME={folder}, respondit: {error}. Si tessera deest aut "
                      "exspiravit, iterum intra: CODEX_HOME={folder} codex login"),
    # "The Codex login in {folder} belongs to account {found}, not {expected}. Sign in again and pick the
    # other account: CODEX_HOME={folder} codex login"
    "codex_wrong_account": ("Tessera Codex ({folder}) rationis {found} est, non {expected}. Iterum intra et "
                            "alteram rationem elige: CODEX_HOME={folder} codex login"),
    # "Can't find `agy`."
    "agy_missing": "Programma `agy` non inventum.",
    # "Can't find `gh` on PATH."
    "gh_missing": "Programma `gh` in PATH non inventum.",
    # "Takes no arguments. Just run: python3 quotidian.py"
    "no_cli_args": "Nulla argumenta admittuntur; curre: python3 quotidian.py",
}

@dataclasses.dataclass(frozen=True)
class ClaudeLogin:
    """One Claude Code login the dashboard reads."""
    config_dir: str  # The CLAUDE_CONFIG_DIR it was made with, relative to HOME.
    org: str  # UUID of the organization whose quota its bars show. Claude Code stores it beside the token.
    pool: str  # Label of its weekly pool when no Fable limit splits the pool in two.


# Each Claude Code login the dashboard reads, by service. Both are the dashboard's own, apart from the
# login in Claude Code's default folder, ~/.claude, which `/` → Switch account replaces.
CLAUDE_LOGINS = {
    "Claude plan": ClaudeLogin(".claude-personal", "b97f0e93-1763-4e81-8cf4-64989d5c3510", "Claude"),
    # TODO: METU labels proposed by Opus, awaiting the human's approval: the METU Atlas Group login's
    # weekly pool here, and its Fable and non-Fable halves in BAR_META.
    "Claude METU": ClaudeLogin(".claude-metu", "e93a0f06-c81a-4c16-a925-458115d363d5", "METU"),
}

@dataclasses.dataclass(frozen=True)
class CodexLogin:
    """One Codex login the dashboard reads."""
    home: str  # The CODEX_HOME it was made with, relative to HOME.
    account: str  # Id of the ChatGPT account whose quota its bar shows, as the rate-limits reply's accountId.


# Each Codex login the dashboard reads, by service. Both are the dashboard's own, apart from the login in
# Codex's default folder, ~/.codex, which signing in from the Codex CLI, its VS Code extension or the
# ChatGPT app replaces.
CODEX_LOGINS = {
    "OpenAI Codex": CodexLogin(".codex-personal", "7b0d0bad-68cc-43bc-981f-3a5df4a32504"),
    # TODO: METU names proposed by Fable, awaiting the human's approval: this service's name, and its
    # bar's label in BAR_META.
    "Codex METU": CodexLogin(".codex-metu", "a1f2d114-7ac7-4426-954e-3482d2549ca7"),
}

# Exact display names and color tokens for each quota bar in the HTML UI (SPOT).
BAR_META = {
    ("Claude plan", "Fable weekly"): ("Claude Fable", "--c-orange"),
    ("Claude plan", "seven_day"): ("Claude non-Fable", "--c-pink"),
    ("Claude METU", "Fable weekly"): ("METU Fable", "--c-orange"),
    ("Claude METU", "seven_day"): ("METU non-Fable", "--c-pink"),
    ("OpenAI Codex", "168h"): ("Codex", "--c-blue"),
    ("Codex METU", "168h"): ("METU Codex", "--c-blue"),
    ("Antigravity", "Gemini Models weekly"): ("Gemini", "--c-green"),
    ("Antigravity", "Claude and GPT models weekly"): ("Antigravity Opus/GPT", "--c-purple"),
    ("Claude Duet", "credit"): ("Claude Duet", "--c-yellow"),
    ("GitHub Copilot", "premium_interactions"): ("Copilot", "--c-teal"),
}

# A size is the work a full bar buys, in full Codex weeks. Keep storage keys independent of UI copy.
SIZE_KEYS = {f"{service}/{name}" for service, name in BAR_META if service not in ("OpenAI Codex", "Claude Duet")}


@dataclasses.dataclass
class Window:
    name: str
    used_pct: float | None  # None = the service didn't say; drawn grayed out
    resets_at: dt.datetime | None
    duration_s: float | None = None
    burst: bool = False
    edit_value: str = ""
    lost_pct: float = 0.0  # Fable budget taken by other models, separate from actual Fable usage
    budget_hint: str = ""


@dataclasses.dataclass
class Card:
    service: str
    windows: list[Window]
    as_of: dt.datetime
    error: str | None = None


# Cached cards and windows outlive a reload. Keep calculations off those instances.
def exhausted(w):
    return w.used_pct is not None and w.used_pct + w.lost_pct >= 100.0


def fable_window(card):
    return next((w for w in card.windows if w.name == "Fable weekly"), None)


@dataclasses.dataclass
class PriorityRow:
    card: Card
    window: Window
    pace: float | None
    size: float | None = None

    @property
    def key(self):
        # The whole pool cannot inherit an estimate for just its non-Fable half.
        if self.window.name == "seven_day" and fable_window(self.card) is None:
            return None
        return f"{self.card.service}/{self.window.name}"

    @property
    def weeks(self):
        return self.window.duration_s / (7 * 86400)

    @property
    def priority(self):
        # Equal work per day is implicit in the original pace ranking.
        size = self.weeks if self.size is None else self.size
        return self.pace * (size / self.weeks) if self.pace is not None else 0.0


# ------------------------------------------------------------------ shared helpers

def now():
    return dt.datetime.now(dt.timezone.utc)


def home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


def data_dir():
    return os.path.dirname(os.path.abspath(__file__))


def html_path():
    return os.path.join(data_dir(), "dashboard.html")


def duet_path():
    return os.path.join(data_dir(), "duet.json")


def assumptions_path():
    return os.path.join(data_dir(), "assumptions.json")


def iso(s):
    t = dt.datetime.fromisoformat(s)
    assert t.tzinfo is not None, f"timestamp without a time zone: {s!r}"
    return t


def opt_iso(s):
    return None if s is None else iso(s)


def check_optional_dict(val, name):
    assert val is None or isinstance(val, dict), f"{name} not a dict: {val!r}"


def num(x):
    assert isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x), f"not a number: {x!r}"
    return float(x)


def epoch(seconds):
    return dt.datetime.fromtimestamp(num(seconds), dt.timezone.utc)


def clamp(p):
    return min(max(p, 0.0), 100.0)


def diff_s(a, b):
    """Real elapsed seconds (a - b) in UTC, avoiding PEP 495 DST wall-clock drift."""
    return (a.astimezone(dt.timezone.utc) - b.astimezone(dt.timezone.utc)).total_seconds()


def local(t):
    return t.astimezone(TZ).strftime("%a %b %-d, %-I:%M %p %Z")


def used_2dp(p):
    """Round usage to hundredths without showing 100% while quota remains."""
    r = round(p, 2) + 0.0
    return min(r, 99.99) if p < 100.0 else r


# Decimal places supported even at a whole percentage. Codex reports whole points,
# Claude and Copilot report tenths, and the other two sources give ratios.
PCT_PLACES = {**dict.fromkeys(CLAUDE_LOGINS, 1), **dict.fromkeys(CODEX_LOGINS, 0), "GitHub Copilot": 1,
              "Antigravity": 2, "Claude Duet": 2}


def format_pct(p, service):
    """Keep any finer reading the provider actually supplied, up to hundredths."""
    value = used_2dp(p)
    places = next(n for n in range(PCT_PLACES.get(service, 0), 3) if round(value, n) == value)
    return f"{value:.{places}f}%"


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def atomic_write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def fetch_json(url, headers):
    """GET JSON. Any HTTP error raises, with up to 300 bytes of the server's words."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        with e:
            raise RuntimeError(f"HTTP {e.code} {url}: {e.read(300).decode(errors='replace')}") from None


def run_cli_json(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
    assert r.returncode == 0, f"{cmd[0]} exited {r.returncode}: {r.stderr.strip() or r.stdout.strip()[:300]}"
    return json.loads(r.stdout)


def make_card(service, read):
    """The one place errors are caught: whatever `read` raises becomes the card's error banner."""
    try:
        windows, as_of = read()
        return Card(service, windows, as_of)
    except Exception as e:
        return Card(service, [], now(), error=f"{type(e).__name__}: {e}")


def token_str(tok, msg):
    assert isinstance(tok, str) and tok, msg
    return tok


# ------------------------------------------------------------------ Claude plan (unofficial)

def read_claude_login(login):
    """One stored Claude Code login and where it is. Claude Code keeps a login made with CLAUDE_CONFIG_DIR
    in a macOS Keychain item suffixed with the first 8 hex digits of the SHA-256 of that exact path (as
    Claude Code 2.1.348 named them on Dec 16), elsewhere in .credentials.json in that folder."""
    folder = home(login.config_dir)
    if platform.system() == "Darwin":
        where = f"Keychain: Claude Code-credentials-{hashlib.sha256(folder.encode()).hexdigest()[:8]}"
        r = subprocess.run(["security", "find-generic-password", "-s", where.removeprefix("Keychain: "), "-w"],
                           capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, L["claude_no_login"].format(where=where)
        stored = json.loads(r.stdout)
    else:
        where = os.path.join(folder, ".credentials.json")
        assert os.path.exists(where), L["claude_no_login"].format(where=where)
        stored = read_json(where)
    return where, stored["claudeAiOauth"]


def claude_exe():
    """Claude Code's own program: on PATH, or in its VS Code extension, which has one folder per version."""
    def version(folder):
        return [int(n) for n in re.search(r"claude-code-(\d+)\.(\d+)\.(\d+)", folder).groups()]
    extensions = sorted(glob.glob(home(".vscode", "extensions", "anthropic.claude-code-*", "resources", "native-binary")),
                        key=version, reverse=True)
    exe = shutil.which("claude", path=os.pathsep.join(filter(None, [os.environ.get("PATH"), *extensions])))
    assert exe, L["claude_missing"]
    return exe


def claude_token(login):
    """The access token of one of the dashboard's Claude Code logins, checked to be unexpired and to
    belong to the organization its bars are labeled for."""
    folder = home(login.config_dir)
    where, oauth = read_claude_login(login)
    said = ""
    # An access token lasts 8 hours and no session uses these logins. Asked for usage, which takes no
    # model call, Claude Code refreshes an expired token itself.
    if epoch(oauth["expiresAt"] / 1000) <= now():
        r = subprocess.run([claude_exe(), "-p", "/usage"], env={**os.environ, "CLAUDE_CONFIG_DIR": folder}, cwd=folder,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
        said = (r.stderr.strip() or r.stdout.strip())[:300]
        where, oauth = read_claude_login(login)
    assert epoch(oauth["expiresAt"] / 1000) > now(), L["claude_stale_login"].format(
        where=where, folder=folder, exe=claude_exe(), said=said)
    token = token_str(oauth["accessToken"], L["claude_no_login"].format(where=where))
    # Switching accounts in Claude Code replaces the login a folder holds, and each token reports its own organization.
    found = oauth["organizationUuid"]
    assert found == login.org, L["claude_wrong_org"].format(where=where, found=found, expected=login.org)
    return token


def check_extra_usage(eu):
    if (isinstance(eu, dict) and eu.get("is_enabled") is True and eu.get("used_credits") is not None
            and eu.get("monthly_limit") is not None and eu.get("utilization") is not None):
        num(eu["utilization"])
        num(eu["used_credits"])
        num(eu["monthly_limit"])
        dp = eu.get("decimal_places")
        assert dp is None or (type(dp) is int and dp >= 0), f"decimal_places not a non-negative int: {dp!r}"


def parse_claude(d):
    bd = d.get("seven_day_breakdown")
    check_optional_dict(bd, "seven_day_breakdown")
    bd_start = None
    if bd is not None:
        assert isinstance(bd["rows"], list), f"seven_day_breakdown.rows not a list: {bd['rows']!r}"
        for r in bd["rows"]:
            assert isinstance(r["display_name"], str), f"display_name not a str: {r['display_name']!r}"
            num(r["percent_of_limit"])
        bd_start = opt_iso(bd.get("window_started_at"))

    def precise(d, key):
        """Each percentage comes twice: whole, rounded up (38 for 37.4), and to tenths in `<key>_precise`."""
        whole, fine = num(d[key]), num(d[f"{key}_precise"])
        assert abs(whole - fine) <= 1, f"{key}_precise {fine!r} disagrees with {key} {whole!r}"
        return fine

    # Top-level objects with `utilization` and `resets_at` are windows, named by their API key.
    windows = []
    for k, v in d.items():
        if isinstance(v, dict) and "utilization" in v and "resets_at" in v:
            resets = opt_iso(v["resets_at"])
            if k == "seven_day" and resets is not None and bd_start is not None:
                dur = diff_s(resets, bd_start)
                assert dur > 0, f"seven_day duration must be positive: {dur!r}"
            else:
                dur = 7 * 86400 if k.startswith("seven_day_") else CLAUDE_WINDOW_S.get(k)
            windows.append(Window(k, precise(v, "utilization"), resets, duration_s=dur, burst=(k == "five_hour")))

    # `limits` repeats the top-level windows unscoped (`scope: null`); model-scoped entries (e.g. Fable weekly) are new.
    limits = d.get("limits")
    limits = [] if limits is None else limits
    assert isinstance(limits, list), f"limits not a list: {limits!r}"
    shares_raw = d.get("weekly_scoped_shares")
    shares_raw = [] if shares_raw is None else shares_raw
    assert isinstance(shares_raw, list), f"weekly_scoped_shares not a list: {shares_raw!r}"
    shares = {}
    for s in shares_raw:
        idx = s["limit_index"]
        assert type(idx) is int, f"limit_index not an int: {idx!r}"
        shares[idx] = s
    for i, x in enumerate(limits):
        if x.get("scope") is not None:
            sh = shares.get(i)
            if sh is not None:
                num(sh["used_percent_of_weekly"])
                num(sh["allowance_percent_of_weekly"])
            dur = 7 * 86400 if x["group"] == "weekly" else None
            name = f"{x['scope']['model']['display_name']} {x['group']}"
            if name == "Fable weekly":
                assert any(w.name == "seven_day" for w in windows), L["bad_split"]
                assert sh is None or sh["allowance_percent_of_weekly"] == 50, L["bad_split"]
            windows.append(Window(name, precise(x, "percent"), opt_iso(x["resets_at"]), duration_s=dur))

    check_extra_usage(d.get("extra_usage"))
    return windows, now()


def claude_card(service):
    def read():
        token = claude_token(CLAUDE_LOGINS[service])
        return parse_claude(fetch_json(CLAUDE_USAGE_URL, {
            "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json", "User-Agent": "usage-dashboard"}))
    return make_card(service, read)


def dashboard_card(card):
    """Split a Claude login's weekly pool for the dashboard. Keep cached readings intact across redraws."""
    if card.service not in CLAUDE_LOGINS:
        return card
    windows = {w.name: dataclasses.replace(w) for w in card.windows}
    if "Fable weekly" in windows:
        other, fable = windows["seven_day"], windows["Fable weekly"]
        total = other.used_pct
        # Each budget is half the pool. A weekly point is two points on either bar.
        shared_left = 2 * max(0.0, 100 - total)
        # The provider rounds the two percentages independently.
        other.used_pct = max(0.0, 2 * total - fable.used_pct)
        fable.lost_pct = max(0.0, 100 - fable.used_pct - shared_left)
        lines = [L["weekly_total"].format(total=total)]
        for w in (other, fable):
            label, _ = bar_meta(card, w.name)
            lines.append(f"{label} · {w.used_pct / 2:g}% ÷ 50% → {format_pct(w.used_pct, card.service)}")
        other.budget_hint = fable.budget_hint = "\n".join(lines)
    return dataclasses.replace(card, windows=list(windows.values()))


# ------------------------------------------------------------------ Codex (official app-server)

def codex_rate_limits(login):
    """Ask `codex app-server` (JSON-RPC over stdio, one JSON object per line) for account/rateLimits/read,
    signed in as the login in `login`'s folder. Codex refreshes that login itself."""
    exe = shutil.which("codex")
    assert exe, L["codex_missing"]
    folder = home(login.home)
    assert os.path.isdir(folder), L["codex_no_folder"].format(folder=folder)
    p = subprocess.Popen([exe, "app-server"], env={**os.environ, "CODEX_HOME": folder}, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    lines = queue.Queue()

    def pump():
        try:
            for x in p.stdout:
                lines.put(x)
        finally:
            lines.put(None)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    deadline = time.monotonic() + CODEX_TIMEOUT_S

    def send(msg):
        try:
            p.stdin.write(json.dumps(msg) + "\n")
            p.stdin.flush()
        except BrokenPipeError:
            raise AssertionError(L["codex_eof"]) from None

    def reply(rid):
        while True:  # skip notifications and server requests until the reply with our id
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            raw = lines.get(timeout=remaining)
            assert raw is not None, L["codex_eof"]
            msg = json.loads(raw)
            if msg.get("id") == rid and type(msg.get("id")) is int and "method" not in msg:
                assert "error" not in msg, L["codex_refused"].format(folder=folder, error=msg["error"])
                return msg["result"]

    try:
        send({"id": 0, "method": "initialize",
              "params": {"clientInfo": {"name": "usage_dashboard", "title": None, "version": "1"}}})
        reply(0)
        send({"method": "initialized"})
        send({"id": 1, "method": "account/rateLimits/read"})
        r = reply(1)
        # Signing in again can put another account's login in a folder. The reply names the account it describes.
        found = r["accountId"]
        assert found == login.account, L["codex_wrong_account"].format(
            folder=folder, found=found, expected=login.account)
        return r
    except queue.Empty:
        raise TimeoutError(L["codex_timeout"].format(s=CODEX_TIMEOUT_S)) from None
    finally:
        p.kill()
        p.wait()
        reader.join(timeout=1)
        with contextlib.suppress(ValueError):
            p.stdout.close()
        with contextlib.suppress(BrokenPipeError, ValueError):
            p.stdin.close()


def parse_codex(r):
    # rateLimits is the main "codex" bucket. Windows are named by length: 5h, 168h (= 7 days).
    s = r["rateLimits"]
    windows = []
    for w in (s["primary"], s["secondary"]):
        if w is not None:
            mins = num(w["windowDurationMins"])
            assert mins > 0, f"windowDurationMins must be positive: {mins!r}"
            windows.append(Window(f"{mins / 60:g}h", num(w["usedPercent"]), epoch(w["resetsAt"]),
                                  duration_s=mins * 60, burst=(mins <= 360)))
    check_optional_dict(s["credits"], "credits")
    check_optional_dict(r["rateLimitResetCredits"], "rateLimitResetCredits")
    return windows, now()


def codex_card(service):
    return make_card(service, lambda: parse_codex(codex_rate_limits(CODEX_LOGINS[service])))


# ------------------------------------------------------------------ Antigravity (official agy CLI)

def agy_usage():
    search_path = os.pathsep.join(filter(None, [os.environ.get("PATH"), home(".gemini", "bin")]))
    exe = shutil.which("agy", path=search_path)
    assert exe, L["agy_missing"]
    return run_cli_json([exe, "usage", "--json"])


def parse_antigravity(d):
    assert d["status"] == "SUCCESS", f"agy status: {d['status']!r}"
    windows = []
    for g in d["command"]["data"]["groups"]:
        for b in g["buckets"]:
            win_kind = b["window"]
            rem = b.get("remaining_fraction")
            used = None if rem is None else 100 * (1 - num(rem))
            windows.append(Window(f"{g['name']} {win_kind}", used, opt_iso(b.get("reset_time")),
                                  duration_s=AGY_WINDOW_S.get(win_kind), burst=(win_kind == "5h")))
    return windows, now()


def antigravity_card():
    return make_card("Antigravity", lambda: parse_antigravity(agy_usage()))


# ------------------------------------------------------------------ GitHub Copilot (unofficial via gh)

def copilot_usage():
    exe = shutil.which("gh")
    assert exe, L["gh_missing"]
    return run_cli_json([exe, "api", "copilot_internal/user"])


def month_duration_s(reset_at):
    if reset_at is None:
        return None
    r = reset_at.astimezone(dt.timezone.utc)
    if r.day != 1:
        return None
    py, pm = (r.year - 1, 12) if r.month == 1 else (r.year, r.month - 1)
    return (r - r.replace(year=py, month=pm)).total_seconds()


def parse_copilot(d):
    reset_at = opt_iso(d.get("quota_reset_date_utc"))
    dur_s = month_duration_s(reset_at)
    windows, timestamps = [], []
    for k, s in d["quota_snapshots"].items():
        assert isinstance(s["unlimited"], bool), f"unlimited not a bool: {s['unlimited']!r}"
        if s["unlimited"]:
            continue
        used = 100 - num(s["percent_remaining"])
        num(s["entitlement"])
        num(s["remaining"])
        windows.append(Window(k, used, reset_at, duration_s=dur_s))
        ts = opt_iso(s.get("timestamp_utc"))
        if ts is not None:
            timestamps.append(ts)
    return windows, max(timestamps, default=now())


def copilot_card():
    return make_card("GitHub Copilot", lambda: parse_copilot(copilot_usage()))


# ------------------------------------------------------------------ Claude Duet (manual)

DUET_INPUT_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*/\s*([0-9]+(?:\.[0-9]+)?)\s*$")


def duet_validate(used, limit):
    used, limit = num(used) + 0.0, num(limit) + 0.0
    assert used >= 0 and limit > 0 and math.isfinite(100 * used / limit), \
        L["duet_bad_numbers"].format(used=used, limit=limit)
    return used, limit


def parse_duet_input(text):
    m = DUET_INPUT_RE.fullmatch(text)
    assert m is not None, f"expected USED/LIMIT: {text!r}"
    return duet_validate(float(m.group(1)), float(m.group(2)))


def format_duet_edit(used, limit):
    def fmt(x):
        s = format(decimal.Decimal(str(x + 0.0)), "f")
        return s.rstrip("0").rstrip(".") if "." in s else s
    return f"{fmt(used)}/{fmt(limit)}"


def set_duet(used, limit):
    used, limit = duet_validate(used, limit)
    payload = json.dumps({"used_usd": used, "limit_usd": limit, "updated": now().isoformat()}, indent=2)
    atomic_write(duet_path(), payload)


def duet_card():
    # Duet credit has no API, so this card is the number last typed in, dated by when it was typed.
    def read():
        assert os.path.exists(duet_path()), L["duet_missing"]
        d = read_json(duet_path())
        used, limit = duet_validate(d["used_usd"], d["limit_usd"])
        w = Window("credit", 100 * used / limit, None, edit_value=format_duet_edit(used, limit))
        return [w], iso(d["updated"])
    return make_card("Claude Duet", read)


def readers():
    claude = {service: functools.partial(claude_card, service) for service in CLAUDE_LOGINS}
    codex = {service: functools.partial(codex_card, service) for service in CODEX_LOGINS}
    return {"Claude Duet": duet_card, **claude, **codex,
            "Antigravity": antigravity_card, "GitHub Copilot": copilot_card}


def all_cards():
    return [read() for read in readers().values()]


def refresh_path(service):
    return "/refresh/" + urllib.parse.quote(service, safe="")


# ------------------------------------------------------------------ pace & priority

def window_start(w):
    """Exact UTC start of a timed window, avoiding PEP 495 DST wall-clock drift."""
    if w.resets_at is None or w.duration_s is None:
        return None
    assert w.duration_s > 0, f"duration_s must be positive: {w.duration_s!r}"
    return w.resets_at.astimezone(dt.timezone.utc) - dt.timedelta(seconds=w.duration_s)


def ideal_pct(w, at):
    start = window_start(w)
    if start is None:
        return None
    return clamp(100.0 * diff_s(at, start) / w.duration_s)


def required_pace(w, at):
    """Return the pace multiplier to finish remaining quota before reset, or None."""
    if w.used_pct is None or w.resets_at is None or w.duration_s is None:
        return None
    assert w.duration_s > 0, f"duration_s must be positive: {w.duration_s!r}"
    left = 100.0 - (w.used_pct + w.lost_pct)
    seconds_left = diff_s(w.resets_at, at)
    if left <= 0 or seconds_left <= 0:
        return None
    return left * w.duration_s / (100 * seconds_left)


def validate_sizes(sizes, *, edits=False):
    assert isinstance(sizes, dict) and sizes.keys() <= SIZE_KEYS
    for value in sizes.values():
        assert (edits and value is None) or num(value) >= 0
    return sizes


def read_sizes():
    path = assumptions_path()
    return validate_sizes(read_json(path)) if os.path.exists(path) else {}


def priority_rows(cards, at=None, sizes=None):
    at = now() if at is None else at
    sizes = {} if sizes is None else sizes
    ranked, unranked = [], []
    for c in cards:
        for w in c.windows:
            if w.burst:
                continue
            if w.used_pct is None or w.resets_at is None or w.duration_s is None:
                unranked.append((c, w))
            else:
                row = PriorityRow(c, w, required_pace(w, at))
                row.size = sizes.get(row.key)
                ranked.append(row)
    ranked.sort(key=lambda r: (r.pace is None, -r.priority, r.window.resets_at.astimezone(dt.timezone.utc)))
    return ranked, unranked


# ------------------------------------------------------------------ output

def bar_meta(card, win_name):
    key = card.service, win_name
    label, color = BAR_META.get(key, (win_name, "--text-muted"))
    if card.service in CLAUDE_LOGINS and win_name == "seven_day" and fable_window(card) is None:
        label = CLAUDE_LOGINS[card.service].pool
    return label, color


def error_bars(service):
    return [meta for (svc, _), meta in BAR_META.items() if svc == service] or [(service, "--text-muted")]


def html_page(cards, at=None, fetched=None, sizes=None):
    e = html.escape
    at = now() if at is None else at
    # When each service was last read, keyed by service.
    fetched = {c.service: at for c in cards} if fetched is None else fetched
    assert fetched.keys() == {c.service for c in cards}, "one fetch time per service"
    ranked, unranked = priority_rows(map(dashboard_card, cards), at, sizes)

    def refresh_button(path, age=""):
        return (f'<button type="button" class="refresh-btn" data-refresh="{e(path)}">'
                '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" '
                'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M19.08 15.15A7.75 7.75 0 1 1 18.57 7.89"/>'
                f'<polyline points="18.57 3.29 18.57 7.89 13.97 7.89"/></svg>{age}</button>')

    def fable_marks(w, fable, ideal, filled):
        stripes = ""
        # Use the same percentage as the fill so rounding can't trigger a zero-width warning.
        if ideal is not None and 0 < ideal < 100 and w.resets_at > at and not exhausted(fable) and filled > ideal:
            stripes = f'<div class="ahead" style="left:{ideal}%;width:{filled - ideal}%"></div>'
        return stripes, f'<div class="fable-limit" title="{e(L["fable_limit"])}"></div>'

    def render_row(card, label, color_var, w):
        used_pct = w.used_pct
        is_error = used_pct is None
        cls = "row is-error" if is_error else ("row is-exhausted" if exhausted(w) else "row")
        err_attr = f' data-error="{e(card.error)}"' if card.error else ""
        reset_el = ("" if is_error or w.resets_at is None else
                    f'<span class="reset" title="{e(local(w.resets_at))}">'
                    f'<time data-resets-at="{int(w.resets_at.timestamp() * 1000)}"></time> till reset</span>')
        ideal = ideal_pct(w, card.as_of)
        fill_el = limit_el = ""
        if not is_error:
            filled = clamp(used_2dp(used_pct))
            fill_el = f'<div class="fill" style="width:{filled}%"></div>'
            if w.name == "seven_day" and (fable := fable_window(card)):
                stripes, limit_el = fable_marks(w, fable, ideal, filled)
                fill_el += stripes
        clip_cls = "clip lost" if w.lost_pct else "clip"
        now_el = ("" if is_error or ideal is None else
                  f'<div class="now" style="left:{ideal}%"></div>'
                  f'<div class="ghost" data-reset-ms="{int(w.resets_at.timestamp() * 1000)}" '
                  f'data-duration-ms="{int(w.duration_s * 1000)}"></div>')
        pct_txt = "—" if is_error else format_pct(used_pct, card.service)
        hint = e(w.budget_hint).replace("\n", "&#10;")
        pct_el = (
            f'<button type="button" class="pct duet-btn" data-duet="{e(w.edit_value)}">{e(pct_txt)}</button>'
            if label == "Claude Duet" else f'<span class="pct">{e(pct_txt)}</span>'
        )
        age = (f'<time class="age" data-as-of="{int(card.as_of.timestamp() * 1000)}" '
               f'data-fetched-at="{int(fetched[card.service].timestamp() * 1000)}"></time>')
        return (
            f'<div class="{cls}" style="--accent: var({color_var})"{err_attr}>'
            f'<div class="row-head">'
            f'<span class="name" title="{hint}"><span class="dot" aria-hidden="true"></span>{e(label)}</span>'
            f'{reset_el}</div>'
            f'<div class="row-meter"><div class="{clip_cls}" style="--lost:{used_2dp(w.lost_pct)}%">'
            f'{fill_el}</div>{now_el}{limit_el}'
            f'{pct_el}</div>'
            f'<div class="status">{refresh_button(refresh_path(card.service), age)}</div></div>'
        )

    rows_html, fields = [], []
    for r in ranked:
        label, color_var = bar_meta(r.card, r.window.name)
        rows_html.append(render_row(r.card, label, color_var, r.window))
        if r.key in SIZE_KEYS:
            value = "" if r.size is None else str(r.size)
            fields.append(
                f'<label style="--accent: var({color_var})"><span class="dot"></span>{e(label)}'
                f'<span class="period">{r.window.duration_s / 86400:g}d</span>'
                f'<input name="{e(r.key)}" type="number" min="0" step="any" '
                f'placeholder="{r.weeks:.3g}" value="{e(value)}"></label>'
            )
    for c, w in unranked:
        label, color_var = bar_meta(c, w.name)
        rows_html.append(render_row(c, label, color_var, w))
    for c in cards:
        if c.error:
            for label, color_var in error_bars(c.service):
                rows_html.append(render_row(c, label, color_var, Window(label, None, None)))

    # The page is dated by its oldest fetch, which schedules its next poll.
    # Refreshing every row one at a time therefore counts the same as refreshing them all.
    fetched_ms = int(min(fetched.values(), default=at).timestamp() * 1000)
    title = "quotidian"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<link rel="icon" type="image/svg+xml" href="favicon.svg">
<meta property="og:title" content="{title}">
<meta property="og:type" content="website">
<meta property="og:url" content="{DASHBOARD_URL}">
<meta property="og:image" content="{DASHBOARD_URL}preview.png">
<meta property="og:image:type" content="image/png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{e(L["preview_alt"])}">
<meta name="twitter:card" content="summary_large_image">
<style>
:root {{
  color-scheme: light dark;
  --bg: #FFFFFF;
  --track: #EDEEF1;
  --track-ring: rgba(17, 19, 24, 0.07);
  --text: #111318;
  --text-muted: #636874;
  --tick: #111318;
  --hover-bg: rgba(17, 19, 24, 0.06);
  --focus: #2570E8;
  --stale: #AD5B07;
  --err: #D13438;
  --err-bg: #FDF3F3;
  --err-border: rgba(209, 52, 56, 0.42);
  --err-stripe: rgba(209, 52, 56, 0.14);
  /* Solid fills in both themes keep at least 4.5:1 contrast with the white figures. */
  --c-orange: #CA4E10;
  --c-pink: #C72565;
  --c-blue: #236CDF;
  --c-green: #108448;
  --c-purple: #7B50E3;
  --c-yellow: #9C6C00;
  --c-teal: #007F86;
  --font: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Segoe UI", system-ui, sans-serif;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0B0C0E;
    --track: #1B1D23;
    --track-ring: rgba(255, 255, 255, 0.07);
    --text: #ECEEF2;
    --text-muted: #8B919E;
    --tick: #F4F5F7;
    --hover-bg: rgba(255, 255, 255, 0.08);
    --focus: #4A8FF7;
    --stale: #E3A03B;
    --err: #EC5B5E;
    --err-bg: #1C1214;
    --err-border: rgba(236, 91, 94, 0.45);
    --err-stripe: rgba(236, 91, 94, 0.20);
    --c-orange: #BF4204;
    --c-pink: #C22F6E;
    --c-blue: #2E6CD3;
    --c-green: #00863E;
    --c-purple: #784FD2;
    --c-yellow: #9C6900;
    --c-teal: #008287;
  }}
}}
*, *::before, *::after {{ box-sizing: border-box; }}
html, body {{
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--text);
  font-family: var(--font);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}}
.wrap {{
  --refresh-width: 56px;
  max-width: 680px;
  margin: 0 auto;
  padding: clamp(40px, 9vh, 96px) clamp(20px, 5vw, 36px) 48px;
}}
.rows {{
  display: flex;
  flex-direction: column;
  gap: 20px;
}}
.row {{
  display: grid;
  grid-template-columns: minmax(0, 1fr) var(--refresh-width);
  column-gap: 6px;
}}
.row-head {{
  display: flex;
  font-size: 14px;
  align-items: baseline;
  gap: 3px 14px;
  margin-bottom: 9px;
}}
.name {{
  display: inline-flex;
  align-items: baseline;
  gap: 9px;
  font-size: 14px;
  font-weight: 500;
  line-height: 1.3;
  letter-spacing: -0.01em;
  color: var(--text);
}}
.dot {{
  align-self: center;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--accent);
  box-shadow: inset 0 0 0 1px var(--track-ring);
}}
.reset {{
  margin-left: auto;
  font-size: 12.5px;
  font-weight: 400;
  line-height: 1.3;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  white-space: nowrap;
}}
.row-meter {{
  --pct-right: 0px;
  position: relative;
  display: grid;
  align-items: center;
  height: 14px;
}}
.clip {{
  position: relative;
  height: 100%;
  border-radius: 3px;
  background: var(--track);
  overflow: hidden;
}}
.clip::before {{
  content: "";
  position: absolute;
  inset: 0 0 0 auto;
  width: var(--lost);
  color: var(--c-pink);
  background: repeating-linear-gradient(-45deg, currentColor 0 2px, transparent 2px 5px);
}}
.clip::after {{
  content: "";
  position: absolute;
  inset: 0;
  border-radius: inherit;
  box-shadow: inset 0 0 0 1px var(--track-ring);
  pointer-events: none;
}}
.fill {{
  height: 100%;
  background: var(--accent);
}}
.ahead {{
  position: absolute;
  inset-block: 0;
  color: var(--c-orange);
  background: repeating-linear-gradient(45deg, currentColor 0 3px, var(--bg) 3px 5px);
}}
.fable-limit {{
  position: absolute;
  inset: -5px -12px -5px auto;
  width: 24px;
  z-index: 3;
  cursor: help;
}}
.fable-limit::before {{
  content: "";
  position: absolute;
  inset: 0 10px 0 auto;
  width: 7px;
  border: solid var(--c-orange);
  border-width: 2px 3px 2px 0;
  border-radius: 0 3px 3px 0;
}}
.now, .ghost {{
  position: absolute;
  top: -4px;
  bottom: -4px;
  width: 2px;
  transform: translateX(-1px);
  background: var(--tick);
  border-radius: 1px;
  box-shadow: 0 0 0 1.5px var(--bg);
  pointer-events: none;
  z-index: 2;
}}
.ghost {{
  top: -9px;
  bottom: -9px;
  opacity: 0.4;
  z-index: 1;
}}
.pct {{
  position: absolute;
  right: var(--pct-right);
  padding: 0 6px;
  font: 400 11px/1 var(--font);
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}}
span.pct {{ pointer-events: none; }}
.pct.inside {{ color: white; }}
.row.is-exhausted .pct.inside {{
  color: color-mix(in srgb, var(--text) 65%, var(--text-muted));
}}
.clip:has(.ahead) ~ .pct.inside, .clip.lost ~ .pct:not(.inside) {{
  color: var(--text);
  paint-order: stroke fill;
  -webkit-text-stroke: 3px var(--track);
}}
.row-meter:is(:hover, :focus-within) .pct:not(.inside) {{ color: var(--text); }}
.row-meter:is(:hover, :focus-within) .pct {{ text-shadow: 0 0 currentColor; }}
.duet-btn {{
  justify-self: end;
  height: 24px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  cursor: pointer;
  transition: background-color 0.15s ease;
}}
.duet-btn::after {{
  /* Keep the hit target on the track without counting it toward the label width. */
  --target: 56px;
  content: "";
  position: absolute;
  inset: 0 auto 0 min(0px, 100% + var(--pct-right) - var(--target));
  width: var(--target);
}}
.duet-btn:hover:not(:disabled) {{ background: var(--hover-bg); }}
.duet-btn:focus-visible {{
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}}
.duet-btn:disabled {{ cursor: default; }}
.duet-input {{
  position: absolute;
  right: -6px;
  margin-right: min(var(--pct-right), 100% - 11ch);
  top: -6px;
  bottom: -6px;
  width: calc(11ch + 12px);
  padding: 0 5px;
  border: 1px solid var(--focus);
  border-radius: 5px;
  background: var(--bg);
  color: var(--text);
  box-shadow: 0 0 0 3px var(--bg);
  font: 500 14px/1 var(--font);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  text-align: right;
  outline: none;
  z-index: 3;
}}
.duet-input::placeholder {{ color: var(--text-muted); opacity: 1; }}
.duet-input:disabled {{ opacity: 0.6; }}
.duet-input.is-duet-error {{
  border-color: var(--err);
  animation: shake 0.28s ease-in-out;
}}
.row.is-exhausted .fill {{ opacity: 0.34; }}
.row.is-exhausted .dot {{ opacity: 0.45; }}
.row.is-exhausted .name {{ color: var(--text-muted); }}
.row.is-exhausted .now {{ background: var(--text-muted); }}
.row.is-error .dot {{
  background: transparent;
  box-shadow: inset 0 0 0 2px var(--accent);
}}
.row.is-error .clip {{
  background-color: var(--err-bg);
  background-image: repeating-linear-gradient(-45deg, transparent 0 5px, var(--err-stripe) 5px 7px);
  border: 1px dashed var(--err-border);
}}
.row.is-error .clip::after {{ display: none; }}
.row.is-error .pct {{ color: var(--err); }}
.status {{
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 3px;
}}
footer {{ margin-top: 24px; }}
footer .status {{ float: right; }}
details {{ color: var(--text-muted); font-size: 13px; }}
summary {{ width: fit-content; line-height: 26px; cursor: pointer; }}
details:has(button:enabled) summary::after {{
  content: "";
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-left: 6px;
  border-radius: 50%;
  background: var(--stale);
}}
form {{ clear: both; margin-top: 10px; border-top: 1px solid var(--track-ring); }}
form p {{ line-height: 1.5; margin: 12px 0; }}
form label {{
  display: grid;
  grid-template-columns: 7px 1fr auto 7em;
  align-items: center;
  gap: 9px;
  padding: 4px 0;
  color: var(--text);
}}
.period {{ color: var(--text-muted); font-variant-numeric: tabular-nums; }}
form input, form button {{
  min-width: 0;
  border: 1px solid var(--track-ring);
  border-radius: 5px;
  background: var(--track);
  color: var(--text);
  font: inherit;
  padding: 6px 8px;
}}
form input {{ text-align: right; font-variant-numeric: tabular-nums; }}
form input::placeholder {{ color: var(--text-muted); }}
form button {{ display: block; margin: 10px 0 0 auto; width: 7em; cursor: pointer; }}
form button:not(:disabled) {{ background: var(--text); color: var(--bg); }}
form button:disabled {{ color: var(--text-muted); cursor: default; }}
form.is-refresh-error button {{ outline: 2px solid var(--err); }}
.row .status {{
  grid-column: 2;
  grid-row: 1 / 3;
}}
.age {{
  font-size: 9px;
  font-weight: 400;
  line-height: 1.2;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  white-space: normal;
  text-wrap: balance;
  opacity: 0.58;
}}
.status:is(:hover, :focus-within) .age {{ opacity: 1; }}
.age.is-stale {{ color: var(--stale); opacity: 1; }}
@media (max-width: 520px) {{
  .row-head {{ flex-direction: column; gap: 2px; }}
  .reset {{ margin-left: 16px; font-size: 11px; }}
}}
.refresh-btn {{
  width: var(--refresh-width);
  height: 26px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  transition: color 0.15s ease, background-color 0.15s ease, transform 0.1s ease;
}}
.refresh-btn:hover:not(:disabled) {{
  color: var(--text);
  background: var(--hover-bg);
}}
.row .refresh-btn {{
  flex-direction: column;
  gap: 2px;
  height: 44px;
  font-family: inherit;
}}
.refresh-btn:active:not(:disabled) {{ transform: scale(0.93); }}
.refresh-btn:focus-visible {{
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}}
.refresh-btn:disabled {{
  cursor: default;
  opacity: 0.4;
}}
.refresh-btn.is-loading {{
  opacity: 1;
  color: var(--text);
}}
.refresh-btn.is-loading svg {{ animation: spin 0.75s linear infinite; }}
.status.is-refresh-error .refresh-btn {{
  color: var(--err);
  border-color: var(--err-border);
  animation: shake 0.28s ease-in-out;
}}
@keyframes spin {{ to {{ transform: rotate(360deg); }} }}
@keyframes shake {{
  0%, 100% {{ transform: translateX(0); }}
  25% {{ transform: translateX(-3px); }}
  75% {{ transform: translateX(3px); }}
}}
@media (prefers-reduced-motion: reduce) {{
  .refresh-btn.is-loading svg {{ animation: pulse 1.2s ease-in-out infinite; }}
  .status.is-refresh-error .refresh-btn, .duet-input.is-duet-error {{ animation: none; }}
  @keyframes pulse {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
}}
@media (forced-colors: active) {{
  .age {{ opacity: 1; }}
  .dot {{ forced-color-adjust: none; background: CanvasText; box-shadow: none; }}
  .row.is-error .dot {{ background: Canvas; box-shadow: inset 0 0 0 2px CanvasText; }}
  .clip {{ border: 1px solid CanvasText; }}
  .clip::before {{ forced-color-adjust: none; color: CanvasText; }}
  .fill {{ forced-color-adjust: none; background: CanvasText; }}
  .ahead {{ forced-color-adjust: none; color: CanvasText; --bg: Canvas; }}
  .fable-limit::before {{ border-color: CanvasText; }}
  .row.is-exhausted .fill, .row.is-exhausted .dot {{ background: GrayText; opacity: 1; }}
  .now, .row.is-exhausted .now {{ forced-color-adjust: none; background: CanvasText; box-shadow: 0 0 0 1.5px Canvas; }}
  .ghost {{ forced-color-adjust: none; background: CanvasText; }}
  .duet-input:focus {{ outline: 2px solid Highlight; outline-offset: 1px; }}
  .duet-input:disabled, .refresh-btn:disabled {{ opacity: 1; }}
  .duet-input.is-duet-error, .status.is-refresh-error .refresh-btn {{ border-style: dashed; }}
}}
</style></head><body><main class="wrap" data-fetched-at="{fetched_ms}"><div class="rows">{"".join(rows_html)}</div>
<footer><div class="status">{refresh_button("/refresh")}</div>
<details><summary>{e(L["assumptions"])}</summary>
<form id="assumptions" autocomplete="off"><p>{e(L["size_help"])}</p>
{"".join(fields)}
<button type="submit" disabled>{e(L["save"])}</button></form>
</details></footer></main>
<script>
(() => {{
  const THIN = "\\u2009";
  const STALE_S = {STALE_S};
  const POLL_MS = {POLL_S * 1000};
  let nextPoll = Number(document.querySelector("main[data-fetched-at]").dataset.fetchedAt) + POLL_MS;
  // The page's only duration formatter: the server leaves every live <time> empty for tick() to fill.
  // Duration as d/h/m/s separated by thin spaces, keeping lower units after the leading unit.
  function fmtHms(s) {{
    s = Math.max(0, Math.floor(s));
    const d = Math.floor(s / 86400);
    const h = Math.floor(s % 86400 / 3600);
    const m = Math.floor(s % 3600 / 60);
    const sec = s % 60;
    const parts = [[d, "d"], [h, "h"], [m, "m"], [sec, "s"]];
    const i = parts.findIndex(([v], idx) => v > 0 || idx === 3);
    return parts.slice(i).map(([v, u]) => `${{v}}${{u}}`).join(THIN);
  }}
  function tick() {{
    const now = Date.now();
    document.querySelectorAll("[data-resets-at]").forEach(el => {{
      el.textContent = fmtHms((Number(el.dataset.resetsAt) - now) / 1000);
    }});
    document.querySelectorAll(".ghost").forEach(el => {{
      const left = (Number(el.dataset.resetMs) - now) / Number(el.dataset.durationMs);
      el.style.left = Math.max(0, Math.min(100, 100 * (1 - left))) + "%";
    }});
    document.querySelectorAll(".fill").forEach(fill => {{
      const meter = fill.closest(".row-meter");
      const pct = meter.querySelector(".pct");
      const width = pct.offsetWidth;
      const ticks = Array.from(meter.querySelectorAll(".now, .ghost"), t => t.offsetLeft).sort((a, b) => a - b);
      // Try both sides of the fill edge, moving past any tick that cuts through the label.
      let left = fill.offsetWidth, right = left;
      for (const x of ticks) {{
        if (x > left && x < left + width) left = x;
      }}
      for (const x of ticks.reverse()) {{
        if (x < right && x > right - width) right = x;
      }}
      const inside = right >= width;
      pct.classList.toggle("inside", inside);
      meter.style.setProperty("--pct-right", (meter.clientWidth - (inside ? right : left + width)) + "px");
    }});
    // Each reading's age shows the stale color once its own fetch is STALE_S old.
    document.querySelectorAll("[data-as-of]").forEach(el => {{
      el.textContent = fmtHms((now - Number(el.dataset.asOf)) / 1000);
      el.classList.toggle("is-stale", now - Number(el.dataset.fetchedAt) >= STALE_S * 1000);
    }});
    if (now >= nextPoll && idle()) {{
      // Scheduling the next poll now makes a failed poll wait a full interval too.
      nextPoll = now + POLL_MS;
      refresh(pollButton, "/poll");
    }}
  }}
  const pollButton = document.querySelector("footer .refresh-btn");
  const canRefresh = btn => !btn.disabled && !document.querySelector(".duet-input");
  // Check for saved code separately from the five-minute usage poll.
  const idle = () => !document.hidden && canRefresh(pollButton);
  setInterval(async () => {{
    if (!idle()) return;
    const response = await fetch("/revision");
    if (response.ok && await response.text() !== "{REVISION}" && idle()) location.reload();
  }}, 2000);
  const form = document.getElementById("assumptions");
  const sizes = Array.from(form.querySelectorAll("input"));
  const save = form.querySelector("button");
  const changed = input => !input.validity.valid || input.value !== input.defaultValue;
  function disableButtons(disabled) {{
    const dirty = sizes.some(changed);
    document.querySelectorAll("button").forEach(button => button.disabled = disabled || dirty);
    sizes.forEach(input => input.disabled = disabled);
    save.disabled = disabled || !dirty;
  }}
  disableButtons(location.protocol === "file:");
  form.addEventListener("input", () => disableButtons(false));
  form.addEventListener("submit", event => {{
    event.preventDefault();
    const edits = sizes.filter(changed).map(input => [input.name, input.value === "" ? null : input.valueAsNumber]);
    refresh(save, "/assumptions", JSON.stringify(Object.fromEntries(edits)));
  }});
  async function refresh(btn, path, body = null) {{
    if (!canRefresh(btn)) return;
    const status = btn.closest(".status, form");
    disableButtons(true);
    btn.classList.add("is-loading");
    status.classList.remove("is-refresh-error");
    try {{
      const res = await fetch(path, {{ method: "POST", headers: {{ "X-Refresh": "1" }}, body }});
      if (!res.ok) throw new Error(String(res.status));
      location.reload();
    }} catch {{
      disableButtons(false);
      btn.classList.remove("is-loading");
      void status.offsetWidth;
      status.classList.add("is-refresh-error");
    }}
  }}
  document.querySelectorAll("[data-refresh]").forEach(btn => {{
    btn.addEventListener("click", () => refresh(btn, btn.dataset.refresh));
  }});
  tick();
  window.addEventListener("resize", tick);
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", () => {{ if (!document.hidden) tick(); }});
  const duetBtn = document.querySelector(".duet-btn");
  if (duetBtn) {{
    duetBtn.addEventListener("click", () => {{
      if (duetBtn.disabled || duetBtn.parentElement.querySelector(".duet-input")) return;
      const input = document.createElement("input");
      input.type = "text";
      input.className = "duet-input";
      input.placeholder = "0/500";
      input.value = duetBtn.dataset.duet || "";
      duetBtn.style.visibility = "hidden";
      duetBtn.parentElement.appendChild(input);
      input.focus();
      input.select();
      let busy = false;
      function close() {{
        if (busy) return;
        input.remove();
        duetBtn.style.visibility = "";
      }}
      input.addEventListener("blur", close);
      input.addEventListener("keydown", async ev => {{
        if (ev.key === "Escape") {{ ev.preventDefault(); close(); duetBtn.focus(); return; }}
        if (ev.key !== "Enter" || busy) return;
        ev.preventDefault();
        busy = true;
        input.disabled = true;
        disableButtons(true);
        input.classList.remove("is-duet-error");
        try {{
          const res = await fetch("/duet", {{
            method: "POST",
            headers: {{ "X-Refresh": "1", "Content-Type": "text/plain" }},
            body: input.value,
          }});
          if (!res.ok) throw new Error(String(res.status));
          location.reload();
        }} catch {{
          busy = false;
          input.disabled = false;
          disableButtons(false);
          void input.offsetWidth;
          input.classList.add("is-duet-error");
          input.focus();
        }}
      }});
    }});
  }}
}})();
</script></body></html>"""


def write_dashboard(cards=None, fetched=None):
    cards = all_cards() if cards is None else cards
    at = max([now(), *(c.as_of for c in cards)])
    atomic_write(html_path(), html_page(cards, at=at, fetched=fetched, sizes=read_sizes()))
    return cards, at


# The fetch time of a service the server has never read: older than any reading.
NEVER = dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def redraw(cards, fetched):
    """Rewrite the page from the server's readings and their fetch times, both keyed by service."""
    write_dashboard(list(cards.values()), fetched=fetched)


LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")


def request_handler(snapshot):
    read = readers()
    every = list(read)
    folder = os.path.dirname(SOURCE)
    files = {
        "/": (html_path(), "text/html; charset=utf-8"),
        "/favicon.svg": (os.path.join(folder, "favicon.svg"), "image/svg+xml"),
        "/preview.png": (os.path.join(folder, "preview.png"), "image/png"),
    }
    # Each POST rereads the services named here, unless the oldest of their readings is younger than the
    # max age beside them (-inf: any age). Then it redraws.
    # Tabs that become visible together share the first tab's new snapshot.
    plans = {refresh_path(s): ([s], -math.inf) for s in every} | {
        "/refresh": (every, -math.inf), "/poll": (every, POLL_S),
        "/duet": (every, -math.inf), "/assumptions": ([], -math.inf)}

    class Handler(http.server.BaseHTTPRequestHandler):
        revision = str(REVISION).encode()

        def log_message(self, *args):
            pass

        def _allow_host(self):
            hosts = self.headers.get_all("Host")
            if hosts is not None and (len(hosts) != 1 or not LOOPBACK_HOST_RE.fullmatch(hosts[0].strip().lower())):
                self.send_error(403)
                return False
            return True

        def do_GET(self):
            if not self._allow_host():
                return
            try:
                if self.path == "/revision":
                    body = snapshot.handler.revision
                    content_type = "text/plain"
                elif self.path in files:
                    path, content_type = files[self.path]
                    with open(path, "rb") as f:
                        body = f.read()
                else:
                    self.send_error(404)
                    return
            except FileNotFoundError:
                self.send_error(404)
                return
            except OSError:
                self.send_error(500)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self._allow_host():
                return
            if self.path not in plans:
                self.send_error(404)
                return
            if self.headers.get("X-Refresh") != "1":
                self.send_error(403)
                return
            duet_pair = None
            edits = None
            if self.path in ("/duet", "/assumptions"):
                try:
                    cls = self.headers.get_all("Content-Length") or []
                    assert len(cls) == 1 and re.fullmatch(r"[0-9]+", cls[0].strip())
                    n = int(cls[0].strip())
                    assert 0 < n <= (64 if self.path == "/duet" else 2048)
                    raw = self.rfile.read(n)
                    assert len(raw) == n
                    body = raw.decode("utf-8")
                    if self.path == "/duet":
                        duet_pair = parse_duet_input(body)
                    else:
                        edits = validate_sizes(json.loads(body), edits=True)
                except (AssertionError, ValueError, OverflowError, RecursionError):
                    self.send_error(400)
                    return
            try:
                with snapshot.lock:
                    # A save can replace the handler while this connection waits for its request.
                    snapshot.handler.update(self.path, duet_pair, edits)
            except Exception:
                self.send_error(500)
                return
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        @staticmethod
        def update(path, duet_pair, edits):
            if duet_pair is not None:
                set_duet(*duet_pair)
            if edits is not None:
                sizes = read_sizes() | edits
                sizes = {k: v for k, v in sizes.items() if v is not None}
                atomic_write(assumptions_path(), json.dumps(sizes, indent=2))
            services, max_age = plans[path]
            cards, fetched = dict(snapshot.cards), dict(snapshot.fetched)
            if diff_s(now(), min((fetched.get(s, NEVER) for s in services), default=NEVER)) >= max_age:
                for s in services:
                    # Replace the raw card so paired bars come from the same snapshot.
                    cards[s], fetched[s] = read[s](), now()
                    assert cards[s].service == s, f"the {s} reader returned {cards[s].service}"
            redraw(cards, fetched)
            # Only a page that was written replaces the readings in memory.
            snapshot.cards, snapshot.fetched = cards, fetched

    return Handler
