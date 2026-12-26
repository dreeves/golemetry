"""Offline quals for banked resets and extra usage."""
import datetime as dt
import json
import re
import unittest
from unittest import mock

from dashboard_quals import inspect_page, inspect_window
from quals import HIGH_CONTRAST, NOW, epoch, iso, CODEX_FIXTURE, CLAUDE_FIXTURE, COPILOT_FIXTURE, Home, codex_reply
import guts


class BenefitsQuals(unittest.TestCase):
    @staticmethod
    def codex(summary, **limits):
        data = dict(CODEX_FIXTURE, rateLimitResetCredits=summary, rateLimits=dict(CODEX_FIXTURE["rateLimits"], **limits))
        h = Home(codex=False)
        h.fake_codex({".codex-personal": codex_reply("OpenAI Codex", data)})
        with h.env():
            return guts.codex_card("OpenAI Codex")

    @staticmethod
    def reading(service, extra, **usage):
        with mock.patch.object(guts, "claude_token", return_value="FAKE"), mock.patch.object(guts, "now", return_value=NOW), \
                mock.patch.object(guts, "fetch_json", return_value=dict(CLAUDE_FIXTURE, extra_usage=extra, **usage)):
            return guts.claude_card(service)

    def claude(self, extra):
        return guts.dashboard_card(self.reading("Claude plan", extra))

    @staticmethod
    def resets(*hours):
        return {"availableCount": len(hours), "credits": [
            {"resetType": "codexRateLimits", "status": "available", "id": "secret",
             "expiresAt": None if h is None else epoch(h)} for h in hours]}

    def test_expiring_reset_prioritizes_current_quota(self):
        """Replicata: 56% left for 100 hours, plus a reset expiring in 24 hours.
        Expectata: use 56 points over the next day. Spending the reset can restart the whole week.
        Resultata if red: the extra incentive is lost or a whole extra week gets counted twice."""
        other = guts.Card("Codex Team", [guts.Window("168h", 50, NOW + dt.timedelta(hours=50), 604800)], NOW)
        card = self.codex(self.resets(24))
        ranked, unranked = guts.priority_rows([card, other], NOW)
        self.assertEqual([r.card.service for r in ranked], ["OpenAI Codex", "Codex Team"])
        self.assertAlmostEqual(ranked[0].urgency, (.56 * 168 / 24) / (24 / 24))
        self.assertFalse(unranked)
        self.assertEqual(ranked[0].window.resets_at.timestamp(), epoch(100))
        badges = guts.benefits_html(card, NOW)
        self.assertIn(str(epoch(24) * 1000), badges)
        self.assertIn("↺ 1", badges)
        self.assertNotIn("secret", badges)

    def test_multiple_credit_deadlines(self):
        """Replicata: resets expire in 60 and 48 hours, then two more next month.
        Expectata: the second deadline requires a whole intervening refill within 60 hours.
        Resultata if red: sorting changes when response order changes, or distant resets inflate urgency."""
        card = self.codex(self.resets(60, 48, 110, 115))
        ranked, _ = guts.priority_rows([card], NOW)
        self.assertAlmostEqual(ranked[0].urgency, (1.56 * 168 / 60) / (60 / 24))
        self.assertEqual(guts.live_benefits(card, NOW).resets, 4)
        later = NOW + dt.timedelta(hours=48)
        self.assertEqual(guts.live_benefits(card, later).resets, 3)
        self.assertNotIn(str(epoch(48) * 1000), guts.benefits_html(card, later))

    def test_partial_or_missing_inventory(self):
        """Replicata: counted resets with no details, capped details, no expiry, a past expiry or no summary.
        Expectata: only actual future expirations affect pace. The reset pill always renders, grayed out
        at 0 or — instead of suppressed.
        Resultata if red: unknown expiration becomes a false deadline, or zero/missing hides the pill."""
        for summary, count in [({"availableCount": 3}, 3), (dict(self.resets(None), availableCount=4), 4),
                               (self.resets(-1, 0, 101), 1), (self.resets(), 0), (None, None)]:
            with self.subTest(summary=summary):
                card = self.codex(summary)
                ranked, _ = guts.priority_rows([card], NOW)
                self.assertAlmostEqual(ranked[0].urgency, (.56 * 168 / 100) / (100 / 24))
                badges = guts.benefits_html(card, NOW)
                self.assertEqual(guts.live_benefits(card, NOW).resets, count)
                [pill] = re.findall(r'<[^>]*class="benefits-badge reset-credit[^"]*"[^>]*>[^<]*<', badges)
                self.assertIn(f">↺ {'—' if count is None else count}<", pill)
                self.assertEqual("is-muted" in pill, not count)

    def test_reset_pill_urgency_and_claude_link(self):
        """Replicata: a reset expiring in 8 days, 7 days, 2 days, 24 hours, 1 hour, 0 resets, and Claude.
        Expectata: >7d is normal, <=7d is orange (is-soon), <=1d is red (is-urgent), 0/Claude is grayed
        out, and Claude's reset pill itself links to Claude's usage settings.
        Resultata if red: expiring resets lack urgency cues or Claude's pill isn't a link."""
        cues = [(8 * 24, []), (7 * 24, ["is-soon"]), (48, ["is-soon"]), (24, ["is-urgent"]), (1, ["is-urgent"]), (0, ["is-muted"])]
        seen = inspect_page([self.codex(self.resets(8 * 24))], """
          const pill = document.querySelector('.benefits-badge.reset-credit'), start = Date.now();
          return """ + json.dumps([hours for hours, _ in cues]) + """.map(hours => {
            Date.now = () => start + (8 * 24 - hours) * 3600e3;
            window.dispatchEvent(new Event('resize'));
            return [hours, ['is-muted', 'is-soon', 'is-urgent'].filter(c => pill.classList.contains(c))];
          });
        """)
        self.assertEqual(seen, [[hours, cue] for hours, cue in cues])
        claude_badges = guts.benefits_html(self.claude(dict(is_enabled=False)), NOW)
        [pill] = re.findall(r'<a [^>]*class="benefits-badge reset-credit[^"]*"[^>]*>[^<]*</a>', claude_badges)
        self.assertIn('href="https://claude.ai/settings/usage"', pill)
        self.assertIn("is-muted", pill)
        self.assertIn(">↺ —<", pill)

    def test_invalid_inventory_is_an_error(self):
        """Replicata: a boolean count or malformed expiry arrives.
        Expectata: fail that account's read. Resultata if red: the row offers a phantom refill."""
        for summary in ({"availableCount": True}, {"availableCount": -1}, self.resets(2) | {"credits": 0},
                        self.resets(2) | {"credits": [{"resetType": "codexRateLimits", "status": "available",
                                                      "expiresAt": False}]}):
            self.assertTrue(self.codex(summary).error)

    def test_currency_precision_and_shared_spend(self):
        """Replicata: Claude reports extra spend in a currency with zero, two or three decimal places.
        Expectata: USD displays with $, other currencies keep their code, spent and cap scale once per
        account, and the pill links to Claude's usage page.
        Resultata if red: spending is counted twice, USD is not shortened to $, or minor units aren't scaled."""
        for code, places, label, cap in (("USD", 2, "$12.34", "$100.00"), ("JPY", 0, "JPY 1234", "10000"),
                                         ("KWD", 3, "KWD 1.234", "10.000")):
            with self.subTest(code=code):
                extra = dict(is_enabled=True, used_credits=1234, monthly_limit=10000, utilization=12.34,
                             currency=code, decimal_places=places)
                card = self.claude(extra)
                self.assertEqual(len(card.windows), 3)
                badges = guts.benefits_html(card, NOW)
                [pill] = re.findall(r'<a [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*</a>', badges)
                self.assertIn(f">{label}<", pill)
                self.assertNotIn("is-muted", pill)
                self.assertIn(cap, pill)
                self.assertIn("12.34%", pill)
                self.assertIn('href="https://claude.ai/settings/usage"', pill)
                if code == "USD":
                    self.assertNotIn("USD", pill)
                self.assertEqual(len(guts.priority_rows([card], NOW)[0]), 2)

    def test_uncapped_extra_and_unreported_currency(self):
        """Replicata: reported spend without a cap or a unit, then a disabled account.
        Expectata: raw units remain visible without inventing $, and disabled accounts show grayed-out $0.
        Resultata if red: a made-up dollar amount appears, or disabled accounts suppress the pill."""
        card = self.claude(dict(is_enabled=True, used_credits=500, monthly_limit=None, utilization=None))
        badges = guts.benefits_html(card, NOW)
        [pill] = re.findall(r'<a [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*</a>', badges)
        self.assertIn("500", pill)
        self.assertNotIn("USD", pill)
        self.assertNotIn("$", pill)
        disabled = guts.benefits_html(self.claude(dict(is_enabled=False)), NOW)
        [zero] = re.findall(r'<a [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*</a>', disabled)
        self.assertIn(">$0<", zero)
        self.assertIn("is-muted", zero)
        self.assertIn('href="https://claude.ai/settings/usage"', zero)

    def test_extra_usage_pill_on_every_service(self):
        """Replicata: render rows for services with zero extra usage.
        Expectata: every service gets a grayed-out $0 pill, linked to its usage page when one exists.
        Resultata if red: some rows omit the $0 pill or link to the wrong provider."""
        for service, url in [
            ("Claude plan", "https://claude.ai/settings/usage"),
            ("Claude Team", "https://claude.ai/settings/usage"),
            ("Claude Duet", "https://claude.ai/settings/usage"),
            ("OpenAI Codex", "https://chatgpt.com/codex/settings/usage"),
            ("Codex Team", "https://chatgpt.com/codex/settings/usage"),
            ("GitHub Copilot", "https://github.com/settings/billing"),
            ("Antigravity", None),
        ]:
            with self.subTest(service=service):
                badges = guts.benefits_html(guts.Card(service, [], NOW), NOW)
                [pill] = re.findall(r'<[^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*<', badges)
                self.assertIn(">$0<", pill)
                self.assertIn("is-muted", pill)
                if url:
                    self.assertIn(f'href="{url}"', pill)
                else:
                    self.assertNotIn("href=", pill)

    def test_zero_extra_spend_stays_muted(self):
        """Replicata: enabled zero-spend reports across Claude (used_credits=None & utilization=0,
        and non-USD JPY zero spend with cap), Codex (individualLimit used='0.00'), and Copilot
        (overage_permitted=True with overage_count=0).
        Expectata: USD/unitless/percentage zeros render grayed-out $0; non-USD zero keeps its own unit
        instead of mixing $0 with a JPY cap; invalid Codex cap fields fail loudly.
        Resultata if red: zero spend looks active, $0 mixes with JPY, or None renders as '$None'."""
        for label, card, want_text, want_muted in [
            ("claude pct zero", self.claude(dict(is_enabled=True, used_credits=None, utilization=0)), "$0", True),
            ("claude usd zero", self.claude(dict(is_enabled=True, used_credits=0, monthly_limit=10000,
                                                 utilization=0, currency="USD", decimal_places=2)), "$0", True),
            ("claude jpy zero", self.claude(dict(is_enabled=True, used_credits=0, monthly_limit=10000,
                                                 utilization=0, currency="JPY", decimal_places=0)), "JPY 0", False),
            ("codex usd zero", self.codex(None, individualLimit={"unit": "usd", "limit": "100", "used": "0.00"}),
             "$0", True),
        ]:
            with self.subTest(label=label):
                badges = guts.benefits_html(card, NOW)
                [pill] = re.findall(r'<a [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*</a>', badges)
                self.assertIn(f">{want_text}<", pill)
                self.assertEqual("is-muted" in pill, want_muted)
                if "jpy" in label:
                    self.assertNotIn("$0", pill)
        premium = dict(COPILOT_FIXTURE["quota_snapshots"]["premium_interactions"],
                       overage_count=0, overage_permitted=True)
        with mock.patch.object(guts, "copilot_usage", return_value={**COPILOT_FIXTURE, "quota_snapshots": {"premium_interactions": premium}}):
            cop = guts.copilot_card()
        [pill] = re.findall(r'<a [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*</a>',
                            guts.benefits_html(cop, NOW))
        self.assertIn(">$0<", pill)
        self.assertIn("is-muted", pill)
        self.assertTrue(self.codex(None, individualLimit={"unit": "usd", "limit": "100", "used": None}).error)

    # $27.75 of $100 spent on extra usage, which is switched on.
    SPENDING = dict(is_enabled=True, used_credits=2775, monthly_limit=10000, utilization=27.75, currency="USD", decimal_places=2)

    def used(self, extra, hours, week, fable):
        """The page while Claude Code is signed in to the personal account. This account and Team have both used so much, in percent,
        of their five hours, which end in two hours, of the week, and of Fable's half of it."""
        part = lambda used, reset: dict(utilization=used, utilization_precise=used, resets_at=iso(reset))
        scoped = dict(group="weekly", percent=fable, percent_precise=fable, resets_at=iso(70), scope={"model": {"display_name": "Fable"}})
        shares = dict(limit_index=0, used_percent_of_weekly=fable / 2, allowance_percent_of_weekly=50)
        cards = [self.reading(service, extra, five_hour=part(hours, 2), seven_day=part(week, 70), limits=[scoped],
                              weekly_scoped_shares=[shares]) for service in ("Claude plan", "Claude Team")]
        return guts.html_page(cards, at=NOW, active={"Claude plan"})

    def test_amount_is_red_while_further_use_costs_money(self):
        """Replicata: use up Claude's week, only Fable's half of it, or only the five hours, with extra usage switched on. Look at the
        dollar amounts, and again three hours later.
        Expectata: the amount is red on each row that can only be used for money now, even if nothing was spent so far. It isn't if no tool
        is signed in to the account, if only the five hours were used up and are over, if extra usage is off, or if it has reached its cap.
        Resultata if red: money goes out unnoticed, or the page warns of it when nothing can be spent."""
        on, fable, both = self.SPENDING, ["Claude Fable"], ["Claude Fable", "Claude non-Fable"]
        for used, extra, now, later in (((31, 100, 72), on, both, both),
                                        ((31, 100, 72), dict(on, used_credits=0, utilization=0), both, both),
                                        ((31, 100, 72), dict(on, monthly_limit=None, utilization=None), both, both),
                                        ((31, 100, 72), dict(on, used_credits=None), both, both),
                                        ((31, 70, 100), on, fable, fable),
                                        ((100, 58, 72), on, both, []),
                                        ((31, 58, 72), on, [], []),
                                        ((31, 100, 72), dict(on, used_credits=10000, utilization=100), [], []),
                                        ((31, 100, 72), dict(on, is_enabled=False), [], [])):
            with self.subTest(used=used, extra=extra):
                self.assertEqual(inspect_window(self.used(extra, *used), """
                  const probe = doc.body.appendChild(doc.createElement('i'));
                  probe.style.color = 'var(--err)';
                  return [0, 3 * 3600].map(seconds => {
                    at(1280, 800, seconds);
                    return Array.from(doc.querySelectorAll('.row')).filter(row => {
                      const {color, opacity} = view.getComputedStyle(row.querySelector('.extra-usage'));
                      return color === view.getComputedStyle(probe).color && opacity === '1';
                    }).map(row => row.querySelector('.name').innerText.trim()).sort();
                  });
                """), [now, later])

    def test_red_amount_has_its_own_edge_in_a_high_contrast_theme(self):
        """Replicata: use up the week of two Claude accounts, or only their five hours, with extra usage switched on. Claude Code is
        signed in to one of them. Turn on a high-contrast theme, which replaces all colors by a few. Look at the amounts, and again three
        hours later. Do that with extra usage switched off, too.
        Expectata: while further use costs money, that account's amounts have another edge than those of the other one, even if nothing
        was spent so far. The bars don't move when that changes.
        Resultata if red: with the theme, nothing tells that further use costs money, or the page warns of it when nothing can be spent,
        or it jumps sideways by itself."""
        on = self.SPENDING
        for used, extra, *costly in (((31, 100, 72), dict(on, used_credits=0, utilization=0), True, True),
                                     ((100, 58, 72), on, True, False),
                                     ((31, 100, 72), dict(on, is_enabled=False), False, False)):
            with self.subTest(used=used, extra=extra):
                looks = inspect_window(self.used(extra, *used), """
                  const edges = rows => Array.from(doc.querySelectorAll(rows + ' .extra-usage'), amount => {
                    const {borderTopStyle, borderTopWidth} = view.getComputedStyle(amount);
                    return `${borderTopWidth} ${borderTopStyle}`;
                  });
                  return [0, 3 * 3600].map(seconds => {
                    at(1280, 800, seconds);
                    return [edges('.row.is-active'), edges('.row:not(.is-active)'), doc.querySelector('.row-meter').getBoundingClientRect().left];
                  });
                """, HIGH_CONTRAST)
                self.assertEqual([(len(in_use), len(others)) for in_use, others, _ in looks], [(2, 2)] * 2)
                self.assertEqual([set(in_use).isdisjoint(others) for in_use, others, _ in looks], costly)
                self.assertEqual(looks[0][2], looks[1][2])

    def test_codex_spending_in_credits(self):
        """Replicata: a workspace caps what each member may use beyond the quota. It counts in credits, as Codex does when
        it names no unit.
        Expectata: the credits used, with the cap in the tooltip. Without a cap, none used is the grayed-out $0.
        Resultata if red: credits look like dollars, or a zero without a cap looks like spending."""
        credits = guts.L["credits"]
        for used, limit, text, budget, muted in (("120.5", "500", f"{credits} 120.5", "500", False),
                                                 ("0", "500", f"{credits} 0", "500", False),
                                                 ("7", "unlimited", f"{credits} 7", "∞", False),
                                                 ("0", "unlimited", "$0", "∞", True)):
            with self.subTest(used=used, limit=limit):
                badges = guts.benefits_html(self.codex(None, individualLimit={"used": used, "limit": limit}), NOW)
                [(cls, tip, shown)] = re.findall(r'class="benefits-badge extra-usage([^"]*)".*? data-tip="([^"]*)"[^>]*>([^<]*)<', badges)
                self.assertEqual((shown, "is-muted" in cls), (text, muted))
                self.assertIn(budget, tip)

    def test_balance_and_spend_are_distinct(self):
        """Replicata: Codex reports a credit balance and separate per-member spend control.
        Expectata: spend displays as a $ pill linked to Codex usage settings without balance clutter,
        independent of free reset counts and ordinary quota percentages.
        Resultata if red: a paid balance inflates spend or breaks ordinary weekly usage."""
        card = self.codex(None, credits={"hasCredits": True, "unlimited": False, "balance": "78.55"},
                          individualLimit={"unit": "usd", "limit": "100", "used": "8.50", "resetsAt": epoch(7)})
        badges = guts.benefits_html(card, NOW)
        [pill] = re.findall(r'<a [^>]*class="benefits-badge extra-usage[^"]*"[^>]*>[^<]*</a>', badges)
        self.assertIn(">$8.50<", pill)
        self.assertIn("$100", pill)
        self.assertIn('href="https://chatgpt.com/codex/settings/usage"', pill)
        self.assertNotIn("USD", pill)
        self.assertNotIn("78.55", badges)
        self.assertEqual(guts.priority_rows([card], NOW)[0][0].window.used_pct, 44)

    def test_undisclosed_credit_balance(self):
        """Replicata: an account has extra credits but the app-server omits the balance.
        Expectata: the weekly usage still displays. Resultata if red: an optional field blanks the row."""
        card = self.codex(None, credits={"hasCredits": True, "unlimited": False, "balance": None})
        self.assertIsNone(card.error)
        self.assertEqual(guts.priority_rows([card], NOW)[0][0].window.used_pct, 44)

    def test_spending_never_becomes_a_recurring_window(self):
        """Replicata: the extra-usage item includes a cap date alongside utilization.
        Expectata: the expense stays separate. Resultata if red: its date creates a second usage bar."""
        card = self.claude(dict(is_enabled=True, used_credits=500, monthly_limit=10000, utilization=5,
                               resets_at=(NOW + dt.timedelta(days=8)).isoformat()))
        self.assertEqual(len(card.windows), 3)
        self.assertIn("500", guts.benefits_html(card, NOW))

    def test_uncapped_spend_still_needs_valid_currency_precision(self):
        """Replicata: an uncapped extra-usage item includes a fractional precision.
        Expectata: reject the field while parsing. Resultata if red: uncapped spend can be mis-scaled."""
        with self.assertRaises(AssertionError):
            guts.parse_claude({"extra_usage": dict(is_enabled=True, used_credits=500, monthly_limit=None,
                                                    utilization=None, decimal_places=.5)})

    def test_copilot_overage_is_separate(self):
        """Replicata: Copilot includes paid overage and ordinary credits used in one snapshot.
        Expectata: only the overage appears as extra usage. Resultata if red: all credits appear as spend."""
        premium = dict(COPILOT_FIXTURE["quota_snapshots"]["premium_interactions"],
                       overage_count=4.75, overage_permitted=True, credits_used=328)
        with mock.patch.object(guts, "copilot_usage", return_value={**COPILOT_FIXTURE, "quota_snapshots": {"premium_interactions": premium}}):
            card = guts.copilot_card()
        badges = guts.benefits_html(card, NOW)
        self.assertIn("4.75", badges)
        self.assertNotIn("328", badges)


if __name__ == "__main__":
    unittest.main()
