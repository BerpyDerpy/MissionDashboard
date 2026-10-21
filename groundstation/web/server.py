"""
A local web server for the mission control display.

Standard library only. No pip install, no CDN, no internet. A ground station at
a launch site should come up from a bare Python and nothing else, and every
external dependency is one more thing that can be missing on the day.

Server sent events carry telemetry to the page. SSE rather than websockets
because the data only ever flows one way, it is plain HTTP so it works through
anything, and browsers reconnect on their own if the stream drops. Commands go
the other way as ordinary POSTs, which arrive in the next chunk.

Two clocks run here. The station is polled at 20 Hz, twice the telemetry rate,
so nothing waits more than 50 ms to be seen. The page is updated at 10 Hz, and
chart history rides along every fifth update, since redrawing a full flight
history ten times a second is work nobody can see.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import settings
from ..build import simulated_only
from ..config import save_config
from .api import build_payload

STATIC_DIRECTORY = os.path.join(os.path.dirname(__file__), "static")

POLL_HZ = 20.0
PUSH_HZ = 10.0
CHART_EVERY = 5

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}

RESTART_PHRASE = "RESTART"


class RestartRefused(Exception):
    pass


class StationRunner:
    """Polls the ground station on its own thread.

    Everything that touches the station goes through the lock. The poll thread
    and each connected browser are separate threads, and a half updated
    snapshot reaching the display would be exactly the kind of thing that makes
    an operator distrust the screen.
    """

    def __init__(
        self,
        station,
        config=None,
        factory=None,
        on_start=None,
        settings_path=None,
        saved_config=None,
    ):
        """config is what is running. saved_config is what the settings file
        says, which can differ: command line flags override the file for this
        run only, and a change that needs a restart is saved before it runs.

        factory builds a new station from a Config and is what makes an in
        place restart possible. on_start is called with each station the
        runner starts, under the lock.
        """
        from ..config import Config

        config = config if config is not None else Config()
        self.config = config
        self.saved_config = saved_config if saved_config is not None else config
        self.station = station
        self.factory = factory
        self.on_start = on_start
        self.settings_path = settings_path
        self._apply_timing(config)
        self.lock = threading.Lock()
        self.running = False
        self._thread = None

    def _apply_timing(self, config):
        self.interval = 1.0 / config.poll_hz
        self.push_interval = 1.0 / config.push_hz
        self.chart_every = config.chart_every
        self.max_chart_points = config.max_chart_points

    def start(self):
        if self.running:
            return
        self.running = True
        with self.lock:
            self.station.start()
            if self.on_start is not None:
                self.on_start(self.station, self.config)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        while self.running:
            with self.lock:
                try:
                    self.station.poll()
                except Exception as error:
                    # The display surviving is worth more than a clean stack
                    # trace. The fault is recorded and the loop keeps running.
                    self.station.source_faults.append((time.time(), "poll", str(error)))
            time.sleep(self.interval)

    def stop(self):
        self.running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        with self.lock:
            self.station.stop()

    def payload(self, include_charts):
        with self.lock:
            return build_payload(
                self.station, time.time(), include_charts, self.max_chart_points
            )

    def send_command(self, key, confirm=None):
        with self.lock:
            return self.station.send(key, confirm=confirm)

    def set_transmit(self, enabled):
        with self.lock:
            if enabled:
                return self.station.enable_transmit()
            return self.station.inhibit_transmit()

    def load_sim_profile(self, path):
        with self.lock:
            return self.station.simulation.load(path)

    # --------------------------------------------------------------- settings

    def restart_phrase(self):
        """The word an operator must type before a restart, or None.

        Restarting clears the history on screen and reopens the logs. Against
        the simulator that costs nothing. With a flight log open on real radios
        it is worth a deliberate act, the same as a drastic command.
        """
        if self.station.logger.armed and not simulated_only(self.config.sources):
            return RESTART_PHRASE
        return None

    def settings(self):
        with self.lock:
            described = settings.describe(
                self.config, self.saved_config, self.settings_path
            )
            described["can_restart"] = self.factory is not None
            described["restart_phrase"] = self.restart_phrase()
            return described

    def discover_files(self):
        return settings.discover(self.saved_config)

    def update_settings(self, changes):
        """Validate, save and apply. Raises SettingsError and changes nothing
        if any part of the request is unusable."""
        with self.lock:
            candidate = settings.merge(self.saved_config, changes)
            if self.settings_path:
                save_config(candidate, self.settings_path)
            self.saved_config = candidate

            applied = [
                name
                for name in settings.differing(self.config, candidate, settings.LIVE)
                if name in changes
            ]
            if applied:
                self.config = settings.with_live_values(self.config, candidate, applied)
                self.station.apply_settings(self.config)
                self._apply_timing(self.config)
                self.station.logger.log_event(
                    "SETTINGS",
                    ", ".join(
                        "%s=%s" % (name, getattr(self.config, name)) for name in applied
                    ),
                )

            return {
                "applied": applied,
                "pending_restart": settings.differing(
                    self.config, candidate, settings.RESTART
                ),
                "saved_to": self.settings_path,
            }

    def restart(self, confirm=None):
        """Rebuild the station from the saved settings, in place.

        The new station is built before the old one is stopped, so a build that
        fails leaves the running station exactly as it was.
        """
        if self.factory is None:
            raise RestartRefused(
                "this ground station cannot rebuild itself, restart it from the terminal"
            )
        with self.lock:
            phrase = self.restart_phrase()
            if phrase and confirm != phrase:
                raise RestartRefused("type %s to confirm the restart" % phrase)

            replacement = self.factory(self.saved_config)
            self.station.logger.log_event(
                "RESTART", "station rebuilt from the saved settings"
            )
            self.station.stop()
            self.station = replacement
            self.config = self.saved_config
            self._apply_timing(self.config)
            replacement.start()
            if self.on_start is not None:
                self.on_start(replacement, self.config)
        return True

    def command_table(self):
        with self.lock:
            return [
                {
                    "key": spec.key,
                    "label": spec.label,
                    "category": spec.category,
                    "link_id": spec.link_id,
                    "danger": spec.danger,
                    "confirm_phrase": spec.confirm_phrase,
                    "requires_armed": spec.requires_armed,
                    "provisional": spec.provisional,
                    "unconfirmable": spec.unconfirmable,
                    "description": spec.description,
                    "text": spec.text.strip(),
                }
                for spec in self.station.commands.table.values()
            ]


class DashboardHandler(BaseHTTPRequestHandler):
    runner = None

    def log_message(self, fmt, *args):
        """Silence per request logging. It scrolls a 10 Hz stream off screen."""

    # ------------------------------------------------------------------ routes

    def do_GET(self):
        path = self.path.split("?")[0]

        if path == "/":
            return self._serve_file("index.html")
        if path == "/events":
            return self._serve_events()
        if path == "/snapshot":
            return self._serve_snapshot()
        if path == "/commands":
            return self._serve_json(200, {"commands": self.runner.command_table()})
        if path == "/settings":
            return self._serve_json(200, self.runner.settings())
        if path == "/settings/files":
            return self._serve_json(200, self.runner.discover_files())
        if path.startswith("/static/"):
            return self._serve_file(path[len("/static/") :])

        self.send_error(404)

    def do_POST(self):
        """Commands and control.

        The page sends intent; every interlock is enforced on this side. A
        replayed or hand crafted POST gets exactly the same refusals a button
        press would, because the browser is not trusted with any of it.
        """
        path = self.path.split("?")[0]

        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b"{}"
            request = json.loads(body or b"{}")
            if not isinstance(request, dict):
                raise ValueError("expected an object")
        except (ValueError, TypeError) as error:
            return self._serve_json(400, {"error": "bad request body: %s" % error})

        if path == "/command":
            return self._post_command(request)
        if path == "/transmit":
            return self._post_transmit(request)
        if path == "/sim/profile":
            return self._post_sim_profile(request)
        if path == "/settings":
            return self._post_settings(request)
        if path == "/settings/restart":
            return self._post_restart(request)

        self.send_error(404)

    def _post_settings(self, request):
        try:
            result = self.runner.update_settings(request.get("values"))
        except settings.SettingsError as error:
            return self._serve_json(
                400, {"error": "settings not saved", "problems": error.problems}
            )
        except OSError as error:
            return self._serve_json(
                500, {"error": "could not write the settings file: %s" % error}
            )
        return self._serve_json(200, result)

    def _post_restart(self, request):
        try:
            self.runner.restart(request.get("confirm"))
        except RestartRefused as error:
            return self._serve_json(409, {"error": str(error)})
        except (OSError, ValueError, KeyError) as error:
            return self._serve_json(
                400, {"error": "restart failed, still running the old settings: %s" % error}
            )
        return self._serve_json(200, {"restarted": True})

    def _post_command(self, request):
        key = request.get("key")
        if not key:
            return self._serve_json(400, {"error": "no command key given"})

        try:
            record = self.runner.send_command(key, request.get("confirm"))
        except KeyError:
            return self._serve_json(404, {"error": "unknown command '%s'" % key})

        return self._serve_json(
            200,
            {
                "key": record.spec.key,
                "label": record.spec.label,
                "status": record.status,
                "confirmation": record.confirmation,
                "detail": record.detail,
            },
        )

    def _post_transmit(self, request):
        enabled = bool(request.get("enabled"))
        self.runner.set_transmit(enabled)
        return self._serve_json(200, {"transmit_inhibited": not enabled})

    def _post_sim_profile(self, request):
        path = request.get("path")
        if not path:
            return self._serve_json(400, {"error": "no profile path given"})
        try:
            count = self.runner.load_sim_profile(path)
        except OSError as error:
            return self._serve_json(400, {"error": str(error)})
        return self._serve_json(200, {"points": count, "path": path})

    def _serve_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_snapshot(self):
        """One payload, then close.

        Exists so the page can be rendered without holding a stream open, which
        is what tests and headless screenshots need, and so the current state
        can be read with a plain curl.
        """
        body = json.dumps(self.runner.payload(include_charts=True)).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ----------------------------------------------------------------- serving

    def _serve_file(self, relative):
        # Refuse anything that tries to climb out of the static directory.
        target = os.path.normpath(os.path.join(STATIC_DIRECTORY, relative))
        if not target.startswith(STATIC_DIRECTORY) or not os.path.isfile(target):
            return self.send_error(404)

        extension = os.path.splitext(target)[1]
        with open(target, "rb") as handle:
            body = handle.read()

        self.send_response(200)
        self.send_header(
            "Content-Type", CONTENT_TYPES.get(extension, "application/octet-stream")
        )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        tick = 0

        try:
            while self.runner.running:
                # Read every time round, so a rate changed in settings reaches
                # pages that are already open.
                charts = tick % self.runner.chart_every == 0
                payload = self.runner.payload(include_charts=charts)
                self.wfile.write(
                    ("data: " + json.dumps(payload) + "\n\n").encode("utf-8")
                )
                self.wfile.flush()
                tick += 1
                time.sleep(self.runner.push_interval)
        except (BrokenPipeError, ConnectionResetError):
            # The operator closed the tab. Not an error.
            return


def serve(
    station,
    host=None,
    port=None,
    config=None,
    factory=None,
    on_start=None,
    settings_path=None,
    saved_config=None,
):
    """Start the dashboard server. Returns the runner and the server.

    Without a factory the settings page can still change live values, but a
    restart has to happen from the terminal. Without a settings_path changes
    last until the process exits.
    """
    from ..config import Config

    config = config if config is not None else getattr(station, "config", None) or Config()
    host = config.host if host is None else host
    port = config.port if port is None else port

    runner = StationRunner(
        station,
        config,
        factory=factory,
        on_start=on_start,
        settings_path=settings_path,
        saved_config=saved_config,
    )
    handler = type("BoundHandler", (DashboardHandler,), {"runner": runner})
    server = ThreadingHTTPServer((host, port), handler)
    runner.start()
    return runner, server
