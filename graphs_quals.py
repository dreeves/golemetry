"""Storage and browser quals for the expandable usage graphs."""
import datetime as dt
import json
import re
import tempfile
import unittest

import quotidiguts as q


START = dt.datetime(2026, 11, 1, 8, tzinfo=dt.UTC)
HOUR = dt.timedelta(hours=1)


def reading(hours, used, *, service="OpenAI Codex", reset=168):
    return q.Card(service, [q.Window("168h", used, START + reset * HOUR, 168 * 3600)], START + hours * HOUR)


def piece(card, history=None, extra=""):
    w = card.windows[0]
    return q.disclosure(card, w, q.bar_meta(card, w.name)[0], history, extra)


def inspect(parts, expression):
    from quals import browser_dom
    page = (f'<!doctype html><html><head><style>:root{{--font:system-ui}}{q.GRAPH_CSS}</style></head><body>'
            f'<main style="width:210px;margin-left:24px;--accent:#236cdf;--bg:white">{parts}</main>'
            f'<script>{q.GRAPH_JS}</script></body></html>')
    checks = ('<output></output><script>document.querySelector("output").textContent = '
              f'JSON.stringify((() => {{ {expression} }})());</script>')
    return json.loads(re.search(r'<output>(.*?)</output>', browser_dom(page, START, checks))[1])


class GraphQuals(unittest.TestCase):
    def test_history(self):
        """Replicata: poll both logins, redraw, hit an error, then roll one login over.
        Expectata: each graph has only that login's distinct readings in the current period.
        Resultata if red: another account, duplicate, invented zero or old quota enters a graph."""
        a, b = reading(1, 7.35), reading(1, 15, service="Codex METU")
        with tempfile.TemporaryDirectory() as d:
            q.record_history(d, [a, b])
            q.record_history(d, [a, b])
            q.record_history(d, [q.Card(a.service, [], START + 2 * HOUR, error="x")])
            a = reading(3, 12)
            a.windows.append(q.Window("5h", 99, START + 5 * HOUR, 18000, burst=True))
            history = q.record_history(d, [a, b])
            self.assertEqual(sorted([p for _, p in seq] for seq in history.values()), [[7.35, 12], [15]])
            a = reading(169, 2, reset=336)
            history = q.record_history(d, [a, b])
            self.assertEqual(sorted([p for _, p in seq] for seq in history.values()), [[2], [15]])

    def test_split(self):
        """Replicata: the same Claude login starts reporting a split budget midweek.
        Expectata: each half starts with its own usage, excluding losses.
        Resultata if red: the weekly pool is graphed as non-Fable or losses as Fable use."""
        week = q.Window("seven_day", 80, START + 168 * HOUR, 604800)
        a = q.Card("Claude plan", [week], START + HOUR)
        with tempfile.TemporaryDirectory() as d:
            q.record_history(d, [a])
            b = q.Card(a.service, [week, q.Window("Fable weekly", 40, week.resets_at, 604800)], START + 2 * HOUR)
            history = q.record_history(d, [q.dashboard_card(b)])
            self.assertEqual(sorted([p for _, p in seq] for seq in history.values()), [[40], [120]])

    def test_plot(self):
        """Replicata: expand a week across fall-back on a narrow screen, then inspect the first point.
        Expectata: the red line spans the full period and reaches 100% even with overage.
        Actual observations start at 25% elapsed and finish at 75%. The selected value is accessible.
        Resultata if red: a fictitious line starts at zero, or the target or readings drift."""
        with tempfile.TemporaryDirectory() as d:
            q.record_history(d, [reading(42, 24.5)])
            a = reading(126, 125)
            markup = piece(a, q.record_history(d, [a]), '<span id="extra">42</span>')
        result = inspect(markup, """
            const d = document.querySelector("details"), s = d.querySelector("summary");
            const closed = !d.open;
            s.click();
            const plot = d.querySelector("[role=slider]"), line = d.querySelector(".target");
            const before = plot.getAttribute("aria-valuetext");
            plot.dispatchEvent(new KeyboardEvent("keydown", {key:"ArrowLeft"}));
            const after = plot.getAttribute("aria-valuetext");
            const points = Array.from(d.querySelector("polyline").points, p => [p.x,p.y]);
            return [closed, d.open, Boolean(s.ariaLabel), d.scrollWidth <= d.clientWidth,
                    d.querySelector("#extra").getClientRects().length > 0,
                    ["x1","y1","x2","y2"].map(k => Number(line.getAttribute(k))), points, before, after];
        """)
        self.assertEqual(result[:6], [True] * 5 + [[0, 100, 100, 20]])
        self.assertEqual(len(result[6]), 2)
        for point, expected in zip(result[6], [[25, 80.4], [75, 0]], strict=True):
            for coord, want in zip(point, expected, strict=True):
                self.assertAlmostEqual(coord, want, places=4)
        self.assertIn("125%", result[7])
        self.assertIn("24.5%", result[8])

    def test_scrub(self):
        """Replicata: readings cluster at the start of a period. Point 30% across it and move away.
        Expectata: the closest reading by time, then the latest on leaving.
        Resultata if red: nearest by index shows the wrong sample, or an old value stays selected."""
        with tempfile.TemporaryDirectory() as d:
            for t, p in ((1, 11), (2, 25), (4, 44), (140, 83)):
                card = reading(t, p)
                history = q.record_history(d, [card])
            markup = piece(card, history)
        result = inspect(markup, """
            document.querySelector("summary").click();
            const plot = document.querySelector("[role=slider]");
            const box = plot.getBoundingClientRect();
            plot.dispatchEvent(new PointerEvent("pointerdown", {clientX: box.left + .3 * box.width}));
            const selection = plot.getAttribute("aria-valuetext");
            plot.dispatchEvent(new PointerEvent("pointerleave", {pointerType:"mouse"}));
            return [selection, plot.getAttribute("aria-valuetext")];
        """)
        self.assertIn("44%", result[0])
        self.assertIn("83%", result[1])

    def test_untimed(self):
        """Replicata: expand Duet with a single reading and another row with a missing login.
        Expectata: both disclose details. Only Duet plots a point and neither invents a reset.
        Resultata if red: untimed usage gets a misleading deadline or blank graph."""
        duet = q.Card("Claude Duet", [q.Window("credit", 55, None)], START)
        missing = q.Card("Claude plan", [q.Window("missing", None, None)], START, error="x")
        values = inspect(piece(duet) + piece(missing, extra='<span id="help"></span>'), """
            return Array.from(document.querySelectorAll("details"), d => {
                d.querySelector("summary").click();
                return [d.open, !!d.querySelector(".target"), !!d.querySelector("#help"),
                        d.querySelector("polyline")?.points.length ?? 0];
            });
        """)
        self.assertEqual(values, [[True, False, False, 1], [True, False, True, 0]])

    def test_remember(self):
        """Replicata: refresh with a different row first and the second graph previously open.
        Expectata: only the previously opened login expands.
        Resultata if red: reading order resets or moves the disclosure."""
        a, b = piece(reading(2, 1)), piece(reading(2, 1, service="Codex METU"))
        flags = inspect(a + b, """
            const main = document.querySelector("main"), [a, b] = main.children;
            a.querySelector("summary").click();
            a.dispatchEvent(new Event("toggle"));
            a.removeAttribute("open");
            main.innerHTML = b.outerHTML + a.outerHTML;
        """ + q.GRAPH_JS + """
            return Array.from(document.querySelectorAll("details"), d => d.open);
        """)
        self.assertEqual(flags, [False, True])

    def test_estimated_deadline_outside_observations(self):
        """Replicata: a weekly estimate is still 169 hours away, or the service reports a closed period.
        Expectata: show the real observation without making up an in-period date or a pace.
        Resultata if red: expanding the bar gives an empty disclosure or a point outside the graph."""
        for hour in (-1, 169):
            with self.subTest(hour=hour):
                card = reading(hour, 32)
                markup = piece(card)
                self.assertIn(str(int(card.as_of.timestamp() * 1000)), markup)
                self.assertIn("32%", markup)
                self.assertNotIn('class="target"', markup)

    def test_shared_week_has_one_start(self):
        """Replicata: a Claude split pool reports a 96-hour week, 26 hours elapsed.
        Expectata: both halves draw the same full period. Resultata if red: one red line starts
        a full three days earlier and the corresponding pace and rank disagree."""
        from quals import CLAUDE_FIXTURE, NOW, iso
        data = dict(CLAUDE_FIXTURE, seven_day_breakdown={"window_started_at": iso(-26), "rows": []})
        windows, _ = q.parse_claude(data)
        page = q.html_page([q.Card("Claude plan", windows, NOW)], at=NOW)
        starts = re.findall(r'<figure [^>]*data-start="(\d+)"', page)
        self.assertEqual(starts, [str(int((NOW - 26 * HOUR).timestamp() * 1000))] * 2)
