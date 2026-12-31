"""HTTP behaviour of the public demo's admission control (POST /api/validate).

Contract:
- 429 (with Retry-After) when one client has used its own allowance; 503 (with Retry-After)
  when the service-wide allowance or the concurrent-analysis cap is spent; the two bodies
  differ and say nothing about the implementation;
- the client is told apart only by the X-Forwarded-For entry a configured number of trusted
  proxies added (MDV_TRUSTED_PROXY_HOPS); by default no header is believed, there is no
  per-client limit, and only the global limit applies;
- cost is by SQL size, so a 64 KiB request spends sixteen times a small one;
- the pages, assets and /api/health are not limited; the desktop application is not limited;
- a failing limiter refuses the expensive route (503) and never leaves a concurrency slot
  held; neither does an error inside the analysis;
- unusable limit settings stop the server from starting.

Verification level: FastAPI TestClient with a replaced clock; no real proxy or process.
"""

from __future__ import annotations

import importlib
import logging

import pytest
from fastapi.testclient import TestClient

import backend.main as backend_main
from backend import rate_limit

HOST = "demo.example.com"
SQL = "SELECT id FROM orders WHERE id = 1;"
LIMIT_ENV = ("MDV_PUBLIC_DEMO", "MDV_ALLOWED_HOSTS", "CORS_ALLOW_ORIGINS", "RENDER",
             "MDV_TRUSTED_PROXY_HOPS", "MDV_LIMIT_GLOBAL_RATE", "MDV_LIMIT_GLOBAL_BURST",
             "MDV_LIMIT_CLIENT_RATE", "MDV_LIMIT_CLIENT_BURST")


def _reload(monkeypatch, **env):
    for name in LIMIT_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    importlib.reload(backend_main)


class Clock:
    def __init__(self):
        self.now = 5000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def no_release_lookup(monkeypatch):
    """The demo homepage asks GitHub for the latest release; these tests never do."""
    monkeypatch.setenv("MDV_UPDATE_CHECK", "off")


@pytest.fixture(autouse=True)
def restore_local(monkeypatch):
    yield
    for name in LIMIT_ENV:
        monkeypatch.delenv(name, raising=False)
    importlib.reload(backend_main)


def demo(monkeypatch, **env):
    """A public-demo client whose limiter runs on a clock the test controls."""
    _reload(monkeypatch, MDV_PUBLIC_DEMO="1", MDV_ALLOWED_HOSTS=HOST, **env)
    clock = Clock()
    # Same settings the server read, on the test clock.
    old = backend_main._public_limiter
    backend_main._public_limiter = rate_limit.Limiter(
        global_rate=old._global.rate, global_burst=old._global.capacity,
        client_rate=old._client_rate, client_burst=old._client_burst, clock=clock)
    return TestClient(backend_main.app, base_url=f"https://{HOST}"), clock


def validate(client, sql=SQL, ip=None, **extra_headers):
    headers = dict(extra_headers)
    if ip is not None:
        headers["X-Forwarded-For"] = ip
    return client.post("/api/validate", json={"sql": sql}, headers=headers)


# ------------------------------------------------------------------ per-client limit (429)

def test_a_client_gets_its_burst_then_429_with_retry_after(monkeypatch):
    client, clock = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    for i in range(16):  # below, then at, the allowance
        assert validate(client, ip="203.0.113.9").status_code == 200, i
    response = validate(client, ip="203.0.113.9")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "4"  # one token at 0.25 per second
    assert response.json() == {"error": "rate_limited", "retry_after_seconds": 4}
    clock.now += 4
    assert validate(client, ip="203.0.113.9").status_code == 200


def test_clients_behind_the_proxy_have_independent_allowances(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="1000",
                     MDV_LIMIT_GLOBAL_RATE="1000")
    for _ in range(16):
        validate(client, ip="203.0.113.9")
    assert validate(client, ip="203.0.113.9").status_code == 429
    assert validate(client, ip="203.0.113.10").status_code == 200


def test_a_forged_leftmost_entry_does_not_buy_a_fresh_allowance(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="1000",
                     MDV_LIMIT_GLOBAL_RATE="1000")
    for i in range(16):
        validate(client, ip=f"10.9.{i}.1, 203.0.113.9")  # the proxy's entry is the last
    assert validate(client, ip="10.9.99.1, 203.0.113.9").status_code == 429


def test_duplicate_forwarded_headers_are_combined(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="1000",
                     MDV_LIMIT_GLOBAL_RATE="1000")
    for i in range(16):
        client.post("/api/validate", json={"sql": SQL},
                    headers=[("X-Forwarded-For", f"10.9.{i}.1"), ("X-Forwarded-For", "203.0.113.9")])
    response = client.post("/api/validate", json={"sql": SQL},
                           headers=[("X-Forwarded-For", "10.9.200.1"), ("X-Forwarded-For", "203.0.113.9")])
    assert response.status_code == 429


@pytest.mark.parametrize("value", ["garbage", "", "203.0.113.9:80", "999.1.1.1"])
def test_an_unreadable_forwarded_value_gets_no_per_client_bucket(monkeypatch, value):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="1000",
                     MDV_LIMIT_GLOBAL_RATE="1000")
    # No identity means no per-client limit: only the (here generous) global one applies.
    assert all(validate(client, ip=value).status_code == 200 for _ in range(40))
    assert backend_main._public_limiter.client_count() == 0


def test_ipv4_mapped_and_spelling_variants_share_one_allowance(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="1000",
                     MDV_LIMIT_GLOBAL_RATE="1000")
    spellings = ["203.0.113.9", "::ffff:203.0.113.9", "::FFFF:cb00:7109"] * 6
    codes = [validate(client, ip=ip).status_code for ip in spellings]
    assert codes[:16] == [200] * 16 and codes[16:] == [429, 429]
    assert backend_main._public_limiter.client_count() == 1


# ------------------------------------------------------------------ default: global only (503)

def test_by_default_no_forwarded_header_is_believed(monkeypatch):
    client, clock = demo(monkeypatch)  # MDV_TRUSTED_PROXY_HOPS unset
    for i in range(24):  # the whole global burst, whoever the clients claim to be
        assert validate(client, ip=f"198.51.100.{i}").status_code == 200, i
    response = validate(client, ip="198.51.100.200")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert response.json() == {"error": "server_busy"}
    assert backend_main._public_limiter.client_count() == 0
    clock.now += 1
    assert validate(client, ip="198.51.100.201").status_code == 200


def test_the_global_limit_is_503_not_429_and_the_bodies_differ(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="16",
                     MDV_LIMIT_CLIENT_BURST="16")
    for _ in range(16):
        validate(client, ip="203.0.113.9")
    client_limited = validate(client, ip="203.0.113.9")
    service_limited = validate(client, ip="203.0.113.77")
    assert (client_limited.status_code, service_limited.status_code) == (429, 503)
    assert client_limited.json() != service_limited.json()


# ------------------------------------------------------------------ cost by size

def test_a_64_kib_request_spends_sixteen_times_a_small_one(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    big = "SELECT 1 /* " + "x" * (backend_main.MAX_SQL_BYTES - 20) + " */;"
    assert len(big.encode()) <= backend_main.MAX_SQL_BYTES
    assert validate(client, big, ip="203.0.113.9").status_code == 200  # fits the burst
    assert validate(client, SQL, ip="203.0.113.9").status_code == 429
    assert validate(client, SQL, ip="203.0.113.10").status_code == 200  # others unaffected


def test_oversized_sql_is_charged_the_most_not_refused_for_free(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    too_big = "SELECT 1 /* " + "x" * (backend_main.MAX_SQL_BYTES + 100) + " */;"
    first = validate(client, too_big, ip="203.0.113.9")
    assert first.status_code == 200 and first.json() == {"error": "request_too_large"}
    assert validate(client, too_big, ip="203.0.113.9").status_code == 429


def test_malformed_and_repeated_requests_spend_allowance(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    codes = [validate(client, "SELEC ((( ;;; ", ip="203.0.113.9").status_code for _ in range(20)]
    assert codes.count(200) == 16 and codes.count(429) == 4


# ------------------------------------------------------------------ what is not limited

def test_pages_assets_and_health_stay_available_while_validation_is_limited(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1", MDV_LIMIT_GLOBAL_BURST="16")
    for _ in range(40):
        validate(client, ip="203.0.113.9")
    assert validate(client, ip="203.0.113.9").status_code in (429, 503)
    for path in ("/", "/demo", "/api/health"):
        assert client.get(path).status_code == 200, path
    assert client.get("/api/health").json() == {"status": "ok"}


def test_other_routes_are_still_not_found_and_not_charged(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    for _ in range(30):
        assert client.post("/api/connections/test", json={}).status_code == 404
    assert validate(client, ip="203.0.113.9").status_code == 200


def test_the_desktop_application_is_not_limited(monkeypatch):
    _reload(monkeypatch)
    local = TestClient(backend_main.app, base_url="http://127.0.0.1:8420")
    assert all(local.post("/api/validate", json={"sql": SQL}).status_code == 200 for _ in range(60))


# ------------------------------------------------------------------ slots and failures

def free_slots():
    taken = 0
    while backend_main._public_validations.acquire(blocking=False):
        taken += 1
    for _ in range(taken):
        backend_main._public_validations.release()
    return taken


def test_a_failing_limiter_refuses_the_expensive_route_and_holds_no_slot(monkeypatch):
    client, _ = demo(monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError("limiter state is gone")

    monkeypatch.setattr(backend_main._public_limiter, "admit", broken)
    response = validate(client)
    assert response.status_code == 503 and response.json() == {"error": "server_busy"}
    assert "retry-after" in response.headers
    assert "limiter state" not in response.text
    assert free_slots() == backend_main.PUBLIC_MAX_CONCURRENT_VALIDATIONS
    assert backend_main._public_stats.counts["limiter_errors"] == 1
    assert client.get("/api/health").status_code == 200  # unrelated routes carry on


def test_an_error_during_analysis_releases_the_slot(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    crashing = TestClient(backend_main.app, base_url=f"https://{HOST}", raise_server_exceptions=False)

    def explode(req):
        raise RuntimeError("analysis failed")

    monkeypatch.setattr(backend_main, "_validate_or_report_too_complex", explode)
    for _ in range(5):
        assert validate(crashing, ip="203.0.113.9").status_code == 500
        assert free_slots() == backend_main.PUBLIC_MAX_CONCURRENT_VALIDATIONS
    assert backend_main._public_stats.active == 0


def test_a_busy_service_refuses_quickly_and_a_refused_request_is_counted(monkeypatch):
    client, _ = demo(monkeypatch)
    for _ in range(backend_main.PUBLIC_MAX_CONCURRENT_VALIDATIONS):
        assert backend_main._public_validations.acquire(blocking=False)
    try:
        response = validate(client)
        assert response.status_code == 503 and response.headers["retry-after"] == "5"
    finally:
        for _ in range(backend_main.PUBLIC_MAX_CONCURRENT_VALIDATIONS):
            backend_main._public_validations.release()
    assert validate(client).status_code == 200
    assert backend_main._public_stats.counts["busy"] == 1


def test_the_limiter_does_not_log_sql_or_addresses(monkeypatch, caplog):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    secret_sql = "SELECT 'Hunter2-secret' FROM vault;"
    with caplog.at_level(logging.DEBUG):
        for _ in range(20):
            validate(client, secret_sql, ip="203.0.113.9")
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "Hunter2" not in text and "203.0.113.9" not in text and "vault" not in text
    assert "rate_limited" in text


def test_a_direct_call_without_a_request_has_no_client_identity_but_is_still_limited(monkeypatch):
    demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    model = backend_main.ValidateRequest(sql=SQL)
    results = [backend_main.validate(model) for _ in range(24)]
    assert all(isinstance(result, dict) for result in results)
    refused = backend_main.validate(model)
    assert refused.status_code == 503  # the global bucket, since there is no identity
    assert backend_main._public_limiter.client_count() == 0


# ------------------------------------------------------------------ configuration

@pytest.mark.parametrize("env", [
    {"MDV_TRUSTED_PROXY_HOPS": "abc"}, {"MDV_TRUSTED_PROXY_HOPS": "-1"},
    {"MDV_TRUSTED_PROXY_HOPS": "1.5"}, {"MDV_LIMIT_CLIENT_BURST": "1"},
    {"MDV_LIMIT_GLOBAL_BURST": "15"}, {"MDV_LIMIT_GLOBAL_RATE": "0"},
    {"MDV_LIMIT_CLIENT_RATE": "-3"}, {"MDV_LIMIT_CLIENT_RATE": "fast"},
    {"MDV_LIMIT_GLOBAL_RATE": "nan"},
])
def test_unusable_limit_settings_stop_the_server_from_starting(monkeypatch, env):
    with pytest.raises(RuntimeError):
        _reload(monkeypatch, MDV_PUBLIC_DEMO="1", MDV_ALLOWED_HOSTS=HOST, **env)


def test_the_defaults_are_the_documented_ones(monkeypatch):
    _reload(monkeypatch, MDV_PUBLIC_DEMO="1", MDV_ALLOWED_HOSTS=HOST)
    limiter = backend_main._public_limiter
    assert (limiter._global.rate, limiter._global.capacity) == (1.0, 24)
    assert (limiter._client_rate, limiter._client_burst) == (0.25, 16)
    assert backend_main.PUBLIC_TRUSTED_PROXY_HOPS is None


def test_no_request_can_change_the_limits(monkeypatch):
    client, _ = demo(monkeypatch, MDV_TRUSTED_PROXY_HOPS="1")
    before = (backend_main._public_limiter._global.capacity, backend_main.PUBLIC_TRUSTED_PROXY_HOPS)
    response = client.post("/api/validate?MDV_LIMIT_GLOBAL_BURST=99999&MDV_TRUSTED_PROXY_HOPS=0",
                           json={"sql": SQL},
                           headers={"X-MDV-Limit": "off", "MDV_LIMIT_GLOBAL_BURST": "99999",
                                    "X-Forwarded-For": "203.0.113.9"})
    assert response.status_code == 200
    assert (backend_main._public_limiter._global.capacity, backend_main.PUBLIC_TRUSTED_PROXY_HOPS) == before
