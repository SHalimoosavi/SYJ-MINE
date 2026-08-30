#!/usr/bin/env python3
import argparse, os, time
from config import load_config, execution_authorized
from lease_manager import NetworkLeaseAuthority, FencedLeaseAdapter
from node_supervisor import (
    NodeSupervisor,
    NodeState,
    HeartbeatServer,
    HeartbeatClient,
    ControlServer,
)
from randomx_worker import NativeRandomXBackend, RandomXWorker, verify_pinned_artifact
from miner_engine import MiningEngine
from stratum_client import StratumClient


def build_engine(cfg, mode, lease, authorized=False):
    if not (authorized or execution_authorized(cfg)):
        raise PermissionError("MINING_EXECUTION_NOT_AUTHORIZED")
    if cfg.get("randomx_artifact"):
        verify_pinned_artifact(cfg["randomx_artifact"])
    owner = "pc" if mode == "pc" else "termux"
    worker = RandomXWorker(
        NativeRandomXBackend(
            cfg.get("randomx_library") or None,
            flags=cfg.get("randomx_flags"),
            full_dataset=cfg.get("randomx_full_dataset", True),
        )
    )
    client = StratumClient(cfg["pool_url"], cfg["wallet_address"], cfg["worker_name"])
    engine = MiningEngine(
        mode=mode,
        pc_threads=cfg["pc_threads"],
        termux_threads=cfg["termux_threads"],
        execution_policy_authorized=True,
        stratum_client=client,
        randomx_worker=worker,
        lease_checker=lambda: lease.snapshot()[0] == owner,
        fencing_token_provider=(lambda: lease.fencing_token(owner))
        if hasattr(lease, "fencing_token")
        else None,
    )
    client.on_job = engine.push_stratum_job
    return engine, client


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--role", choices=["primary", "fallback"], required=True)
    p.add_argument("--config", default="config.json")
    p.add_argument("--authorize-mining", action="store_true")
    a = p.parse_args()
    cfg = load_config(a.config)
    authority = NetworkLeaseAuthority(
        cfg["lease_authority_host"], cfg["lease_authority_port"], cfg["psk_secret"]
    )
    lease = FencedLeaseAdapter(authority)
    if a.role == "primary":
        s = NodeSupervisor(
            "pc", "primary", heartbeat_timeout=cfg.get("heartbeat_timeout", 30), lease=lease
        )
        hb = HeartbeatServer(s, cfg["psk_secret"], port=cfg["heartbeat_port"])
        hb.start()
        ctl = None
        engine = client = None
        try:
            if a.authorize_mining:
                engine, client = build_engine(cfg, "pc", lease, a.authorize_mining)
                s.engine = engine
                engine.start()
            ctl = ControlServer(s, cfg["psk_secret"], port=cfg["control_port"], engine=engine)
            ctl.start()
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            if ctl:
                ctl.stop()
            hb.stop()
            if client:
                client.stop()
            if engine:
                engine.stop()
    else:
        s = NodeSupervisor(
            "termux", "fallback", heartbeat_timeout=cfg.get("heartbeat_timeout", 30), lease=lease
        )
        hb = HeartbeatClient(
            s, cfg["psk_secret"], cfg["lease_authority_host"], cfg["heartbeat_port"]
        )
        engine = client = None
        try:
            while True:
                hb.poll_once()
                if (
                    s.tick() == NodeState.FALLBACK_ACTIVE
                    and engine is None
                    and (a.authorize_mining or execution_authorized(cfg))
                ):
                    engine, client = build_engine(cfg, "termux", lease, a.authorize_mining)
                    s.engine = engine
                    engine.start()
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            if client:
                client.stop()
            if engine:
                engine.stop()


if __name__ == "__main__":
    main()
