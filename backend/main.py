# backend/main.py
import asyncio
import json
import sqlite3
import urllib.parse
import os
from threading import Thread
from http.server import HTTPServer, SimpleHTTPRequestHandler
from config import UNITS_CONFIG, SAFETY_SETTINGS
from services.status_checker import (
    scan_ip_channels,
    check_channel_playback,
    bulk_scan_unit_gaps,
    get_nvr_storage,
)
from services.history_store import (
    get_latest_recording_status,
    get_recording_history,
    record_monitor_snapshot,
)

class CameraAPIRouter(SimpleHTTPRequestHandler):
    def _is_local_app_request(self):
        origin = self.headers.get('Origin')
        return (
            self.client_address[0] in ('127.0.0.1', '::1')
            and origin in (None, '', 'http://localhost:3003', 'http://127.0.0.1:3003')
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
        if not request_path.startswith('/api'):
            frontend_dir = os.path.join(os.path.dirname(__file__), '../frontend')
            rel_path = request_path.lstrip('/')
            if not rel_path:
                rel_path = 'index.html'
            return os.path.join(frontend_dir, rel_path)
        return super().translate_path(path)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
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
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == '/api/recording-monitor':
            if not self._is_local_app_request():
                self._send_json({"error": "Recording monitoring is only available from this computer."}, status=403)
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

        if parsed.path != '/api/shutdown':
            self.send_error(404, "Not Found")
            return

        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._send_json({"error": "Shutdown is only allowed from this computer."}, status=403)
            return

        self._send_json({"message": "Backend is shutting down."}, status=202)
        Thread(target=self.server.shutdown, daemon=True).start()

    def _send_json(self, data, status=200):
        """Helper to send uniform JSON responses with CORS headers"""
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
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
