"""Quals for account-wide token counts returned by the dashboard's own Codex app-servers."""
import datetime as dt
import os
import sys
import time
import unittest
from unittest import mock

import quotidiguts as ud


def usage(lifetime, daily):
    return {"summary": {"lifetimeTokens": lifetime}, "dailyUsageBuckets": daily, "threadUsage": None}


class TokenQuals(unittest.TestCase):
    def test_each_account_has_its_own_totals(self):
        """Replicata: request both Codex cards, one with sparse daily buckets and one with none.
        Expectata: one app-server per account, its own lifetime and exact dates including a zero.
        Resultata if red: no tokens, mixed accounts, lost precision, or synthetic dates."""
        from quals import Home, codex_reply, CODEX_FIXTURE, CODEX_METU_FIXTURE
        h = Home(codex=False)
        own = usage(2**53 + 1, [{"startDate": "2026-12-10", "tokens": 333},
                                {"startDate": "2026-12-14", "tokens": 0}])
        h.fake_codex({
            ".codex-personal": dict(codex_reply("OpenAI Codex", CODEX_FIXTURE), usage={"result": own}),
            ".codex-metu": dict(codex_reply("Codex METU", CODEX_METU_FIXTURE), usage={"result": usage(0, [])}),
        })
        with h.env():
            a, b = (ud.codex_card(s) for s in ("OpenAI Codex", "Codex METU"))
            self.assertEqual(h.codex_runs(), [".codex-personal", ".codex-metu"])
        self.assertEqual((a.error, b.error, a.tokens.error, b.tokens.error), (None, None, None, None))
        self.assertEqual((a.tokens.lifetime, b.tokens.lifetime), (2**53 + 1, 0))
        self.assertEqual(a.tokens.daily, {dt.date(2026, 12, 10): 333, dt.date(2026, 12, 14): 0})
        self.assertEqual(b.tokens.daily, {})

    def test_independently_optional_fields(self):
        """Replicata: ask for daily usage with no lifetime, or lifetime without daily usage.
        Expectata: unknown stays unknown and available totals survive.
        Resultata if red: a blank account acquires a zero or a good reading disappears."""
        live = ud.codex_tokens(usage(None, [{"startDate": "2026-12-12", "tokens": 126}]))
        self.assertEqual((live.lifetime, live.daily), (None, {dt.date(2026, 12, 12): 126}))
        for report in [usage(5, None), {"summary": {"lifetimeTokens": 5}}]:
            total = ud.codex_tokens(report)
            self.assertEqual((total.lifetime, total.daily), (5, None))

    def test_bad_readings_spare_the_quota(self):
        """Replicata: valid quota, followed by a refused usage RPC, invalid dates or bad counts.
        Expectata: the weekly quota survives, with a separate token error.
        Resultata if red: bad token counts appear as real or one failed call erases both readings."""
        from quals import Home, codex_reply, CODEX_FIXTURE, by_name
        day = {"startDate": "2026-12-14", "tokens": 9}
        odd = [usage(True, []), usage(-1, []), usage(1.1, []), usage(9, {}), usage(9, [day, day]),
               usage(9, [dict(day, startDate="2026-02-30")]), usage(9, [dict(day, tokens=False)]),
               usage(9, [dict(day, tokens=-1)])]
        for reply in [{"error": {"code": -32601}}, *({"result": r} for r in odd)]:
            with self.subTest(reply=reply):
                h = Home(codex=False)
                h.fake_codex({".codex-personal": dict(codex_reply("OpenAI Codex", CODEX_FIXTURE), usage=reply)})
                with h.env():
                    c = ud.codex_card("OpenAI Codex")
                self.assertEqual((c.error, by_name(c)["168h"].used_pct), (None, 44))
                self.assertTrue(c.tokens.error)
                self.assertEqual((c.tokens.daily, c.tokens.lifetime), (None, None))

    def test_unanswered_usage_has_its_own_deadline(self):
        """Replicata: the app-server answers the quota call, then stalls on the usage call.
        Expectata: stop waiting at the shorter token deadline and keep the quota.
        Resultata if red: a token outage can block a whole refresh until the main deadline."""
        from quals import Home, codex_reply, CODEX_FIXTURE, by_name
        h = Home(codex=False)
        h.codex_script(f"""#!{sys.executable}
import json, sys, time
for line in sys.stdin:
    m = json.loads(line)
    if m['method'] == 'initialize':
        print(json.dumps({{'id': m['id'], 'result': {{}}}}), flush=True)
    if m['method'] == 'account/rateLimits/read':
        print(json.dumps(dict({codex_reply('OpenAI Codex', CODEX_FIXTURE)!r}, id=m['id'])), flush=True)
    if m['method'] == 'account/usage/read':
        time.sleep(5)
""")
        with h.env(), mock.patch.object(ud, "TOKEN_TIMEOUT_S", 0.1):
            start = time.monotonic()
            c = ud.codex_card("OpenAI Codex")
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual((c.error, by_name(c)["168h"].used_pct), (None, 44))
        self.assertTrue(c.tokens.error)
        self.assertIn(ud.L["codex_timeout"].format(s="0.1"), c.tokens.error)

    def test_refused_usage_call_says_why_and_for_which_login(self):
        """Replicata: the quota call succeeds, then the app-server refuses the usage call in its own words.
        Expectata: the token diagnostic carries those words and the login's folder.
        Resultata if red: the diagnostic names only a kind of error, such as "AssertionError", so nothing
        says what failed or for which of the two logins."""
        from quals import Home, codex_reply, CODEX_FIXTURE
        said = "failed to fetch account token usage: 503 Service Unavailable"
        h = Home(codex=False)
        h.fake_codex({".codex-personal": dict(codex_reply("OpenAI Codex", CODEX_FIXTURE),
                                              usage={"error": {"code": -32603, "message": said}})})
        with h.env():
            c = ud.codex_card("OpenAI Codex")
        self.assertIsNone(c.error)
        self.assertIn(said, c.tokens.error)
        self.assertIn(os.path.join(h.dir, ".codex-personal"), c.tokens.error)

    def test_calendar_coverage(self):
        """Replicata: the source reports two dates including a zero and a third day still in progress.
        Expectata: show the sum of completed dates without today's tokens, coverage fraction, or footnote.
        Resultata if red: today leaks into the total or removed coverage/footnote clutter returns."""
        from quals import NOW, OutputQuals
        date = NOW.date()
        card = OutputQuals.codex_week("OpenAI Codex", 25)
        card.tokens = ud.TokenUsage(500, {date - dt.timedelta(days=3): 0,
                                         date - dt.timedelta(days=2): 189, date: 305})
        table = ud.token_table([card], NOW)
        self.assertIn("189", table)
        self.assertNotIn("494", table)
        self.assertNotIn("<small>", table)
        self.assertNotIn("<p>", table)
