import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from services.history_store import (
    get_latest_recording_status,
    get_recording_history,
    record_monitor_snapshot,
)


class RecordingHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "history.sqlite3"
        self.now = datetime(2026, 11, 19, 13, 0)

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_snapshot(self, *, stopped=False, gaps=None):
        camera = {
            "channel_id": 16,
            "channel": "CH-16",
            "name": "Office Entrance",
            "ip": "192.168.19.46",
            "recording_state": "STOPPED" if stopped else "ACTIVE",
            "reason": "Recording stopped",
            "gaps": gaps or [],
        }
        return {
            "unit_ip": "192.168.19.10",
            "unit_name": "Unit-h",
            "audited_at": "19-Nov-2026 01:00:00 PM",
            "gaps_list": [camera] if gaps else [],
            "continuous_list": [camera] if not stopped and not gaps else [],
            "stopped_list": [camera] if stopped else [],
            "time_issue_list": [],
        }

    def test_baseline_active_camera_does_not_create_stop_notification(self):
        events = record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )

        self.assertEqual(events, [])
        self.assertEqual(get_recording_history(db_path=self.db_path), [])

    def test_baseline_stopped_camera_notifies_it_team(self):
        events = record_monitor_snapshot(
            self.make_snapshot(stopped=True), db_path=self.db_path, now=self.now
        )

        self.assertEqual([event["event_type"] for event in events], ["RECORDING_STOPPED"])
        self.assertTrue(events[0]["should_notify"])

    def test_baseline_discovers_and_notifies_gaps_from_the_48_hour_audit(self):
        gap = {
            "date_key": "2026-11-19",
            "end_date_key": "2026-11-19",
            "start_time": "08:41:27 AM",
            "end_time": "08:47:40 AM",
            "duration_str": "6 mins",
            "ongoing": False,
        }

        events = record_monitor_snapshot(
            self.make_snapshot(gaps=[gap]), db_path=self.db_path, now=self.now
        )

        self.assertEqual(
            [event["event_type"] for event in events],
            ["RECORDING_STOPPED", "RECORDING_RESUMED"],
        )
        self.assertTrue(all(event["should_notify"] for event in events))

    def test_new_stop_and_recovery_are_persisted_once(self):
        record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )
        gap = {
            "date_key": "2026-11-19",
            "end_date_key": "2026-11-19",
            "start_time": "08:41:27 AM",
            "end_time": "08:47:40 AM",
            "duration_str": "6 mins",
            "ongoing": True,
        }
        stopped_snapshot = self.make_snapshot(stopped=True, gaps=[gap])
        stop_events = record_monitor_snapshot(
            stopped_snapshot, db_path=self.db_path, now=self.now
        )
        repeated_events = record_monitor_snapshot(
            stopped_snapshot, db_path=self.db_path, now=self.now
        )

        self.assertEqual([event["event_type"] for event in stop_events], ["RECORDING_STOPPED"])
        self.assertTrue(stop_events[0]["should_notify"])
        self.assertEqual(repeated_events, [])

        closed_gap = {**gap, "ongoing": False}
        resumed_events = record_monitor_snapshot(
            self.make_snapshot(stopped=False, gaps=[closed_gap]),
            db_path=self.db_path,
            now=self.now,
        )

        self.assertEqual(
            [event["event_type"] for event in resumed_events],
            ["RECORDING_RESUMED"],
        )
        self.assertEqual(resumed_events[0]["event_time"], "2026-11-19 08:47:40 AM")
        self.assertTrue(resumed_events[0]["should_notify"])
        self.assertEqual(
            [
                event["event_type"]
                for event in get_recording_history(db_path=self.db_path)
            ],
            ["RECORDING_RESUMED", "RECORDING_STOPPED"],
        )

    def test_stop_without_playback_gap_does_not_repeat_or_lose_recovery_link(self):
        record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )
        stopped_snapshot = self.make_snapshot(stopped=True)

        stopped_events = record_monitor_snapshot(
            stopped_snapshot, db_path=self.db_path, now=self.now
        )
        repeated_events = record_monitor_snapshot(
            stopped_snapshot, db_path=self.db_path, now=self.now
        )
        resumed_events = record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )

        self.assertEqual(
            [event["event_type"] for event in stopped_events],
            ["RECORDING_STOPPED"],
        )
        self.assertEqual(repeated_events, [])
        self.assertEqual(
            [event["event_type"] for event in resumed_events],
            ["RECORDING_RESUMED"],
        )
        self.assertEqual(
            len(get_recording_history(db_path=self.db_path)),
            2,
        )

    def test_latest_status_includes_recovered_cameras_but_hides_stopped_cameras(self):
        record_monitor_snapshot(
            self.make_snapshot(stopped=True), db_path=self.db_path, now=self.now
        )
        record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )

        other_camera_snapshot = self.make_snapshot(stopped=True)
        other_camera = other_camera_snapshot["stopped_list"][0]
        other_camera.update({
            "channel_id": 55,
            "channel": "CH-55",
            "name": "Main Road Parking",
        })
        record_monitor_snapshot(
            other_camera_snapshot, db_path=self.db_path, now=self.now
        )

        latest = get_latest_recording_status(db_path=self.db_path)

        self.assertEqual(
            [(event["channel_id"], event["event_type"]) for event in latest],
            [(16, "RECORDING_RESUMED")],
        )
        self.assertTrue(latest[0]["previous_stop_time"])

    def test_latest_status_hides_legacy_events_without_current_camera_state(self):
        record_monitor_snapshot(
            self.make_snapshot(stopped=True), db_path=self.db_path, now=self.now
        )
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                "DELETE FROM camera_recording_state "
                "WHERE unit_ip = ? AND channel_id = ?",
                ("192.168.19.10", 16),
            )
            connection.commit()
        finally:
            connection.close()

        self.assertEqual(
            get_latest_recording_status(db_path=self.db_path),
            [],
        )

    def test_latest_status_labels_motion_camera_without_showing_stop_event(self):
        record_monitor_snapshot(
            self.make_snapshot(stopped=True), db_path=self.db_path, now=self.now
        )
        camera = self.make_snapshot(stopped=True)["stopped_list"][0]
        camera.update({
            "online_status": "ONLINE",
            "recording_schedule_mode": "MOTION",
        })
        record_monitor_snapshot(
            {
                "unit_ip": "192.168.19.10",
                "unit_name": "Unit-h",
                "stopped_list": [camera],
                "gaps_list": [],
                "continuous_list": [],
                "time_issue_list": [],
            },
            db_path=self.db_path,
            now=self.now,
        )

        latest = get_latest_recording_status(db_path=self.db_path)
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["event_type"], "MOTION")
        self.assertEqual(latest[0]["recording_schedule_mode"], "MOTION")
        self.assertEqual(latest[0]["camera_name"], "Office Entrance")
        self.assertIsNone(latest[0]["event_time"])

    def test_existing_state_schema_migrates_motion_metadata(self):
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                """
                CREATE TABLE camera_recording_state (
                    unit_ip TEXT NOT NULL,
                    channel_id INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    incident_key TEXT,
                    PRIMARY KEY (unit_ip, channel_id)
                )
                """
            )
            connection.commit()
        finally:
            connection.close()

        camera = self.make_snapshot()["continuous_list"][0]
        camera["recording_schedule_mode"] = "MOTION"
        snapshot = self.make_snapshot()
        snapshot["continuous_list"] = [camera]
        record_monitor_snapshot(snapshot, db_path=self.db_path, now=self.now)

        latest = get_latest_recording_status(db_path=self.db_path)
        self.assertEqual([(event["event_type"], event["camera_name"]) for event in latest], [
            ("MOTION", "Office Entrance"),
        ])

    def test_offline_camera_is_logged_as_stopped_not_as_gap_and_resume(self):
        camera = {
            "channel_id": 22,
            "channel": "CH-22",
            "name": "Security up stair",
            "ip": "N/A",
            "online_status": "OFFLINE",
            "recording_state": "STOPPED",
            "reason": "Camera is OFFLINE (No signal)",
            "gaps": [{
                "date_key": "2026-11-19",
                "end_date_key": "2026-11-19",
                "start_time": "08:40:00 AM",
                "end_time": "08:46:00 AM",
                "duration_str": "6 mins",
                "ongoing": False,
            }],
        }
        snapshot = {
            "unit_ip": "192.168.10.201",
            "unit_name": "Unit-A-1",
            "stopped_list": [camera],
            "gaps_list": [camera],
            "continuous_list": [],
            "time_issue_list": [],
        }

        events = record_monitor_snapshot(
            snapshot, db_path=self.db_path, now=self.now
        )

        self.assertEqual([event["event_type"] for event in events], ["RECORDING_STOPPED"])
        self.assertEqual(events[0]["channel"], "CH-22")
        self.assertEqual(events[0]["details"], "Camera is OFFLINE (No signal)")
        self.assertTrue(events[0]["should_notify"])

    def test_motion_only_camera_is_not_logged_as_stopped_or_gap(self):
        gap = {
            "date_key": "2026-11-19",
            "end_date_key": "2026-11-19",
            "start_time": "08:40:00 AM",
            "end_time": "08:46:00 AM",
            "duration_str": "6 mins",
            "ongoing": False,
        }
        camera = {
            "channel_id": 16,
            "channel": "CH-16",
            "name": "Fluting Stair",
            "ip": "N/A",
            "online_status": "ONLINE",
            "recording_state": "STOPPED",
            "recording_schedule_mode": "MOTION",
            "reason": "No motion recording during this period",
            "gaps": [gap],
        }
        snapshot = {
            "unit_ip": "192.168.19.10",
            "unit_name": "Unit-h",
            "stopped_list": [camera],
            "gaps_list": [camera],
            "continuous_list": [],
            "time_issue_list": [],
        }

        record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )
        events = record_monitor_snapshot(
            snapshot, db_path=self.db_path, now=self.now
        )

        self.assertEqual(events, [])
        self.assertEqual(get_recording_history(db_path=self.db_path), [])

    def test_offline_motion_camera_still_creates_a_stop_alert(self):
        camera = {
            "channel_id": 25,
            "channel": "CH-25",
            "name": "Fluting Stair",
            "ip": "N/A",
            "online_status": "OFFLINE",
            "recording_state": "STOPPED",
            "recording_schedule_mode": "MOTION",
            "reason": "Camera is OFFLINE (No signal)",
            "gaps": [],
        }
        snapshot = {
            "unit_ip": "192.168.10.200",
            "unit_name": "Unit-A-2",
            "stopped_list": [camera],
            "gaps_list": [],
            "continuous_list": [],
            "time_issue_list": [],
        }

        events = record_monitor_snapshot(
            snapshot, db_path=self.db_path, now=self.now
        )

        self.assertEqual([event["event_type"] for event in events], ["RECORDING_STOPPED"])
        self.assertTrue(events[0]["should_notify"])

    def test_closed_gaps_found_after_baseline_are_logged_without_duplicates(self):
        record_monitor_snapshot(
            self.make_snapshot(), db_path=self.db_path, now=self.now
        )
        gap = {
            "date_key": "2026-11-19",
            "end_date_key": "2026-11-19",
            "start_time": "08:41:27 AM",
            "end_time": "08:47:40 AM",
            "duration_str": "6 mins",
            "ongoing": False,
        }
        snapshot = self.make_snapshot(stopped=False, gaps=[gap])

        events = record_monitor_snapshot(snapshot, db_path=self.db_path, now=self.now)
        repeated_events = record_monitor_snapshot(
            snapshot, db_path=self.db_path, now=self.now
        )

        self.assertEqual(
            [event["event_type"] for event in events],
            ["RECORDING_STOPPED", "RECORDING_RESUMED"],
        )
        self.assertTrue(all(event["should_notify"] for event in events))
        self.assertEqual(repeated_events, [])


if __name__ == "__main__":
    unittest.main()
