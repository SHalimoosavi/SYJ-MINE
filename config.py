#!/usr/bin/env python3
from __future__ import annotations
import json
import os
from pathlib import Path

VERSION="0.11.0-RC2"

DEFAULTS = {
    "version": VERSION,
    "pool_url": "",
    "wallet_address": "",
    "worker_name": "syj",
    "pc_threads": 4,
    "termux_threads": 2,
    "psk_secret": "",
    "tls_enabled": False,
    "execution_policy_authorized":False,
    "randomx_library": "",
    "randomx_full_dataset": True,
    "randomx_artifact": "",
    "lease_authority_host": "127.0.0.1",
    "lease_authority_port": 8770,
    "heartbeat_port": 8765,
    "control_port": 8766,
    "metrics_host": "127.0.0.1",
    "metrics_port": 9100,
    "metrics_path": "/metrics",
    "pool_urls": [],
    "pool_reconnect_initial": 1.0,
    "pool_reconnect_max": 30.0,
    "stratum_keepalive_interval": 30.0,
    "stratum_pong_timeout": 10.0,
    "fleet_host": "127.0.0.1",
    "fleet_port": 8767,
    "fleet_max_clock_skew": 60.0,
}


def validate_config(data, require_mining=False):
    if not isinstance(data, dict):
        raise ValueError("config.json must contain an object")
    for k in (
        "pc_threads",
        "termux_threads",
        "lease_authority_port",
        "heartbeat_port",
        "control_port",
    ):
        if not isinstance(data.get(k), int) or isinstance(data.get(k), bool):
            raise ValueError(f"{k} must be an integer")
    if not 1 <= data["pc_threads"] <= 8:
        raise ValueError("pc_threads must be 1..8")
    if data["termux_threads"] != 2:
        raise ValueError("termux_threads must be 2")
    for k in ("tls_enabled", "execution_policy_authorized", "randomx_full_dataset"):
        if not isinstance(data.get(k), bool):
            raise ValueError(f"{k} must be boolean")
    for k in (
        "pool_url",
        "wallet_address",
        "worker_name",
        "psk_secret",
        "randomx_library",
        "randomx_artifact",
        "metrics_host",
        "metrics_path",
        "fleet_host",
    ):
        if not isinstance(data.get(k), str):
            raise ValueError(f"{k} must be a string")
    if require_mining:
        if not data["execution_policy_authorized"]:
            raise PermissionError("MINING_EXECUTION_NOT_AUTHORIZED")
        if not data["pool_url"] or not data["wallet_address"]:
            raise ValueError("pool_url and wallet_address are required")
        if not data["psk_secret"]:
            raise ValueError("psk_secret is required for live control")
    return data


def load_config(path="config.json", require_mining=False):
    p = Path(path)
    data = dict(DEFAULTS)
    if p.exists():
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("config.json must contain an object")
        data.update(raw)
    # Deployment environment is the final override so PC and Termux can share
    # one config file while selecting platform-specific native RandomX settings.
    if os.getenv("SYJ_RANDOMX_LIBRARY"):
        data["randomx_library"] = os.environ["SYJ_RANDOMX_LIBRARY"]
    if os.getenv("SYJ_AUTH_SECRET"):
        data["psk_secret"] = os.environ["SYJ_AUTH_SECRET"]
    flags = os.getenv("SYJ_RANDOMX_FLAGS")
    if flags is not None and flags.strip():
        try:
            data["randomx_flags"] = int(flags, 0)
        except ValueError:
            raise ValueError("SYJ_RANDOMX_FLAGS must be an integer")
    return validate_config(data, require_mining=require_mining)


def execution_authorized(cfg):
    return cfg.get("execution_policy_authorized") is True
