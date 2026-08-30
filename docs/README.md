# SYJ Mining Control Plane — GitHub Pages

This directory is a zero-dependency static operator dashboard for SYJ-Mining-Platform v0.11.0-RC1.

## Deploy

GitHub Actions publishes `docs/` using `.github/workflows/pages.yml`.

## Security

The page never grants execution authority. The node remains authoritative and fail-closed. Browser HMAC signing uses WebCrypto. Endpoint and secret persistence is opt-in via localStorage; do not enable it on shared/public devices.

For control operations, prefer HTTPS/WSS and a trusted network boundary.
