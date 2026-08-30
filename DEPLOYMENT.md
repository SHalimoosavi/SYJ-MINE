# SYJ-Mining-Platform v0.10.0 Deployment

## GA baseline

This deployment guide applies to the v0.10.0 General Availability release. For operator procedures, authentication, WebSocket telemetry, and Termux RandomX configuration, use [`OPERATOR_GUIDE.md`](OPERATOR_GUIDE.md).

# SYJ-Mining-Platform v0.9.0-RC1 Deployment

## PC / Termux verification

```bash
python -m compileall -q .
pytest -q
rm -rf __pycache__ tests/__pycache__ .pytest_cache
find . -type f -name '*.pyc' -delete
find . -type d \( -name __pycache__ -o -name .pytest_cache \) -print
find . -type f -name '*.pyc' -print
cat VERSION.txt
```

The expected regression baseline is 119 passing tests plus the dedicated v0.9.0-RC1 integration tests.

## Security

Live mining remains explicitly opt-in. `EXECUTION_POLICY_AUTHORIZED` is false by default. Fleet mutation commands require HMAC-SHA256 authentication, a valid timestamp/nonce, authorization, and active lease ownership.

## Metrics

`MetricsServer` exposes `/metrics` (Prometheus), `/metrics.json` (JSON), and `/health`.

## Pool failover

`StratumPoolHarness` accepts prioritized `PoolEndpoint` values and uses exponential reconnect backoff. `stratum+ssl://` connections require certificate verification and hostname/SNI validation. Keepalive pings are rejected as healthy unless a pong/response arrives within the configured timeout.
