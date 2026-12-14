#!/usr/bin/env python3
"""Usage dashboard for Claude Duet, Claude plan, OpenAI Codex, Antigravity, and GitHub Copilot.

    python3 usage_dashboard.py   # fetch all five, open http://127.0.0.1:8765/, serve refresh/Duet edits
    python3 -W error quals.py    # run the quals

Standard library only, Python 3.11+. Zero command-line parameters. Reads each CLI's existing login;
embeds no secrets. Each service gets one source and no fallback. A failure shows as an error row for
that service, and the exit code is 1 if any service had an error on startup.

Jargon:
  card    = one service's fetch result: its windows, notes, error, and as-of time.
  window  = one usage limit with optional reset time, duration, and sub-bars (e.g. Claude seven_day).
  burst   = short-term nested throttle cap (e.g. 5h inside 7d); excluded from waste-priority ranking.
  as-of   = when the service's numbers were true: fetch/snapshot time for live sources, entry time for Duet.
  gap     = ideal_pct - used_pct; positive means behind the "now" tick (tokens at risk of going to waste).
  pace    = percent needed per day and its multiple of the normal rate over the full window.
"""
import contextlib
import dataclasses
import datetime as dt
import decimal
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
import webbrowser
from zoneinfo import ZoneInfo

assert sys.version_info >= (3, 11), "needs Python 3.11+ (for datetime.fromisoformat on ISO 8601 with Z)"

TZ = ZoneInfo("America/Los_Angeles")
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CODEX_TIMEOUT_S = 25
CLI_TIMEOUT_S = 25
CLAUDE_WINDOW_S = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
AGY_WINDOW_S = {"5h": 5 * 3600, "weekly": 7 * 86400}
THIN = "\u2009"
STALE_S = 900
POLL_S = 5 * 60
DEFAULT_PORT = 8765

# All LLM-authored words shown to a reader, in one place (SPOT). Exact strings specified
# by the human (model labels, "Resets in ...", "Fetched ... ago") and raw API field names aren't here.
L = {
    # TODO: "{pct} left", as in "99.4% left"
    "left": "{pct} reliquum",
    # TODO: "resets {when} ({countdown})"
    "resets": "renovatur {when} ({countdown})",
    # TODO: "reset time unknown"
    "reset_unknown": "renovatio ignota",
    # TODO: countdown to a future time, "in {d}d {h}h {m}m"
    "in": "post {d}d {h}h {m}m",
    # TODO: countdown for a time already past, "already passed"
    "past": "iam praeteriit",
    # TODO: "data as of {when}"
    "as_of": "notitiae ex {when}",
    # TODO: relative age under 1 minute, "just now"
    "age_now": "modo",
    # TODO: relative age in minutes, "{m}m ago"
    "age_m": "abhinc {m}m",
    # TODO: relative age in hours and minutes, "{h}h {m}m ago"
    "age_h": "abhinc {h}h {m}m",
    # TODO: relative age in days and hours, "{d}d {h}h ago"
    "age_d": "abhinc {d}d {h}h",
    # TODO: error timestamp prefix, "Checked "
    "checked": "Inspectum ",
    # TODO: short error label, "ERR"
    "err": "ERR",
    # TODO: label for a source the provider documents, "official"
    "official": "officialis",
    # TODO: label for an undocumented source that can break without notice, "unofficial"
    "unofficial": "non officialis",
    # TODO: label for a number the user types in by hand, "manual"
    "manual": "manu",
    # TODO: main sorted bars heading in CLI text_report, "Prioritize (furthest behind 'now' first)"
    "priority_title": "Prioritas (periculum iacturae)",
    # TODO: footnote on burst caps in CLI text_report, "Short burst caps (5h) are throttle gauges, excluded from waste order."
    "burst_note": "Limites breves (5h) sunt mensurae celeritatis, non in ordine iacturae.",
    # TODO: label for unrankable windows (no reset window), "unranked (no reset window)"
    "unranked": "sine ordine (nulla renovatio)",
    # TODO: label for 100%-spent quota, "EXHAUSTED (0% left)"
    "exhausted": "EXHAUSTUM (0% reliquum)",
    # TODO: behind linear pace (waste risk), "{gap:.1f}% behind pace"
    "behind": "{gap:.1f}% post cursum",
    # TODO: ahead of linear pace while still having remaining quota, "{gap:.1f}% ahead of pace"
    "ahead": "{gap:.1f}% ante cursum",
    # TODO: ideal linear usage at current time, "ideal {pct:.1f}%"
    "ideal": "recta {pct:.1f}%",
    # TODO: required daily burn rate and pace multiple, "need {rate:.1f}%/d ({mult:.1f}x)"
    "pace_rate": "opus {rate:.1f}%/d ({mult:.1f}×)",
    # TODO: disabled status for Claude extra_usage, "off"
    "off": "inactivum",
    # TODO: Fable share of weekly limit, "{used:g}% of weekly (up to {cap:g}%)"
    "scoped_share": "{used:g}% hebdomadis (usque ad {cap:g}%)",
    # TODO: Fable quota used by other models, for the hatched part of the bar.
    "lost": "Cetera exemplaria {pct} partis Fable consumpserunt.",
    # TODO: total Claude usage as a percentage of the shared weekly quota.
    "weekly_total": "Claude · {total:g}% hebdomadis",
    # TODO: the weekly total and the Fable allowance must describe a shared 50/50 budget.
    "bad_split": "Fable dimidiam partem limitis hebdomadalis habere debet.",
    # TODO: Copilot remaining count, "{rem} / {total} remaining"
    "rem_of": "{rem} / {total} reliquum",
    # TODO: Duet's one window, "weekly credit"
    "duet_window": "creditum hebdomadale",
    # TODO: "${used} of ${limit}" for Duet dollars
    "dollars": "${used:,.2f} ex ${limit:,.0f}",
    # TODO: error when the Duet file doesn't exist yet:
    # "No number yet. Click — on the Claude Duet row to enter USED/LIMIT."
    "duet_missing": "Nullus numerus adhuc. Preme — in linea Claude Duet ut CONSUMPTUM/LIMES scribas.",
    # TODO: error when Duet input or duet.json has negative used or non-positive limit:
    # "Invalid Duet numbers (need used >= 0 and limit > 0): {used}, {limit}"
    "duet_bad_numbers": "Numeri Duet vitiosi (consumptum >= 0, limes > 0): {used}, {limit}",
    # TODO: error when no Claude Code login is found at {where}
    "claude_no_login": "Nulla tessera Claude Code inventa: {where}",
    # TODO: error when the `codex` program isn't on PATH
    "codex_missing": "Programma `codex` in PATH non inventum.",
    # TODO: error when codex app-server sends nothing in time
    "codex_timeout": "codex app-server non respondit intra {s} secundas.",
    # TODO: error when codex app-server exits before replying
    "codex_eof": "codex app-server sine responso exiit.",
    # TODO: error when the `agy` program isn't found on PATH or ~/.gemini/bin
    "agy_missing": "Programma `agy` non inventum.",
    # TODO: error when the `gh` program isn't on PATH
    "gh_missing": "Programma `gh` in PATH non inventum.",
    # TODO: accessible label on refresh button, "Refresh"
    "refresh_aria": "Renova",
    # TODO: accessible label on Claude Duet value button, "Edit"
    "duet_aria": "Muta",
    # TODO: accessible label on Claude Duet inline input, "Credit used / limit"
    "duet_input_aria": "Creditum consumptum / limes",
    # TODO: error when CLI arguments are passed, "No command-line arguments accepted; run: python3 usage_dashboard.py"
    "no_cli_args": "Nulla argumenta admittuntur; curre: python3 usage_dashboard.py",
    # TODO: startup message when serving locally: "Serving at {url}"
    "serving": "Serviens ad {url}",
    # TODO: confirmation after writing the HTML page, "Wrote {path}"
    "wrote": "Scriptum: {path}",
}

# Exact display names and color tokens for each quota bar in the HTML UI (SPOT).
BAR_META = {
    ("Claude plan", "Fable weekly"): ("Claude Fable", "--c-orange"),
    ("Claude plan", "seven_day"): ("Claude non-Fable", "--c-pink"),
    ("OpenAI Codex", "168h"): ("Codex", "--c-blue"),
    ("Antigravity", "Gemini Models weekly"): ("Gemini", "--c-green"),
    ("Antigravity", "Claude and GPT models weekly"): ("Antigravity Opus/GPT", "--c-purple"),
    ("Claude Duet", L["duet_window"]): ("Claude Duet", "--c-yellow"),
    ("GitHub Copilot", "premium_interactions"): ("Copilot", "--c-teal"),
}


@dataclasses.dataclass
class Window:
    name: str
    used_pct: float | None  # None = the service didn't say; drawn grayed out
    resets_at: dt.datetime | None
    detail: str = ""
    duration_s: float | None = None
    burst: bool = False
    subbars: list = dataclasses.field(default_factory=list)
    edit_value: str = ""
    lost_pct: float = 0.0  # Fable budget taken by other models, separate from actual Fable usage
    budget_hint: str = ""

    @property
    def exhausted(self):
        return self.used_pct is not None and self.used_pct + self.lost_pct >= 100.0


@dataclasses.dataclass
class Card:
    service: str
    source: str
    kind: str  # key into L: official | unofficial | manual
    windows: list
    notes: list
    error: str | None
    as_of: dt.datetime = dataclasses.field(default_factory=lambda: now())


@dataclasses.dataclass
class PriorityRow:
    card: Card
    window: Window
    ideal: float
    pace: tuple[float, float] | None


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


def opt_dict(val, name):
    assert val is None or isinstance(val, dict), f"{name} not a dict: {val!r}"
    return {} if val is None else val


def num(x):
    assert isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x), f"not a number: {x!r}"
    return float(x)


def epoch(seconds):
    return dt.datetime.fromtimestamp(num(seconds), dt.timezone.utc)


def clamp(p, lo=0.0, hi=100.0):
    return min(max(p, lo), hi)


def diff_s(a, b):
    """Real elapsed seconds (a - b) in UTC, avoiding PEP 495 DST wall-clock drift."""
    return (a.astimezone(dt.timezone.utc) - b.astimezone(dt.timezone.utc)).total_seconds()


def local(t):
    return t.astimezone(TZ).strftime("%a %b %-d, %-I:%M %p %Z")


def countdown(t, at=None):
    s = math.floor(diff_s(t, now() if at is None else at))
    return L["past"] if s < 0 else L["in"].format(d=s // 86400, h=s % 86400 // 3600, m=s % 3600 // 60)


def format_age(seconds):
    s = max(0, int(seconds))
    if s < 60:
        return L["age_now"]
    if s < 3600:
        return L["age_m"].format(m=s // 60)
    if s < 86400:
        return L["age_h"].format(h=s // 3600, m=s % 3600 // 60)
    return L["age_d"].format(d=s // 86400, h=s % 86400 // 3600)


def format_hms(seconds):
    """Duration as d/h/m/s separated by thin spaces (\\u2009), keeping lower units after the leading unit."""
    s = max(0, math.floor(seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    parts = ((d, "d"), (h, "h"), (m, "m"), (sec, "s"))
    for i, (v, _) in enumerate(parts):
        if v or i == 3:
            return THIN.join(f"{val}{unit}" for val, unit in parts[i:])


def used_1dp(p):
    """1-decimal used percent that never rounds a non-exhausted (<100%) value up to 100.0."""
    r = round(p, 1) + 0.0
    return min(r, 99.9) if p < 100.0 else r


def format_pct(p):
    """Exact percentage rounded to 1 decimal, stripping '.0' and avoiding '-0%' or false '100%'."""
    return f"{used_1dp(p):.1f}".removesuffix(".0") + "%"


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


def make_card(service, source, kind, read):
    """The one place errors are caught: whatever `read` raises becomes the card's error banner."""
    try:
        windows, notes, *as_of = read()
        return Card(service, source, kind, windows, notes, None, *as_of)
    except Exception as e:
        return Card(service, source, kind, [], [], f"{type(e).__name__}: {e}", now())


def token_str(tok, msg):
    assert isinstance(tok, str) and tok, msg
    return tok


# ------------------------------------------------------------------ Claude plan (unofficial)

def claude_token():
    """Claude Code keeps its login in the macOS Keychain, elsewhere in ~/.claude/.credentials.json."""
    if platform.system() == "Darwin":
        where = "Keychain: Claude Code-credentials"
        r = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                           capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, L["claude_no_login"].format(where=where)
        return token_str(json.loads(r.stdout)["claudeAiOauth"]["accessToken"], L["claude_no_login"].format(where=where))
    path = home(".claude", ".credentials.json")
    assert os.path.exists(path), L["claude_no_login"].format(where=path)
    return token_str(read_json(path)["claudeAiOauth"]["accessToken"], L["claude_no_login"].format(where=path))


def format_extra_usage(eu):
    if not isinstance(eu, dict):
        return f"extra_usage: {json.dumps(eu)}"
    if eu.get("is_enabled") is False:
        return f"extra_usage: {L['off']}"
    if (eu.get("is_enabled") is True and eu.get("used_credits") is not None
            and eu.get("monthly_limit") is not None and eu.get("utilization") is not None):
        util = num(eu["utilization"])
        used_raw, lim_raw = num(eu["used_credits"]), num(eu["monthly_limit"])
        dp = eu.get("decimal_places")
        if dp is not None:
            assert type(dp) is int and dp >= 0, f"decimal_places not a non-negative int: {dp!r}"
            scale = 10 ** dp
            cur = f"{eu['currency']} " if eu.get("currency") else ""
            return f"extra_usage: {cur}{used_raw / scale:,.{dp}f} / {lim_raw / scale:,.{dp}f} ({util:.1f}%)"
        return f"extra_usage: {used_raw} / {lim_raw} ({util:.1f}%)"
    return f"extra_usage: {json.dumps(eu)}"


def parse_claude(d):
    bd = d.get("seven_day_breakdown")
    assert bd is None or isinstance(bd, dict), f"seven_day_breakdown not a dict: {bd!r}"
    bd_detail, bd_subbars, bd_start = "", [], None
    if bd is not None:
        assert isinstance(bd["rows"], list), f"seven_day_breakdown.rows not a list: {bd['rows']!r}"
        bd_subbars = []
        for r in bd["rows"]:
            assert isinstance(r["display_name"], str), f"display_name not a str: {r['display_name']!r}"
            bd_subbars.append((r["display_name"], num(r["percent_of_limit"])))
        bd_detail = ", ".join(f"{name} {val:g}%" for name, val in bd_subbars)
        bd_start = opt_iso(bd.get("window_started_at"))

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
            detail = bd_detail if k == "seven_day" else ""
            subs = bd_subbars if k == "seven_day" else []
            windows.append(Window(k, num(v["utilization"]), resets, detail,
                                  duration_s=dur, burst=(k == "five_hour"), subbars=subs))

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
            detail = "" if sh is None else L["scoped_share"].format(
                used=num(sh["used_percent_of_weekly"]), cap=num(sh["allowance_percent_of_weekly"]))
            dur = 7 * 86400 if x["group"] == "weekly" else None
            name = f"{x['scope']['model']['display_name']} {x['group']}"
            if name == "Fable weekly":
                assert any(w.name == "seven_day" for w in windows), L["bad_split"]
                assert sh is None or sh["allowance_percent_of_weekly"] == 50, L["bad_split"]
            windows.append(Window(name, num(x["percent"]), opt_iso(x["resets_at"]), detail, duration_s=dur))

    return windows, [format_extra_usage(d.get("extra_usage"))]


def claude_card():
    def read():
        token = claude_token()
        return parse_claude(fetch_json(CLAUDE_USAGE_URL, {
            "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json", "User-Agent": "usage-dashboard"}))
    return make_card("Claude plan", "api.anthropic.com/api/oauth/usage", "unofficial", read)


def dashboard_card(card):
    """Split Claude's weekly pool for the dashboard. Keep the provider's windows intact for the CLI."""
    if card.service != "Claude plan":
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
            lines.append(f"{label} · {w.used_pct / 2:g}% ÷ 50% → {format_pct(w.used_pct)}")
        other.budget_hint = fable.budget_hint = "\n".join(lines)
    return dataclasses.replace(card, windows=list(windows.values()))


# ------------------------------------------------------------------ Codex (official app-server)

def codex_rate_limits():
    """Ask `codex app-server` (JSON-RPC over stdio, one JSON object per line) for account/rateLimits/read."""
    exe = shutil.which("codex")
    assert exe, L["codex_missing"]
    p = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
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
                assert "error" not in msg, f"codex app-server: {msg['error']}"
                return msg["result"]

    try:
        send({"id": 0, "method": "initialize",
              "params": {"clientInfo": {"name": "usage_dashboard", "title": None, "version": "1"}}})
        reply(0)
        send({"method": "initialized"})
        send({"id": 1, "method": "account/rateLimits/read"})
        return reply(1)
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
    credits = opt_dict(s["credits"], "credits")
    reset_credits = opt_dict(r["rateLimitResetCredits"], "rateLimitResetCredits")
    notes = [f"planType: {s['planType']}",
             f"credits.balance: {credits.get('balance')}",
             f"ordinaryUsageAllowed: {r['ordinaryUsageAllowed']}",
             f"rateLimitResetCredits.availableCount: {reset_credits.get('availableCount')}"]
    return windows, notes


def codex_card():
    return make_card("OpenAI Codex", "codex app-server: account/rateLimits/read", "official",
                     lambda: parse_codex(codex_rate_limits()))


# ------------------------------------------------------------------ Antigravity (official agy CLI)

def agy_usage():
    search_path = os.pathsep.join(filter(None, [os.environ.get("PATH"), home(".gemini", "bin")]))
    exe = shutil.which("agy", path=search_path)
    assert exe, L["agy_missing"]
    return run_cli_json([exe, "usage", "--json"])


def parse_antigravity(d):
    assert d["status"] == "SUCCESS", f"agy status: {d['status']!r}"
    windows, notes = [], []
    for g in d["command"]["data"]["groups"]:
        notes.append(f"{g['name']}: {g['description']}")
        for b in g["buckets"]:
            win_kind = b["window"]
            rem = b.get("remaining_fraction")
            used = None if rem is None else 100 * (1 - num(rem))
            windows.append(Window(f"{g['name']} {win_kind}", used, opt_iso(b.get("reset_time")),
                                  duration_s=AGY_WINDOW_S.get(win_kind), burst=(win_kind == "5h")))
    return windows, notes


def antigravity_card():
    return make_card("Antigravity", "agy usage --json", "official", lambda: parse_antigravity(agy_usage()))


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
    windows, unlimited, timestamps = [], [], []
    notes = [f"copilot_plan: {d.get('copilot_plan')}", f"access_type_sku: {d.get('access_type_sku')}"]
    for k, s in d["quota_snapshots"].items():
        assert isinstance(s["unlimited"], bool), f"unlimited not a bool: {s['unlimited']!r}"
        if s["unlimited"]:
            unlimited.append(k)
        else:
            used = 100 - num(s["percent_remaining"])
            ent, rem = num(s["entitlement"]), num(s["remaining"])
            detail = L["rem_of"].format(rem=f"{rem:,.0f}", total=f"{ent:,.0f}")
            windows.append(Window(k, used, reset_at, detail, duration_s=dur_s, burst=False))
            notes.append(f"{k}.credits_used: {s.get('credits_used')}")
            ts = opt_iso(s.get("timestamp_utc"))
            if ts is not None:
                timestamps.append(ts)
    notes.append(f"unlimited: {', '.join(unlimited)}")
    return (windows, notes, max(timestamps)) if timestamps else (windows, notes)


def copilot_card():
    return make_card("GitHub Copilot", "gh api copilot_internal/user", "unofficial",
                     lambda: parse_copilot(copilot_usage()))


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
        w = Window(L["duet_window"], 100 * used / limit, None,
                   L["dollars"].format(used=used, limit=limit), edit_value=format_duet_edit(used, limit))
        return [w], [], iso(d["updated"])
    return make_card("Claude Duet", duet_path(), "manual", read)


def readers():
    return {"Claude Duet": duet_card, "Claude plan": claude_card, "OpenAI Codex": codex_card,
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
    if w.resets_at is None or w.duration_s is None:
        return None
    assert w.duration_s > 0, f"duration_s must be positive: {w.duration_s!r}"
    return clamp(100.0 * (1.0 - diff_s(w.resets_at, at) / w.duration_s))


def required_pace(w, at):
    """Return (daily_pct_needed, pace_multiplier) to finish remaining quota before reset, or None."""
    if w.used_pct is None or w.resets_at is None or w.duration_s is None:
        return None
    assert w.duration_s > 0, f"duration_s must be positive: {w.duration_s!r}"
    left = 100.0 - (w.used_pct + w.lost_pct)
    seconds_left = diff_s(w.resets_at, at)
    if left <= 0 or seconds_left <= 0:
        return None
    return left * 86400 / seconds_left, left * w.duration_s / (100 * seconds_left)


def priority_rows(cards, at=None):
    at = now() if at is None else at
    ranked, unranked = [], []
    for c in cards:
        for w in c.windows:
            if w.burst:
                continue
            ideal = ideal_pct(w, at)
            if w.used_pct is None or ideal is None:
                unranked.append((c, w))
            else:
                ranked.append(PriorityRow(c, w, ideal, required_pace(w, at)))
    # Compare the fraction left to spend with the fraction of time left, across window lengths.
    ranked.sort(key=lambda r: (-r.pace[1] if r.pace else 0.0, r.window.resets_at.astimezone(dt.timezone.utc)))
    return ranked, unranked


# ------------------------------------------------------------------ output

def worst(card):
    """Highest used percent on the card, as text; '?' if none is known."""
    known = [w.used_pct for w in card.windows if w.used_pct is not None]
    if not known:
        return "?"
    m = max(known)
    r = round(m) + 0
    return f"{min(r, 99) if m < 100.0 else r}%"


def reset_text(w, at=None):
    return L["reset_unknown"] if w.resets_at is None else \
        L["resets"].format(when=local(w.resets_at), countdown=countdown(w.resets_at, at))


def left_pct(used_pct):
    """Remaining percent rounded consistently with 1-decimal used_pct so displayed used + left == 100.0%."""
    return max(0.0, 100.0 - used_1dp(used_pct))


def pace_status(used_pct, ideal):
    """Return (text, css_class) with exact 1-decimal arithmetic consistency; on-pace (0.0%) is safe."""
    if used_pct >= 100.0:
        return L["exhausted"], "exhausted"
    gap = round(ideal, 1) - used_1dp(used_pct)
    return (L["behind"].format(gap=gap), "gap-pos") if gap > 0 else (L["ahead"].format(gap=abs(gap)), "gap-neg")


def text_report(cards, at=None):
    at = now() if at is None else at
    lines = ["  ".join(f"{c.service} {L['err'] if c.error else worst(c)}" for c in cards), ""]
    ranked, unranked = priority_rows(cards, at)
    lines.append(L["priority_title"])
    for i, r in enumerate(ranked, 1):
        p_txt, _ = pace_status(r.window.used_pct, r.ideal)
        left = left_pct(r.window.used_pct)
        rp = r.pace
        r_txt = "" if rp is None else f", {L['pace_rate'].format(rate=rp[0], mult=rp[1])}"
        lines.append(
            f"  {i}. {r.card.service} · {r.window.name:<30} {used_1dp(r.window.used_pct):5.1f}% "
            f"({L['left'].format(pct=f'{left:.1f}%')}, {L['ideal'].format(pct=r.ideal)}, {p_txt}{r_txt})  "
            f"{reset_text(r.window, at)}"
        )
    for c, w in unranked:
        u = "?" if w.used_pct is None else f"{used_1dp(w.used_pct):5.1f}%"
        lines.append(f"  -  {c.service} · {w.name:<30} {u}  [{L['unranked']}]")
    for c in cards:
        if c.error:
            lines.append(f"  !  {c.service}  [{L['err']}]")
    lines += [f"  ({L['burst_note']})", ""]
    for c in cards:
        age = format_age(diff_s(at, c.as_of))
        when_lbl = f"{L['checked']}{age} · {local(c.as_of)}" if c.error else f"{age} · {L['as_of'].format(when=local(c.as_of))}"
        lines.append(f"{c.service}  [{L[c.kind]}: {c.source}]  {when_lbl}")
        lines += [f"   ! {c.error}"] if c.error else []
        for w in c.windows:
            u = "?" if w.used_pct is None else f"{used_1dp(w.used_pct):.1f}%"
            ideal = None if w.burst else ideal_pct(w, at)
            pinfo = "" if (ideal is None or w.used_pct is None) else \
                f" [{L['ideal'].format(pct=ideal)}, {pace_status(w.used_pct, ideal)[0]}]"
            det = f" · {w.detail}" if w.detail else ""
            lines.append(f"   {w.name:<30} {u:>6}{pinfo}   {reset_text(w, at)}{det}")
        lines += [f"   - {n}" for n in c.notes]
        lines.append("")
    return "\n".join(lines)


def bar_meta(card, win_name):
    key = card.service, win_name
    label, color = BAR_META.get(key, (win_name, "--text-muted"))
    if key == ("Claude plan", "seven_day") and not any(w.name == "Fable weekly" for w in card.windows):
        label = "Claude"
    return label, color


def error_bars(service):
    return [meta for (svc, _), meta in BAR_META.items() if svc == service] or [(service, "--text-muted")]


def html_page(cards, at=None, fetched_at=None):
    e = html.escape
    at = now() if at is None else at
    fetched_at = at if fetched_at is None else fetched_at
    ranked, unranked = priority_rows(map(dashboard_card, cards), at)

    def refresh_button(path, label=""):
        aria = f'{L["refresh_aria"]} {label}'.strip()
        return (f'<button type="button" class="refresh-btn" data-refresh="{e(path)}" aria-label="{e(aria)}">'
                '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" '
                'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M19.08 15.15A7.75 7.75 0 1 1 18.57 7.89"/>'
                '<polyline points="18.57 3.29 18.57 7.89 13.97 7.89"/></svg></button>')

    def render_row(card, label, color_var, w, pace=None):
        used_pct = w.used_pct
        is_error = used_pct is None
        cls = "row is-error" if is_error else ("row is-exhausted" if w.exhausted else "row")
        err_attr = f' data-error="{e(card.error)}"' if card.error else ""
        reset_el = ("" if is_error or w.resets_at is None else
                    f'<span class="reset" data-resets-at="{int(w.resets_at.timestamp() * 1000)}" '
                    f'title="{e(local(w.resets_at))}">'
                    f'{e(f"Resets in {format_hms(diff_s(w.resets_at, at))}")}</span>')
        fill_el = "" if is_error else f'<div class="fill" style="width:{clamp(used_1dp(used_pct)):.1f}%"></div>'
        lost_title = f' title="{e(L["lost"].format(pct=format_pct(w.lost_pct)))}"' if w.lost_pct else ""
        # TODO: required pace relative to normal and the percentage to use per day.
        pace_title = f' title="{pace[1]:.2f}× · {pace[0]:.1f}%/d"' if pace else ""
        ideal = ideal_pct(w, card.as_of)
        now_el = ("" if is_error or ideal is None else
                  f'<div class="now" style="left:{ideal}%"></div>'
                  f'<div class="ghost" data-reset-ms="{int(w.resets_at.timestamp() * 1000)}" '
                  f'data-duration-ms="{int(w.duration_s * 1000)}"></div>')
        pct_txt = "—" if is_error else format_pct(used_pct)
        hint = e(w.budget_hint).replace("\n", "&#10;")
        duet_aria = f"{pct_txt}, {L['duet_aria']}"
        pct_el = (
            f'<button type="button" class="pct duet-btn" data-duet="{e(w.edit_value)}" '
            f'data-input-aria="{e(L["duet_input_aria"])}" aria-label="{e(duet_aria)}">{e(pct_txt)}</button>'
            if label == "Claude Duet" else f'<span class="pct">{e(pct_txt)}</span>'
        )
        return (
            f'<div class="{cls}" style="--accent: var({color_var})"{err_attr}>'
            f'<div class="row-head">'
            f'<span class="name" title="{hint}"><span class="dot" aria-hidden="true"></span>{e(label)}</span>'
            f'{reset_el}<span class="status">'
            f'<time class="age" data-as-of="{int(card.as_of.timestamp() * 1000)}" title="{e(local(card.as_of))}">'
            f'{format_hms(diff_s(at, card.as_of))}</time>'
            f'{refresh_button(refresh_path(card.service), label)}</span></div>'
            f'<div class="row-meter"{pace_title}><div class="track"><div class="clip" style="--lost:{w.lost_pct:.1f}%"{lost_title}>'
            f'{fill_el}</div>{now_el}</div>'
            f'{pct_el}</div></div>'
        )

    rows_html = []
    for r in ranked:
        label, color_var = bar_meta(r.card, r.window.name)
        rows_html.append(render_row(r.card, label, color_var, r.window, r.pace))
    for c, w in unranked:
        label, color_var = bar_meta(c, w.name)
        rows_html.append(render_row(c, label, color_var, w))
    for c in cards:
        if c.error:
            for label, color_var in error_bars(c.service):
                rows_html.append(render_row(c, label, color_var, Window(label, None, None)))

    fetched_ms = int(fetched_at.timestamp() * 1000)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>quotidian</title><style>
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
  --c-orange: #E85D1A;
  --c-pink: #DC3B7A;
  --c-blue: #2570E8;
  --c-green: #1A9955;
  --c-purple: #7B50E3;
  --c-yellow: #B57E00;
  --c-teal: #0E949A;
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
    --c-orange: #F27030;
    --c-pink: #EB5890;
    --c-blue: #4A8FF7;
    --c-green: #2EC272;
    --c-purple: #9A74FA;
    --c-yellow: #F0BA24;
    --c-teal: #24B8BF;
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
  max-width: 680px;
  margin: 0 auto;
  padding: clamp(40px, 9vh, 96px) clamp(20px, 5vw, 36px) 48px;
}}
.rows {{
  display: flex;
  flex-direction: column;
  gap: 22px;
}}
.row-head {{
  display: grid;
  grid-template-columns: 1fr auto minmax(8ch, max-content);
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
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 6ch;
  gap: 14px;
  align-items: center;
  font-size: 14px;
}}
.track {{
  position: relative;
  height: 14px;
  width: 100%;
}}
.clip {{
  position: relative;
  height: 100%;
  width: 100%;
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
  text-align: right;
  font-size: 14px;
  font-weight: 500;
  line-height: 1;
  color: var(--text);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  white-space: nowrap;
}}
.duet-btn {{
  justify-self: end;
  font-family: inherit;
  padding: 3px 5px;
  margin: -4px -6px;
  border: 1px solid transparent;
  border-radius: 5px;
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
  right: -6px;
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
.row.is-exhausted .name, .row.is-exhausted .pct {{ color: var(--text-muted); }}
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
footer.status {{ margin-top: 24px; }}
.row-head .status {{
  grid-column: 3;
  align-self: center;
  height: 18px;
}}
.age, .fetched {{
  font-size: 10.5px;
  font-weight: 400;
  line-height: 1.3;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
  white-space: nowrap;
  opacity: 0.58;
}}
.status:is(:hover, :focus-within) :is(.age, .fetched) {{ opacity: 1; }}
.fetched.is-stale {{ color: var(--stale); opacity: 1; }}
@media (max-width: 520px) {{
  .row-head {{ grid-template-columns: 1fr auto; }}
  .row-head .status {{ grid-column: 2; grid-row: 1; }}
  .reset {{ grid-column: 1 / -1; margin-left: 16px; }}
}}
.refresh-btn {{
  width: 26px;
  height: 26px;
  margin-right: -6px;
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
  .age, .fetched {{ opacity: 1; }}
  .dot {{ forced-color-adjust: none; background: CanvasText; box-shadow: none; }}
  .row.is-error .dot {{ background: Canvas; box-shadow: inset 0 0 0 2px CanvasText; }}
  .clip {{ border: 1px solid CanvasText; }}
  .clip::before {{ forced-color-adjust: none; color: CanvasText; }}
  .fill {{ forced-color-adjust: none; background: CanvasText; }}
  .row.is-exhausted .fill, .row.is-exhausted .dot {{ background: GrayText; opacity: 1; }}
  .now, .row.is-exhausted .now {{ forced-color-adjust: none; background: CanvasText; box-shadow: 0 0 0 1.5px Canvas; }}
  .ghost {{ forced-color-adjust: none; background: CanvasText; }}
  .duet-input:focus {{ outline: 2px solid Highlight; outline-offset: 1px; }}
  .duet-input:disabled, .refresh-btn:disabled {{ opacity: 1; }}
  .duet-input.is-duet-error, .status.is-refresh-error .refresh-btn {{ border-style: dashed; }}
}}
</style></head><body><main class="wrap"><div class="rows">{"".join(rows_html)}</div>
<footer class="status"><span class="fetched" data-fetched-at="{fetched_ms}">Fetched {format_hms(diff_s(at, fetched_at))} ago</span>
{refresh_button("/refresh")}</footer></main>
<script>
(() => {{
  const THIN = "\\u2009";
  const STALE_S = {STALE_S};
  const POLL_MS = {POLL_S * 1000};
  const fetched = document.querySelector("[data-fetched-at]");
  const fetchedAt = Number(fetched.dataset.fetchedAt);
  let nextPoll = fetchedAt + POLL_MS;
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
      el.textContent = "Resets in " + fmtHms((Number(el.dataset.resetsAt) - now) / 1000);
    }});
    document.querySelectorAll(".ghost").forEach(el => {{
      const left = (Number(el.dataset.resetMs) - now) / Number(el.dataset.durationMs);
      el.style.left = Math.max(0, Math.min(100, 100 * (1 - left))) + "%";
    }});
    document.querySelectorAll("[data-as-of]").forEach(el => {{
      el.textContent = fmtHms((now - Number(el.dataset.asOf)) / 1000);
    }});
    const age = (now - fetchedAt) / 1000;
    fetched.textContent = "Fetched " + fmtHms(age) + " ago";
    fetched.classList.toggle("is-stale", age >= STALE_S);
    if (now >= nextPoll && !document.hidden) refresh(pollButton, "/poll");
  }}
  const pollButton = document.querySelector("footer .refresh-btn");
  function disableButtons(disabled) {{
    document.querySelectorAll("button").forEach(button => button.disabled = disabled);
  }}
  disableButtons(location.protocol === "file:");
  async function refresh(btn, path) {{
    if (btn.disabled || document.querySelector(".duet-input")) return;
    const status = btn.closest(".status");
    disableButtons(true);
    btn.classList.add("is-loading");
    status.classList.remove("is-refresh-error");
    try {{
      const res = await fetch(path, {{ method: "POST", headers: {{ "X-Refresh": "1" }} }});
      if (!res.ok) throw new Error(String(res.status));
      location.reload();
    }} catch {{
      if (btn === pollButton) nextPoll = Date.now() + POLL_MS;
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
      input.setAttribute("aria-label", duetBtn.dataset.inputAria || "");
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
          void input.offsetWidth;
          input.classList.add("is-duet-error");
          input.focus();
        }}
      }});
    }});
  }}
}})();
</script></body></html>"""


def write_dashboard(cards=None, fetched_at=None):
    cards = all_cards() if cards is None else cards
    at = max([now(), *(c.as_of for c in cards)])
    atomic_write(html_path(), html_page(cards, at=at, fetched_at=fetched_at))
    return cards, at


class DashboardServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")


def make_handler(cards=(), fetched_at=None):
    lock = threading.Lock()
    routes = {refresh_path(service): read for service, read in readers().items()}

    class Handler(http.server.BaseHTTPRequestHandler):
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
            if self.path != "/":
                self.send_error(404)
                return
            try:
                with open(html_path(), "rb") as f:
                    body = f.read()
            except FileNotFoundError:
                self.send_error(404)
                return
            except OSError:
                self.send_error(500)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            nonlocal cards, fetched_at
            if not self._allow_host():
                return
            read = routes.get(self.path)
            if read is None and self.path not in ("/refresh", "/poll", "/duet"):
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
                except (AssertionError, ValueError, UnicodeDecodeError):
                    self.send_error(400)
                    return
            try:
                with lock:
                    if duet_pair is not None:
                        set_duet(*duet_pair)
                    if read is not None:
                        # Replace the raw card so paired bars come from the same snapshot.
                        fresh = read()
                        updated = {c.service: c for c in cards}
                        assert fresh.service in updated
                        updated[fresh.service] = fresh
                        cards, _ = write_dashboard(list(updated.values()), fetched_at=fetched_at)
                    # Tabs that become visible together share the first tab's new snapshot.
                    elif self.path != "/poll" or fetched_at is None or diff_s(now(), fetched_at) >= POLL_S:
                        cards, fetched_at = write_dashboard()
            except Exception:
                self.send_error(500)
                return
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

    return Handler


def make_server(host="127.0.0.1", port=DEFAULT_PORT, *, cards=(), fetched_at=None):
    return DashboardServer((host, port), make_handler(cards, fetched_at))


def main(argv):
    assert not argv, L["no_cli_args"]
    url = f"http://127.0.0.1:{DEFAULT_PORT}/"
    cards, at = write_dashboard()
    print(text_report(cards, at))
    print(L["wrote"].format(path=html_path()))
    srv = make_server(cards=cards, fetched_at=at)
    try:
        print(L["serving"].format(url=url), flush=True)
        webbrowser.open(url)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        srv.server_close()
    return int(any(c.error for c in cards))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
