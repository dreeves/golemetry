"""Guts of Quotidian -- what quotidian.py is a wrapper for

Terminology:
  card    = one service's fetch result: its windows, error, and as-of time.
  window  = one usage limit with optional reset time and duration (e.g. Claude seven_day).
  burst   = short-term nested throttle cap (e.g. 5h inside 7d); excluded from waste-priority ranking.
  as-of   = when the service's numbers were true: fetch/snapshot time for live sources, entry time for Duet.
  pace    = rate needed to use the remaining quota by reset, as a multiple of the normal rate over the full window.
  urgency = pace velocity dp/dt (required pace divided by days left, in ×/day); ranks rows highest-first.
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
import itertools
import json
import math
import os
import platform
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

assert sys.version_info >= (3, 11), "needs Python 3.11+ (for datetime.fromisoformat on ISO 8601 with Z)"

TZ = ZoneInfo("America/Los_Angeles")
DEFAULT_PORT = 8765
DASHBOARD_URL = f"http://127.0.0.1:{DEFAULT_PORT}/"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CODEX_TIMEOUT_S = 25
TOKEN_TIMEOUT_S = 3
CLI_TIMEOUT_S = 25
CLAUDE_WINDOW_S = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
AGY_WINDOW_S = {"5h": 5 * 3600, "weekly": 7 * 86400}
STALE_S = 900
POLL_S = 5 * 60
SOURCE = os.path.abspath(__file__)
REVISION = os.stat(SOURCE).st_mtime_ns

L = { # stringles
    # Elapsed share of the window at the last reading.
    "asof_tick": "As of last fetch",
    # Elapsed share of the window right now.
    "live_tick": "As of now",
    # Move this row by dragging or using the up and down arrows.
    "move": "Drag me ↑ ↓",
    # Sort by urgency, name, short reset, or main reset.
    "sort": ("Sort by urgency", 
             "Sort by name", 
             "Sort by 5-hour countdown", 
             "Sort by week countdown"),
    # Accessible action for refreshing the source of this row.
    "refresh": "Refresh · {label}",
    "reset_suffix": "", # "till reset"
    "idle_suffix": "idle",
    # Optional blurb appended on a new line to the reset-date tooltip for positive ("till reset") countdowns.
    # Leave "" to show only the reset date/time, or write a blurb here.
    "reset_tip": "Use it or lose it — tokens go to waste unless used in time!",
    # Blurb appended on a new line to the reset-date tooltip for negative ("idle") countdowns.
    # The prior reset already passed and the next
    # rolling clock has not started yet (or the next poll has not run yet).
    "idle_tip": "The most recent time we could've started this usage window. The clock starts with the next prompt. Get to it!",
    "resets": "Free resets: {count}",
    # Link to check reset inventory in Claude's usage settings.
    "claude_resets": "Check Claude free resets ↗",
    # Extra usage billed to the account, shared by all its models.
    "extra": "Extra usage: {amount}",
    # Unscaled provider units when currency precision isn't specified.
    "units": "units",
    # Credits as the unit of the individual spending cap.
    "credits": "credits",
    "preview_alt": "A Q-shaped clock with progress bars",
    "fable_limit": "Exceeding this eats into Fable's quota (this is wasteful if we prefer Fable to Opus)",
    "tokens": "Total Tokens",
    "account": "Account",
    "recent": "Last 7 days",
    "lifetime": "All time",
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
    # Codex could not return token counts, with the failing RPC and kind of error.
    "token_error": "Codex error: {error}",
    # "codex app-server quit without replying."
    "codex_eof": "codex app-server sine responso exiit.",
    # "No Codex login found: {folder} is missing. To make one: mkdir {folder} && CODEX_HOME={folder} codex login"
    "codex_no_folder": ("Nulla tessera Codex inventa: {folder} deest. Ut fiat: "
                        "mkdir {folder} && CODEX_HOME={folder} codex login"),
    # "codex app-server, run with CODEX_HOME={folder}, answered: {error}. If the login is missing or has
    # lapsed, sign in again: CODEX_HOME={folder} codex login"
    "codex_refused": ("codex app-server, cui CODEX_HOME={folder}, respondit: {error}. Si tessera deest aut "
                      "exspiravit, iterum intra: CODEX_HOME={folder} codex login"),
    # "Codex in {folder} reported usage for account {found}, not {expected}. If that's another account,
    # sign in again and pick the right one: CODEX_HOME={folder} codex login"
    "codex_wrong_account": ("Codex ({folder}) usum rationis {found} rettulit, non {expected}. Si alia ratio est, "
                            "iterum intra et rectam elige: CODEX_HOME={folder} codex login"),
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
    short: str | None = None  # Label of its weekly pool when no Fable limit splits the pool in two.


# Each Claude Code login the dashboard reads, by service. Both are the dashboard's own, apart from the
# login in Claude Code's default folder, ~/.claude, which `/` → Switch account replaces.
CLAUDE_LOGINS: dict[str, ClaudeLogin]


@dataclasses.dataclass(frozen=True)
class CodexLogin:
    """One Codex login the dashboard reads."""
    home: str  # The CODEX_HOME it was made with, relative to HOME.
    account: str  # Id of the ChatGPT account whose quota its bar shows, as the rate-limits reply's accountId.
    short: str | None = None


# Each Codex login the dashboard reads, by service. Both are the dashboard's own, apart from the login in
# Codex's default folder, ~/.codex, which signing in from the Codex CLI, its VS Code extension or the
# ChatGPT app replaces.
CODEX_LOGINS: dict[str, CodexLogin]

# Exact display names and color tokens for each quota bar in the HTML UI (SPOT).
SINGLE_BARS = {
    ("Antigravity", "Gemini Models weekly"): ("Gemini", "--c-green"),
    ("Antigravity", "Claude and GPT models weekly"): ("Antigravity Opus/GPT", "--c-purple"),
    ("Claude Duet", "credit"): ("Claude Duet", "--c-yellow"),
    ("GitHub Copilot", "premium_interactions"): ("Copilot", "--c-teal"),
}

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
    group: str = ""  # Antigravity gives each model group an independent short limit.


@dataclasses.dataclass(frozen=True)
class TokenUsage:
    """Account activity, independent of quota. Codex reports sparse calendar dates and a lifetime count."""
    lifetime: int | None = None
    daily: dict[dt.date, int] | None = None
    error: str | None = None


# Web usage settings page linked by each service's header pill(s), when one exists.
USAGE_URL: dict[str, str]


@dataclasses.dataclass(frozen=True)
class Benefits:
    """Account-wide banked resets and paid usage. Neither is a recurring quota window."""
    resets: int | None = None  # Unknown if the provider omitted the summary.
    expiries: tuple[dt.datetime, ...] = ()  # Earliest first. Codex can return fewer dates than resets.
    extra: str = ""  # Amount spent, with its unit.
    budget: str = ""  # Cap and fraction spent when known.


@dataclasses.dataclass
class Card:
    service: str
    windows: list[Window]
    as_of: dt.datetime
    error: str | None = None
    benefits: Benefits = Benefits()
    tokens: TokenUsage | None = None
    allowed: bool | None = None  # Codex's permission for ordinary included usage, independent of rounding.
    account_name: str | None = None


# Cached cards and windows outlive a reload. Keep calculations off those instances.
def exhausted(w):
    return w.used_pct is not None and w.used_pct + w.lost_pct >= 100.0


def fable_window(card):
    return next((w for w in card.windows if w.name == "Fable weekly"), None)


@dataclasses.dataclass
class PriorityRow:
    card: Card
    window: Window
    urgency: float | None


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


def claude_bars(name):
    return {"Fable weekly": (f"{name} Fable", "--c-orange"),
            "seven_day": (f"{name} non-Fable", "--c-pink")}


def configure_accounts(*, claude, codex, other=("Claude Duet", "Antigravity", "GitHub Copilot")):
    """Service keys identify history and refresh routes. A short name changes only the label."""
    global CLAUDE_LOGINS, CODEX_LOGINS, OTHER, BAR_META, PCT_PLACES, USAGE_URL
    fixed = {svc for svc, _ in SINGLE_BARS}
    assert len(fixed | claude.keys() | codex.keys()) == len(fixed) + len(claude) + len(codex)
    assert set(other) <= fixed and len(set(other)) == len(other)
    for service, entry in (claude | codex).items():
        assert service and all(isinstance(v, str) and v.strip() for v in entry.values()), service
    CLAUDE_LOGINS = {k: ClaudeLogin(**v) for k, v in claude.items()}
    CODEX_LOGINS = {k: CodexLogin(**v) for k, v in codex.items()}
    for folder in [c.config_dir for c in CLAUDE_LOGINS.values()] + [c.home for c in CODEX_LOGINS.values()]:
        assert Path(folder).name == folder and folder not in (".", "..", ".claude", ".codex"), folder
    OTHER = other
    BAR_META = SINGLE_BARS.copy()
    for k, login in CLAUDE_LOGINS.items():
        for window, meta in claude_bars(login.short or k).items():
            BAR_META[k, window] = meta
    for k, login in CODEX_LOGINS.items():
        BAR_META[k, "168h"] = (login.short or k, "--c-blue")
    # Decimal places supported even at a whole percentage. Codex reports whole points,
    # Claude and Copilot report tenths, and the other two sources give ratios.
    PCT_PLACES = {**dict.fromkeys(claude, 1), "GitHub Copilot": 1, "Antigravity": 2, "Claude Duet": 2}
    USAGE_URL = {
        **dict.fromkeys((*claude, "Claude Duet"), "https://claude.ai/settings/usage"),
        **dict.fromkeys(codex, "https://chatgpt.com/codex/settings/usage"),
        "GitHub Copilot": "https://github.com/settings/billing",
    }


def format_pct(p, service):
    """Keep any finer reading the provider actually supplied, up to hundredths."""
    value = used_2dp(p)
    places = next(n for n in range(PCT_PLACES.get(service, 0), 3) if round(value, n) == value)
    return f"{value:.{places}f}%"


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


accounts_path = Path(data_dir(), "accounts.json")
configure_accounts(**(read_json(accounts_path) if accounts_path.exists() else {"claude": {}, "codex": {}}))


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
        windows, as_of, *metadata = read()
        return Card(service, windows, as_of, **dict(*metadata))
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
    # Switching accounts in Claude Code replaces the login a folder holds, and each token reports its own organization.
    oauth = stored["claudeAiOauth"]
    found = oauth["organizationUuid"]
    assert found == login.org, L["claude_wrong_org"].format(where=where, found=found, expected=login.org)
    return where, oauth


def find_claude():
    """Claude Code's own program: on PATH, or in its VS Code extension, which has one folder per version."""
    folders = glob.glob(home(".vscode", "extensions", "anthropic.claude-code-*", "resources", "native-binary"))
    versions = [(tuple(map(int, match)), folder) for folder in folders
                for match in re.findall(r"/anthropic\.claude-code-(\d+)\.(\d+)\.(\d+)", folder)]
    extensions = [folder for _, folder in sorted(versions, reverse=True)]
    return shutil.which("claude", path=os.pathsep.join(filter(None, [os.environ.get("PATH"), *extensions])))


def claude_exe():
    exe = find_claude()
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
    if diff_s(epoch(oauth["expiresAt"] / 1000), now()) <= POLL_S:
        r = subprocess.run([claude_exe(), "-p", "/usage"], env={**os.environ, "CLAUDE_CONFIG_DIR": folder}, cwd=folder,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
        said = (r.stderr.strip() or r.stdout.strip())[:300]
        where, oauth = read_claude_login(login)
    assert epoch(oauth["expiresAt"] / 1000) > now(), L["claude_stale_login"].format(
        where=where, folder=folder, exe=claude_exe(), said=said)
    return token_str(oauth["accessToken"], L["claude_no_login"].format(where=where))


def check_extra_usage(eu):
    check_optional_dict(eu, "extra_usage")
    if eu is None:
        return
    assert type(eu["is_enabled"]) is bool
    for key in ("used_credits", "monthly_limit", "utilization"):
        if eu.get(key) is not None:
            num(eu[key])
    dp = eu.get("decimal_places")
    assert dp is None or (type(dp) is int and dp >= 0), f"decimal_places not a non-negative int: {dp!r}"


def parse_claude(d):
    d = d.copy()
    check_extra_usage(d.pop("extra_usage", None))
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

    return windows, now()


def claude_benefits(eu):
    if eu is None or not (eu["is_enabled"] or eu.get("used_credits") or eu.get("utilization")):
        return Benefits()
    pct = eu.get("utilization")
    fraction = f"{used_2dp(pct):g}%" if pct is not None else ""
    if eu.get("used_credits") is None:
        return Benefits(extra=fraction if pct else "")
    dp = eu.get("decimal_places")
    # A currency code alone cannot tell us how this response encodes minor units.
    scaled = dp is not None and eu.get("currency") is not None
    currency = eu["currency"] if scaled else None

    def amount(n):
        return f"{decimal.Decimal(str(n)).scaleb(-dp):.{dp}f}" if scaled else str(n)

    def money(n):
        return f"${amount(n)}" if currency == "USD" else f"{currency or L['units']} {amount(n)}"

    spent = "" if eu["used_credits"] == 0 and not pct and (currency == "USD" or eu.get("monthly_limit") is None) else money(eu["used_credits"])
    budget = ""
    if eu.get("monthly_limit") is not None:
        cap = f"${amount(eu['monthly_limit'])}" if currency == "USD" else amount(eu["monthly_limit"])
        budget += f" / {cap}"
    if fraction:
        budget += f" · {fraction}"
    return Benefits(extra=spent, budget=budget)


def claude_card(service):
    def read():
        login = CLAUDE_LOGINS[service]
        token = claude_token(login)
        name = login.short
        if name is None:
            profile = read_json(home(login.config_dir, ".claude.json"))["oauthAccount"]
            assert profile["organizationUuid"] == login.org
            name = profile["organizationName"]
        data = fetch_json(CLAUDE_USAGE_URL, {
            "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json", "User-Agent": "usage-dashboard"})
        return *parse_claude(data), {"benefits": claude_benefits(data.get("extra_usage")), "account_name": name}
    return make_card(service, read)


def dashboard_card(card):
    """Split a Claude login's weekly pool for the dashboard. Keep cached readings intact across redraws."""
    if card.service not in CLAUDE_LOGINS:
        return card
    windows = {w.name: dataclasses.replace(w) for w in card.windows}
    if "Fable weekly" in windows:
        other, fable = windows["seven_day"], windows["Fable weekly"]
        if fable.resets_at == other.resets_at:
            fable.duration_s = other.duration_s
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

def codex_tokens(r):
    """Parse account/usage/read. An omitted date carries no observation."""
    def count(n):
        assert type(n) is int and n >= 0, f"tokens: {n!r}"
        return n

    lifetime = r["summary"].get("lifetimeTokens")
    if lifetime is not None:
        count(lifetime)
    rows = r.get("dailyUsageBuckets")
    if rows is None:
        return TokenUsage(lifetime)
    assert isinstance(rows, list), type(rows)
    daily = {}
    for row in rows:
        date = dt.date.fromisoformat(row["startDate"])
        assert date.isoformat() == row["startDate"] and date not in daily, row["startDate"]
        daily[date] = count(row["tokens"])
    return TokenUsage(lifetime, daily)


def codex_rate_limits(login):
    """Ask `codex app-server` (JSON-RPC over stdio, one JSON object per line) for account/rateLimits/read,
    signed in as the login in `login`'s folder. Codex refreshes that login itself."""
    exe = shutil.which("codex")
    assert exe, L["codex_missing"]
    folder = home(login.home)
    assert os.path.isdir(folder), L["codex_no_folder"].format(folder=folder)
    # Plugin features off: with them on, a 3-second run of codex 0.177.3 left an unfinished 30 MB plugin
    # download in the login folder (Dec 17), and the dashboard runs it every 5 minutes.
    flags = ["--disable", "plugins", "--disable", "remote_plugin"]
    # Its stderr, which explains a run that quits without replying. Normal runs write none.
    said = tempfile.TemporaryFile()
    p = subprocess.Popen([exe, "app-server", *flags], env={**os.environ, "CODEX_HOME": folder},
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=said, text=True)
    lines = queue.Queue()

    def gone():
        said.seek(0)
        return f'{L["codex_eof"]} {said.read().decode(errors="replace").strip()[-300:]}'.strip()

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
            raise AssertionError(gone()) from None

    def reply(rid):
        while True:  # skip notifications and server requests until the reply with our id
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            raw = lines.get(timeout=remaining)
            assert raw is not None, gone()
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
        if login.short is None:
            send({"id": 3, "method": "account/read", "params": {"refreshToken": False}})
            r = dict(r, workspaceName=reply(3)["account"].get("workspaceName"))
        # Read only this verified account's tokens. A failed second call leaves the quota usable.
        deadline = min(deadline, time.monotonic() + TOKEN_TIMEOUT_S)
        try:
            send({"id": 2, "method": "account/usage/read"})
            return r, codex_tokens(reply(2))
        except Exception as exc:
            return r, TokenUsage(error=L["token_error"].format(error=type(exc).__name__))
    except queue.Empty:
        raise TimeoutError(L["codex_timeout"].format(s=CODEX_TIMEOUT_S)) from None
    finally:
        p.kill()
        p.wait()
        # A launcher's app-server child outlives the kill and keeps stdout open until its stdin closes.
        with contextlib.suppress(BrokenPipeError, ValueError):
            p.stdin.close()
        reader.join(timeout=1)
        with contextlib.suppress(ValueError):
            p.stdout.close()
        said.close()


def parse_codex(r):
    # rateLimits is the main "codex" bucket. Windows are named by length: 5h, 168h (= 7 days).
    s = r["rateLimits"]
    windows = []
    for name in ("primary", "secondary"):
        w = s[name]
        if w is None:
            continue
        reset = epoch(w["resetsAt"]) if w["resetsAt"] is not None else None
        used = num(w["usedPercent"])
        if w["windowDurationMins"] is None:
            windows.append(Window(name, used, reset))
            continue
        mins = num(w["windowDurationMins"])
        assert mins > 0, f"windowDurationMins must be positive: {mins!r}"
        windows.append(Window(f"{mins / 60:g}h", used, reset, duration_s=mins * 60, burst=(mins <= 360)))
    check_optional_dict(s["credits"], "credits")
    check_optional_dict(r["rateLimitResetCredits"], "rateLimitResetCredits")
    return windows, now()


def codex_benefits(r):
    count, expiries = None, ()
    summary = r["rateLimitResetCredits"]
    if summary is not None:
        count = summary["availableCount"]
        assert type(count) is int and count >= 0, f"availableCount: {count!r}"
        credits = summary.get("credits")
        if credits is not None:
            assert isinstance(credits, list)
            expiries = tuple(sorted(epoch(c["expiresAt"]) for c in credits
                                    if c["resetType"] == "codexRateLimits" and c["status"] == "available"
                                    and c["expiresAt"] is not None))
            assert len(expiries) <= count
    limits = r["rateLimits"]
    cap = limits.get("individualLimit")
    extra = budget = ""
    if cap is not None:
        unit = cap.get("unit", "credit")
        assert unit in ("usd", "credit"), f"unknown individualLimit unit: {unit!r}"
        used, raw_limit = cap["used"], cap["limit"]
        assert isinstance(used, (str, int, float)) and not isinstance(used, bool), f"used: {used!r}"
        assert isinstance(raw_limit, (str, int, float)) and not isinstance(raw_limit, bool), f"limit: {raw_limit!r}"
        used_num = decimal.Decimal(str(used))
        assert used_num.is_finite() and used_num >= 0, f"used: {used!r}"
        limit = "∞" if raw_limit == "unlimited" else raw_limit
        if unit == "usd":
            extra = "" if used_num == 0 else f"${used}"
            budget = f' / {"∞" if limit == "∞" else f"${limit}"}'
        else:
            extra = "" if used_num == 0 and limit == "∞" else f'{L["credits"]} {used}'
            budget = f" / {limit}"
    return Benefits(count, expiries, extra, budget)


def codex_card(service):
    def read():
        r, tokens = codex_rate_limits(CODEX_LOGINS[service])
        allowed = r.get("ordinaryUsageAllowed")
        assert allowed is None or type(allowed) is bool
        workspace = r.get("workspaceName")
        name = f"{workspace} Codex" if workspace else None
        return *parse_codex(r), {"benefits": codex_benefits(r), "tokens": tokens, "allowed": allowed, "account_name": name}
    return make_card(service, read)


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
                                  duration_s=AGY_WINDOW_S.get(win_kind), burst=(win_kind == "5h"), group=g["name"]))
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


def copilot_benefits(d):
    premium = d["quota_snapshots"].get("premium_interactions", {})
    used = premium.get("overage_count")
    if used is None or num(used) == 0:
        return Benefits()
    return Benefits(extra=f'{L["units"]} {used}')


def copilot_card():
    def read():
        d = copilot_usage()
        return *parse_copilot(d), {"benefits": copilot_benefits(d)}
    return make_card("GitHub Copilot", read)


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
    available = {"Claude Duet": duet_card, **claude, **codex,
                 "Antigravity": antigravity_card, "GitHub Copilot": copilot_card}
    return {k: v for k, v in available.items() if k in claude or k in codex or k in OTHER}


def all_cards():
    return [read() for read in readers().values()]


def active_services():
    """Multi-account services matching the default CLI login (~/.claude.json, ~/.codex/auth.json)."""
    active = set()
    claude_cfg = home(".claude.json")
    if os.path.exists(claude_cfg):
        org = (read_json(claude_cfg).get("oauthAccount") or {}).get("organizationUuid")
        active.update(svc for svc, login in CLAUDE_LOGINS.items() if login.org == org)
    codex_auth = home(".codex", "auth.json")
    if os.path.exists(codex_auth):
        acct = (read_json(codex_auth).get("tokens") or {}).get("account_id")
        active.update(svc for svc, login in CODEX_LOGINS.items() if login.account == acct)
    return active


def reset_tooltip(reset_at, idle):
    blurb = L["idle_tip"] if idle else L["reset_tip"]
    return f"{local(reset_at)}\n{blurb}" if blurb else local(reset_at)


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


def urgency(w, at, expiries=()):
    """Return dp/dt (required pace divided by days left, in ×/day), math.inf if elapsed, or None."""
    if w.used_pct is None or w.resets_at is None or w.duration_s is None:
        return None
    assert w.duration_s > 0, f"duration_s must be positive: {w.duration_s!r}"
    assert all(expiry > at for expiry in expiries), "expiries must be in the future"
    left = 100.0 - (w.used_pct + w.lost_pct)
    if left <= 0:
        return None
    seconds_left = diff_s(w.resets_at, at)
    if seconds_left <= 0:
        return math.inf
    # A banked Codex reset can replace the scheduled date. Finish the current allowance
    # by the first expiry, then one more per subsequent expiry inside the current window.
    deadlines = [(left, seconds_left)]
    deadlines.extend((left + 100 * i, diff_s(expiry, at))
                     for i, expiry in enumerate(expiries) if expiry < w.resets_at)
    return max(amount * w.duration_s * 86400 / (100 * seconds ** 2) for amount, seconds in deadlines)


def live_benefits(card, at):
    """A redraw can reuse an older snapshot after one of its banked resets has expired."""
    b = getattr(card, "benefits", Benefits())
    live = tuple(t for t in b.expiries if t > at)
    expired = len(b.expiries) - len(live)
    return dataclasses.replace(b, resets=b.resets - expired, expiries=live) if expired else b


def reset_urgency(resets, expiries, at):
    """CSS state class for a row's free-reset pill: muted at 0/unknown, orange <= 7d, red <= 1d."""
    if not resets:
        return " is-muted"
    left = diff_s(expiries[0], at) if expiries else math.inf
    if left <= 86400:
        return " is-urgent"
    if left <= 7 * 86400:
        return " is-soon"
    return ""


def benefits_html(card, at):
    """Header pills for free resets and extra usage, always shown (grayed out when zero or unreported)."""
    b = live_benefits(card, at)
    e = html.escape
    url = USAGE_URL.get(card.service)

    def pill(cls, text, tip, href=None, attrs=""):
        t = e(tip)
        if href:
            return (f'<a class="benefits-badge {cls}" href="{e(href)}" target="_blank" '
                    f'rel="noopener noreferrer" data-tip="{t}" aria-label="{t}"{attrs}>{e(text)}</a>')
        return f'<span class="benefits-badge {cls}" data-tip="{t}" tabindex="0" aria-label="{t}"{attrs}>{e(text)}</span>'

    count_str = "—" if b.resets is None else str(b.resets)
    reset_tip = (L["claude_resets"] if b.resets is None and card.service in CLAUDE_LOGINS
                 else "\n".join([L["resets"].format(count=count_str), *map(local, b.expiries)]))
    expiries_json = json.dumps([[int(t.timestamp() * 1000), local(t)] for t in b.expiries], separators=(",", ":"))
    reset_attrs = "" if b.resets is None else f' data-count="{b.resets}" data-expiries="{e(expiries_json)}"'
    reset_pill = pill("reset-credit" + reset_urgency(b.resets, b.expiries, at), f"↺ {count_str}",
                      reset_tip, href=url if card.service in CLAUDE_LOGINS else None, attrs=reset_attrs)

    extra_text = b.extra or "$0"
    extra_tip = L["extra"].format(amount=extra_text + b.budget)
    extra_cls = "extra-usage" if b.extra else "extra-usage is-muted"
    extra_pill = pill(extra_cls, extra_text, extra_tip, href=url)
    return reset_pill + extra_pill


def burst_for(card, w):
    """The short limit shared by this login's rows in the same model group."""
    return next((b for b in card.windows if b.burst and getattr(b, "group", "") == getattr(w, "group", "")), None)


def waiting(card, b, at):
    # Codex can still explicitly allow use when its rounded short percentage reaches 100.
    allowed = getattr(card, "allowed", None)
    if b is not None and exhausted(b) and b.resets_at is not None and card.as_of < b.resets_at:
        return allowed is not True and at < b.resets_at
    return allowed is False


def burst_html(card, w, at):
    b = burst_for(card, w)
    if w.burst or b is None or b.used_pct is None:
        return ""
    pct = format_pct(b.used_pct, card.service)
    hours = b.duration_s / 3600
    tip = f"{hours:g} h · {pct}"
    countdown = ""
    if b.resets_at is not None:
        tip += " · " + local(b.resets_at)
        if not exhausted(b) or waiting(card, b, at):
            countdown = f'<time data-resets-at="{int(b.resets_at.timestamp() * 1000)}"></time>'
    return (f'<span class="burst" data-tip="{html.escape(tip)}" style="--used:{clamp(b.used_pct)}%">'
            f'<i aria-hidden="true"></i>{countdown}</span>')


def priority_rows(cards, at=None):
    at = now() if at is None else at
    ranked, unranked = [], []
    for c in cards:
        for w in visible_windows(c):
            if w.burst or w.used_pct is None or w.resets_at is None or w.duration_s is None:
                unranked.append((c, w))
            else:
                row = PriorityRow(c, w, urgency(w, at, live_benefits(c, at).expiries))
                ranked.append(row)
    ranked.sort(key=lambda r: (r.urgency is None, waiting(r.card, burst_for(r.card, r.window), at),
                               -(r.urgency or 0), r.window.resets_at.astimezone(dt.timezone.utc),
                               r.window.used_pct + r.window.lost_pct))
    return ranked, unranked


# ------------------------------------------------------------------ graphs

def history_key(card, w):
    # Splitting a weekly pool changes the denominator of the bar still named seven_day.
    split = w.name == "seven_day" and any(other.name == "Fable weekly" for other in card.windows)
    return card.service, w.name, split


def visible_windows(card):
    """A short limit belongs beside its group's longer bar unless it is the only reading."""
    groups = {getattr(w, "group", "") for w in card.windows if not w.burst}
    return (w for w in card.windows if not w.burst or getattr(w, "group", "") not in groups)


def record_history(directory, cards):
    """A redraw repeats cached readings. Store each source timestamp once, even across restarts."""
    history = {}
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS readings (
            service TEXT, quota TEXT, split INTEGER, deadline REAL, observed REAL, pct REAL,
            PRIMARY KEY (service, quota, split, observed)) WITHOUT ROWID""")
        for card in cards:
            stamp = card.as_of.timestamp()
            for w in visible_windows(card):
                if w.used_pct is None:
                    continue
                key = history_key(card, w)
                deadline = w.resets_at.timestamp() if w.resets_at else None
                db.execute("INSERT OR REPLACE INTO readings VALUES (?,?,?,?,?,?)",
                           (*key, deadline, stamp, w.used_pct))
                history[key] = db.execute("""SELECT observed, pct FROM readings
                    WHERE service=? AND quota=? AND split=? AND deadline IS ? AND observed<=?
                    ORDER BY observed""", (*key, deadline, stamp)).fetchall()
    return history


def previous_week(directory, cards):
    """Shift observations forward seven days. Each change of reset starts a separate stroke."""
    week = 7 * 86400
    previous = {}
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db:
        for card in cards:
            for w in visible_windows(card):
                if w.duration_s != week or w.resets_at is None:
                    continue
                key = history_key(card, w)
                end = w.resets_at.timestamp()
                rows = db.execute("""SELECT deadline, observed, pct FROM readings
                    WHERE service=? AND quota=? AND split=? AND observed BETWEEN ? AND ?
                    AND deadline != ? ORDER BY observed""", (*key, end - 2 * week, end - week, end))
                segments = ([(t + week, p) for _, t, p in group]
                            for _, group in itertools.groupby(rows, key=lambda r: r[0]))
                previous[key] = [line for line in segments if len(line) > 1]
    return previous


def prior_deadlines(directory, at):
    """Most recent recorded reset timestamp per window series, when already elapsed."""
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db:
        rows = db.execute("""SELECT service, quota, split, deadline FROM (
                SELECT service, quota, split, deadline,
                       ROW_NUMBER() OVER (PARTITION BY service, quota, split ORDER BY observed DESC) AS rn
                FROM readings WHERE deadline IS NOT NULL)
            WHERE rn = 1 AND deadline <= ?""", (at.timestamp(),)).fetchall()
    return {(s, q, bool(sp)): epoch(t) for s, q, sp, t in rows}


def disclosure(card, w, label, history, extra, previous=()):
    """The disclosure follows its row through reordering and even an error or a quota reset."""
    key = "/".join(urllib.parse.quote(k, safe="") for k in (card.service, label))
    # Accessible name for this bar's usage history.
    name = f"Usage history · {html.escape(label)}"
    plot = ""
    if w.used_pct is not None:
        samples = [(card.as_of.timestamp(), w.used_pct)] if history is None else history[history_key(card, w)]
        plot = _plot(samples, w, name, lambda pct: format_pct(pct, card.service), previous)
    return (f'<details class="trend" data-trend="trend/{key}"><summary aria-label="{name}"></summary>'
            f'{plot}{extra}</details>')


def _plot(samples, w, name, percent, previous=()):
    """Plot the whole period. Without a known period only the observed range has meaning."""
    first, last = samples[0][0], samples[-1][0]
    target = pace_dot = pace_key = ""
    # An estimated deadline can put the latest reading outside the stated period.
    start = window_start(w)
    if start is not None and start.timestamp() <= last <= w.resets_at.timestamp():
        first, last = start.timestamp(), w.resets_at.timestamp()
        samples = [(t, p) for t, p in samples if t >= first]
        target = '<line class="target" x1="0" y1="100" x2="100" y2="{top}"/>'
        pace_dot = '<span class="pace-dot" aria-hidden="true"></span>'
        pace_key = '<span class="pace-key"></span>'
    else:
        previous = ()
    ceiling = max(100, max(p for line in (samples, *previous) for _, p in line))
    top = 100 - 10000 / ceiling

    def x(t):
        return 100 * (t - first) / (last - first) if first < last else 50

    def points(line):
        return " ".join(f"{x(t):.6f},{100 - 100 * max(0, p) / ceiling:.6f}" for t, p in line)

    background = "".join(f'<path class="previous" d="M{points(line)}"/>' for line in previous)
    values = html.escape(json.dumps([(int(t * 1000), percent(p)) for t, p in samples], separators=(",", ":")))
    callout = (f'<div class="callout" aria-hidden="true">'
               f'<div class="callout-time"></div>'
               f'<div class="callout-vals"><span class="usage-key"></span>{pace_key}</div></div>')
    return (
        f'<figure data-values="{values}" data-start="{int(first * 1000)}" data-end="{int(last * 1000)}">'
        f'<div class="plot" role="slider" tabindex="0" aria-label="{name}" aria-valuemin="0" '
        f'aria-valuemax="{len(samples) - 1}" style="--top:{top}%">'
        '<svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">'
        f'{background}{target.format(top=top)}<polyline points="{points(samples)}"/></svg>'
        f'<span class="cursor" aria-hidden="true"></span><i></i>{pace_dot}{callout}</div>'
        '<div class="dates"><span></span><span></span></div></figure>')


GRAPH_CSS = """
.trend { grid-column: 1; min-width: 0; font: 12px/1.4 var(--font); font-variant-numeric: tabular-nums; }
.trend > summary {
  position: absolute;
  left: -24px;
  top: 0;
  width: 24px;
  height: 44px;
  cursor: pointer;
  display: grid;
  place-items: center;
  list-style: none;
  border-radius: 5px;
}
.trend > summary::-webkit-details-marker { display: none; }
.trend > summary::before {
  content: "";
  border: 5px solid transparent;
  border-left: 7px solid currentColor;
  border-right: 0;
}
.trend > summary:hover { color: var(--text); background: var(--hover-bg); }
.trend[open] > summary::before { transform: rotate(90deg); }
.trend > summary:focus-visible, .trend .plot:focus-visible { outline: 2px solid var(--focus); }
.trend figure { --red: #ff3045; margin: 20px 5px 8px 0; }
.trend .plot {
  position: relative;
  margin-left: 36px;
  height: clamp(90px, 20vw, 135px);
  background: linear-gradient(var(--track-ring) 1px, transparent 1px),
              linear-gradient(90deg, var(--track-ring) 1px, transparent 1px);
  background-size: 25% 25%;
  box-shadow: inset -1px -1px var(--track-ring);
  cursor: crosshair;
  touch-action: pan-y;
  user-select: none;
  -webkit-user-select: none;
}
.plot::before, .plot::after { position: absolute; right: calc(100% + 5px); font-size: 10px; }
.plot::before { content: "100%"; top: var(--top); transform: translateY(-50%); }
.plot::after { content: "0%"; bottom: 0; transform: translateY(50%); }
.plot svg { display: block; width: 100%; height: 100%; overflow: visible; }
.plot svg > * { fill: none; stroke-width: 2px; vector-effect: non-scaling-stroke; stroke-linejoin: round; }
.plot .target { stroke: var(--red); }
.plot .previous { stroke: var(--accent); opacity: 0.23; pointer-events: none; }
.plot polyline { stroke: var(--accent); stroke-width: 2.75px; }
.plot .projection { stroke: var(--accent); stroke-dasharray: 0.5 5; stroke-linecap: round; }
.plot.is-projected .usage-key::before { width: 14px; height: 0; background: none;
                                        border-radius: 0; border-top: 2px dotted var(--accent); }
.plot .cursor {
  position: absolute;
  top: -6px;
  bottom: 0;
  width: 0;
  border-left: 1px dashed var(--text-muted, #636874);
  pointer-events: none;
  opacity: 0;
  transition: opacity 110ms ease-out;
}
.plot:has(.callout.is-inside) .cursor { top: 0; }
.plot i, .plot .pace-dot {
  box-sizing: border-box;
  position: absolute;
  border-radius: 50%;
  transform: translate(-50%, -50%);
  pointer-events: none;
}
.plot i {
  width: 5px;
  height: 5px;
  background: var(--accent);
}
.plot.is-active i { width: 8px; height: 8px; border: 1px solid var(--bg); }
.plot.is-outside i { opacity: 0.35; box-shadow: none; }
.plot .pace-dot {
  width: 9px;
  height: 9px;
  background: var(--red);
  border: 1.5px solid var(--bg, #fff);
  opacity: 0;
  transition: opacity 110ms ease-out;
}
.plot .callout {
  box-sizing: border-box;
  position: absolute;
  left: 0;
  bottom: calc(100% + 6px);
  z-index: 10;
  max-width: 100%;
  padding: 5px 9px;
  border-radius: 7px;
  background: var(--callout-bg, rgba(255, 255, 255, 0.96));
  border: 1px solid var(--callout-border, rgba(17, 19, 24, 0.12));
  box-shadow: var(--callout-shadow, 0 4px 12px rgba(17, 19, 24, 0.08), 0 1px 2px rgba(17, 19, 24, 0.04));
  white-space: nowrap;
  pointer-events: none;
  opacity: 0;
  visibility: hidden;
  transition: opacity 110ms ease-out, visibility 0s linear 110ms;
}
.plot .callout.is-inside { bottom: auto; top: 6px; }
.plot.is-active .cursor, .plot.is-active .pace-dot { opacity: 1; transition: opacity 100ms ease-out; }
.plot.is-active .callout { opacity: 1; visibility: visible; transition: opacity 100ms ease-out, visibility 0s; }
.callout-time {
  font-size: 10.5px;
  line-height: 1.3;
  color: var(--text-muted, #636874);
  font-feature-settings: "tnum" 1;
}
.callout-vals {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 1px;
  font-size: 12px;
  line-height: 1.35;
  font-feature-settings: "tnum" 1;
}
.usage-key, .pace-key { display: inline-flex; align-items: center; gap: 5px; color: var(--text, #111318); }
.usage-key { font-weight: 600; }
.pace-key { font-weight: 500; }
.usage-key::before, .pace-key::before {
  content: "";
  box-sizing: border-box;
  flex-shrink: 0;
}
.usage-key::before { width: 7px; height: 7px; border-radius: 100%; background: var(--accent); }
.pace-key::before { width: 11px; height: 2px; background: var(--red); }
.plot.is-outside .usage-key { color: var(--text-muted, #636874); font-weight: 500; }
.plot.is-outside .usage-key::before { background: transparent; border: 1.5px solid var(--text-muted, #636874); }
.trend .dates { display: flex; justify-content: space-between; margin: 9px 0 0 36px; font-size: 10px; }
.trend .dates.single { justify-content: center; }
.trend .dates.single span:last-child { display: none; }
@media (prefers-reduced-motion: reduce) {
  .plot .callout, .plot .cursor, .plot .pace-dot { transition: none; }
}
@media (forced-colors: active) {
  .plot .target { stroke: CanvasText; stroke-dasharray: 5 3; }
  .plot polyline, .plot .projection, .plot .previous { stroke: LinkText; }
  .plot .cursor { border-left-color: CanvasText; }
  .plot i { background: LinkText; border-color: Canvas; box-shadow: none; forced-color-adjust: none; }
  .plot .pace-dot { background: Canvas; border-color: CanvasText; forced-color-adjust: none; }
  .plot .callout { background: Canvas; color: CanvasText; border-color: CanvasText; box-shadow: none; }
  .plot.is-outside .usage-key { color: GrayText; }
  .plot.is-outside .usage-key::before { background: Canvas; border: 1.5px dotted GrayText; }
}
"""


GRAPH_JS = """
  const graphClock = {timeZone: "America/Los_Angeles", month: "2-digit", day: "2-digit",
                      hour: "2-digit", minute: "2-digit", hourCycle: "h23"};
  const axisDate = new Intl.DateTimeFormat("en-US", graphClock);
  const sampleDate = new Intl.DateTimeFormat("en-US", {...graphClock, timeZoneName: "short"});
  const fmtAxis = ms => axisDate.format(ms).replace(",", "");
  const fmtSample = ms => sampleDate.format(ms).replace(",", "");
  if (!window.__graphDismiss) {
    window.__graphDismiss = true;
    const resetAll = target => document.querySelectorAll(".plot.is-active").forEach(p => {
      if (!target || !p.contains(target)) p._reset?.();
    });
    document.addEventListener("pointerdown", e => resetAll(e.target));
    document.addEventListener("keydown", e => { if (e.key === "Escape") resetAll(); });
    window.addEventListener("scroll", () => resetAll());
    window.addEventListener("resize", () => resetAll());
  }
  document.querySelectorAll("details[data-trend]").forEach(d => {
    const key = d.dataset.trend;
    d.open = history.state?.[key] === true;
    d.ontoggle = () => history.replaceState({...history.state, [key]: d.open}, "");
  });
  document.querySelectorAll(".trend figure").forEach(fig => {
    const start = Number(fig.dataset.start), end = Number(fig.dataset.end);
    const dates = fig.querySelector(".dates");
    if (start === end) {
      dates.classList.add("single");
      dates.firstChild.textContent = fmtSample(start);
      dates.lastChild.textContent = "";
    } else {
      dates.firstChild.textContent = fmtAxis(start);
      dates.lastChild.textContent = fmtAxis(end);
    }
    const values = JSON.parse(fig.dataset.values);
    const plot = fig.querySelector(".plot");
    const points = plot.querySelector("polyline").points;
    const dot = plot.querySelector("i");
    const cursor = plot.querySelector(".cursor");
    const paceDot = plot.querySelector(".pace-dot");
    const callout = plot.querySelector(".callout");
    const timeEl = callout.querySelector(".callout-time");
    const usageKey = callout.querySelector(".usage-key");
    const paceKey = callout.querySelector(".pace-key");
    const topPct = parseFloat(plot.style.getPropertyValue("--top")) || 0;
    const last = values.length - 1;
    const obsFirst = values[0][0], obsLast = values[last][0];
    // Store the chosen time, so fresh samples extend the same interval after a poll.
    const projectionKey = "projection/" + fig.closest("details").dataset.trend;
    const current = points.getItem(last);
    function project(ms) {
      plot.querySelector(".projection")?.remove();
      if (!(obsFirst <= ms && ms < obsLast && current.y > topPct)) return;
      const i = values.findIndex(([t]) => t > ms);
      const a = points.getItem(i - 1), b = points.getItem(i);
      const fraction = (ms - values[i-1][0]) / (values[i][0] - values[i-1][0]);
      const x = a.x + fraction * (b.x - a.x), y = a.y + fraction * (b.y - a.y);
      // In SVG, y falls as usage rises. Clip at either boundary of the chart.
      if (x >= current.x) return;
      const slope = (y - current.y) / (current.x - x);
      const boundary = slope > 0 ? topPct : 100;
      const dx = Math.min(100 - current.x, slope === 0 ? Infinity : (current.y - boundary) / slope);
      const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line.setAttribute("class", "projection");
      line.setAttribute("x1", x);
      line.setAttribute("y1", y);
      line.setAttribute("x2", current.x + dx);
      line.setAttribute("y2", current.y - slope * dx);
      plot.querySelector("svg").append(line);
      return {endX: current.x + dx, slope};
    }
    let projection = project(history.state?.[projectionKey]);
    function choose(ms) {
      projection = project(ms);
      history.replaceState({...history.state, [projectionKey]: projection ? ms : null}, "");
    }
    const stops = [];
    if (paceKey && start < obsFirst) stops.push({edge: true, x: 0, time: start});
    for (let i = 0; i <= last; i++) stops.push({edge: false, index: i});
    if (paceKey && end > obsLast) stops.push({edge: true, x: 100, time: end});
    plot.setAttribute("aria-valuemax", stops.length - 1);
    const restStop = stops.findIndex(s => !s.edge && s.index === last);
    let selected = restStop;
    function render(xPct, timeMs, usageStr, observed, projected = false) {
      const timeTxt = fmtSample(timeMs);
      timeEl.textContent = timeTxt;
      usageKey.textContent = usageStr;
      const parts = [timeTxt, usageStr];
      if (paceKey) {
        const paceTxt = xPct.toFixed(1) + "%";
        paceKey.textContent = paceTxt;
        parts.push(paceTxt);
      }
      plot.classList.toggle("is-outside", !observed);
      plot.classList.toggle("is-projected", projected);
      cursor.style.left = xPct + "%";
      if (paceDot) {
        paceDot.style.left = xPct + "%";
        paceDot.style.top = (100 - (100 - topPct) * xPct / 100) + "%";
      }
      const plotW = plot.clientWidth;
      if (plotW) {
        const tipW = callout.offsetWidth;
        const left = Math.max(0, Math.min(plotW * xPct / 100 - tipW / 2, plotW - tipW));
        callout.style.transform = `translate3d(${left}px,0,0)`;
        callout.classList.toggle("is-inside", plot.getBoundingClientRect().top < callout.offsetHeight + 8);
      }
      plot.setAttribute("aria-valuetext", parts.join(", "));
    }
    function forecast(x) {
      const y = Math.max(topPct, Math.min(100, current.y - (x - current.x) * projection.slope));
      dot.style.left = x + "%";
      dot.style.top = y + "%";
      const pct = 100 * (100 - y) / (100 - topPct);
      render(x, start + (end - start) * x / 100, pct.toFixed(1) + "%", true, true);
    }
    function selectStop(idx) {
      selected = Math.max(0, Math.min(idx, stops.length - 1));
      const stop = stops[selected];
      plot.setAttribute("aria-valuenow", selected);
      if (stop.edge) {
        if (stop.x === 100 && projection) return forecast(projection.endX);
        const p = points.getItem(stop.x === 0 ? 0 : last);
        dot.style.left = p.x + "%";
        dot.style.top = p.y + "%";
        render(stop.x, stop.time, "—", false);
      } else {
        const p = points.getItem(stop.index);
        dot.style.left = p.x + "%";
        dot.style.top = p.y + "%";
        render(p.x, values[stop.index][0], values[stop.index][1], true);
      }
    }
    function reset() {
      plot.classList.remove("is-active");
      selectStop(restStop);
    }
    function scrub(clientX) {
      const rect = plot.getBoundingClientRect();
      if (!rect.width) return;
      const u = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const xPx = u * rect.width;
      const firstX = points.getItem(0).x * rect.width / 100;
      const lastX = points.getItem(last).x * rect.width / 100;
      plot.classList.add("is-active");
      if (projection && xPx > lastX && xPx <= projection.endX * rect.width / 100 + 3) {
        selected = stops.length - 1;
        plot.setAttribute("aria-valuenow", selected);
        return forecast(Math.min(u * 100, projection.endX));
      }
      if (start === end || (xPx >= firstX - 6 && xPx <= lastX + 6)) {
        const time = start + (end - start) * u;
        let i = 0;
        while (i < last && (values[i][0] + values[i + 1][0]) / 2 < time) i++;
        selectStop(stops.findIndex(s => !s.edge && s.index === i));
      } else {
        selected = xPx < firstX ? 0 : stops.length - 1;
        plot.setAttribute("aria-valuenow", selected);
        const p = points.getItem(xPx < firstX ? 0 : last);
        dot.style.left = p.x + "%";
        dot.style.top = p.y + "%";
        render(u * 100, start + (end - start) * u, "—", false);
      }
    }
    plot._reset = reset;
    reset();
    let down;
    plot.onpointerdown = event => {
      down = event.clientX;
      scrub(event.clientX);
      if (event.isTrusted && event.pointerType !== "mouse") plot.setPointerCapture(event.pointerId);
    };
    plot.onclick = event => {
      if (Math.abs(event.clientX - down) > 5) return;
      const box = plot.getBoundingClientRect();
      choose(start + (end - start) * (event.clientX - box.left) / box.width);
      scrub(event.clientX);
    };
    plot.onpointermove = event => {
      if (event.pointerType === "mouse" || plot.classList.contains("is-active")) scrub(event.clientX);
    };
    plot.onpointercancel = reset;
    plot.onpointerleave = event => {
      if (event.pointerType === "mouse" && !plot.matches(":focus-visible")) reset();
    };
    plot.onfocus = () => {
      if (!plot.classList.contains("is-active")) {
        plot.classList.add("is-active");
        selectStop(selected);
      }
    };
    plot.onblur = reset;
    plot.onkeydown = event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(values[stops[selected].index]?.[0]);
        selectStop(selected);
      }
      const next = {ArrowLeft: selected - 1, ArrowRight: selected + 1, ArrowDown: selected - 1,
                    ArrowUp: selected + 1, Home: 0, End: stops.length - 1}[event.key];
      if (next != null) {
        event.preventDefault();
        plot.classList.add("is-active");
        selectStop(next);
      }
    };
  });
"""


# ------------------------------------------------------------------ output

CONTROL_CSS = """
.sort {
  display: grid;
  margin: 0 calc(var(--refresh-width) + 6px) 15px 20px;
  grid-template-columns: 30px auto 30px var(--main-clock);
  border-bottom: 1px solid var(--track-ring);
  padding-bottom: 5px;
}
.sort button {
  color: var(--text-muted);
  width: 30px;
  height: 28px;
  background: transparent;
  border: none;
  cursor: pointer;
}
.sort button:is(:hover,[aria-pressed=true]) { color: var(--text); background: var(--hover-bg); }
.sort button:last-child { justify-self: end; }
.sort svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 1.8;
            stroke-linecap: round; stroke-linejoin: round; }
.grip { cursor: grab; touch-action: none; user-select: none; overflow-wrap: anywhere; }
.grip:hover .dot { box-shadow: 0 -5px var(--accent), 0 5px var(--accent); transform: scale(.65); }
.row.dragging { opacity: .5; }
.row.dragging .grip { cursor: grabbing; }
.drop-before::after, .drop-after::after { content: ""; position: absolute; inset-inline: 0;
                                          height: 2px; background: var(--focus); }
.drop-before::after { top: -10px; }
.drop-after::after { bottom: -10px; }
.alarms { position: fixed; inset: 12px 0 auto; z-index: 20; display: grid; justify-items: center;
          gap: 6px; pointer-events: none; }
.alarms button { background: var(--text); color: var(--bg); padding: 12px 18px; font: 600 16px var(--font);
                 border: none; box-shadow: var(--callout-shadow); border-radius: 9px;
                 pointer-events: auto; cursor: pointer; }
.alarms button::after { content: "×"; margin-left: 18px; }
@media (max-width: 410px) { .sort { margin-right: 4px; } }
"""


CONTROL_JS = """
  const list = document.querySelector(".rows");
  const ranked = Array.from(list.children);
  const rowKey = row => row.querySelector(".trend").dataset.trend;
  const label = row => row.querySelector(".name").textContent;
  const headers = document.querySelectorAll("[data-sort]");
  function arrange(order) {
    const manual = Array.isArray(order);
    const positions = new Map(manual ? order.map((key, i) => [key, i]) : []);
    const deadline = row => Number(row.querySelector("." + order + " time")?.dataset.resetsAt ?? Infinity);
    const by = {
      urgency: () => 0,
      name: (a, b) => label(a).localeCompare(label(b)),
      burst: (a, b) => deadline(a) - deadline(b),
      reset: (a, b) => deadline(a) - deadline(b)
    };
    const index = row => positions.get(rowKey(row)) ?? Infinity;
    list.append(...ranked.slice().sort(manual ? (a, b) => index(a) - index(b) : by[order]));
    headers.forEach(h => h.ariaPressed = String(h.dataset.sort === order));
    history.replaceState({...history.state, order}, "");
  }
  arrange(history.state?.order ?? "urgency");
  headers.forEach(h => h.onclick = () => arrange(h.dataset.sort));

  for (const row of ranked) {
    const grip = row.querySelector(".name");
    grip.classList.add("grip");
    grip.dataset.tip = [grip.title, grip.dataset.move].filter(Boolean).join("\\n");
    let target, after;
    function cancel() {
      row.classList.remove("dragging");
      target?.classList.remove("drop-before", "drop-after");
      target = null;
    }
    function move(to, below) {
      cancel();
      if (!to || to === row) return;
      to[below ? "after" : "before"](row);
      arrange(Array.from(list.children, rowKey));
      grip.focus({preventScroll:true});
    }
    grip.onpointerdown = event => {
      if (event.button !== 0) return;
      row.classList.add("dragging");
      if (event.isTrusted) grip.setPointerCapture(event.pointerId);
    };
    grip.onpointermove = event => {
      if (!row.classList.contains("dragging")) return;
      dismiss();
      target?.classList.remove("drop-before", "drop-after");
      target = Array.from(list.children).find(r => event.clientY <= r.getBoundingClientRect().bottom)
               ?? list.lastElementChild;
      const box = target.getBoundingClientRect();
      after = event.clientY > (box.top + box.bottom) / 2;
      if (target !== row) target.classList.add(after ? "drop-after" : "drop-before");
    };
    grip.onpointerup = () => move(target, after);
    grip.onpointercancel = cancel;
    grip.addEventListener("keydown", event => {
      if (!["ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      const down = event.key === "ArrowDown";
      move(down ? row.nextElementSibling : row.previousElementSibling, down);
    });
  }

  // An alarm belongs to a particular deadline, even if a poll replaces its row.
  const alarms = history.state?.alarms ?? {};
  const notices = document.querySelector(".alarms");
  const title = document.title;
  const clocks = Array.from(document.querySelectorAll(".clocks time"), time => {
    const box = time.parentElement, row = box.closest(".row"), ms = Number(time.dataset.resetsAt);
    const id = [rowKey(row), box.className, ms].join("/");
    box.onclick = () => {
      if (Date.now() >= ms) return;
      if (alarms[id]) delete alarms[id];
      else alarms[id] = {ms, name: label(row)};
      saveAlarms();
    };
    return {box, id, ms};
  });
  function saveAlarms() {
    history.replaceState({...history.state, alarms}, "");
    checkAlarms(Date.now());
  }
  function checkAlarms(now) {
    for (const {box, id, ms} of clocks) {
      box.ariaDisabled = String(ms <= now);
      box.ariaPressed = String(ms > now && !!alarms[id]);
    }
    for (const [id, alarm] of Object.entries(alarms)) {
      if (alarm.ms > now || document.getElementById(id)) continue;
      const button = document.createElement("button");
      button.id = id;
      button.textContent = alarm.name;
      button.onclick = () => {
        button.remove();
        delete alarms[id];
        saveAlarms();
      };
      notices.append(button);
    }
    document.title = notices.childElementCount ? "🔔 " + Array.from(notices.children, b => b.textContent).join(" · ") : title;
  }
"""



def sort_header():
    icons = {
        "urgency": "M14 2 4 14h7l-1 8 10-12h-7z",
        "name": "M2 10 5 2l3 8M3 8h4M2 14h6l-6 8h6M16 3v18m-4-4 4 4 4-4",
        "burst": "M12 3a9 9 0 1 1-9 9M12 7v5l4 2M3 9v-1M6 5l1 -1",
        "reset": "M3 6h18v15H3zM3 10h18M8 3v5m8-5v5",
    }
    return "".join(
        f'<button type="button" data-sort="{key}" data-tip="{html.escape(label)}">'
        f'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="{path}"/></svg></button>'
        for (key, path), label in zip(icons.items(), L["sort"], strict=True))

def bar_meta(card, win_name):
    key = card.service, win_name
    label, color = BAR_META.get(key, (win_name, "--text-muted"))
    name = getattr(card, "account_name", None)
    if card.service in CODEX_LOGINS:
        base, color = BAR_META[card.service, "168h"]
        account = name or base
        label = account if win_name == "168h" else f"{account} · {win_name}"
    if card.service in CLAUDE_LOGINS:
        account = name or CLAUDE_LOGINS[card.service].short or card.service
        label, color = claude_bars(account).get(win_name, (label, color))
        if win_name == "seven_day" and fable_window(card) is None:
            label = account
    return label, color


def error_bars(service):
    return [meta for (svc, _), meta in BAR_META.items() if svc == service] or [(service, "--text-muted")]


def token_table(cards, at):
    """Compare reported activity over the same calendar dates, independent of the rolling quotas."""
    e = html.escape
    end = at.astimezone(dt.timezone.utc).date()
    start = end - dt.timedelta(days=7)

    def count(n):
        return "—" if n is None else f"{n:,}"

    rows = []
    for c in cards:
        if c.service not in CODEX_LOGINS:
            continue
        t = getattr(c, "tokens", None) or TokenUsage()
        days = [n for day, n in (t.daily or {}).items() if start <= day < end]
        label, _ = bar_meta(c, "168h")
        recent = count(sum(days)) if days else count(None)
        rows.append(f'<tr><th scope="row">{e(label)}</th><td>{recent}</td>'
                    f'<td>{count(t.lifetime)}</td></tr>')
        if t.error:
            rows.append(f'<tr><td colspan="3" class="diagnostic">{e(t.error)}</td></tr>')
    return (f'<table><thead><tr><th>{e(L["account"])}</th><th>{e(L["recent"])}</th>'
            f'<th>{e(L["lifetime"])}</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


def html_page(cards, at=None, fetched=None, history=None, deadlines=None, active=None, *,
              public_url=None, colors=None, previous=None):
    e = html.escape
    at = now() if at is None else at
    # When each service was last read, keyed by service.
    fetched = {c.service: at for c in cards} if fetched is None else fetched
    assert fetched.keys() == {c.service for c in cards}, "one fetch time per service"
    deadlines = deadlines or {}
    active = set() if active is None else set(active)

    def prepare(card):
        c = dashboard_card(card)
        return dataclasses.replace(c, windows=[
            dataclasses.replace(w, resets_at=w.resets_at or deadlines.get(history_key(c, w)))
            for w in c.windows
        ])

    ranked, unranked = priority_rows(map(prepare, cards), at)

    def refresh_button(path, age, label):
        if public_url:
            return age
        return (f'<button type="button" class="refresh-btn" data-refresh="{e(path)}" '
                f'aria-label="{e(L["refresh"].format(label=label))}">'
                '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" '
                'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M19.08 15.15A7.75 7.75 0 1 1 18.57 7.89"/>'
                f'<polyline points="18.57 3.29 18.57 7.89 13.97 7.89"/></svg>{age}</button>')

    def render_row(card, label, color_var, w):
        used_pct = w.used_pct
        is_error = used_pct is None
        cls = "row is-error" if is_error else ("row is-exhausted" if exhausted(w) else "row")
        if card.service in active:
            cls += " is-active"
        err_attr = f' data-error="{e(card.error)}"' if card.error else ""
        if waiting(card, burst_for(card, w), at):
            cls += " waiting"
        if is_error or w.resets_at is None:
            muted = f'— {e(L["reset_suffix"])}' if L["reset_suffix"] else "—"
            reset_el = f'<span class="reset is-muted">{muted}</span>'
        else:
            idle = w.resets_at < at
            tip = e(reset_tooltip(w.resets_at, idle)).replace("\n", "&#10;")
            suffix = L["idle_suffix"] if idle else L["reset_suffix"]
            tail = f" {e(suffix)}" if suffix else ""
            reset_el = (f'<span class="reset" title="{tip}" data-reset-date="{e(local(w.resets_at))}">'
                        f'<time data-resets-at="{int(w.resets_at.timestamp() * 1000)}"></time>{tail}</span>')
        ideal = ideal_pct(w, card.as_of)
        fill_el = "" if is_error else f'<div class="fill" style="width:{clamp(used_2dp(used_pct))}%"></div>'
        limit_el = (f'<div class="fable-limit" title="{e(L["fable_limit"])}"></div>'
                    if not is_error and w.name == "seven_day" and fable_window(card) else "")
        now_el = ("" if is_error or ideal is None else
                  f'<div class="now" style="left:{ideal}%" data-tip="{e(L["asof_tick"])} · {ideal:.1f}%"></div>'
                  f'<div class="ghost" data-tip="{e(L["live_tick"])}" data-reset-ms="{int(w.resets_at.timestamp() * 1000)}" '
                  f'data-duration-ms="{int(w.duration_s * 1000)}"></div>')
        pct_txt = "—" if is_error else format_pct(used_pct, card.service)
        hint = e(w.budget_hint).replace("\n", "&#10;")
        pct_el = (
            f'<button type="button" class="pct duet-btn" data-duet="{e(w.edit_value)}">{e(pct_txt)}</button>'
            if card.service == "Claude Duet" else f'<span class="pct">{e(pct_txt)}</span>'
        )
        age = (f'<time class="age" data-as-of="{int(card.as_of.timestamp() * 1000)}" '
               f'data-fetched-at="{int(fetched[card.service].timestamp() * 1000)}"></time>')
        burst = burst_html(card, w, at)
        badges = "" if public_url else benefits_html(card, at)
        color_var = (colors or {}).get(card.service, color_var)
        diag = '<div class="diagnostic" role="status"></div>' if card.error else ""
        trend = disclosure(card, w, label, history, diag, (previous or {}).get(history_key(card, w), ()))
        return (
            f'<div class="{cls}" style="--accent: var({color_var})"{err_attr}>'
            f'<div class="row-head">'
            f'<div class="identity"><span class="name" title="{hint}" data-move="{e(L["move"])}"><span class="dot" aria-hidden="true"></span>{e(label)}</span>{badges}</div>'
            f'<div class="clocks">{burst}{reset_el}</div></div>'
            f'<div class="row-meter"><div class="clip">{fill_el}</div>{now_el}{limit_el}'
            f'{pct_el}</div>'
            f'<div class="status">{refresh_button(refresh_path(card.service), age, label)}</div>{trend}</div>'
        )

    rows_html = []
    for r in ranked:
        label, color_var = bar_meta(r.card, r.window.name)
        rows_html.append(render_row(r.card, label, color_var, r.window))
    for c, w in unranked:
        label, color_var = bar_meta(c, w.name)
        rows_html.append(render_row(c, label, color_var, w))
    for c in cards:
        if not c.windows:
            for label, color_var in error_bars(c.service):
                rows_html.append(render_row(c, label, color_var, Window(label, None, None)))

    # The page is dated by its oldest fetch, which schedules its next poll.
    # Refreshing every row one at a time therefore counts the same as refreshing them all.
    fetched_ms = int(min(fetched.values(), default=at).timestamp() * 1000)
    title = "quotidian"
    url = public_url or DASHBOARD_URL
    totals = "" if public_url else (f'<details data-trend="tokens"><summary>{e(L["tokens"])}</summary>\n'
                                    f'{token_table(cards, at)}\n</details>')
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<link rel="icon" type="image/svg+xml" href="favicon.svg">
<meta property="og:title" content="{title}">
<meta property="og:type" content="website">
<meta property="og:url" content="{e(url)}">
<meta property="og:image" content="{e(urllib.parse.urljoin(url, 'preview.png'))}">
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
  --callout-bg: rgba(255, 255, 255, 0.96);
  --callout-border: rgba(17, 19, 24, 0.12);
  --callout-shadow: 0 4px 12px rgba(17, 19, 24, 0.08), 0 1px 2px rgba(17, 19, 24, 0.04);
  --active-mix: 6%;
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
    --callout-bg: rgba(24, 26, 32, 0.96);
    --callout-border: rgba(255, 255, 255, 0.12);
    --callout-shadow: 0 6px 18px rgba(0, 0, 0, 0.45);
    --active-mix: 10%;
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
  --main-clock: 140px;
  max-width: 680px;
  margin: 0 auto;
  padding: clamp(40px, 9vh, 96px) clamp(20px, 5vw, 36px) 48px;
}}
.rows {{
  position: relative;
  isolation: isolate;
  display: flex;
  flex-direction: column;
  gap: 20px;
}}
.row {{
  position: relative;
  margin-left: 24px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) var(--refresh-width);
  column-gap: 6px;
}}
.row.is-active::before {{
  content: "";
  position: absolute;
  inset: -7px -8px -7px -26px;
  border-radius: 9px;
  background: color-mix(in srgb, var(--accent) var(--active-mix), transparent);
  border-left: 3px solid color-mix(in srgb, var(--accent) 72%, transparent);
  pointer-events: none;
  z-index: -1;
}}
.row-head {{
  display: flex;
  font-size: 14px;
  align-items: baseline;
  gap: 3px 8px;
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
.identity, .burst {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}}
.burst, .benefits-badge {{
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
  white-space: nowrap;
}}
[data-tip] {{
  cursor: help;
  border-radius: 4px;
  touch-action: manipulation;
}}
[data-tip]:focus-visible {{ outline: 2px solid var(--focus); outline-offset: 2px; }}
.benefits-badge {{
  display: inline-flex;
  align-items: center;
  padding: 3px 6px;
  background: var(--hover-bg);
  border-radius: 5px;
  color: var(--text);
  text-decoration: none;
}}
.benefits-badge.reset-credit {{
  background: color-mix(in srgb, var(--accent) 10%, var(--bg));
}}
.benefits-badge.is-soon {{
  color: var(--stale);
  background: color-mix(in srgb, var(--stale) 14%, var(--bg));
}}
.benefits-badge.is-urgent {{
  color: var(--err);
  background: color-mix(in srgb, var(--err) 14%, var(--bg));
}}
.benefits-badge.is-muted {{
  color: var(--text-muted);
  background: var(--hover-bg);
  opacity: 0.45;
}}
.benefits-badge.is-muted:is(:hover, :focus-visible) {{ opacity: 1; }}
a.benefits-badge {{ cursor: pointer; }}
.burst i {{
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: conic-gradient(currentColor var(--used), var(--track) 0);
  mask: radial-gradient(closest-side, transparent 58%, black 65%);
}}
.clocks {{
  display: grid;
  grid-template-columns: auto var(--main-clock);
  align-items: center;
  margin-left: auto;
}}
.clocks [data-tip] {{ cursor: pointer; padding-block: 5px; margin-block: -5px; }}
.clocks [aria-disabled=true] {{ cursor: help; }}
.clocks [aria-pressed=true]::before, .alarms button::before {{ content: "🔔"; font-size: 11px; margin-right: 3px; }}
.clocks [data-tip]:hover {{ background: var(--hover-bg); }}
.waiting .burst {{ color: var(--stale); }}
.waiting .row-meter {{ filter: grayscale(1); }}
.waiting .pct:not(.inside) {{ color: var(--text); }}
.diagnostic {{ color: var(--err); white-space: pre-wrap; margin-top: 10px; overflow-wrap: anywhere; }}
.burst {{ min-width: 24px; justify-content: flex-end; flex-wrap: nowrap; gap: 4px; }}
[role=tooltip] {{
  position: fixed;
  z-index: 10;
  width: max-content;
  max-width: min(340px, 100vw - 20px);
  padding: 10px 13px;
  border-radius: 8px;
  font: 13px/1.5 var(--font);
  font-variant-numeric: tabular-nums;
  background: var(--callout-bg);
  color: var(--text);
  border: 1px solid var(--callout-border);
  white-space: pre-line;
  overflow-wrap: anywhere;
  box-shadow: var(--callout-shadow);
  pointer-events: none;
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
  grid-column: 2;
  font-size: 12.5px;
  font-weight: 400;
  line-height: 1.3;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  white-space: nowrap;
}}
.reset.is-muted {{ opacity: 0.45; }}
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
.now[data-tip], .ghost[data-tip] {{ pointer-events: auto; }}
.now::before, .ghost::before {{ content: ""; position: absolute; inset: 0 -7px; }}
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
details {{ color: var(--text-muted); font-size: 13px; }}
summary {{ width: fit-content; line-height: 26px; cursor: pointer; }}
footer {{
  margin: 44px calc(var(--refresh-width) + 6px) 0 24px;
  padding-top: 20px;
  border-top: 1px solid var(--track-ring);
}}
footer table {{
  border-collapse: collapse;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  width: 100%;
  text-align: right;
}}
footer th, footer td {{ padding: 8px 0; border-bottom: 1px solid var(--track-ring); font-weight: 400; }}
footer th:first-child, footer .diagnostic {{ text-align: left; }}
footer tbody {{ color: var(--text); }}
@media (max-width: 520px) {{
  footer {{ margin-inline: 0; }}
  footer table {{ font-size: 11px; }}
  .row.is-active::before {{ inset: -7px -6px -7px -25px; }}
}}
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
  .wrap {{ padding-block: 32px; }}
  .identity {{ margin-left: 16px; }}
  .name {{ margin-left: -16px; }}
  .row {{ margin-left: 16px; }}
  .reset {{ font-size: 11px; }}
  .wrap {{ --main-clock: 122px; }}
}}
@media (max-width: 630px) {{
  .row-head {{ flex-direction: column; gap: 6px; align-items: flex-start; }}
  .clocks {{ width: 100%; }}
}}
@media (max-width: 410px) {{
  .row-head {{ grid-column: 1 / -1; grid-row: 1; }}
  .identity {{ padding-right: var(--refresh-width); }}
  .row .status {{ grid-row: 1; align-self: start; }}
  .row .status .refresh-btn {{ height: 26px; }}
  .clocks {{ padding-right: 4px; }}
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
  .fill {{ forced-color-adjust: none; background: CanvasText; }}
  .fable-limit::before {{ border-color: CanvasText; }}
  .benefits-badge {{ border: 1px solid currentColor; }}
  .benefits-badge.is-muted {{ opacity: 1; border-style: dotted; }}
  span.benefits-badge.is-muted, .reset.is-muted {{ opacity: 1; color: GrayText; }}
  .benefits-badge.is-soon {{ border-width: 2px; }}
  .benefits-badge.is-urgent {{ border-width: 2px; border-style: dashed; }}
  .row.is-exhausted .fill, .row.is-exhausted .dot {{ background: GrayText; opacity: 1; }}
  .now, .row.is-exhausted .now {{ forced-color-adjust: none; background: CanvasText; box-shadow: 0 0 0 1.5px Canvas; }}
  .ghost {{ forced-color-adjust: none; background: CanvasText; }}
  .duet-input:focus {{ outline: 2px solid Highlight; outline-offset: 1px; }}
  .duet-input:disabled, .refresh-btn:disabled {{ opacity: 1; }}
  .duet-input.is-duet-error, .status.is-refresh-error .refresh-btn {{ border-style: dashed; }}
  .row.is-active::before {{ background: transparent; border-left: 3px solid Highlight; }}
  [role=tooltip] {{ background: Canvas; color: CanvasText; border-color: CanvasText; box-shadow: none; }}
  footer {{ border-top-color: GrayText; }}
}}
{GRAPH_CSS}
{CONTROL_CSS}
@media (max-width: 520px) {{
  .trend {{ grid-column: 1 / -1; }}
}}
</style></head><body><main class="wrap" data-fetched-at="{fetched_ms}">
<div class="sort">{sort_header()}</div><div class="rows">{"".join(rows_html)}</div>
<footer>{totals}</footer></main>
<div role="tooltip" id="tip" hidden></div>
<div class="alarms" role="alert"></div>
<script>
(() => {{
{GRAPH_JS}
  document.querySelectorAll(".trend .diagnostic").forEach(el => {{
    el.textContent = el.closest(".row").dataset.error;
  }});
  const tip = document.getElementById("tip");
  let pinned = null, described = null;
  function dismiss() {{
    described?.removeAttribute("aria-describedby");
    described = null;
    pinned = null;
    tip.hidden = true;
  }}
  function describe(el) {{
    described?.removeAttribute("aria-describedby");
    described = el;
    tip.textContent = el.dataset.tip;
    el.setAttribute("aria-describedby", tip.id);
    tip.hidden = false;
    const box = el.getBoundingClientRect();
    const x = (box.left + box.right - tip.offsetWidth) / 2;
    const above = box.top - tip.offsetHeight - 8;
    tip.style.left = Math.max(10, Math.min(x, innerWidth - 10 - tip.offsetWidth)) + "px";
    tip.style.top = Math.max(6, Math.min(above >= 6 ? above : box.bottom + 8,
                                        innerHeight - tip.offsetHeight - 6)) + "px";
  }}
{CONTROL_JS}
  // Keep the original title as the description when scripts are disabled.
  document.querySelectorAll("[title], [data-tip]").forEach(el => {{
    const text = el.dataset.tip || el.title;
    el.removeAttribute("title");
    if (!text) return;
    el.dataset.tip = text;
    if (!el.textContent.trim()) el.setAttribute("aria-label", text);
    el.onfocus = () => describe(el);
    el.onblur = dismiss;
    el.onpointerenter = event => {{
      if (event.pointerType === "mouse" && !pinned) describe(el);
    }};
    el.onpointerleave = () => {{ if (!pinned) dismiss(); }};
    if (!el.matches("a, button")) {{
      el.tabIndex = 0;
      el.setAttribute("role", "button");
      el.onkeydown = event => {{
        if (event.key === "Enter" || event.key === " ") {{
          event.preventDefault();
          el.click();
        }}
      }};
    }}
  }});
  document.addEventListener("click", event => {{
    const el = event.target.closest("[data-tip]");
    if (!el || el.matches("a, button, .clocks [aria-pressed]") || el === pinned) {{
      if (el?.tagName === "A") el.blur();
      return dismiss();
    }}
    pinned = el;
    describe(el);
  }});
  document.addEventListener("keydown", event => {{ if (event.key === "Escape") dismiss(); }});
  window.addEventListener("scroll", dismiss);
  window.addEventListener("resize", dismiss);
  const THIN = "\\u2009";
  const RESET_SUFFIX = {json.dumps(L["reset_suffix"]).replace("</", "<\\/")};
  const IDLE_SUFFIX = {json.dumps(L["idle_suffix"]).replace("</", "<\\/")};
  const RESET_TIP = {json.dumps(L["reset_tip"]).replace("</", "<\\/")};
  const IDLE_TIP = {json.dumps(L["idle_tip"]).replace("</", "<\\/")};
  const STALE_S = {STALE_S};
  const POLL_MS = {POLL_S * 1000};
  let nextPoll = Number(document.querySelector("main[data-fetched-at]").dataset.fetchedAt) + POLL_MS;
  // The page's only duration formatter: the server leaves every live <time> empty for tick() to fill.
  // Duration as d/h/m/s separated by thin spaces, keeping lower units after the leading unit.
  function fmtHms(s) {{
    const sign = s < 0 ? "−" : "";
    s = Math.abs(Math.floor(s));
    const d = Math.floor(s / 86400);
    const h = Math.floor(s % 86400 / 3600);
    const m = Math.floor(s % 3600 / 60);
    const sec = s % 60;
    const parts = [[d, "d"], [h, "h"], [m, "m"], [sec, "s"]];
    const i = parts.findIndex(([v], idx) => v > 0 || idx === 3);
    return sign + parts.slice(i).map(([v, u]) => `${{v}}${{u}}`).join(THIN);
  }}
  function tick() {{
    const now = Date.now();
    checkAlarms(now);
    document.querySelectorAll("[data-resets-at]").forEach(el => {{
      const left = (Number(el.dataset.resetsAt) - now) / 1000;
      el.textContent = fmtHms(left);
      const box = el.closest(".reset");
      if (box) {{
        const idle = left < 0;
        const suffix = idle ? IDLE_SUFFIX : RESET_SUFFIX;
        const tail = el.nextSibling || box.appendChild(document.createTextNode(""));
        tail.nodeValue = suffix ? " " + suffix : "";
        const blurb = idle ? IDLE_TIP : RESET_TIP;
        box.dataset.tip = blurb ? box.dataset.resetDate + "\\n" + blurb : box.dataset.resetDate;
        if (described === box) tip.textContent = box.dataset.tip;
      }}
    }});
    document.querySelectorAll(".reset-credit[data-expiries]").forEach(badge => {{
      const all = JSON.parse(badge.dataset.expiries);
      const live = all.filter(([ms]) => ms > now);
      if (live.length !== all.length) {{
        const n = Number(badge.dataset.count) - (all.length - live.length);
        badge.dataset.count = n;
        badge.dataset.expiries = JSON.stringify(live);
        badge.textContent = "↺ " + n;
        const label = {json.dumps(L["resets"]).replace("</", "<\\/")}.replace("{{count}}", n);
        badge.dataset.tip = badge.ariaLabel = [label, ...live.map(([, d]) => d)].join("\\n");
        if (described === badge) dismiss();
      }}
      const n = Number(badge.dataset.count);
      const left = live.length ? live[0][0] - now : Infinity;
      badge.classList.toggle("is-muted", n === 0);
      badge.classList.toggle("is-urgent", n > 0 && left <= 86400e3);
      badge.classList.toggle("is-soon", n > 0 && left > 86400e3 && left <= 7 * 86400e3);
    }});
    document.querySelectorAll(".waiting .burst time").forEach(el => {{
      el.closest(".row").classList.toggle("waiting", now < Number(el.dataset.resetsAt));
    }});
    document.querySelectorAll(".ghost").forEach(el => {{
      const left = (Number(el.dataset.resetMs) - now) / Number(el.dataset.durationMs);
      const elapsed = Math.max(0, Math.min(100, 100 * (1 - left)));
      el.style.left = elapsed + "%";
      el.dataset.tip = el.ariaLabel = {json.dumps(L["live_tick"])} + " · " + elapsed.toFixed(1) + "%";
      if (described === el) tip.textContent = el.dataset.tip;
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
      el.textContent = fmtHms(Math.max(0, (now - Number(el.dataset.asOf)) / 1000));
      el.classList.toggle("is-stale", now - Number(el.dataset.fetchedAt) >= STALE_S * 1000);
    }});
    if (now >= nextPoll && idle()) {{
      // Scheduling the next poll now makes a failed poll wait a full interval too.
      nextPoll = now + POLL_MS;
      post("/poll");
    }}
  }}
  const shared = {json.dumps(bool(public_url))};
  const online = !shared && location.protocol !== "file:";
  if (shared) setTimeout(() => location.reload(), POLL_MS);
  const buttons = [...document.querySelectorAll("[data-refresh]")];
  const duetBtn = document.querySelector(".duet-btn");
  let pending = 0, updated = false;
  // Check for saved code separately from the five-minute usage poll.
  const ready = () => !pending && !document.querySelector(".duet-input");
  const idle = () => online && !document.hidden && ready();
  setInterval(async () => {{
    if (!idle()) return;
    const response = await fetch("/revision");
    if (response.ok && await response.text() !== "{REVISION}" && idle()) location.reload();
  }}, 2000);
  // A navigation would cancel outstanding requests and discard any unfinished Duet edit.
  function reloadWhenReady() {{
    if (!updated || !ready()) return;
    const failed = buttons.filter(b => b.parentElement.classList.contains("is-refresh-error"));
    history.replaceState({{...history.state, failed: failed.map(b => b.dataset.refresh)}}, "");
    location.reload();
  }}
  async function post(path, body) {{
    ++pending;
    const peers = buttons.filter(btn => btn.dataset.refresh === path);
    for (const btn of peers) {{
      btn.disabled = true;
      btn.classList.add("is-loading");
      btn.parentElement.classList.remove("is-refresh-error");
    }}
    const ok = await fetch(path, {{method: "POST", headers: {{"X-Refresh": "1"}}, body}})
      .then(response => response.ok, () => false);
    for (const btn of peers) {{
      btn.disabled = false;
      btn.classList.remove("is-loading");
    }}
    for (const btn of path === "/poll" ? buttons : peers) {{
      btn.parentElement.classList.toggle("is-refresh-error", !ok);
    }}
    --pending;
    updated ||= ok;
    reloadWhenReady();
    return ok;
  }}
  for (const btn of buttons) {{
    btn.disabled = !online;
    btn.parentElement.classList.toggle("is-refresh-error", !!history.state?.failed?.includes(btn.dataset.refresh));
    btn.onclick = () => post(btn.dataset.refresh);
  }}
  tick();
  window.addEventListener("resize", tick);
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", () => {{ if (!document.hidden) tick(); }});
  if (duetBtn) {{
    duetBtn.disabled = !online;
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
        reloadWhenReady();
      }}
      input.addEventListener("blur", close);
      input.addEventListener("keydown", async ev => {{
        if (ev.key === "Escape") {{ ev.preventDefault(); close(); duetBtn.focus(); return; }}
        if (ev.key !== "Enter" || busy) return;
        ev.preventDefault();
        busy = true;
        input.disabled = true;
        input.classList.remove("is-duet-error");
        const ok = await post("/duet", input.value);
        busy = false;
        if (ok) return close();
        input.disabled = false;
        void input.offsetWidth;
        input.classList.add("is-duet-error");
        input.focus();
      }});
    }});
  }}
}})();
</script></body></html>"""


def write_dashboard(cards=None, fetched=None):
    cards = all_cards() if cards is None else cards
    at = max([now(), *(c.as_of for c in cards)])
    displayed = list(map(dashboard_card, cards))
    history = record_history(data_dir(), displayed)
    previous = previous_week(data_dir(), displayed)
    deadlines = prior_deadlines(data_dir(), at)
    active = active_services()
    atomic_write(html_path(), html_page(cards, at=at, fetched=fetched, history=history,
                                        deadlines=deadlines, active=active, previous=previous))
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
    plans = {refresh_path(s): [s] for s in every} | {"/poll": every, "/duet": every}
    # Coalesce concurrent polls, but let row requests run during a poll.
    sweep = vars(snapshot).setdefault("sweep", threading.Lock())
    published = vars(snapshot).setdefault("published", {})
    # A login's CLI can rotate credentials. Serialize only readers using that same login.
    locks = vars(snapshot).setdefault("read_locks", {})
    for service in every:
        locks.setdefault(service, threading.Lock())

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
            if self.path == "/duet":
                try:
                    cls = self.headers.get_all("Content-Length") or []
                    assert len(cls) == 1 and re.fullmatch(r"[0-9]+", cls[0].strip())
                    n = int(cls[0].strip())
                    assert 0 < n <= 64
                    raw = self.rfile.read(n)
                    assert len(raw) == n
                    duet_pair = parse_duet_input(raw.decode("utf-8"))
                except (AssertionError, ValueError, OverflowError):
                    self.send_error(400)
                    return
            try:
                with sweep if plans[self.path] is every else contextlib.nullcontext():
                    # A save can replace the handler while this connection waits for its request.
                    snapshot.handler.update(self.path, duet_pair)
            except Exception:
                self.send_error(500)
                return
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        @staticmethod
        def update(path, duet_pair):
            if duet_pair is not None:
                set_duet(*duet_pair)
            services = plans[path]
            # Tabs that become visible together share the first tab's new snapshot.
            oldest = min((snapshot.fetched.get(s, NEVER) for s in services), default=NEVER)
            if path == "/poll" and diff_s(now(), oldest) < POLL_S:
                return
            cards, fetched, order = {}, {}, {}
            for s in services:
                with locks[s]:
                    # Replace the raw card so paired bars come from the same snapshot.
                    cards[s], fetched[s] = read[s](), now()
                    order[s] = time.monotonic_ns()
                    assert cards[s].service == s, f"the {s} reader returned {cards[s].service}"
            with snapshot.lock:
                # Another request may have already published a newer read while this poll was running.
                for s in services:
                    if published.get(s, -1) > order[s]:
                        del cards[s], fetched[s], order[s]
                snapshot.handler.publish(snapshot.cards | cards, snapshot.fetched | fetched)
                published.update(order)

        @staticmethod
        def publish(cards, fetched):
            redraw(cards, fetched)
            # Only a page that was written replaces the readings in memory.
            snapshot.cards, snapshot.fetched = cards, fetched

    return Handler
