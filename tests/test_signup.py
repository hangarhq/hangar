"""Self-service signup: link by email, then a token exchanged for a key."""
import http.client
import json
import re

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)


def req(server, method, path, body=None, origin="https://usehangar.ai"):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request(method, path, json.dumps(body) if body is not None else None,
                 {"Content-Type": "application/json", "Origin": origin})
    r = conn.getresponse()
    out, headers = json.loads(r.read()), dict(r.getheaders())
    conn.close()
    return r.status, out, headers


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    monkeypatch.setattr(api, "SIGNUP_OPEN", True)
    monkeypatch.setattr(api, "SMTP_HOST", "smtp.test")
    monkeypatch.setattr(api, "send_mail", lambda to, subject, text, html=None: sent.append((to, subject, text, html)))
    return sent


def token_of(mail):
    return re.search(r"/key#t=([\w-]+)", mail[2]).group(1)


def test_signup_is_closed_by_default(server, monkeypatch):
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    assert req(server, "GET", "/signup")[1] == {"open": False}
    assert req(server, "POST", "/signup", {"email": "ada@example.org"})[0] == 503
    assert req(server, "POST", "/signup/confirm", {"token": "x" * 43})[0] == 503


def test_signup_needs_smtp_even_when_open(server, monkeypatch):
    monkeypatch.setattr(api, "SIGNUP_OPEN", True)
    monkeypatch.setattr(api, "SMTP_HOST", "")
    assert req(server, "GET", "/signup")[1] == {"open": False}


def test_signup_sends_link_then_key_works_once(server, mails):
    status, out, headers = req(server, "POST", "/signup", {"email": " Ada@Example.org ", "lang": "fr"})
    assert (status, out) == (200, {"ok": True})
    assert headers["Access-Control-Allow-Origin"] == "https://usehangar.ai"
    to, subject, text, html = mails[0]
    assert to == "ada@example.org" and "Confirm your email" in subject and "https://usehangar.ai/fr/key#t=" in text   # email in English, link in French
    assert "mail-banner.png" in html and "https://usehangar.ai/fr/key#t=" in html and "Create my API key" in html
    token = token_of(mails[0])
    status, out, _ = req(server, "POST", "/signup/confirm", {"token": token})
    assert status == 200 and out["key"].startswith("mvm_") and out["max_vms"] == 1
    s, me = call(server, "GET", "/me", token=out["key"])
    assert s == 200 and me["client"].startswith("free-ada-example.org-") and me["max_vms"] == 1 and not me["admin"]
    assert req(server, "POST", "/signup/confirm", {"token": token})[0] == 400       # the link works only once
    with api.db() as con:                                                          # neither token nor key in plaintext
        dump = json.dumps(con.execute("SELECT * FROM signups").fetchall() + con.execute("SELECT * FROM clients").fetchall())
    assert token not in dump and out["key"] not in dump


def test_signup_free_quota_is_one_vm(server, mails):
    req(server, "POST", "/signup", {"email": "bob@example.org"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[1]["key"]
    assert call(server, "POST", "/vms", {}, token=key)[0] == 201
    assert call(server, "POST", "/vms", {}, token=key)[0] == 429


def test_signup_same_email_gets_no_second_account(server, mails):
    req(server, "POST", "/signup", {"email": "eve@example.org"})
    req(server, "POST", "/signup", {"email": "eve@example.org"})          # two links before clicking
    assert req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[0] == 200
    assert req(server, "POST", "/signup/confirm", {"token": token_of(mails[1])})[0] == 400
    assert req(server, "POST", "/signup", {"email": "eve@example.org"})[1] == {"ok": True}     # same response
    assert "already" in mails[2][1] and "#t=" not in mails[2][2]
    assert len([c for c in api.list_clients() if c["name"].startswith("free-eve")]) == 1


def test_signup_link_expires(server, mails, monkeypatch):
    req(server, "POST", "/signup", {"email": "old@example.org"})
    real = api.time.time
    monkeypatch.setattr(api.time, "time", lambda: real() + api.SIGNUP_TOKEN_TTL_S + 1)
    assert req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[0] == 400


def test_signup_limits_links_per_email_and_total_accounts(server, mails, monkeypatch):
    monkeypatch.setattr(api, "WAITLIST_PER_IP_HOUR", 100)
    for _ in range(5):
        assert req(server, "POST", "/signup", {"email": "spam@example.org"})[0] == 200
    assert len(mails) == api.SIGNUP_LINKS_PER_EMAIL_HOUR
    monkeypatch.setattr(api, "SIGNUP_MAX_CLIENTS", 1)
    assert req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[0] == 200
    assert req(server, "POST", "/signup", {"email": "late@example.org"})[0] == 503
    assert len(mails) == api.SIGNUP_LINKS_PER_EMAIL_HOUR


def test_signup_rejects_bad_input_bots_and_floods(server, mails):
    assert req(server, "POST", "/signup", {"email": "nope"})[0] == 400
    assert req(server, "POST", "/signup", {"email": "bot@example.org", "website": "x"})[1] == {"ok": True}
    assert req(server, "POST", "/signup/confirm", {"token": "short"})[0] == 400
    assert mails == []
    assert "Access-Control-Allow-Origin" not in req(server, "GET", "/signup", origin="https://evil.example")[2]
    codes = [req(server, "POST", "/signup", {"email": f"u{i}@example.org"})[0] for i in range(8)]
    assert 429 in codes


def test_signup_internet_can_be_withheld_from_free_accounts(server, mails, monkeypatch):
    req(server, "POST", "/signup", {"email": "net@example.org"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[1]["key"]
    monkeypatch.setattr(api, "SIGNUP_INTERNET", False)
    assert call(server, "POST", "/vms", {"internet": True}, token=key)[0] == 403
    vid = call(server, "POST", "/vms", {}, token=key)[1]["id"]
    assert call(server, "POST", f"/vms/{vid}/internet", {"enabled": True}, token=key)[0] == 403     # nor afterwards
    assert call(server, "POST", f"/vms/{vid}/internet", {"enabled": False}, token=key)[0] == 200
    assert call(server, "POST", "/vms", {"internet": True})[0] == 201       # an invited client is not affected


def test_confirming_has_its_own_rate_limit(server, mails):
    for i in range(api.WAITLIST_PER_IP_HOUR):                                # the link request limit is reached
        assert req(server, "POST", "/signup", {"email": f"team{i}@example.org"})[0] == 200
    assert req(server, "POST", "/signup", {"email": "one-more@example.org"})[0] == 429
    assert req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[0] == 200     # the link still works


def test_free_vms_are_capped_in_size(server, mails):
    req(server, "POST", "/signup", {"email": "big@example.org"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[1]["key"]
    assert call(server, "POST", "/vms", {"mem_mib": 8192}, token=key)[0] == 403
    assert call(server, "POST", "/vms", {"vcpus": 4}, token=key)[0] == 403
    assert call(server, "POST", "/vms", {"mem_mib": 1024}, token=key)[0] == 201
    assert call(server, "POST", "/vms", {"mem_mib": 8192})[0] == 201          # an invited client is not capped


def test_free_hours_per_month_are_enforced(server, mails, monkeypatch):
    req(server, "POST", "/signup", {"email": "hours@example.org"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[1]["key"]
    me = call(server, "GET", "/me", token=key)[1]
    assert me["hours_month"] == 20 and me["hours_left"] == 20
    assert "hours_left" not in call(server, "GET", "/me")[1]                  # an invited client is not limited
    with api.db() as con:                                                     # 19 h 59 min already used this month
        con.execute("INSERT INTO usage (vm, client, mem_mib, vcpus, started, ended, running_s) VALUES ('old', ?, 1024, 1, ?, ?, ?)", (me["client"], api.clock() - 100, api.clock() - 50, 19.99 * 3600))
    vid = call(server, "POST", "/vms", {}, token=key)[1]["id"]
    now = api.clock()
    monkeypatch.setattr(api, "clock", lambda: now + 120)                      # two minutes later: quota exceeded
    assert call(server, "POST", f"/vms/{vid}/exec", {"cmd": "true"}, token=key)[0] == 402
    api.reap_once()
    assert call(server, "GET", f"/vms/{vid}", token=key)[0] == 404            # the VM was stopped
    s2, out = call(server, "POST", "/vms", {}, token=key)
    assert s2 == 402 and "20 VM hours" in out["error"]
    assert call(server, "POST", "/vms", {})[0] == 201


def test_free_hours_reset_each_month(server, mails):
    assert api.month_start(1796809402) == 1796083200                           # Dec 9, 2026 -> Dec 1, 2026 00:00 UTC
    req(server, "POST", "/signup", {"email": "reset@example.org"})
    key = req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[1]["key"]
    name = call(server, "GET", "/me", token=key)[1]["client"]
    with api.db() as con:                                                     # 30 h last month: no longer counted
        con.execute("INSERT INTO usage (vm, client, mem_mib, vcpus, started, ended, running_s) VALUES ('old', ?, 1024, 1, ?, ?, ?)", (name, 0, api.month_start(api.clock()) - 10, 30 * 3600))
    assert call(server, "POST", "/vms", {}, token=key)[0] == 201


# ---------- agent-driven signup: poll_token, then the key after the human clicks ----------
def poll(server, token):
    return req(server, "POST", "/signup/poll", {"poll_token": token}, origin="")


def test_agent_signup_delivers_key_to_the_agent_once(server, mails):
    status, out, _ = req(server, "POST", "/signup", {"email": "ada@example.org", "agent": True}, origin="")
    assert status == 200 and out["ok"] and out["poll_url"] == "/signup/poll"
    pt = out["poll_token"]
    assert poll(server, pt)[:2] == (202, {"status": "pending"})
    s, page, _ = req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})
    assert s == 200 and page["agent"] is True and "key" not in page          # the browser does not see the key
    assert req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})[0] == 400
    s, got, _ = poll(server, pt)
    assert s == 200 and got["status"] == "ready" and got["key"].startswith("mvm_") and got["max_vms"] == 1
    assert call(server, "GET", "/me", token=got["key"])[0] == 200
    assert poll(server, pt)[0] == 410                                          # only once
    with api.db() as con:
        dump = json.dumps(con.execute("SELECT * FROM signups").fetchall())
    assert pt not in dump and got["key"] not in dump


def test_agent_signup_reveals_nothing_about_existing_accounts(server, mails):
    req(server, "POST", "/signup", {"email": "eve@example.org"})
    req(server, "POST", "/signup/confirm", {"token": token_of(mails[0])})
    s, out, _ = req(server, "POST", "/signup", {"email": "eve@example.org", "agent": True}, origin="")
    assert s == 200 and out["poll_token"]
    assert poll(server, out["poll_token"])[:2] == (202, {"status": "pending"})   # like a real one, until expiry
    s, bot, _ = req(server, "POST", "/signup", {"email": "x@example.org", "agent": True, "website": "x"}, origin="")
    assert poll(server, bot["poll_token"])[:2] == (202, {"status": "pending"})


def test_agent_poll_tokens_expire_and_reject_garbage(server, mails, monkeypatch):
    req(server, "POST", "/signup", {"email": "old@example.org", "agent": True}, origin="")
    assert poll(server, "short")[0] == 400
    assert poll(server, "p" + "f" * 12 + "_" + "a" * 43)[0] == 410               # date in the future: forged
    assert poll(server, "zz_" + "a" * 43)[0] == 410
    later = api.time.time() + 3 * api.SIGNUP_TOKEN_TTL_S
    monkeypatch.setattr(api.time, "time", lambda: later)
    assert poll(server, api._new_poll_token(later - 3 * api.SIGNUP_TOKEN_TTL_S))[0] == 410


def test_website_signup_is_unchanged(server, mails):
    assert req(server, "POST", "/signup", {"email": "web@example.org"})[1] == {"ok": True}
