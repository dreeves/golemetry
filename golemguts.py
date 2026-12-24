"""Guts of Golemetry -- what golemetry.py is a wrapper for

Terminology:
  service = one account at one provider. The provider's id for the account, or a fixed name (e.g. GitHub Copilot),
            identifies its card, its history and its routes.
  card    = one service's fetch result: its windows, error, and as-of time.
  window  = one usage limit with optional reset time and duration (e.g. Claude seven_day).
  burst   = short-term nested throttle cap (e.g. 5h inside 7d); excluded from waste-priority ranking.
  pool    = a Claude login's weekly quota, which all its models share.
  budget  = half of that pool: Fable's, or the other models'.
  as-of   = when the service's numbers were true: fetch/snapshot time for live sources, entry time for Duet.
  pace    = rate needed to use the remaining quota by reset, as a multiple of the normal rate over the full window.
  on pace = with as much of the quota used, in percent, as of the period is over (`ideal_pct`): where the ticks on a bar and
            the red line on a graph are.
  urgency = pace velocity dp/dt (required pace divided by days left, in ×/day); ranks rows highest-first.
"""
import contextlib
import dataclasses
import datetime as dt
import decimal
import functools
import getpass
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
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

# "Needs Python 3.11+ (for datetime.fromisoformat on ISO 8601 with Z)."
assert sys.version_info >= (3, 11), "Python 3.11+ requiritur (datetime.fromisoformat, ISO 8601 cum Z)."

DEFAULT_PORT = 8765
DASHBOARD_URL = f"http://127.0.0.1:{DEFAULT_PORT}/"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
# A CLI may have to refresh its login first, for which codex 0.177.3 allows itself 45 s. Stopped halfway through that, it
# can lose the login.
CODEX_TIMEOUT_S = CLI_TIMEOUT_S = 60
TOKEN_TIMEOUT_S = 3
CLAUDE_WINDOW_S = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
AGY_WINDOW_S = {"5h": 5 * 3600, "weekly": 7 * 86400}
STALE_S = 900
POLL_S = 5 * 60
# How many polls in a row have to fail until a row says so: an hour of them.
PATIENCE = 3600 // POLL_S
# Codex's reset times vary by up to three seconds from reading to reading (seen Dec 17-21). Two that are closer than this are one.
SAME_RESET_S = 60
SOURCE = os.path.abspath(__file__)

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
    "preview_alt": "A G-shaped clock with progress bars",
    "fable_limit": "Exceeding this eats into Fable's quota (this is wasteful if we prefer Fable to Opus)",
    "tokens": "Total Tokens",
    "account": "Account",
    "recent": "Last 7 days",
    "lifetime": "All time",
    # "How much quota has gone to waste so far, all accounts together. 100% is 
    # one whole bar that expired unused. A bar whose clock nobody starts goes to
    # waste too."
    "waste": ("Total usage wasted"),
    "weekly_total": "{total} of total weekly quota used",
    "bad_split": "Some kind of error about how Fable should be allocated half the weekly Claude quota.",
    # "No number yet. Click the — to enter used/limit."
    "duet_missing": "TBD",
    # "Bad Duet numbers (need used >= 0 and limit > 0): {used}, {limit}"
    "duet_bad_numbers": "Error in Duet numbers (need used >= 0, limit > 0): {used}, {limit}",
    # "Switch to this account" (a row's switch, when the row's tool, Claude Code
    # or Codex, is signed in to another account)
    "switch_to": "Switch to this account [switch_to]",
    # "This account is the one in use" (a row's switch, grayed out: on the 
    # account its tool is signed in to, and on the rows of services that have 
    # one account)
    "switch_on": "Switch to this account [switch_on]",
    # "This account is already the one in use."
    "switch_same": "Switch to this account [switch_same]",
    # "The login at {where} belongs to account {account}, which isn't in the settings, so it has no parking spot.
    # Nothing was moved."
    "switch_unknown": "ERROR switch_unknown: login/account = {where}/{account}",
    # "The login at {where} was renewed in the middle of the switch. It stays in use. Click again."
    "login_changed": "ERROR login_changed: {where}",
    # "{where}: no error was reported, but the change was not made."
    "login_unmoved": "ERROR login_unmoved: {where}",
    # "{folder} can't hold a login of the dashboard's. That takes a folder of its own, directly in the home folder, such
    # as .claude-work. (~/.claude and ~/.codex belong to Claude Code and Codex themselves.)"
    "bad_folder": "ERROR bad_folder: {folder}",
    # "{where} lists more than once: {names}" (`where` is a file, or the title of the settings)
    "listed_twice": "ERROR listed_twice: {where} / {names}",
    # "No Claude Code login found ({where}). Sign in:" (the sign-in command follows, here and wherever else a
    # message ends in "Sign in:" or "Sign in again:")
    "claude_no_login": "ERROR claude_no_login: {where}. Log in:",
    # "The Claude Code login at {where} belongs to organization {found}, not {expected}. Sign in again:"
    "claude_wrong_org": "ERROR claude_wrong_org: {where} / {found} / {expected}. Log in again:",
    # "The Claude Code login at {where} ran out on {date}. Sign in again:"
    "claude_ran_out": "ERROR claude_ran_out: {where} / {date}. Log in again:",
    # "Sign in again, in the browser" (a button beside the command for it, on a row whose login has run out)
    "sign_in": "Log in again:",
    # "The access token of the Claude Code login at {where} has expired and Claude Code did not refresh it. It
    # said: {said}. If the login itself no longer works, sign in again: {sign_in}"
    "claude_stale_login": "ERROR claude_stale_login: {where} / {said}. Log in again: {sign_in}",
    # "Can't find Claude Code (`claude`) on PATH or in its VS Code extension."
    "claude_missing": "ERROR claude_missing",
    # "Can't find `codex` on PATH."
    "codex_missing": "ERROR codex_missing",
    # "codex app-server didn't respond in {s} seconds."
    "codex_timeout": "ERROR codex_timeout: timeout after {s} secundas",
    # Codex could not return token counts, with the failing RPC and kind of error.
    "token_error": "Codex error: {error}",
    # "codex app-server quit without replying."
    "codex_eof": "ERROR codex_eof",
    # "codex app-server, run with CODEX_HOME={folder}, answered: {error}. The login is missing or has run out.
    # Sign in:"
    "codex_lapsed": "ERROR codex_lapsed: CODEX_HOME={folder}, Error: {error}. Log in:",
    # "codex app-server, run with CODEX_HOME={folder}, answered: {error}"
    "codex_refused": "ERROR codex_refused: CODEX_HOME={folder}, Error: {error}",
    # "Codex in {folder} reported usage for account {found}, not {expected}. If that's another account,
    # sign in again:"
    "codex_wrong_account": "ERROR codex_wrong_account: {folder} / {found} / {expected}. Log in again:",
    # "Can't find `agy`."
    "agy_missing": "ERROR agy_missing",
    # "Can't find `gh` on PATH."
    "gh_missing": "ERROR gh_missing",
    "settings": "Advanced settings",
    "prefer_fable": "Is Fable currently preferrable?",
    # "Folder", "Name", "Account id" (what each entry of an account holds, in the order they come in. The folder is
    # directly in the home folder. The name is optional.)
    "entries": {"config_dir": "config_dir", 
                "home": "home1452", 
                "short": "short1453", 
                "org": "org1454",
                "account": "account1455"},
    "add": "Add an account",
    "remove": "Remove account",
    # "Save" (the settings take effect, and this browser keeps them)
    "save": "Save",
    # "Takes no arguments. Just run: python3 golemetry.py"
    "no_cli_args": "No arguments! Usage: python3 golemetry.py",
}

@dataclasses.dataclass(frozen=True)
class ClaudeLogin:
    """One Claude Code login the dashboard reads."""
    config_dir: str  # The CLAUDE_CONFIG_DIR it was made with, relative to HOME.
    org: str  # UUID of the organization whose quota its bars show. Claude Code stores it beside the token.
    short: str | None = None  # What its bars call the account. Default: the organization's name.


# Each Claude Code login in the settings, by service. All are the dashboard's own, apart from the login in
# Claude Code's default folder, ~/.claude, which `/` → Switch account and a row's switch replace.
CLAUDE_LOGINS: dict[str, ClaudeLogin]


@dataclasses.dataclass(frozen=True)
class CodexLogin:
    """One Codex login the dashboard reads."""
    home: str  # The CODEX_HOME it was made with, relative to HOME.
    account: str  # Id of the ChatGPT account whose quota its bar shows, as the rate-limits reply's accountId.
    short: str | None = None  # Its bar's whole label. Default: "<workspace> Codex", or `home` if the workspace has no name.


# Each Codex login in the settings, by service. All are the dashboard's own, apart from the login in Codex's
# default folder, ~/.codex, which a row's switch or signing in from the Codex CLI, its VS Code extension or
# the ChatGPT app replaces.
CODEX_LOGINS: dict[str, CodexLogin]

# Label and color of each bar of the providers that have one account here, by service and window.
SINGLE_BARS = {
    ("Antigravity", "Gemini Models weekly"): ("Gemini", "--c-green"),
    ("Antigravity", "Claude and GPT models weekly"): ("Antigravity Opus/GPT", "--c-purple"),
    ("Claude Duet", "credit"): ("Claude Duet", "--c-yellow"),
    ("GitHub Copilot", "premium_interactions"): ("Copilot", "--c-teal"),
}
SINGLE_SERVICES = {service for service, _ in SINGLE_BARS}

@dataclasses.dataclass
class Window:
    name: str
    used_pct: float | None  # None = the service didn't say; drawn grayed out
    resets_at: dt.datetime | None
    duration_s: float | None = None
    burst: bool = False
    edit_value: str = ""
    lost_pct: float = 0.0  # Fable budget taken by other models ("unusable" in README.md), separate from actual Fable usage
    fable_limit: bool = False  # Whether the other half of its pool is Fable's, which usage past 100% eats into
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
    """Account-wide free resets and paid usage. Neither is a recurring quota window."""
    resets: int | None = None  # Unknown if the provider omitted the summary.
    expiries: tuple[dt.datetime, ...] = ()  # Earliest first. Codex can return fewer dates than resets.
    extra: str = ""  # Amount spent, with its unit.
    cap: str = ""  # Cap and fraction spent when known.


@dataclasses.dataclass
class Card:
    service: str
    windows: list[Window]
    as_of: dt.datetime
    error: str | None = None
    benefits: Benefits = Benefits()
    tokens: TokenUsage = TokenUsage()
    allowed: bool | None = None  # Codex's permission for ordinary included usage, independent of rounding.
    account_name: str | None = None  # What the provider calls the account. Asked for only when it has no short name.
    sign_in: str | None = None  # The command that mends `error`, when a new login would.
    patience: int = 0  # How many more failures in a row its row keeps to itself, as the next poll may mend them.
    places: int = 0  # Decimal places supported even at a whole percentage, if PCT_PLACES doesn't list the service.


def renewed(card):
    """A reading from before a reload, made over with today's classes. Theirs may lack today's fields or have others."""
    def today(cls, old):
        return cls(**{name: value for name, value in vars(old).items() if name in cls.__dataclass_fields__})
    return dataclasses.replace(today(Card, card), windows=[today(Window, w) for w in card.windows],
                               benefits=today(Benefits, card.benefits), tokens=today(TokenUsage, card.tokens))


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


def each_once(names, where):
    """Fails if a name occurs twice in `names`, which come from `where`: a file or the settings."""
    assert len(set(names)) == len(names), L["listed_twice"].format(
        where=where, names=", ".join(sorted({n for n in names if names.count(n) > 1})))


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
    return t.astimezone().strftime("%a %b %-d, %-I:%M %p %Z")


def js(text):
    """`text` as a string literal for the page's script. "</script>" inside it would end the script."""
    return json.dumps(text).replace("</", "<\\/")


def used_2dp(p):
    """Round usage to hundredths without showing 100% while quota remains."""
    r = round(p, 2) + 0.0
    return min(r, 99.99) if p < 100.0 else r


# A Claude login's bars, by whether its weekly pool is split in two. `{}` stands for the account's name.
CLAUDE_BARS = {
    False: {"seven_day": ("{}", "--c-pink")},
    True: {"Fable weekly": ("{} Fable", "--c-orange"), "seven_day": ("{} non-Fable", "--c-pink")},
}


def claude_bars(name, split):
    return {window: (label.format(name), color) for window, (label, color) in CLAUDE_BARS[split].items()}


def configure_accounts(*, claude, codex, prefer_fable, other):
    """Service keys identify history and refresh routes. A short name changes only the label.
    `prefer_fable`: whether Fable beats the other Claude models, so that its half of each week should be
    saved for it. Then each Claude login gets a bar for Fable and one for the rest, otherwise just one.
    `other`: which of the services that have one account here to show."""
    global CLAUDE_LOGINS, CODEX_LOGINS, PREFER_FABLE, OTHER, BAR_META, PCT_PLACES, USAGE_URL
    assert type(prefer_fable) is bool, f"prefer_fable: {prefer_fable!r}"
    assert set(other) <= SINGLE_SERVICES, f"other: {other}"
    for account in (*claude.values(), *codex.values()):
        for name, value in account.items():
            assert isinstance(value, str) and value and value == value.strip(), f"{name}: {value!r}"
    CLAUDE_LOGINS = {k: ClaudeLogin(**v) for k, v in claude.items()}
    CODEX_LOGINS = {k: CodexLogin(**v) for k, v in codex.items()}
    folders = [c.config_dir for c in CLAUDE_LOGINS.values()] + [c.home for c in CODEX_LOGINS.values()]
    for folder in folders:
        assert Path(folder).name == folder and folder not in (".", "..", ".claude", ".codex"), L["bad_folder"].format(folder=folder)
    for names in ([*SINGLE_SERVICES, *claude, *codex], [*other], folders):
        each_once(names, L["settings"])
    PREFER_FABLE = prefer_fable
    OTHER = other
    # Label and color of every configured bar, by service and window.
    BAR_META = SINGLE_BARS.copy()
    for k, login in CLAUDE_LOGINS.items():
        for window, meta in claude_bars(login.short or login.config_dir, prefer_fable).items():
            BAR_META[k, window] = meta
    for k, login in CODEX_LOGINS.items():
        BAR_META[k, "168h"] = (login.short or login.home, "--c-blue")
    # Decimal places supported even at a whole percentage. Codex reports whole points,
    # Claude and Copilot report tenths, and the other two sources give ratios.
    PCT_PLACES = {**dict.fromkeys(claude, 1), "GitHub Copilot": 1, "Antigravity": 2, "Claude Duet": 2}
    USAGE_URL = {
        **dict.fromkeys((*claude, "Claude Duet"), "https://claude.ai/settings/usage"),
        **dict.fromkeys(codex, "https://chatgpt.com/codex/settings/usage"),
        "GitHub Copilot": "https://github.com/settings/billing",
    }


def format_pct(p, service, places=0):
    """Keep any finer reading the provider actually supplied, up to hundredths."""
    value = used_2dp(p)
    places = next(n for n in range(PCT_PLACES.get(service, places), 3) if round(value, n) == value)
    return f"{value:.{places}f}%"


def read_json(path):
    """An object can have a key twice in JSON. By itself, `json` keeps the last one and says nothing."""
    def once(pairs):
        each_once([key for key, _ in pairs], path)
        return dict(pairs)
    with open(path, encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=once)


def revision():
    """Changes when this file is saved, which takes effect without a restart."""
    return Path(SOURCE).stat().st_mtime_ns


REVISION = revision()

# The settings in force, as the JSON text that a browser sent. Only browsers keep them for the next start, in localStorage.
# A server that has just started has none. The page that it opens hands it those that its browser keeps.
SETTINGS = ""
configure_accounts(claude={}, codex={}, prefer_fable=False, other=[])


def edition():
    """What a page was drawn from: this file and the settings. An open page that was drawn from others reloads.
    It has the settings as a hash, because it is in the page's script, where their text would need escaping."""
    return f"{REVISION}{hash(SETTINGS)}"


def apply_settings(text):
    """An account's service key is its provider's id for it. So it has one history, whichever browser it was entered in."""
    global SETTINGS
    settings = json.loads(text)
    for provider, key in ("claude", "org"), ("codex", "account"):
        ids = [account[key] for account in settings[provider]]
        each_once(ids, L["settings"])
        settings[provider] = dict(zip(ids, settings[provider]))
    configure_accounts(**settings)
    SETTINGS = text


def atomic_write(path, content, mode=0o666):
    """`mode` is the file's permissions before the umask: 0o600 keeps a login private from the start."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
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
    assert r.returncode == 0, f"{cmd[0]}: {r.returncode} {(r.stderr.strip() or r.stdout.strip())[:300]}"
    return json.loads(r.stdout)


def make_card(service, read):
    """Whatever `read` raises becomes the card's error banner, so one failing service leaves the others up."""
    try:
        windows, as_of, *metadata = read()
        return Card(service, windows, as_of, **dict(*metadata))
    except Exception as e:
        return Card(service, [], now(), error=f"{type(e).__name__}: {e}",
                    sign_in=str(e.sign_in) if isinstance(e, LoginError) else None)


def token_str(tok, msg):
    assert isinstance(tok, str) and tok, msg
    return tok


# ------------------------------------------------------------------ logins

SIGN_IN_TIMEOUT_S = 600


@dataclasses.dataclass(frozen=True)
class SignIn:
    """A tool's own browser sign-in, which leaves a login in the folder that the tool is pointed at."""
    variable: str  # The environment variable that names the folder.
    folder: str
    command: tuple[str, ...]

    def __str__(self):
        """As typed in a terminal."""
        return f"{self.variable}={shlex.quote(self.folder)} {shlex.join(self.command)}"

    def run(self):
        """Returns once the human has signed in. What the tool says goes to the server's terminal. If no browser comes up,
        the address that Codex prints does as well. Claude Code's ends in a code that only a terminal can take."""
        code = subprocess.run(self.command, env={**os.environ, self.variable: self.folder}, cwd=self.folder,
                              stdin=subprocess.DEVNULL, timeout=SIGN_IN_TIMEOUT_S).returncode
        assert code == 0, f"{self}: {code}"


class LoginError(Exception):
    """A login that takes a browser sign-in to mend."""

    def __init__(self, words, sign_in):
        super().__init__(f"{words} {sign_in}")
        self.sign_in = sign_in


def login_folder(name):
    """A folder that holds one login, made if need be: Codex won't start in one that doesn't exist, and for Claude Code
    on macOS, whose logins are in the Keychain, nothing else may have made it."""
    folder = home(name)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    return folder


class JsonFile:
    """A JSON file that its owner alone can read."""

    def __init__(self, path):
        self.path = path

    def __str__(self):
        return self.path

    def read(self):
        return read_json(self.path) if os.path.exists(self.path) else None

    encoded = staticmethod(json.dumps)

    def write(self, content):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        atomic_write(self.path, self.encoded(content), mode=0o600)

    def delete(self):
        os.remove(self.path)


class KeychainItem:
    """A macOS Keychain item that holds JSON, handled with `security` as Claude Code handles its own."""

    def __init__(self, name):
        self.name = name

    def __str__(self):
        return f"Keychain: {self.name}"

    def read(self):
        r = subprocess.run(["security", "find-generic-password", "-s", self.name, "-w"],
                           capture_output=True, text=True, timeout=15)
        # 44: the Keychain has no such item.
        assert r.returncode in (0, 44), f"security find-generic-password: {r.returncode} {r.stderr.strip()[:200]}"
        return json.loads(r.stdout) if r.returncode == 0 else None

    def encoded(self, content):
        """The command that stores `content`. `security -i` takes it on stdin, which keeps the login out of the process list."""
        command = (f'add-generic-password -U -a "{getpass.getuser()}" -s "{self.name}" '
                   f'-X "{json.dumps(content).encode().hex()}"\n')
        # It cuts a longer command and stores the cut hex, which ruins the item (seen Dec 21).
        assert len(command) <= 4096, f"security -i: {self}: {len(command)} > 4096"
        return command

    def write(self, content):
        r = subprocess.run(["security", "-i"], input=self.encoded(content), capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"security add-generic-password: {r.returncode} {r.stderr.strip()[:200]}"

    def delete(self):
        r = subprocess.run(["security", "delete-generic-password", "-s", self.name],
                           capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"security delete-generic-password: {r.returncode} {r.stderr.strip()[:200]}"


class Slot:
    """Where a tool keeps the login of one folder. `ClaudeSlot` and `CodexSlot` are the two kinds."""

    def __str__(self):
        return str(self.store)

    def put(self, login):
        """Store `login`, and make sure of it before any other copy goes."""
        assert login is not None, f"{self}: {login}"
        self.store.write(self.around(login))
        assert self.read() == login, L["login_unmoved"].format(where=self)

    def clear(self):
        self.store.delete()
        assert self.store.read() is None, L["login_unmoved"].format(where=self)


# ------------------------------------------------------------------ Claude plan (unofficial)

class ClaudeSlot(Slot):
    """Claude Code keeps the login of a config folder elsewhere than on macOS in .credentials.json inside it, on
    macOS in a Keychain item. That item's name ends in the first 8 hex digits of the SHA-256 of the folder's
    exact path, except for the default folder, ~/.claude (as Claude Code 2.1.348 named them on Dec 16, 2026)."""

    def __init__(self, folder):
        suffix = "" if folder == home(".claude") else "-" + hashlib.sha256(folder.encode()).hexdigest()[:8]
        self.store = (KeychainItem(f"Claude Code-credentials{suffix}") if platform.system() == "Darwin"
                      else JsonFile(os.path.join(folder, ".credentials.json")))

    def read(self):
        return (self.store.read() or {}).get("claudeAiOauth")

    def around(self, login):
        """What to store. Whatever else is there, such as an MCP server's tokens, stays."""
        return {**(self.store.read() or {}), "claudeAiOauth": login}

    @staticmethod
    def account(login):
        return (login or {}).get("organizationUuid")


def claude_sign_in(login):
    """Claude Code's own browser sign-in for `login`. Its page then offers that organization alone."""
    only = json.dumps({"forceLoginMethod": "claudeai", "forceLoginOrgUUID": login.org})
    return SignIn("CLAUDE_CONFIG_DIR", home(login.config_dir),
                  (find_claude() or "claude", "--settings", only, "auth", "login", "--claudeai"))


def read_claude_login(login):
    """One stored Claude Code login and where it is."""
    slot = ClaudeSlot(home(login.config_dir))
    oauth = slot.read()
    if oauth is None:
        raise LoginError(L["claude_no_login"].format(where=slot), claude_sign_in(login))
    # Switching accounts in Claude Code replaces the login a folder holds, and each token reports its own organization.
    found = oauth["organizationUuid"]
    if found != login.org:
        raise LoginError(L["claude_wrong_org"].format(where=slot, found=found, expected=login.org), claude_sign_in(login))
    return slot, oauth


def find_claude():
    """Claude Code's own program: on PATH, or in its VS Code extension, which has one folder per version."""
    folders = glob.glob(home(".vscode", "extensions", "anthropic.claude-code-*", "resources", "native-binary"))
    versions = [(tuple(map(int, match)), folder) for folder in folders
                for match in re.findall(r"/anthropic\.claude-code-(\d+)\.(\d+)\.(\d+)", folder)]
    extensions = [folder for _, folder in sorted(versions, reverse=True)]
    return shutil.which("claude", path=os.pathsep.join([os.environ["PATH"], *extensions]))


def claude_exe():
    exe = find_claude()
    assert exe, L["claude_missing"]
    return exe


def claude_token(login):
    """The access token of one of the dashboard's Claude Code logins, checked to be unexpired and to
    belong to the organization its bars are labeled for."""
    folder = login_folder(login.config_dir)
    slot, oauth = read_claude_login(login)
    said = ""
    # An access token lasts 8 hours and no session uses these logins. Asked for usage, which takes no
    # model call, Claude Code refreshes an expired token itself.
    if diff_s(epoch(oauth["expiresAt"] / 1000), now()) <= POLL_S:
        # The login itself, which no refresh extends, lasts about four weeks.
        end = epoch(oauth["refreshTokenExpiresAt"] / 1000)
        if end <= now():
            raise LoginError(L["claude_ran_out"].format(where=slot, date=local(end)), claude_sign_in(login))
        r = subprocess.run([claude_exe(), "-p", "/usage"], env={**os.environ, "CLAUDE_CONFIG_DIR": folder}, cwd=folder,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
        said = (r.stderr.strip() or r.stdout.strip())[:300]
        slot, oauth = read_claude_login(login)
    assert epoch(oauth["expiresAt"] / 1000) > now(), L["claude_stale_login"].format(
        where=slot, sign_in=claude_sign_in(login), said=said)
    return token_str(oauth["accessToken"], f"{slot}: accessToken")


def check_extra_usage(eu):
    check_optional_dict(eu, "extra_usage")
    if eu is None:
        return
    assert type(eu["is_enabled"]) is bool, f"is_enabled: {eu['is_enabled']!r}"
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
        bd_start = opt_iso(bd["window_started_at"])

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
            if k == "seven_day" and resets is not None and bd is not None:
                assert bd_start is not None, f"window_started_at: {bd_start}, resets_at: {resets}"
                dur = diff_s(resets, bd_start)
                assert dur > 0, f"seven_day duration must be positive: {dur!r}"
            else:
                dur = 7 * 86400 if k.startswith("seven_day_") else CLAUDE_WINDOW_S.get(k)
            windows.append(Window(k, precise(v, "utilization"), resets, duration_s=dur, burst=(k == "five_hour")))

    # `limits` repeats the top-level windows unscoped (`scope: null`); model-scoped entries (e.g. Fable weekly) are new.
    limits = [] if d["limits"] is None else d["limits"]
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
                assert sh is not None and sh["allowance_percent_of_weekly"] == 50, L["bad_split"]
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
    cap = ""
    if eu.get("monthly_limit") is not None:
        limit = f"${amount(eu['monthly_limit'])}" if currency == "USD" else amount(eu["monthly_limit"])
        cap += f" / {limit}"
    if fraction:
        cap += f" · {fraction}"
    return Benefits(extra=spent, cap=cap)


def claude_card(service):
    def read():
        login = CLAUDE_LOGINS[service]
        token = claude_token(login)
        name = None
        if login.short is None:
            profile = read_json(home(login.config_dir, ".claude.json"))["oauthAccount"]
            assert profile["organizationUuid"] == login.org, f"organizationUuid: {profile['organizationUuid']!r}"
            name = profile["organizationName"]
        data = fetch_json(CLAUDE_USAGE_URL, {
            "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json", "User-Agent": "usage-dashboard"})
        windows, as_of = parse_claude(data)
        assert any(w.name == "seven_day" for w in windows), f"seven_day: {sorted(data)}"
        return windows, as_of, {"benefits": claude_benefits(data["extra_usage"]), "account_name": name}
    return make_card(service, read)


def whole_pool(card):
    """The card with one bar for a Claude login's weekly pool, whichever models use it."""
    return dataclasses.replace(card, windows=[w for w in card.windows if w.name != "Fable weekly"])


def split_pool(card):
    """The card with that pool, if it has a Fable limit, split into two bars of half the pool each: Fable's,
    and one for the other models. Keep cached readings intact across redraws."""
    if fable_window(card) is None:
        return card
    windows = {w.name: dataclasses.replace(w) for w in card.windows}
    other, fable = windows["seven_day"], windows["Fable weekly"]
    if fable.resets_at == other.resets_at:
        fable.duration_s = other.duration_s
    total = other.used_pct
    # Each budget is half the pool. A weekly point is two points on either bar.
    shared_left = 2 * max(0.0, 100 - total)
    # The provider rounds the two percentages independently.
    other.used_pct = max(0.0, 2 * total - fable.used_pct)
    other.fable_limit = True
    fable.lost_pct = max(0.0, 100 - fable.used_pct - shared_left)
    lines = [L["weekly_total"].format(total=format_pct(total, card.service))]
    for w in (other, fable):
        label, _ = bar_meta(card, w.name)
        share, used = (format_pct(p, card.service) for p in (w.used_pct / 2, w.used_pct))
        lines.append(f"{label} · {share} ÷ 50% → {used}")
    other.budget_hint = fable.budget_hint = "\n".join(lines)
    return dataclasses.replace(card, windows=list(windows.values()))


# Both views of a card, by whether Fable is preferred. History records both, so changing the preference
# leaves no gap in any graph.
VIEWS = {False: whole_pool, True: split_pool}


def dashboard_card(card):
    return VIEWS[PREFER_FABLE](card)


# ------------------------------------------------------------------ Codex (official app-server)

def rolling(windows, at):
    """`windows`, read at `at`, of a service that starts each clock with the window's first use. Until then
    Codex and Antigravity can report a reset that stays a full window away from every reading (Gemini did for
    two days from Dec 20, 2026). That is no reset time yet."""
    def unstarted(w):
        return w.used_pct == 0 and None not in (w.resets_at, w.duration_s) and diff_s(w.resets_at, at) > w.duration_s - 60
    return [dataclasses.replace(w, resets_at=None) if unstarted(w) else w for w in windows], at


class CodexSlot(Slot):
    """Codex keeps the login of a CODEX_HOME in its auth.json, which holds nothing else."""

    def __init__(self, folder):
        self.store = JsonFile(os.path.join(folder, "auth.json"))

    def read(self):
        return self.store.read()

    def around(self, login):
        return login

    @staticmethod
    def account(login):
        return ((login or {}).get("tokens") or {}).get("account_id")


def codex_sign_in(login):
    """Codex's own browser sign-in for `login`. Its page then offers that account alone."""
    return SignIn("CODEX_HOME", home(login.home),
                  ("codex", "login", "-c", f'forced_chatgpt_workspace_id="{login.account}"'))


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
    folder = login_folder(login.home)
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
    allowance = CODEX_TIMEOUT_S  # Seconds the app-server gets, counted from when `deadline` was set.
    deadline = time.monotonic() + allowance

    def send(msg):
        try:
            p.stdin.write(json.dumps(msg) + "\n")
            p.stdin.flush()
        except BrokenPipeError:
            raise AssertionError(gone()) from None

    def reply(rid):
        while True:  # skip notifications and server requests until the reply with our id
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise queue.Empty
                raw = lines.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(L["codex_timeout"].format(s=f"{allowance:.3g}")) from None
            assert raw is not None, gone()
            msg = json.loads(raw)
            if msg.get("id") == rid and type(msg.get("id")) is int and "method" not in msg:
                error = msg.get("error")
                # As codex 0.177.3 words it: -32600 when the folder holds no ChatGPT login, and a 401 passed on from
                # ChatGPT when the login it holds has run out.
                if error is not None and (error["code"] == -32600 or "401 Unauthorized" in error["message"]):
                    raise LoginError(L["codex_lapsed"].format(folder=folder, error=error), codex_sign_in(login))
                assert error is None, L["codex_refused"].format(folder=folder, error=error)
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
        if found != login.account:
            raise LoginError(L["codex_wrong_account"].format(folder=folder, found=found, expected=login.account),
                             codex_sign_in(login))
        if login.short is None:
            send({"id": 3, "method": "account/read", "params": {"refreshToken": False}})
            r = dict(r, workspaceName=reply(3)["account"].get("workspaceName"))
        # Read only this verified account's tokens. A failed second call leaves the quota usable.
        allowance = min(deadline - time.monotonic(), TOKEN_TIMEOUT_S)
        deadline = time.monotonic() + allowance
        try:
            send({"id": 2, "method": "account/usage/read"})
            return r, codex_tokens(reply(2))
        except Exception as exc:
            return r, TokenUsage(error=L["token_error"].format(error=f"{type(exc).__name__}: {exc}"))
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
    # The app-server puts the "codex" limit here, or else the first limit the account has.
    assert s["limitId"] == "codex", f"limitId: {s['limitId']!r}"
    by_id = r["rateLimitsByLimitId"]
    assert isinstance(by_id, dict), f"rateLimitsByLimitId: {by_id!r}"
    # Any other limit has no bar here, and would run out unseen.
    assert by_id.keys() == {"codex"}, f"rateLimitsByLimitId: {sorted(by_id)!r}"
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
    return rolling(windows, now())


def codex_benefits(r):
    count, expiries = None, ()
    summary = r["rateLimitResetCredits"]
    if summary is not None:
        count = summary["availableCount"]
        assert type(count) is int and count >= 0, f"availableCount: {count!r}"
        credits = summary.get("credits")
        if credits is not None:
            assert isinstance(credits, list), f"credits: {credits!r}"
            expiries = tuple(sorted(epoch(c["expiresAt"]) for c in credits
                                    if c["resetType"] == "codexRateLimits" and c["status"] == "available"
                                    and c["expiresAt"] is not None))
            assert len(expiries) <= count, f"availableCount: {count}, credits: {credits!r}"
    limits = r["rateLimits"]
    individual = limits.get("individualLimit")
    extra = cap = ""
    if individual is not None:
        unit = individual.get("unit", "credit")
        assert unit in ("usd", "credit"), f"unknown individualLimit unit: {unit!r}"
        used, raw_limit = individual["used"], individual["limit"]
        assert isinstance(used, (str, int, float)) and not isinstance(used, bool), f"used: {used!r}"
        assert isinstance(raw_limit, (str, int, float)) and not isinstance(raw_limit, bool), f"limit: {raw_limit!r}"
        used_num = decimal.Decimal(str(used))
        assert used_num.is_finite() and used_num >= 0, f"used: {used!r}"
        limit = "∞" if raw_limit == "unlimited" else raw_limit
        if unit == "usd":
            extra = "" if used_num == 0 else f"${used}"
            cap = f' / {"∞" if limit == "∞" else f"${limit}"}'
        else:
            extra = "" if used_num == 0 and limit == "∞" else f'{L["credits"]} {used}'
            cap = f" / {limit}"
    return Benefits(count, expiries, extra, cap)


def codex_card(service):
    def read():
        r, tokens = codex_rate_limits(CODEX_LOGINS[service])
        allowed = r.get("ordinaryUsageAllowed")
        assert allowed is None or type(allowed) is bool, f"ordinaryUsageAllowed: {allowed!r}"
        # The row is grayed out by `allowed` alone, so a reason usage is blocked must come with the block.
        for sign in ("rateLimitReachedType", "spendControlReached"):
            reached = r["rateLimits"][sign]
            assert reached in (None, False) or allowed is False, f"{sign} {reached!r} with ordinaryUsageAllowed {allowed!r}"
        workspace = r.get("workspaceName")
        name = f"{workspace} Codex" if workspace else None
        return *parse_codex(r), {"benefits": codex_benefits(r), "tokens": tokens, "allowed": allowed, "account_name": name}
    return make_card(service, read)


# ------------------------------------------------------------------ Antigravity (official agy CLI)

def agy_usage():
    search_path = os.pathsep.join([os.environ["PATH"], home(".gemini", "bin")])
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
                                  duration_s=AGY_WINDOW_S[win_kind], burst=(win_kind == "5h"), group=g["name"]))
    assert windows, f"groups: {d!r}"
    return rolling(windows, now())


def antigravity_card():
    return make_card("Antigravity", lambda: parse_antigravity(agy_usage()))


# ------------------------------------------------------------------ GitHub Copilot (unofficial via gh)

def copilot_usage():
    exe = shutil.which("gh")
    assert exe, L["gh_missing"]
    return run_cli_json([exe, "api", "copilot_internal/user"])


def month_duration_s(reset_at):
    r = reset_at.astimezone(dt.timezone.utc)
    if r.day != 1:
        return None
    return (r - (r - dt.timedelta(days=1)).replace(day=1)).total_seconds()


def parse_copilot(d):
    reset_at = iso(d["quota_reset_date_utc"])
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
        timestamps.append(iso(s["timestamp_utc"]))
    assert windows, f"quota_snapshots: {d['quota_snapshots']!r}"
    return windows, max(timestamps)


def copilot_benefits(d):
    used = d["quota_snapshots"]["premium_interactions"]["overage_count"]
    if num(used) == 0:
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


# ------------------------------------------------------------------ switching the tools between accounts

# A parked login is one that neither Claude Code nor Codex is using. The dashboard keeps it in a folder of
# its own, the account's dashboard folder plus this suffix, until its account is switched back to.
# A refresh replaces a login's refresh token, so a login must exist in exactly one place.
PARKED = "-parked"


@dataclasses.dataclass(frozen=True)
class Tool:
    """Claude Code or Codex, as a switch sees it."""
    own: Slot  # Where it keeps the login it uses.
    accounts: dict[str, str]  # The id of each account in the settings, by service.
    spots: dict[str, Slot]  # Where each account's login is parked, by account id.
    check: Callable[[str], object]  # Makes sure that a service's parked login works, refreshing it if due.


def tools():
    claude = {s: dataclasses.replace(l, config_dir=l.config_dir + PARKED) for s, l in CLAUDE_LOGINS.items()}
    codex = {s: dataclasses.replace(l, home=l.home + PARKED) for s, l in CODEX_LOGINS.items()}
    return (Tool(ClaudeSlot(home(".claude")), {s: l.org for s, l in claude.items()},
                 {l.org: ClaudeSlot(home(l.config_dir)) for l in claude.values()}, lambda s: claude_token(claude[s])),
            Tool(CodexSlot(home(".codex")), {s: l.account for s, l in codex.items()},
                 {l.account: CodexSlot(home(l.home)) for l in codex.values()}, lambda s: codex_rate_limits(codex[s])))


def active_services():
    """The services whose accounts Claude Code and Codex are signed in to."""
    active = set()
    for tool in tools():
        owner = tool.own.account(tool.own.read())
        active.update(service for service, account in tool.accounts.items() if account == owner)
    return active


def switch_path(service):
    return "/switch/" + urllib.parse.quote(service, safe="")


def switch_login(service, moving):
    """Put `service`'s account in its tool's own slot and park the login that was there. When the account has no parked
    login that works, as before its first switch, its tool's browser sign-in makes one first. `moving` is a lock:
    two switches at once could lose a login or leave it in two places."""
    tool = next(t for t in tools() if service in t.accounts)
    account = tool.accounts[service]
    there = tool.spots[account]

    def in_use():
        """The login that the tool uses, None when it is signed out, and its account."""
        login = tool.own.read()
        owner = tool.own.account(login)
        assert owner != account, L["switch_same"]
        assert login is None or owner in tool.spots, L["switch_unknown"].format(where=tool.own, account=owner)
        return login, owner

    def attempt():
        with moving:
            in_use()  # Refuse first: refreshing a stray copy of a login that is in use could end both.
            tool.check(service)
            new = there.read()
            tool.own.store.encoded(tool.own.around(new))  # Refuses what is too long to store before anything moves.
            login, owner = in_use()  # Again: a running session may have refreshed its login meanwhile.
            if login is not None:
                tool.spots[owner].put(login)
            assert tool.own.read() == login, L["login_changed"].format(where=tool.own)
            tool.own.put(new)
            there.clear()

    try:
        attempt()
    except LoginError as e:
        # Not under the lock: it takes the human a minute, or never ends.
        e.sign_in.run()
        attempt()


def sign_in_path(service):
    return "/sign-in/" + urllib.parse.quote(service, safe="")


def switch_html(card, active):
    """A row's switch: live on the rows of the accounts that its tool could change to, grayed out on the rest."""
    e = html.escape
    # Two opposed arrows. Drawn, not typed, so the pill is as tall as its neighbors whatever fonts are installed.
    icon = ('<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.2" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8h15"/>'
            '<polyline points="15 4 19 8 15 12"/><path d="M20 16H5"/><polyline points="9 12 5 16 9 20"/></svg>')
    if card.service in {*CLAUDE_LOGINS, *CODEX_LOGINS}.difference(active):
        tip = e(L["switch_to"])
        return (f'<button type="button" class="benefits-badge switch" data-switch="{e(switch_path(card.service))}" '
                f'data-tip="{tip}" aria-label="{tip}">{icon}</button>')
    tip = e(L["switch_on"])
    return f'<span class="benefits-badge switch is-muted" data-tip="{tip}" tabindex="0" aria-label="{tip}">{icon}</span>'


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
    assert w.duration_s > 0, f"duration_s must be positive: {w.duration_s!r}"
    assert all(expiry > at for expiry in expiries), "expiries must be in the future"
    left = 100.0 - (w.used_pct + w.lost_pct)
    if left <= 0:
        return None
    seconds_left = diff_s(w.resets_at, at)
    if seconds_left <= 0:
        return math.inf
    # A free Codex reset can replace the scheduled date. Finish the current allowance
    # by the first expiry, then one more per subsequent expiry inside the current window.
    deadlines = [(left, seconds_left)]
    deadlines.extend((left + 100 * i, diff_s(expiry, at))
                     for i, expiry in enumerate(expiries) if expiry < w.resets_at)
    return max(amount * w.duration_s * 86400 / (100 * seconds ** 2) for amount, seconds in deadlines)


def live_benefits(card, at):
    """A redraw can reuse an older snapshot after one of its free resets has expired."""
    b = card.benefits
    live = tuple(t for t in b.expiries if t > at)
    expired = len(b.expiries) - len(live)
    return dataclasses.replace(b, resets=b.resets - expired, expiries=live) if expired else b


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
                 else L["resets"].format(count=count_str))
    expiries = [int(t.timestamp() * 1000) for t in b.expiries]
    reset_attrs = "" if b.resets is None else f' data-count="{b.resets}" data-expiries="{expiries}"'
    reset_pill = pill("reset-credit" if b.resets else "reset-credit is-muted", f"↺ {count_str}",
                      reset_tip, href=url if card.service in CLAUDE_LOGINS else None, attrs=reset_attrs)

    extra_text = b.extra or "$0"
    extra_tip = L["extra"].format(amount=extra_text + b.cap)
    extra_cls = "extra-usage" if b.extra else "extra-usage is-muted"
    extra_pill = pill(extra_cls, extra_text, extra_tip, href=url)
    return reset_pill + extra_pill


def burst_for(card, w):
    """The short limit shared by this login's rows in the same model group."""
    return next((b for b in card.windows if b.burst and b.group == w.group), None)


def wait_end(card, b):
    """The Unix time until which a row waits for its short limit `b`. −∞ if it doesn't, ∞ if only a new reading can tell."""
    timed = b is not None and exhausted(b) and b.resets_at is not None and card.as_of < b.resets_at
    untimed = {True: -math.inf, None: -math.inf, False: math.inf}[card.allowed]
    # Codex can still explicitly allow use when its rounded short percentage reaches 100.
    return b.resets_at.timestamp() if timed and not card.allowed else untimed


def waiting(card, b, at):
    return at.timestamp() < wait_end(card, b)


def burst_html(card, w, at):
    """The ring that shows a row's short limit. It's fainter if there is none, or none with a percentage."""
    b = burst_for(card, w) or Window("5h", None, None, 5 * 3600, burst=True)
    unknown = b.used_pct is None
    pct = "—" if unknown else format_pct(b.used_pct, card.service, card.places)
    tip = f"{b.duration_s / 3600:g} h · {pct}"
    countdown = date = ""
    if b.resets_at is not None:
        date = f' data-date="{int(b.resets_at.timestamp() * 1000)}"'
        if not exhausted(b) or waiting(card, b, at):
            countdown = f'<time data-resets-at="{int(b.resets_at.timestamp() * 1000)}"></time>'
    return (f'<span class="burst{" is-muted" * unknown}" data-tip="{html.escape(tip)}"{date} style="--used:{clamp(b.used_pct or 0)}%">'
            f'<i aria-hidden="true"></i>{countdown}</span>')


def priority_rows(cards, at):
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
    return card.service, w.name, w.fable_limit


def visible_windows(card):
    """A short limit belongs beside its group's longer bar unless it is the only reading."""
    groups = {w.group for w in card.windows if not w.burst}
    return (w for w in card.windows if not w.burst or w.group not in groups)


def record_history(directory, cards):
    """A redraw repeats cached readings. Store each source timestamp once, even across restarts."""
    history = {}
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS readings (
            service TEXT, quota TEXT, split INTEGER, deadline REAL, observed REAL, pct REAL,
            PRIMARY KEY (service, quota, split, observed)) WITHOUT ROWID""")
        # quota: the window's name. split: whether that is only the non-Fable half of its pool. deadline: the window's reset.
        # observed: the card's as-of time.
        for card in cards:
            stamp = card.as_of.timestamp()
            for w in visible_windows(card):
                if w.used_pct is None:
                    continue
                key = history_key(card, w)
                reset = w.resets_at.timestamp() if w.resets_at else None
                [deadline] = db.execute("""SELECT COALESCE((SELECT deadline FROM (SELECT deadline FROM readings
                    WHERE service=? AND quota=? AND split=? ORDER BY observed DESC LIMIT 1)
                    WHERE ABS(deadline - ?) < ?), ?)""", (*key, reset, SAME_RESET_S, reset)).fetchone()
                db.execute("INSERT OR REPLACE INTO readings VALUES (?,?,?,?,?,?)",
                           (*key, deadline, stamp, w.used_pct))
                # No idle time has a deadline, so the graph of this one starts after the last reading that had one.
                history[key] = db.execute("""
                    WITH seen AS (SELECT * FROM readings WHERE service=? AND quota=? AND split=? AND observed<=?)
                    SELECT observed, pct FROM seen WHERE deadline IS ? AND observed > COALESCE(
                        (SELECT MAX(observed) FROM seen WHERE ? IS NULL AND deadline IS NOT NULL), 0)
                    ORDER BY observed""", (*key, stamp, deadline, deadline)).fetchall()
    return history


def record_waste(directory, cards):
    """Work out what went to waste on the (UTC) day of each card's reading, in percent of a whole bar.

    A bar brings in 100% per period, whether or not its clock runs. So whenever the end of its period moves by half a
    period, 50% has come and gone, and what wasn't used of it is waste. That covers a week that ends with something left,
    the hours in which nobody starts the next one, and a week that the provider starts over early."""
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS waste (service TEXT, quota TEXT, day INTEGER, pct REAL,
                      PRIMARY KEY (service, quota, day)) WITHOUT ROWID""")
        for card in cards:
            at = card.as_of.timestamp()
            for w in card.windows:
                # Nobody saves up five hours, and a budget without a period never expires.
                if w.burst or w.duration_s is None:
                    continue
                # A clock that hasn't started would run out a whole period from now. A reading that has some use but no reset
                # doesn't tell when its period ends. The day's first reading is compared with the last one before that day.
                db.execute("""
                    WITH series AS (SELECT observed, pct, COALESCE(deadline, observed + :period) AS ends FROM readings
                                    WHERE service = :service AND quota = :quota AND split = 0 AND observed <= :at
                                    AND (deadline IS NOT NULL OR pct = 0)),
                         recent AS (SELECT * FROM series WHERE observed >= COALESCE(
                                    (SELECT MAX(observed) FROM series WHERE observed < :day * 86400), 0))
                    INSERT OR REPLACE INTO waste
                    SELECT :service, :quota, :day, TOTAL(MAX(0, 100 * (ends - before) / :period - used)) FROM (
                        SELECT ends, LAG(ends) OVER by_time AS before, LAG(pct) OVER by_time AS used
                        FROM recent WINDOW by_time AS (ORDER BY observed))""",
                           {"service": card.service, "quota": w.name, "at": at, "day": int(at // 86400), "period": w.duration_s})


def wasted(directory):
    """What went to waste of each bar on each day, as {service: {quota: {day: percent}}}."""
    waste = {}
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db:
        for service, quota, day, pct in db.execute("SELECT * FROM waste"):
            waste.setdefault(service, {}).setdefault(quota, {})[day] = pct
    return waste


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
    """When each window series' last clock ended, if it has: at its reset, or, if the provider started the period over before
    that, at the first reading that shows it. A clock that shows 0% and is gone before its reset was never started
    (Gemini's, from Dec 19 to 20, 2026)."""
    with contextlib.closing(sqlite3.connect(Path(directory, "history.sqlite"))) as db:
        rows = db.execute("""
            SELECT service, quota, split, (
                SELECT MIN(deadline, COALESCE(next, deadline)) FROM (
                    SELECT *, (SELECT MIN(observed) FROM readings
                               WHERE (service, quota, split) = (r.service, r.quota, r.split) AND observed > r.observed) AS next
                    FROM readings AS r WHERE (service, quota, split) = (series.service, series.quota, series.split))
                WHERE pct > 0 OR deadline <= COALESCE(next, :at) ORDER BY observed DESC LIMIT 1) AS ended
            FROM (SELECT DISTINCT service, quota, split FROM readings) AS series
            WHERE ended <= :at""", {"at": at.timestamp()}).fetchall()
    return {(s, q, bool(sp)): epoch(t) for s, q, sp, t in rows}


def disclosure(card, w, label, history, extra, previous=()):
    """The disclosure follows its row through reordering and even an error or a quota reset. A trend is a graph over time,
    of usage or of waste. `data-trend` is the key for what a tab remembers: whether it is open, its projection, its row's place."""
    key = "/".join(urllib.parse.quote(k, safe="") for k in (card.service, w.name))
    # Accessible name for this bar's usage history.
    name = f"Usage history · {html.escape(label)}"
    plot = ""
    if w.used_pct is not None:
        samples = [(card.as_of.timestamp(), w.used_pct)] if history is None else history[history_key(card, w)]
        plot = _plot(samples, w, name, lambda pct: format_pct(pct, card.service, card.places), previous)
    return (f'<details class="trend" data-trend="trend/{key}"><summary aria-label="{name}"></summary>'
            f'{plot}{extra}</details>')


def _plot(samples, w, name, percent, previous=(), *, areas=(), level=100, dates="minute"):
    """Plot the whole period. Without a known period only the observed range has meaning.

    `areas` are (color, outline) pairs to draw under the line, `level` is the percentage to label besides 0%, and `dates`
    is the unit of time that dates are written to."""
    first, last = samples[0][0], samples[-1][0]
    target = pace_dot = pace_key = ""
    # An estimated deadline can put the latest reading outside the stated period.
    start = window_start(w)
    if start is not None and start.timestamp() <= last < w.resets_at.timestamp():
        first, last = start.timestamp(), w.resets_at.timestamp()
        samples = [(t, p) for t, p in samples if t >= first]
        target = '<line class="target" x1="0" y1="100" x2="100" y2="{usable}"/>'
        pace_dot = '<span class="pace-dot" aria-hidden="true"></span>'
        pace_key = '<span class="pace-key"></span>'
    else:
        previous = ()
    ceiling = max(level, max(p for line in (samples, *previous) for _, p in line))
    # Heights of `level` and of what other models have left of it, in percent of the plot from its top edge.
    top, usable = (100 - 100 * p / ceiling for p in (level, level - w.lost_pct))

    def x(t):
        return 100 * (t - first) / (last - first) if first < last else 50

    def points(line):
        return " ".join(f"{x(t):.6f},{100 - 100 * max(0, p) / ceiling:.6f}" for t, p in line)

    background = "".join([*(f'<path class="previous" d="M{points(line)}"/>' for line in previous),
                          *(f'<path class="area" style="--accent: var({color})" d="M{points(line)}Z"/>' for color, line in areas)])
    values = html.escape(json.dumps([(int(t * 1000), percent(p)) for t, p in samples], separators=(",", ":")))
    callout = (f'<div class="callout" aria-hidden="true">'
               f'<div class="callout-time"></div>'
               f'<div class="callout-vals"><span class="usage-key"></span>{pace_key}</div></div>')
    return (
        f'<figure data-dates="{dates}" data-values="{values}" data-start="{int(first * 1000)}" data-end="{int(last * 1000)}">'
        f'<div class="plot" role="slider" tabindex="0" aria-label="{name}" data-level="{level:,}%" aria-valuemin="0" '
        f'aria-valuemax="{len(samples) - 1}" style="--top:{top}%;--usable:{usable}%">'
        '<div class="lost"></div><div class="limit"></div>'
        '<svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">'
        f'{background}{target.format(usable=usable)}<polyline points="{points(samples)}"/></svg>'
        f'<span class="cursor" aria-hidden="true"></span><i></i>{pace_dot}{callout}</div>'
        '<div class="dates"><span></span><span></span></div></figure>')


def waste_html(cards, waste, at):
    """The foot of the page: all quota that went to waste, as a running total by day, made up of each bar's part."""
    e = html.escape
    percent = "{:,.1f}%".format
    # Whole pools, because a week that ends unused is the same loss however its bars are divided.
    parts = [(sum(days.values()), days, *bar_meta(card, quota))
             for card in map(whole_pool, cards) for quota, days in waste.get(card.service, {}).items()]
    parts.sort(key=lambda part: part[0], reverse=True)
    today = int(at.timestamp() // 86400)
    span = range(min((min(days) for _, days, *_ in parts), default=today), today + 1)
    times = [span[0] * 86400, *(day * 86400 for day in span[1:]), at.timestamp()]
    areas, line = [], [0.0] * len(times)
    for _, days, _, color in parts:
        below = line
        line = [a + b for a, b in zip(below, [0.0, *itertools.accumulate(days.get(day, 0.0) for day in span)], strict=True)]
        areas.append((color, [*zip(times, line), *zip(reversed(times), reversed(below))]))
    total = line[-1]
    level = next(n * 10 ** k for k in itertools.count(2) for n in (1, 2, 5) if n * 10 ** k >= total)
    tip = e(L["waste"])
    legend = "".join(f'<li style="--accent: var({color})"><span class="dot" aria-hidden="true"></span>{e(label)} <b>{percent(part)}</b></li>'
                     for part, _, label, color in parts)
    plot = _plot(list(zip(times, line)), Window("waste", total, None), tip, percent, areas=areas, level=level, dates="day")
    return (f'<section class="trend waste" data-trend="waste"><div class="waste-total" data-tip="{tip}" tabindex="0">'
            '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>'
            f'<path d="M10 11v5M14 11v5"/></svg>{percent(total)}</div>{plot}<ul>{legend}</ul></section>')


GRAPH_CSS = """
.trend { grid-column: 1; min-width: 0; font: 12px/1.4 var(--font); font-variant-numeric: tabular-nums; }
.trend > summary {
  position: absolute;
  left: -24px;
  top: 0;
  width: 24px;
  height: 44px;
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
.plot::before { content: attr(data-level); top: var(--top); transform: translateY(-50%); }
.plot::after { content: "0%"; bottom: 0; transform: translateY(50%); }
.plot svg { display: block; position: relative; width: 100%; height: 100%; overflow: visible; }
.plot svg > * { fill: none; stroke-width: 2px; vector-effect: non-scaling-stroke; stroke-linejoin: round; }
.plot .target { stroke: var(--red); }
.plot .previous { stroke: var(--accent); opacity: 0.23; pointer-events: none; }
.plot .area { fill: color-mix(in srgb, var(--accent) 55%, var(--bg)); stroke: var(--bg); stroke-width: 1px; }
.plot polyline { stroke: var(--accent); stroke-width: 2.75px; }
.plot .projection { stroke: var(--accent); stroke-dasharray: 0.5 5; stroke-linecap: round; }
.plot.is-projected .usage-key::before { width: 14px; height: 0; background: none;
                                        border-radius: 0; border-top: 2px dotted var(--accent); }
.plot .cursor {
  position: absolute;
  top: -6px;
  bottom: 0;
  width: 0;
  border-left: 1px dashed var(--text-muted);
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
.plot.is-outside i { opacity: 0.35; }
.plot .pace-dot {
  width: 9px;
  height: 9px;
  background: var(--red);
  border: 1.5px solid var(--bg);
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
  background: var(--callout-bg);
  border: 1px solid var(--callout-border);
  box-shadow: var(--callout-shadow);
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
  color: var(--text-muted);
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
.usage-key, .pace-key { display: inline-flex; align-items: center; gap: 5px; color: var(--text); }
.usage-key { font-weight: 600; }
.pace-key { font-weight: 500; }
.usage-key::before, .pace-key::before {
  content: "";
  box-sizing: border-box;
  flex-shrink: 0;
}
.usage-key::before { width: 7px; height: 7px; border-radius: 100%; background: var(--accent); }
.pace-key::before { width: 11px; height: 2px; background: var(--red); }
.plot.is-outside .usage-key { color: var(--text-muted); font-weight: 500; }
.plot.is-outside .usage-key::before { background: transparent; border: 1.5px solid var(--text-muted); }
.trend .dates { display: flex; justify-content: space-between; margin: 9px 0 0 36px; font-size: 10px; }
.waste { --accent: var(--text); margin-bottom: 20px; }
.waste figure { margin-top: 10px; }
.waste polyline { stroke-width: 1.5px; }
.waste-total { display: inline-flex; align-items: center; gap: 5px; margin-left: 36px; font-size: 14px; font-weight: 600;
               color: var(--text); }
.waste ul { display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 10px 5px 0 36px; padding: 0; list-style: none; }
.waste li { display: inline-flex; align-items: center; gap: 5px; overflow-wrap: anywhere; }
.waste b { font-weight: 500; color: var(--text); }
.trend .dates.single { justify-content: center; }
.trend .dates.single span:last-child { display: none; }
@media (prefers-reduced-motion: reduce) {
  .plot .callout, .plot .cursor, .plot .pace-dot { transition: none; }
}
@media (forced-colors: active) {
  .trend > summary::before { forced-color-adjust: none; border-left-color: CanvasText; }
  .plot .target { stroke: CanvasText; stroke-dasharray: 5 3; }
  .waste .dot { background: var(--accent); }
  .plot polyline, .plot .projection, .plot .previous { stroke: LinkText; }
  .plot .cursor { border-left-color: CanvasText; }
  .plot i { background: LinkText; border-color: Canvas; forced-color-adjust: none; }
  .plot .pace-dot { background: Canvas; border-color: CanvasText; forced-color-adjust: none; }
  .plot .callout { background: Canvas; color: CanvasText; border-color: CanvasText; box-shadow: none; }
  .plot.is-outside .usage-key { color: GrayText; }
  .plot.is-outside .usage-key::before { background: Canvas; border: 1.5px dotted GrayText; }
}
"""


GRAPH_JS = """
  // The page's only date formatter. It uses the time zone of whoever reads the page.
  const dateFormat = style => {
    const date = new Intl.DateTimeFormat("en-US", style);
    return ms => date.format(ms).replace(",", "");
  };
  // How a graph writes the dates under it and the one beside the pointer.
  const day = {month: "2-digit", day: "2-digit"}, clock = {hour: "2-digit", minute: "2-digit", hourCycle: "h23"};
  const dateStyles = {minute: [{...day, ...clock}, {...day, ...clock, timeZoneName: "short"}],
                      day: [{...day, year: "numeric"}, {...day, year: "numeric", ...clock}]};
  const resetAll = target => document.querySelectorAll(".plot.is-active").forEach(p => {
    if (!p.contains(target)) p._reset();
  });
  document.addEventListener("pointerdown", e => resetAll(e.target));
  document.addEventListener("keydown", e => { if (e.key === "Escape") resetAll(); });
  // Also the graphs nobody is reading: their hidden readouts would stay where the wider plot had them.
  window.addEventListener("resize", () => document.querySelectorAll(".plot").forEach(p => p._reset()));
  document.querySelectorAll("details[data-trend]").forEach(d => {
    const key = d.dataset.trend;
    d.open = history.state?.[key] === true;
    d.ontoggle = () => history.replaceState({...history.state, [key]: d.open}, "");
  });
  document.querySelectorAll(".trend figure").forEach(fig => {
    const [fmtAxis, fmtSample] = dateStyles[fig.dataset.dates].map(dateFormat);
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
    // Heights of 100% and of what other models have left of it, in percent of the plot from its top edge.
    const [fullY, usableY] = ["--top", "--usable"].map(name => parseFloat(plot.style.getPropertyValue(name)));
    const usageAt = y => (100 * (100 - y) / (100 - fullY)).toFixed(1) + "%";
    const last = values.length - 1;
    const obsFirst = values[0][0], obsLast = values[last][0];
    // Store the chosen time, so fresh samples extend the same interval after a poll.
    const projectionKey = "projection/" + fig.closest("[data-trend]").dataset.trend;
    const current = points.getItem(last);
    function project(ms) {
      plot.querySelector(".projection")?.remove();
      if (!(obsFirst <= ms && ms < obsLast && obsLast < end && current.y > usableY)) return;
      const i = values.findIndex(([t]) => t > ms);
      const a = points.getItem(i - 1), b = points.getItem(i);
      const fraction = (ms - values[i-1][0]) / (values[i][0] - values[i-1][0]);
      const x = a.x + fraction * (b.x - a.x), y = a.y + fraction * (b.y - a.y);
      // In SVG, y falls as usage rises. Clip at either boundary of the chart.
      const slope = (y - current.y) / (current.x - x);
      const boundary = slope < 0 ? 100 : usableY;  // A flat line never reaches one.
      const dx = Math.min(100 - current.x, (current.y - boundary) / slope);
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
    // A stop is a place that the arrow keys reach: the cursor's x and time, the usage as text, and the dot's position.
    const stops = values.map(([time, usage], i) => {
      const {x, y} = points.getItem(i);
      return {x, time, usage, dot: {x, y}, outside: false, projected: false};
    });
    // Before the first reading and after the last one the usage is unknown, and the dot stays on that reading.
    const unread = (x, time, near) => ({x, time, usage: "—", dot: near.dot, outside: true, projected: false});
    if (start < obsFirst) stops.unshift(unread(0, start, stops[0]));
    const firstSample = stops.length - values.length;
    const restStop = firstSample + last;
    if (end > obsLast) stops.push(unread(100, end, stops[restStop]));
    plot.setAttribute("aria-valuemax", stops.length - 1);
    let selected;
    function show(index, stop) {
      selected = index;
      plot.setAttribute("aria-valuenow", index);
      dot.style.left = stop.dot.x + "%";
      dot.style.top = stop.dot.y + "%";
      const texts = [fmtSample(stop.time), stop.usage];
      [timeEl.textContent, usageKey.textContent] = texts;
      if (paceKey) {
        const paceY = 100 - (100 - usableY) * stop.x / 100;
        paceDot.style.left = stop.x + "%";
        paceDot.style.top = paceY + "%";
        paceKey.textContent = usageAt(paceY);
        texts.push(paceKey.textContent);
      }
      plot.classList.toggle("is-outside", stop.outside);
      plot.classList.toggle("is-projected", stop.projected);
      cursor.style.left = stop.x + "%";
      const plotW = plot.clientWidth, tipW = callout.offsetWidth;
      const left = Math.max(0, Math.min(plotW * stop.x / 100 - tipW / 2, plotW - tipW));
      callout.style.transform = `translate3d(${left}px,0,0)`;
      callout.classList.toggle("is-inside", plot.getBoundingClientRect().top < callout.offsetHeight + 8);
      plot.setAttribute("aria-valuetext", texts.join(", "));
    }
    function forecast(x) {
      const y = Math.max(usableY, Math.min(100, current.y - (x - current.x) * projection.slope));
      return {x, time: start + (end - start) * x / 100, usage: usageAt(y), dot: {x, y}, outside: false, projected: true};
    }
    function selectStop(index) {
      const i = Math.max(0, Math.min(index, stops.length - 1));
      show(i, projection && i > restStop ? forecast(projection.endX) : stops[i]);
    }
    function reset() {
      plot.classList.remove("is-active");
      selectStop(restStop);
    }
    function scrub(clientX) {
      const rect = plot.getBoundingClientRect(), px = 100 / rect.width;
      const x = Math.max(0, Math.min(100, (clientX - rect.left) * px));
      const time = start + (end - start) * x / 100, firstX = points.getItem(0).x;
      plot.classList.add("is-active");
      if (projection && x > current.x && x <= projection.endX + 3 * px) {
        show(stops.length - 1, forecast(Math.min(x, projection.endX)));
      } else if (start === end || (x >= firstX - 6 * px && x <= current.x + 6 * px)) {
        let i = 0;
        while (i < last && (values[i][0] + values[i + 1][0]) / 2 < time) i++;
        selectStop(firstSample + i);
      } else {
        const edge = x < firstX ? 0 : stops.length - 1;
        show(edge, {...stops[edge], x, time});
      }
    }
    plot._reset = reset;
    reset();
    let down;
    plot.onpointerdown = event => {
      down = event.clientX;
      scrub(event.clientX);
      if (event.pointerType !== "mouse") plot.setPointerCapture(event.pointerId);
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
      // Not when the focus comes back along with the tab after a mouse click.
      if (plot.matches(":focus-visible") && !plot.classList.contains("is-active")) {
        plot.classList.add("is-active");
        selectStop(selected);
      }
    };
    plot.onblur = reset;
    plot.onkeydown = event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(stops[selected].time);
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
  grid-template-columns: 30px auto 30px 30px;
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
                 pointer-events: auto; cursor: pointer; overflow-wrap: anywhere; }
.alarms button::after { content: "×"; margin-left: 18px; }
"""


CONTROL_JS = """
  const list = document.querySelector(".rows");
  const ranked = Array.from(list.children);
  const rowKey = row => row.querySelector(".trend").dataset.trend;
  const label = row => row.querySelector(".name").textContent;
  const headers = document.querySelectorAll("[data-sort]");
  function arrange(order) {
    const deadline = row => Number(row.querySelector("." + order + " time")?.dataset.resetsAt ?? Infinity);
    const by = {
      urgency: () => 0,
      name: (a, b) => label(a).localeCompare(label(b)),
      burst: (a, b) => deadline(a) - deadline(b),
      reset: (a, b) => deadline(a) - deadline(b)
    };
    // After a drag `order` is the list of the rows' keys. A row that isn't in it comes last.
    function dragged() {
      const positions = new Map(order.map((key, i) => [key, i]));
      const index = row => positions.get(rowKey(row)) ?? Infinity;
      return (a, b) => index(a) - index(b);
    }
    list.append(...ranked.slice().sort(by[order] ?? dragged()));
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
      setTimeout(dismiss);  // Once Firefox has sent the click that ends a drag, which would pin the name's tooltip.
    }
    grip.onpointerdown = event => {
      if (event.button !== 0) return;
      row.classList.add("dragging");
      grip.setPointerCapture(event.pointerId);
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
    grip.onlostpointercapture = reloadWhenReady;  // The last event of every drag.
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
  const clocks = Array.from(document.querySelectorAll(".burst time, .reset time"), time => {
    const box = time.parentElement, row = box.closest(".row"), ms = Number(time.dataset.resetsAt);
    // Only the first class says which clock it is. The others can change with a reading.
    const id = [rowKey(row), box.classList[0], ms].join("/");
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
    label, color = BAR_META.get((card.service, win_name), (win_name, "--text-muted"))
    if card.service in CODEX_LOGINS:
        account = CODEX_LOGINS[card.service].short or card.account_name or CODEX_LOGINS[card.service].home
        label = account if win_name == "168h" else f"{account} · {win_name}"
        _, color = BAR_META[card.service, "168h"]
    if card.service in CLAUDE_LOGINS:
        account = CLAUDE_LOGINS[card.service].short or card.account_name or CLAUDE_LOGINS[card.service].config_dir
        label, color = claude_bars(account, fable_window(card) is not None).get(win_name, (label, color))
    return label, color


def usual_windows(service):
    """What a card without a window shows: those that the service usually has, with nothing known about them."""
    windows = [Window(window, None, None) for svc, window in BAR_META if svc == service]
    assert windows, service
    return windows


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
        t = c.tokens
        days = [n for day, n in (t.daily or {}).items() if start <= day < end]
        label, _ = bar_meta(c, "168h")
        recent = count(sum(days)) if days else count(None)
        rows.append(f'<tr><th scope="row">{e(label)}</th><td>{recent}</td>'
                    f'<td>{count(t.lifetime)}</td></tr>')
        if t.error:
            rows.append(f'<tr><td colspan="3" class="diagnostic">{e(t.error)}</td></tr>')
    return (f'<table><thead><tr><th>{e(L["account"])}</th><th>{e(L["recent"])}</th>'
            f'<th>{e(L["lifetime"])}</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


def settings_html():
    """The last part of the page's foot: a form for the settings, which the page's script fills in. Each entry has the name of
    the field it is for."""
    e = html.escape
    # The entries of an account, and how many characters each has room for at least.
    entries = {"config_dir": 16, "home": 16, "short": 10, "org": 36, "account": 36}

    def box(name, label, value=""):
        return f'<label><input type="checkbox" name="{name}" value="{e(value)}"> {e(label)}</label>'

    def accounts(provider, title, login):
        fields = login.__dataclass_fields__
        account = "".join(f'<input name="{name}" size="{size}" placeholder="{e(L["entries"][name])}" '
                          f'aria-label="{e(L["entries"][name])}"{" required" * (fields[name].default is dataclasses.MISSING)}>'
                          for name, size in entries.items() if name in fields)
        return (f'<fieldset name="{provider}" aria-label="{title}">{title} '
                f'<button type="button" class="add" aria-label="{e(L["add"])}">+</button>'
                f'<template><div>{account}<button type="button" aria-label="{e(L["remove"])}">×</button></div></template></fieldset>')

    return (f'<details class="settings" data-trend="settings"><summary>{e(L["settings"])}'
            ' <span class="diagnostic" role="status"></span></summary>'
            f'<form autocomplete="off" spellcheck="false" data-settings="{e(SETTINGS)}">'
            f'{box("prefer_fable", L["prefer_fable"])}{accounts("claude", "Claude", ClaudeLogin)}{accounts("codex", "Codex", CodexLogin)}'
            f'<p>{"".join(box("other", s, s) for s in sorted(SINGLE_SERVICES))}</p>'
            f'<p><button class="save">{e(L["save"])}</button></p></form></details>')


def html_page(cards, at, fetched=None, history=None, deadlines={}, active=(), *,
              public_url=None, colors={}, previous={}, waste={}):
    e = html.escape
    # When each service was last read, keyed by service.
    fetched = {c.service: at for c in cards} if fetched is None else fetched
    assert fetched.keys() == {c.service for c in cards}, "one fetch time per service"

    def prepare(card):
        c = dashboard_card(card)
        return dataclasses.replace(c, windows=[
            dataclasses.replace(w, resets_at=w.resets_at or deadlines.get(history_key(c, w)))
            for w in c.windows
        ] or usual_windows(c.service))

    ranked, unranked = priority_rows(map(prepare, cards), at)

    def refresh_button(path, age, label, turns):
        if public_url:
            return age
        return (f'<button type="button" class="refresh-btn{" is-loading" * turns}" data-refresh="{e(path)}" '
                f'aria-label="{e(L["refresh"].format(label=label))}">'
                '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" '
                'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M19.08 15.15A7.75 7.75 0 1 1 18.57 7.89"/>'
                f'<polyline points="18.57 3.29 18.57 7.89 13.97 7.89"/></svg>{age}</button>')

    def render_row(card, label, color_var, w):
        used_pct = w.used_pct
        unread = used_pct is None
        # Never read. A poll that will do it starts as soon as the page is open.
        new = fetched[card.service] == NEVER
        # The last read failed, but the next poll may mend that. Until then only the refresh icon tells.
        retrying = bool(card.error and card.patience)
        error = None if retrying else card.error
        states = {"is-error": error or unread and not new, "is-exhausted": exhausted(w),
                  "is-active": card.service in active,
                  "waiting": waiting(card, burst_for(card, w), at)}
        cls = " ".join(["row", *(name for name, on in states.items() if on)])
        err_attr = f' data-error="{e(error)}"' if error else ""
        wait_ms = json.dumps(1000 * wait_end(card, burst_for(card, w)))
        if w.resets_at is None:
            muted = f'— {e(L["reset_suffix"])}'.rstrip()
            reset_el = f'<span class="reset is-muted">{muted}</span>'
        else:
            # The script fills in the countdown, the word after it (in place of the space) and the tooltip.
            reset_el = (f'<span class="reset" data-tip=""><time data-resets-at="{int(w.resets_at.timestamp() * 1000)}">'
                        '</time> </span>')
        ideal = ideal_pct(w, card.as_of)
        filled = 0.0 if unread else clamp(used_2dp(used_pct))
        fill_el = "" if unread else f'<div class="fill" style="width:{filled}%"></div>'
        # The bar is as long as its quota, or as its usage if that is more.
        length = max(100.0, used_pct or 0.0)
        limit_el = f'<div class="fable-limit" title="{e(L["fable_limit"])}"></div>' if w.fable_limit else ""
        now_el = ("" if unread or ideal is None else
                  f'<div class="now" style="left:{ideal}%" data-tip="{e(L["asof_tick"])} · {ideal:.1f}%"></div>'
                  f'<div class="ghost" data-tip="{e(L["live_tick"])}" data-reset-ms="{int(w.resets_at.timestamp() * 1000)}" '
                  f'data-duration-ms="{int(w.duration_s * 1000)}"></div>')
        pct_txt = "—" if unread else format_pct(used_pct, card.service, card.places)
        hint = e(w.budget_hint).replace("\n", "&#10;")
        pct_el = (
            f'<button type="button" class="pct duet-btn" data-duet="{e(w.edit_value)}">{e(pct_txt)}</button>'
            if card.service == "Claude Duet" else f'<span class="pct">{e(pct_txt)}</span>'
        )
        # A read that failed makes a reading no fresher.
        fresh = card.as_of if card.error else fetched[card.service]
        age = "" if new else (
               f'<time class="age" data-as-of="{int(card.as_of.timestamp() * 1000)}" '
               f'data-fetched-at="{int(fresh.timestamp() * 1000)}"></time>')
        burst = burst_html(card, w, at)
        badges = "" if public_url else benefits_html(card, at) + switch_html(card, active)
        color_var = colors.get(card.service, color_var)
        diag = '<div class="diagnostic" role="status"></div>' if error else ""
        tip = e(L["sign_in"])
        # The page's script treats the first button like a row's switch.
        sign_in = "" if card.sign_in is None else (
            f'<button type="button" class="benefits-badge switch" data-switch="{e(sign_in_path(card.service))}" '
            f'data-tip="{tip}" aria-label="{tip}">'
            '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.2" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 4h6v16h-6"/><path d="M4 12h10"/>'
            '<polyline points="10 8 14 12 10 16"/></svg></button>'
            f'<button type="button" class="sign-in" data-tip="{e(card.error)}"><code>{e(card.sign_in)}</code>'
            '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><g><rect x="8" y="8" width="12" height="12" '
            'rx="2"/><path d="M16 4H6a2 2 0 0 0-2 2v10"/></g><polyline points="4 13 9 18 20 6"/></svg></button>')
        trend = disclosure(card, w, label, history, diag, previous.get(history_key(card, w), ()))
        return (
            f'<div class="{cls}" style="--accent: var({color_var})" data-wait-end="{wait_ms}"{err_attr}>'
            f'<div class="row-head">'
            f'<div class="identity"><span class="name" title="{hint}" data-move="{e(L["move"])}"><span class="dot" aria-hidden="true"></span>{e(label)}</span>{badges}</div>'
            f'{burst}</div>'
            f'<div class="row-meter" style="--filled:{filled}cqw;--lost:{100 * w.lost_pct / length}%">'
            f'<div class="clip">{fill_el}</div>'
            f'<div class="usable" style="width:{100 * (100 - w.lost_pct) / length}%">{now_el}{limit_el}</div>'
            f'{pct_el}{reset_el}</div>{sign_in}'
            f'<div class="status">{refresh_button(refresh_path(card.service), age, label, new or retrying)}</div>{trend}</div>'
        )

    rows_html = [render_row(c, *bar_meta(c, w.name), w) for c, w in [*((r.card, r.window) for r in ranked), *unranked]]

    # The page is dated by its oldest fetch, which schedules its next poll.
    # Refreshing every row one at a time therefore counts the same as refreshing them all.
    fetched_ms = int(min(fetched.values(), default=at).timestamp() * 1000)
    title = "golemetry"
    url = public_url or DASHBOARD_URL
    foot = "" if public_url else (f'<footer>{waste_html(cards, waste, at)}'
                                  f'<details data-trend="tokens"><summary>{e(L["tokens"])}</summary>\n'
                                  f'{token_table(cards, at)}\n</details>{settings_html()}</footer>')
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
  /* The colors of a bar's filled part and of text on it. */
  --fill: var(--accent);
  --on-fill: white;
  /* The color of the hatching, and how much of it is in the gaps between the lines. */
  --hatch: var(--c-pink);
  --haze: 10%;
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
  flex-wrap: wrap;
  font-size: 14px;
  align-items: baseline;
  gap: 3px 8px;
  margin-bottom: 9px;
}}
.name {{
  display: inline-flex;
  align-items: baseline;
  gap: 9px;
  font-weight: 500;
  line-height: 1.3;
  letter-spacing: -0.01em;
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
  border: 0;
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
/* The switch that can be clicked is the one filled pill. */
button.switch {{ margin: 0; font: inherit; cursor: pointer; color: white; background: var(--accent); }}
button.switch:hover:not(:disabled) {{ filter: brightness(1.15); }}
button.switch:active:not(:disabled) {{ transform: scale(0.93); }}
button.switch:disabled {{ cursor: default; opacity: 0.4; }}
button.switch.is-loading {{ opacity: 1; }}
button.switch.is-loading svg {{ animation: pulse 1.2s ease-in-out infinite; }}
button.switch.is-switch-error {{ color: var(--err); background: var(--err-bg); outline: 1px dashed var(--err); }}
.burst i {{
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: conic-gradient(currentColor var(--used), var(--track) 0);
  mask: radial-gradient(closest-side, transparent 58%, black 65%);
}}
.burst.is-muted i {{ mask: radial-gradient(closest-side, transparent 74%, black 84%); }}
:is(.burst, .reset):has(time) {{ cursor: pointer; }}
:is(.burst, .reset)[aria-disabled=true] {{ cursor: help; }}
.burst[aria-pressed=true]::before, .alarms button::before {{ content: "🔔"; font-size: 11px; margin-right: 3px; }}
:is(.burst, .reset)[data-tip]:hover {{ background: var(--hover-bg); }}
.waiting .burst {{ color: var(--stale); }}
.waiting .row-meter {{ filter: grayscale(1); }}
.diagnostic {{ color: var(--err); white-space: pre-wrap; margin-top: 10px; overflow-wrap: anywhere; }}
.burst {{
  margin: -5px 0 -5px auto;
  padding-block: 5px;
  min-width: 24px;
  justify-content: flex-end;
  flex-wrap: nowrap;
  gap: 4px;
}}
/* Wide enough for 4h 59m 59s, so that no row changes its height when a digit goes. A bell takes more. */
.burst:has(time) {{ min-width: 84px; }}
.burst[aria-pressed=true] {{ min-width: 105px; }}
[role=tooltip] {{
  position: absolute;
  z-index: 10;
  width: max-content;
  max-width: min(340px, 100% - 20px);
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
.row-meter {{
  grid-area: 2 / 1;
  container-type: inline-size;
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
/* Fable quota that other models have used up: the right end of a Fable bar and the top of its graph. The lines are
   1px wide, with soft edges, and 5px apart. */
.clip::before, .plot .lost {{
  --line: color-mix(in srgb, var(--hatch) 50%, transparent);
  --gap: color-mix(in srgb, var(--hatch) var(--haze), transparent);
  content: "";
  position: absolute;
  background: repeating-linear-gradient(-45deg, var(--line) 0 0.1px, var(--gap) 0.9px 4.1px, var(--line) 4.9px 5px);
  pointer-events: none;
}}
.clip::before {{ inset: 0 0 0 auto; width: var(--lost); }}
.plot .lost {{ inset: var(--top) 0 auto 0; height: calc(var(--usable) - var(--top)); }}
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
  background: var(--fill);
}}
/* The part of a bar that its own models can still get to use, which the pace ticks divide up. The orange
   bracket stands at its end. */
.usable {{ position: absolute; inset: 0 auto 0 0; pointer-events: none; }}
.fable-limit {{
  position: absolute;
  inset: -5px -12px -5px auto;
  width: 24px;
  z-index: 2;
  pointer-events: auto;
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
/* The bracket's level on the graph of the same row: 100% of the non-Fable half. */
.row:has(.fable-limit) .plot .limit {{
  position: absolute;
  inset: var(--top) 0 auto 0;
  border-top: 2px solid var(--c-orange);
  transform: translateY(-1px);
  pointer-events: none;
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
  pointer-events: auto;
  z-index: 2;
}}
.ghost {{
  top: -9px;
  bottom: -9px;
  opacity: 0.4;
  z-index: 1;
}}
.now::before, .ghost::before {{ content: ""; position: absolute; inset: 0 -7px; }}
/* The percentage and the main countdown lie on the bar. The script gives the stylesheet their text to draw in
   two copies, one for the bare track and one for the fill, each cut off where the fill ends. So both labels
   stay legible while the fill's end passes them. Outlines keep the ticks, the bracket and the hatching out of the
   digits. Each has the color of what is behind it. */
.pct, .reset {{
  position: absolute;
  z-index: 3;
  padding: 0 6px;
  border-radius: 3px;
  font: 400 11px/14px var(--font);
  color: var(--ink);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}}
/* --edge: where the fill ends, from the left side of a copy. --tint: how much of the hatching's color is behind it. The
   more of the bar is hatched, the darker the percentage, so that it is legible once the hatching reaches it. */
.pct {{ left: 0; --ink: color-mix(in srgb, var(--text) var(--lost), var(--text-muted)); --edge: var(--filled); --tint: clamp(0%, var(--lost) - 85%, var(--haze)); }}
.reset {{ right: 0; --ink: var(--text); --edge: calc(100% - 100cqw + var(--filled)); --tint: min(var(--lost), var(--haze)); }}
:is(.pct, .reset)[data-text] {{ color: transparent; }}
:is(.pct, .reset)::before, :is(.pct, .reset)::after {{
  content: attr(data-text) / "";
  position: absolute;
  inset-block: 0;
  padding: inherit;
  color: var(--ink);
  paint-order: stroke;
  -webkit-text-stroke: 3px color-mix(in srgb, var(--hatch) var(--tint), var(--track));
  clip-path: inset(-2px -2px -2px var(--edge));
}}
:is(.pct, .reset)::after {{
  color: var(--on-fill);
  -webkit-text-stroke-color: var(--fill);
  clip-path: inset(-2px calc(100% - var(--edge)) -2px -2px);
}}
.pct::before, .pct::after {{ left: 0; }}
.reset::before, .reset::after {{ right: 0; }}
.reset[aria-pressed=true]::before, .reset[aria-pressed=true]::after {{ content: "🔔 " attr(data-text) / ""; }}
span.pct {{ pointer-events: none; }}
.reset.is-muted {{ opacity: 0.45; }}
.row-meter:is(:hover, :focus-within) .pct {{ --ink: var(--text); }}
.duet-btn {{
  min-width: 56px;
  height: 24px;
  line-height: 24px;
  text-align: left;
  border: 0;
  border-radius: 4px;
  background: transparent;
  cursor: pointer;
  transition: background-color 0.15s ease;
}}
.duet-btn:hover:not(:disabled) {{ background: var(--hover-bg); }}
.duet-btn:focus-visible {{
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}}
.duet-btn:disabled {{ cursor: default; }}
.duet-input {{
  position: absolute;
  left: 0;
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
  outline: none;
  z-index: 4;
}}
.duet-input::placeholder {{ color: var(--text-muted); opacity: 1; }}
.duet-input:disabled {{ opacity: 0.6; }}
.duet-input.is-duet-error {{
  border-color: var(--err);
  animation: shake 0.28s ease-in-out;
}}
.row.is-exhausted {{ --fill: color-mix(in srgb, var(--accent) 34%, var(--track)); --on-fill: var(--text); }}
.row.is-exhausted .dot {{ opacity: 0.45; }}
.row.is-exhausted .name {{ color: var(--text-muted); }}
.row.is-exhausted .now {{ background: var(--text-muted); }}
.row.is-error .dot {{
  background: transparent;
  box-shadow: inset 0 0 0 2px var(--accent);
}}
.row.is-error {{ --track: var(--err-bg); }}
.row.is-error .clip {{ border: 1px dashed var(--err-border); }}
.row.is-error .clip::after {{ display: none; }}
.row.is-error .pct {{ --ink: var(--err); }}
/* The command that renews a login, over the bar of a row that is gray until then. Its icon turns from two sheets into
   a check mark once the command has been copied. */
.sign-in {{
  grid-area: 2 / 1;
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 8px;
  margin: -6px 0;
  padding: 0 7px 0 36px;
  border: 1px solid var(--err-border);
  border-radius: 5px;
  background: var(--bg);
  color: var(--text);
  font: 11px/24px ui-monospace, Menlo, Consolas, monospace;
  cursor: copy;
}}
.sign-in code {{ flex: 1; overflow: hidden; text-align: left; text-overflow: ellipsis; white-space: nowrap; font: inherit; }}
.sign-in svg {{ flex: none; }}
.sign-in polyline, .sign-in.is-copied g {{ display: none; }}
.sign-in.is-copied polyline {{ display: inline; }}
.sign-in:hover {{ background: color-mix(in srgb, var(--text) 7%, var(--bg)); }}
.sign-in:focus-visible {{ outline: 2px solid var(--focus); outline-offset: 2px; }}
.row:has(.sign-in) > .row-head {{ filter: grayscale(1); opacity: 0.4; }}
/* The button that runs the command, on its left end. */
.row > button.switch {{ grid-area: 2 / 1; z-index: 6; place-self: center start; margin-left: 4px; }}
/* The command covers all of the bar. Hidden, its ticks and countdown are no stops for Tab either. */
.row:has(.sign-in) > .row-meter {{ visibility: hidden; }}
.status {{
  display: flex;
  align-items: center;
  justify-content: flex-end;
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
  font-variant-numeric: tabular-nums;
  width: 100%;
  text-align: right;
}}
footer th, footer td {{ padding: 8px 0; border-bottom: 1px solid var(--track-ring); font-weight: 400; }}
footer th:first-child, footer .diagnostic {{ text-align: left; }}
footer tbody {{ color: var(--text); }}
.settings form {{ padding: 4px 0; color: var(--text); line-height: 26px; }}
.settings fieldset {{ min-width: 0; padding: 0; border: 0; }}
.settings :is(fieldset, p) {{ margin: 12px 0 0; }}
.settings p {{ display: flex; flex-wrap: wrap; gap: 0 14px; }}
.settings label {{ display: flex; align-items: center; gap: 6px; width: fit-content; }}
.settings [type=checkbox] {{ margin: 0; accent-color: var(--text); }}
/* One account. Its id moves to a second line where the first has no room for it. */
.settings div {{ position: relative; display: flex; flex-wrap: wrap; gap: 2px; margin-top: 6px; padding-right: 28px; }}
/* Forced colors draw the transparent border. */
.settings div input, .settings button {{
  height: 26px;
  padding: 0 6px;
  border: 1px solid transparent;
  border-radius: 3px;
  background: var(--hover-bg);
  color: inherit;
  font: 11px ui-monospace, Menlo, Consolas, monospace;
}}
.settings div input {{ flex: auto; min-width: 0; text-overflow: ellipsis; }}
.settings ::placeholder {{ color: var(--text-muted); }}
.settings button {{ width: 26px; padding: 0 0 2px; color: var(--text-muted); font: 16px/1 var(--font); cursor: pointer; }}
.settings button:hover {{ color: var(--text); }}
.settings div button {{ position: absolute; right: 0; height: 100%; }}
.settings .save {{ width: auto; padding: 0 12px; color: inherit; font: inherit; }}
.settings .save:disabled {{ cursor: default; opacity: 0.4; }}
.settings form :focus-visible {{ outline: 2px solid var(--focus); }}
/* What is wrong with the settings. It stands beside the title or below it, so it also shows while the section is closed. */
.settings .diagnostic:not(:empty) {{ display: inline-block; margin: 0 0 0 14px; line-height: 1.4; }}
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
  line-height: 1.2;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  text-wrap: balance;
  opacity: 0.58;
}}
.status:is(:hover, :focus-within) .age {{ opacity: 1; }}
.age.is-stale, .row.is-error .age {{ color: var(--stale); opacity: 1; }}
@media (max-width: 520px) {{
  .wrap {{ padding-block: 32px; }}
  .identity {{ margin-left: 16px; }}
  .name {{ margin-left: -16px; }}
  .row {{ margin-left: 16px; }}
}}
.refresh-btn {{
  width: var(--refresh-width);
  height: 44px;
  padding: 0;
  font-family: inherit;
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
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
@keyframes pulse {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
@keyframes shake {{
  0%, 100% {{ transform: translateX(0); }}
  25% {{ transform: translateX(-3px); }}
  75% {{ transform: translateX(3px); }}
}}
@media (prefers-reduced-motion: reduce) {{
  .refresh-btn.is-loading svg {{ animation: pulse 1.2s ease-in-out infinite; }}
  .status.is-refresh-error .refresh-btn, .duet-input.is-duet-error {{ animation: none; }}
}}
@media (forced-colors: active) {{
  .age {{ opacity: 1; }}
  .dot {{ forced-color-adjust: none; background: CanvasText; box-shadow: none; }}
  .burst i {{ forced-color-adjust: none; background: conic-gradient(CanvasText var(--used), GrayText 0); }}
  .row.is-error .dot {{ background: Canvas; box-shadow: inset 0 0 0 2px CanvasText; }}
  .clip {{ border: 1px solid CanvasText; }}
  .clip::before, .plot .lost {{ forced-color-adjust: none; }}
  .row {{ --track: Canvas; --err-bg: Canvas; --fill: CanvasText; --on-fill: Canvas; --hatch: GrayText; }}
  .row-meter {{ --text: CanvasText; --text-muted: CanvasText; --err: CanvasText; }}
  .row.is-exhausted {{ --fill: GrayText; --on-fill: Canvas; }}
  .fill, .pct, .reset {{ forced-color-adjust: none; }}
  .fable-limit::before, .row:has(.fable-limit) .plot .limit {{ border-color: CanvasText; }}
  .benefits-badge {{ border: 1px solid currentColor; }}
  .benefits-badge.is-muted {{ opacity: 1; border-style: dotted; }}
  span.benefits-badge.is-muted, .reset.is-muted {{ opacity: 1; color: GrayText; --ink: GrayText; }}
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
{foot}</main>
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
    // The window's width without its scrollbar.
    const {{clientWidth}} = document.documentElement;
    tip.style.left = Math.max(10, Math.min(x, clientWidth - 10 - tip.offsetWidth)) + "px";
    // In the page's coordinates, so that it scrolls along with `el`.
    tip.style.top = scrollY + Math.max(6, Math.min(above >= 6 ? above : box.bottom + 8,
                                                  innerHeight - tip.offsetHeight - 6)) + "px";
  }}
{CONTROL_JS}
  const fmtReset = dateFormat({{weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"}});
  document.querySelectorAll(".burst[data-date]").forEach(el => {{ el.dataset.tip += " · " + fmtReset(Number(el.dataset.date)); }});
  // Keep the original title as the description when scripts are disabled.
  document.querySelectorAll("[title], [data-tip]").forEach(el => {{
    const text = el.dataset.tip || el.title;
    el.removeAttribute("title");
    el.dataset.tip = text;
    if (!el.textContent.trim()) el.setAttribute("aria-label", text);
    // Not when the focus comes back along with the tab after a mouse click.
    el.onfocus = () => {{ if (el.matches(":focus-visible")) describe(el); }};
    el.onblur = dismiss;
    el.onpointerenter = event => {{
      if (event.pointerType === "mouse" && !pinned) describe(el);
    }};
    // The mouse can show a tooltip again at any time, so its click doesn't keep one open. A tap or a key does.
    el.onpointerleave = event => {{ if (!pinned || pinned === el && event.pointerType === "mouse") dismiss(); }};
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
    if (!el || el.matches("a, button") || el === pinned) {{
      if (el?.tagName === "A") el.blur();
      return dismiss();
    }}
    pinned = el;
    describe(el);
  }});
  document.addEventListener("keydown", event => {{ if (event.key === "Escape") dismiss(); }});
  window.addEventListener("resize", dismiss);
  const THIN = "\\u2009";
  const RESET_SUFFIX = {js(L["reset_suffix"])};
  const IDLE_SUFFIX = {js(L["idle_suffix"])};
  const RESET_TIP = {js(L["reset_tip"])};
  const IDLE_TIP = {js(L["idle_tip"])};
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
      el.textContent = fmtHms((Number(el.dataset.resetsAt) - now) / 1000);
    }});
    document.querySelectorAll(".reset time").forEach(time => {{
      const box = time.parentElement, reset = Number(time.dataset.resetsAt);
      const [suffix, blurb] = reset < now ? [IDLE_SUFFIX, IDLE_TIP] : [RESET_SUFFIX, RESET_TIP];
      // <time> stays where it is: the browser drops a click if what was pressed leaves the page before the release.
      time.nextSibling.nodeValue = (" " + suffix).trimEnd();
      box.dataset.tip = (fmtReset(reset) + "\\n" + blurb).trimEnd();
    }});
    document.querySelectorAll(".reset-credit[data-expiries]").forEach(badge => {{
      const all = JSON.parse(badge.dataset.expiries);
      const live = all.filter(ms => ms > now);
      const n = Number(badge.dataset.count) - (all.length - live.length);
      badge.dataset.count = n;
      badge.dataset.expiries = JSON.stringify(live);
      badge.textContent = "↺ " + n;
      const label = {js(L["resets"])}.replace("{{count}}", n);
      badge.dataset.tip = badge.ariaLabel = [label, ...live.map(fmtReset)].join("\\n");
      const left = Math.min(...live) - now;  // Infinity when none is left
      badge.classList.toggle("is-muted", n === 0);
      badge.classList.toggle("is-urgent", n > 0 && left <= 86400e3);
      badge.classList.toggle("is-soon", n > 0 && left > 86400e3 && left <= 7 * 86400e3);
    }});
    document.querySelectorAll(".row").forEach(row => {{
      row.classList.toggle("waiting", now < Number(row.dataset.waitEnd));
    }});
    document.querySelectorAll(".ghost").forEach(el => {{
      const left = (Number(el.dataset.resetMs) - now) / Number(el.dataset.durationMs);
      const elapsed = Math.max(0, Math.min(100, 100 * (1 - left)));
      el.style.left = elapsed + "%";
      el.dataset.tip = el.ariaLabel = {js(L["live_tick"])} + " · " + elapsed.toFixed(1) + "%";
    }});
    if (described) tip.textContent = described.dataset.tip;
    // The stylesheet draws each label on the bar from this, once for the track and once for the fill.
    document.querySelectorAll(".pct, .reset").forEach(el => {{ el.dataset.text = el.textContent; }});
    // Each reading's age shows the stale color once its own fetch is STALE_S old.
    document.querySelectorAll("[data-as-of]").forEach(el => {{
      el.textContent = fmtHms(Math.max(0, (now - Number(el.dataset.asOf)) / 1000));
      el.classList.toggle("is-stale", now - Number(el.dataset.fetchedAt) >= STALE_S * 1000);
    }});
    if (now >= nextPoll && mayPoll()) {{
      // Scheduling the next poll now makes a failed poll wait a full interval too.
      nextPoll = now + POLL_MS;
      post("/poll");
    }}
  }}
  const shared = {json.dumps(bool(public_url))};
  const online = !shared && location.protocol !== "file:";
  if (shared) setTimeout(() => {{ updated = true; reloadWhenReady(); }}, POLL_MS);
  const buttons = [...document.querySelectorAll("[data-refresh]")];
  const switches = [...document.querySelectorAll("[data-switch]")];
  const plainTips = new Map(switches.map(btn => [btn, btn.dataset.tip]));
  const forms = [...document.querySelectorAll(".settings form")];  // None on the public page.
  let pending = 0, updated = false;
  // Check for saved code and settings separately from the five-minute usage poll.
  const ready = () => !pending && !document.querySelector(".duet-input, .dragging");
  const mayPoll = () => online && !document.hidden && ready();
  setInterval(async () => {{
    if (!mayPoll()) return;
    const response = await fetch("/revision");
    const current = await response.text();
    updated ||= response.ok && current !== "{edition()}";
    reloadWhenReady();
  }}, 2000);
  const route = btn => btn.dataset.refresh ?? btn.dataset.switch;
  // Why the last request to each route failed, or null. Kept across reloads as long as the route has a button.
  const failed = Object.fromEntries([...buttons, ...switches].map(btn => [route(btn), history.state?.failed?.[route(btn)]]));
  function showFailed() {{
    history.replaceState({{...history.state, failed}}, "");
    for (const btn of buttons) {{
      btn.parentElement.classList.toggle("is-refresh-error", failed[btn.dataset.refresh] != null);
    }}
    for (const btn of switches) {{
      const reason = failed[btn.dataset.switch];
      btn.classList.toggle("is-switch-error", reason != null);
      btn.dataset.tip = btn.ariaLabel = reason ?? plainTips.get(btn);
    }}
  }}
  // A navigation would cancel outstanding requests and discard an unfinished drag or an edit of Duet or of the settings.
  function reloadWhenReady() {{
    if (updated && ready() && !forms.some(edited)) location.reload();
  }}
  async function post(path, body) {{
    const peers = [...buttons, ...switches].filter(btn => route(btn) === path);
    const busy = on => peers.forEach(btn => {{
      btn.disabled = on;
      btn.classList.toggle("is-loading", on);
    }});
    // A poll has no button and holds back no reload: the server finishes it without the page.
    pending += peers.length;
    busy(true);
    failed[path] = null;
    showFailed();
    const response = await fetch(path, {{method: "POST", headers: {{"X-Refresh": "1"}}, body}})
      .catch(error => ({{ok: false, text: () => String(error)}}));
    const reason = response.ok ? null : await response.text();
    busy(response.ok);  // Until a reload shows what has changed.
    for (const p of path === "/poll" ? buttons.map(route) : [path]) failed[p] = reason;
    showFailed();
    pending -= peers.length;
    updated ||= response.ok;
    reloadWhenReady();
    return response;
  }}
  for (const btn of buttons) {{
    btn.disabled = !online;
    btn.onclick = () => post(btn.dataset.refresh);
  }}
  // A switch that failed shows why.
  for (const btn of switches) {{
    btn.disabled = !online;
    btn.onclick = () => post(btn.dataset.switch).then(({{ok}}) => ok || describe(btn));
  }}
  showFailed();
  function addAccount(list) {{
    const blank = list.querySelector("template");
    blank.before(blank.content.cloneNode(true));
    return blank.previousElementSibling;
  }}
  function fill(form, settings) {{
    form.elements.prefer_fable.checked = settings.prefer_fable;
    for (const box of form.querySelectorAll("[name=other]")) box.checked = settings.other.includes(box.value);
    for (const provider of ["claude", "codex"]) {{
      for (const account of settings[provider]) {{
        const row = addAccount(form.elements[provider]);
        for (const entry of row.querySelectorAll("input")) entry.value = account[entry.name] ?? "";
      }}
    }}
  }}
  // The settings in a form, as JSON. An entry left empty is left out.
  function said(form) {{
    const accounts = name => Array.from(form.elements[name].querySelectorAll("div"), account => Object.fromEntries(
      Array.from(account.querySelectorAll("input"), entry => [entry.name, entry.value]).filter(([, value]) => value)));
    return JSON.stringify({{
      prefer_fable: form.elements.prefer_fable.checked,
      other: Array.from(form.querySelectorAll("[name=other]:checked"), box => box.value),
      claude: accounts("claude"),
      codex: accounts("codex")
    }});
  }}
  const saved = new Map();
  // Whoever closes the section gives up what isn't saved yet. The next reload discards it.
  function edited(form) {{ return form.parentElement.open && said(form) !== saved.get(form); }}
  for (const form of forms) {{
    // A server that has just started has no settings. Then those of this browser count, even if the server refuses them.
    const settings = form.dataset.settings || localStorage.settings;
    if (settings) fill(form, JSON.parse(settings));
    saved.set(form, said(form));
    async function send(text) {{
      const shown = said(form);
      pending++;  // A reload waits until the browser has them too.
      const {{ok}} = await post("/settings", text);
      pending--;
      form.parentElement.querySelector(".diagnostic").textContent = failed["/settings"] ?? "";
      if (!ok) return;
      localStorage.settings = text;
      saved.set(form, shown);
      reloadWhenReady();
    }}
    form.querySelector(".save").disabled = !online;
    form.onsubmit = event => {{
      event.preventDefault();
      send(said(form));
    }};
    for (const add of form.querySelectorAll(".add")) {{
      add.onclick = () => addAccount(add.parentElement).querySelector("input").focus();
    }}
    form.addEventListener("click", ({{target}}) => {{
      if (target.matches("div button")) target.parentElement.remove();
    }});
    if (settings && !form.dataset.settings) send(settings);
  }}
  for (const btn of document.querySelectorAll(".sign-in")) {{
    btn.onclick = async () => {{
      await navigator.clipboard.writeText(btn.textContent);
      btn.classList.add("is-copied");
    }};
  }}
  tick();
  window.addEventListener("resize", tick);
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", tick);
  for (const duetBtn of document.querySelectorAll(".duet-btn")) {{
    duetBtn.disabled = !online;
    duetBtn.addEventListener("click", () => {{
      const input = document.createElement("input");
      input.type = "text";
      input.className = "duet-input";
      input.placeholder = "0/500";
      input.value = duetBtn.dataset.duet;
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
        // The entry closes when it loses the focus.
        if (ev.key === "Escape") {{ ev.preventDefault(); input.blur(); duetBtn.focus(); return; }}
        // Chrome leaves the keyboard on a disabled entry until it next redraws, so a quick second Enter still arrives.
        if (ev.key !== "Enter" || busy) return;
        ev.preventDefault();
        busy = true;
        input.disabled = true;
        input.classList.remove("is-duet-error");
        const {{ok}} = await post("/duet", input.value);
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


def draw_dashboard(cards, fetched=None):
    at = max([now(), *(c.as_of for c in cards)])
    displayed = list(map(dashboard_card, cards))
    history = record_history(data_dir(), [view(c) for view in VIEWS.values() for c in cards])
    record_waste(data_dir(), map(whole_pool, cards))
    previous = previous_week(data_dir(), displayed)
    deadlines = prior_deadlines(data_dir(), at)
    # Both halves of a Claude week have the clock of the whole. A half that nobody uses can't tell whether it ever ran.
    deadlines |= {(s, quota, split): deadlines.get((s, "seven_day", False)) for s in CLAUDE_LOGINS
                  for quota, split in (("seven_day", True), ("Fable weekly", False))}
    try:
        active = active_services()
    except Exception:
        # The numbers come from other logins. All that is missing is which accounts are in use.
        traceback.print_exc()
        active = set()
    return html_page(cards, at=at, fetched=fetched, history=history, deadlines=deadlines, active=active, previous=previous,
                     waste=wasted(data_dir()))


def packet(cards):
    """Export visible usage only. Never serialize the underlying Card or Window."""
    def quota(w):
        return [w.used_pct, w.resets_at.timestamp() if w.resets_at else None, w.duration_s]

    rows = []
    for card in map(dashboard_card, cards):
        for w in visible_windows(card):
            label, color = bar_meta(card, w.name)
            # Claude names a personal account's organization after its owner's email address.
            assert "@" not in label, label
            short = burst_for(card, w)
            rows.append(dict(label=label, color=color, observed=card.as_of.timestamp(),
                             quota=quota(w), lost=w.lost_pct, fable_limit=w.fable_limit, allowed=card.allowed,
                             places=PCT_PLACES.get(card.service, 0),
                             burst=quota(short) if short and short is not w else None,
                             # The page doesn't show these two. The order of its rows depends on them. A lone short limit
                             # has a row of its own, because its group has no longer limit.
                             lone=w.burst, expiries=[t.timestamp() for t in card.benefits.expiries]))
    return json.dumps(rows, allow_nan=False, separators=(",", ":")).encode()


# The fetch time of a service the server has never read: older than any reading.
NEVER = dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def merged(last, card, patient=False):
    """What to show of a service once `card` has been read after `last`. `patient`: nobody asked for this very read, so it's
    soon enough if the next poll mends a failure."""
    if card.error:
        # The last reading and its time stay. The error shows once no patience is left.
        patience = max(0, last.patience - 1) if patient and card.sign_in is None else 0
        return dataclasses.replace(last, error=card.error, sign_in=card.sign_in, patience=patience)
    resets = {w.name: w.resets_at for w in last.windows}

    def steady(w):
        """An alarm belongs to one reset time, so the first one read stays."""
        first = resets.get(w.name)
        same = None not in (first, w.resets_at) and abs(diff_s(first, w.resets_at)) < SAME_RESET_S
        return dataclasses.replace(w, resets_at=first) if same else w
    return dataclasses.replace(card, windows=list(map(steady, card.windows)), patience=PATIENCE)


def redraw(cards, fetched):
    """Draw the page from the server's readings and their fetch times, both keyed by service. Returns the readings as
    drawn, for the next time, and the page."""
    cards = {service: renewed(card) for service, card in cards.items()}
    return cards, draw_dashboard(list(cards.values()), fetched=fetched).encode()


LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")


def request_handler(snapshot):
    # A save of this file starts it without settings. `snapshot` outlives that, and has them.
    if vars(snapshot).setdefault("settings", SETTINGS) and not SETTINGS:
        apply_settings(snapshot.settings)
    # Set once a browser has told the server its settings.
    settled = vars(snapshot).setdefault("settled", threading.Event())
    read = readers()
    every = list(read)
    folder = os.path.dirname(SOURCE)
    # Each GET route: its content type, and what returns its bytes.
    gets = {
        "/": ("text/html; charset=utf-8", lambda: snapshot.page),
        "/revision": ("text/plain", lambda: snapshot.handler.revision),
        "/favicon.svg": ("image/svg+xml", Path(folder, "favicon.svg").read_bytes),
        "/preview.png": ("image/png", Path(folder, "preview.png").read_bytes),
    }
    moving = vars(snapshot).setdefault("switching", threading.Lock())

    def settle(text):
        """Go by the settings that a browser sent. As after a save of this file, that takes a fresh copy of the code. So each
        copy has the same settings for as long as it runs, and nothing changes if anything is wrong with the new ones."""
        with snapshot.lock:
            saved = runpy.run_path(SOURCE)
            saved["apply_settings"](text)
            fresh = saved["request_handler"](snapshot)
            # A new account has a row at once, though nothing to show in it yet.
            cards = {s: Card(s, [], now()) for s in saved["readers"]()} | snapshot.cards
            # What failed counts as never read, so it's due at once. This change may have corrected its entry.
            fresh.publish(cards, {s: NEVER if card.error else snapshot.fetched.get(s, NEVER) for s, card in cards.items()})
            snapshot.settings, snapshot.handler = text, fresh
        settled.set()

    # Each POST route: what it changes, and the services it then rereads. A switch rereads none. It moves logins,
    # and the redraw moves the highlight. Other settings reread none either. A new account is due with the next poll.
    # A sign-in renews one of the dashboard's own logins, without a lock, because it takes the human a minute.
    plans = {refresh_path(s): (lambda: None, [s]) for s in every}
    plans |= {"/poll": (lambda: None, every), "/settings": (settle, [])}
    plans |= {"/duet": (set_duet, [s]) for s in every if s == "Claude Duet"}
    plans |= {switch_path(s): (functools.partial(switch_login, s, moving), []) for s in (*CLAUDE_LOGINS, *CODEX_LOGINS)}
    plans |= {sign_in_path(s): (lambda made=made, login=login: made(login).run(), [s])
              for made, logins in ((claude_sign_in, CLAUDE_LOGINS), (codex_sign_in, CODEX_LOGINS)) for s, login in logins.items()}
    # Each POST route that takes a body: the most bytes it takes, and what makes the change's arguments of them.
    bodies = {"/duet": (64, parse_duet_input), "/settings": (65536, lambda text: [text])}
    # Coalesce concurrent polls, but let row requests run during a poll.
    sweep = vars(snapshot).setdefault("sweep", threading.Lock())
    published = vars(snapshot).setdefault("published", {})
    # A login's CLI can rotate credentials. Serialize only readers using that same login.
    locks = vars(snapshot).setdefault("read_locks", {})
    for service in every:
        locks.setdefault(service, threading.Lock())

    class Handler(http.server.BaseHTTPRequestHandler):
        revision = edition().encode()
        packet = staticmethod(packet)

        def log_message(self, *args):
            pass

        def _allow_host(self):
            hosts = self.headers.get_all("Host")
            if hosts is not None and (len(hosts) != 1 or not LOOPBACK_HOST_RE.fullmatch(hosts[0].strip().lower())):
                self.send_error(403)
                return False
            return True

        def _send(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._allow_host():
                return
            if self.path not in gets:
                self.send_error(404)
                return
            content_type, read_body = gets[self.path]
            self._send(200, content_type, read_body())

        def do_POST(self):
            if not self._allow_host():
                return
            if self.path not in plans:
                self.send_error(404)
                return
            if self.headers.get("X-Refresh") != "1":
                self.send_error(403)
                return
            args = ()
            if self.path in bodies:
                most, parse = bodies[self.path]
                try:
                    cls = self.headers.get_all("Content-Length") or []
                    assert len(cls) == 1 and re.fullmatch(r"[0-9]+", cls[0].strip())
                    n = int(cls[0].strip())
                    assert 0 < n <= most
                    raw = self.rfile.read(n)
                    assert len(raw) == n
                    args = parse(raw.decode("utf-8"))
                except (AssertionError, ValueError, OverflowError):
                    self.send_error(400)
                    return
            try:
                with sweep if plans[self.path][1] is every else contextlib.nullcontext():
                    # A save can replace the handler while this connection waits for its request.
                    snapshot.handler.update(self.path, args)
            except Exception as e:
                traceback.print_exc()
                self._send(500, "text/plain; charset=utf-8", f"{type(e).__name__}: {e}".encode())
                return
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        @staticmethod
        def update(path, args):
            change, services = plans[path]
            change(*args)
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
                # Another request may have already published a newer read while this poll was running. And what was read by old
                # settings doesn't count. The new ones may correct them.
                for s in services:
                    if published.get(s, -1) > order[s] or snapshot.settings != SETTINGS:
                        del cards[s], fetched[s], order[s]
                cards = {s: merged(snapshot.cards.get(s, card), card, patient=services is every) for s, card in cards.items()}
                snapshot.handler.publish(snapshot.cards | cards, snapshot.fetched | fetched)
                published.update(order)

        @staticmethod
        def publish(cards, fetched):
            # An account can leave the settings while the server runs. Its old reading would look overdue forever.
            cards, fetched = ({s: v for s, v in kept.items() if s in read} for kept in (cards, fetched))
            # Readings that can't be drawn don't replace those in memory.
            (snapshot.cards, snapshot.page), snapshot.fetched = redraw(cards, fetched), fetched

    return Handler
