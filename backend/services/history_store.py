import sqlite3
from datetime import datetime
from pathlib import Path


DEFAULT_HISTORY_DB = (
    Path(__file__).resolve().parents[1] / "data" / "recording_history.sqlite3"
)


def _connect(db_path=None):
    path = Path(db_path) if db_path else DEFAULT_HISTORY_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS camera_recording_state (
            unit_ip TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            state TEXT NOT NULL,
            incident_key TEXT,
            unit_name TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT '',
            camera_name TEXT NOT NULL DEFAULT '',
            camera_ip TEXT NOT NULL DEFAULT 'N/A',
            recording_schedule_mode TEXT NOT NULL DEFAULT 'UNKNOWN',
            PRIMARY KEY (unit_ip, channel_id)
        );
        CREATE TABLE IF NOT EXISTS recording_incidents (
            unit_ip TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            incident_key TEXT NOT NULL,
            closed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (unit_ip, channel_id, incident_key)
        );
        CREATE TABLE IF NOT EXISTS recording_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unit_ip TEXT NOT NULL,
            unit_name TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            channel TEXT NOT NULL,
            camera_name TEXT NOT NULL,
            camera_ip TEXT NOT NULL,
            event_type TEXT NOT NULL,
            incident_key TEXT NOT NULL,
            event_time TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            details TEXT NOT NULL,
            should_notify INTEGER NOT NULL DEFAULT 0,
            UNIQUE (unit_ip, channel_id, event_type, incident_key)
        );
        CREATE INDEX IF NOT EXISTS recording_history_unit_time
            ON recording_history (unit_ip, id DESC);
        CREATE INDEX IF NOT EXISTS recording_history_camera_latest
            ON recording_history (unit_ip, channel_id, id DESC);
        """
    )
    existing_columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(camera_recording_state)")
    }
    new_columns = {
        "unit_name": "TEXT NOT NULL DEFAULT ''",
        "channel": "TEXT NOT NULL DEFAULT ''",
        "camera_name": "TEXT NOT NULL DEFAULT ''",
        "camera_ip": "TEXT NOT NULL DEFAULT 'N/A'",
        "recording_schedule_mode": "TEXT NOT NULL DEFAULT 'UNKNOWN'",
    }
    for column, definition in new_columns.items():
        if column not in existing_columns:
            connection.execute(
                f"ALTER TABLE camera_recording_state ADD COLUMN {column} {definition}"
            )
    return connection


def _now_local(now=None):
    current = now or datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()
    return current


def _gap_key(gap):
    date_key = gap.get("date_key") or gap.get("date")
    start_time = gap.get("start_time")
    if not date_key or not start_time:
        return None
    return f"{date_key}|{start_time}"


def _gap_time(gap, end=False):
    date_key = (
        gap.get("end_date_key") if end else gap.get("date_key")
    ) or gap.get("date")
    time_value = gap.get("end_time") if end else gap.get("start_time")
    if date_key and time_value:
        return f"{date_key} {time_value}"
    return gap.get("end" if end else "start") or "Time unavailable"


def _camera_items(snapshot):
    cameras = {}
    priorities = {
        "time_issue_list": 0,
        "stopped_list": 1,
        "gaps_list": 2,
        "continuous_list": 3,
    }

    for list_name, priority in priorities.items():
        for item in snapshot.get(list_name, []):
            channel_id = item.get("channel_id")
            if channel_id is None:
                continue
            current = cameras.get(channel_id)
            if current and current["priority"] > priority:
                continue

            recording_state = item.get("recording_state")
            if list_name == "time_issue_list" or recording_state == "TIME_UNCERTAIN":
                state = "UNKNOWN"
            elif item.get("online_status") == "OFFLINE":
                state = "STOPPED"
            elif (
                recording_state in {"MOTION_SCHEDULE", "SCHEDULED_OFF"}
                or item.get("recording_schedule_mode") == "MOTION"
            ):
                state = "IGNORED"
            elif list_name == "stopped_list" or recording_state == "STOPPED":
                state = "STOPPED"
            else:
                state = "ACTIVE"

            cameras[channel_id] = {
                "item": item,
                "priority": priority,
                "state": state,
            }
    return cameras


def _insert_event(
    connection,
    snapshot,
    item,
    event_type,
    incident_key,
    event_time,
    detected_at,
    details,
    should_notify,
):
    cursor = connection.execute(
        """
        INSERT OR IGNORE INTO recording_history (
            unit_ip, unit_name, channel_id, channel, camera_name, camera_ip,
            event_type, incident_key, event_time, detected_at, details,
            should_notify
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot["unit_ip"],
            snapshot.get("unit_name") or "NVR Unit",
            item["channel_id"],
            item.get("channel") or f"CH-{item['channel_id']:02d}",
            item.get("name") or f"Camera {item['channel_id']}",
            item.get("ip") or "N/A",
            event_type,
            incident_key,
            event_time,
            detected_at,
            details,
            int(should_notify),
        ),
    )
    if cursor.rowcount != 1:
        return None
    return {
        "id": cursor.lastrowid,
        "unit_ip": snapshot["unit_ip"],
        "unit_name": snapshot.get("unit_name") or "NVR Unit",
        "channel_id": item["channel_id"],
        "channel": item.get("channel") or f"CH-{item['channel_id']:02d}",
        "camera_name": item.get("name") or f"Camera {item['channel_id']}",
        "camera_ip": item.get("ip") or "N/A",
        "event_type": event_type,
        "event_time": event_time,
        "detected_at": detected_at,
        "details": details,
        "should_notify": bool(should_notify),
    }


def _upsert_camera_state(connection, snapshot, item, state, incident_key):
    recording_state = item.get("recording_state")
    schedule_mode = item.get("recording_schedule_mode")
    if not schedule_mode and recording_state == "MOTION_SCHEDULE":
        schedule_mode = "MOTION"
    elif not schedule_mode and recording_state == "SCHEDULED_OFF":
        schedule_mode = "SCHEDULED_OFF"

    connection.execute(
        """
        INSERT INTO camera_recording_state (
            unit_ip, channel_id, state, incident_key, unit_name, channel,
            camera_name, camera_ip, recording_schedule_mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(unit_ip, channel_id) DO UPDATE SET
            state = excluded.state,
            incident_key = excluded.incident_key,
            unit_name = excluded.unit_name,
            channel = excluded.channel,
            camera_name = excluded.camera_name,
            camera_ip = excluded.camera_ip,
            recording_schedule_mode = excluded.recording_schedule_mode
        """,
        (
            snapshot["unit_ip"],
            item["channel_id"],
            state,
            incident_key,
            snapshot.get("unit_name") or "NVR Unit",
            item.get("channel") or f"CH-{item['channel_id']:02d}",
            item.get("name") or f"Camera {item['channel_id']}",
            item.get("ip") or "N/A",
            schedule_mode or "UNKNOWN",
        ),
    )


def record_monitor_snapshot(snapshot, db_path=None, now=None):
    unit_ip = snapshot.get("unit_ip")
    if not unit_ip:
        raise ValueError("A unit IP is required to record monitoring history.")

    current_time = _now_local(now)
    detected_at = current_time.strftime("%d-%b-%Y %I:%M:%S %p")
    cameras = _camera_items(snapshot)
    events = []

    connection = _connect(db_path)
    try:
        connection.execute("BEGIN")

        prior_states = {
            row["channel_id"]: row
            for row in connection.execute(
                "SELECT channel_id, state, incident_key "
                "FROM camera_recording_state WHERE unit_ip = ?",
                (unit_ip,),
            )
        }

        for channel_id, camera in cameras.items():
            item = camera["item"]
            state = camera["state"]
            if state == "UNKNOWN":
                continue

            prior = prior_states.get(channel_id)
            if state == "IGNORED":
                _upsert_camera_state(connection, snapshot, item, state, None)
                continue

            is_baseline = prior is None
            current_outage = item.get("current_outage") or {}
            ongoing_gap = next(
                (gap for gap in item.get("gaps", []) if gap.get("ongoing")),
                None,
            )
            incident_key = _gap_key(current_outage) or _gap_key(ongoing_gap or {}) or (
                f"state|{current_time.isoformat(timespec='seconds')}"
            )
            stopped_event_time = (
                _gap_time(current_outage) if current_outage else
                _gap_time(ongoing_gap) if ongoing_gap else
                detected_at
            )

            if is_baseline and state == "STOPPED":
                events.append(_insert_event(
                    connection,
                    snapshot,
                    item,
                    "RECORDING_STOPPED",
                    incident_key,
                    stopped_event_time,
                    detected_at,
                    item.get("reason") or "Recording was stopped when monitoring began.",
                    True,
                ))
            elif (
                prior is not None
                and prior["state"] in {"ACTIVE", "IGNORED"}
                and state == "STOPPED"
            ):
                events.append(_insert_event(
                    connection,
                    snapshot,
                    item,
                    "RECORDING_STOPPED",
                    incident_key,
                    stopped_event_time,
                    detected_at,
                    item.get("reason") or "No recent recording was found.",
                    True,
                ))
            elif prior is not None and prior["state"] == "STOPPED" and state == "ACTIVE":
                resumed_key = prior["incident_key"] or incident_key
                closed_gap = next(
                    (
                        gap for gap in item.get("gaps", [])
                        if _gap_key(gap) == resumed_key and not gap.get("ongoing")
                    ),
                    None,
                )
                events.append(_insert_event(
                    connection,
                    snapshot,
                    item,
                    "RECORDING_RESUMED",
                    resumed_key,
                    _gap_time(closed_gap, end=True) if closed_gap else detected_at,
                    detected_at,
                    (
                        f"Recording resumed after a "
                        f"{closed_gap.get('duration_str') or 'recording'} gap."
                        if closed_gap else
                        "New recording footage is available again."
                    ),
                    True,
                ))

            stored_incident_key = None
            if state == "STOPPED":
                stored_incident_key = (
                    prior["incident_key"]
                    if prior is not None and prior["state"] == "STOPPED"
                    else incident_key
                )
            _upsert_camera_state(
                connection, snapshot, item, state, stored_incident_key
            )

        for camera in cameras.values():
            item = camera["item"]
            channel_id = item["channel_id"]
            if (
                camera["state"] in {"UNKNOWN", "IGNORED"}
                or item.get("online_status") == "OFFLINE"
            ):
                continue
            for gap in item.get("gaps", []):
                key = _gap_key(gap)
                if not key:
                    continue
                existing = connection.execute(
                    "SELECT closed FROM recording_incidents "
                    "WHERE unit_ip = ? AND channel_id = ? AND incident_key = ?",
                    (unit_ip, channel_id, key),
                ).fetchone()
                ongoing = bool(gap.get("ongoing"))
                if existing is None:
                    connection.execute(
                        """
                        INSERT INTO recording_incidents
                            (unit_ip, channel_id, incident_key, closed)
                        VALUES (?, ?, ?, ?)
                        """,
                        (unit_ip, channel_id, key, int(not ongoing)),
                    )
                    duration = gap.get("duration_str") or "duration unavailable"
                    end_detail = (
                        f" to {_gap_time(gap, end=True)} ({duration})"
                        if not ongoing else " and is still ongoing"
                    )
                    events.append(_insert_event(
                        connection,
                        snapshot,
                        item,
                        "RECORDING_STOPPED",
                        key,
                        _gap_time(gap),
                        detected_at,
                        f"No recording from {_gap_time(gap)}{end_detail}.",
                        True,
                    ))
                    if not ongoing:
                        events.append(_insert_event(
                            connection,
                            snapshot,
                            item,
                            "RECORDING_RESUMED",
                            key,
                            _gap_time(gap, end=True),
                            detected_at,
                            f"Recording resumed after a {duration} gap.",
                            True,
                        ))
                elif not ongoing and not existing["closed"]:
                    connection.execute(
                        "UPDATE recording_incidents SET closed = 1 "
                        "WHERE unit_ip = ? AND channel_id = ? AND incident_key = ?",
                        (unit_ip, channel_id, key),
                    )
                    duration = gap.get("duration_str") or "duration unavailable"
                    events.append(_insert_event(
                        connection,
                        snapshot,
                        item,
                        "RECORDING_RESUMED",
                        key,
                        _gap_time(gap, end=True),
                        detected_at,
                        f"Recording resumed after a {duration} gap.",
                        True,
                    ))

        connection.commit()
        return [event for event in events if event is not None]
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def get_recording_history(unit_ip=None, limit=200, db_path=None):
    safe_limit = max(1, min(int(limit), 500))
    connection = _connect(db_path)
    try:
        if unit_ip:
            rows = connection.execute(
                "SELECT id, unit_ip, unit_name, channel_id, channel, camera_name, "
                "camera_ip, event_type, event_time, detected_at, details, "
                "should_notify FROM recording_history "
                "WHERE unit_ip = ? ORDER BY id DESC LIMIT ?",
                (unit_ip, safe_limit),
            )
        else:
            rows = connection.execute(
                "SELECT id, unit_ip, unit_name, channel_id, channel, camera_name, "
                "camera_ip, event_type, event_time, detected_at, details, "
                "should_notify FROM recording_history "
                "ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            )
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_latest_recording_status(unit_ip=None, db_path=None):
    connection = _connect(db_path)
    try:
        unit_filter = "s.unit_ip = ? AND " if unit_ip else ""
        parameters = (unit_ip,) if unit_ip else ()
        rows = connection.execute(
            f"""
            SELECT COALESCE(h.id, 0) AS id, s.unit_ip, s.unit_name,
                   s.channel_id, s.channel, s.camera_name, s.camera_ip,
                   CASE
                       WHEN s.state = 'IGNORED'
                        AND s.recording_schedule_mode = 'MOTION'
                       THEN 'MOTION'
                       ELSE h.event_type
                   END AS event_type,
                   CASE WHEN s.state = 'IGNORED' THEN NULL ELSE h.event_time END
                       AS event_time,
                   h.detected_at, h.details, h.should_notify,
                   s.state AS current_state, s.recording_schedule_mode,
                   CASE WHEN s.state = 'IGNORED' THEN NULL ELSE stopped.event_time END
                       AS previous_stop_time
            FROM camera_recording_state AS s
            LEFT JOIN recording_history AS h
                ON h.id = (
                    SELECT MAX(latest.id)
                    FROM recording_history AS latest
                    WHERE latest.unit_ip = s.unit_ip
                      AND latest.channel_id = s.channel_id
                )
            LEFT JOIN recording_history AS stopped
                ON stopped.id = (
                    SELECT MAX(stop.id)
                    FROM recording_history AS stop
                    WHERE stop.unit_ip = h.unit_ip
                      AND stop.channel_id = h.channel_id
                      AND stop.incident_key = h.incident_key
                      AND stop.event_type = 'RECORDING_STOPPED'
                )
            WHERE {unit_filter}(
                (s.state = 'ACTIVE' AND h.event_type = 'RECORDING_RESUMED')
                OR (
                    s.state = 'IGNORED'
                    AND s.recording_schedule_mode = 'MOTION'
                )
            )
            ORDER BY CASE WHEN s.state = 'IGNORED' THEN 1 ELSE 0 END,
                     h.id DESC
            """,
            parameters,
        )
        return [dict(row) for row in rows]
    finally:
        connection.close()
