"""Unit tests for backend.rate_limit: token buckets, bounded client table, client identity.

A controlled clock replaces time, so refill and expiry are exact. Nothing here starts a
server; the HTTP behaviour is in test_rate_limit_api.py.
"""

from __future__ import annotations

import threading

import pytest

from backend import rate_limit
from backend.rate_limit import Limiter, MAX_COST, client_identity, request_cost


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make(clock=None, **overrides):
    clock = clock or Clock()
    settings = dict(global_rate=1.0, global_burst=24, client_rate=0.25, client_burst=16,
                    max_clients=4, clock=clock)
    settings.update(overrides)
    return Limiter(**settings), clock


# ------------------------------------------------------------------ cost

@pytest.mark.parametrize("size, cost", [
    (0, 1), (1, 1), (4096, 1), (4097, 2), (8192, 2), (65536, 16), (65537, 16), (10**9, 16),
])
def test_cost_is_one_unit_per_4_kib_between_1_and_16(size, cost):
    assert request_cost(size) == cost


def test_the_dearest_request_is_the_public_demo_input_limit():
    import backend.main as backend_main
    assert request_cost(backend_main.MAX_SQL_BYTES) == MAX_COST


# ------------------------------------------------------------------ construction

@pytest.mark.parametrize("overrides", [
    {"global_rate": 0}, {"client_rate": -1}, {"global_burst": MAX_COST - 1},
    {"client_burst": 1}, {"max_clients": 0},
])
def test_unusable_settings_are_refused(overrides):
    with pytest.raises(ValueError):
        make(**overrides)


# ------------------------------------------------------------------ bucket behaviour

def test_a_new_client_starts_with_a_full_burst():
    limiter, _ = make()
    assert all(limiter.admit("a", 1).admitted for _ in range(16))
    assert not limiter.admit("a", 1).admitted


def test_the_dearest_request_is_admitted_from_a_full_bucket():
    limiter, _ = make()
    assert limiter.admit("a", MAX_COST).admitted
    assert not limiter.admit("a", 1).admitted


def test_tokens_refill_at_the_configured_rate_and_cap_at_the_burst():
    limiter, clock = make()
    assert limiter.admit("a", 16).admitted
    clock.advance(3.9)  # 0.975 token
    assert not limiter.admit("a", 1).admitted
    clock.advance(0.1)  # exactly 1 token
    assert limiter.admit("a", 1).admitted
    clock.advance(10_000)
    assert limiter.admit("a", 16).admitted  # capped at 16, not 2500
    assert not limiter.admit("a", 1).admitted


def test_retry_after_is_the_whole_seconds_until_the_request_fits():
    limiter, clock = make()
    assert limiter.admit("a", 16).admitted
    decision = limiter.admit("a", 1)
    assert (decision.admitted, decision.scope, decision.retry_after) == (False, "client", 4)
    clock.advance(1)
    assert limiter.admit("a", 2).retry_after == 7  # needs 2, has 0.25: 1.75 / 0.25
    clock.advance(decision.retry_after)
    assert limiter.admit("a", 1).admitted


def test_retry_after_is_at_least_one_second():
    limiter, clock = make(client_rate=100.0)
    assert limiter.admit("a", 16).admitted
    assert limiter.admit("a", 1).retry_after == 1


def test_a_clock_that_does_not_advance_adds_nothing_and_a_step_back_removes_nothing():
    limiter, clock = make()
    assert limiter.admit("a", 16).admitted
    assert not limiter.admit("a", 1).admitted
    clock.advance(-50)
    assert not limiter.admit("a", 1).admitted
    clock.advance(50 + 4)  # back to 4 s after the spend
    assert limiter.admit("a", 1).admitted


def test_a_rejected_request_spends_nothing():
    limiter, clock = make()
    assert limiter.admit("a", 16).admitted
    for _ in range(100):
        assert not limiter.admit("a", 1).admitted
    clock.advance(4)
    assert limiter.admit("a", 1).admitted


def test_clients_have_independent_allowances():
    limiter, _ = make(global_burst=100)
    assert limiter.admit("a", 16).admitted and not limiter.admit("a", 1).admitted
    assert limiter.admit("b", 16).admitted


# ------------------------------------------------------------------ global bucket

def test_the_global_bucket_limits_many_clients_and_answers_global():
    limiter, clock = make(max_clients=100)
    assert limiter.admit("a", 16).admitted
    assert limiter.admit("b", 8).admitted  # global burst 24 now spent
    decision = limiter.admit("c", 1)
    assert (decision.admitted, decision.scope, decision.retry_after) == (False, "global", 1)
    clock.advance(1)
    assert limiter.admit("c", 1).admitted


def test_without_an_identity_only_the_global_bucket_applies():
    limiter, _ = make()
    assert limiter.admit(None, 16).admitted
    assert limiter.admit(None, 8).admitted
    assert limiter.admit(None, 1).scope == "global"
    assert limiter.client_count() == 0


def test_a_request_refused_by_the_global_bucket_does_not_spend_the_client_allowance():
    limiter, clock = make(max_clients=100)
    assert limiter.admit(None, 16).admitted and limiter.admit(None, 8).admitted
    for _ in range(5):
        assert limiter.admit("a", 1).scope == "global"
    clock.advance(16)  # 16 global tokens back; "a" still holds its whole burst of 16
    assert all(limiter.admit("a", 1).admitted for _ in range(16))
    assert limiter.admit("a", 1).scope == "client"


def test_when_both_are_empty_the_client_is_told_first():
    limiter, _ = make(max_clients=100)
    assert limiter.admit("a", 16).admitted and limiter.admit(None, 8).admitted
    assert limiter.admit("a", 1).scope == "client"


# ------------------------------------------------------------------ bounded state

def test_the_client_table_never_exceeds_its_limit():
    limiter, _ = make(max_clients=4)
    for i in range(1000):
        limiter.admit(f"10.0.0.{i % 250}", 1)
        assert limiter.client_count() <= 4


def test_the_least_recently_used_client_is_the_one_dropped():
    limiter, _ = make(max_clients=2, global_burst=1000)
    assert limiter.admit("a", 16).admitted
    assert limiter.admit("b", 1).admitted
    limiter.admit("a", 1)  # a is now the most recent
    limiter.admit("c", 1)  # table full: b goes
    assert not limiter.admit("a", 1).admitted  # a kept its spent bucket
    assert limiter.admit("b", 16).admitted  # b is new again


def test_idle_clients_expire_and_come_back_with_a_full_bucket():
    limiter, clock = make(max_clients=100, global_burst=1000)
    for i in range(10):
        limiter.admit(f"c{i}", 16)
    assert limiter.client_count() == 10
    clock.advance(64)  # burst / rate = 16 / 0.25 s
    limiter.admit("new", 1)  # inserting a client sweeps expired ones
    assert limiter.client_count() == 1


# ------------------------------------------------------------------ concurrency

def test_concurrent_requests_are_admitted_exactly_up_to_the_allowance():
    limiter, _ = make(max_clients=500, global_burst=32, global_rate=1e-6, client_burst=32,
                      client_rate=1e-6)
    admitted = []
    barrier = threading.Barrier(64)

    def worker(i):
        barrier.wait()
        for _ in range(10):
            admitted.append(limiter.admit(None if i % 2 else "same", 1).admitted)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(64)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(admitted) == 640
    assert sum(admitted) == 32  # the global bucket's burst, no more, whatever the interleaving


def test_concurrent_requests_of_one_client_are_admitted_exactly_up_to_its_burst():
    limiter, _ = make(global_burst=1000, global_rate=1e-6, client_burst=16, client_rate=1e-6)
    results = []
    barrier = threading.Barrier(32)

    def worker():
        barrier.wait()
        for _ in range(5):
            results.append(limiter.admit("one", 1).admitted)

    threads = [threading.Thread(target=worker) for _ in range(32)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == 16


# ------------------------------------------------------------------ client identity

def scope(*xff, peer="198.51.100.7"):
    headers = [(b"host", b"demo.example.com")] + [(b"x-forwarded-for", v.encode()) for v in xff]
    return {"type": "http", "headers": headers, "client": (peer, 5000)}


def test_no_trusted_hops_means_no_identity_even_with_a_header():
    assert client_identity(scope("203.0.113.9"), None) is None
    assert client_identity(scope("203.0.113.9"), 0) is None


def test_the_entry_the_trusted_proxy_added_is_used():
    assert client_identity(scope("203.0.113.9"), 1) == "203.0.113.9"


def test_a_forged_leftmost_entry_changes_nothing():
    assert client_identity(scope("1.1.1.1, 203.0.113.9"), 1) == "203.0.113.9"
    assert client_identity(scope("6.6.6.6, 7.7.7.7, 203.0.113.9"), 1) == "203.0.113.9"


def test_with_two_hops_the_second_from_the_right_is_used():
    assert client_identity(scope("1.1.1.1, 203.0.113.9, 10.0.0.1"), 2) == "203.0.113.9"


def test_a_list_shorter_than_the_hop_count_gives_no_identity():
    assert client_identity(scope("203.0.113.9"), 2) is None
    assert client_identity(scope(), 1) is None


def test_duplicate_header_lines_are_combined_in_order():
    # The proxy's entry arrives last; a client-supplied first line cannot replace it.
    assert client_identity(scope("1.1.1.1", "203.0.113.9"), 1) == "203.0.113.9"
    assert client_identity(scope("1.1.1.1", "2.2.2.2, 203.0.113.9"), 2) == "2.2.2.2"


def test_the_connection_address_is_never_the_identity():
    assert client_identity(scope(peer="203.0.113.50"), 1) is None


@pytest.mark.parametrize("bad", [
    "", "unknown", "not-an-ip", "203.0.113.9:443", "[2001:db8::1]:443", "203.0.113.256",
    "203.0.113", "1.1.1.1;2.2.2.2", "0x7f.1", "2130706433", "203.0.113.9 junk", "<script>",
])
def test_values_that_are_not_plain_ip_addresses_give_no_identity(bad):
    assert client_identity(scope(bad), 1) is None


def test_a_trailing_comma_does_not_let_a_client_pick_its_own_entry():
    assert client_identity(scope("203.0.113.9,"), 1) is None


def test_non_ascii_header_bytes_give_no_identity():
    s = {"headers": [(b"x-forwarded-for", b"203.0.113.9\xff")], "client": ("198.51.100.7", 1)}
    assert client_identity(s, 1) is None


def test_ipv6_clients_are_keyed_by_their_64_bit_prefix():
    a = client_identity(scope("2001:db8:1:2:aaaa:bbbb:cccc:dddd"), 1)
    b = client_identity(scope("2001:db8:1:2::1"), 1)
    c = client_identity(scope("2001:db8:1:3::1"), 1)
    assert a == b == "2001:db8:1:2::/64"
    assert c != a


def test_different_spellings_of_one_address_share_a_key():
    assert (client_identity(scope("2001:db8:0:0:0:0:0:1"), 1)
            == client_identity(scope("2001:DB8::1"), 1)
            == client_identity(scope("2001:db8::0001"), 1))


def test_ipv4_mapped_ipv6_is_the_ipv4_address():
    assert client_identity(scope("::ffff:203.0.113.9"), 1) == "203.0.113.9"
    assert client_identity(scope("::FFFF:cb00:7109"), 1) == "203.0.113.9"


def test_the_identity_cannot_grow_the_table_beyond_its_bound():
    limiter, _ = make(max_clients=8, global_burst=10**6, global_rate=1e6)
    for i in range(500):
        key = client_identity(scope(f"2001:db8:{i:x}::1"), 1)
        limiter.admit(key, 1)
    assert limiter.client_count() <= 8


# ------------------------------------------------------------------ logging stats

def test_rejection_logging_is_rate_limited_per_kind(caplog):
    clock = Clock()
    stats = rate_limit.Stats(clock)
    with caplog.at_level("WARNING", logger="mdv.limits"):
        for _ in range(50):
            stats.log_rejection("rate_limited")
        stats.log_rejection("global_limit")
        clock.advance(31)
        stats.log_rejection("rate_limited")
    assert len(caplog.records) == 3


def test_stats_hold_no_request_content():
    stats = rate_limit.Stats()
    stats.count("rate_limited")
    stats.started()
    stats.finished(0.5)
    assert set(stats.counts) == {"admitted", "rate_limited", "busy", "limiter_errors", "completed"}
    assert stats.active == 0 and stats.seconds_max == 0.5
