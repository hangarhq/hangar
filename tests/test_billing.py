"""Stripe billing: checkout page, portal, signed webhook that adjusts the plan and quota."""
import hashlib
import hmac
import http.client
import json
import time

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)

WHSEC = "whsec_test"
STATE = {"packs": 0}
MODES = []      # Stripe mode of each call (True = test account)


@pytest.fixture
def stripe(monkeypatch):
    calls = []
    STATE["packs"] = 0
    MODES.clear()

    def fake(method, path, params=None, test=False):
        calls.append((method, path, params))
        MODES.append(test)
        if path == "/checkout/sessions":
            return {"url": "https://checkout.stripe.test/s"}
        if path == "/billing_portal/sessions":
            return {"url": "https://billing.stripe.test/p"}
        if path.startswith("/subscriptions/"):
            return sub("free-a-example.org-abc123", "active", packs=STATE["packs"], sid=path.rsplit("/", 1)[1])
        if path.startswith("/subscription_items"):
            STATE["packs"] = (params or {}).get("quantity", 0) if method == "POST" else 0
            return {}
        raise AssertionError(path)

    monkeypatch.setattr(api, "stripe_call", fake)
    monkeypatch.setattr(api, "STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setattr(api, "STRIPE_PRICE_PRO", "price_pro")
    monkeypatch.setattr(api, "STRIPE_PRICE_PACK", "price_pack")
    monkeypatch.setattr(api, "STRIPE_WEBHOOK_SECRET", WHSEC)
    return calls


def sub(client, status, packs=0, sid="sub_1", customer="cus_1"):
    items = [{"id": "si_pro", "price": {"id": "price_pro"}, "quantity": 1}]
    if packs:
        items.append({"id": "si_pack", "price": {"id": "price_pack"}, "quantity": packs})
    return {"id": sid, "object": "subscription", "customer": customer, "status": status,
            "metadata": {"client": client}, "items": {"data": items}}


def post(server, path, body, headers):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    conn.request("POST", path, data, {"Content-Type": "application/json", **headers})
    r = conn.getresponse()
    out, h = json.loads(r.read()), dict(r.getheaders())
    conn.close()
    return r.status, out, h


def webhook(server, event, secret=WHSEC, ts=None):
    payload = json.dumps(event).encode()
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return post(server, "/stripe/webhook", payload, {"Stripe-Signature": f"t={ts},v1={sig}"})[:2]


FREE = "free-a-example.org-abc123"


@pytest.fixture
def free_key():
    return api.add_client(FREE, max_vms=1)


def test_checkout_is_closed_without_stripe_settings(server, free_key):
    s, out, _ = post(server, "/billing/checkout", {}, {"Authorization": f"Bearer {free_key}"})
    assert s == 503


def test_checkout_returns_a_stripe_url_for_the_key_owner(server, stripe, free_key):
    con = api.db()
    con.execute("INSERT INTO signups (token_sha256, email, lang, created, used, client) VALUES ('h', 'a@example.org', 'en', 1, 2, ?)", (FREE,))
    con.commit(); con.close()
    s, out, h = post(server, "/billing/checkout", {"packs": 2},
                     {"Authorization": f"Bearer {free_key}", "Origin": "https://usehangar.ai"})
    assert s == 200 and out == {"url": "https://checkout.stripe.test/s"}
    assert h["Access-Control-Allow-Origin"] == "https://usehangar.ai"
    _, path, p = stripe[0]
    assert path == "/checkout/sessions" and p["mode"] == "subscription"
    assert p["client_reference_id"] == FREE and p["subscription_data"]["metadata"]["client"] == FREE
    assert p["line_items"] == [{"price": "price_pro", "quantity": 1}, {"price": "price_pack", "quantity": 2}]
    assert p["customer_email"] == "a@example.org"


@pytest.mark.parametrize("packs", [-1, 21, "2", True, 1.5])
def test_checkout_validates_packs(server, stripe, free_key, packs):
    assert post(server, "/billing/checkout", {"packs": packs}, {"Authorization": f"Bearer {free_key}"})[0] == 400


def test_checkout_needs_a_key_and_refuses_admin_keys(server, stripe):
    assert post(server, "/billing/checkout", {}, {})[0] == 401
    admin = api.add_client("ops", admin=True)
    assert post(server, "/billing/checkout", {}, {"Authorization": f"Bearer {admin}"})[0] == 403


def test_preflight_allows_the_authorization_header(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("OPTIONS", "/billing/portal", None, {"Origin": "https://usehangar.ai"})
    r = conn.getresponse(); r.read(); conn.close()
    assert r.status == 200 and "Authorization" in r.getheader("Access-Control-Allow-Headers")


def test_webhook_rejects_bad_or_old_signatures(server, stripe, free_key):
    event = {"type": "customer.subscription.updated", "data": {"object": sub(FREE, "active")}}
    assert webhook(server, event, secret="whsec_other")[0] == 400
    assert webhook(server, event, ts=int(time.time()) - 3600)[0] == 400
    assert post(server, "/stripe/webhook", event, {})[0] == 400
    assert not api.is_pro(FREE)


def test_subscription_lifts_free_limits_then_cancel_restores_them(server, stripe, free_key):
    assert api.on_free_plan(FREE)
    assert webhook(server, {"type": "customer.subscription.created",
                            "data": {"object": sub(FREE, "active", packs=1)}}) == (200, {"received": True})
    me = call(server, "GET", "/me", token=free_key)[1]
    assert me["plan"] == "pro" and me["packs"] == 1 and me["max_vms"] == 10 and "hours_left" not in me
    assert not api.on_free_plan(FREE)
    s, vm = call(server, "POST", "/vms", {"mem_mib": 2048, "internet": True}, token=free_key)
    assert s == 201
    call(server, "DELETE", f"/vms/{vm['id']}", token=free_key)
    # Already subscribed: no second subscription, the pack count changes on the existing one.
    stripe.clear()
    STATE["packs"] = 1                           # what Stripe knows about the subscription: 1 pack
    s, out, _ = post(server, "/billing/checkout", {"packs": 3}, {"Authorization": f"Bearer {free_key}"})
    assert s == 200 and out["updated"] is True
    assert ("POST", "/subscription_items/si_pack", {"quantity": 3, "proration_behavior": "always_invoice"}) in stripe
    assert not any(c[1] == "/checkout/sessions" for c in stripe)
    assert out["packs"] == 3 and call(server, "GET", "/me", token=free_key)[1]["max_vms"] == 20
    s, out, _ = post(server, "/billing/portal", {}, {"Authorization": f"Bearer {free_key}"})
    assert s == 200 and stripe[-1][2]["customer"] == "cus_1"
    webhook(server, {"type": "customer.subscription.deleted", "data": {"object": sub(FREE, "canceled")}})
    me = call(server, "GET", "/me", token=free_key)[1]
    assert me["plan"] == "free" and me["max_vms"] == 1 and api.on_free_plan(FREE)


def test_custom_client_gets_its_quota_back_after_cancel(server, stripe):
    key = api.add_client("acme", max_vms=3)
    webhook(server, {"type": "customer.subscription.updated", "data": {"object": sub("acme", "active", packs=2)}})
    assert call(server, "GET", "/me", token=key)[1]["max_vms"] == 15
    webhook(server, {"type": "customer.subscription.updated", "data": {"object": sub("acme", "unpaid")}})
    assert call(server, "GET", "/me", token=key)[1]["max_vms"] == 3


def test_old_subscription_ending_does_not_downgrade_a_new_one(server, stripe, free_key):
    webhook(server, {"type": "customer.subscription.created", "data": {"object": sub(FREE, "active", sid="sub_new")}})
    webhook(server, {"type": "customer.subscription.deleted", "data": {"object": sub(FREE, "canceled", sid="sub_old")}})
    assert api.is_pro(FREE)


def test_checkout_completed_reads_the_subscription(server, stripe, free_key):
    event = {"type": "checkout.session.completed",
             "data": {"object": {"mode": "subscription", "subscription": "sub_9", "client_reference_id": FREE}}}
    assert webhook(server, event)[0] == 200
    assert api.is_pro(FREE) and stripe[-1][1] == "/subscriptions/sub_9"


def test_portal_without_subscription_is_404(server, stripe, free_key):
    assert post(server, "/billing/portal", {}, {"Authorization": f"Bearer {free_key}"})[0] == 404


def test_form_encoding_matches_stripe():
    assert api._form({"a": {"b": [{"c": 1}], "d": True}, "e": None, "f": "x"}) == [
        ("a[b][0][c]", "1"), ("a[d]", "true"), ("f", "x")]
