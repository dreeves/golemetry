"""Offline quals for banked resets and extra usage."""
import datetime as dt
import unittest
from unittest import mock

from quals import NOW, epoch, CODEX_FIXTURE, CLAUDE_FIXTURE, COPILOT_FIXTURE, Home, codex_reply
import quotidiguts as ud


class BenefitsQuals(unittest.TestCase):
    @staticmethod
    def codex(summary, **limits):
        data = dict(CODEX_FIXTURE, rateLimitResetCredits=summary, rateLimits=dict(CODEX_FIXTURE["rateLimits"], **limits))
        h = Home(codex=False)
        h.fake_codex({".codex-personal": codex_reply("OpenAI Codex", data)})
        with h.env():
            return ud.codex_card("OpenAI Codex")

    @staticmethod
    def claude(extra):
        with mock.patch.object(ud, "claude_token", return_value=("FAKE", None)), \
                mock.patch.object(ud, "fetch_json", return_value=dict(CLAUDE_FIXTURE, extra_usage=extra)):
            return ud.dashboard_card(ud.claude_card("Claude plan"))

    @staticmethod
    def resets(*hours):
        return {"availableCount": len(hours), "credits": [
            {"resetType": "codexRateLimits", "status": "available", "id": "secret",
             "expiresAt": None if h is None else epoch(h)} for h in hours]}

    def test_expiring_reset_prioritizes_current_quota(self):
        """Replicata: 56% left for 100 hours, plus a reset expiring in 24 hours.
        Expectata: use 56 points over the next day. Spending the reset can restart the whole week.
        Resultata if red: the extra incentive is lost or a whole extra week gets counted twice."""
        other = ud.Card("Codex METU", [ud.Window("168h", 50, NOW + dt.timedelta(hours=50), 604800)], NOW)
        card = self.codex(self.resets(24))
        ranked, unranked = ud.priority_rows([card, other], NOW)
        self.assertEqual([r.card.service for r in ranked], ["OpenAI Codex", "Codex METU"])
        self.assertAlmostEqual(ranked[0].pace, .56 * 168 / 24)
        self.assertFalse(unranked)
        self.assertEqual(ranked[0].window.resets_at.timestamp(), epoch(100))
        badge, details = ud.benefits_html(card, NOW)
        self.assertIn(str(epoch(24) * 1000), details)
        self.assertIn("1", badge)
        self.assertNotIn("secret", details + badge)

    def test_multiple_credit_deadlines(self):
        """Replicata: resets expire in 60 and 48 hours, then two more next month.
        Expectata: the second deadline requires a whole intervening refill within 60 hours.
        Resultata if red: sorting changes when response order changes, or distant resets inflate urgency."""
        card = self.codex(self.resets(60, 48, 110, 115))
        ranked, _ = ud.priority_rows([card], NOW)
        self.assertAlmostEqual(ranked[0].pace, 1.56 * 168 / 60)
        self.assertEqual(ud.live_benefits(card, NOW).resets, 4)
        later = NOW + dt.timedelta(hours=48)
        self.assertEqual(ud.live_benefits(card, later).resets, 3)
        self.assertNotIn(str(epoch(48) * 1000), ud.benefits_html(card, later)[1])

    def test_partial_or_missing_inventory(self):
        """Replicata: counted resets with no details, capped details, no expiry, a past expiry or no summary.
        Expectata: only actual future expirations affect pace. A missing count differs from zero.
        Resultata if red: unknown expiration becomes a false deadline, or the inventory is understated."""
        for summary, count in [({"availableCount": 3}, 3), (dict(self.resets(None), availableCount=4), 4),
                               (self.resets(-1, 0, 101), 1), (self.resets(), 0), (None, None)]:
            with self.subTest(summary=summary):
                card = self.codex(summary)
                ranked, _ = ud.priority_rows([card], NOW)
                self.assertAlmostEqual(ranked[0].pace, .56 * 168 / 100)
                badge, details = ud.benefits_html(card, NOW)
                self.assertEqual(ud.live_benefits(card, NOW).resets, count)
                if count is None:
                    self.assertNotIn("reset-credit", details)
                else:
                    self.assertIn(str(count), details)
                self.assertEqual(bool(badge), bool(count))

    def test_invalid_inventory_is_an_error(self):
        """Replicata: a boolean count or malformed expiry arrives.
        Expectata: fail that account's read. Resultata if red: the row offers a phantom refill."""
        for summary in ({"availableCount": True}, {"availableCount": -1}, self.resets(2) | {"credits": 0},
                        self.resets(2) | {"credits": [{"resetType": "codexRateLimits", "status": "available",
                                                      "expiresAt": False}]}):
            self.assertTrue(self.codex(summary).error)

    def test_currency_precision_and_shared_spend(self):
        """Replicata: Claude reports extra spend in a currency with zero, two or three decimal places.
        Expectata: spent and cap amounts scale once per account, staying outside the weekly quota rows.
        Resultata if red: spending is counted twice or a minor unit is displayed as a whole currency unit."""
        for code, places, used, limit in (("USD", 2, "12.34", "100.00"), ("JPY", 0, "1234", "10000"),
                                          ("KWD", 3, "1.234", "10.000")):
            with self.subTest(code=code):
                extra = dict(is_enabled=True, used_credits=1234, monthly_limit=10000, utilization=12.34,
                             currency=code, decimal_places=places)
                card = self.claude(extra)
                self.assertEqual(len(card.windows), 3)
                badge, details = ud.benefits_html(card, NOW)
                for text in (code, used):
                    self.assertIn(text, badge)
                self.assertIn(limit, details)
                self.assertIn("12.34%", details)
                self.assertEqual(len(ud.priority_rows([card], NOW)[0]), 2)

    def test_uncapped_extra_and_unreported_currency(self):
        """Replicata: reported spend without a cap or a unit, then a disabled account.
        Expectata: raw units remain visible, with a link to Claude's own reset inventory.
        Resultata if red: a made-up dollar amount appears, or the disabled account inherits spend."""
        card = self.claude(dict(is_enabled=True, used_credits=500, monthly_limit=None, utilization=None))
        _, details = ud.benefits_html(card, NOW)
        self.assertIn("500", details)
        self.assertNotIn("USD", details)
        self.assertIn("https://claude.ai/settings/usage", details)
        self.assertFalse(ud.benefits_html(self.claude(dict(is_enabled=False)), NOW)[0])

    def test_balance_and_spend_are_distinct(self):
        """Replicata: Codex reports a credit balance and separate per-member spend control.
        Expectata: both are visible, independent of free reset counts and ordinary quota percentages.
        Resultata if red: a paid balance looks like a free reset or already spent money."""
        card = self.codex(None, credits={"hasCredits": True, "unlimited": False, "balance": "78.55"},
                          individualLimit={"unit": "usd", "limit": "100", "used": "8.50", "resetsAt": epoch(7)})
        _, details = ud.benefits_html(card, NOW)
        for text in ("78.55", "8.50", "USD", "100"):
            self.assertIn(text, details)
        self.assertNotIn("reset-credit", details)
        self.assertEqual(ud.priority_rows([card], NOW)[0][0].window.used_pct, 44)

    def test_undisclosed_credit_balance(self):
        """Replicata: an account has extra credits but the app-server omits the balance.
        Expectata: the weekly usage still displays. Resultata if red: an optional field blanks the row."""
        card = self.codex(None, credits={"hasCredits": True, "unlimited": False, "balance": None})
        self.assertIsNone(card.error)
        self.assertEqual(ud.priority_rows([card], NOW)[0][0].window.used_pct, 44)

    def test_spending_never_becomes_a_recurring_window(self):
        """Replicata: the extra-usage item includes a cap date alongside utilization.
        Expectata: the expense stays separate. Resultata if red: its date creates a second usage bar."""
        card = self.claude(dict(is_enabled=True, used_credits=500, monthly_limit=10000, utilization=5,
                               resets_at=(NOW + dt.timedelta(days=8)).isoformat()))
        self.assertEqual(len(card.windows), 3)
        self.assertIn("500", ud.benefits_html(card, NOW)[1])

    def test_uncapped_spend_still_needs_valid_currency_precision(self):
        """Replicata: an uncapped extra-usage item includes a fractional precision.
        Expectata: reject the field while parsing. Resultata if red: uncapped spend can be mis-scaled."""
        with self.assertRaises(AssertionError):
            ud.parse_claude({"extra_usage": dict(is_enabled=True, used_credits=500, monthly_limit=None,
                                                  utilization=None, decimal_places=.5)})

    def test_copilot_overage_is_separate(self):
        """Replicata: Copilot includes paid overage and ordinary credits used in one snapshot.
        Expectata: only the overage appears as extra usage. Resultata if red: all credits appear as spend."""
        premium = dict(COPILOT_FIXTURE["quota_snapshots"]["premium_interactions"],
                       overage_count=4.75, overage_permitted=True, credits_used=328)
        with mock.patch.object(ud, "copilot_usage", return_value={"quota_snapshots": {"premium_interactions": premium}}):
            card = ud.copilot_card()
        _, details = ud.benefits_html(card, NOW)
        self.assertIn("4.75", details)
        self.assertNotIn("328", details)


if __name__ == "__main__":
    unittest.main()
