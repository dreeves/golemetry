"""Storage and browser quals for the expandable usage graphs."""
import contextlib
import datetime as dt
import html
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest import mock

import guts
from quals import browser_dom, clock_set_to


START = dt.datetime(2026, 11, 1, 8, tzinfo=dt.UTC)
HOUR = dt.timedelta(hours=1)


def reading(hours, used, *, service="OpenAI Codex", reset=168):
    return guts.Card(service, [guts.Window("168h", used, START + reset * HOUR, 168 * 3600)], START + hours * HOUR)


def piece(card, history=None, extra=""):
    w = card.windows[0]
    return guts.disclosure(card, w, guts.bar_meta(card, w.name)[0], history, extra)


def inspect(parts, expression):
    page = (f'<!doctype html><html><head><meta charset="utf-8"><style>:root{{--font:system-ui}}{guts.GRAPH_CSS}</style></head><body>'
            f'<main style="width:210px;margin-left:24px;--accent:#236cdf;--bg:white">{parts}</main>'
            f'<script>{guts.GRAPH_JS}</script></body></html>')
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
            guts.record_history(d, [a, b])
            guts.record_history(d, [a, b])
            guts.record_history(d, [guts.Card(a.service, [], START + 2 * HOUR, error="x")])
            a = reading(3, 12)
            a.windows.append(guts.Window("5h", 99, START + 5 * HOUR, 18000, burst=True))
            history = guts.record_history(d, [a, b])
            self.assertEqual(sorted([p for _, p in seq] for seq in history.values()), [[7.35, 12], [15]])
            a = reading(169, 2, reset=336)
            history = guts.record_history(d, [a, b])
            self.assertEqual(sorted([p for _, p in seq] for seq in history.values()), [[2], [15]])

    def test_long_history_takes_no_more_than_its_share_of_work(self):
        """Replicata: nobody has started this week of Codex and Claude METU yet. The dashboard has read both 500 times, then 2000
        times. Draw the page each time, and count SQLite's steps.
        Expectata: four times the readings take about four times the steps.
        Resultata if red: the steps grow with the square of the history, so after some months each redraw takes minutes."""
        def steps(readings):
            cards = [guts.Card(service, [guts.Window(quota, 0, None, 168 * 3600) for quota in quotas], START)
                     for service, quotas in (("OpenAI Codex", ["168h"]), ("Claude METU", ["seven_day", "Fable weekly"]))]
            count, connect = [], sqlite3.connect
            def counting(*args, **options):
                db = connect(*args, **options)
                db.set_progress_handler(lambda: count.append(1), 100)
                return db
            with tempfile.TemporaryDirectory() as d, mock.patch.object(guts, "data_dir", lambda: d):
                guts.record_history(d, cards)
                with contextlib.closing(connect(Path(d, "history.sqlite"))) as db, db:
                    db.executemany("INSERT INTO readings SELECT service, quota, 0, NULL, observed - 300 * ?, 0 FROM readings"
                                   " WHERE observed = ?", [(i, START.timestamp()) for i in range(1, readings)])
                with mock.patch.object(sqlite3, "connect", counting):
                    self.assertIn("aria-valuemax=\"%d\"" % (readings - 1), guts.draw_dashboard(cards))
            return len(count)
        self.assertLess(steps(2000) / steps(500), 6)

    def test_reading_without_a_percentage(self):
        """Replicata: one of three polls gets a reset time but no percentage.
        Expectata: the graph connects the other two.
        Resultata if red: the poll after it, or every one until the reset, ends in an error."""
        with tempfile.TemporaryDirectory() as d:
            for hours, pct in ((1, 10), (2, None), (3, 12)):
                history = guts.record_history(d, [reading(hours, pct)])
        self.assertEqual([[p for _, p in seq] for seq in history.values()], [[10, 12]])

    def test_reset_time_that_wobbles(self):
        """Replicata: poll Codex four times in one week. It gives the reset time 1 or 2 seconds later at
        the second and the last poll.
        Expectata: one graph with all four readings.
        Resultata if red: the graph is empty but for the latest reading until the next poll (seen Dec 21)."""
        with tempfile.TemporaryDirectory() as d:
            for hours, seconds in ((1, 0), (2, 2), (3, 0), (4, 1)):
                card = reading(hours, hours)
                card.windows[0].resets_at += dt.timedelta(seconds=seconds)
                history = guts.record_history(d, [card])
        self.assertEqual([[p for _, p in seq] for seq in history.values()], [[1, 2, 3, 4]])

    def test_split(self):
        """Replicata: the same Claude login starts reporting a Fable limit midweek.
        Expectata: each of the two graphs starts there, with its own models' use, excluding losses.
        Resultata if red: the weekly pool is graphed as non-Fable or losses as Fable use."""
        week = guts.Window("seven_day", 80, START + 168 * HOUR, 604800)
        a = guts.Card("Claude plan", [week], START + HOUR)
        with tempfile.TemporaryDirectory() as d:
            guts.record_history(d, [a])
            b = guts.Card(a.service, [week, guts.Window("Fable weekly", 40, week.resets_at, 604800)], START + 2 * HOUR)
            history = guts.record_history(d, [b])
            self.assertEqual(sorted([p for _, p in seq] for seq in history.values()), [[40], [60]])

    def test_history_from_before_the_bar_was_the_whole_week(self):
        """Replicata: until Dec 24, 2026, the history also had the non-Fable bar's readings, in percent of half a week. Start
        today's version on such a history, with Claude's week at 96% and Fable at 64%, last week and this week.
        Expectata: the non-Fable graph shows both weeks in percent of a whole week: 64%, not 128%.
        Resultata if red: the graph has a cliff on the day of the change, or starts over."""
        def claude(at, total, fable):
            reset = START + (168 if at < START + 168 * HOUR else 336) * HOUR
            return guts.Card("Claude plan", [guts.Window("seven_day", total, reset, 604800), guts.Window("Fable weekly", fable, reset, 604800)], at)
        cards = [claude(START + h * HOUR, 96, 64) for h in (100, 101, 268, 269)]
        with tempfile.TemporaryDirectory() as d:
            for card in cards:
                guts.record_history(d, [card])
            with contextlib.closing(sqlite3.connect(Path(d, "history.sqlite"))) as db, db:
                db.execute("INSERT INTO readings SELECT service, quota, 1, deadline, observed, 2 * pct - 64 FROM readings WHERE quota = 'seven_day'")
            history = guts.record_history(d, cards[-1:])
            shown = guts.dashboard_card(cards[-1])
            before = guts.previous_week(d, [shown])
        key = guts.history_key(shown, next(w for w in shown.windows if w.fable_limit))
        self.assertEqual([p for _, p in history[key]], [64, 64])
        self.assertEqual([[p for _, p in line] for line in before[key]], [[64, 64]])

    def test_plot(self):
        """Replicata: expand a week across fall-back on a narrow screen, then inspect the first point.
        Expectata: the red line spans the full period and reaches 100% even with overage.
        Actual observations start at 25% elapsed and finish at 75%. The selected value is accessible.
        Resultata if red: a fictitious line starts at zero, or the target or readings drift."""
        with tempfile.TemporaryDirectory() as d:
            guts.record_history(d, [reading(42, 24.5)])
            a = reading(126, 125)
            markup = piece(a, guts.record_history(d, [a]), '<span id="extra">42</span>')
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

    def test_free_reset_ends_the_stroke(self):
        """Replicata: 97% of a week are used when a free reset brings it back to 0%. After that, 5% are used. Open its graph.
        Expectata: the bold line ends at the reset, at the height it had, and starts again at 0%. It passes through every
        reading, but only a thin line goes down.
        Resultata if red: a bold stroke runs down the whole graph, as if that had been usage."""
        with tempfile.TemporaryDirectory() as d:
            for t, p in ((42, 40), (63, 97), (84, 0), (126, 5)):
                card = reading(t, p)
                history = guts.record_history(d, [card])
            markup = piece(card, history)
        strokes, points, (bold, thin) = inspect(markup, """
            document.querySelector("summary").click();
            const bold = document.querySelector(".strokes"), thin = document.querySelector("polyline");
            const read = text => text.trim().split(/[ ,]+/).map(Number);
            return [bold.getAttribute("d").split("M").slice(1).map(read), read(thin.getAttribute("points")),
                    [bold, thin].map(e => parseFloat(getComputedStyle(e).strokeWidth))];
        """)
        self.assertEqual(points, [25, 60, 37.5, 3, 50, 100, 75, 95])
        self.assertEqual(strokes, [[25, 60, 37.5, 3, 50, 3], [50, 100, 75, 95]])
        self.assertGreater(bold, 1.5 * thin)

    def test_scrub(self):
        """Replicata: readings cluster at the start of a period. Point 30% across it and move away.
        Expectata: the closest reading by time, then the latest on leaving.
        Resultata if red: nearest by index shows the wrong sample, or an old value stays selected."""
        with tempfile.TemporaryDirectory() as d:
            for t, p in ((1, 11), (2, 25), (4, 44), (140, 83)):
                card = reading(t, p)
                history = guts.record_history(d, [card])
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

    def test_scrub_between_close_readings(self):
        """Replicata: enter an amount for Duet, and another one 40 seconds later. Point a third across its graph, and then two thirds.
        Expectata: the first amount, then the second one.
        Resultata if red: the pointer is on one reading, and the number is that of the other."""
        with tempfile.TemporaryDirectory() as d:
            for seconds, used in ((0, 11), (40, 25)):
                card = guts.Card("Claude Duet", [guts.Window("credit", used, None)], START + dt.timedelta(seconds=seconds))
                history = guts.record_history(d, [card])
            markup = piece(card, history)
        self.assertEqual(inspect(markup, """
            document.querySelector("summary").click();
            const plot = document.querySelector("[role=slider]"), {left, width} = plot.getBoundingClientRect();
            return [1 / 3, 2 / 3].map(share => {
                plot.dispatchEvent(new PointerEvent("pointermove", {clientX: left + share * width, pointerType: "mouse"}));
                return parseFloat(plot.querySelector(".usage-key").textContent);
            });
        """), [11, 25])

    def test_untimed(self):
        """Replicata: expand Duet with a single reading and another row with a missing login.
        Expectata: both disclose details. Only Duet plots a point and neither invents a reset.
        Resultata if red: untimed usage gets a misleading deadline or blank graph."""
        duet = guts.Card("Claude Duet", [guts.Window("credit", 55, None)], START)
        missing = guts.Card("Claude plan", [guts.Window("missing", None, None)], START, error="x")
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
        """ + guts.GRAPH_JS + """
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
        windows, _ = guts.parse_claude(data)
        page = guts.html_page([guts.Card("Claude plan", windows, NOW)], at=NOW)
        starts = re.findall(r'<figure [^>]*data-start="(\d+)"', page.split("<footer")[0])
        self.assertEqual(starts, [str(int((NOW - 26 * HOUR).timestamp() * 1000))] * 2)

    def test_scrub_outside_observed_range(self):
        """Replicata: scrub into the future (90%) and before first data (5%) on an overage chart (125% max).
        Expectata: floating callout appears, stays clamped horizontally,
        shows muted '—' for usage and continuous red-line pace (with overage-adjusted red dot Y), keeps
        the accent dot visible, and resets on mouse pointerleave.
        Resultata if red: future/past scrubbing fails, invents a stale %, misplaces the red dot, or overflows."""
        with tempfile.TemporaryDirectory() as d:
            guts.record_history(d, [reading(42, 24.5)])
            a = reading(126, 125)
            markup = piece(a, guts.record_history(d, [a]))
        result = inspect(markup, """
            const d = document.querySelector("details");
            d.querySelector("summary").click();
            const plot = d.querySelector("[role=slider]");
            const callout = plot.querySelector(".callout");
            const dot = plot.querySelector("i");
            const paceDot = plot.querySelector(".pace-dot");
            const dates = [...d.querySelectorAll(".dates span")].map(s => s.textContent);
            const box = plot.getBoundingClientRect();
            const probe = frac => {
                plot.dispatchEvent(new PointerEvent("pointermove", {
                    clientX: box.left + frac * box.width, pointerType: "mouse"}));
                const cbox = callout.getBoundingClientRect();
                return {
                    active: plot.classList.contains("is-active"),
                    outside: plot.classList.contains("is-outside"),
                    usage: plot.querySelector(".usage-key").textContent,
                    pace: plot.querySelector(".pace-key").textContent,
                    aria: plot.getAttribute("aria-valuetext"),
                    paceTop: parseFloat(paceDot.style.top),
                    dotVisible: dot.offsetWidth > 0,
                    clamped: cbox.left >= box.left - 1 && cbox.right <= box.right + 1,
                    fits: d.scrollWidth <= d.clientWidth,
                };
            };
            const future = probe(0.9);
            const past = probe(0.05);
            plot.dispatchEvent(new PointerEvent("pointerleave", {pointerType: "mouse"}));
            return {
                dates,
                future,
                past,
                restActive: plot.classList.contains("is-active"),
                restOutside: plot.classList.contains("is-outside"),
                restAria: plot.getAttribute("aria-valuetext"),
            };
        """)
        self.assertTrue(all(result["dates"]))
        self.assertTrue(result["future"]["active"])
        self.assertTrue(result["future"]["outside"])
        self.assertEqual(result["future"]["usage"], "—")
        self.assertEqual(result["future"]["pace"], "90.0%")
        self.assertIn("—", result["future"]["aria"])
        self.assertIn("90.0%", result["future"]["aria"])
        # top = 20% at ceiling 125%; at x = 90%, y = 100 - (100 - 20) * 0.9 = 28%
        self.assertAlmostEqual(result["future"]["paceTop"], 28.0, places=1)
        self.assertTrue(result["future"]["dotVisible"])
        self.assertTrue(result["future"]["clamped"])
        self.assertTrue(result["future"]["fits"])
        self.assertTrue(result["past"]["outside"])
        self.assertEqual(result["past"]["usage"], "—")
        self.assertEqual(result["past"]["pace"], "5.0%")
        self.assertTrue(result["past"]["clamped"])
        self.assertFalse(result["restActive"])
        self.assertFalse(result["restOutside"])
        self.assertIn("125%", result["restAria"])

    def test_single_sample_timed_and_untimed(self):
        """Replicata: a timed post-reset chart with 1 reading (20% elapsed, 12%) and an untimed 1-reading Duet chart.
        Expectata: timed 1-sample chart stays visible and selectable near 20%, probes '—' in the future, and lets
        keyboard reach 0%/100% endpoints; untimed chart shows its centered timestamp in .dates and never grays out.
        Resultata if red: the sole reading disappears or becomes unreachable, or Duet loses its date at rest."""
        timed = reading(33.6, 12)  # 20% of 168h
        duet = guts.Card("Claude Duet", [guts.Window("credit", 55, None)], START)
        result = inspect(piece(timed) + piece(duet), """
            const [d1, d2] = document.querySelectorAll("details");
            d1.querySelector("summary").click();
            d2.querySelector("summary").click();
            const p1 = d1.querySelector("[role=slider]"), b1 = p1.getBoundingClientRect();
            p1.dispatchEvent(new PointerEvent("pointermove", {clientX: b1.left + 0.8 * b1.width, pointerType: "mouse"}));
            const tFuture = [p1.classList.contains("is-outside"), p1.querySelector(".usage-key").textContent,
                             p1.querySelector(".pace-key").textContent, p1.querySelector("i").offsetWidth > 0];
            p1.dispatchEvent(new PointerEvent("pointermove", {clientX: b1.left + 0.2 * b1.width, pointerType: "mouse"}));
            const tHit = [p1.classList.contains("is-outside"), p1.querySelector(".usage-key").textContent];
            p1.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowRight"}));
            const kEnd = [p1.querySelector(".usage-key").textContent, p1.querySelector(".pace-key").textContent];
            p1.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowLeft"}));
            const kMid = p1.querySelector(".usage-key").textContent;
            p1.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowLeft"}));
            const kStart = [p1.querySelector(".usage-key").textContent, p1.querySelector(".pace-key").textContent];

            const p2 = d2.querySelector("[role=slider]"), b2 = p2.getBoundingClientRect();
            const duetDates = d2.querySelector(".dates");
            p2.dispatchEvent(new PointerEvent("pointermove", {clientX: b2.left + 0.9 * b2.width, pointerType: "mouse"}));
            const uHover = [duetDates.hidden, Boolean(duetDates.firstChild.textContent),
                            p2.classList.contains("is-outside"), p2.querySelector(".usage-key").textContent];
            return {tFuture, tHit, kEnd, kMid, kStart, uHover};
        """)
        self.assertEqual(result["tFuture"], [True, "—", "80.0%", True])
        self.assertEqual(result["tHit"], [False, "12%"])
        self.assertEqual(result["kEnd"], ["—", "100.0%"])
        self.assertEqual(result["kMid"], "12%")
        self.assertEqual(result["kStart"], ["—", "0.0%"])
        self.assertEqual(result["uHover"], [False, True, False, "55.00%"])

    def test_touch_scrub_pin_cancel_and_escape(self):
        """Replicata: touch-tap in the future (including browser focus on tap), step with ArrowLeft,
        lift finger, simulate scroll pointercancel, tap again, then dismiss.
        Expectata: focus after pointerdown keeps the tapped future readout intact, ArrowLeft steps to
        the latest recorded reading, touch stays pinned after pointerup, resets on pointercancel,
        and dismisses on Escape or outside tap.
        Resultata if red: focus clobbers the tapped point, ArrowLeft skips a sample, touch readout
        vanishes under finger, scroll leaves ghost callouts, or callout can't dismiss."""
        with tempfile.TemporaryDirectory() as d:
            guts.record_history(d, [reading(42, 24.5)])
            a = reading(126, 80)
            markup = piece(a, guts.record_history(d, [a]))
        result = inspect(markup, """
            const d = document.querySelector("details");
            d.querySelector("summary").click();
            const plot = d.querySelector("[role=slider]"), box = plot.getBoundingClientRect();
            const tap = () => {
                plot.dispatchEvent(new PointerEvent("pointerdown", {
                    clientX: box.left + 0.85 * box.width, pointerType: "touch", bubbles: true}));
                plot.focus();
                plot.dispatchEvent(new PointerEvent("pointerup", {pointerType: "touch", bubbles: true}));
            };
            tap();
            const pinned = [plot.classList.contains("is-active"), plot.querySelector(".usage-key").textContent,
                            plot.querySelector(".pace-key").textContent];
            plot.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowLeft"}));
            const stepped = plot.querySelector(".usage-key").textContent;
            tap();
            plot.dispatchEvent(new PointerEvent("pointercancel", {pointerType: "touch", bubbles: true}));
            const afterCancel = [plot.classList.contains("is-active"), plot.getAttribute("aria-valuetext")];
            tap();
            document.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
            const afterEsc = plot.classList.contains("is-active");
            tap();
            document.body.dispatchEvent(new PointerEvent("pointerdown", {pointerType: "touch", bubbles: true}));
            const afterOutside = plot.classList.contains("is-active");
            return {pinned, stepped, afterCancel, afterEsc, afterOutside};
        """)
        self.assertEqual(result["pinned"], [True, "—", "85.0%"])
        self.assertEqual(result["stepped"], "80%")
        self.assertFalse(result["afterCancel"][0])
        self.assertIn("80%", result["afterCancel"][1])
        self.assertFalse(result["afterEsc"])
        self.assertFalse(result["afterOutside"])

    def test_dragging_along_a_graph(self):
        """Replicata: put a finger on a graph and slide it along. Press Escape and slide on. Then press the mouse on an earlier part of
        the graph, move it sideways and let go. (The browser sends a click then.) Then click there with a hand that shakes a little.
        Expectata: the readout follows the finger until Escape. Only the click draws a dotted line.
        Resultata if red: the readout stays where the finger first was, or each look at a graph leaves a line."""
        card = reading(84, 60)
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(21, 10), (42, 30), (84, 60)]]
        followed, lines = inspect(piece(card, {guts.history_key(card, card.windows[0]): samples}), """
          document.querySelector('summary').click();
          const p = document.querySelector('.plot'), box = p.getBoundingClientRect();
          p.setPointerCapture = () => {};
          const point = (type, fraction, pointerType, dx = 0) =>
            p.dispatchEvent(new PointerEvent(type, {clientX: box.left + box.width * fraction + dx, pointerType, bubbles: true}));
          const usage = () => p.classList.contains('is-active') && p.querySelector('.usage-key').textContent;
          point('pointerdown', 21 / 168, 'touch');
          const followed = [usage()];
          point('pointermove', 42 / 168, 'touch');
          followed.push(usage());
          document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));
          point('pointermove', 21 / 168, 'touch');
          followed.push(usage());
          const lines = [30, 3].map(dx => {
            point('pointerdown', 42 / 168, 'mouse');
            point('click', 42 / 168, 'mouse', dx);
            return p.querySelectorAll('.projection').length;
          });
          return [followed, lines];
        """)
        self.assertEqual(followed, ["10%", "30%", False])
        self.assertEqual(lines, [0, 1])

    def test_graph_that_tab_scrolls_into_view_shows_its_readout(self):
        """Replicata: press Tab on the triangle of an open row at the lower edge of the window. The graph gets the focus, and
        the browser scrolls it into view.
        Expectata: it shows its readout, as it does when it is in view already.
        Resultata if red: the scroll closes the readout that the focus has just opened. It takes an arrow key to get it
        back."""
        shown = inspect(piece(reading(84, 60)), """
          document.querySelector('summary').click();
          const plot = document.querySelector('.plot');
          plot.focus();
          window.dispatchEvent(new Event('scroll'));
          return plot.classList.contains('is-active');
        """)
        self.assertTrue(shown)

    def test_way_back_from_another_tab_opens_no_readout(self):
        """Replicata: click a graph with the mouse and move the mouse away. Go to another tab and come back, which gives the
        graph the focus again.
        Expectata: its readout stays closed.
        Resultata if red: it opens, though nobody has asked for it, and covers what is above the graph."""
        shown = inspect(piece(reading(84, 60)), """
          document.querySelector('summary').click();
          const plot = document.querySelector('.plot');
          plot.focus({focusVisible: false});
          return [document.activeElement === plot, plot.classList.contains('is-active')];
        """)
        self.assertEqual(shown, [True, False])

    def test_page_fits_a_phone_that_was_turned_upright(self):
        """Replicata: open a graph on a phone held sideways, then turn the phone upright.
        Expectata: the hidden readout moves along, so it still ends where the graph does.
        Resultata if red: the readout stays where it was on the wide screen, and the phone shrinks the whole page to 70%
        to make room for it."""
        card = reading(150, 80)
        samples = {guts.history_key(card, card.windows[0]): [((START + h * HOUR).timestamp(), p) for h, p in [(42, 24), (150, 80)]]}
        over = inspect(piece(card, samples), """
            const main = document.querySelector("main"), plot = document.querySelector(".plot");
            const over = () => plot.querySelector(".callout").getBoundingClientRect().right - plot.getBoundingClientRect().right;
            main.style.width = "700px";
            document.querySelector("summary").click();
            window.dispatchEvent(new Event("resize"));
            plot.focus();
            plot.blur();
            const wide = over();
            main.style.width = "320px";
            window.dispatchEvent(new Event("resize"));
            return [wide, over()];
        """)
        for px in over:
            self.assertLessEqual(px, 1)

    def test_readout_is_at_the_line_that_it_reads(self):
        """Replicata: point at the left end of a graph with the mouse, at its right end, and at its middle. Then make the window narrower.
        Expectata: the readout is centered on the line under the mouse, as far as the ends of the graph allow. If it's still open in
        the narrower window, it is so there, too.
        Resultata if red: the numbers stand beside a place that they are not about."""
        card = reading(150, 80)
        samples = {guts.history_key(card, card.windows[0]): [((START + h * HOUR).timestamp(), h / 2) for h in range(0, 151, 5)]}
        seen, later = inspect(piece(card, samples), """
            const main = document.querySelector("main"), plot = document.querySelector(".plot");
            const open = () => plot.classList.contains("is-active");
            const off = () => {
              const [graph, line, readout] = [".plot", ".cursor", ".callout"].map(s => document.querySelector(s).getBoundingClientRect());
              const centered = (line.left + line.right - readout.width) / 2;
              return Math.abs(readout.left - Math.max(graph.left, Math.min(centered, graph.right - readout.width)));
            };
            main.style.width = "700px";
            document.querySelector("summary").click();
            const seen = [0.01, 0.99, 0.5].map(share => {
              const {left, width} = plot.getBoundingClientRect();
              plot.dispatchEvent(new PointerEvent("pointermove", {clientX: left + share * width, pointerType: "mouse", bubbles: true}));
              return [open(), off()];
            });
            main.style.width = "400px";
            window.dispatchEvent(new Event("resize"));
            return [seen, open() && off()];
        """)
        for shown, off in seen:
            self.assertTrue(shown)
            self.assertLessEqual(off, 1)
        self.assertLessEqual(later, 1)

    def test_scrollbar_that_appears_needs_no_second_one(self):
        """Replicata: read a graph in a window that shows the whole page. Then open another one, for which the page needs a scrollbar.
        That takes 15 pixels off the graphs' width, and the browser sends no resize event.
        Expectata: the first graph's readout, hidden by now, still ends where its graph does.
        Resultata if red: it sticks out of the window, and the page can be scrolled sideways by a few pixels."""
        card = reading(150, 80)
        samples = {guts.history_key(card, card.windows[0]): [((START + h * HOUR).timestamp(), p) for h, p in [(42, 24), (150, 80)]]}
        over = inspect(piece(card, samples), """
            const main = document.querySelector("main"), plot = document.querySelector(".plot");
            main.style.width = "700px";
            document.querySelector("summary").click();
            plot.focus();
            plot.blur();
            main.style.width = "685px";
            return plot.querySelector(".callout").getBoundingClientRect().right - plot.getBoundingClientRect().right;
        """)
        self.assertLessEqual(over, 0.5)

    def test_prior_deadline_carries_over_for_unstarted_rolling_window(self):
        """Replicata: Antigravity Opus/GPT reaches 100% before its deadline, then resets to 0% with
        reset_time omitted while Gemini is still running, Claude Duet is untimed, and Codex resets early
        before its recorded future deadline.
        Expectata: prior_deadlines recovers the already-elapsed Antigravity deadline and, in place of the
        still-future canceled Codex deadline, the first reading without it (skipping untimed Duet); html_page
        ranks Antigravity Opus/GPT #1 with a negative countdown and early-reset Codex #2, keeps Duet muted
        with '— till reset', and keeps both post-reset 0% graph series separate with no red pace line.
        Resultata if red: unstarted rolling window drops to bottom with hidden timer, mixes old 100%
        samples into the new graph, or reuses a still-future canceled deadline."""
        from quals import OutputQuals, browser_dom
        old_reset = START + 168 * HOUR
        after = old_reset + 2 * HOUR
        future_codex = after + 48 * HOUR
        pre_agy = guts.Card("Antigravity", [
            guts.Window("Claude and GPT models weekly", 100.0, old_reset, duration_s=168 * 3600, group="Claude and GPT models"),
            guts.Window("Gemini Models weekly", 60.0, old_reset + 24 * HOUR, duration_s=168 * 3600, group="Gemini Models"),
        ], old_reset - HOUR)
        pre_codex = guts.Card("OpenAI Codex", [guts.Window("168h", 40.0, future_codex, duration_s=168 * 3600)], old_reset - HOUR)
        duet = guts.Card("Claude Duet", [guts.Window("credit", 12.0, None)], after)
        post_agy = guts.Card("Antigravity", [
            guts.Window("Claude and GPT models weekly", 0.0, None, duration_s=168 * 3600, group="Claude and GPT models"),
            guts.Window("Claude and GPT models 5h", 0.0, None, duration_s=5 * 3600, burst=True, group="Claude and GPT models"),
            guts.Window("Gemini Models weekly", 70.0, old_reset + 24 * HOUR, duration_s=168 * 3600, group="Gemini Models"),
        ], after)
        post_codex = guts.Card("OpenAI Codex", [guts.Window("168h", 0.0, None, duration_s=168 * 3600)], after)
        cards = [post_agy, post_codex, duet]
        with tempfile.TemporaryDirectory() as d:
            guts.record_history(d, [pre_agy, pre_codex, duet])
            history = guts.record_history(d, cards)
            deadlines = guts.prior_deadlines(d, after)
        self.assertEqual(deadlines, {("Antigravity", "Claude and GPT models weekly", False): old_reset,
                                     ("OpenAI Codex", "168h", False): after})
        self.assertEqual(history[("Antigravity", "Claude and GPT models weekly", False)], [(after.timestamp(), 0.0)])
        page = guts.html_page(cards, at=after, history=history, deadlines=deadlines)
        rows = OutputQuals.rows(page)
        self.assertEqual(list(rows), ["Antigravity Opus/GPT", "Codex", "Gemini", "Claude Duet"])
        self.assertNotIn('class="target"', rows["Antigravity Opus/GPT"])
        self.assertNotIn('class="target"', rows["Codex"])
        muted = f'— {guts.L["reset_suffix"]}' if guts.L["reset_suffix"] else "—"
        self.assertIn(f'data-resets-at="{int(after.timestamp() * 1000)}"', rows["Codex"])
        self.assertIn(f'class="reset is-muted">{muted}</span>', rows["Claude Duet"])
        dom = re.sub("</?small>", "", browser_dom(page, after))
        dom_rows = OutputQuals.rows(dom)
        idle_tail = f' {guts.L["idle_suffix"]}' if guts.L["idle_suffix"] else ""
        self.assertIn(f"−2h\u2009\u20070m\u2009\u20070s</time>{idle_tail}</span>", dom_rows["Antigravity Opus/GPT"])
        self.assertIn(guts.L["idle_tip"], dom_rows["Antigravity Opus/GPT"])
        self.assertIn('class="now" style="left:100.0%"', dom_rows["Antigravity Opus/GPT"])

    def test_idle_time_counts_from_the_end_of_the_last_clock(self):
        """Replicata: a used week runs out at its reset. The next week's clock then does one of three things. It shows 0% to
        its end. It is taken back while the quota is untouched, as Gemini's was on Dec 20. Or the provider starts the
        week over early, at 60%. After that nobody starts a week. Or the next week is used, but without a known reset. Or
        it is used, and then the provider gives neither a percentage nor a reset, before or after the reset it had given. Or
        that happens to a week that showed 0% to its end.
        Expectata: the first counts from the second reset. The second counts from the first reset, also once the reset
        that was taken back has passed. The third counts from the first reading that shows the new week, also once the
        old week's reset has passed. The fourth has no count. The others count from the second reset, but not before
        that.
        Resultata if red: "The most recent time we could've started this usage window" is off by up to a week."""
        for clock, readings, end in (
                ("shows 0% to its end", [(170, 0, 336), (335, 0, 336), (340, 0, None)], [336]),
                ("taken back", [(170, 0, 336), (175, 0, 336), (190, 0, None), (340, 0, None)], [168]),
                ("started over early", [(170, 1, 336), (250, 60, 336), (260, 0, None), (270, 0, None)], [260]),
                ("started over early", [(170, 1, 336), (250, 60, 336), (260, 0, None), (340, 0, None)], [260]),
                ("in use, reset unknown", [(170, 5, None), (200, 10, None)], []),
                ("nothing known, too early", [(170, 1, 336), (250, 60, 336), (260, None, None)], []),
                ("nothing known", [(170, 1, 336), (250, 60, 336), (340, None, None)], [336]),
                ("0%, then nothing known", [(170, 0, 336), (340, None, None)], [336])):
            with self.subTest(clock=clock), tempfile.TemporaryDirectory() as d:
                for hours, used, reset in [(100, 90, 168), *readings]:
                    card = guts.Card("OpenAI Codex", [guts.Window("168h", used, reset and START + reset * HOUR, 168 * 3600)], START + hours * HOUR)
                    guts.record_history(d, [card])
                self.assertEqual([(t - START) / HOUR for t in guts.prior_deadlines(d, card.as_of).values()], end)

    def test_idle_time_is_a_period_of_its_own(self):
        """Replicata: nobody starts the week for a day. Then it runs, reaches 90% and resets, and again nobody starts it.
        Expectata: the graph has the readings since that reset.
        Resultata if red: the first idle day joins them, as a flat line at 0% through a week that was used."""
        end = START + 192 * HOUR
        with tempfile.TemporaryDirectory() as d:
            for hours, used, reset in ((1, 0, None), (20, 0, None), (24, 1, end), (191, 90, end), (193, 0, None), (200, 0, None)):
                card = guts.Card("OpenAI Codex", [guts.Window("168h", used, reset, 168 * 3600)], START + hours * HOUR)
                [samples] = guts.record_history(d, [card]).values()
        self.assertEqual(samples, [((START + hours * HOUR).timestamp(), 0) for hours in (193, 200)])


class ClockQuals(unittest.TestCase):
    def test_dates_follow_the_readers_clock(self):
        """Replicata: a computer whose clock is set to UTC draws a page that is read in New York, as a shared page can be.
        Its one row was read at 01:00 UTC on Dec 18. Its week resets 24 hours later, its five hours two hours later, and
        a free reset runs out three hours later. Open its graph.
        Expectata: all four dates are in New York's time, from 8 PM on Dec 17 to 8 PM on Dec 18.
        Resultata if red: one page has two clocks, or everybody outside one time zone has to convert every date."""
        at = dt.datetime(2026, 12, 18, 1, tzinfo=dt.UTC)
        card = guts.Card("OpenAI Codex", [guts.Window("168h", 40.0, at + 24 * HOUR, 168 * 3600),
                                          guts.Window("5h", 10.0, at + 2 * HOUR, 5 * 3600, burst=True)], at,
                         benefits=guts.Benefits(1, (at + 3 * HOUR,)))
        samples = {guts.history_key(card, card.windows[0]): [((at - 24 * HOUR).timestamp(), 10), (at.timestamp(), 40)]}
        with clock_set_to("UTC"):
            page = guts.html_page([card], at=at, history=samples)
        with clock_set_to("America/New_York"):
            dom = browser_dom(page, at, """<output></output><script>
              document.querySelector(".row summary").click();
              document.querySelector("output").textContent = JSON.stringify([".reset", ".burst", ".reset-credit"].map(
                s => document.querySelector(s).dataset.tip).concat(document.querySelector(".row .plot").textContent));
            </script>""")
        said = json.loads(html.unescape(re.search("<output>(.*?)</output>", dom, re.S)[1]))
        for date, text in zip(("Fri Dec 18, 8:00 PM EST", "Thu Dec 17, 10:00 PM EST", "Thu Dec 17, 11:00 PM EST", "12/17 20:00 EST"),
                              said, strict=True):
            self.assertIn(date, text)


class ProjectionQuals(unittest.TestCase):
    def test_marker(self):
        """Replicata: open a graph with two samples just minutes apart.
        Expectata: the resting marker leaves the preceding stroke visible without a halo.
        Resultata if red: the marker paints over the most recent change."""
        card = reading(84, 60)
        key = guts.history_key(card, card.windows[0])
        samples = [(card.as_of.timestamp()-300, 55), (card.as_of.timestamp(), 60)]
        size, shadow = inspect(piece(card, {key: samples}), """
          document.querySelector('summary').click();
          const mark = document.querySelector('.plot i');
          return [mark.offsetWidth, getComputedStyle(mark).boxShadow];
        """)
        self.assertLessEqual(size, 5)
        self.assertEqual(shadow, "none")

    def test_extrapolate(self):
        """Replicata: click midway between samples, then to the right of the last one.
        Expectata: interpolate on the polyline, extend to 100%, show when, then clear.
        Resultata if red: snapping to either sample changes the answer or leaves a stale line."""
        card = reading(84, 60)
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(21, 10), (63, 30), (84, 60)]]
        key = guts.history_key(card, card.windows[0])
        result = inspect(piece(card, {key: samples}), """
          document.querySelector('summary').click();
          const p = document.querySelector('.plot');
          p.style.width = '160px';  // Click coordinates are integer pixels.
          const b = p.getBoundingClientRect();
          function click(fraction) {
            p.dispatchEvent(new PointerEvent('click', {clientX:b.left + b.width * fraction}));
            const line = p.querySelector('.projection');
            return [line && ['x1','y1','x2','y2'].map(a=>Number(line.getAttribute(a))),
                    line && getComputedStyle(line).strokeDasharray];
          }
          function hover(fraction) {
            p.dispatchEvent(new PointerEvent('pointermove', {clientX:b.left + b.width * fraction, pointerType:"mouse"}));
            return [p.querySelector('.usage-key').textContent, p.querySelector('.callout-time').textContent,
                    parseFloat(p.querySelector('i').style.left),parseFloat(p.querySelector('i').style.top)];
          }
          return [click(.25), hover(.625), hover(.75), hover(.85), click(.8), hover(.625), click(.05)];
        """)
        self.assertIsNotNone(result[0][0])
        for actual, expected in zip(result[0][0], [25, 80, 75, 0], strict=True):
            self.assertAlmostEqual(actual, expected, places=3)
        self.assertNotIn(result[0][1], [None, "none"])
        self.assertEqual(float(result[1][0].rstrip("%")), 80)
        self.assertEqual(result[1][2:], [62.5, 20])
        self.assertIn("11/05", result[1][1])
        self.assertIn("11/06", result[2][1])
        self.assertEqual(float(result[2][0].rstrip("%")), 100)
        self.assertEqual(result[2][2:], [75, 0])
        for index in (3, 5):
            self.assertEqual(result[index][0], "—")
        for index in (4, 6):
            self.assertIsNone(result[index][0])

    def test_falling_line_ends_at_zero(self):
        """Replicata: a provider takes back most of what it had counted: first 60%, a quarter of the week later 20%. Click the first
        reading.
        Expectata: the dotted line falls, reaches 0% another eighth of the week later, and ends there.
        Resultata if red: it leaves the graph, or shows use below zero."""
        card = reading(84, 20)
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(42, 60), (84, 20)]]
        end, readout = inspect(piece(card, {guts.history_key(card, card.windows[0]): samples}), """
          document.querySelector('summary').click();
          const p = document.querySelector('.plot');
          for (const key of ['ArrowLeft', 'Enter', 'End']) p.dispatchEvent(new KeyboardEvent('keydown', {key}));
          return [['x2', 'y2'].map(a => Number(p.querySelector('.projection').getAttribute(a))), p.querySelector('.usage-key').textContent];
        """)
        for actual, expected in zip(end, (62.5, 100), strict=True):
            self.assertAlmostEqual(actual, expected, places=2)
        self.assertEqual(readout, "0.0%")

    def test_ends_where_fable_quota_does(self):
        """Replicata: other models have taken 10.4% of Fable's half, and Fable itself is at 40% and climbing.
        Click an earlier reading.
        Expectata: the dotted line stops at 89.6%, the lower edge of the hatching, and so does its readout.
        Resultata if red: it runs on into quota that is gone, so Fable seems to last longer than it will."""
        card = reading(84, 40)
        window = card.windows[0]
        window.lost_pct = 10.4
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(42, 0), (84, 40)]]
        level, readout = inspect(piece(card, {guts.history_key(card, window): samples}), """
          document.querySelector('summary').click();
          const p = document.querySelector('.plot');
          for (const key of ['ArrowLeft', 'Enter', 'End']) p.dispatchEvent(new KeyboardEvent('keydown', {key}));
          return [Number(p.querySelector('.projection').getAttribute('y2')), p.querySelector('.usage-key').textContent];
        """)
        self.assertAlmostEqual(level, 10.4, places=2)
        self.assertEqual(readout, "89.6%")

    def test_graph_without_a_future_has_nothing_to_predict(self):
        """Replicata: click a graph that ends at its latest reading, such as Duet's or the one of all that went to waste.
        Expectata: no dotted line.
        Resultata if red: a line from there to the latest reading, which says nothing. No click past that reading is
        possible, so it can't be taken away again with the mouse, and it is back after every reload."""
        duet = guts.Card("Claude Duet", [guts.Window("credit", 60, None)], START + 84 * HOUR)
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(21, 10), (63, 30), (84, 60)]]
        lines = inspect(piece(duet, {guts.history_key(duet, duet.windows[0]): samples}), """
          document.querySelector('summary').click();
          const plot = document.querySelector('.plot'), box = plot.getBoundingClientRect();
          return [.1, .5, .9].map(part => {
            const clientX = box.left + part * box.width;
            for (const type of ['pointerdown', 'click']) plot.dispatchEvent(new PointerEvent(type, {clientX}));
            return plot.querySelectorAll('.projection').length;
          });
        """)
        self.assertEqual(lines, [0, 0, 0])

    def test_rate_and_reset(self):
        """Replicata: choose a slow interval, then a flat interval via keyboard.
        Expectata: line stops at reset. Flat usage never claims a finite time to 100%.
        Resultata if red: the projection spills out of the plot or divides by zero."""
        card = reading(84, 30)
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(42, 20), (63, 30), (84, 30)]]
        key = guts.history_key(card, card.windows[0])
        lines = inspect(piece(card, {key: samples}), """
          document.querySelector('summary').click();
          const p = document.querySelector('.plot');
          function project(key) {
            for (const k of [key, 'Enter']) p.dispatchEvent(new KeyboardEvent('keydown', {key:k}));
            const l = p.querySelector('.projection');
            return l && [Number(l.getAttribute('x2')), Number(l.getAttribute('y2'))];
          }
          return [project('ArrowLeft'), project('ArrowLeft')];
        """)
        self.assertEqual(lines, [[100, 70], [100, 50]])


class PreviousWeekQuals(unittest.TestCase):
    @staticmethod
    def page(prior, current):
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(guts, "data_dir", return_value=folder), \
                mock.patch.object(guts, "active_services", return_value=set()), mock.patch.object(guts, "now", return_value=current.as_of):
            guts.record_history(folder, prior)
            return guts.draw_dashboard([current])

    @staticmethod
    def traces(page):
        return [list(map(float, re.findall(r"-?\d+(?:\.\d+)?", path)))
                for path in re.findall(r'<path class="previous" d="([^"]+)"', page)]

    def test_alignment(self):
        """Replicata: collect part of last week across a DST boundary, then a single new reading.
        Expectata: the partial trace keeps its exact positions on both axes, behind the current week.
        Resultata if red: old points stretch to fill the plot, enter the slider, or cross accounts."""
        old = [reading(-1, 91, reset=0), reading(42, 25), reading(84, 31, service="Codex METU"), reading(126, 90)]
        page = self.page(old, reading(210, 35, reset=336))
        self.assertEqual(self.traces(page), [[25, 75, 75, 10]])
        figure = re.search(r'<figure .*?</figure>', page)[0]
        self.assertLess(figure.index('class="previous"'), figure.index('class="target"'))
        self.assertIn('points="25.000000,65.000000"', figure)
        self.assertIn('aria-valuemax="0"', figure)

    def test_previous_reset_and_overage(self):
        """Replicata: usage exceeds 100%, resets early, and the next week starts after a gap.
        Expectata: the old segments stay separate, at their actual times, on a shared percent scale.
        Resultata if red: a diagonal joins two allowances or a prior peak runs off the graph."""
        old = [reading(21, 50), reading(42, 125), reading(84, 5, reset=198), reading(126, 25, reset=198)]
        page = self.page(old, reading(210, 75, reset=336))
        self.assertEqual(self.traces(page), [[12.5, 60, 25, 0], [50, 96, 75, 80]])
        self.assertIn('points="25.000000,40.000000"', page)

    def test_isolated_estimate(self):
        """Replicata: the provider revises its estimated reset after just one high reading.
        Expectata: only connected segments contribute to the background and its vertical scale.
        Resultata if red: an invisible one-point path compresses this week's graph."""
        page = self.page([reading(12, 125, reset=160), reading(42, 25), reading(84, 50)],
                         reading(210, 60, reset=336))
        self.assertEqual(self.traces(page), [[25, 75, 50, 50]])
        self.assertIn('points="25.000000,40.000000"', page)

    def test_incomparable(self):
        """Replicata: split a Claude pool, render a monthly bar, or skip a whole week.
        Expectata: each graph omits incomparable history.
        Resultata if red: a previous denominator, month or much older week is presented as last week."""
        old = [reading(t, t) for t in (10, 20)]
        monthly = reading(210, 10, reset=336)
        monthly.windows[0].duration_s = 30 * 86400
        for current in (monthly, reading(380, 10, reset=504), reading(210, 10, reset=400)):
            self.assertEqual(self.traces(self.page(old, current)), [])
        def claude(t, reset):
            return guts.Card("Claude plan", [guts.Window("seven_day", 20, START + reset * HOUR, 604800)], START + t * HOUR)
        split = claude(210, 336)
        split.windows.append(guts.Window("Fable weekly", 30, START + 336 * HOUR, 604800))
        self.assertEqual(self.traces(self.page([claude(10, 168), claude(20, 168)], split)), [])

    def test_comparison_is_background(self):
        """Replicata: hover the previous week, then project from a current point across the same area.
        Expectata: the faint trace leaves the cursor empty until there is a projection to inspect.
        Resultata if red: the old trace answers as live usage or changes the extrapolation."""
        from quals import browser_dom
        page = self.page([reading(42, 10), reading(126, 95), reading(210, 20, reset=336)], reading(252, 60, reset=336))
        dom = browser_dom(page, START + 252 * HOUR, """
          <output></output><script>
          document.querySelector('summary').click();
          const plot = document.querySelector('.plot'), old = plot.querySelector('.previous');
          const box = plot.getBoundingClientRect();
          const opacity = old && Number(getComputedStyle(old).opacity);
          function hover() {
            plot.dispatchEvent(new PointerEvent('pointermove', {clientX:box.left+box.width*.625,pointerType:'mouse'}));
            return plot.querySelector('.usage-key').textContent;
          }
          const before = hover();
          plot.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft'}));
          plot.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft'}));
          plot.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));
          document.querySelector('output').textContent = JSON.stringify([opacity, before, hover()]);
          </script>""")
        opacity, before, after = json.loads(re.search(r'<output>(.*?)</output>', dom)[1])
        self.assertTrue(opacity and 0 < opacity < .5)
        self.assertEqual(before, "—")
        self.assertAlmostEqual(float(after.rstrip("%")), 80, places=1)
