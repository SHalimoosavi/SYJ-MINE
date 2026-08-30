#!/usr/bin/env python3
import argparse, json, os, time, asyncio
from web_api import WebAPI
from config import load_config, execution_authorized
from miner_engine import MiningEngine
from node_supervisor import NodeSupervisor, ControlClient, Lease
from randomx_worker import NativeRandomXBackend, RandomXWorker, verify_pinned_artifact
from stratum_client import StratumClient
from fleet_protocol import FleetController
from api_auth import APIAuthenticator
from power_collector import PowerCollector


def build_live_engine(cfg, authorize=False, mode="pc", lease=None):
    if not (authorize or execution_authorized(cfg)):
        raise PermissionError(
            "MINING_EXECUTION_NOT_AUTHORIZED: use --authorize-mining or config execution_policy_authorized=true"
        )
    if not cfg["pool_url"] or not cfg["wallet_address"] or not cfg["psk_secret"]:
        raise ValueError("pool_url, wallet_address and psk_secret are required")
    if cfg.get("tls_enabled") != cfg["pool_url"].startswith("stratum+ssl://"):
        raise ValueError("tls_enabled and pool_url scheme disagree")
    if cfg.get("randomx_artifact"):
        verify_pinned_artifact(cfg["randomx_artifact"])
    native = NativeRandomXBackend(
        cfg.get("randomx_library") or None,
        flags=cfg.get("randomx_flags"),
        full_dataset=cfg.get("randomx_full_dataset", True),
    )
    worker = RandomXWorker(native)
    client = StratumClient(cfg["pool_url"], cfg["wallet_address"], cfg["worker_name"])
    lease = lease or Lease()
    owner = "pc" if mode == "pc" else "termux"
    supervisor = NodeSupervisor(
        owner,
        "primary" if mode == "pc" else "fallback",
        heartbeat_timeout=cfg.get("heartbeat_timeout", 30),
        lease=lease,
    )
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
    supervisor.engine = engine
    client.on_job = engine.push_stratum_job
    return engine, client, supervisor


def build_web_api(cfg, authorize=False, mode="pc"):
    """Build an embedded web control plane attached to real subsystems.

    Without explicit authorization, the returned API is read-only standby. With
    authorization, it constructs the live engine but does not start mining until
    an authenticated operator invokes miner.start through FleetController.
    """
    from web_api import WebAPI

    if not (authorize or execution_authorized(cfg)):
        return WebAPI()
    engine, client, supervisor = build_live_engine(cfg, authorize=authorize, mode=mode)
    controller = FleetController(
        supervisor.node_id, supervisor.lease, engine=engine, execution_authorized=True
    )
    auth = APIAuthenticator(cfg["psk_secret"])
    api = WebAPI(
        engine=engine,
        stratum_client=client,
        lease=supervisor.lease,
        power_collector=PowerCollector(),
        node_id=supervisor.node_id,
        fleet_controller=controller,
        execution_authorized=True,
        authenticator=auth,
    )
    # Keep the adapter/controller graph explicit and shared.
    api.adapter.fleet_controller = controller
    return api, engine, client, supervisor


def main():
    p = argparse.ArgumentParser(prog="syj-miner")
    p.add_argument("--config", default="config.json")
    p.add_argument("--web", action="store_true", help="serve the local web control plane")
    p.add_argument("--web-host", default=os.getenv("SYJ_WEB_HOST", "127.0.0.1"))
    p.add_argument("--web-port", type=int, default=int(os.getenv("SYJ_WEB_PORT", "8080")))
    p.add_argument("--authorize-mining", action="store_true")
    p.add_argument("--mode", choices=["pc", "termux"], default="pc")
    sub = p.add_subparsers(dest="cmd", required=False)
    sub.add_parser("status")
    st = sub.add_parser("start")
    st.add_argument("--authorize-mining", action="store_true")
    st.add_argument("--mode", choices=["pc", "termux"], default="pc")
    sub.add_parser("resume")
    sub.add_parser("stop")
    sub.add_parser("pause")
    a = p.parse_args()
    if a.web:
        cfg = load_config(a.config)
        from web_server import WebServer

        built = build_web_api(cfg, authorize=a.authorize_mining, mode=a.mode)
        if isinstance(built, WebAPI):
            api, engine, client, supervisor = built, None, None, None
        else:
            api, engine, client, supervisor = built

        async def _web():
            server = WebServer(api, a.web_host, a.web_port)
            port = await server.start()
            print(f"SYJ Web Control Plane v0.11.0-RC2: http://{a.web_host}:{port}", flush=True)
            try:
                await server.serve_forever()
            finally:
                await server.stop()

        try:
            asyncio.run(_web())
        except KeyboardInterrupt:
            pass
        finally:
            if client is not None:
                client.stop()
            if engine is not None:
                engine.stop()
        return
    if not a.cmd:
        p.error("a command or --web is required")
    cfg = load_config(a.config)
    if a.cmd == "status":
        print(
            json.dumps(
                {
                    "build": "v0.11.0-RC2",
                    "execution_policy_authorized": execution_authorized(cfg),
                    "pool_configured": bool(cfg["pool_url"]),
                    "randomx_library_configured": bool(cfg.get("randomx_library")),
                    "lease_authority": f"{cfg['lease_authority_host']}:{cfg['lease_authority_port']}",
                },
                indent=2,
            )
        )
        return
    if a.cmd == "start":
        e, c, s = build_live_engine(cfg, a.authorize_mining, a.mode)
        try:
            if not e.start():
                raise SystemExit(e.error or "ENGINE_START_FAILED")
            print("SYJ v0.11.0-RC2 LIVE MINING STARTED")
            print(json.dumps(e.snapshot().__dict__, indent=2))
            while e.state.value in ("INITIALIZING", "MINING", "PAUSED"):
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            c.stop()
            e.stop()
        return
    if a.cmd == "resume":
        if not cfg["psk_secret"]:
            raise SystemExit("psk_secret required")
        pc = NodeSupervisor("pc", "primary")
        msg = pc.notify_resume()
        ack = ControlClient(
            cfg["lease_authority_host"], cfg["control_port"], cfg["psk_secret"]
        ).send_handoff(msg)
        print(json.dumps(ack, indent=2))
        return
    print(f"{a.cmd}: deployment control is provided by syj-node")


if __name__ == "__main__":
    main()
