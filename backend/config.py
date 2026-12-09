# backend/config.py
import os
from dotenv import load_dotenv

load_dotenv()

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
        "password": os.getenv("NVR_PASSWORD_UNIT_A_2", "")
    },
}

SAFETY_SETTINGS = {
    "timeout_sec": 4.0,
    "max_retries": 1,
    "default_port": 80
}
