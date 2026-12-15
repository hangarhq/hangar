"""Benchmark lane: a declared domain bypasses per-IP limits, has its own account and VM caps,
and pays on the Stripe test account; everyone else sees no difference."""
import pytest

import microvm_api as api
import test_billing as tb
from test_billing import post, sub, webhook
from test_http import call, server  # noqa: F401  (fixture)
from test_signup import mails, poll, req, token_of  # noqa: F401  (fixture)

TEST_WHSEC = "whsec_bench"


@pytest.fixture
def bench(monkeypatch, mails):  # noqa: F811
    monkeypatch.setattr(api, "BENCH_EMAIL_DOMAINS", {"bench.example"})
    return mails


def agent_signup(server, email):  # noqa: F811
    s, out, _ = req(server, "POST", "/signup", {"email": email, "agent": True}, origin="")
    assert s == 200
    return out["poll_token"]


def test_bench_domain_skips_ip_limits_and_gets_a_bench_account(server, bench):  # noqa: F811
    n = api.WAITLIST_PER_IP_HOUR + 3
    pts = [agent_signup(server, f"run{i}@bench.example") for i in range(n)]
    assert len(bench) == n
    for i, pt in enumerate(pts):
        assert req(server, "POST", "/signup/confirm", {"token": token_of(bench[i])})[0] == 200
        s, got, _ = poll(server, pt)
        assert s == 200 and got["status"] == "ready"
    me = call(server, "GET", "/me", token=got["key"])[1]
    assert me["client"].startswith("free-bench-run") and me["plan"] == "free"
    # Others stay limited, and benchmark accounts don't take their slots.
    assert [req(server, "POST", "/signup", {"email": f"u{i}@example.org"})[0]
            for i in range(api.WAITLIST_PER_IP_HOUR + 1)][-1] == 429
    with api.db() as con:
        assert api._free_clients(con) == 0


def test_bench_accounts_have_their_own_caps(server, bench, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "SIGNUP_MAX_CLIENTS", 0)          # no room left for the public
    monkeypatch.setattr(api, "BENCH_MAX_CLIENTS", 2)
    monkeypatch.setattr(api, "BENCH_MAX_VMS", 1)
    keys = []
    for i in range(2):
        req(server, "POST", "/signup", {"email": f"cap{i}@bench.example"})
        keys.append(req(server, "POST", "/signup/confirm", {"token": token_of(bench[-1])})[1]["key"])
    assert req(server, "POST", "/signup", {"email": "cap2@bench.example"})[0] == 503
    assert req(server, "POST", "/signup", {"email": "real@example.org"})[0] == 503
    assert call(server, "POST", "/vms", {}, token=keys[0])[0] == 201
    s, out = call(server, "POST", "/vms", {}, token=keys[1])
    assert s == 429 and "benchmark capacity" in out["error"]
    assert call(server, "POST", "/vms", {})[0] == 201                # other clients are unaffected
    assert api.revoke_bench_clients() == 2
    assert call(server, "GET", "/me", token=keys[0])[0] == 401


def test_public_emails_cannot_take_the_bench_prefix(server, bench):  # noqa: F811
    req(server, "POST", "/signup", {"email": "bench-x@example.org"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(bench[0])})[1]["key"]
    name = call(server, "GET", "/me", token=key)[1]["client"]
    assert name.startswith("free-u-bench") and not api.is_bench_client(name)


def test_lane_is_closed_without_domains(server, mails, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "BENCH_EMAIL_DOMAINS", set())
    codes = [req(server, "POST", "/signup", {"email": f"r{i}@bench.example"})[0]
             for i in range(api.WAITLIST_PER_IP_HOUR + 1)]
    assert codes[-1] == 429


@pytest.fixture
def test_stripe(tb_stripe, monkeypatch):
    monkeypatch.setattr(api, "STRIPE_TEST_SECRET_KEY", "sk_test_bench")
    monkeypatch.setattr(api, "STRIPE_TEST_PRICE_PRO", "price_pro_t")
    monkeypatch.setattr(api, "STRIPE_TEST_PRICE_PACK", "price_pack_t")
    monkeypatch.setattr(api, "STRIPE_TEST_WEBHOOK_SECRET", TEST_WHSEC)
    return tb_stripe


tb_stripe = tb.stripe


def bench_key(server, bench):  # noqa: F811
    req(server, "POST", "/signup", {"email": "pay@bench.example"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(bench[-1])})[1]["key"]
    return key, call(server, "GET", "/me", token=key)[1]["client"]


def test_bench_checkout_goes_to_stripe_test_mode(server, bench, test_stripe):  # noqa: F811
    key, name = bench_key(server, bench)
    s, out, _ = post(server, "/billing/checkout", {"packs": 1}, {"Authorization": f"Bearer {key}"})
    assert s == 200
    _, path, p = test_stripe[-1]
    assert path == "/checkout/sessions" and tb.MODES[-1] is True
    assert p["line_items"] == [{"price": "price_pro_t", "quantity": 1}, {"price": "price_pack_t", "quantity": 1}]


def test_bench_checkout_refuses_live_when_test_mode_is_missing(server, bench, tb_stripe):  # noqa: F811
    key, _ = bench_key(server, bench)
    s, out, _ = post(server, "/billing/checkout", {}, {"Authorization": f"Bearer {key}"})
    assert s == 503 and "test" in out["error"] and tb_stripe == []


def test_test_mode_webhook_upgrades_bench_accounts_only(server, bench, test_stripe):  # noqa: F811
    key, name = bench_key(server, bench)
    t_sub = sub(name, "active")
    t_sub["items"]["data"][0]["price"]["id"] = "price_pro_t"
    assert webhook(server, {"type": "customer.subscription.created", "data": {"object": t_sub}},
                   secret=TEST_WHSEC)[0] == 200
    assert call(server, "GET", "/me", token=key)[1]["plan"] == "pro"
    # An event from the test account cannot make a real client Pro.
    real = "free-real-example.org-abc123"
    api.add_client(real, max_vms=1)
    r_sub = sub(real, "active")
    r_sub["items"]["data"][0]["price"]["id"] = "price_pro_t"
    assert webhook(server, {"type": "customer.subscription.created", "data": {"object": r_sub}},
                   secret=TEST_WHSEC)[0] == 200
    assert not api.is_pro(real)
    # Nor does a test price signed with the live secret.
    assert webhook(server, {"type": "customer.subscription.updated", "data": {"object": r_sub}})[0] == 200
    assert not api.is_pro(real)
