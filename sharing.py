"""Optional laptop publisher and public WSGI receiver. No local dashboard routes are proxied."""
import hmac
import http
import json
import math
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import golemguts as guts

ORIGIN = "https://golemetry.dreev.es"
MAX_BYTES = 65536


def check_access(slug, key):
    """A slug is the path of a page without its slash: "" for / and "alice" for /alice."""
    if not re.fullmatch(r"(?:[a-z][a-z0-9-]{0,47})?", slug) or not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", key):
        raise ValueError("slug / key")


def publish(handler, slug, key):
    check_access(slug, key)
    request = urllib.request.Request(f"{ORIGIN}/{slug}", data=handler.packet(), method="PUT",
                                     headers={"Content-Type": "application/json"})
    request.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status != 204:
                raise ValueError(response.status)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read(300).decode(errors='replace')}") from None


def start(handler, slug, key):
    """Poll even when no local tab is open, using the same per-login locks as manual refresh."""
    check_access(slug, key)

    def run():
        # Until a browser has told the settings, there is no reading to upload.
        handler.settled.wait()
        while True:
            try:
                publish(handler, slug, key)
            except Exception:
                traceback.print_exc()
            time.sleep(guts.POLL_S)

    threading.Thread(target=run, daemon=True).start()


def unpack(rows):
    """Rebuild one card per displayed row. Public service keys are independent of local login keys."""
    def require(condition, *said):
        if not condition:
            raise ValueError(said)

    def number(label, value, limit):
        require(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= limit, label, value)
        return value

    def window(label, data, burst=False):
        require(type(data) is list and len(data) == 3 and type(burst) is bool, label, data, burst)
        pct, reset, duration = data
        used = None if pct is None else number(label, pct, 1e6)
        at = None if reset is None else guts.epoch(number(label, reset, 1e11))
        require(duration is None and not burst or number(label, duration, 1e9) > 0, label, data)
        return guts.Window(label, used, at, duration, burst=burst)

    require(type(rows) is list and 0 < len(rows) <= 100, rows)
    cards, colors = [], {}
    for row in rows:
        require(type(row) is dict and row.keys() == {"label", "color", "observed", "quota", "lost", "fable_limit", "allowed",
                                                     "places", "burst", "lone", "expiries"}, row)
        label, color, places = row["label"], row["color"], row["places"]
        require(type(label) is str and 0 < len(label) <= 150 and label.isprintable(), label)
        service = "shared/" + label
        require(service not in colors, label)
        # It is drawn as var(<color>) in a style attribute.
        require(re.fullmatch(r"--[a-z-]+", color), label, color)
        colors[service] = color
        main = window(label, row["quota"], row["lone"])
        main.lost_pct = number(label, row["lost"], 100)
        main.fable_limit = row["fable_limit"]
        require(type(main.fable_limit) is bool, label, main.fable_limit)
        require(type(places) is int and 0 <= places <= 2, label, places)
        windows = [main]
        if row["burst"] is not None:
            windows.append(window(label, row["burst"], True))
        require(row["allowed"] is None or type(row["allowed"]) is bool, label, row["allowed"])
        require(type(row["expiries"]) is list, label, row["expiries"])
        expiries = tuple(guts.epoch(number(label, t, 1e11)) for t in row["expiries"])
        cards.append(guts.Card(service, windows, guts.epoch(number(label, row["observed"], 1e11)), allowed=row["allowed"],
                               benefits=guts.Benefits(len(expiries), expiries), places=places))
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
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as e:
            return reply(400, f"{type(e).__name__}: {e}"[:300].encode(), "text/plain; charset=utf-8")
        folder.mkdir(parents=True, exist_ok=True)
        history = guts.record_history(folder, cards)
        guts.atomic_write(page, guts.html_page(cards, guts.now(), history=history, previous=guts.previous_week(folder, cards),
                                               deadlines=guts.prior_deadlines(folder, guts.now()),
                                               colors=colors, public_url=ORIGIN + path))
        return reply(204)

    return serve


def application(env, respond):
    return receiver(guts.read_json("users.json"), "shared")(env, respond)
