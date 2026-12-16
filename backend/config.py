# backend/config.py
import os
from dotenv import load_dotenv

load_dotenv()

APP_LOGIN_USERNAME = os.getenv("APP_LOGIN_USERNAME", "")
APP_LOGIN_PASSWORD = os.getenv("APP_LOGIN_PASSWORD", "")
APP_ALLOWED_ORIGINS = {
    "http://localhost:3003",
    "http://127.0.0.1:3003",
}
APP_ALLOWED_ORIGINS.update(
    origin.strip().rstrip("/")
    for origin in os.getenv("APP_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
)
APP_COOKIE_SECURE = os.getenv("APP_COOKIE_SECURE", "false").strip().lower() in {
    "1", "true", "yes"
}

# Dictionary mapping for all NVR units in company
UNITS_CONFIG = {
    "192.168.19.10": {
        "name": "Unit-h",
        "group": "Unit-H",
        "short_ip": "19.10",
        "aliases": ["19.10", "192.168.19.10", "unit-h", "h"],
        "username": os.getenv("NVR_USERNAME_UNIT_H", "admin"),
        "password": os.getenv("NVR_PASSWORD_UNIT_H", "")
    },
    "192.168.10.201": {
        "name": "Unit-A-1",
        "group": "Unit-A",
        "short_ip": "10.201",
        "aliases": ["10.201", "192.168.10.201", "unit-a-1", "a1"],
        "username": os.getenv("NVR_USERNAME_UNIT_A_1", "admin"),
        "password": os.getenv("NVR_PASSWORD_UNIT_A_1", "")
    },
    "192.168.10.200": {
        "name": "Unit-A-2",
        "group": "Unit-A",
        "short_ip": "10.200",
        "aliases": ["10.200", "192.168.10.200", "unit-a-2", "a2"],
        "username": os.getenv("NVR_USERNAME_UNIT_A_2", "admin"),
        "password": os.getenv("NVR_PASSWORD_UNIT_A_2", ""),
        # Camera 5 is user-confirmed video-only; the NVR audio flag was unreliable.
        "audio_presence_overrides": {
            5: False
        }
    },
    "192.168.16.10": {
        "name": "Unit-B-1",
        "group": "Unit-B1",
        "short_ip": "16.10",
        "aliases": ["16.10", "192.168.16.10", "unit-b-1", "b1"],
        "username": os.getenv("NVR_USERNAME_UNIT_B_1", "admin"),
        "password": os.getenv("NVR_PASSWORD_UNIT_B_1", "")
    },
    "192.168.16.11": {
            "name": "Unit-B-2",
            "group": "Unit-B2",
            "short_ip": "16.11",
            "aliases": ["16.11", "192.168.16.11", "unit-b-2", "b2"],
            "username": os.getenv("NVR_USERNAME_UNIT_B_2", "admin"),
            "password": os.getenv("NVR_PASSWORD_UNIT_B_2", "")
    },
    "192.168.11.130": {
                "name": "Unit-B-3",
                "group": "Unit-B3",
                "short_ip": "11.130",
                "aliases": ["11.130", "192.168.11.130", "unit-b-3", "b3"],
                "username": os.getenv("NVR_USERNAME_UNIT_B_3", "admin"),
                "password": os.getenv("NVR_PASSWORD_UNIT_B_3", "")
    },
    "192.168.11.129": {
                    "name": "Unit-B-4",
                    "group": "Unit-B4",
                    "short_ip": "11.129",
                    "aliases": ["11.129", "192.168.11.129", "unit-b-4", "b4"],
                    "username": os.getenv("NVR_USERNAME_UNIT_B_4", "admin"),
                    "password": os.getenv("NVR_PASSWORD_UNIT_B_4", "")
    },"192.168.33.10": {
                        "name": "Unit-I",
                        "group": "Unit-I",
                        "short_ip": "33.10",
                        "aliases": ["33.10", "192.168.33.10", "unit-i", "i"],
                        "username": os.getenv("NVR_USERNAME_UNIT_I", "admin"),
                        "password": os.getenv("NVR_PASSWORD_UNIT_I", "")
        },
}

SAFETY_SETTINGS = {
    "timeout_sec": 4.0,
    "max_retries": 1,
    "default_port": 80
}
