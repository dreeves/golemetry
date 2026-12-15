"""Browser qual. Run python3 qual_bars.py "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

Replicata: render small, ordinary, and untimed percentages at desktop and phone widths.
Expectata: each number hugs the fill edge on the side with room and clears both ticks.
Resultata if red: a number drifts to the track end, straddles the fill, or obscures a tick.
"""
import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import quotidiguts as ud


now = ud.now()
reset = now + dt.timedelta(days=3.5)
page = ud.html_page([
    ud.Card("OpenAI Codex", [ud.Window("168h", 23, reset, 604800)], now),
    ud.Card("GitHub Copilot", [ud.Window("premium_interactions", 0.6, reset, 604800)], now),
    ud.Card("Claude Duet", [ud.Window("credit", 11.3, None)], now),
], at=now)

checks = """
<script>
const errors = [];
const meters = document.querySelectorAll(".row-meter");
for (const width of [550, 218]) {
  for (const meter of meters) meter.style.width = width + "px";
  window.dispatchEvent(new Event("resize"));
  for (const meter of meters) {
    const fill = meter.querySelector(".fill").getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(meter.querySelector(".pct"));
    const text = range.getBoundingClientRect();
    const gap = fill.width >= text.width + 12 ? fill.right - text.right : text.left - fill.right;
    if (gap < 3 || gap > 9) errors.push([width, range.toString(), gap]);
  }
}
const timed = document.querySelector(".now").closest(".row-meter");
timed.querySelector(".fill").style.width = "54%";
timed.querySelector(".now").style.left = "45%";
window.dispatchEvent(new Event("resize"));
const label = timed.querySelector(".pct").getBoundingClientRect();
for (const tick of timed.querySelectorAll(".now, .ghost")) {
  const mark = tick.getBoundingClientRect();
  if (label.right > mark.left + 2 && label.left < mark.right - 2) errors.push(tick.className);
}
document.body.textContent = JSON.stringify([meters.length, errors]);
</script>
"""
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "bars.html"
    path.write_text(page.replace("</body>", checks + "</body>"), encoding="utf-8")
    output = subprocess.run([
        sys.argv[1], "--headless", "--disable-background-networking", "--no-first-run",
        f"--user-data-dir={tmp}/profile", "--dump-dom", path.as_uri(),
    ], capture_output=True, text=True, timeout=30, check=True).stdout
    result = json.loads(output.split("<body>")[1].split("</body>")[0])
    assert result == [3, []], result
