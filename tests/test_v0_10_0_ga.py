import inspect
from pathlib import Path

from control_plane_adapter import ControlPlaneAdapter
from miner_engine import MiningEngine
from web_api import WebAPI
from config import VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_ga_version_metadata_is_normalized():
    assert VERSION == "0.11.0-RC2"
    assert (ROOT / "VERSION.txt").read_text().strip() == "0.11.0-RC2"
    assert (ROOT / "RELEASE_VERSION.txt").read_text().strip() == "0.11.0-RC2"
    health = WebAPI().get("/api/v1/health")
    assert health["version"] == "0.11.0-RC2"
    assert health["control_plane_version"] == "0.11.0-RC2"
    manifest = (ROOT / "RELEASE_MANIFEST.txt").read_text()
    assert (
        "Release: 0.11.0-RC2" in manifest
        and "Status: Production Deployment / GitHub Pages Release Candidate" in manifest
    )


def test_ga_mining_engine_constructor_contract():
    sig = inspect.signature(MiningEngine.__init__)
    params = sig.parameters
    for name in (
        "mode",
        "pc_threads",
        "termux_threads",
        "telemetry_interval",
        "execution_policy_authorized",
    ):
        assert name in params
    engine = MiningEngine(
        mode="pc",
        pc_threads=4,
        termux_threads=2,
        telemetry_interval=1.0,
        execution_policy_authorized=False,
    )
    assert engine.execution_policy_authorized is False
    engine.stop()


def test_ga_webapi_controlplane_adapter_contract():
    wsig = inspect.signature(WebAPI.__init__).parameters
    asig = inspect.signature(ControlPlaneAdapter.__init__).parameters
    for name in (
        "engine",
        "stratum_client",
        "lease",
        "fleet_controller",
        "authenticator",
        "execution_authorized",
    ):
        assert name in wsig
    for name in ("engine", "stratum_client", "lease", "power_collector", "fleet_controller"):
        assert name in asig
    api = WebAPI()
    assert isinstance(api.adapter, ControlPlaneAdapter)


def test_ga_operator_guide_covers_required_operations():
    text = (ROOT / "OPERATOR_GUIDE.md").read_text().lower()
    required = [
        "--web",
        "--web-port",
        "--authorize-mining",
        "hmac-sha256",
        "x-syj-request",
        "x-syj-hmac",
        "websocket",
        "telemetry",
        "syj_randomx_library",
        "syj_randomx_flags=0",
        "termux",
    ]
    for term in required:
        assert term in text


def test_ga_release_manifest_declares_archive_hygiene():
    text = (ROOT / "RELEASE_MANIFEST.txt").read_text()
    assert "SYJ-Mining-Platform-v0.11.0-RC2/" in text
    assert "__pycache__" in text and ".pytest_cache" in text and "*.pyc" in text


def test_ga_websocket_schema_is_versioned():
    source = (ROOT / "web_server.py").read_text()
    assert '"type": "hello", "version": "0.11.0-RC2"' in source
    assert '"type": "telemetry"' in source


def test_ga_fail_closed_default_is_preserved():
    assert (
        MiningEngine(mode="pc", pc_threads=4, termux_threads=2).execution_policy_authorized is False
    )
    assert WebAPI().get("/api/v1/control/policy")["fail_closed"] is True
