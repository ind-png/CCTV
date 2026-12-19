# backend/main.py
import asyncio
import hmac
import ipaddress
import json
import secrets
import sqlite3
import time
import urllib.parse
import os
from http.cookies import CookieError, SimpleCookie
from threading import Thread
from http.server import HTTPServer, SimpleHTTPRequestHandler
from config import (
    APP_ALLOWED_ORIGINS,
    APP_COOKIE_SECURE,
    APP_LOGIN_PASSWORD,
    APP_LOGIN_USERNAME,
    UNITS_CONFIG,
    SAFETY_SETTINGS,
)
from services.status_checker import (
    scan_ip_channels,
    scan_all_nvr_statuses,
    check_channel_playback,
    bulk_scan_unit_gaps,
    get_nvr_storage,
)
from services.history_store import (
    get_latest_recording_status,
    get_recording_history,
    record_monitor_snapshot,
)

SESSION_COOKIE_NAME = "camera_inspector_session"
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60
AUTH_SESSIONS = {}


class CameraAPIRouter(SimpleHTTPRequestHandler):
    def _is_allowed_client(self):
        try:
            client_ip = ipaddress.ip_address(self.client_address[0])
        except (AttributeError, ValueError):
            return False
        if isinstance(client_ip, ipaddress.IPv6Address) and client_ip.ipv4_mapped:
            client_ip = client_ip.ipv4_mapped
        return client_ip.is_loopback or client_ip.is_private

    def _is_local_app_request(self):
        origin = self.headers.get('Origin')
        try:
            client_ip = ipaddress.ip_address(self.client_address[0])
        except (AttributeError, ValueError):
            return False
        if isinstance(client_ip, ipaddress.IPv6Address) and client_ip.ipv4_mapped:
            client_ip = client_ip.ipv4_mapped
        if not origin:
            return client_ip.is_loopback or client_ip.is_private
        allowed_origin = origin.rstrip("/") in APP_ALLOWED_ORIGINS
        if client_ip.is_loopback:
            return allowed_origin
        return client_ip.is_private and allowed_origin and origin not in {
            "http://localhost:3003",
            "http://127.0.0.1:3003",
        }

    def _get_session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel else None

    def _is_authenticated(self):
        token = self._get_session_token()
        if not token:
            return False
        expires_at = AUTH_SESSIONS.get(token)
        if expires_at is None:
            return False
        if expires_at <= time.time():
            AUTH_SESSIONS.pop(token, None)
            return False
        return True

    def _redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _read_json_body(self):
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None, "Invalid request length."
        if content_length < 1 or content_length > 8192:
            return None, "Invalid request body."
        try:
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "Invalid JSON request body."
        if not isinstance(payload, dict):
            return None, "Invalid request body."
        return payload, None

    def _handle_login(self):
        if not APP_LOGIN_USERNAME or not APP_LOGIN_PASSWORD:
            self._send_json(
                {"error": "Login is not configured on this server."},
                status=503,
            )
            return

        payload, error = self._read_json_body()
        if error:
            self._send_json({"error": error}, status=400)
            return

        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            self._send_json({"error": "Invalid username or password."}, status=401)
            return

        username_matches = hmac.compare_digest(
            username.encode("utf-8"),
            APP_LOGIN_USERNAME.encode("utf-8"),
        )
        password_matches = hmac.compare_digest(
            password.encode("utf-8"),
            APP_LOGIN_PASSWORD.encode("utf-8"),
        )
        if not (username_matches and password_matches):
            self._send_json({"error": "Invalid username or password."}, status=401)
            return

        token = secrets.token_urlsafe(32)
        AUTH_SESSIONS[token] = time.time() + SESSION_MAX_AGE_SECONDS
        cookie = (
            f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; "
            f"SameSite=Strict; Max-Age={SESSION_MAX_AGE_SECONDS}"
        )
        if APP_COOKIE_SECURE:
            cookie += "; Secure"
        self._send_json(
            {"authenticated": True},
            extra_headers={"Set-Cookie": cookie},
        )

    def _handle_logout(self):
        token = self._get_session_token()
        if token:
            AUTH_SESSIONS.pop(token, None)
        cookie = (
            f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; "
            "SameSite=Strict; Max-Age=0"
        )
        if APP_COOKIE_SECURE:
            cookie += "; Secure"
        self._send_json(
            {"authenticated": False},
            extra_headers={"Set-Cookie": cookie},
        )

    def end_headers(self):
        if not urllib.parse.urlparse(self.path).path.startswith('/api'):
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
        super().end_headers()

    def translate_path(self, path):
        # Serve static HTML/CSS/JS files from the frontend folder
        request_path = urllib.parse.urlparse(path).path
        if request_path == "/login":
            request_path = "/login.html"
        if not request_path.startswith('/api'):
            frontend_dir = os.path.join(os.path.dirname(__file__), '../frontend')
            rel_path = request_path.lstrip('/')
            if not rel_path:
                rel_path = 'index.html'
            return os.path.join(frontend_dir, rel_path)
        return super().translate_path(path)

    def do_GET(self):
        if not self._is_allowed_client():
            self._send_json({"error": "This app is available on the company network only."}, status=403)
            return

        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return

        if parsed.path == "/api/auth/session":
            self._send_json({"authenticated": self._is_authenticated()})
            return

        public_login_paths = {
            "/login",
            "/login.html",
            "/css/login.css",
            "/js/login.js",
        }
        if parsed.path in public_login_paths:
            if parsed.path in ("/login", "/login.html") and self._is_authenticated():
                self._redirect("/")
                return
            super().do_GET()
            return

        if not self._is_authenticated():
            if parsed.path.startswith("/api/"):
                self._send_json({"error": "Please log in to continue."}, status=401)
            else:
                self._redirect("/login")
            return
        
        # API 1: List Available NVR Units for UI Dropdown and Group List
        if parsed.path == '/api/units':
            units = [
                {
                    "full_ip": ip,
                    "short_ip": conf.get("short_ip", ip),
                    "name": conf.get("name", "NVR Unit"),
                    "group": conf.get("group", "General")
                }
                for ip, conf in UNITS_CONFIG.items()
            ]
            self._send_json({"units": units}, status=200)
            return

        if parsed.path == '/api/nvr-overview':
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                overview = loop.run_until_complete(scan_all_nvr_statuses())
            finally:
                loop.close()

            self._send_json(overview, status=200)
            return

        # Read recording stop/resume history saved by playback monitoring.
        if parsed.path == '/api/recording-history':
            if not self._is_local_app_request():
                self._send_json({"error": "Recording history is only available from this computer."}, status=403)
                return

            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            try:
                limit = int(query.get('limit', [200])[0])
            except ValueError:
                self._send_json({"error": "The history limit must be a whole number."}, status=400)
                return

            try:
                latest_only = query.get('latest', ['0'])[0] == '1'
                history = (
                    get_latest_recording_status(target_ip)
                    if latest_only
                    else get_recording_history(target_ip, limit=limit)
                )
            except (OSError, sqlite3.Error) as exc:
                self._send_json({"error": f"Recording history is unavailable: {exc}"}, status=500)
                return

            self._send_json({"events": history}, status=200)
            return

        # API 2: Check Camera Online/Offline Status (Up/Down Health)
        if parsed.path == '/api/check-status':
            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            
            if not target_ip:
                self._send_json({"error": "Please provide an IP address or Unit name (e.g. 19.10, 10.200, 10.201)"}, status=400)
                return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                scan_data = loop.run_until_complete(scan_ip_channels(target_ip))
            finally:
                loop.close()
            
            if isinstance(scan_data, dict) and scan_data.get("error"):
                self._send_service_error(
                    scan_data,
                    "An error occurred during camera scan"
                )
                return

            self._send_json(scan_data, status=200)
            return

        # Read-only NVR storage inventory for the Camera Storage view.
        if parsed.path == '/api/storage':
            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            if not target_ip:
                self._send_json({"error": "Please provide an NVR IP or configured alias."}, status=400)
                return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                storage_data = loop.run_until_complete(get_nvr_storage(target_ip))
            finally:
                loop.close()

            if isinstance(storage_data, dict) and storage_data.get("error"):
                self._send_service_error(storage_data, "Failed to retrieve NVR storage")
                return

            self._send_json(storage_data, status=200)
            return

        # API 3: Single Channel Playback Retention & Gaps
        if parsed.path == '/api/playback-status':
            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            channel_id = query.get('channel', [None])[0]
            try:
                days = int(query.get('days', [2])[0])
            except ValueError:
                days = 2
            try:
                min_gap = int(query.get('min_gap', [300])[0])
            except ValueError:
                min_gap = 300

            if not target_ip or not channel_id:
                self._send_json({"error": "Missing 'ip' or 'channel' parameter"}, status=400)
                return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                playback_data = loop.run_until_complete(check_channel_playback(target_ip, channel_id, days=days, min_gap_seconds=min_gap))
            finally:
                loop.close()

            if isinstance(playback_data, dict) and playback_data.get("error"):
                self._send_service_error(
                    playback_data,
                    "Failed to retrieve playback data"
                )
                return

            self._send_json(playback_data, status=200)
            return

        # API 4: Bulk Unit Playback & Gap Audit for ALL Cameras
        if parsed.path == '/api/bulk-playback-gaps':
            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            try:
                days = int(query.get('days', [2])[0])
            except ValueError:
                days = 2
            try:
                min_gap = int(query.get('min_gap', [300])[0])
            except ValueError:
                min_gap = 300

            if not target_ip:
                self._send_json({"error": "Missing 'ip' parameter for bulk playback audit"}, status=400)
                return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                bulk_data = loop.run_until_complete(bulk_scan_unit_gaps(target_ip, days=days, min_gap_seconds=min_gap))
            finally:
                loop.close()

            if isinstance(bulk_data, dict) and bulk_data.get("error"):
                self._send_service_error(
                    bulk_data,
                    "Failed to audit playback gaps"
                )
                return

            bulk_data["audit_days"] = days
            self._send_json(bulk_data, status=200)
            return

        # API 5: Dedicated Camera Gaps REST API (Single Channel or Full Unit Audit)
        if parsed.path == '/api/camera-gaps':
            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            channel_id = query.get('channel', [None])[0]
            try:
                days = int(query.get('days', [2])[0])
            except ValueError:
                days = 2
            try:
                min_gap = int(query.get('min_gap', [300])[0])
            except ValueError:
                min_gap = 300

            if not target_ip:
                self._send_json({"error": "Missing 'ip' parameter (e.g. /api/camera-gaps?ip=19.10)"}, status=400)
                return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                if channel_id:
                    data = loop.run_until_complete(check_channel_playback(target_ip, channel_id, days=days, min_gap_seconds=min_gap))
                else:
                    data = loop.run_until_complete(bulk_scan_unit_gaps(target_ip, days=days, min_gap_seconds=min_gap))
            finally:
                loop.close()

            if isinstance(data, dict) and data.get("error"):
                self._send_service_error(
                    data,
                    "Failed to retrieve camera gaps"
                )
                return

            self._send_json(data, status=200)
            return

        # Fallback to static file handler
        super().do_GET()

    def do_POST(self):
        if not self._is_allowed_client():
            self._send_json({"error": "This app is available on the company network only."}, status=403)
            return

        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/auth/login":
            if not self._is_local_app_request():
                self._send_json({"error": "Login request origin is not allowed."}, status=403)
                return
            self._handle_login()
            return

        if parsed.path == "/api/auth/logout":
            if not self._is_local_app_request():
                self._send_json({"error": "Logout request origin is not allowed."}, status=403)
                return
            self._handle_logout()
            return

        if parsed.path == '/api/shutdown':
            if self.client_address[0] not in ('127.0.0.1', '::1'):
                self._send_json({"error": "Shutdown is only allowed from this computer."}, status=403)
                return
            self._send_json({"message": "Backend is shutting down."}, status=202)
            Thread(target=self.server.shutdown, daemon=True).start()
            return

        if not self._is_authenticated():
            self._send_json({"error": "Please log in to continue."}, status=401)
            return

        if parsed.path == '/api/recording-monitor':
            if not self._is_local_app_request():
                self._send_json({"error": "Recording monitoring request origin is not allowed."}, status=403)
                return

            query = urllib.parse.parse_qs(parsed.query)
            target_ip = query.get('ip', [None])[0]
            try:
                days = int(query.get('days', [2])[0])
            except ValueError:
                days = 2
            try:
                min_gap = int(query.get('min_gap', [300])[0])
            except ValueError:
                min_gap = 300

            if not target_ip:
                self._send_json({"error": "Missing 'ip' parameter for recording monitoring."}, status=400)
                return

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                bulk_data = loop.run_until_complete(
                    bulk_scan_unit_gaps(
                        target_ip,
                        days=days,
                        min_gap_seconds=min_gap
                    )
                )
            finally:
                loop.close()

            if isinstance(bulk_data, dict) and bulk_data.get("error"):
                self._send_service_error(
                    bulk_data,
                    "Failed to monitor recording status"
                )
                return

            bulk_data["audit_days"] = days
            try:
                bulk_data["recording_events"] = record_monitor_snapshot(bulk_data)
            except (OSError, sqlite3.Error, ValueError) as exc:
                self._send_json(
                    {"error": f"Recording status was checked, but history could not be saved: {exc}"},
                    status=500
                )
                return

            self._send_json(bulk_data, status=200)
            return

        self.send_error(404, "Not Found")

    def _send_json(self, data, status=200, extra_headers=None):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        origin = self.headers.get("Origin")
        if origin and origin.rstrip("/") in APP_ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def _send_service_error(self, data, fallback_message):
        status = data.pop("_http_status", 400)
        self._send_json(
            {"error": data.get("message", fallback_message)},
            status=status
        )

if __name__ == '__main__':
    os.chdir(os.path.dirname(__file__))
    server = HTTPServer(('0.0.0.0', 3003), CameraAPIRouter)
    print("Server running at: http://localhost:3003")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped gracefully.")
    finally:
        server.server_close()
