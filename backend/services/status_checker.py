# backend/services/status_checker.py
import asyncio
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
import urllib.error
import time
import uuid
from datetime import datetime, timezone, timedelta
from config import UNITS_CONFIG, SAFETY_SETTINGS

PLAYBACK_PAGE_SIZE = 40
MAX_PLAYBACK_SEARCH_PAGES = 100
MAX_CONCURRENT_PLAYBACK_TRACKS = 1
RECORDING_STALE_AFTER_SECONDS = 15 * 60
LONG_GAP_RECHECK_SECONDS = 30 * 60
GAP_DETECTION_THRESHOLD_SECONDS = 300


def _playback_audit_error(message):
    error = {"error": True, "message": message}
    if "HTTP 401" in message or "401 Unauthorized" in message:
        error["_http_status"] = 502
    return error


DEFAULT_24X7_SCHEDULE = [
    {
        "start_day": day,
        "start_time": "00:00:00",
        "end_day": day,
        "end_time": "23:59:59",
        "mode": "CMR"
    }
    for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
]


def resolve_nvr_unit(query: str):
    """
    Smart IP & Alias Resolver.
    Supports:
      - Short IP: '19.10', '10.200', '10.201'
      - Full IP: '192.168.19.10', '192.168.10.200', '192.168.10.201'
      - Unit Name: 'Unit-h', 'Unit-A-1', 'Unit-A-2'
    """
    if not query:
        return None, None
        
    clean = query.strip().lower()
    clean = clean.replace("http://", "").replace("https://", "")
    clean = clean.split("/")[0].split(":")[0].strip()

    # 1. Exact match in UNITS_CONFIG
    if clean in UNITS_CONFIG:
        return clean, UNITS_CONFIG[clean]

    # 2. Check aliases and partial IP matches
    for full_ip, conf in UNITS_CONFIG.items():
        aliases = [a.lower() for a in conf.get("aliases", [])]
        if clean in aliases:
            return full_ip, conf
        if clean == conf.get("short_ip"):
            return full_ip, conf
        if full_ip.endswith(f".{clean}") or full_ip == clean:
            return full_ip, conf
        if clean in conf.get("name", "").lower():
            return full_ip, conf

    return None, None

async def fetch_isapi_digest(ip, endpoint, username, password, data=None, method="GET"):
    """
    Safely executes an ISAPI HTTP Digest request (GET or POST).
    Never loops or retries bad auth to avoid NVR lockout.
    """
    url = f"http://{ip}{endpoint}"

    def _request():
        try:
            passman = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            passman.add_password(None, url, username, password)
            digest_handler = urllib.request.HTTPDigestAuthHandler(passman)
            basic_handler = urllib.request.HTTPBasicAuthHandler(passman)
            opener = urllib.request.build_opener(digest_handler, basic_handler)
            
            headers = {
                'User-Agent': 'CameraInspector/2.0 (Zero-Lockout Safe)'
            }
            if data is not None:
                headers['Content-Type'] = 'application/xml'
                post_data = data.encode('utf-8') if isinstance(data, str) else data
                req = urllib.request.Request(url, data=post_data, headers=headers, method=method)
            else:
                req = urllib.request.Request(url, headers=headers, method=method)
                
            with opener.open(req, timeout=SAFETY_SETTINGS["timeout_sec"]) as response:
                return response.read().decode('utf-8', errors='ignore')
        except urllib.error.HTTPError as e:
            print(f"[AUTH/HTTP CODE] IP: {ip} | Code: {e.code} on {endpoint}")
            return f"HTTP_{e.code}"
        except Exception as e:
            print(f"[NETWORK ERROR] IP: {ip} | {type(e).__name__}: {e}")
            return None

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _request)

async def scan_ip_channels(query_ip):
    """
    Inspects all channels of the target NVR unit.
    Uses read-only bulk ISAPI requests; it never retries failed authentication.
    """
    matched_ip, unit_info = resolve_nvr_unit(query_ip)

    if not matched_ip:
        supported = [f"{conf['short_ip']} ({conf['name']})" for conf in UNITS_CONFIG.values()]
        return {
            "error": True,
            "message": f"IP or Unit '{query_ip}' is not recognized. Please use one of: {', '.join(supported)}"
        }

    username = unit_info["username"]
    password = unit_info["password"]

    # 1. Single Bulk Channels Status Query
    status_xml = await fetch_isapi_digest(
        matched_ip, 
        "/ISAPI/ContentMgmt/InputProxy/channels/status", 
        username, 
        password
    )

    if status_xml == "HTTP_401":
        return _playback_audit_error(
            f"Authentication failed (401 Unauthorized) for {matched_ip} "
            f"({unit_info['name']}). Check the unit's credentials in backend/.env "
            "and its account permissions. Stopped immediately to protect the NVR from lockout."
        )
    
    if not status_xml or str(status_xml).startswith("HTTP_"):
        return {
            "error": True,
            "message": f"Could not retrieve camera status from {matched_ip} ({unit_info['name']}). Device response: {status_xml or 'Connection Timeout'}"
        }

    # 2. Single Bulk Query for Channel Names
    name_map = {}
    audio_map = {}
    names_xml = await fetch_isapi_digest(
        matched_ip, 
        "/ISAPI/ContentMgmt/InputProxy/channels", 
        username, 
        password
    )
    if names_xml and not str(names_xml).startswith("HTTP_"):
        try:
            root_names = ET.fromstring(names_xml)
            for elem in root_names.iter():
                if _xml_local_name(elem) != "InputProxyChannel":
                    continue
                cid_text = _xml_find_text(elem, "id")
                c_name = _xml_find_text(elem, "name")
                if cid_text:
                    channel_id = int(cid_text)
                    if c_name:
                        name_map[channel_id] = c_name.strip()
                    audio_map[channel_id] = _channel_audio_enabled(elem)
        except Exception:
            pass

    stream_audio_map = None
    audio_status_warning = None
    stream_audio_xml = await fetch_isapi_digest(
        matched_ip,
        "/ISAPI/Streaming/channels",
        username,
        password
    )
    if stream_audio_xml and not str(stream_audio_xml).startswith("HTTP_"):
        try:
            stream_audio_map = parse_streaming_channel_audio(stream_audio_xml)
        except (ET.ParseError, ValueError) as exc:
            audio_status_warning = f"Could not read NVR audio stream settings: {exc}"
    else:
        audio_status_warning = (
            "The NVR did not provide audio stream settings. Audio status is unavailable; "
            "the playback audit itself can still run."
        )

    # 4. Parse Channel Status XML
    results = []
    alerts = []
    audio_overrides = unit_info.get("audio_presence_overrides", {})
    try:
        root = ET.fromstring(status_xml)
        status_elements = [
            elem for elem in root.iter()
            if _xml_local_name(elem) == "InputProxyChannelStatus"
        ]
        if not status_elements:
            return {
                "error": True,
                "message": f"No camera channel status entries were returned by {matched_ip} ({unit_info['name']})."
            }

        for elem in status_elements:
            cid_text = _xml_find_text(elem, "id")
            if not cid_text:
                continue
            cid = int(cid_text)
            
            online_text = _xml_find_text(elem, "online")
            is_online = str(online_text).strip().lower() == 'true'
            
            src = next(
                (node for node in elem.iter() if _xml_local_name(node) == "sourceInputPortDescriptor"),
                None
            )
            cam_ip = _xml_find_text(src, "ipAddress") if src is not None else ""
            proto = _xml_find_text(src, "proxyProtocol") if src is not None else ""
            detect = _xml_find_text(elem, "chanDetectResult") or ""
            
            cam_name = name_map.get(cid, f"Camera {cid}")
            audio_enabled = (
                stream_audio_map.get(cid)
                if stream_audio_map is not None
                else _channel_audio_enabled(elem)
            )
            if audio_enabled is None:
                audio_enabled = audio_map.get(cid)
            audio_status_source = "NVR_CONFIGURATION" if audio_enabled is not None else "UNVERIFIED"
            if cid in audio_overrides:
                audio_enabled = audio_overrides[cid]
                audio_status_source = "USER_CONFIRMED"
            
            # Meaningful human-readable diagnostics for IT team
            if is_online:
                diag = "Active Stream"
                rec_status = "ACTIVE"
            elif detect == "netUnreachable":
                diag = "Network Unreachable (Wire / Power Cut)"
                rec_status = "STOPPED"
            elif detect == "ipConflict":
                diag = "IP Conflict Detected"
                rec_status = "STOPPED"
            elif detect == "authFailed":
                diag = "Password / Auth Mismatch"
                rec_status = "STOPPED"
            elif detect:
                diag = f"Offline ({detect})"
                rec_status = "STOPPED"
            else:
                diag = "Offline / No Signal"
                rec_status = "STOPPED"

            # If recording has stopped due to offline status, add to live alerts
            now_str = datetime.now().strftime('%d-%b-%Y %I:%M %p')
            if not is_online:
                alerts.append({
                    "channel": f"CH-{cid:02d}",
                    "channel_id": cid,
                    "name": cam_name,
                    "ip": cam_ip or "N/A",
                    "unit": unit_info["name"],
                    "stopped_at": now_str,
                    "reason": diag
                })

            results.append({
                "channel_id": cid,
                "channel": f"CH-{cid:02d}",
                "name": cam_name,
                "ip": cam_ip or "N/A",
                "protocol": proto or "ONVIF/HIK",
                "status": "ONLINE" if is_online else "OFFLINE",
                "recording_state": rec_status,
                "audio_status": (
                    "ENABLED" if audio_enabled is True
                    else "DISABLED" if audio_enabled is False
                    else "UNKNOWN"
                ),
                "audio_status_source": audio_status_source,
                "latency": "Active" if is_online else "No Signal",
                "diagnostic": diag
            })
    except Exception as e:
        return {
            "error": True,
            "message": f"Failed to parse camera data from {matched_ip}: {e}"
        }

    results.sort(key=lambda x: x["channel_id"])
    online_count = sum(1 for c in results if c["status"] == "ONLINE")
    offline_count = len(results) - online_count

    return {
        "success": True,
        "ip": matched_ip,
        "short_ip": unit_info.get("short_ip", matched_ip),
        "name": unit_info.get("name", "NVR Unit"),
        "group": unit_info.get("group", "Unit"),
        "total": len(results),
        "online": online_count,
        "offline": offline_count,
        "alerts_count": len(alerts),
        "alerts": alerts,
        "audio_status_warning": audio_status_warning,
        "channels": results
    }


async def scan_all_nvr_statuses():
    """Read camera health from every configured NVR for the overview dashboard."""
    semaphore = asyncio.Semaphore(2)

    async def scan_unit(ip, unit_info):
        async with semaphore:
            data = await scan_ip_channels(ip)

        if data.get("error"):
            return {
                "ip": ip,
                "short_ip": unit_info.get("short_ip", ip),
                "name": unit_info.get("name", "NVR Unit"),
                "status": "DOWN",
                "total": 0,
                "online": 0,
                "offline": 0,
                "channels": [],
                "error": data.get("message", "Could not retrieve NVR status."),
            }

        offline = data.get("offline", 0)
        total = data.get("total", 0)
        return {
            "ip": data.get("ip", ip),
            "short_ip": data.get("short_ip", unit_info.get("short_ip", ip)),
            "name": data.get("name", unit_info.get("name", "NVR Unit")),
            "status": "STOPPED" if offline else "ALL_OK",
            "total": total,
            "online": data.get("online", 0),
            "offline": offline,
            "channels": data.get("channels", []),
            "error": None,
        }

    units = await asyncio.gather(
        *(scan_unit(ip, unit_info) for ip, unit_info in UNITS_CONFIG.items())
    )
    return {
        "total_nvrs": len(units),
        "up_nvrs": sum(unit["status"] != "DOWN" for unit in units),
        "down_nvrs": sum(unit["status"] == "DOWN" for unit in units),
        "total_cameras": sum(unit["total"] for unit in units),
        "online_cameras": sum(unit["online"] for unit in units),
        "offline_cameras": sum(unit["offline"] for unit in units),
        "all_ok": all(unit["status"] == "ALL_OK" for unit in units),
        "units": units,
    }


def _channel_audio_enabled(element):
    audio_values = []
    for node in element.iter():
        name = _xml_local_name(node).lower()
        if name in ("audioinputenabled", "audioenabled", "audioinputenable"):
            value = (node.text or "").strip().lower()
            if value in ("true", "false"):
                audio_values.append(value == "true")
        elif name == "audio":
            enabled = next(
                (child for child in node.iter() if _xml_local_name(child).lower() == "enabled"),
                None
            )
            value = (enabled.text or "").strip().lower() if enabled is not None else ""
            if value in ("true", "false"):
                audio_values.append(value == "true")

    if not audio_values:
        return None
    return any(audio_values)


def parse_streaming_channel_audio(xml_text):
    root = ET.fromstring(xml_text)
    stream_channels = [
        node for node in root.iter()
        if _xml_local_name(node).lower() == "streamingchannel"
    ]
    if not stream_channels:
        raise ValueError("NVR response did not contain any streaming channels.")

    states_by_channel = {}
    for stream in stream_channels:
        channel_id_text = _xml_find_text(stream, "videoInputChannelID")
        if channel_id_text:
            try:
                channel_id = int(channel_id_text)
            except ValueError:
                continue
        else:
            stream_id_text = _xml_find_text(stream, "id")
            try:
                stream_id = int(stream_id_text)
            except (TypeError, ValueError):
                continue
            channel_id = stream_id // 100 if stream_id >= 100 else stream_id

        if channel_id < 1:
            continue

        audio_enabled = _channel_audio_enabled(stream)
        if audio_enabled is None and not any(
            _xml_local_name(node).lower() == "audio" for node in stream.iter()
        ):
            audio_enabled = False
        states_by_channel.setdefault(channel_id, []).append(audio_enabled)

    if not states_by_channel:
        raise ValueError("NVR streaming channels did not include camera channel IDs.")

    return {
        channel_id: (
            True if any(state is True for state in states)
            else False if states and all(state is False for state in states)
            else None
        )
        for channel_id, states in states_by_channel.items()
    }


def parse_nvr_storage(xml_text):
    root = ET.fromstring(xml_text)
    disks = []
    disk_names = {"hdd", "disk", "storageunit", "storage"}

    for node in root.iter():
        if _xml_local_name(node).lower() not in disk_names:
            continue
        fields = {
            _xml_local_name(child).lower(): (child.text or "").strip()
            for child in node
        }
        capacity_text = fields.get("capacity")
        free_text = fields.get("freespace")
        if not capacity_text or not free_text:
            continue

        try:
            capacity_mb = float(capacity_text)
            free_mb = float(free_text)
        except ValueError:
            continue
        if capacity_mb < 0 or free_mb < 0:
            continue

        disk_id = fields.get("id") or str(len(disks) + 1)
        status = (
            fields.get("status")
            or fields.get("hddstatus")
            or fields.get("workstatus")
            or "Unknown"
        )
        disks.append({
            "id": disk_id,
            "name": fields.get("hddname") or fields.get("name") or f"Disk {disk_id}",
            "status": status,
            "capacity_mb": capacity_mb,
            "free_mb": min(free_mb, capacity_mb),
            "used_mb": max(0, capacity_mb - free_mb),
        })

    if not disks:
        raise ValueError("NVR storage response did not contain readable disk capacity and free-space values.")
    return disks


async def get_nvr_storage(query_ip):
    matched_ip, unit_info = resolve_nvr_unit(query_ip)
    if not matched_ip:
        return {
            "error": True,
            "message": f"NVR '{query_ip}' is not recognized. Enter a configured NVR IP or alias."
        }

    response = await fetch_isapi_digest(
        matched_ip,
        "/ISAPI/ContentMgmt/Storage",
        unit_info["username"],
        unit_info["password"]
    )
    if response == "HTTP_401":
        return _playback_audit_error(
            f"Authentication failed (401 Unauthorized) for {matched_ip} "
            f"({unit_info['name']}). Check the unit's credentials and permissions. "
            "Stopped immediately to protect the NVR from lockout."
        )
    if not response or str(response).startswith("HTTP_"):
        return {
            "error": True,
            "message": f"Could not retrieve storage information from {matched_ip} ({unit_info['name']}). "
            f"Device response: {response or 'Connection Timeout'}",
            "_http_status": 502,
        }

    try:
        disks = parse_nvr_storage(response)
    except (ET.ParseError, ValueError) as exc:
        return {
            "error": True,
            "message": f"Could not read storage information from {matched_ip} ({unit_info['name']}): {exc}",
            "_http_status": 502,
        }

    return {
        "success": True,
        "ip": matched_ip,
        "short_ip": unit_info.get("short_ip", matched_ip),
        "name": unit_info.get("name", "NVR Unit"),
        "disks": disks,
        "total_capacity_mb": sum(disk["capacity_mb"] for disk in disks),
        "total_used_mb": sum(disk["used_mb"] for disk in disks),
        "total_free_mb": sum(disk["free_mb"] for disk in disks),
    }


def build_gap_record(
    start,
    end,
    gap_number,
    reason=None,
    ongoing=False,
    display_timezone=None
):
    display_timezone = display_timezone or datetime.now().astimezone().tzinfo
    start_local = start.astimezone(display_timezone)
    end_local = end.astimezone(display_timezone)
    gap_sec = max(0, int((end - start).total_seconds()))
    hours, remainder = divmod(gap_sec, 3600)
    minutes, seconds = divmod(remainder, 60)
    duration_parts = []
    if hours:
        duration_parts.append(f"{hours} hr")
    if minutes:
        duration_parts.append(f"{minutes} min")
    if seconds or not duration_parts:
        duration_parts.append(f"{seconds} sec")
    duration = " ".join(duration_parts)
    if reason is None:
        if ongoing:
            reason = (
                "Current interval has no completed NVR segment yet; "
                "verify whether recording is active"
            )
        else:
            reason = "NVR search reports no segment; verify in Playback"
    return {
        "gap_number": gap_number,
        "date": start_local.strftime("%d-%b-%Y"),
        "day_name": start_local.strftime("%A"),
        "date_key": start_local.strftime("%Y-%m-%d"),
        "end_date_key": end_local.strftime("%Y-%m-%d"),
        "start": start_local.strftime("%d-%b-%Y %I:%M:%S %p"),
        "end": end_local.strftime("%d-%b-%Y %I:%M:%S %p"),
        "start_time": start_local.strftime("%I:%M:%S %p"),
        "end_time": end_local.strftime("%I:%M:%S %p"),
        "duration_sec": gap_sec,
        "duration_str": duration,
        "reason": reason,
        "interval_type": "ongoing" if ongoing else "nvr_search_gap",
        "ongoing": ongoing
    }


def normalize_recording_segments(segments, window_start, window_end, clock_offset_seconds=0):
    """Clip returned segments to the audit window and merge overlaps."""
    offset = timedelta(seconds=clock_offset_seconds or 0)
    adjusted = []
    future_seconds = 0

    for start, end in segments:
        start -= offset
        end -= offset
        if start > window_end:
            future_seconds = max(
                future_seconds,
                max(1, int((start - window_end).total_seconds()))
            )
            continue
        clipped_start = max(start, window_start)
        clipped_end = min(end, window_end)
        if clipped_start < clipped_end:
            adjusted.append((clipped_start, clipped_end))

    merged = []
    for start, end in sorted(adjusted, key=lambda segment: segment[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged, future_seconds


def find_recording_gaps(segments, window_start=None, window_end=None, min_gap_seconds=GAP_DETECTION_THRESHOLD_SECONDS):
    """Return every interval without a recording segment >= min_gap_seconds in the audit window."""
    if not segments:
        return []

    gaps = []
    if window_start is not None and (segments[0][0] - window_start).total_seconds() >= min_gap_seconds:
        gaps.append((window_start, segments[0][0]))

    for previous, following in zip(segments, segments[1:]):
        gap_start = previous[1]
        gap_end = following[0]
        if (gap_end - gap_start).total_seconds() >= min_gap_seconds:
            gaps.append((gap_start, gap_end))

    if window_end is not None and (window_end - segments[-1][1]).total_seconds() >= min_gap_seconds:
        gaps.append((segments[-1][1], window_end))

    return gaps


def build_timeline_blocks(segments, gap_intervals, window_start, window_end):
    window_seconds = (window_end - window_start).total_seconds()
    if window_seconds <= 0:
        return []

    blocks = []
    for block_type, intervals in (("recorded", segments), ("gap", gap_intervals)):
        for start, end in intervals:
            clipped_start = max(start, window_start)
            clipped_end = min(end, window_end)
            if clipped_start >= clipped_end:
                continue
            blocks.append({
                "type": block_type,
                "start_pct": round(
                    (clipped_start - window_start).total_seconds() / window_seconds * 100,
                    2
                ),
                "width_pct": round(
                    (clipped_end - clipped_start).total_seconds() / window_seconds * 100,
                    2
                ),
                "is_recorded": block_type == "recorded"
            })
    return sorted(blocks, key=lambda block: block["start_pct"])


def parse_recording_datetime(value, device_timezone):
    value = value.strip()
    if value.endswith("Z"):
        # This NVR returns local wall-clock timestamps with a Z suffix.
        parsed = datetime.fromisoformat(value[:-1]).replace(tzinfo=device_timezone)
    else:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=device_timezone)
    return parsed.astimezone(timezone.utc)


def _xml_local_name(element):
    return element.tag.rsplit("}", 1)[-1]


def _xml_find_text(element, name):
    node = next(
        (child for child in element.iter() if _xml_local_name(child) == name),
        None
    )
    return node.text.strip() if node is not None and node.text else None


def parse_nvr_clock(xml_text):
    root = ET.fromstring(xml_text)
    local_time_text = _xml_find_text(root, "localTime")
    if not local_time_text:
        raise ValueError("NVR response did not include its local time.")

    local_time = datetime.fromisoformat(local_time_text.replace("Z", "+00:00"))
    if local_time.tzinfo is None:
        raise ValueError("NVR local time did not include a timezone offset.")
    return local_time.tzinfo, local_time.astimezone(timezone.utc)


async def fetch_nvr_clock(matched_ip, username, password):
    raw_xml = await fetch_isapi_digest(
        matched_ip,
        "/ISAPI/System/time",
        username,
        password
    )
    if not raw_xml or str(raw_xml).startswith("HTTP_"):
        return None, None, (
            "Could not read the NVR clock; playback timestamps cannot be verified."
        )
    try:
        return (*parse_nvr_clock(raw_xml), None)
    except (ET.ParseError, ValueError) as exc:
        return None, None, f"Could not parse the NVR clock: {exc}"


def format_nvr_search_datetime(value, device_timezone):
    return value.astimezone(device_timezone).strftime("%Y-%m-%dT%H:%M:%S")


def parse_track_recording_schedules(xml_text):
    """Parse each camera track's weekly recording schedule from the NVR."""
    root = ET.fromstring(xml_text)
    schedules = {}
    day_names = {
        "Monday", "Tuesday", "Wednesday", "Thursday",
        "Friday", "Saturday", "Sunday"
    }

    for track in root.iter():
        if _xml_local_name(track) != "Track":
            continue

        track_id = _xml_find_text(track, "id")
        if not track_id or not track_id.isdigit() or not track_id.endswith("01"):
            continue

        track_schedule = next(
            (node for node in track if _xml_local_name(node) == "TrackSchedule"),
            None
        )
        if track_schedule is None:
            continue

        actions = []
        for action in track_schedule.iter():
            if _xml_local_name(action) != "ScheduleAction":
                continue
            if (_xml_find_text(action, "Record") or "").lower() != "true":
                continue

            start = next(
                (node for node in action if _xml_local_name(node) == "ScheduleActionStartTime"),
                None
            )
            end = next(
                (node for node in action if _xml_local_name(node) == "ScheduleActionEndTime"),
                None
            )
            if start is None or end is None:
                raise ValueError(f"Track {track_id} has an incomplete recording schedule.")

            mode_raw = (_xml_find_text(action, "ActionRecordingMode") or "").upper()
            if mode_raw in ("CMR", "MOTION"):
                mode = mode_raw
            elif mode_raw in ("CONTINUOUS", "TIMING", "ALLDAY", "ALL_DAY", "SCHEDULE", "RECORD", "MANUAL"):
                mode = "CMR"
            elif mode_raw in ("EVENT", "VMD", "ALARM"):
                mode = "MOTION"
            else:
                mode = "CMR"

            schedule_action = {
                "start_day": _xml_find_text(start, "DayOfWeek"),
                "start_time": _xml_find_text(start, "TimeOfDay"),
                "end_day": _xml_find_text(end, "DayOfWeek"),
                "end_time": _xml_find_text(end, "TimeOfDay"),
                "mode": mode,
            }
            if not all(schedule_action.values()):
                raise ValueError(f"Track {track_id} has an incomplete recording schedule.")
            if (
                schedule_action["start_day"] not in day_names
                or schedule_action["end_day"] not in day_names
            ):
                raise ValueError(f"Track {track_id} has an invalid schedule day.")
            try:
                datetime.strptime(schedule_action["start_time"], "%H:%M:%S")
                datetime.strptime(schedule_action["end_time"], "%H:%M:%S")
            except ValueError as exc:
                raise ValueError(
                    f"Track {track_id} has an invalid schedule time."
                ) from exc
            actions.append(schedule_action)

        schedules[int(track_id) // 100] = actions

    return schedules


async def fetch_track_recording_schedules(matched_ip, username, password):
    raw_xml = await fetch_isapi_digest(
        matched_ip,
        "/ISAPI/ContentMgmt/record/tracks",
        username,
        password
    )
    if not raw_xml or str(raw_xml).startswith("HTTP_"):
        print(f"[SCHEDULE NOTE] IP: {matched_ip} | Tracks endpoint returned {raw_xml or 'timeout'}. Schedule-based gap checks will be unverified.")
        return {}, None
    try:
        schedules = parse_track_recording_schedules(raw_xml)
    except (ET.ParseError, ValueError) as exc:
        print(f"[SCHEDULE NOTE] IP: {matched_ip} | Could not parse tracks: {exc}. Schedule-based gap checks will be unverified.")
        return {}, None
    if not schedules:
        return {}, None
    return schedules, None


def get_scheduled_recording_intervals(
    schedule,
    window_start,
    window_end,
    device_timezone=None
):
    """Expand weekly record schedules into intervals for this audit window."""
    day_names = (
        "Monday", "Tuesday", "Wednesday", "Thursday",
        "Friday", "Saturday", "Sunday"
    )
    local_timezone = device_timezone or window_start.astimezone().tzinfo
    local_start = window_start.astimezone(local_timezone)
    local_end = window_end.astimezone(local_timezone)
    first_date = local_start.date() - timedelta(days=7)
    last_date = local_end.date() + timedelta(days=7)
    intervals_by_mode = {}

    current_date = first_date
    while current_date <= last_date:
        start_day = day_names[current_date.weekday()]
        for action in schedule:
            if action["start_day"] != start_day:
                continue

            end_day_index = day_names.index(action["end_day"])
            day_offset = (end_day_index - current_date.weekday()) % 7
            end_date = current_date + timedelta(days=day_offset)
            start_time = datetime.strptime(action["start_time"], "%H:%M:%S").time()
            end_time = datetime.strptime(action["end_time"], "%H:%M:%S").time()
            if end_date == current_date and end_time <= start_time:
                end_date += timedelta(days=1)

            start = datetime.combine(current_date, start_time, tzinfo=local_timezone).astimezone(timezone.utc)
            end = datetime.combine(end_date, end_time, tzinfo=local_timezone).astimezone(timezone.utc)
            clipped_start = max(start, window_start)
            clipped_end = min(end, window_end)
            if clipped_start < clipped_end:
                intervals_by_mode.setdefault(action["mode"], []).append(
                    (clipped_start, clipped_end)
                )
        current_date += timedelta(days=1)

    for mode, intervals in intervals_by_mode.items():
        merged = []
        for start, end in sorted(intervals):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        intervals_by_mode[mode] = merged
    return intervals_by_mode


def intersect_intervals(intervals, scheduled_intervals):
    """Keep only portions of gaps that overlap scheduled recording intervals."""
    intersections = []
    for start, end in intervals:
        for scheduled_start, scheduled_end in scheduled_intervals:
            overlap_start = max(start, scheduled_start)
            overlap_end = min(end, scheduled_end)
            if overlap_start < overlap_end:
                intersections.append((overlap_start, overlap_end))
    return intersections


def get_scheduled_continuous_gaps(gaps, intervals_by_mode, min_gap_seconds):
    """Only count gaps that meet the threshold while continuous recording was scheduled."""
    continuous_intervals = intervals_by_mode.get("CMR", [])
    scheduled_gaps = intersect_intervals(gaps, continuous_intervals)
    return [
        (start, end)
        for start, end in scheduled_gaps
        if (end - start).total_seconds() >= min_gap_seconds
    ]


def get_active_schedule_modes(intervals_by_mode, when):
    # Intervals are clipped to the audit end, so probe just inside that boundary.
    when -= timedelta(microseconds=1)
    return {
        mode
        for mode, intervals in intervals_by_mode.items()
        if any(start <= when < end for start, end in intervals)
    }


async def fetch_track_segments(
    matched_ip,
    username,
    password,
    track_id,
    window_start,
    window_end,
    device_timezone
):
    """Fetch every page for one track, failing rather than silently reporting partial history."""
    segments = []
    offset = 0
    previous_page = None
    search_id = f"{{{str(uuid.uuid4()).upper()}}}"
    start_time = format_nvr_search_datetime(window_start, device_timezone)
    end_time = format_nvr_search_datetime(window_end, device_timezone)

    while True:
        if offset // PLAYBACK_PAGE_SIZE >= MAX_PLAYBACK_SEARCH_PAGES:
            return [], (
                f"Playback history for track {track_id} exceeds the safe "
                f"{MAX_PLAYBACK_SEARCH_PAGES * PLAYBACK_PAGE_SIZE:,}-segment limit. "
                "Choose a shorter audit window."
            )

        xml_query = f"""<?xml version="1.0" encoding="utf-8"?>
<CMSearchDescription>
    <searchID>{search_id}</searchID>
    <trackIDList><trackID>{track_id}</trackID></trackIDList>
    <timeSpanList><timeSpan><startTime>{start_time}</startTime><endTime>{end_time}</endTime></timeSpan></timeSpanList>
    <contentTypeList><contentType>video</contentType></contentTypeList>
    <maxResults>{PLAYBACK_PAGE_SIZE}</maxResults>
    <searchResultPostion>{offset}</searchResultPostion>
    <metadataList><metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor></metadataList>
</CMSearchDescription>"""
        raw_xml = await fetch_isapi_digest(
            matched_ip,
            "/ISAPI/ContentMgmt/search",
            username,
            password,
            data=xml_query,
            method="POST"
        )

        if raw_xml == "HTTP_401":
            return [], (
                f"The NVR returned HTTP 401 for playback track {track_id}. "
                "Check the account's playback/search permission for this channel and "
                "the NVR's session limits. The audit stopped without retrying to avoid "
                "lockout; no complete report was produced."
            )
        if not raw_xml or str(raw_xml).startswith("HTTP_"):
            return [], f"Playback search failed for track {track_id}: {raw_xml or 'Connection timeout'}"

        try:
            root = ET.fromstring(raw_xml)
            def find_text(element, name):
                node = next(
                    (child for child in element.iter() if child.tag.rsplit("}", 1)[-1] == name),
                    None
                )
                return node.text if node is not None else None

            matches_text = find_text(root, "numOfMatches")
            if matches_text is None or not matches_text.isdigit():
                status_detail = (
                    find_text(root, "statusString")
                    or find_text(root, "subStatusCode")
                    or find_text(root, "responseStatusStrg")
                    or find_text(root, "responseStatusStrip")
                    or find_text(root, "responseStatusStrp")
                    or ""
                ).strip()
                if status_detail.upper().replace("_", "").replace(" ", "") in (
                    "NOMATCHES",
                    "NOMATCH",
                ):
                    break
                return [], f"NVR response did not include a valid match count for track {track_id}."
            page_match_count = int(matches_text)

            page_items = [
                node for node in root.iter()
                if node.tag.rsplit("}", 1)[-1] == "searchMatchItem"
            ]
            if page_match_count < len(page_items):
                return [], f"NVR returned an inconsistent match count for track {track_id}."

            page_signature = []
            for match in page_items:
                span = next(
                    (child for child in match if child.tag.rsplit("}", 1)[-1] == "timeSpan"),
                    None
                )
                if span is None:
                    return [], f"NVR returned an incomplete playback record for track {track_id}."
                start_text = find_text(span, "startTime")
                end_text = find_text(span, "endTime")
                if not start_text or not end_text:
                    return [], f"NVR returned an incomplete playback time range for track {track_id}."
                segment_start = parse_recording_datetime(start_text, device_timezone)
                segment_end = parse_recording_datetime(end_text, device_timezone)
                if segment_end <= segment_start:
                    return [], (
                        f"NVR returned an invalid playback time range for track {track_id}."
                    )
                segment = (segment_start, segment_end)
                segments.append(segment)
                page_signature.append(segment)
        except (ET.ParseError, ValueError) as exc:
            return [], f"Failed to parse playback history for track {track_id}: {exc}"

        response_status = find_text(root, "responseStatus")
        status_detail = (
            find_text(root, "statusString")
            or find_text(root, "subStatusCode")
            or find_text(root, "responseStatusStrg")
            or find_text(root, "responseStatusStrip")
            or find_text(root, "responseStatusStrp")
            or ""
        ).strip()
        if response_status and response_status.lower() not in ("true", "1"):
            no_matches = status_detail.upper().replace("_", "").replace(" ", "") in (
                "NOMATCHES",
                "NOMATCH",
            )
            if no_matches or page_match_count == 0:
                break
            return [], (
                f"NVR rejected playback search for track {track_id}"
                f"{': ' + status_detail if status_detail else '.'}"
            )

        page_status = (
            find_text(root, "responseStatusStrg")
            or find_text(root, "responseStatusStrip")
            or find_text(root, "responseStatusStrp")
            or find_text(root, "statusString")
            or ""
        ).upper()
        has_more = (
            page_status == "MORE"
            or (len(page_items) >= PLAYBACK_PAGE_SIZE and page_match_count > offset + len(page_items))
        )

        if not page_items:
            break
        if previous_page is not None and page_signature == previous_page:
            return [], f"NVR repeated a playback page for track {track_id}; audit stopped to avoid incomplete results."

        previous_page = page_signature
        offset += len(page_items)
        if not has_more:
            break

    return sorted(set(segments), key=lambda segment: segment[0]), None


async def recheck_long_gaps(
    matched_ip,
    username,
    password,
    track_id,
    segments,
    window_start,
    window_end,
    device_timezone
):
    """Re-query long gaps narrowly to recover footage omitted by a broad search."""
    normalized, future_seconds = normalize_recording_segments(
        segments, window_start, window_end
    )
    long_gaps = [
        (gap_start, gap_end)
        for gap_start, gap_end in find_recording_gaps(
            normalized, window_start, window_end
        )
        if (gap_end - gap_start).total_seconds() > LONG_GAP_RECHECK_SECONDS
    ]

    for gap_start, gap_end in long_gaps:
        search_start = max(window_start, gap_start - timedelta(seconds=1))
        search_end = min(window_end, gap_end + timedelta(seconds=1))
        additional_segments, error = await fetch_track_segments(
            matched_ip,
            username,
            password,
            track_id,
            search_start,
            search_end,
            device_timezone
        )
        if error:
            return [], future_seconds, error
        if additional_segments:
            normalized, additional_future_seconds = normalize_recording_segments(
                [*normalized, *additional_segments], window_start, window_end
            )
            future_seconds = max(future_seconds, additional_future_seconds)

    return normalized, future_seconds, None


async def check_channel_playback(query_ip, channel_id, days=2, min_gap_seconds=GAP_DETECTION_THRESHOLD_SECONDS):
    """
    Queries NVR for video recording spans of a specific channel.
    Calculates recording continuity, total retention hours, and exact gaps.
    """
    matched_ip, conf = resolve_nvr_unit(query_ip)
    if not matched_ip:
        return {"error": True, "message": f"Unit '{query_ip}' not recognized."}

    try:
        cid = int(channel_id)
    except ValueError:
        return {"error": True, "message": "Invalid channel ID"}

    username = conf["username"]
    password = conf["password"]
    track_id = f"{cid}01"
    threshold_sec = min_gap_seconds or GAP_DETECTION_THRESHOLD_SECONDS

    channel_health = await scan_ip_channels(matched_ip)
    if channel_health.get("error"):
        return channel_health
    channel_info = next(
        (channel for channel in channel_health.get("channels", [])
         if channel.get("channel_id") == cid),
        None
    )
    if channel_info is None:
        return {
            "error": True,
            "message": f"Live camera status is missing for channel {cid}; no gap result was produced."
        }
    is_cam_online = channel_info.get("status") == "ONLINE"

    device_timezone, window_end, clock_error = await fetch_nvr_clock(
        matched_ip, username, password
    )
    if clock_error:
        return {"error": True, "message": clock_error}
    window_end = window_end.replace(microsecond=0)
    window_start = window_end - timedelta(days=days)
    schedules, schedule_error = await fetch_track_recording_schedules(
        matched_ip, username, password
    )
    schedule = schedules.get(cid, []) if not schedule_error else []
    schedule_known = bool(schedule)
    intervals_by_mode = get_scheduled_recording_intervals(
        schedule, window_start, window_end, device_timezone
    )
    cmr_intervals = intervals_by_mode.get("CMR", [])
    configured_modes = {action["mode"] for action in schedule}
    scheduled_modes_now = get_active_schedule_modes(intervals_by_mode, window_end)
    schedule_mode = (
        "UNKNOWN" if not schedule_known else
        "MIXED" if len(configured_modes) > 1 else
        next(iter(configured_modes), "UNSCHEDULED")
    )
    segments, error = await fetch_track_segments(
        matched_ip,
        username,
        password,
        track_id,
        window_start,
        window_end,
        device_timezone
    )
    if error:
        return _playback_audit_error(error)

    segments, future_seconds, error = await recheck_long_gaps(
        matched_ip,
        username,
        password,
        track_id,
        segments,
        window_start,
        window_end,
        device_timezone
    )
    if error:
        return _playback_audit_error(error)

    unresolved_future = future_seconds > 0
    warnings = []
    if unresolved_future:
        warnings.append(
            "Recording timestamps could not be verified against the selected audit window."
        )
    if not schedule_known and is_cam_online:
        warnings.append(
            "The NVR did not report this channel's recording schedule; gaps cannot be classified."
        )
    time_warning = " ".join(warnings) or None

    if not segments:
        empty_gap_intervals = [
            interval
            for interval in cmr_intervals
            if (interval[1] - interval[0]).total_seconds() >= threshold_sec
        ]
        gap_reason = (
            "Camera is offline; no footage recorded in this audit period"
            if not is_cam_online else
            "No recording segments found in NVR storage for this period"
        )
        if not is_cam_online:
            recording_status = "RECORDING_STOPPED"
            status_label = "Camera is offline"
            status_color = "red"
        elif unresolved_future or not schedule_known:
            recording_status = "TIME_UNCERTAIN"
            status_label = (
                "Recording schedule unavailable"
                if not schedule_known else "Playback Time Needs Checking"
            )
            status_color = "amber"
        elif "MOTION" in configured_modes and "CMR" not in configured_modes:
            recording_status = "MOTION_SCHEDULE"
            status_label = "Motion-triggered recording schedule"
            status_color = "green"
        elif not cmr_intervals:
            recording_status = "SCHEDULED_OFF"
            status_label = "No recording scheduled during this window"
            status_color = "green"
        else:
            recording_status = "RECORDING_STOPPED"
            status_label = "No Recording Found"
            status_color = "amber"
        return {
            "channel_id": cid,
            "channel": f"CH-{cid:02d}",
            "unit_name": conf["name"],
            "ip": matched_ip,
            "online_status": "ONLINE" if is_cam_online else "OFFLINE",
            "is_recording_now": False,
            "recording_status": recording_status,
            "recording_schedule_mode": schedule_mode,
            "status_label": status_label,
            "status_color": status_color,
            "total_hours": 0,
            "segments_count": 0,
            "gaps_count": 0,
            "gaps": [],
            "retention_range": "No Recorded Footage Found",
            "message": time_warning or gap_reason,
            "time_warning": time_warning,
            "timeline_blocks": build_timeline_blocks(
                [],
                empty_gap_intervals,
                window_start,
                window_end
            ),
        }

    now = window_end
    earliest = segments[0][0]
    latest = max(segment[1] for segment in segments)
    total_duration_sec = sum((s[1] - s[0]).total_seconds() for s in segments)
    total_hours = round(total_duration_sec / 3600.0, 1)

    time_since_latest = (now - latest).total_seconds()
    is_recording_now = (
        not unresolved_future
        and schedule_known
        and is_cam_online
        and (
            "MOTION" in scheduled_modes_now
            or (
                "CMR" in scheduled_modes_now
                and time_since_latest <= RECORDING_STALE_AFTER_SECONDS
            )
        )
    )

    raw_gaps = find_recording_gaps(segments, window_start, window_end, min_gap_seconds=threshold_sec)
    gap_intervals = get_scheduled_continuous_gaps(
        raw_gaps, intervals_by_mode, threshold_sec
    )

    gaps = [
        build_gap_record(
            start,
            end,
            index + 1,
            ongoing=end == window_end,
            display_timezone=device_timezone
        )
        for index, (start, end) in enumerate(gap_intervals)
    ]

    current_outage = None
    if (
        (schedule_known or not is_cam_online)
        and not is_recording_now
        and time_since_latest > threshold_sec
    ):
        current_outage = build_gap_record(
            latest,
            now,
            len(gaps) + 1,
            reason=(
                "Camera is offline; recording unavailable"
                if not is_cam_online else
                "Recording has stopped; no recent footage"
            ),
            ongoing=True,
            display_timezone=device_timezone
        )
        if not gaps or not gaps[-1].get("ongoing"):
            gaps.append(current_outage)
            gap_intervals.append((latest, now))

    if not is_cam_online:
        rec_status = "RECORDING_STOPPED"
        status_label = f"Camera is offline (Last recorded: {latest.astimezone(device_timezone).strftime('%d-%b-%Y %I:%M %p')})"
        status_color = "red"
    elif unresolved_future or not schedule_known:
        rec_status = "TIME_UNCERTAIN"
        status_label = (
            "Recording schedule unavailable"
            if not schedule_known else "Playback Time Needs Checking"
        )
        status_color = "amber"
    elif len(gaps) > 0:
        rec_status = "GAPS_DETECTED"
        status_label = f"Recording Active with {len(gaps)} gap(s)"
        status_color = "amber"
    elif "MOTION" in configured_modes and not configured_modes.intersection({"CMR"}):
        rec_status = "MOTION_SCHEDULE"
        status_label = "Motion-triggered recording schedule"
        status_color = "green"
    elif not intervals_by_mode and configured_modes:
        rec_status = "SCHEDULED_OFF"
        status_label = "No recording scheduled during this window"
        status_color = "green"
    elif not is_recording_now:
        rec_status = "RECORDING_STOPPED"
        status_label = f"Recording Stopped (Last recorded: {latest.astimezone(device_timezone).strftime('%d-%b-%Y %I:%M %p')})"
        status_color = "red"
    else:
        rec_status = "CONTINUOUS"
        status_label = "No gaps during scheduled continuous recording"
        status_color = "green"

    timeline_blocks = build_timeline_blocks(segments, gap_intervals, window_start, window_end)

    return {
        "channel_id": cid,
        "channel": f"CH-{cid:02d}",
        "unit_name": conf["name"],
        "ip": matched_ip,
        "online_status": "ONLINE" if is_cam_online else "OFFLINE",
        "is_recording_now": is_recording_now,
        "recording_status": rec_status,
        "recording_schedule_mode": schedule_mode,
        "status_label": status_label,
        "status_color": status_color,
        "earliest": earliest.astimezone(device_timezone).strftime('%d-%b-%Y %I:%M %p'),
        "latest": latest.astimezone(device_timezone).strftime('%d-%b-%Y %I:%M %p'),
        "retention_range": f"{earliest.astimezone(device_timezone).strftime('%d-%b-%Y')} to {latest.astimezone(device_timezone).strftime('%d-%b-%Y')}",
        "total_hours": total_hours,
        "segments_count": len(segments),
        "gaps_count": len(gaps),
        "gaps": gaps,
        "current_outage": current_outage,
        "time_warning": time_warning,
        "timeline_blocks": timeline_blocks
    }

async def bulk_scan_unit_gaps(query_ip, days=2, min_gap_seconds=GAP_DETECTION_THRESHOLD_SECONDS):
    """
    Scans all channels on a unit for playback gaps and retention history.
    Search tracks serially to avoid flooding the NVR with concurrent playback requests.
    """
    matched_ip, conf = resolve_nvr_unit(query_ip)
    if not matched_ip:
        return {"error": True, "message": f"Unit '{query_ip}' not recognized."}

    user = conf["username"]
    pwd = conf["password"]
    threshold_sec = min_gap_seconds or GAP_DETECTION_THRESHOLD_SECONDS

    # 1. Fetch channel info (names, online status)
    status_data = await scan_ip_channels(matched_ip)
    if status_data.get("error"):
        return status_data

    channels = status_data.get("channels", [])
    ch_map = {c["channel_id"]: c for c in channels}
    all_channel_ids = [c["channel_id"] for c in channels]

    if not all_channel_ids:
        return {
            "unit_name": conf["name"],
            "unit_ip": matched_ip,
            "scanned_count": 0,
            "gaps_found_count": 0,
            "continuous_count": 0,
            "stopped_count": 0,
            "gaps_list": [],
            "continuous_list": [],
            "stopped_list": [],
            "time_issue_list": [],
            "time_issue_count": 0,
            "audio_status_warning": status_data.get("audio_status_warning")
        }

    device_timezone, window_end, clock_error = await fetch_nvr_clock(
        matched_ip, user, pwd
    )
    if clock_error:
        return {"error": True, "message": clock_error}
    window_end = window_end.replace(microsecond=0)
    window_start = window_end - timedelta(days=days)
    schedules, schedule_error = await fetch_track_recording_schedules(
        matched_ip, user, pwd
    )
    if schedule_error:
        schedules = {}

    intervals_by_channel = {
        cid: get_scheduled_recording_intervals(
            schedules.get(cid, []), window_start, window_end, device_timezone
        )
        for cid in all_channel_ids
    }
    active_modes_by_channel = {
        cid: get_active_schedule_modes(intervals_by_channel[cid], window_end)
        for cid in all_channel_ids
    }

    all_segments_by_track = {}
    future_seconds_by_channel = {}

    async def inspect_track(cid):
        track_id = f"{cid}01"
        segments, error = await fetch_track_segments(
            matched_ip,
            user,
            pwd,
            track_id,
            window_start,
            window_end,
            device_timezone
        )
        if error:
            return cid, None, 0, error, "audit"

        normalized, future_seconds, error = await recheck_long_gaps(
            matched_ip,
            user,
            pwd,
            track_id,
            segments,
            window_start,
            window_end,
            device_timezone
        )
        return cid, normalized, future_seconds, error, "verification"

    for batch_start in range(0, len(all_channel_ids), MAX_CONCURRENT_PLAYBACK_TRACKS):
        channel_batch = all_channel_ids[
            batch_start:batch_start + MAX_CONCURRENT_PLAYBACK_TRACKS
        ]
        batch_results = await asyncio.gather(
            *(inspect_track(cid) for cid in channel_batch)
        )
        for cid, segments, future_seconds, error, phase in batch_results:
            if error:
                phase_label = (
                    "Playback audit stopped"
                    if phase == "audit"
                    else "Playback verification stopped"
                )
                return _playback_audit_error(
                    f"{phase_label} at CH-{cid:02d}: {error}"
                )

            all_segments_by_track[cid] = segments
            if future_seconds:
                future_seconds_by_channel[cid] = future_seconds
    now = window_end

    # Analyze gaps and continuity for each camera
    gaps_detected_list = []
    continuous_list = []
    stopped_list = []
    time_issue_list = []

    for cid in all_channel_ids:
        ch_info = ch_map.get(cid, {})
        segments = all_segments_by_track.get(cid, [])
        segments.sort(key=lambda x: x[0])

        is_cam_online = ch_info.get("status") == "ONLINE"
        future_seconds = future_seconds_by_channel.get(cid, 0)
        schedule_actions = schedules.get(cid, [])
        schedule_known = bool(schedule_actions)
        warnings = []
        if future_seconds:
            warnings.append(
                "Recording timestamps could not be verified against the selected audit window."
            )
        if not schedule_known and is_cam_online:
            warnings.append(
                "The NVR did not report this channel's recording schedule; gaps cannot be classified."
            )
        time_warning = " ".join(warnings) or None

        intervals_by_mode = intervals_by_channel[cid]
        cmr_intervals = intervals_by_mode.get("CMR", [])
        schedule_modes = {action["mode"] for action in schedule_actions}
        current_schedule_modes = active_modes_by_channel[cid]
        schedule_mode = (
            "UNKNOWN" if not schedule_known else
            "MIXED" if len(schedule_modes) > 1 else
            next(iter(schedule_modes), "UNSCHEDULED")
        )
        is_motion_only = "MOTION" in schedule_modes and "CMR" not in schedule_modes

        if not segments:
            empty_gap_intervals = [
                interval
                for interval in intervals_by_mode.get("CMR", [])
                if (interval[1] - interval[0]).total_seconds() >= threshold_sec
            ]
            gap_reason = (
                "Camera is OFFLINE (No signal / wire cut)" if not is_cam_online else
                "No recording found in NVR storage for this period"
            )
            empty_item = {
                "channel_id": cid,
                "channel": f"CH-{cid:02d}",
                "name": ch_info.get("name", f"Camera {cid}"),
                "ip": ch_info.get("ip", "N/A"),
                "status": (
                    "OFFLINE" if not is_cam_online else
                    "MOTION_SCHEDULE" if is_motion_only else
                    "NO_RECORDING"
                ),
                "online_status": "OFFLINE" if not is_cam_online else "ONLINE",
                "recording_state": (
                    "STOPPED" if not is_cam_online else
                    "TIME_UNCERTAIN" if future_seconds or not schedule_known else
                    "MOTION_SCHEDULE" if is_motion_only else
                    "STOPPED"
                ),
                "audio_status": ch_info.get("audio_status", "UNKNOWN"),
                "audio_status_source": ch_info.get("audio_status_source", "UNVERIFIED"),
                "recording_schedule_mode": schedule_mode,
                "retention_earliest": "No Footage",
                "retention_latest": "No Footage",
                "total_hours": 0,
                "segments_count": 0,
                "gaps_count": 0,
                "reason": (
                    "Camera is OFFLINE (No signal / wire cut)"
                    if not is_cam_online else
                    "Motion-triggered recording; no motion footage found in this period"
                    if is_motion_only else
                    time_warning or gap_reason
                ),
                "gaps": [],
                "timeline_blocks": build_timeline_blocks(
                    [],
                    empty_gap_intervals,
                    window_start,
                    window_end
                ),
                "time_warning": time_warning,
            }
            if is_cam_online and (future_seconds or not schedule_known):
                time_issue_list.append(empty_item)
            elif is_cam_online and is_motion_only:
                continuous_list.append(empty_item)
            else:
                stopped_list.append(empty_item)
            continue

        # Sort and deduplicate segments
        segments = sorted(list(set(segments)), key=lambda x: x[0])
        earliest = segments[0][0]
        latest = max(segment[1] for segment in segments)
        total_sec = sum((s[1] - s[0]).total_seconds() for s in segments)
        total_hrs = round(total_sec / 3600.0, 1)

        raw_gaps = find_recording_gaps(segments, window_start, window_end, min_gap_seconds=threshold_sec)
        gap_intervals = get_scheduled_continuous_gaps(
            raw_gaps, intervals_by_mode, threshold_sec
        )

        cam_gaps = [
            build_gap_record(
                start,
                end,
                index + 1,
                ongoing=end == window_end,
                display_timezone=device_timezone
            )
            for index, (start, end) in enumerate(gap_intervals)
        ]

        time_since_latest = (now - latest).total_seconds()
        is_recording_now = (
            not future_seconds and is_cam_online and (
                "MOTION" in current_schedule_modes
                or (
                    "CMR" in current_schedule_modes
                    and time_since_latest <= RECORDING_STALE_AFTER_SECONDS
                )
            )
        )
        current_outage = None
        if (
            (schedule_known or not is_cam_online)
            and
            not future_seconds
            and not is_motion_only
            and time_since_latest > threshold_sec
        ):
            outage_reason = (
                "Camera is offline; recording unavailable"
                if not is_cam_online else "Recording stopped; no recent footage"
            )
            current_outage = build_gap_record(
                latest,
                now,
                len(cam_gaps) + 1,
                reason=outage_reason,
                ongoing=True,
                display_timezone=device_timezone
            )
            if not cam_gaps or not cam_gaps[-1].get("ongoing"):
                cam_gaps.append(current_outage)
                gap_intervals.append((latest, now))

        retention_range = (
            f"{earliest.astimezone(device_timezone).strftime('%d-%b-%Y')} to "
            f"{latest.astimezone(device_timezone).strftime('%d-%b-%Y')}"
        )
        record_item = {
            "channel_id": cid,
            "channel": f"CH-{cid:02d}",
            "name": ch_info.get("name", f"Camera {cid}"),
            "ip": ch_info.get("ip", "N/A"),
            "online_status": "ONLINE" if is_cam_online else "OFFLINE",
            "audio_status": ch_info.get("audio_status", "UNKNOWN"),
            "audio_status_source": ch_info.get("audio_status_source", "UNVERIFIED"),
            "recording_state": (
                "TIME_UNCERTAIN" if is_cam_online and not schedule_known else
                "MOTION_SCHEDULE" if is_cam_online and is_motion_only else
                "SCHEDULED_OFF" if is_cam_online and not intervals_by_mode and schedule_modes else
                "ACTIVE" if is_recording_now else
                "STOPPED"
            ),
            "recording_schedule_mode": schedule_mode,
            "is_recording_now": is_recording_now,
            "retention_range": retention_range,
            "retention_earliest": earliest.astimezone(device_timezone).strftime('%d-%b-%Y %I:%M %p'),
            "retention_latest": latest.astimezone(device_timezone).strftime('%d-%b-%Y %I:%M %p'),
            "total_hours": total_hrs,
            "segments_count": len(segments),
            "gaps_count": len(cam_gaps),
            "gaps": cam_gaps,
            "current_outage": current_outage,
            "timeline_blocks": build_timeline_blocks(segments, gap_intervals, window_start, window_end),
            "time_warning": time_warning,
        }

        if future_seconds:
            if is_cam_online:
                record_item["recording_state"] = "TIME_UNCERTAIN"
                time_issue_list.append(record_item)
            else:
                record_item["recording_state"] = "STOPPED"
                record_item["reason"] = "Camera is OFFLINE (No signal)"
                stopped_list.append(record_item)
            continue

        if not schedule_known and is_cam_online:
            record_item["reason"] = time_warning
            time_issue_list.append(record_item)
            continue

        has_gaps = len(cam_gaps) > 0
        if not is_cam_online:
            record_item["reason"] = "Camera is OFFLINE (No signal)"
            stopped_list.append(record_item)
        elif is_motion_only:
            continuous_list.append(record_item)
        elif not is_recording_now:
            record_item["reason"] = "Recording stopped"
            stopped_list.append(record_item)
        elif has_gaps:
            gaps_detected_list.append(record_item)
        else:
            continuous_list.append(record_item)

    motion_count = sum(
        1 for camera in continuous_list
        if camera.get("recording_state") == "MOTION_SCHEDULE"
    )
    return {
        "unit_name": conf["name"],
        "unit_ip": matched_ip,
        "audited_at": now.astimezone(device_timezone).strftime("%d-%b-%Y %I:%M:%S %p"),
        "scanned_count": len(all_channel_ids),
        "gaps_found_count": len(gaps_detected_list),
        "continuous_count": len(continuous_list) - motion_count,
        "motion_count": motion_count,
        "stopped_count": len(stopped_list),
        "time_issue_count": len(time_issue_list),
        "max_future_minutes": max(
            (seconds + 59) // 60 for seconds in future_seconds_by_channel.values()
        ) if future_seconds_by_channel else 0,
        "gaps_list": gaps_detected_list,
        "continuous_list": continuous_list,
        "stopped_list": stopped_list,
        "time_issue_list": time_issue_list,
        "audio_status_warning": status_data.get("audio_status_warning")
    }
