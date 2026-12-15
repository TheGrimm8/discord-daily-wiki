"""The web control panel: a small JSON API plus static files, on Python's
built-in HTTP server (no extra dependencies). Protected by one password."""

import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import feeds
import wiki
from common import COMMIT, DATA_DIR, TZ, UPDATED, VERSION, log, now
from poster import check_webhook

STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES = {"app.js", "style.css", "login.js"}
COOKIE = "ddw_session"
SESSION_DAYS = 30


# ---------------------------------------------------------------- auth
def _read_or_create(path, make):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        value = make()
        path.write_text(value)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return value


def web_password():
    pw = os.environ.get("WEB_PASSWORD", "").strip()
    if pw:
        return pw, False
    return _read_or_create(DATA_DIR / "web_password.txt", lambda: secrets.token_urlsafe(9)), True


def _secret():
    return _read_or_create(DATA_DIR / "secret_key", lambda: secrets.token_hex(32)).encode()


def _sign(expires):
    pw_hash = hashlib.sha256(web_password()[0].encode()).hexdigest()  # changing the password logs everyone out
    return hmac.new(_secret(), f"{expires}|{pw_hash}".encode(), hashlib.sha256).hexdigest()


def make_session():
    expires = int(time.time()) + SESSION_DAYS * 86400
    return f"{expires}.{_sign(expires)}"


def valid_session(value):
    try:
        expires, sig = value.split(".", 1)
        return int(expires) > time.time() and hmac.compare_digest(sig, _sign(int(expires)))
    except (ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- API
def api_list():
    cfg = feeds.load_config()
    return {
        "timezone": TZ.key,
        "now": now().isoformat(),
        "app": {"version": VERSION, "updated": UPDATED or None, "commit": COMMIT or None},
        "feeds": [dict(f, status=feeds.feed_status(f)) for f in cfg["feeds"]],
    }


class ApiError(Exception):
    def __init__(self, status, payload):
        super().__init__(str(payload))
        self.status, self.payload = status, payload


def api_route(method, parts, body):
    # parts: path split after /api/
    if method == "GET" and parts == ["feeds"]:
        return api_list()

    if method == "POST" and parts == ["feeds"]:
        feed, errors = feeds.validate_feed(body)
        if errors:
            raise ApiError(400, {"errors": errors})
        feeds.save_feed(feed, is_new=True)
        log(f"[{feed['name']}] Created from the web panel")
        return {"feed": feed}

    if len(parts) >= 2 and parts[0] == "feeds":
        feed_id = parts[1]
        if not feeds.get_feed(feed_id):
            raise ApiError(404, {"error": "That feed doesn't exist any more"})
        if method == "PUT" and len(parts) == 2:
            old = feeds.get_feed(feed_id)
            feed, errors = feeds.validate_feed(dict(body, enabled=old.get("enabled", True)), existing_id=feed_id)
            if errors:
                raise ApiError(400, {"errors": errors})
            feeds.save_feed(feed, is_new=False)
            log(f"[{feed['name']}] Updated from the web panel")
            return {"feed": feed}
        if method == "DELETE" and len(parts) == 2:
            feeds.delete_feed(feed_id)
            return {"deleted": feed_id}
        if method == "POST" and len(parts) == 3 and parts[2] in ("pause", "resume"):
            return {"feed": feeds.set_enabled(feed_id, parts[2] == "resume")}
        if method == "POST" and len(parts) == 3 and parts[2] == "post-now":
            try:
                return {"result": feeds.post_feed(feeds.get_feed(feed_id))}
            except Exception as e:
                raise ApiError(502, {"error": str(e)})

    if method == "POST" and parts == ["tables"]:
        page = str(body.get("wiki_page", "")).strip()
        if not page:
            raise ApiError(400, {"error": "Paste a link to a wiki page first"})
        try:
            return wiki.describe_tables(page, str(body.get("title_column", "")))
        except Exception as e:
            raise ApiError(502, {"error": f"Couldn't read that page: {e}"})

    if method == "POST" and parts == ["webhooks", "test"]:
        urls = [str(u).strip() for u in body.get("webhooks") or [] if str(u).strip()][:25]
        return {"results": [dict(check_webhook(u), url=u) for u in urls]}

    raise ApiError(404, {"error": "Not found"})


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "discord-daily-wiki"
    sys_version = ""

    def log_message(self, fmt, *args):  # keep the container log for bot activity
        pass

    # -- helpers
    def _security_headers(self):
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' https: data:; style-src 'self'; "
                         "script-src 'self'; frame-ancestors 'none'; form-action 'self'")

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, data, headers=None):
        self._send(status, json.dumps(data).encode(), "application/json", headers)

    def _redirect(self, where, headers=None):
        self._send(303, b"", headers=dict(headers or {}, Location=where))

    def _logged_in(self):
        jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        return COOKIE in jar and valid_session(jar[COOKIE].value)

    def _cookie_header(self, value, max_age):
        return f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1_000_000:
            raise ApiError(413, {"error": "Request too large"})
        return self.rfile.read(length) if length else b""

    def _file(self, name, ctype=None):
        path = STATIC_DIR / name
        ctype = ctype or (mimetypes.guess_type(name)[0] or "application/octet-stream")
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self._send(200, path.read_bytes(), ctype)

    # -- verbs
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/static/") and path[8:] in STATIC_FILES:
            return self._file(path[8:])
        if path == "/login":
            return self._file("login.html", "text/html")
        if path == "/logout":
            return self._redirect("/login", {"Set-Cookie": self._cookie_header("", 0)})
        if path == "/healthz":
            return self._send(200, b"ok")
        if not self._logged_in():
            if path.startswith("/api/"):
                return self._json(401, {"error": "Please log in again"})
            return self._redirect("/login")
        if path in ("/", "/index.html"):
            return self._file("index.html", "text/html")
        if path.startswith("/api/"):
            return self._api("GET", path)
        self._send(404, b"Not found")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            return self._login()
        self._guarded_api("POST", path)

    def do_PUT(self):
        self._guarded_api("PUT", urlparse(self.path).path)

    def do_DELETE(self):
        self._guarded_api("DELETE", urlparse(self.path).path)

    def _login(self):
        try:
            form = parse_qs(self._body().decode(errors="replace"))
        except ApiError:
            form = {}
        given = (form.get("password") or [""])[0]
        if hmac.compare_digest(given.encode(), web_password()[0].encode()):
            return self._redirect("/", {"Set-Cookie": self._cookie_header(make_session(), SESSION_DAYS * 86400)})
        time.sleep(1.5)  # slow down guessing
        log("Web panel: wrong password entered")
        self._redirect("/login?error=1")

    def _guarded_api(self, method, path):
        if not path.startswith("/api/"):
            return self._send(404, b"Not found")
        if not self._logged_in():
            return self._json(401, {"error": "Please log in again"})
        # Only accept JSON: a form on another website can't send that without
        # the browser's permission, which blocks cross-site request forgery.
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._json(415, {"error": "Expected JSON"})
        self._api(method, path)

    def _api(self, method, path):
        parts = [p for p in path[len("/api/"):].split("/") if p]
        try:
            raw = self._body() if method in ("POST", "PUT") else b""
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                raise ApiError(400, {"error": "Expected a JSON object"})
            self._json(200, api_route(method, parts, body))
        except ApiError as e:
            self._json(e.status, e.payload)
        except json.JSONDecodeError:
            self._json(400, {"error": "Invalid JSON"})
        except KeyError:
            self._json(404, {"error": "That feed doesn't exist any more"})
        except Exception as e:
            log(f"Web panel error on {method} {path}: {e}")
            self._json(500, {"error": str(e)})


def serve(port):
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    pw, generated = web_password()
    log(f"Web panel on port {port}")
    if generated:
        log(f"Web panel password: {pw}   (set the WEB_PASSWORD variable to choose your own)")
    server.serve_forever()
