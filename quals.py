#!/usr/bin/env python3
"""Quals (see blog.beeminder.com/quals) for usage_dashboard.py. Run: python3 -W error quals.py

Each qual's docstring frames it as a bug report: replicata, expectata, resultata-if-red.
No qual touches the network or a real account: fetch_json is replaced by fixtures,
and fake `codex`, `agy`, and `gh` programs stand in for the real ones.
"""
import contextlib
import datetime as dt
import gc
import html.parser
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import usage_dashboard as ud  # noqa: E402

NON_FABLE = "Claude non-Fable"
UTC = dt.timezone.utc
# A fixed instant keeps the monthly countdown from incidentally containing "5h" (e.g. 15h).
NOW = dt.datetime(2026, 12, 14, 8, tzinfo=UTC)


def iso(hours):
    return (NOW + dt.timedelta(hours=hours)).isoformat()


def epoch(hours):
    return int((NOW + dt.timedelta(hours=hours)).timestamp())


CLAUDE_FIXTURE = {
    "five_hour": {"utilization": 31.0, "resets_at": iso(2)},
    "seven_day": {"utilization": 58.0, "resets_at": iso(70)},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False, "monthly_limit": None, "used_credits": None},
    "limits": [
        {"group": "weekly", "percent": 58, "resets_at": iso(70)},
        {"group": "weekly", "percent": 72, "resets_at": iso(70), "scope": {"model": {"display_name": "Fable"}}},
    ],
}

CODEX_FIXTURE = {
    "ordinaryUsageAllowed": True,
    "rateLimits": {
        "limitId": "codex",
        "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": epoch(3)},
        "secondary": {"usedPercent": 44, "windowDurationMins": 10080, "resetsAt": epoch(100)},
        "credits": {"hasCredits": False, "unlimited": False, "balance": "0"},
        "planType": "pro",
    },
    "rateLimitsByLimitId": None,
    "rateLimitResetCredits": {"availableCount": 1},
}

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
    "login": "dreeves",
    "access_type_sku": "monthly_subscriber_quota",
    "copilot_plan": "individual",
    "quota_reset_date_utc": COPILOT_RESET.isoformat().replace("+00:00", ".000Z"),
    "quota_snapshots": {
        "chat": {"unlimited": True, "percent_remaining": 100.0, "entitlement": 0, "remaining": 0,
                 "credits_used": 0, "timestamp_utc": NOW.isoformat()},
        "completions": {"unlimited": True, "percent_remaining": 100.0, "entitlement": 0, "remaining": 0,
                        "credits_used": 0, "timestamp_utc": NOW.isoformat()},
        "premium_interactions": {"unlimited": False, "percent_remaining": 99.4, "entitlement": 1500,
                                 "remaining": 1492, "credits_used": 7, "timestamp_utc": NOW.isoformat()},
    },
}

FAKE_CODEX = r'''#!PYTHON
import json, sys
assert sys.argv[1:] == ["app-server"], sys.argv
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        print(json.dumps({"id": m["id"], "result": {"userAgent": "fake"}}), flush=True)
    if m.get("method") == "account/rateLimits/read":
        print(json.dumps({"method": "account/rateLimits/updated", "params": {}}), flush=True)
        print(json.dumps({"id": m["id"], "result": RESULT}), flush=True)
'''

FAKE_AGY = r'''#!PYTHON
import json, sys
assert sys.argv[1:] == ["usage", "--json"], sys.argv
print(json.dumps(RESULT))
'''

FAKE_GH = r'''#!PYTHON
import json, sys
assert sys.argv[1:] == ["api", "copilot_internal/user"], sys.argv
print(json.dumps(RESULT))
'''


class Home:
    """A throwaway HOME and data_dir with whichever login files and fake CLIs a qual asks for."""

    def __init__(self, claude=True, codex=True, agy=True, gh=True, duet=None):
        self.dir = tempfile.mkdtemp()
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        if claude:
            os.makedirs(os.path.join(self.dir, ".claude"))
            with open(os.path.join(self.dir, ".claude", ".credentials.json"), "w") as f:
                json.dump({"claudeAiOauth": {"accessToken": "FAKE-CLAUDE"}}, f)
        if codex:
            self._write_bin("codex", FAKE_CODEX.replace("PYTHON", sys.executable).replace("RESULT", repr(CODEX_FIXTURE)))
        if agy:
            self._write_bin("agy", FAKE_AGY.replace("PYTHON", sys.executable).replace("RESULT", repr(AGY_FIXTURE)))
        if gh:
            self._write_bin("gh", FAKE_GH.replace("PYTHON", sys.executable).replace("RESULT", repr(COPILOT_FIXTURE)))
        if duet is not None:
            with open(os.path.join(self.dir, "duet.json"), "w") as f:
                json.dump(duet, f)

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
                    mock.patch.object(ud, "data_dir", return_value=self.dir):
                yield
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)


def fake_fetch(url, headers):
    """Stands in for the network. Asserts each request is the one the real service expects."""
    if url == ud.CLAUDE_USAGE_URL:
        assert headers["Authorization"] == "Bearer FAKE-CLAUDE", headers
        assert headers["anthropic-beta"] == "oauth-2025-04-20", headers
        return CLAUDE_FIXTURE
    raise AssertionError(url)


def by_name(card):
    return {w.name: w for w in card.windows}


class ClaudeQuals(unittest.TestCase):
    def test_windows_from_usage_payload(self):
        """Replicata: parse the Claude fixture. Expectata: one window per top-level usage object
        (named by its API key) plus one per model-scoped entry in `limits`; null and non-usage
        fields contribute none."""
        windows, _ = ud.parse_claude(CLAUDE_FIXTURE)
        names = [w.name for w in windows]
        self.assertEqual(names, ["five_hour", "seven_day", "Fable weekly"])
        self.assertEqual(windows[0].used_pct, 31.0)
        self.assertEqual(windows[2].used_pct, 72.0)
        self.assertEqual(windows[1].resets_at, dt.datetime.fromisoformat(iso(70)))

    def test_fable_share_and_seven_day_breakdown(self):
        """Replicata: live-shaped Claude payload with seven_day_breakdown and weekly_scoped_shares.
        Expectata: seven_day carries breakdown detail + 7d duration (not burst); five_hour has 5h
        duration and burst=True; Fable weekly carries share detail + 7d duration (not burst)."""
        start = NOW - dt.timedelta(hours=48)
        reset = start + dt.timedelta(days=7)
        payload = {
            "five_hour": {"utilization": 12.0, "resets_at": iso(3)},
            "seven_day": {"utilization": 9.0, "resets_at": reset.isoformat()},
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
                {"group": "weekly", "percent": 16, "resets_at": reset.isoformat(),
                 "scope": {"model": {"display_name": "Fable"}}},
            ],
            "weekly_scoped_shares": [
                {"limit_index": 1, "used_percent_of_weekly": 8, "allowance_percent_of_weekly": 50},
            ],
        }
        windows, _ = ud.parse_claude(payload)
        w = {x.name: x for x in windows}
        self.assertTrue(w["five_hour"].burst)
        self.assertEqual(w["five_hour"].duration_s, 5 * 3600)
        self.assertFalse(w["seven_day"].burst)
        self.assertEqual(w["seven_day"].duration_s, 7 * 86400)
        self.assertEqual(w["seven_day"].subbars, [("Claude Code", 4.0), ("Chats", 5.0)])
        self.assertIn("Claude Code 4%", w["seven_day"].detail)
        self.assertIn("Chats 5%", w["seven_day"].detail)
        self.assertFalse(w["Fable weekly"].burst)
        self.assertEqual(w["Fable weekly"].duration_s, 7 * 86400)
        self.assertIn("50%", w["Fable weekly"].detail)

    def test_malformed_utilization_fails_loudly(self):
        """Replicata: utilization is a string. Expectata: AssertionError, not a guessed number."""
        with self.assertRaises(AssertionError):
            ud.parse_claude({"five_hour": {"utilization": "31", "resets_at": iso(1)}})

    def test_missing_login_is_an_error_card(self):
        """Replicata: no Claude Code credentials. Expectata: the card has an error and no windows."""
        with Home(claude=False).env(), mock.patch.object(ud, "fetch_json", fake_fetch):
            c = ud.claude_card()
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_extra_usage_utilization_and_null_scope(self):
        """Replicata: live Claude payload where extra_usage is enabled (has utilization, no resets_at)
        and an unscoped limits entry has scope: null. Expectata: extra_usage does not crash and
        only model-scoped limits are added."""
        payload = {
            "five_hour": None,
            "seven_day": {"utilization": 5.0, "resets_at": iso(70)},
            "extra_usage": {"is_enabled": True, "monthly_limit": 10000, "used_credits": 2775.0, "utilization": 27.75},
            "limits": [
                {"group": "weekly", "percent": 5, "resets_at": iso(70), "scope": None},
                {"group": "weekly", "percent": 9, "resets_at": iso(70), "scope": {"model": {"display_name": "Fable"}}},
            ],
        }
        windows, notes = ud.parse_claude(payload)
        self.assertEqual([(w.name, w.used_pct) for w in windows], [("seven_day", 5.0), ("Fable weekly", 9.0)])
        self.assertIn("2775.0", notes[0])

    def test_extra_usage_formatted_when_currency_and_decimals_present(self):
        """Replicata: live Claude payload with extra_usage enabled (currency USD, decimal_places 2,
        float noise 27.750000000000004). Expectata: readable USD 27.75 / 100.00 (27.8%), no raw JSON."""
        payload = {
            "seven_day": {"utilization": 9.0, "resets_at": iso(70)},
            "extra_usage": {
                "is_enabled": True, "monthly_limit": 10000, "used_credits": 2775.0,
                "utilization": 27.750000000000004, "currency": "USD", "decimal_places": 2,
                "spend_limit_reached": False,
            },
        }
        _, notes = ud.parse_claude(payload)
        self.assertIn("27.75 / 100.00", notes[0])
        self.assertIn("27.8%", notes[0])
        self.assertNotIn("27.750000000000004", notes[0])
        self.assertNotIn("{", notes[0])

    def test_extra_usage_uncapped_and_decimal_places_and_off(self):
        """Replicata: uncapped extra_usage (monthly_limit: None), dp=0, dp=3, non-int dp=2.5, and disabled.
        Expectata: uncapped falls through without crashing, dp controls decimals, non-int dp fails loudly,
        disabled uses L['off']."""
        _, notes_uncap = ud.parse_claude({
            "seven_day": {"utilization": 5.0, "resets_at": iso(70)},
            "extra_usage": {"is_enabled": True, "monthly_limit": None, "used_credits": 500, "utilization": None},
        })
        self.assertIn("500", notes_uncap[0])
        _, notes_dp0 = ud.parse_claude({"extra_usage": {
            "is_enabled": True, "monthly_limit": 10000, "used_credits": 500, "utilization": 5.0,
            "currency": "JPY", "decimal_places": 0,
        }})
        self.assertIn("JPY 500 / 10,000", notes_dp0[0])
        _, notes_dp3 = ud.parse_claude({"extra_usage": {
            "is_enabled": True, "monthly_limit": 10000, "used_credits": 1234, "utilization": 12.34,
            "currency": "KWD", "decimal_places": 3,
        }})
        self.assertIn("KWD 1.234 / 10.000", notes_dp3[0])
        _, notes_off = ud.parse_claude({"extra_usage": {"is_enabled": False}})
        self.assertIn(ud.L["off"], notes_off[0])
        with self.assertRaises(AssertionError):
            ud.parse_claude({"extra_usage": {
                "is_enabled": True, "monthly_limit": 100, "used_credits": 10, "utilization": 10.0,
                "decimal_places": 2.5,
            }})

    def test_zero_duration_breakdown_and_bool_limit_index_fail_loudly(self):
        """Replicata: window_started_at == resets_at, non-list breakdown rows, null display_name,
        or weekly_scoped_shares has bool limit_index. Expectata: AssertionError inside parse_claude."""
        ts = iso(10)
        with self.assertRaises(AssertionError):
            ud.parse_claude({
                "seven_day": {"utilization": 5.0, "resets_at": ts},
                "seven_day_breakdown": {"window_started_at": ts, "rows": []},
            })
        with self.assertRaises(AssertionError):
            ud.parse_claude({"seven_day_breakdown": {"rows": ""}})
        with self.assertRaises(AssertionError):
            ud.parse_claude({"seven_day_breakdown": {"rows": [{"display_name": None, "percent_of_limit": 4}]}})
        with self.assertRaises(AssertionError):
            ud.parse_claude({
                "limits": [],
                "weekly_scoped_shares": [{"limit_index": True, "used_percent_of_weekly": 5, "allowance_percent_of_weekly": 50}],
            })

    def test_limits_null_is_allowed(self):
        """Replicata: Claude payload has limits: null. Expectata: top-level windows still parse."""
        windows, _ = ud.parse_claude({"seven_day": {"utilization": 5.0, "resets_at": None}, "limits": None})
        self.assertEqual([(w.name, w.used_pct, w.resets_at) for w in windows], [("seven_day", 5.0, None)])

    def test_fable_requires_shared_week_and_half_allowance(self):
        """Replicata: Fable appears without its parent or with a different cap.
        Expectata: reject the inconsistent plan at the Claude reader boundary.
        Resultata if red: rendering fails for all providers or silently misstates the budget."""
        with self.assertRaises(AssertionError):
            ud.parse_claude({"limits": CLAUDE_FIXTURE["limits"]})
        with self.assertRaises(AssertionError):
            ud.parse_claude(dict(CLAUDE_FIXTURE, weekly_scoped_shares=[
                {"limit_index": 1, "used_percent_of_weekly": 18, "allowance_percent_of_weekly": 25},
            ]))

    def test_empty_resets_at_fails_loudly(self):
        """Replicata: resets_at is empty string "". Expectata: ValueError, never leaked to renderer."""
        with self.assertRaises(ValueError):
            ud.parse_claude({"five_hour": {"utilization": 10, "resets_at": ""}})

    def test_malformed_limits_and_scope_fail_loudly(self):
        """Replicata: limits is 0 or a limits entry has scope: "". Expectata: fails loudly
        instead of silently coercing falsy non-null values."""
        with self.assertRaises(AssertionError):
            ud.parse_claude({"limits": 0})
        with self.assertRaises(TypeError):
            ud.parse_claude({"limits": [{"group": "weekly", "percent": 5, "resets_at": None, "scope": ""}]})

    def test_empty_token_fails_loudly(self):
        """Replicata: Claude credentials have accessToken: None. Expectata: error card, no network call."""
        h = Home(claude=False)
        os.makedirs(os.path.join(h.dir, ".claude"))
        with open(os.path.join(h.dir, ".claude", ".credentials.json"), "w") as f:
            json.dump({"claudeAiOauth": {"accessToken": None}}, f)
        def no_fetch(*a, **k):
            raise AssertionError("must not call the network with an empty token")
        with h.env(), mock.patch.object(ud, "fetch_json", no_fetch):
            c = ud.claude_card()
        self.assertTrue(c.error)
        self.assertNotIn("must not call", c.error)


class CodexQuals(unittest.TestCase):
    def test_windows_from_app_server_result(self):
        """Replicata: parse the Codex fixture. Expectata: primary and secondary windows named by
        their length in hours, duration_s populated, 5h marked burst, plus raw notes."""
        windows, notes = ud.parse_codex(CODEX_FIXTURE)
        self.assertEqual([(w.name, w.used_pct, w.duration_s, w.burst) for w in windows],
                         [("5h", 12.0, 300 * 60, True), ("168h", 44.0, 10080 * 60, False)])
        self.assertIn("planType: pro", notes)
        self.assertIn("credits.balance: 0", notes)

    def test_codex_edge_cases_null_windows_and_strict_types(self):
        """Replicata: both windows null (API key login), non-positive windowDurationMins, or falsy
        non-null credits (0). Expectata: null windows return []; bad duration or credits fail loudly."""
        w, _ = ud.parse_codex({
            "ordinaryUsageAllowed": True,
            "rateLimits": {"primary": None, "secondary": None, "planType": None, "credits": None},
            "rateLimitResetCredits": None,
        })
        self.assertEqual(w, [])
        with self.assertRaises(AssertionError):
            ud.parse_codex({
                "ordinaryUsageAllowed": True,
                "rateLimits": {"primary": {"usedPercent": 1, "windowDurationMins": 0, "resetsAt": epoch(1)},
                               "secondary": None, "planType": "pro", "credits": None},
                "rateLimitResetCredits": None,
            })
        with self.assertRaises(AssertionError):
            ud.parse_codex({
                "ordinaryUsageAllowed": True,
                "rateLimits": {"primary": None, "secondary": None, "planType": "pro", "credits": 0},
                "rateLimitResetCredits": None,
            })

    def test_fake_app_server_end_to_end(self):
        """Replicata: a fake `codex app-server` on PATH. Expectata: the card shows its windows and no error."""
        with Home().env():
            c = ud.codex_card()
        self.assertIsNone(c.error)
        self.assertEqual(by_name(c)["168h"].used_pct, 44)

    def test_no_silent_fallback_to_session_logs(self):
        """Replicata: no codex on PATH, but an old session log with rate limits exists.
        Expectata: an error card, not numbers from the stale log."""
        h = Home(codex=False)
        d = os.path.join(h.dir, ".codex", "sessions", "2026", "12", "11")
        os.makedirs(d)
        with open(os.path.join(d, "rollout-x.jsonl"), "w") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 9.0, "window_minutes": 300, "resets_at": epoch(1)}}}}) + "\n")
        with h.env():
            c = ud.codex_card()
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_early_exit_fails_immediately_without_resource_warnings(self):
        """Replicata: codex exits 1 immediately. Expectata: error card well before CODEX_TIMEOUT_S,
        and no unclosed-pipe ResourceWarning."""
        h = Home(codex=False)
        h._write_bin("codex", "#!/bin/sh\nexit 1\n")
        with warnings.catch_warnings(record=True) as caught, h.env(), mock.patch.object(ud, "CODEX_TIMEOUT_S", 5):
            warnings.simplefilter("always", ResourceWarning)
            t0 = time.monotonic()
            c = ud.codex_card()
            elapsed = time.monotonic() - t0
            gc.collect()
        self.assertIn(ud.L["codex_eof"], c.error)
        self.assertLess(elapsed, 2.0)
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

    def test_ignores_server_request_and_bool_id(self):
        """Replicata: server sends a JSON-RPC request with id=1 and a response with id=True before
        the real id=1 response. Expectata: both skipped, real response parsed."""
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
            f"        print(json.dumps({{'id': 1, 'result': {CODEX_FIXTURE!r}}}), flush=True)\n"
        )
        h = Home(codex=False)
        h._write_bin("codex", script)
        with h.env():
            c = ud.codex_card()
        self.assertIsNone(c.error)
        self.assertEqual(by_name(c)["168h"].used_pct, 44)

    def test_timeout_under_notification_burst(self):
        """Replicata: codex floods notifications past CODEX_TIMEOUT_S, then sends a late reply.
        Expectata: TimeoutError, not the late reply."""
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
            f"        print(json.dumps({{'id': 1, 'result': {CODEX_FIXTURE!r}}}), flush=True)\n"
        )
        h = Home(codex=False)
        h._write_bin("codex", script)
        with h.env(), mock.patch.object(ud, "CODEX_TIMEOUT_S", 0.2):
            c = ud.codex_card()
        self.assertIsNotNone(c.error)
        self.assertIn("TimeoutError", c.error)


class AntigravityQuals(unittest.TestCase):
    def test_parses_gemini_and_claude_gpt_groups(self):
        """Replicata: parse agy usage --json fixture with Gemini Models and Claude and GPT models.
        Expectata: 4 windows (weekly + 5h for each group), used = 100*(1-remaining), 5h marked burst,
        group model descriptions in notes."""
        windows, notes = ud.parse_antigravity(AGY_FIXTURE)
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
        self.assertTrue(any("Gemini 4 Neon" in n for n in notes))
        self.assertTrue(any("Claude Opus 5.5" in n for n in notes))

    def test_fake_agy_end_to_end(self):
        """Replicata: fake `agy` on PATH. Expectata: Antigravity card succeeds with 4 windows."""
        with Home().env():
            c = ud.antigravity_card()
        self.assertIsNone(c.error)
        self.assertEqual(len(c.windows), 4)
        self.assertAlmostEqual(by_name(c)["Claude and GPT models weekly"].used_pct, 30.0)

    def test_non_success_status_fails_loudly(self):
        """Replicata: agy returns status != SUCCESS. Expectata: AssertionError."""
        with self.assertRaises(AssertionError):
            ud.parse_antigravity({"status": "ERROR", "command": {"data": {"groups": []}}})

    def test_missing_agy_is_error_card(self):
        """Replicata: no agy on PATH or ~/.gemini/bin. Expectata: error card with no windows."""
        with Home(agy=False).env():
            c = ud.antigravity_card()
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_missing_fraction_and_null_reset_time_preserved(self):
        """Replicata: agy bucket has no remaining_fraction and reset_time: None.
        Expectata: window kept with used_pct=None, resets_at=None (grayed, not hidden)."""
        payload = {"status": "SUCCESS", "command": {"data": {"groups": [{
            "name": "G", "description": "desc",
            "buckets": [{"id": "b", "window": "5h", "reset_time": None}],
        }]}}}
        windows, _ = ud.parse_antigravity(payload)
        self.assertEqual(len(windows), 1)
        self.assertIsNone(windows[0].used_pct)
        self.assertIsNone(windows[0].resets_at)


class CopilotQuals(unittest.TestCase):
    def test_parses_premium_interactions_and_month_duration(self):
        """Replicata: parse live-shaped copilot_internal/user fixture.
        Expectata: premium_interactions window (0.6% used, 31d duration for Dec->Jan 1, not burst),
        unlimited chat/completions noted, and as_of taken from timestamp_utc."""
        windows, notes, as_of = ud.parse_copilot(COPILOT_FIXTURE)
        self.assertEqual(len(windows), 1)
        w = windows[0]
        self.assertEqual(w.name, "premium_interactions")
        self.assertAlmostEqual(w.used_pct, 0.6)
        self.assertEqual(w.duration_s, ud.month_duration_s(COPILOT_RESET))
        self.assertFalse(w.burst)
        self.assertIn("1,500", w.detail)
        self.assertIn("1,492", w.detail)
        self.assertNotIn("8 / 1,500", w.detail)
        self.assertEqual(as_of, NOW)
        self.assertTrue(any("copilot_plan: individual" in n for n in notes))
        self.assertTrue(any("chat" in n and "completions" in n for n in notes))

    def test_month_duration_utc_dst_and_leap_year(self):
        """Replicata: month_duration_s across leap Feb, non-leap Feb, DST ZoneInfo, non-UTC offset
        representing UTC day 1, and non-day-1. Expectata: exact UTC calendar month durations."""
        from zoneinfo import ZoneInfo
        self.assertEqual(ud.month_duration_s(dt.datetime(2028, 3, 1, 0, 0, tzinfo=UTC)), 29 * 86400)
        self.assertEqual(ud.month_duration_s(dt.datetime(2027, 3, 1, 0, 0, tzinfo=UTC)), 28 * 86400)
        # Apr 1 in America/Los_Angeles (PDT, UTC-7) -> 2027-04-01T07:00Z (day 1 UTC); Mar has 31 days in UTC.
        la = ZoneInfo("America/Los_Angeles")
        self.assertEqual(ud.month_duration_s(dt.datetime(2027, 4, 1, 0, 0, tzinfo=la)), 31 * 86400)
        # 2026-12-31T16:00-08:00 == 2027-01-01T00:00Z (day 1 UTC) -> Dec has 31 days.
        self.assertEqual(ud.month_duration_s(dt.datetime(2026, 12, 31, 16, 0, tzinfo=la)), 31 * 86400)
        self.assertIsNone(ud.month_duration_s(dt.datetime(2027, 1, 15, 0, 0, tzinfo=UTC)))

    def test_non_bool_unlimited_fails_loudly(self):
        """Replicata: copilot snapshot has unlimited: 'false' (string). Expectata: AssertionError."""
        bad = {
            "quota_reset_date_utc": "2027-01-01T00:00:00Z",
            "quota_snapshots": {"premium_interactions": {"unlimited": "false", "percent_remaining": 50,
                                                         "entitlement": 100, "remaining": 50}},
        }
        with self.assertRaises(AssertionError):
            ud.parse_copilot(bad)

    def test_fake_gh_end_to_end(self):
        """Replicata: fake `gh` on PATH. Expectata: GitHub Copilot card succeeds."""
        with Home().env():
            c = ud.copilot_card()
        self.assertIsNone(c.error)
        self.assertAlmostEqual(by_name(c)["premium_interactions"].used_pct, 0.6)

    def test_missing_gh_is_error_card(self):
        """Replicata: no gh on PATH. Expectata: error card."""
        with Home(gh=False).env():
            c = ud.copilot_card()
        self.assertTrue(c.error)
        self.assertEqual(c.windows, [])

    def test_nonzero_gh_exit_is_error_card(self):
        """Replicata: gh exits 1 with stderr. Expectata: error card containing stderr."""
        h = Home(gh=False)
        h._write_bin("gh", "#!/bin/sh\necho 'not logged in' >&2\nexit 1\n")
        with h.env():
            c = ud.copilot_card()
        self.assertIn("not logged in", c.error)
        self.assertEqual(c.windows, [])


class DuetQuals(unittest.TestCase):
    def test_missing_file_is_an_error_card(self):
        """Replicata: no duet.json. Expectata: error card."""
        with Home().env():
            c = ud.duet_card()
        self.assertTrue(c.error)

    def test_set_duet_then_read(self):
        """Replicata: parse_duet_input('56.40/500'), format_duet_edit on sub-cent/3dp/tiny values,
        and set_duet(219, 500) then build the card. Expectata: exact parsed floats, lossless non-scientific
        edit strings, 43.8% used, edit_value '219/500', and as-of set."""
        self.assertEqual(ud.parse_duet_input("56.40/500"), (56.4, 500.0))
        self.assertEqual(ud.parse_duet_input(" 0 / 500 "), (0.0, 500.0))
        self.assertEqual(ud.format_duet_edit(56.4, 500.0), "56.4/500")
        self.assertEqual(ud.format_duet_edit(0.001, 0.001), "0.001/0.001")
        self.assertEqual(ud.format_duet_edit(12.345, 500.0), "12.345/500")
        self.assertEqual(ud.format_duet_edit(1e-5, 1.0), "0.00001/1")
        self.assertEqual(ud.format_duet_edit(-0.0, 500.0), "0/500")
        # Every formatted edit value must round-trip losslessly through parse_duet_input.
        for u, lim in ((0.0, 500.0), (56.4, 500.0), (0.001, 0.001), (12.345, 500.0), (1e-5, 1.0)):
            self.assertEqual(ud.parse_duet_input(ud.format_duet_edit(u, lim)), (u, lim))
        h = Home()
        with h.env():
            ud.set_duet(219, 500)
            c = ud.duet_card()
        self.assertIsNone(c.error)
        self.assertAlmostEqual(c.windows[0].used_pct, 43.8)
        self.assertEqual(c.windows[0].edit_value, "219/500")
        self.assertIsNotNone(c.as_of)

    def test_set_duet_requires_limit(self):
        """Replicata: parse_duet_input with missing limit, extra slash, empty string, signs,
        underscores, scientific notation, or non-ASCII digits. Expectata: refused with AssertionError."""
        for bad in ("219", "1/2/3", "", "-0/500", "+5/+500", "1_000/500", "1e9/500", "١٢/٥٠٠"):
            with self.assertRaises(AssertionError, msg=bad):
                ud.parse_duet_input(bad)

    def test_corrupt_json_is_an_error_card(self):
        """Replicata: corrupt duet.json. Expectata: error card, not an unhandled crash."""
        h = Home()
        with open(os.path.join(h.dir, "duet.json"), "w") as f:
            f.write("{broken")
        with h.env():
            c = ud.duet_card()
        self.assertIn("JSONDecodeError", c.error)
        self.assertEqual(c.windows, [])

    def test_as_of_uses_saved_updated_time(self):
        """Replicata: duet.json saved 48h ago. Expectata: card.as_of equals saved timestamp, not now()."""
        old = (NOW - dt.timedelta(hours=48)).replace(microsecond=0)
        with Home(duet={"used_usd": 100, "limit_usd": 500, "updated": old.isoformat()}).env():
            c = ud.duet_card()
        self.assertIsNone(c.error)
        self.assertEqual(c.as_of, old)

    def test_nonpositive_limit_refused_and_is_error_card(self):
        """Replicata: set_duet/duet_validate/parse_duet_input with limit <= 0, used < 0, overflow
        ratio (100*used/limit == inf), NaN, or duet.json with limit_usd 0. Expectata: fails loudly,
        normalizes -0.0 to +0.0, and duet_card returns a validation error card, not ZeroDivisionError."""
        self.assertEqual(str(ud.duet_validate(-0.0, 500.0)[0]), "0.0")
        with Home().env(), self.assertRaises(AssertionError):
            ud.set_duet(10, 0)
        with Home().env(), self.assertRaises(AssertionError):
            ud.set_duet(-1, 500)
        with Home().env(), self.assertRaises(AssertionError):
            ud.set_duet(1e307, 1.0)
        with Home().env(), self.assertRaises(AssertionError):
            ud.set_duet(1.0, 1e-308)
        for bad in ("10/0", "-1/500", "nan/500", "inf/500", "1e307/1", "1/1e-308"):
            with self.assertRaises(AssertionError, msg=bad):
                ud.parse_duet_input(bad)
        with Home(duet={"used_usd": 10, "limit_usd": 0, "updated": NOW.isoformat()}).env():
            c = ud.duet_card()
        self.assertIn("AssertionError", c.error)
        self.assertNotIn("ZeroDivisionError", c.error)
        self.assertEqual(c.windows, [])


class OutputQuals(unittest.TestCase):
    def all_cards(self, **home):
        with Home(**home).env(), mock.patch.object(ud, "fetch_json", fake_fetch):
            return ud.all_cards()

    def claude_rows(self, total, fable):
        """Render a weekly snapshot alongside Codex, all with the same pace tick."""
        payload = {
            "seven_day": {"utilization": total, "resets_at": iso(84)},
            "limits": [{"group": "weekly", "percent": fable, "resets_at": iso(84),
                        "scope": {"model": {"display_name": "Fable"}}}],
            "weekly_scoped_shares": [
                {"limit_index": 0, "used_percent_of_weekly": fable / 2, "allowance_percent_of_weekly": 50},
            ],
        }
        windows, notes = ud.parse_claude(payload)
        claude = ud.Card("Claude plan", "src", "unofficial", windows, notes, None, NOW)
        codex = ud.Card("OpenAI Codex", "src", "official", [
            ud.Window("168h", 6, NOW + dt.timedelta(hours=84), duration_s=7 * 86400),
        ], [], None, NOW)
        page = ud.html_page([claude, codex], at=NOW)
        self.assertEqual(by_name(claude)["seven_day"].used_pct, total)
        return self.rows(page)

    @staticmethod
    def rows(page):
        body = page[page.index("<body>"):page.index("<footer")]
        return {re.search(r'</span>([^<]+)</span>', row)[1]: row
                for row in re.split(r'<div class="row(?=[ "])', body)[1:]}

    def test_claude_separate_budgets_and_order(self):
        """Replicata: 9 weekly points spent, including 8 on Fable. Codex is at 6%.
        Expectata: non-Fable at 2% ranks before Codex, Fable at 16% after it.
        Resultata if red: the combined 9% makes non-Fable rank after Codex."""
        rows = self.claude_rows(9, 16)
        self.assertEqual(list(rows), [NON_FABLE, "Codex", "Claude Fable"])
        for model, pct in [(NON_FABLE, 2), ("Claude Fable", 16)]:
            self.assertIn(f'>{pct}%<', rows[model])
            self.assertIn(f'class="fill" style="width:{pct}.0%"', rows[model])
            self.assertIn('class="now" style="left:50.0%"', rows[model])

    def test_claude_budget_hints(self):
        """Replicata: 10% used overall, 16% of Fable used. The pink 4% happens to match Claude Code.
        Expectata: both labels reveal the weekly total and each share of the two half budgets.
        Resultata if red: a model budget can be mistaken for an interface's share of the week."""
        for total, fable, other_share, fable_share in [(10, 16, 2, 8), (80, 40, 60, 20), (9, 0.3, 8.85, 0.15)]:
            with self.subTest(total=total):
                rows = self.claude_rows(total, fable)
                for label in (NON_FABLE, "Claude Fable"):
                    title = re.search(r'class="name"[^>]*title="([^"]+)"', rows[label])
                    self.assertIsNotNone(title)
                    amounts = [float(n) for n in re.findall(r'(\d+(?:\.\d+)?)%', title[1])]
                    self.assertCountEqual(amounts, [total, other_share, 50, other_share * 2, fable_share, 50, fable])

    def test_claude_without_a_fable_reading(self):
        """Replicata: Claude supplies just the shared weekly total.
        Expectata: the entire 10% is shown as one pool, distinct from either half.
        Resultata if red: all usage is attributed to non-Fable models."""
        windows, notes = ud.parse_claude({"seven_day": {"utilization": 10, "resets_at": iso(84)}, "limits": None})
        card = ud.Card("Claude plan", "src", "unofficial", windows, notes, None, NOW)
        [(label, row)] = self.rows(ud.html_page([card], at=NOW)).items()
        self.assertNotIn(label, self.claude_rows(10, 16))
        self.assertIn(">10%<", row)
        self.assertNotIn("50%", "".join(re.findall(r'title="([^"]+)"', row)))

    def test_non_fable_at_budget_and_beyond(self):
        """Replicata: Fable has spent 20 points and other models have spent 50, then 60.
        Expectata: only the 10 excess points hatch the rightmost 20% of Fable.
        Resultata if red: lost quota appears spendable or counts as orange usage."""
        for total, other, lost in [(70, 100, 0), (80, 120, 20)]:
            with self.subTest(total=total):
                rows = self.claude_rows(total, 40)
                pink, orange = rows[NON_FABLE], rows["Claude Fable"]
                self.assertIn(f'>{other}%<', pink)
                self.assertIn('is-exhausted', pink)
                self.assertNotIn('is-exhausted', orange)
                self.assertIn('>40%<', orange)
                self.assertIn('class="fill" style="width:40.0%"', orange)
                self.assertIn(f'--lost:{lost}.0%', orange)

    def test_no_fable_left_when_shared_quota_runs_out(self):
        """Replicata: the last weekly point goes to a non-Fable model with Fable only 4% used.
        Expectata: Fable falls behind usable Codex, with 4% orange and 96% hatched.
        Resultata if red: an unavailable model is the first recommendation."""
        rows = self.claude_rows(100, 4)
        self.assertEqual(next(iter(rows)), "Codex")
        self.assertIn('is-exhausted', rows[NON_FABLE])
        self.assertIn('is-exhausted', rows["Claude Fable"])
        self.assertIn('>4%<', rows["Claude Fable"])
        self.assertIn('--lost:96.0%', rows["Claude Fable"])

    def test_fractional_fable_at_exhaustion(self):
        """Replicata: Fable has used 0.3% of its half when Claude runs out.
        Expectata: 99.7% hatched and no available Fable.
        Resultata if red: subtraction leaves a tiny positive balance and ranks Fable first."""
        rows = self.claude_rows(100, 0.3)
        self.assertIn('is-exhausted', rows["Claude Fable"])
        self.assertIn('--lost:99.7%', rows["Claude Fable"])

    def test_paths_live_in_project_directory(self):
        """Replicata: query html_path and duet_path unpatched.
        Expectata: both live beside usage_dashboard.py, not under ~/.config/usage-dashboard."""
        proj = os.path.dirname(os.path.abspath(ud.__file__))
        self.assertEqual(ud.html_path(), os.path.join(proj, "dashboard.html"))
        self.assertEqual(ud.duet_path(), os.path.join(proj, "duet.json"))

    def test_summary_line_has_every_service_and_its_max(self):
        """Replicata: build text_report across all 5 services.
        Expectata: line 1 names all five services, each with its highest used percent."""
        cards = self.all_cards(duet={"used_usd": 219, "limit_usd": 500, "updated": NOW.isoformat()})
        line = ud.text_report(cards).splitlines()[0]
        for c in cards:
            self.assertIn(c.service, line)
        self.assertIn("Claude Duet 44%", line)
        self.assertIn("Claude plan 72%", line)
        self.assertIn("OpenAI Codex 44%", line)
        self.assertIn("Antigravity 75%", line)
        self.assertIn("GitHub Copilot 1%", line)

    def test_priority_includes_long_windows_and_excludes_burst(self):
        """Replicata: compute priority_rows across all 5 services.
        Expectata: ordered by required pace, fastest first; excludes 5h burst caps;
        includes both Claude seven_day and Fable weekly, plus both Antigravity weekly groups;
        puts Duet (no resets_at) in unranked."""
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        c_claude = ud.Card("Claude plan", "src", "unofficial", [
            ud.Window("five_hour", 0.0, at + dt.timedelta(hours=1), duration_s=5 * 3600, burst=True),
            ud.Window("seven_day", 10.0, at + dt.timedelta(days=5), duration_s=7 * 86400),  # elapsed 28.6%, gap +18.6%
            ud.Window("Fable weekly", 50.0, at + dt.timedelta(days=5), duration_s=7 * 86400),  # gap -21.4%
        ], [], None, at)
        c_agy = ud.Card("Antigravity", "src", "official", [
            ud.Window("Gemini Models weekly", 95.0, at + dt.timedelta(days=1), duration_s=7 * 86400),  # elapsed 85.7%, gap -9.3%
            ud.Window("Claude and GPT models weekly", 20.0, at + dt.timedelta(days=1), duration_s=7 * 86400),  # gap +65.7%
            ud.Window("Gemini Models 5h", 0.0, at + dt.timedelta(hours=1), duration_s=5 * 3600, burst=True),
        ], [], None, at)
        c_duet = ud.Card("Claude Duet", "src", "manual", [
            ud.Window("credit", 44.0, None),
        ], [], None, at)
        ranked, unranked = ud.priority_rows([c_claude, c_agy, c_duet], at)
        names = [(r.card.service, r.window.name) for r in ranked]
        self.assertCountEqual(names, [
            ("Antigravity", "Claude and GPT models weekly"),
            ("Claude plan", "seven_day"),
            ("Antigravity", "Gemini Models weekly"),
            ("Claude plan", "Fable weekly"),
        ])
        rates = [ud.required_pace(r.window, at)[1] for r in ranked]
        self.assertEqual(rates, sorted(rates, reverse=True))
        self.assertEqual([(c.service, w.name) for c, w in unranked], [("Claude Duet", "credit")])

    def test_deadline_pressure(self):
        """Replicata: 10% left in the last 1% of a month vs 70% left halfway through a week.
        Expectata: the 10× deadline takes precedence over the 1.4× one.
        Resultata if red: a larger gap in percentage points masks the imminent reset."""
        week = ud.Window("week", 30, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400)
        month = ud.Window("month", 90, NOW + dt.timedelta(days=0.3), duration_s=30 * 86400)
        card = ud.Card("plan", "src", "official", [week, month], [], None, NOW)
        ranked, _ = ud.priority_rows([card], NOW)
        self.assertEqual(ranked[0].window.name, month.name)
        self.assertAlmostEqual(ud.required_pace(month, NOW)[1], 10)

    def test_compare_different_window_lengths(self):
        """Replicata: two half-finished windows, with 60% of a month and 50% of a week to spend.
        Expectata: a month needing 1.2× outranks an on-pace week.
        Resultata if red: the week wins only because a weekly percentage point is smaller in time."""
        week = ud.Window("week", 50, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400)
        month = ud.Window("month", 40, NOW + dt.timedelta(days=15), duration_s=30 * 86400)
        card = ud.Card("plan", "src", "official", [week, month], [], None, NOW)
        ranked, _ = ud.priority_rows([card], NOW)
        self.assertEqual(ranked[0].window.name, month.name)

    def test_same_pace_prefers_nearer_reset(self):
        """Replicata: a week and a month are both 70% spent and 70% elapsed.
        Expectata: both need exactly 1× and the week resets sooner.
        Resultata if red: a rounding error in the conversion to days puts the month first."""
        week = ud.Window("week", 70, NOW + dt.timedelta(days=2.1), duration_s=7 * 86400)
        month = ud.Window("month", 70, NOW + dt.timedelta(days=9), duration_s=30 * 86400)
        card = ud.Card("plan", "src", "official", [month, week], [], None, NOW)
        ranked, _ = ud.priority_rows([card], NOW)
        self.assertEqual(ranked[0].window.name, week.name)

    def test_only_spendable_quota_contributes_to_pace(self):
        """Replicata: halfway through the week, Fable is 40% used and 20% lost to other models.
        Expectata: the remaining 40% needs 0.8× normal. A past deadline has no usable pace.
        Resultata if red: lost quota or stale pre-reset data inflates priority."""
        fable = ud.Window("Fable weekly", 40, NOW + dt.timedelta(days=3.5), duration_s=7 * 86400, lost_pct=20)
        old = ud.Window("old", 0, NOW, duration_s=7 * 86400)
        self.assertAlmostEqual(ud.required_pace(fable, NOW)[1], 0.8)
        self.assertIsNone(ud.required_pace(old, NOW))
        card = ud.Card("plan", "src", "official", [old, fable], [], None, NOW)
        ranked, _ = ud.priority_rows([card], NOW)
        self.assertEqual(ranked[0].window.name, fable.name)

    def test_fable_pace_hint_counts_only_spendable_quota(self):
        """Replicata: 40% orange, 20% hatched, 3.5 days left.
        Expectata: hovering reveals the 0.8× priority and 11.4% daily rate.
        Resultata if red: the order is opaque or the hint includes forfeited quota."""
        row = self.claude_rows(80, 40)["Claude Fable"]
        hints = re.findall(r'title="([^"]+)"', row)
        self.assertTrue(any("0.8" in hint and "11.4%" in hint for hint in hints), hints)

    def test_ticks_share_a_clock_at_fetch(self):
        """Replicata: a 30-day bar, an untimed bar and a missing reading.
        Expectata: one solid marker and one live marker, both located using the exact 30-day window.
        Resultata if red: no moving tick, an initial rounding offset, or a spurious marker."""
        reset = NOW + dt.timedelta(days=20)
        windows = [ud.Window("month", 15, reset, duration_s=30 * 86400),
                   ud.Window("untimed", 15, None), ud.Window("missing", None, reset, duration_s=30 * 86400)]
        page = ud.html_page([ud.Card("plan", "src", "official", windows, [], None, NOW)], at=NOW)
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
            w = ud.Window("168h", 34, reset, duration_s=7 * 86400)
            c = ud.Card("OpenAI Codex", "src", "official", [w], [], None, reset - dt.timedelta(days=2))
            row = self.rows(ud.html_page([c], at=c.as_of))["Codex"]
            countdown = re.search(r'<[^>]+data-resets-at="\d+"[^>]*>', row)[0]
            self.assertIn(f'title="{ud.local(reset)}"', countdown)
            self.assertIn(reset.astimezone(ud.TZ).tzname(), countdown)

    def test_age_and_solid_tick_belong_to_the_reading(self):
        """Replicata: redraw a minute and three seconds after a 2-hour reading at halfway.
        Expectata: age is 63 seconds and the solid tick stays at 50%.
        Resultata if red: regenerating HTML makes untouched data look new."""
        w = ud.Window("168h", 17, NOW + dt.timedelta(hours=1), duration_s=7200)
        c = ud.Card("OpenAI Codex", "src", "official", [w], [], None, NOW)
        row = self.rows(ud.html_page([c], at=NOW + dt.timedelta(seconds=63)))["Codex"]
        self.assertIn(f'data-as-of="{int(NOW.timestamp() * 1000)}"', row)
        self.assertIn(f'>{ud.format_hms(63)}<', row)
        self.assertIn('class="now" style="left:50.0%"', row)

    def test_exhausted_window_always_ranks_below_usable_windows(self):
        """Replicata: exhausted windows (7d resetting in 1d, 31d resetting in 2d, plus two PEP 495
        fall-back fold=1/fold=0 windows at the same local wall-clock hour) vs usable ahead-of-pace window.
        Expectata: usable window ranks first, then exhausted windows ordered by true UTC instant."""
        from zoneinfo import ZoneInfo
        at = dt.datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
        c = ud.Card("Test", "src", "official", [
            ud.Window("exhausted_31d_in_2d", 100.0, at + dt.timedelta(days=2), duration_s=31 * 86400),
            ud.Window("exhausted_7d_in_1d", 100.0, at + dt.timedelta(days=1), duration_s=7 * 86400),
            ud.Window("usable_ahead", 70.0, at + dt.timedelta(days=3, hours=12), duration_s=7 * 86400),
        ], [], None, at)
        ranked, _ = ud.priority_rows([c], at)
        self.assertEqual([r.window.name for r in ranked],
                         ["usable_ahead", "exhausted_7d_in_1d", "exhausted_31d_in_2d"])
        # PEP 495 DST fall-back: 2026-11-01 01:30 PDT (fold=0) is 1 real hour earlier than PST (fold=1).
        la = ZoneInfo("America/Los_Angeles")
        at_fb = dt.datetime(2026, 10, 31, 12, 0, tzinfo=la)
        r_fold1 = dt.datetime(2026, 11, 1, 1, 30, tzinfo=la, fold=1)
        r_fold0 = dt.datetime(2026, 11, 1, 1, 30, tzinfo=la, fold=0)
        c_fb = ud.Card("Test", "src", "official", [
            ud.Window("later_pst", 100.0, r_fold1, duration_s=7 * 86400),
            ud.Window("earlier_pdt", 100.0, r_fold0, duration_s=7 * 86400),
        ], [], None, at_fb)
        ranked_fb, _ = ud.priority_rows([c_fb], at_fb)
        self.assertEqual([r.window.name for r in ranked_fb], ["earlier_pdt", "later_pst"])

    def test_pace_status_required_pace_and_dst_window_start(self):
        """Replicata: pace_status and left_pct at 1-decimal rounding edges (1.55% vs 3.54%, 0.05%),
        required_pace normal & bad duration, and window_start across DST transition. Expectata:
        exact 1-decimal display consistency, accurate daily burn rate & mult, bad duration asserts,
        and exact UTC span across DST."""
        from zoneinfo import ZoneInfo
        txt, cls = ud.pace_status(1.55, 3.54)
        self.assertEqual(cls, "gap-pos")
        self.assertIn("1.9%", txt)  # 3.5 - 1.6 == 1.9; unrounded 3.54 - 1.55 == 1.99 would print 2.0%
        for u in (0.05, 0.15, 1.55):
            self.assertAlmostEqual(float(f"{u:.1f}") + float(f"{ud.left_pct(u):.1f}"), 100.0)
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        w = ud.Window("7d", 30.0, at + dt.timedelta(days=3.5), duration_s=7 * 86400)
        rate, mult = ud.required_pace(w, at)
        self.assertAlmostEqual(rate, 20.0)
        self.assertAlmostEqual(mult, 1.4)
        with self.assertRaises(AssertionError):
            ud.required_pace(ud.Window("bad", 10.0, at + dt.timedelta(days=1), duration_s=0), at)
        la = ZoneInfo("America/Los_Angeles")
        resets_pdt = dt.datetime(2027, 4, 1, 0, 0, tzinfo=la)
        dur = 31 * 86400
        start = ud.window_start(ud.Window("m", 10.0, resets_pdt, duration_s=dur))
        self.assertEqual((resets_pdt.timestamp() - start.timestamp()), dur)
        # Across spring-forward (23 real hours between Mar 13 12:00 PST and Mar 14 12:00 PDT):
        t_pst = dt.datetime(2027, 3, 13, 12, 0, tzinfo=la)
        t_pdt = dt.datetime(2027, 3, 14, 12, 0, tzinfo=la)
        self.assertEqual(ud.countdown(t_pdt, at=t_pst), ud.L["in"].format(d=0, h=23, m=0))
        w_dst = ud.Window("7d", 0.0, t_pdt, duration_s=7 * 86400)
        self.assertAlmostEqual(ud.ideal_pct(w_dst, t_pst), 100.0 * (1.0 - 23.0 / 168.0), places=4)
        rate_dst, _ = ud.required_pace(w_dst, t_pst)
        self.assertAlmostEqual(rate_dst, 100.0 / (23.0 / 24.0), places=4)
        # Exact 0.0% on-pace is safe (gap-neg).
        _, cls_zero = ud.pace_status(10.0, 10.0)
        self.assertEqual(cls_zero, "gap-neg")

    def test_format_hms_thin_spaces_and_format_pct(self):
        """Replicata: format_hms across d/h/m/s/zero/negative values and format_pct/left_pct/pace_status
        across float noise, whole numbers, negative zero, [99.95, 100.0), and >100%.
        Expectata: thin spaces (\\u2009) between units, inner zeros preserved after leading unit,
        exact clean percentages, and <100% never rounds up to 100% / 0.0% left."""
        self.assertEqual(ud.format_hms(6 * 86400 + 7 * 3600 + 8 * 60 + 9), "6d\u20097h\u20098m\u20099s")
        self.assertEqual(ud.format_hms(3605), "1h\u20090m\u20095s")
        self.assertEqual(ud.format_hms(60), "1m\u20090s")
        self.assertEqual(ud.format_hms(10), "10s")
        self.assertEqual(ud.format_hms(0), "0s")
        self.assertEqual(ud.format_hms(-5), "0s")
        self.assertEqual(ud.format_pct(100 - 99.4), "0.6%")
        self.assertEqual(ud.format_pct(9.0), "9%")
        self.assertEqual(ud.format_pct(16.0), "16%")
        self.assertEqual(ud.format_pct(100 * (1 - 0.757)), "24.3%")
        self.assertEqual(ud.format_pct(99.96), "99.9%")
        self.assertAlmostEqual(ud.left_pct(99.96), 0.1)
        p_txt, p_cls = ud.pace_status(99.96, 50.0)
        self.assertEqual(p_cls, "gap-neg")
        self.assertIn("49.9%", p_txt)
        self.assertEqual(ud.format_pct(100.0), "100%")
        self.assertEqual(ud.format_pct(-0.04), "0%")
        self.assertEqual(ud.format_pct(125.4), "125.4%")
        # Non-exhausted 99.96% in HTML & text_report (including summary line 1) must never display 100%,
        # and negative-zero -0.04% must display 0% (never -0%).
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        c = ud.Card("OpenAI Codex", "codex", "official", [
            ud.Window("168h", 99.96, at + dt.timedelta(days=3.5), duration_s=7 * 86400),
        ], [], None, at)
        c_neg0 = ud.Card("Claude Duet", "duet.json", "manual", [
            ud.Window("credit", -0.04, None),
        ], [], None, at)
        self.assertEqual(ud.worst(c), "99%")
        self.assertEqual(ud.worst(c_neg0), "0%")
        page = ud.html_page([c], at=at)
        body = page[page.index("<body>"):page.index("<script>")]
        self.assertIn('class="row"', body)
        self.assertNotIn("is-exhausted", body)
        self.assertIn("width:99.9%", body)
        self.assertIn(">99.9%<", body)
        txt = ud.text_report([c, c_neg0], at=at)
        self.assertIn("OpenAI Codex 99%", txt.splitlines()[0])
        self.assertIn("Claude Duet 0%", txt.splitlines()[0])
        self.assertNotIn("-0%", txt)
        self.assertIn("99.9%", txt)
        self.assertIn("0.1%", txt)
        self.assertNotIn("100%", txt)
        self.assertNotIn("100.0%", txt)

    def test_css_cascade_and_no_cli_args(self):
        """Replicata: inspect CSS cascade order (dark mode + state modifiers + alignment/forced-colors +
        inline Duet edit), text_report error label, and passing unexpected CLI args.
        Expectata: CSS rules are sound, text_report uses L['checked'] for error cards, and passing any
        CLI argument fails loudly with Latin L['no_cli_args']."""
        c_err = ud.Card("Claude Duet", "duet.json", "manual", [], [], "missing", NOW)
        page = ud.html_page([c_err], at=NOW)
        self.assertIn('<html lang="en">', page)
        style = page[page.index("<style>"):page.index("</style>")]
        self.assertIn("color-scheme: light dark;", style)
        self.assertGreater(style.index("@media (prefers-color-scheme: dark)"), style.index(":root"))
        for var in ("--c-orange", "--c-pink", "--c-blue", "--c-green", "--c-purple", "--c-yellow", "--c-teal"):
            self.assertEqual(style.count(f"{var}:"), 2, f"expected light+dark definition for {var}")
        self.assertGreater(style.index(".row.is-exhausted"), style.index(".fill"))
        self.assertGreater(style.index(".row.is-error"), style.index(".clip"))
        self.assertRegex(style, r"\.row-head\s*\{[^}]*margin-bottom:\s*9px")
        self.assertRegex(style, r"\.name\s*\{[^}]*align-items:\s*baseline")
        self.assertRegex(style, r"\.dot\s*\{[^}]*align-self:\s*center")
        self.assertRegex(style, r"\.reset\s*\{[^}]*margin-left:\s*auto")
        self.assertRegex(style, r"\.row\.is-exhausted\s+\.now\s*\{[^}]*background:\s*var\(--text-muted\)")
        self.assertNotRegex(style, r"\.row\.is-exhausted\s+\.now\s*\{[^}]*opacity:")
        self.assertRegex(style, r"\.refresh-btn\s*\{[^}]*border:\s*1px solid transparent")
        self.assertRegex(style, r"\.status\.is-refresh-error\s+\.refresh-btn\s*\{[^}]*border-color:\s*var\(--err-border\)")
        self.assertRegex(style, r"\.duet-btn\s*\{[^}]*justify-self:\s*end")
        self.assertRegex(style, r"\.duet-input\s*\{[^}]*right:\s*-6px[^}]*width:\s*calc\(11ch \+ 12px\)[^}]*padding:\s*0 5px[^}]*box-shadow:\s*0 0 0 3px var\(--bg\)")
        self.assertNotIn('inputMode = "decimal"', page)
        fc = style[style.index("@media (forced-colors: active)"):]
        self.assertRegex(fc, r"\.dot\s*\{[^}]*background:\s*CanvasText[^}]*box-shadow:\s*none")
        self.assertRegex(fc, r"\.row\.is-error\s+\.dot\s*\{[^}]*CanvasText")
        self.assertRegex(fc, r"\.row\.is-exhausted\s+\.fill,\s*\.row\.is-exhausted\s+\.dot\s*\{[^}]*GrayText[^}]*opacity:\s*1")
        self.assertRegex(fc, r"\.clip\s*\{[^}]*border:")
        self.assertNotRegex(fc, r"\.fill\s*\{[^}]*border:")
        self.assertRegex(fc, r"\.row\.is-exhausted\s+\.now\s*\{[^}]*background:\s*CanvasText[^}]*Canvas")
        self.assertNotIn(".duet-btn", fc)
        self.assertRegex(fc, r"\.duet-input:focus\s*\{[^}]*outline:\s*2px solid Highlight")
        self.assertRegex(fc, r"\.duet-input:disabled,\s*\.refresh-btn:disabled\s*\{[^}]*opacity:\s*1")
        self.assertRegex(fc, r"\.duet-input\.is-duet-error,\s*\.status\.is-refresh-error\s+\.refresh-btn\s*\{[^}]*border-style:\s*dashed")
        txt = ud.text_report([c_err], at=NOW)
        self.assertIn(ud.L["checked"].strip(), txt)
        self.assertNotIn(ud.L["as_of"].split("{")[0], txt)
        with self.assertRaises(AssertionError) as ctx:
            ud.main(["--serve"])
        self.assertIn(ud.L["no_cli_args"], str(ctx.exception))

    def test_minimal_ui_models_colors_ordering_and_strict_visible_text(self):
        """Replicata: run write_dashboard() with all five services (including Claude seven_day_breakdown and 5h bursts).
        Expectata: exact 7 model names + color tokens, sorted behind-pace first, no <h1>/<h2>/subbars/bursts,
        live thin-space countdowns and Fetched age + refresh button + editable Claude Duet button, and ZERO extra visible words."""
        class VisibleText(html.parser.HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_body = False
                self.skip = 0
                self.texts = []
            def handle_starttag(self, tag, attrs):
                if tag == "body":
                    self.in_body = True
                elif tag in ("script", "style"):
                    self.skip += 1
            def handle_endtag(self, tag):
                if tag == "body":
                    self.in_body = False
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
        with h.env(), mock.patch.object(ud, "fetch_json", lambda u, hdr: claude_with_bd):
            with mock.patch.object(ud, "now", return_value=t_run):
                cards, _ = ud.write_dashboard()
            self.assertFalse(any(c.error for c in cards))
            with open(ud.html_path(), encoding="utf-8") as f:
                page = f.read()

        body = page[page.index("<body>"):page.index("<script>")]
        self.assertNotIn("<h1", body)
        self.assertNotIn("<h2", body)
        self.assertNotIn("Claude Code", body)
        self.assertNotIn("Chats", body)
        self.assertNotIn("five_hour", body)
        self.assertNotIn("5h", body)

        expected_models = {
            "Claude Fable": "--c-orange",
            NON_FABLE: "--c-pink",
            "Codex": "--c-blue",
            "Gemini": "--c-green",
            "Antigravity Opus/GPT": "--c-purple",
            "Claude Duet": "--c-yellow",
            "Copilot": "--c-teal",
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
        self.assertIn(f'aria-label="43.8%, {ud.L["duet_aria"]}"', body)
        # Fetched timestamp clamps >= NOW.
        m_fetched = re.search(r'data-fetched-at="(\d+)"', body)
        self.assertIsNotNone(m_fetched)
        self.assertGreaterEqual(int(m_fetched.group(1)), int(NOW.timestamp() * 1000))
        self.assertIn('class="refresh-btn"', body)
        self.assertIn(f'aria-label="{ud.L["refresh_aria"]}"', body)
        self.assertIn("<svg", body)

        # Only reading ages can contribute bare durations to the approved visible text.
        rows = self.rows(page)
        self.assertEqual(set(rows), set(expected_models))
        for label, row in rows.items():
            self.assertEqual(row.count('data-as-of="'), 1, label)
            self.assertRegex(row, r'<button [^>]*data-refresh="[^"]+"')
        ages = re.findall(r'<time [^>]*data-as-of="\d+"[^>]*>([^<]+)</time>', body)
        self.assertEqual(len(ages), len(rows))
        for age in ages:
            self.assertRegex(age, r"^(?:\d+[dhm]\u2009)*\d+s$")

        # Every single visible text node in <body> must belong exclusively to the approved set.
        vt = VisibleText()
        vt.feed(page)
        self.assertTrue(vt.texts)
        allowed_re = re.compile(
            r"^(?:"
            r"\d+(?:\.\d+)?%"
            r"|—"
            r"|Resets in (?:\d+[dhms]\u2009)*\d+s"
            r"|Fetched (?:\d+[dhms]\u2009)*\d+s ago"
            r")$"
        )
        for age in ages:
            vt.texts.remove(age)
        for text in vt.texts:
            self.assertTrue(
                text in expected_models or allowed_re.match(text),
                f"unapproved visible text in minimal UI: {text!r}",
            )

    def test_exhausted_overage_and_error_rows_minimal_ui(self):
        """Replicata: render 100% exhausted row, >100% overage row, errored Claude Duet, and errored Claude plan.
        Expectata: exhausted/overage rows use is-exhausted with fill capped at 100.0% and exact pct text;
        errored services emit their exact model names with is-error, em-dash, data-error, no fill/now,
        and zero visible error prose."""
        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        c_agy = ud.Card("Antigravity", "agy", "official", [
            ud.Window("Claude and GPT models weekly", 100.0, at + dt.timedelta(days=5), duration_s=7 * 86400),
            ud.Window("Gemini Models weekly", 125.4, at + dt.timedelta(days=4), duration_s=7 * 86400),
        ], [], None, at)
        c_duet = ud.Card("Claude Duet", "duet.json", "manual", [], [], "missing duet file", at)
        c_claude = ud.Card("Claude plan", "api", "unofficial", [], [], "HTTP 401", at)
        page = ud.html_page([c_agy, c_duet, c_claude], at=at)
        body = page[page.index("<body>"):page.index("<script>")]
        self.assertEqual(body.count('class="row is-exhausted"'), 2)
        self.assertIn(">100%<", body)
        self.assertIn(">125.4%<", body)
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
        Expectata: no raw <script> or attribute injection into HTML or inline JS."""
        xss = '</script><script>alert("x")</script>" onmouseover="x'
        c = ud.Card(xss, xss, "unofficial", [ud.Window(xss, 50.0, NOW + dt.timedelta(days=2), xss, duration_s=7 * 86400)],
                    [xss], None, NOW)
        c_err = ud.Card(xss, xss, "manual", [], [], xss, NOW)
        page = ud.html_page([c, c_err], at=NOW)
        self.assertEqual(page.count("<script>"), 1)
        self.assertEqual(page.count("</script>"), 1)
        self.assertNotIn("<script>alert", page)
        self.assertNotIn('" onmouseover="x', page)

    @staticmethod
    def send(handler_cls, raw):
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
        return status, headers, body.decode("utf-8", errors="replace")

    def test_refresh_one_service_preserves_other_snapshots_and_poll_deadline(self):
        """Replicata: click Gemini just before a full poll, with Claude and Codex cached.
        Expectata: both Antigravity rows change once. The poll is still due on schedule.
        Resultata if red: unrelated reads, stale sibling, double-split weekly total or a postponed poll."""
        reset = NOW + dt.timedelta(days=4)

        def card(service, values, when):
            windows = [ud.Window(name, pct, reset, duration_s=604800) for name, pct in values]
            return ud.Card(service, "src", "official", windows, [], None, when)

        later = NOW + dt.timedelta(seconds=ud.POLL_S - 1)
        agy = ["Gemini Models weekly", "Claude and GPT models weekly"]
        initial = [card("Claude plan", [("seven_day", 9), ("Fable weekly", 16)], NOW),
                   card("OpenAI Codex", [("168h", 22)], NOW),
                   card("Antigravity", zip(agy, [90, 80]), NOW)]
        fresh = card("Antigravity", zip(agy, [0, 32]), later)
        with Home().env(), mock.patch.object(ud, "now", return_value=NOW) as clock, \
                mock.patch.object(ud, "fetch_json", fake_fetch), \
                mock.patch.object(ud, "all_cards", return_value=initial) as full, \
                mock.patch.object(ud, "antigravity_card", return_value=fresh) as read:
            cards, at = ud.write_dashboard(initial)
            handler = ud.make_handler(cards, at)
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
            full.assert_not_called()
            page = self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            self.assertIn(f'data-fetched-at="{int(NOW.timestamp() * 1000)}"', page)
            rows = self.rows(page)
            self.assertEqual(next(iter(rows)), "Gemini")
            for label, pct, stamp in [("Gemini", 0, later), ("Antigravity Opus/GPT", 32, later),
                                      (NON_FABLE, 2, NOW), ("Claude Fable", 16, NOW), ("Codex", 22, NOW)]:
                self.assertIn(f'>{pct}%<', rows[label])
                self.assertIn(f'data-as-of="{int(stamp.timestamp() * 1000)}"', rows[label])
            clock.return_value = NOW + dt.timedelta(seconds=ud.POLL_S)
            self.assertEqual(self.send(handler, b"POST /poll HTTP/1.0\r\n" + auth)[0], 204)
            full.assert_called_once_with()

    def test_duet_retry_uses_saved_time(self):
        """Replicata: Duet starts missing. Save an entry and click the row refresh an hour later.
        Expectata: the error clears and the reading is an hour old.
        Resultata if red: a local reread makes an old manual balance look current."""
        with Home().env(), mock.patch.object(ud, "now", return_value=NOW) as clock, \
                mock.patch.object(ud, "all_cards") as full:
            cards, at = ud.write_dashboard([ud.duet_card()])
            handler = ud.make_handler(cards, at)
            before = self.rows(self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2])["Claude Duet"]
            self.assertIn("is-error", before)
            path = re.search('data-refresh="([^"]+)"', before)[1]
            ud.set_duet(7, 100)
            clock.return_value = NOW + dt.timedelta(hours=1)
            code, _, _ = self.send(handler, f"POST {path} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode())
            self.assertEqual(code, 204)
            after = self.rows(self.send(handler, b"GET / HTTP/1.0\r\n\r\n")[2])["Claude Duet"]
            self.assertIn(">7%<", after)
            self.assertIn(f'>{ud.format_hms(3600)}<', after)
            full.assert_not_called()

    def test_serve_get_post_refresh_and_post_duet(self):
        """Replicata: send raw HTTP wire requests through make_handler() for GET /, POST /refresh,
        and POST /duet (with valid/invalid payloads, missing X-Refresh, non-loopback Host, and errors).
        Expectata: GET / returns 200 with Cache-Control: no-store; CSRF/Host guards return 403;
        POST /refresh updates HTML (204); POST /duet rejects malformed input (400) and on valid
        '56.40/500' saves duet.json and refreshes dashboard.html (204); unknown paths return 404."""
        send = self.send

        def post_duet(handler_cls, payload, hdrs="X-Refresh: 1\r\n"):
            raw_body = payload.encode("utf-8")
            return send(handler_cls, (
                f"POST /duet HTTP/1.0\r\n{hdrs}Content-Length: {len(raw_body)}\r\n\r\n"
            ).encode("iso-8859-1") + raw_body)

        at = dt.datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
        calls = [0]

        def fake_cards():
            calls[0] += 1
            pct = 10.0 if calls[0] == 1 else 25.0
            return [
                ud.duet_card(),
                ud.Card("OpenAI Codex", "codex", "official", [
                    ud.Window("168h", pct, at + dt.timedelta(days=5), duration_s=7 * 86400),
                ], [], None, at),
            ]

        with Home().env(), mock.patch.object(ud, "all_cards", fake_cards):
            ud.write_dashboard()
            handler_cls = ud.make_handler()
            code, hdrs, body = send(handler_cls, b"GET / HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 200)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertIn(">10%<", body)
            # Missing X-Refresh header must be rejected (CSRF guard).
            code, _, _ = send(handler_cls, b"POST /refresh HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 403)
            code, _, _ = post_duet(handler_cls, "56.40/500", hdrs="")
            self.assertEqual(code, 403)
            self.assertEqual(calls[0], 1)
            # Valid POST /refresh triggers re-fetch and updates dashboard.html.
            code, hdrs, _ = send(handler_cls, b"POST /refresh HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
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
            self.assertFalse(os.path.exists(ud.duet_path()))
            # Valid POST /duet saves duet.json, re-renders dashboard.html, and returns 204.
            code, hdrs, _ = post_duet(handler_cls, "56.40/500")
            self.assertEqual(code, 204)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertEqual(calls[0], 3)
            code, _, body = send(handler_cls, b"GET / HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 200)
            self.assertIn(">11.3%<", body)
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
                code, _, _ = send(handler_cls, f"POST /refresh HTTP/1.1\r\nHost: {bad_host}\r\nX-Refresh: 1\r\n\r\n".encode())
                self.assertEqual(code, 403, bad_host)
                code, _, _ = post_duet(handler_cls, "1/500", hdrs=f"Host: {bad_host}\r\nX-Refresh: 1\r\n")
                self.assertEqual(code, 403, bad_host)
            self.assertEqual(calls[0], 3)
            # Replicata: two visible tabs become due together. Only one provider fetch is needed.
            # A protected poll must use an existing fresh snapshot, unlike a manual refresh.
            poll = b"POST /poll HTTP/1.0\r\nX-Refresh: 1\r\n\r\n"
            self.assertEqual(send(handler_cls, b"POST /poll HTTP/1.0\r\n\r\n")[0], 403)
            self.assertEqual(send(handler_cls, poll)[0], 204)
            self.assertEqual(calls[0], 3)
            # A file touched after the fetch must not send a stale tab into a reload loop.
            due = ud.now() + dt.timedelta(seconds=ud.POLL_S + 1)
            with mock.patch.object(ud, "now", return_value=due):
                self.assertEqual(send(handler_cls, poll)[0], 204)
                self.assertEqual(send(handler_cls, poll)[0], 204)
                self.assertEqual(calls[0], 4)
            self.assertEqual(send(handler_cls, poll.replace(b"/poll", b"/refresh"))[0], 204)
            self.assertEqual(calls[0], 5)
            # Missing dashboard.html returns 404; refresh write failure returns 500 (never 0-byte drop).
            os.unlink(ud.html_path())
            code, _, _ = send(handler_cls, b"GET / HTTP/1.0\r\n\r\n")
            self.assertEqual(code, 404)
            with mock.patch.object(ud, "write_dashboard", side_effect=OSError("disk full")):
                code, _, _ = send(handler_cls, b"POST /refresh HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
            self.assertEqual(code, 500)

    def test_atomic_write_cleans_up_tmp_on_failure(self):
        """Replicata: os.replace raises OSError inside write_dashboard and set_duet.
        Expectata: OSError propagates and no orphaned .tmp file remains in data_dir."""
        with Home().env(), mock.patch.object(ud, "all_cards", return_value=[]), \
                mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                ud.write_dashboard()
            with self.assertRaises(OSError):
                ud.set_duet(56.4, 500)
            leftovers = [n for n in os.listdir(ud.data_dir()) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_main_zero_cli_args_serves_and_opens_browser(self):
        """Replicata: run main([]) with zero CLI arguments and mocked server/browser.
        Expectata: writes dashboard.html, opens http://127.0.0.1:8765/ in the browser, prints
        serving URL, closes server on Ctrl-C, and returns 0 when all cards succeed."""
        closed = [False]
        opened = []
        class FakeServer:
            def serve_forever(self):
                raise KeyboardInterrupt
            def server_close(self):
                closed[0] = True

        buf = io.StringIO()
        with Home(duet={"used_usd": 1, "limit_usd": 500, "updated": NOW.isoformat()}).env(), \
                mock.patch.object(ud, "fetch_json", fake_fetch), \
                mock.patch.object(ud, "make_server", return_value=FakeServer()), \
                mock.patch("webbrowser.open", side_effect=opened.append), \
                contextlib.redirect_stdout(buf):
            code = ud.main([])
            wrote_html = os.path.exists(ud.html_path())
        url = f"http://127.0.0.1:{ud.DEFAULT_PORT}/"
        self.assertEqual(code, 0)
        self.assertTrue(wrote_html)
        self.assertTrue(closed[0])
        self.assertEqual(opened, [url])
        self.assertIn(url, buf.getvalue())
        # If webbrowser.open raises, server_close must still run (no listening socket leak).
        closed[0] = False
        with Home(duet={"used_usd": 1, "limit_usd": 500, "updated": NOW.isoformat()}).env(), \
                mock.patch.object(ud, "fetch_json", fake_fetch), \
                mock.patch.object(ud, "make_server", return_value=FakeServer()), \
                mock.patch("webbrowser.open", side_effect=RuntimeError("no browser")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                ud.main([])
        self.assertTrue(closed[0])

    def test_times_in_pacific(self):
        """Replicata: format 02:00 UTC Dec 12. Expectata: 6:00 PM PST Fri Dec 11."""
        t = dt.datetime(2026, 12, 12, 2, 0, tzinfo=UTC)
        self.assertIn("6:00 PM", ud.local(t))  # 02:00 UTC = 18:00 PST the day before
        self.assertIn("Fri Dec 11", ud.local(t))

    def test_exit_code_nonzero_when_any_card_errors(self):
        """Replicata: no Duet file. Expectata: main([]) returns nonzero and writes dashboard.html."""
        class FakeServer:
            def serve_forever(self):
                raise KeyboardInterrupt
            def server_close(self):
                pass
        h = Home()
        with h.env(), mock.patch.object(ud, "fetch_json", fake_fetch), \
                mock.patch.object(ud, "make_server", return_value=FakeServer()), \
                mock.patch("webbrowser.open"):
            with contextlib.redirect_stdout(io.StringIO()):
                code = ud.main([])
            self.assertNotEqual(code, 0)
            self.assertTrue(os.path.exists(ud.html_path()))

    def test_exit_code_zero_when_all_cards_ok(self):
        """Replicata: all five services succeed. Expectata: main([]) returns 0."""
        class FakeServer:
            def serve_forever(self):
                raise KeyboardInterrupt
            def server_close(self):
                pass
        h = Home(duet={"used_usd": 1, "limit_usd": 500, "updated": NOW.isoformat()})
        with h.env(), mock.patch.object(ud, "fetch_json", fake_fetch), \
                mock.patch.object(ud, "make_server", return_value=FakeServer()), \
                mock.patch("webbrowser.open"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ud.main([]), 0)

    def test_epoch_rejects_bool(self):
        """Replicata: epoch(True). Expectata: AssertionError, not 1970-01-01T00:00:01Z."""
        with self.assertRaises(AssertionError):
            ud.epoch(True)

    def test_countdown_subsecond_past_is_past(self):
        """Replicata: reset time 0.5s ago. Expectata: L['past'], not 'post 0d 0h 0m'."""
        self.assertEqual(ud.countdown(ud.now() - dt.timedelta(milliseconds=500)), ud.L["past"])

    def test_negative_pct_bar_clamped_to_zero(self):
        """Replicata: window with negative used_pct. Expectata: bar width clamped to 0.0%."""
        c = ud.Card("Test", "src", "manual", [ud.Window("w", -20.0, None)], [], None, NOW)
        page = ud.html_page([c], at=NOW)
        self.assertIn("width:0.0%", page)
        self.assertNotIn("width:-", page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
