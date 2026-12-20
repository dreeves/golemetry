"""Storage and browser quals for the expandable usage graphs."""
import datetime as dt
import json
import re
import tempfile
import unittest

import quotidiguts as q
from quals import browser_dom


START = dt.datetime(2026, 11, 1, 8, tzinfo=dt.UTC)
HOUR = dt.timedelta(hours=1)


def reading(hours, used, *, service="OpenAI Codex", reset=168):
    return q.Card(service, [q.Window("168h", used, START + reset * HOUR, 168 * 3600)], START + hours * HOUR)


def piece(card, history=None, extra=""):
    w = card.windows[0]
    return q.disclosure(card, w, q.bar_meta(card, w.name)[0], history, extra)


def inspect(parts, expression):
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

    def test_scrub_outside_observed_range(self):
        """Replicata: scrub into the future (90%) and before first data (5%) on an overage chart (125% max).
        Expectata: no <figcaption> line; floating callout appears above plot, stays clamped horizontally,
        shows muted '—' for usage and continuous red-line pace (with overage-adjusted red dot Y), keeps
        the accent dot visible, and resets on mouse pointerleave.
        Resultata if red: future/past scrubbing fails, invents a stale %, misplaces the red dot, or overflows."""
        with tempfile.TemporaryDirectory() as d:
            q.record_history(d, [reading(42, 24.5)])
            a = reading(126, 125)
            markup = piece(a, q.record_history(d, [a]))
        self.assertNotIn("<figcaption", markup)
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
        duet = q.Card("Claude Duet", [q.Window("credit", 55, None)], START)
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
            q.record_history(d, [reading(42, 24.5)])
            a = reading(126, 80)
            markup = piece(a, q.record_history(d, [a]))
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

    def test_prior_deadline_carries_over_for_unstarted_rolling_window(self):
        """Replicata: Antigravity Opus/GPT reaches 100% before its deadline, then resets to 0% with
        reset_time omitted while Gemini is still running, Claude Duet is untimed, and Codex resets early
        before its recorded future deadline.
        Expectata: prior_deadlines recovers only the already-elapsed Antigravity deadline (skipping the
        still-future canceled Codex deadline and untimed Duet); html_page ranks Antigravity Opus/GPT #1
        with a negative countdown, keeps Duet and early-reset Codex muted with '— till reset', and keeps
        the post-reset 0% graph series separate with no red pace line.
        Resultata if red: unstarted rolling window drops to bottom with hidden timer, mixes old 100%
        samples into the new graph, or reuses a still-future canceled deadline."""
        from quals import OutputQuals, browser_dom
        old_reset = START + 168 * HOUR
        after = old_reset + 2 * HOUR
        future_codex = after + 48 * HOUR
        pre_agy = q.Card("Antigravity", [
            q.Window("Claude and GPT models weekly", 100.0, old_reset, duration_s=168 * 3600, group="Claude and GPT models"),
            q.Window("Gemini Models weekly", 60.0, old_reset + 24 * HOUR, duration_s=168 * 3600, group="Gemini Models"),
        ], old_reset - HOUR)
        pre_codex = q.Card("OpenAI Codex", [q.Window("168h", 40.0, future_codex, duration_s=168 * 3600)], old_reset - HOUR)
        duet = q.Card("Claude Duet", [q.Window("credit", 12.0, None)], after)
        post_agy = q.Card("Antigravity", [
            q.Window("Claude and GPT models weekly", 0.0, None, duration_s=168 * 3600, group="Claude and GPT models"),
            q.Window("Claude and GPT models 5h", 0.0, None, duration_s=5 * 3600, burst=True, group="Claude and GPT models"),
            q.Window("Gemini Models weekly", 70.0, old_reset + 24 * HOUR, duration_s=168 * 3600, group="Gemini Models"),
        ], after)
        post_codex = q.Card("OpenAI Codex", [q.Window("168h", 0.0, None, duration_s=168 * 3600)], after)
        cards = [post_agy, post_codex, duet]
        with tempfile.TemporaryDirectory() as d:
            q.record_history(d, [pre_agy, pre_codex, duet])
            history = q.record_history(d, cards)
            deadlines = q.prior_deadlines(d, after)
        self.assertEqual(deadlines, {("Antigravity", "Claude and GPT models weekly", False): old_reset})
        self.assertEqual(history[("Antigravity", "Claude and GPT models weekly", False)], [(after.timestamp(), 0.0)])
        page = q.html_page(cards, at=after, history=history, deadlines=deadlines)
        rows = OutputQuals.rows(page)
        self.assertEqual(list(rows), ["Antigravity Opus/GPT", "Gemini", "Codex", "Claude Duet"])
        self.assertNotIn('class="target"', rows["Antigravity Opus/GPT"])
        muted = f'— {q.L["reset_suffix"]}' if q.L["reset_suffix"] else "—"
        self.assertIn(f'class="reset is-muted">{muted}</span>', rows["Codex"])
        self.assertIn(f'class="reset is-muted">{muted}</span>', rows["Claude Duet"])
        dom = browser_dom(page, after)
        dom_rows = OutputQuals.rows(dom)
        idle_tail = f' {q.L["idle_suffix"]}' if q.L["idle_suffix"] else ""
        self.assertIn(f"−2h\u20090m\u20090s</time>{idle_tail}</span>", dom_rows["Antigravity Opus/GPT"])
        self.assertIn(q.L["idle_tip"], dom_rows["Antigravity Opus/GPT"])
        self.assertIn('class="now" style="left:100.0%"', dom_rows["Antigravity Opus/GPT"])


class ProjectionQuals(unittest.TestCase):
    def test_marker(self):
        """Replicata: open a graph with two samples just minutes apart.
        Expectata: the resting marker leaves the preceding stroke visible without a halo.
        Resultata if red: the marker paints over the most recent change."""
        card = reading(84, 60)
        key = q.history_key(card, card.windows[0])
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
        key = q.history_key(card, card.windows[0])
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

    def test_rate_and_reset(self):
        """Replicata: choose a slow interval, then a flat interval via keyboard.
        Expectata: line stops at reset. Flat usage never claims a finite time to 100%.
        Resultata if red: the projection spills out of the plot or divides by zero."""
        card = reading(84, 30)
        samples = [((START + h * HOUR).timestamp(), p) for h, p in [(42, 20), (63, 30), (84, 30)]]
        key = q.history_key(card, card.windows[0])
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
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(q, "data_dir", return_value=folder), \
                mock.patch.object(q, "active_services", return_value=set()), mock.patch.object(q, "now", return_value=current.as_of):
            q.record_history(folder, map(q.dashboard_card, prior))
            q.write_dashboard([current])
            return Path(q.html_path()).read_text()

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
            return q.Card("Claude plan", [q.Window("seven_day", 20, START + reset * HOUR, 604800)], START + t * HOUR)
        split = claude(210, 336)
        split.windows.append(q.Window("Fable weekly", 30, START + 336 * HOUR, 604800))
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
