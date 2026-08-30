from pathlib import Path
import json
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def test_version_file_is_rc2():
    assert (ROOT / "VERSION.txt").read_text().strip() == "0.11.0-RC2"


def test_config_version_is_rc2():
    assert 'VERSION="0.11.0-RC2"' in (ROOT / "config.py").read_text()


def test_web_health_versions_are_rc2():
    from web_api import WebAPI

    health = WebAPI().get("/api/v1/health")
    assert health["version"] == "0.11.0-RC2"
    assert health["control_plane_version"] == "0.11.0-RC2"


def test_static_bundle_exists():
    assert (ROOT / "docs" / "index.html").is_file()
    assert (ROOT / "docs" / "app.js").is_file()
    assert (ROOT / "docs" / "style.css").is_file()


def test_static_bundle_is_zero_dependency():
    html = (ROOT / "docs" / "index.html").read_text()
    assert '<link rel="stylesheet" href="./style.css">' in html
    assert '<script src="./app.js"></script>' in html
    assert "cdn." not in html
    assert "unpkg.com" not in html


def test_pages_workflow_targets_docs():
    text = (ROOT / ".github/workflows/pages.yml").read_text()
    assert "path: docs" in text
    assert "actions/deploy-pages@v4" in text


def test_ci_matrix_covers_python_310_to_314():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    for version in ("3.10", "3.11", "3.12", "3.13", "3.14"):
        assert f'"{version}"' in text


def test_fail_closed_default():
    text = (ROOT / "config.py").read_text()
    assert '"execution_policy_authorized":False' in text


def test_randomx_termux_contract():
    text = (ROOT / "config.py").read_text()
    assert "SYJ_RANDOMX_LIBRARY" in text
    assert "SYJ_RANDOMX_FLAGS" in text


def test_operator_secret_environment_contract():
    assert "SYJ_AUTH_SECRET" in (ROOT / "config.py").read_text()


def test_archive_hygiene_policy():
    ignore = (ROOT / ".gitignore").read_text()
    assert "__pycache__/" in ignore
    assert ".pytest_cache/" in ignore
    assert "*.py[cod]" in ignore
    assert ".env" in ignore


def test_manifest_declares_baseline():
    data = json.loads((ROOT / "RELEASE_MANIFEST_v0.11.0-RC2.json").read_text())
    assert data["baseline"] == "0.10.0"
