"""Optional laptop publisher and public WSGI receiver. No local dashboard routes are proxied."""
import hmac
import http
import json
import math
import re
import threading
import time
import traceback
import urllib.request
from pathlib import Path

import quotidiguts as q

ORIGIN = "https://quotidian.dreev.es"
MAX_BYTES = 65536
COLORS = {"--c-" + c for c in "orange pink blue green purple yellow teal".split()} | {"--text-muted"}


def packet(cards):
    """Export visible usage only. Never serialize the underlying Card or Window."""
    def quota(w):
        return [w.used_pct, w.resets_at.timestamp() if w.resets_at else None, w.duration_s]

    rows = []
    for card in map(q.dashboard_card, cards):
        for w in q.visible_windows(card):
            label, color = q.bar_meta(card, w.name)
            short = q.burst_for(card, w)
            rows.append(dict(label=label, color=color, observed=card.as_of.timestamp(),
                             quota=quota(w), lost=w.lost_pct, allowed=card.allowed,
                             burst=quota(short) if short and short is not w else None))
    return json.dumps(rows, allow_nan=False, separators=(",", ":")).encode()


def check_access(slug, key):
    if not re.fullmatch(r"(?:[a-z][a-z0-9-]{0,47})?", slug) or not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", key):
        raise ValueError("slug / key")


def publish(handler, slug, key):
    check_access(slug, key)
    body = packet(handler.readings())
    request = urllib.request.Request(f"{ORIGIN}/{slug}", data=body, method="PUT",
                                     headers={"Content-Type": "application/json"})
    request.add_unredirected_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status != 204:
            raise ValueError(response.status)


def start(handler, slug, key):
    """Poll even when no local tab is open, using the same per-login locks as manual refresh."""
    check_access(slug, key)

    def run():
        while True:
            try:
                publish(handler, slug, key)
            except Exception:
                traceback.print_exc()
            time.sleep(q.POLL_S)

    threading.Thread(target=run, daemon=True).start()


def unpack(rows):
    """Rebuild one card per displayed row. Public service keys are independent of local login keys."""
    def require(condition):
        if not condition:
            raise ValueError("packet")

    def number(value, limit):
        require(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= limit)
        return value

    def window(name, data, burst=False):
        require(type(data) is list)
        pct, reset, duration = data
        used = None if pct is None else number(pct, 1e6)
        at = None if reset is None else q.epoch(number(reset, 1e11))
        require(duration is None and not burst or number(duration, 1e9) > 0)
        return q.Window(name, used, at, duration, burst=burst)

    require(type(rows) is list and 0 < len(rows) <= 100)
    cards, colors = [], {}
    for row in rows:
        require(type(row) is dict and row.keys() == {"label", "color", "observed", "quota", "lost", "allowed", "burst"})
        label = row["label"]
        require(type(label) is str and 0 < len(label) <= 150 and label.isprintable())
        service = "shared/" + label
        require(service not in colors and row["color"] in COLORS)
        colors[service] = row["color"]
        main = window(label, row["quota"])
        main.lost_pct = number(row["lost"], 100)
        windows = [main]
        if row["burst"] is not None:
            windows.append(window("burst", row["burst"], True))
        require(row["allowed"] is None or type(row["allowed"]) is bool)
        cards.append(q.Card(service, windows, q.epoch(number(row["observed"], 1e11)), allowed=row["allowed"]))
    return cards, colors


def receiver(keys, directory):
    """Map the empty slug to / and other slugs to /alice etc. Only registered routes exist."""
    for slug, key in keys.items():
        check_access(slug, key)
    if len(set(keys.values())) != len(keys):
        raise ValueError("keys")

    def serve(env, respond):
        def reply(code, body=b"", mime="text/html; charset=utf-8"):
            respond(f"{code} {http.HTTPStatus(code).phrase}",
                    [("Content-Type", mime), ("Content-Length", str(len(body))),
                     ("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-store")])
            return [body]

        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        assets = {"/favicon.svg": "image/svg+xml", "/preview.png": "image/png"}
        if method == "GET" and path in assets:
            return reply(200, Path(__file__).with_name(path[1:]).read_bytes(), assets[path])
        slug = path[1:]
        if not path.startswith("/") or slug not in keys:
            return reply(404)
        folder = Path(directory, "user-" + slug)
        page = folder / "index.html"
        if method == "GET":
            return reply(200, page.read_bytes()) if page.exists() else reply(404)
        if method != "PUT":
            return reply(405)
        auth = env.get("HTTP_AUTHORIZATION", "")
        if not auth.isascii() or not hmac.compare_digest(auth, "Bearer " + keys[slug]):
            return reply(403)
        if env.get("CONTENT_TYPE") != "application/json":
            return reply(415)
        try:
            size = int(env["CONTENT_LENGTH"])
            if not 0 < size <= MAX_BYTES:
                return reply(413)
            raw = env["wsgi.input"].read(size)
            if len(raw) != size:
                return reply(400)
            cards, colors = unpack(json.loads(raw))
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return reply(400)
        folder.mkdir(parents=True, exist_ok=True)
        history = q.record_history(folder, cards)
        q.atomic_write(page, q.html_page(cards, history=history, previous=q.previous_week(folder, cards),
                                         colors=colors, public_url=ORIGIN + path))
        return reply(204)

    return serve


def application(env, respond):
    return receiver(q.read_json("users.json"), "shared")(env, respond)
