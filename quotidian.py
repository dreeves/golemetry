#!/usr/bin/env python3
"""Usage dashboard for Claude Duet, Claude plan, Claude METU, OpenAI Codex, Codex METU, Antigravity, and GitHub Copilot.

    python3 quotidian.py   # fetch all seven, open http://127.0.0.1:8765/, serve refresh/Duet edits
    python3 -W error quals.py    # run the quals

Standard library only, Python 3.11+. Zero command-line parameters. Reads each CLI's existing login;
embeds no secrets. Each service gets one source and no fallback. A failure shows as an error row for
that service, and the exit code is 1 if any service had an error on startup.
"""
import dataclasses
import datetime as dt
import http.server
import os
import runpy
import sys
import threading
import traceback
import webbrowser

import quotidiguts as guts

DEFAULT_PORT = guts.DEFAULT_PORT


class DashboardServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


@dataclasses.dataclass
class Snapshot:
    """Keep the readings and write lock alive across changes to the request handler."""
    cards: dict[str, guts.Card]
    fetched: dict[str, dt.datetime]  # when the server last read each service
    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    handler: type = dataclasses.field(init=False)


def make_handler(cards=(), fetched_at=None, *, app=guts):
    assert fetched_at is not None or not cards, "readings need their fetch time"
    snapshot = Snapshot({c.service: c for c in cards}, {c.service: fetched_at for c in cards})
    assert len(snapshot.cards) == len(cards), "one reading per service"
    snapshot.handler = app.request_handler(snapshot)
    checked = app.REVISION

    def reload_source():
        nonlocal checked
        with snapshot.lock:
            stamp = os.stat(app.SOURCE).st_mtime_ns
            if stamp == checked:  # Another tab already tried this save.
                return
            try:
                # Read the source directly, even for same-size edits within one second.
                saved = runpy.run_path(app.SOURCE)
                fresh = saved["request_handler"](snapshot)
                saved["redraw"](snapshot.cards, snapshot.fetched)
                snapshot.handler = fresh
            except Exception:
                traceback.print_exc()
            checked = stamp

    def dispatch(request, address, server):
        # Unchanged pages can still be read during a slow provider fetch.
        if os.stat(app.SOURCE).st_mtime_ns != checked:
            reload_source()
        snapshot.handler(request, address, server)

    def readings():
        with snapshot.sweep:
            snapshot.handler.update("/poll", None)
        with snapshot.lock:
            return list(snapshot.cards.values())

    dispatch.readings = readings
    return dispatch


def make_server(host="127.0.0.1", port=DEFAULT_PORT, *, cards=(), fetched_at=None):
    return DashboardServer((host, port), make_handler(cards, fetched_at))


def main(argv):
    assert not argv, guts.L["no_cli_args"]
    url = guts.DASHBOARD_URL
    cards, at = guts.write_dashboard()
    failed = [c for c in cards if c.error]
    for card in failed:
        print(f"{card.service} · {card.error}", file=sys.stderr)
    srv = make_server(cards=cards, fetched_at=at)
    try:
        settings = os.path.join(guts.data_dir(), "publish.json")
        if os.path.isfile(settings):
            import sharing
            sharing.start(srv.RequestHandlerClass, **guts.read_json(settings))
        print(url, flush=True)
        webbrowser.open(url)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        srv.server_close()
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
