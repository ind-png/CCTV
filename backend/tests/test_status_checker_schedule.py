import asyncio
import io
import json
import unittest
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from services.status_checker import (
    DEFAULT_24X7_SCHEDULE,
    bulk_scan_unit_gaps,
    build_gap_record,
    check_channel_playback,
    find_recording_gaps,
    fetch_track_segments,
    format_nvr_search_datetime,
    get_active_schedule_modes,
    get_scheduled_continuous_gaps,
    get_scheduled_recording_intervals,
    intersect_intervals,
    parse_nvr_clock,
    parse_nvr_storage,
    parse_streaming_channel_audio,
    parse_track_recording_schedules,
    scan_all_nvr_statuses,
    scan_ip_channels,
)
from main import CameraAPIRouter


TRACKS_XML = """\
<TrackList>
  <Track>
    <id>1301</id>
    <TrackSchedule>
      <ScheduleAction>
        <ScheduleActionStartTime><DayOfWeek>Monday</DayOfWeek><TimeOfDay>09:00:00</TimeOfDay></ScheduleActionStartTime>
        <ScheduleActionEndTime><DayOfWeek>Monday</DayOfWeek><TimeOfDay>17:00:00</TimeOfDay></ScheduleActionEndTime>
        <Actions><Record>true</Record><ActionRecordingMode>CMR</ActionRecordingMode></Actions>
      </ScheduleAction>
      <ScheduleAction>
        <ScheduleActionStartTime><DayOfWeek>Tuesday</DayOfWeek><TimeOfDay>00:00:00</TimeOfDay></ScheduleActionStartTime>
        <ScheduleActionEndTime><DayOfWeek>Tuesday</DayOfWeek><TimeOfDay>23:59:59</TimeOfDay></ScheduleActionEndTime>
        <Actions><Record>true</Record><ActionRecordingMode>MOTION</ActionRecordingMode></Actions>
      </ScheduleAction>
    </TrackSchedule>
  </Track>
  <Track>
    <id>1401</id>
    <TrackSchedule>
      <ScheduleAction>
        <ScheduleActionStartTime><DayOfWeek>Monday</DayOfWeek><TimeOfDay>00:00:00</TimeOfDay></ScheduleActionStartTime>
        <ScheduleActionEndTime><DayOfWeek>Monday</DayOfWeek><TimeOfDay>23:59:59</TimeOfDay></ScheduleActionEndTime>
        <Actions><Record>true</Record><ActionRecordingMode>MOTION</ActionRecordingMode></Actions>
      </ScheduleAction>
    </TrackSchedule>
  </Track>
</TrackList>
"""


class RecordingScheduleTests(unittest.TestCase):
    def test_all_nvr_overview_counts_statuses_and_keeps_scan_errors_visible(self):
        async def mock_scan(ip):
            responses = {
                "192.168.1.10": {
                    "success": True, "ip": ip, "short_ip": "1.10", "name": "Healthy",
                    "total": 2, "online": 2, "offline": 0,
                    "channels": [{"channel": "CH-01", "name": "Lobby", "status": "ONLINE"}],
                },
                "192.168.1.11": {
                    "success": True, "ip": ip, "short_ip": "1.11", "name": "Stopped",
                    "total": 3, "online": 2, "offline": 1,
                },
                "192.168.1.12": {"error": True, "message": "Connection Timeout"},
            }
            return responses[ip]

        with (
            patch(
                "services.status_checker.UNITS_CONFIG",
                {
                    "192.168.1.10": {"name": "Healthy", "short_ip": "1.10"},
                    "192.168.1.11": {"name": "Stopped", "short_ip": "1.11"},
                    "192.168.1.12": {"name": "Unavailable", "short_ip": "1.12"},
                },
            ),
            patch(
                "services.status_checker.scan_ip_channels",
                new_callable=AsyncMock,
                side_effect=mock_scan,
            ),
        ):
            result = asyncio.run(scan_all_nvr_statuses())

        self.assertEqual(
            (result["total_nvrs"], result["up_nvrs"], result["down_nvrs"]),
            (3, 2, 1),
        )
        self.assertEqual(
            (result["total_cameras"], result["online_cameras"], result["offline_cameras"]),
            (5, 4, 1),
        )
        self.assertFalse(result["all_ok"])
        self.assertEqual(
            [unit["status"] for unit in result["units"]],
            ["ALL_OK", "STOPPED", "DOWN"],
        )
        self.assertEqual(result["units"][2]["error"], "Connection Timeout")
        self.assertEqual(
            result["units"][0]["channels"],
            [{"channel": "CH-01", "name": "Lobby", "status": "ONLINE"}],
        )

    def test_nvr_clock_uses_its_reported_local_offset(self):
        device_timezone, now = parse_nvr_clock(
            "<Time><localTime>2026-11-19T12:54:42+05:30</localTime></Time>"
        )

        self.assertEqual(device_timezone.utcoffset(None), timedelta(hours=5, minutes=30))
        self.assertEqual(now, datetime(2026, 11, 19, 7, 24, 42, tzinfo=timezone.utc))
        self.assertEqual(
            format_nvr_search_datetime(now, device_timezone),
            "2026-11-19T12:54:42",
        )

    def test_nvr_clock_rejects_timezone_less_local_time(self):
        with self.assertRaisesRegex(ValueError, "timezone offset"):
            parse_nvr_clock(
                "<Time><localTime>2026-11-19T12:54:42</localTime></Time>"
            )

    def test_cache_busted_frontend_script_resolves_to_existing_file(self):
        handler = object.__new__(CameraAPIRouter)

        script_path = handler.translate_path(
            "/js/app.js?v=20261119-gap-list"
        )

        self.assertTrue(os.path.isfile(script_path))
        self.assertEqual(os.path.basename(script_path), "app.js")

    def test_recording_history_api_accepts_local_and_allowlisted_lan_origins(self):
        handler = object.__new__(CameraAPIRouter)
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {"Origin": "http://localhost:3003"}
        self.assertTrue(handler._is_local_app_request())

        handler.headers = {"Origin": "https://untrusted.example"}
        self.assertFalse(handler._is_local_app_request())

        handler.client_address = ("192.168.19.50", 12345)
        handler.headers = {"Origin": "http://localhost:3003"}
        self.assertFalse(handler._is_local_app_request())

        handler.client_address = ("192.168.11.50", 12345)
        handler.headers = {"Origin": "http://192.168.11.210:3003"}
        with patch(
            "main.APP_ALLOWED_ORIGINS",
            {"http://192.168.11.210:3003"},
        ):
            self.assertTrue(handler._is_local_app_request())

    def test_login_creates_an_http_only_session_for_valid_credentials(self):
        body = json.dumps({
            "username": "Indsphinx",
            "password": "test-password",
        }).encode("utf-8")
        handler = object.__new__(CameraAPIRouter)
        handler.path = "/api/auth/login"
        handler.client_address = ("192.168.11.50", 12345)
        handler.headers = {
            "Origin": "http://192.168.11.210:3003",
            "Content-Length": str(len(body)),
        }
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()

        with (
            patch("main.APP_LOGIN_USERNAME", "Indsphinx"),
            patch("main.APP_LOGIN_PASSWORD", "test-password"),
            patch("main.APP_COOKIE_SECURE", False),
            patch(
                "main.APP_ALLOWED_ORIGINS",
                {"http://192.168.11.210:3003"},
            ),
            patch.dict("main.AUTH_SESSIONS", {}, clear=True),
        ):
            handler.do_POST()

            cookie_header = next(
                call.args[1]
                for call in handler.send_header.call_args_list
                if call.args[0] == "Set-Cookie"
            )
            token = cookie_header.split("=", 1)[1].split(";", 1)[0]
            handler.headers["Cookie"] = f"camera_inspector_session={token}"
            self.assertTrue(handler._is_authenticated())
            self.assertIn("HttpOnly", cookie_header)
            self.assertIn("SameSite=Strict", cookie_header)

        handler.send_response.assert_called_once_with(200)

    def test_dashboard_api_rejects_an_unauthenticated_lan_client(self):
        handler = object.__new__(CameraAPIRouter)
        handler.path = "/api/units"
        handler.client_address = ("192.168.11.50", 12345)
        handler.headers = {"Origin": "http://192.168.11.210:3003"}
        handler._send_json = Mock()

        with patch.dict("main.AUTH_SESSIONS", {}, clear=True):
            handler.do_GET()

        handler._send_json.assert_called_once_with(
            {"error": "Please log in to continue."},
            status=401,
        )

    def test_nvr_overview_api_returns_aggregated_status_to_authenticated_clients(self):
        handler = object.__new__(CameraAPIRouter)
        handler.path = "/api/nvr-overview"
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {"Cookie": "camera_inspector_session=overview-test"}
        handler._send_json = Mock()
        overview = {"total_nvrs": 1, "all_ok": True, "units": []}

        with (
            patch.dict("main.AUTH_SESSIONS", {"overview-test": 9999999999}, clear=True),
            patch(
                "main.scan_all_nvr_statuses",
                new_callable=AsyncMock,
                return_value=overview,
            ),
        ):
            handler.do_GET()

        handler._send_json.assert_called_once_with(overview, status=200)

    def test_login_rejects_invalid_credentials_without_creating_a_session(self):
        body = json.dumps({
            "username": "Indsphinx",
            "password": "incorrect",
        }).encode("utf-8")
        handler = object.__new__(CameraAPIRouter)
        handler.path = "/api/auth/login"
        handler.client_address = ("192.168.11.50", 12345)
        handler.headers = {
            "Origin": "http://192.168.11.210:3003",
            "Content-Length": str(len(body)),
        }
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()

        with (
            patch("main.APP_LOGIN_USERNAME", "Indsphinx"),
            patch("main.APP_LOGIN_PASSWORD", "test-password"),
            patch(
                "main.APP_ALLOWED_ORIGINS",
                {"http://192.168.11.210:3003"},
            ),
            patch.dict("main.AUTH_SESSIONS", {}, clear=True),
        ):
            handler.do_POST()

        handler.send_response.assert_called_once_with(401)
        self.assertFalse(any(
            call.args[0] == "Set-Cookie"
            for call in handler.send_header.call_args_list
        ))

    def test_parser_keeps_actions_associated_with_each_camera_track(self):
        schedules = parse_track_recording_schedules(TRACKS_XML)

        self.assertEqual([action["mode"] for action in schedules[13]], ["CMR", "MOTION"])
        self.assertEqual([action["mode"] for action in schedules[14]], ["MOTION"])

    def test_camera_status_scan_accepts_namespace_less_nvr_xml(self):
        status_xml = """\
<InputProxyChannelStatusList>
  <InputProxyChannelStatus>
    <id>1</id><online>true</online>
    <sourceInputPortDescriptor><ipAddress>192.168.33.21</ipAddress><proxyProtocol>HIKVISION</proxyProtocol></sourceInputPortDescriptor>
  </InputProxyChannelStatus>
  <InputProxyChannelStatus>
    <id>2</id><online>false</online><chanDetectResult>netUnreachable</chanDetectResult>
  </InputProxyChannelStatus>
  <InputProxyChannelStatus>
    <id>3</id><online>true</online>
  </InputProxyChannelStatus>
  <InputProxyChannelStatus>
    <id>4</id><online>true</online>
  </InputProxyChannelStatus>
  <InputProxyChannelStatus>
    <id>5</id><online>true</online>
  </InputProxyChannelStatus>
</InputProxyChannelStatusList>
"""
        names_xml = """\
<InputProxyChannelList>
  <InputProxyChannel><id>1</id><name>Lobby</name><audioInputEnabled>true</audioInputEnabled></InputProxyChannel>
  <InputProxyChannel><id>2</id><name>Warehouse</name><Audio><enabled>false</enabled></Audio></InputProxyChannel>
  <InputProxyChannel><id>3</id><name>Office</name></InputProxyChannel>
  <InputProxyChannel><id>4</id><name>Loading Bay</name></InputProxyChannel>
  <InputProxyChannel><id>5</id><name>Unknown Audio</name></InputProxyChannel>
</InputProxyChannelList>
"""
        streaming_xml = """\
<StreamingChannelList>
  <StreamingChannel><id>101</id><Video><videoInputChannelID>1</videoInputChannelID></Video><Audio><enabled>true</enabled></Audio></StreamingChannel>
  <StreamingChannel><id>201</id><Video><videoInputChannelID>2</videoInputChannelID></Video><Audio><enabled>false</enabled></Audio></StreamingChannel>
  <StreamingChannel><id>301</id><Video><videoInputChannelID>3</videoInputChannelID></Video></StreamingChannel>
  <StreamingChannel><id>401</id><Video><videoInputChannelID>4</videoInputChannelID></Video><Audio /></StreamingChannel>
</StreamingChannelList>
"""

        with patch(
            "services.status_checker.fetch_isapi_digest",
            new_callable=AsyncMock,
            side_effect=[status_xml, names_xml, streaming_xml],
        ):
            result = asyncio.run(scan_ip_channels("192.168.33.10"))

        self.assertTrue(result["success"])
        self.assertEqual(result["total"], 5)
        self.assertEqual(
            [(channel["name"], channel["status"], channel["ip"]) for channel in result["channels"]],
            [
                ("Lobby", "ONLINE", "192.168.33.21"),
                ("Warehouse", "OFFLINE", "N/A"),
                ("Office", "ONLINE", "N/A"),
                ("Loading Bay", "ONLINE", "N/A"),
                ("Unknown Audio", "ONLINE", "N/A"),
            ],
        )
        self.assertEqual(
            [channel["audio_status"] for channel in result["channels"]],
            ["ENABLED", "DISABLED", "DISABLED", "UNKNOWN", "UNKNOWN"],
        )
        self.assertEqual(
            result["channels"][0]["audio_status_source"],
            "NVR_CONFIGURATION",
        )
        self.assertEqual(result["channels"][4]["audio_status_source"], "UNVERIFIED")

    def test_audio_override_marks_video_only_camera_without_changing_neighbor(self):
        status_xml = """\
<InputProxyChannelStatusList>
  <InputProxyChannelStatus><id>5</id><online>true</online></InputProxyChannelStatus>
  <InputProxyChannelStatus><id>6</id><online>true</online></InputProxyChannelStatus>
</InputProxyChannelStatusList>
"""
        names_xml = """\
<InputProxyChannelList>
  <InputProxyChannel><id>5</id><name>S-20 area</name></InputProxyChannel>
  <InputProxyChannel><id>6</id><name>Camera 6</name></InputProxyChannel>
</InputProxyChannelList>
"""
        streaming_xml = """\
<StreamingChannelList>
  <StreamingChannel><id>501</id><Video><videoInputChannelID>5</videoInputChannelID></Video><Audio><enabled>true</enabled></Audio></StreamingChannel>
  <StreamingChannel><id>601</id><Video><videoInputChannelID>6</videoInputChannelID></Video><Audio><enabled>true</enabled></Audio></StreamingChannel>
</StreamingChannelList>
"""

        with patch(
            "services.status_checker.fetch_isapi_digest",
            new_callable=AsyncMock,
            side_effect=[status_xml, names_xml, streaming_xml],
        ):
            result = asyncio.run(scan_ip_channels("192.168.10.200"))

        audio_by_channel = {
            channel["channel_id"]: (
                channel["audio_status"],
                channel["audio_status_source"],
            )
            for channel in result["channels"]
        }
        self.assertEqual(
            audio_by_channel,
            {
                5: ("DISABLED", "USER_CONFIRMED"),
                6: ("ENABLED", "NVR_CONFIGURATION"),
            },
        )

    def test_nvr_storage_parser_reads_disk_capacity_and_free_space(self):
        disks = parse_nvr_storage("""\
<storage>
  <hddList>
    <hdd>
      <id>1</id><hddName>Disk 1</hddName><status>ok</status>
      <capacity>2048000</capacity><freeSpace>512000</freeSpace>
    </hdd>
    <hdd>
      <id>2</id><status>abnormal</status>
      <capacity>1024000</capacity><freeSpace>1024000</freeSpace>
    </hdd>
  </hddList>
</storage>
""")

        self.assertEqual(len(disks), 2)
        self.assertEqual(disks[0]["name"], "Disk 1")
        self.assertEqual(disks[0]["status"], "ok")
        self.assertEqual(disks[0]["used_mb"], 1536000)
        self.assertEqual(disks[1]["free_mb"], 1024000)

    def test_streaming_audio_parser_rejects_empty_nvr_response(self):
        with self.assertRaisesRegex(ValueError, "any streaming channels"):
            parse_streaming_channel_audio("<StreamingChannelList />")

    def test_storage_api_returns_read_only_nvr_disk_inventory(self):
        handler = object.__new__(CameraAPIRouter)
        handler.path = "/api/storage?ip=19.10"
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {
            "Cookie": "camera_inspector_session=storage-test-session"
        }
        handler._send_json = Mock()
        storage_data = {
            "success": True,
            "ip": "192.168.19.10",
            "disks": [],
            "total_capacity_mb": 0,
            "total_used_mb": 0,
            "total_free_mb": 0,
        }

        with (
            patch.dict("main.AUTH_SESSIONS", {"storage-test-session": 9999999999}),
            patch(
                "main.get_nvr_storage",
                new=AsyncMock(return_value=storage_data),
            ) as get_storage,
        ):
            handler.do_GET()

        get_storage.assert_awaited_once_with("19.10")
        handler._send_json.assert_called_once_with(storage_data, status=200)

    def test_weekly_schedule_expands_and_gap_intersection_excludes_motion_idle_time(self):
        local_timezone = datetime.now().astimezone().tzinfo
        monday = datetime(2026, 11, 2, tzinfo=local_timezone)
        window_start = monday.astimezone(timezone.utc)
        window_end = datetime(2026, 11, 4, tzinfo=local_timezone).astimezone(timezone.utc)
        schedules = parse_track_recording_schedules(TRACKS_XML)
        intervals = get_scheduled_recording_intervals(
            schedules[13], window_start, window_end
        )

        cmr = intervals["CMR"]
        motion = intervals["MOTION"]
        self.assertEqual(len(cmr), 1)
        self.assertEqual(len(motion), 1)
        self.assertEqual(
            intersect_intervals([(window_start, window_end)], cmr),
            cmr,
        )
        cmr_start, cmr_end = cmr[0]
        recorded_segments = [
            (cmr_start, cmr_start + timedelta(hours=2)),
            (cmr_start + timedelta(hours=5), cmr_end),
        ]
        scheduled_gaps = intersect_intervals(
            find_recording_gaps(recorded_segments, window_start, window_end),
            cmr,
        )
        self.assertEqual(
            scheduled_gaps,
            [(cmr_start + timedelta(hours=2), cmr_start + timedelta(hours=5))],
        )

        motion_only = get_scheduled_recording_intervals(
            schedules[14], window_start, window_end
        )
        self.assertEqual(
            intersect_intervals(
                [(window_start, window_end)],
                motion_only.get("CMR", []),
            ),
            [],
        )

    def test_schedule_is_active_at_the_clipped_audit_end(self):
        local_timezone = datetime.now().astimezone().tzinfo
        monday = datetime(2026, 11, 2, tzinfo=local_timezone)
        window_start = monday.astimezone(timezone.utc)
        window_end = monday.replace(hour=12).astimezone(timezone.utc)
        schedules = parse_track_recording_schedules(TRACKS_XML)
        intervals = get_scheduled_recording_intervals(
            schedules[13], window_start, window_end
        )

        self.assertEqual(get_active_schedule_modes(intervals, window_end), {"CMR"})

    def test_find_recording_gaps_filters_by_min_gap_seconds(self):
        t0 = datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc)
        # Gap 1: 2 minutes (120s) - should be filtered out by 300s threshold
        # Gap 2: 15 minutes (900s) - genuine real gap
        seg1 = (t0, t0 + timedelta(minutes=58))
        seg2 = (t0 + timedelta(hours=1), t0 + timedelta(hours=2))
        seg3 = (t0 + timedelta(hours=2, minutes=15), t0 + timedelta(hours=3))

        # Default 300s (5m) threshold should ignore the 2-minute gap
        gaps_5m = find_recording_gaps([seg1, seg2, seg3], t0, t0 + timedelta(hours=3), min_gap_seconds=300)
        self.assertEqual(len(gaps_5m), 1)
        self.assertEqual(gaps_5m[0], (t0 + timedelta(hours=2), t0 + timedelta(hours=2, minutes=15)))

        # 60s threshold retains both gaps
        gaps_all = find_recording_gaps([seg1, seg2, seg3], t0, t0 + timedelta(hours=3), min_gap_seconds=60)
        self.assertEqual(len(gaps_all), 2)

    def test_six_minute_0840_gap_is_reported_at_five_minute_threshold(self):
        start = datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=2)
        segments = [
            (start, start + timedelta(minutes=40)),
            (start + timedelta(minutes=46), end),
        ]
        continuous_schedule = {"CMR": [(start, end)]}

        raw_gaps = find_recording_gaps(
            segments, start, end, min_gap_seconds=300
        )

        self.assertEqual(
            get_scheduled_continuous_gaps(raw_gaps, continuous_schedule, 300),
            [(start + timedelta(minutes=40), start + timedelta(minutes=46))],
        )

    def test_gap_record_keeps_end_date_for_overnight_incidents(self):
        start = datetime(2026, 11, 19, 23, 59, tzinfo=timezone.utc)
        gap = build_gap_record(
            start,
            start + timedelta(minutes=2),
            1,
            display_timezone=timezone.utc,
        )

        self.assertEqual(gap["date_key"], "2026-11-19")
        self.assertEqual(gap["end_date_key"], "2026-11-20")
        self.assertEqual(gap["date"], "19-Nov-2026")
        self.assertEqual(gap["start"], "19-Nov-2026 11:59:00 PM")
        self.assertEqual(gap["end"], "20-Nov-2026 12:01:00 AM")

    def test_gap_duration_includes_seconds_beyond_whole_minutes(self):
        start = datetime(2026, 11, 19, 8, 40, tzinfo=timezone.utc)
        gap = build_gap_record(
            start,
            start + timedelta(seconds=349),
            1,
            display_timezone=timezone.utc,
        )

        self.assertEqual(gap["duration_str"], "5 min 49 sec")

    def test_scheduled_filter_does_not_flag_motion_only_idle_periods(self):
        start = datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=2)
        raw_gaps = [(start + timedelta(minutes=40), start + timedelta(minutes=46))]

        self.assertEqual(
            get_scheduled_continuous_gaps(
                raw_gaps, {"MOTION": [(start, end)]}, 300
            ),
            [],
        )

    def test_playback_search_parses_segments_around_six_minute_gap(self):
        response = """\
<CMSearchResult>
  <responseStatus>true</responseStatus>
  <numOfMatches>2</numOfMatches>
  <searchMatchItem><timeSpan>
    <startTime>2026-11-19T08:00:00Z</startTime>
    <endTime>2026-11-19T08:40:00Z</endTime>
  </timeSpan></searchMatchItem>
  <searchMatchItem><timeSpan>
    <startTime>2026-11-19T08:46:00Z</startTime>
    <endTime>2026-11-19T10:00:00Z</endTime>
  </timeSpan></searchMatchItem>
</CMSearchResult>
"""
        device_timezone = timezone(timedelta(hours=5, minutes=30))
        start = datetime(2026, 11, 19, 8, 0, tzinfo=device_timezone).astimezone(timezone.utc)
        end = datetime(2026, 11, 19, 10, 0, tzinfo=device_timezone).astimezone(timezone.utc)

        with patch(
            "services.status_checker.fetch_isapi_digest",
            new=AsyncMock(return_value=response),
        ) as search:
            segments, error = asyncio.run(
                fetch_track_segments(
                    "192.168.19.10",
                    "test-user",
                    "test-password",
                    "1601",
                    start,
                    end,
                    device_timezone,
                )
            )

        self.assertIsNone(error)
        request_xml = search.await_args.kwargs["data"]
        self.assertIn("<startTime>2026-11-19T08:00:00</startTime>", request_xml)
        self.assertNotIn("<startTime>2026-11-19T02:30:00Z</startTime>", request_xml)
        self.assertEqual(
            find_recording_gaps(
                segments, start, end, min_gap_seconds=300
            ),
            [
                (
                    datetime(2026, 11, 19, 8, 40, tzinfo=device_timezone).astimezone(timezone.utc),
                    datetime(2026, 11, 19, 8, 46, tzinfo=device_timezone).astimezone(timezone.utc),
                )
            ],
        )

    def test_hikvision_local_search_response_preserves_the_real_gap(self):
        response = """\
<CMSearchResult>
  <responseStatus>true</responseStatus>
  <numOfMatches>2</numOfMatches>
  <searchMatchItem><timeSpan>
    <startTime>2026-11-19T07:01:00Z</startTime>
    <endTime>2026-11-19T08:41:27Z</endTime>
  </timeSpan></searchMatchItem>
  <searchMatchItem><timeSpan>
    <startTime>2026-11-19T08:47:40Z</startTime>
    <endTime>2026-11-19T12:08:40Z</endTime>
  </timeSpan></searchMatchItem>
</CMSearchResult>
"""
        device_timezone = timezone(timedelta(hours=5, minutes=30))
        start = datetime(2026, 11, 19, 8, 40, tzinfo=device_timezone).astimezone(timezone.utc)
        end = datetime(2026, 11, 19, 8, 50, tzinfo=device_timezone).astimezone(timezone.utc)

        with patch(
            "services.status_checker.fetch_isapi_digest",
            new=AsyncMock(return_value=response),
        ):
            segments, error = asyncio.run(
                fetch_track_segments(
                    "192.168.19.10",
                    "test-user",
                    "test-password",
                    "1601",
                    start,
                    end,
                    device_timezone,
                )
            )

        self.assertIsNone(error)
        gaps = find_recording_gaps(segments, start, end, min_gap_seconds=300)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(
            gaps[0][0],
            datetime(2026, 11, 19, 8, 41, 27, tzinfo=device_timezone).astimezone(timezone.utc),
        )
        self.assertEqual(
            gaps[0][1],
            datetime(2026, 11, 19, 8, 47, 40, tzinfo=device_timezone).astimezone(timezone.utc),
        )
        gap_record = build_gap_record(*gaps[0], 1, display_timezone=device_timezone)
        self.assertEqual(gap_record["start_time"], "08:41:27 AM")
        self.assertEqual(gap_record["end_time"], "08:47:40 AM")

    def test_playback_search_rejects_success_response_without_match_count(self):
        response = "<CMSearchResult><responseStatus>true</responseStatus><statusString>OK</statusString></CMSearchResult>"
        device_timezone = timezone(timedelta(hours=5, minutes=30))
        start = datetime(2026, 11, 19, 8, 0, tzinfo=device_timezone).astimezone(timezone.utc)
        end = start + timedelta(hours=2)

        with patch(
            "services.status_checker.fetch_isapi_digest",
            new=AsyncMock(return_value=response),
        ):
            segments, error = asyncio.run(
                fetch_track_segments(
                    "192.168.19.10",
                    "test-user",
                    "test-password",
                    "1601",
                    start,
                    end,
                    device_timezone,
                )
            )

        self.assertEqual(segments, [])
        self.assertIn("valid match count", error)

    def test_playback_search_401_explains_credentials_and_does_not_retry(self):
        with patch(
            "services.status_checker.fetch_isapi_digest",
            new=AsyncMock(return_value="HTTP_401"),
        ) as request:
            segments, error = asyncio.run(
                fetch_track_segments(
                    "192.168.19.10",
                    "test-user",
                    "test-password",
                    "3301",
                    datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc),
                    datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc),
                    timezone.utc,
                )
            )

        self.assertEqual(segments, [])
        self.assertIn("playback/search permission", error)
        self.assertIn("session limits", error)
        self.assertIn("without retrying", error)
        request.assert_awaited_once()

    def test_bulk_audit_handles_camera_with_no_segments_without_crashing(self):
        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "audio_status_warning": "Audio stream settings are unavailable.",
                    "channels": [{
                        "channel_id": 27,
                        "name": "Camera 27",
                        "ip": "192.168.19.19",
                        "status": "OFFLINE",
                        "audio_status": "ENABLED",
                        "audio_status_source": "NVR_CONFIGURATION",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({27: DEFAULT_24X7_SCHEDULE}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(return_value=([], None)),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(return_value=([], 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.19.10"))

        self.assertNotIn("error", result)
        self.assertEqual(result["scanned_count"], 1)
        self.assertEqual(result["gaps_list"], [])
        self.assertEqual(
            result["audio_status_warning"],
            "Audio stream settings are unavailable.",
        )
        self.assertEqual(
            [camera["channel_id"] for camera in result["stopped_list"]],
            [27],
        )
        self.assertEqual(result["stopped_list"][0]["gaps_count"], 0)
        self.assertEqual(result["stopped_list"][0]["audio_status"], "ENABLED")
        self.assertEqual(
            result["stopped_list"][0]["audio_status_source"],
            "NVR_CONFIGURATION",
        )

    def test_bulk_audit_marks_nvr_auth_failure_as_bad_gateway(self):
        auth_error = (
            "The NVR returned HTTP 401 for playback track 3301. "
            "Check credentials and playback/search permission."
        )
        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 33,
                        "name": "Camera 33",
                        "ip": "192.168.19.33",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({33: DEFAULT_24X7_SCHEDULE}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(return_value=([], auth_error)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.19.10"))

        self.assertTrue(result["error"])
        self.assertEqual(result["_http_status"], 502)
        self.assertIn(auth_error, result["message"])

    def test_service_error_uses_internal_upstream_status_without_exposing_it(self):
        handler = object.__new__(CameraAPIRouter)
        handler._send_json = Mock()
        error = {
            "error": True,
            "message": "NVR authentication failed.",
            "_http_status": 502,
        }

        handler._send_service_error(error, "Playback audit failed.")

        handler._send_json.assert_called_once_with(
            {"error": "NVR authentication failed."},
            status=502,
        )
        self.assertNotIn("_http_status", error)

    def test_manual_recording_monitor_uses_selected_audit_options(self):
        handler = object.__new__(CameraAPIRouter)
        handler.path = (
            "/api/recording-monitor?ip=192.168.19.10&days=7&min_gap=900"
        )
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {
            "Origin": "http://localhost:3003",
            "Cookie": "camera_inspector_session=monitor-test-session",
        }
        handler._send_json = Mock()
        audit_result = {
            "unit_ip": "192.168.19.10",
            "unit_name": "Unit-h",
            "scanned_count": 0,
        }

        with (
            patch.dict("main.AUTH_SESSIONS", {"monitor-test-session": 9999999999}),
            patch(
                "main.bulk_scan_unit_gaps",
                new=AsyncMock(return_value=audit_result),
            ) as bulk_audit,
            patch(
                "main.record_monitor_snapshot",
                return_value=[],
            ) as save_snapshot,
        ):
            handler.do_POST()

        bulk_audit.assert_awaited_once_with(
            "192.168.19.10",
            days=7,
            min_gap_seconds=900,
        )
        save_snapshot.assert_called_once_with(audit_result)
        handler._send_json.assert_called_once_with(
            {
                **audit_result,
                "audit_days": 7,
                "recording_events": [],
            },
            status=200,
        )

    def test_bulk_audit_keeps_online_motion_camera_out_of_stopped_category(self):
        motion_schedule = [
            {**action, "mode": "MOTION"}
            for action in DEFAULT_24X7_SCHEDULE
        ]
        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 27,
                        "name": "Motion Camera 27",
                        "ip": "192.168.19.19",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({27: motion_schedule}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(return_value=([], None)),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(return_value=([], 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.19.10"))

        self.assertEqual(result["stopped_list"], [])
        self.assertEqual(
            [(camera["channel_id"], camera["recording_state"])
             for camera in result["continuous_list"]],
            [(27, "MOTION_SCHEDULE")],
        )
        self.assertEqual(result["continuous_count"], 0)
        self.assertEqual(result["motion_count"], 1)

    def test_bulk_audit_does_not_count_motion_idle_time_as_a_gap(self):
        motion_schedule = [
            {**action, "mode": "MOTION"}
            for action in DEFAULT_24X7_SCHEDULE
        ]

        async def old_motion_clip(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            return [(window_start, window_end - timedelta(hours=1))], None

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 27,
                        "name": "Motion Camera 27",
                        "ip": "192.168.19.19",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({27: motion_schedule}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=old_motion_clip),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=lambda _ip, _user, _pwd, _track, segments, *_: (segments, 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.19.10"))

        motion_camera = result["continuous_list"][0]
        self.assertEqual(motion_camera["recording_state"], "MOTION_SCHEDULE")
        self.assertEqual(motion_camera["gaps_count"], 0)
        self.assertIsNone(motion_camera["current_outage"])
        self.assertEqual(result["gaps_list"], [])
        self.assertEqual(result["stopped_list"], [])

    def test_bulk_audit_classifies_offline_camera_with_old_gaps_as_stopped_only(self):
        async def segments_with_gap(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            return [
                (window_start, window_end - timedelta(minutes=20)),
                (window_end - timedelta(minutes=14), window_end),
            ], None

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 22,
                        "name": "Security up stair",
                        "ip": "192.168.10.222",
                        "status": "OFFLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({22: DEFAULT_24X7_SCHEDULE}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=segments_with_gap),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=lambda _ip, _user, _pwd, _track, segments, *_: (segments, 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.10.201"))

        self.assertEqual(result["gaps_list"], [])
        self.assertEqual(
            [camera["channel_id"] for camera in result["stopped_list"]],
            [22],
        )

    def test_bulk_audit_serializes_track_search_and_verification(self):
        active_requests = 0
        max_active_requests = 0

        async def hold_request():
            nonlocal active_requests, max_active_requests
            active_requests += 1
            max_active_requests = max(max_active_requests, active_requests)
            await asyncio.sleep(0.01)
            active_requests -= 1

        async def segments_for_track(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            await hold_request()
            return [(window_start, window_end)], None

        async def verify_track(
            _ip, _username, _password, _track_id, segments, *_args
        ):
            await hold_request()
            return segments, 0, None

        channels = [{
            "channel_id": channel_id,
            "name": f"Camera {channel_id}",
            "ip": f"192.168.19.{channel_id}",
            "status": "ONLINE",
        } for channel_id in range(1, 5)]

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={"channels": channels}),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=(
                    {channel_id: DEFAULT_24X7_SCHEDULE for channel_id in range(1, 5)},
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=segments_for_track),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=verify_track),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.19.10"))

        self.assertNotIn("error", result)
        self.assertEqual(result["scanned_count"], 4)
        self.assertEqual(max_active_requests, 1)

    def test_bulk_audit_does_not_count_gaps_without_a_channel_schedule(self):
        async def segments_with_six_minute_gap(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            return [
                (window_start, window_end - timedelta(minutes=20)),
                (window_end - timedelta(minutes=14), window_end),
            ], None

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 22,
                        "name": "Security up stair",
                        "ip": "192.168.10.232",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=segments_with_six_minute_gap),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=lambda _ip, _user, _pwd, _track, segments, *_: (segments, 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.10.201"))

        self.assertEqual(result["gaps_list"], [])
        self.assertEqual(result["stopped_list"], [])
        self.assertEqual(
            [camera["channel_id"] for camera in result["time_issue_list"]],
            [22],
        )
        self.assertEqual(
            result["time_issue_list"][0]["recording_schedule_mode"],
            "UNKNOWN",
        )
        self.assertIn("schedule", result["time_issue_list"][0]["time_warning"])

    def test_channel_details_do_not_report_gaps_without_a_channel_schedule(self):
        async def segments_with_six_minute_gap(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            return [
                (window_start, window_end - timedelta(minutes=20)),
                (window_end - timedelta(minutes=14), window_end),
            ], None

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 22,
                        "name": "Security up stair",
                        "ip": "192.168.10.232",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=segments_with_six_minute_gap),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=lambda _ip, _user, _pwd, _track, segments, *_: (segments, 0, None)),
            ),
        ):
            result = asyncio.run(check_channel_playback("192.168.10.201", 22))

        self.assertEqual(result["recording_status"], "TIME_UNCERTAIN")
        self.assertEqual(result["recording_schedule_mode"], "UNKNOWN")
        self.assertEqual(result["gaps"], [])
        self.assertIn("schedule", result["time_warning"])

    def test_bulk_audit_puts_camera_with_six_minute_gap_in_gap_list(self):
        async def segments_with_six_minute_gap(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            return [
                (window_start, window_end - timedelta(minutes=20)),
                (window_end - timedelta(minutes=14), window_end),
            ], None

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 16,
                        "name": "Camera 16",
                        "ip": "192.168.19.16",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({16: DEFAULT_24X7_SCHEDULE}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=segments_with_six_minute_gap),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=lambda _ip, _user, _pwd, _track, segments, *_: (segments, 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.19.10"))

        self.assertEqual(
            [camera["channel_id"] for camera in result["gaps_list"]],
            [16],
        )
        self.assertEqual(result["gaps_list"][0]["gaps"][0]["duration_sec"], 360)

    def test_bulk_audit_lists_stopped_camera_only_under_stopped(self):
        async def segments_with_stale_tail(
            _ip, _username, _password, _track_id, window_start, window_end,
            _device_timezone
        ):
            return [
                (window_start, window_end - timedelta(minutes=120)),
                (window_end - timedelta(minutes=110), window_end - timedelta(minutes=100)),
            ], None

        with (
            patch(
                "services.status_checker.scan_ip_channels",
                new=AsyncMock(return_value={
                    "channels": [{
                        "channel_id": 22,
                        "name": "Security up stair",
                        "ip": "192.168.10.232",
                        "status": "ONLINE",
                    }]
                }),
            ),
            patch(
                "services.status_checker.fetch_nvr_clock",
                new=AsyncMock(return_value=(
                    timezone.utc,
                    datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                    None,
                )),
            ),
            patch(
                "services.status_checker.fetch_track_recording_schedules",
                new=AsyncMock(return_value=({22: DEFAULT_24X7_SCHEDULE}, None)),
            ),
            patch(
                "services.status_checker.fetch_track_segments",
                new=AsyncMock(side_effect=segments_with_stale_tail),
            ),
            patch(
                "services.status_checker.recheck_long_gaps",
                new=AsyncMock(side_effect=lambda _ip, _user, _pwd, _track, segments, *_: (segments, 0, None)),
            ),
        ):
            result = asyncio.run(bulk_scan_unit_gaps("192.168.10.201"))

        self.assertEqual(
            [camera["channel_id"] for camera in result["stopped_list"]],
            [22],
        )
        self.assertEqual(result["gaps_list"], [])


if __name__ == "__main__":
    unittest.main()
