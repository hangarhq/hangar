"""URL d'aperçu : ouverture d'un port, résolution par Caddy (/_preview/auth), réveil, fermeture, cloisonnement."""
import http.client

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)


def auth(server, host):  # noqa: F811
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("GET", "/_preview/auth", headers={"X-Forwarded-Host": host} if host else {})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, r.getheader("X-Hangar-Upstream"), body


def host_of(url):
    return url.removeprefix("https://")


def test_open_port_gives_stable_unguessable_url(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    s, out = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})
    assert s == 200 and out["port"] == 5173
    assert out["url"].startswith("https://5173-") and out["url"].endswith("." + api.PREVIEW_DOMAIN)
    token = host_of(out["url"]).split(".")[0].split("-")[1]
    assert len(token) == api.PREVIEW_TOKEN_LEN and token.isalnum()
    assert call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})[1] == out     # idempotent
    assert call(server, "GET", f"/vms/{vm['id']}/ports")[1] == [out]
    assert call(server, "GET", f"/vms/{vm['id']}")[1]["ports"] == [out]


def test_auth_routes_to_vm_port(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    url = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 8000})[1]["url"]
    s, upstream, _ = auth(server, host_of(url))
    assert s == 200 and upstream == f"{vm['ip']}:8000"
    assert auth(server, host_of(url).upper() + ":443")[1] == f"{vm['ip']}:8000"


def test_auth_wakes_hibernated_vm_and_counts_as_activity(server, clock):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    url = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 3000})[1]["url"]
    call(server, "POST", f"/vms/{vm['id']}/hibernate")
    clock.advance(30)
    assert auth(server, host_of(url))[0] == 200
    live = api.VMS[vm["id"]]
    assert live["state"] == "running" and live["last_active"] == clock()


@pytest.mark.parametrize("hostname", [None, "", "api.usehangar.ai", "5173-abc.vm.usehangar.ai",
                                  "5173-aaaaaaaaaaaa.vm.usehangar.ai", "5173-aaaaaaaaaaaa.vm.usehangar.ai.evil.com"])
def test_auth_rejects_unknown_hosts(server, hostname):  # noqa: F811
    s, upstream, body = auth(server, hostname)
    assert s == 404 and upstream is None and b"does not exist" in body


def test_wrong_port_with_valid_token_is_rejected(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    url = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})[1]["url"]
    assert auth(server, host_of(url).replace("5173-", "22-", 1))[0] == 404


def test_close_port_and_destroy_kill_the_url(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    a = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})[1]["url"]
    b = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 8080})[1]["url"]
    assert call(server, "DELETE", f"/vms/{vm['id']}/ports/5173")[1] == {"closed": 5173}
    assert auth(server, host_of(a))[0] == 404 and auth(server, host_of(b))[0] == 200
    assert call(server, "DELETE", f"/vms/{vm['id']}/ports/5173")[0] == 404
    call(server, "DELETE", f"/vms/{vm['id']}")
    assert auth(server, host_of(b))[0] == 404


def test_reopening_a_closed_port_gives_a_new_url(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    a = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})[1]["url"]
    call(server, "DELETE", f"/vms/{vm['id']}/ports/5173")
    assert call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})[1]["url"] != a


@pytest.mark.parametrize("bad", [None, 0, 65536, "80", 1.5, True, 22])
def test_bad_ports_are_rejected(server, bad):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    assert call(server, "POST", f"/vms/{vm['id']}/ports", {"port": bad})[0] == 400


def test_ports_per_vm_are_capped(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    for p in range(api.PREVIEW_MAX_PORTS):
        assert call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 3000 + p})[0] == 200
    assert call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 9999})[0] == 409


def test_free_plan_has_no_preview(server, monkeypatch):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    monkeypatch.setattr(api, "on_free_plan", lambda client: True)
    s, out = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})
    assert s == 403 and "Pro" in out["error"]


def test_other_clients_cannot_open_ports(server):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    other = api.add_client("other")
    assert call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173}, token=other)[0] == 404


def test_exhausted_free_hours_stop_the_preview(server, monkeypatch):  # noqa: F811
    vm = call(server, "POST", "/vms", {})[1]
    url = call(server, "POST", f"/vms/{vm['id']}/ports", {"port": 5173})[1]["url"]
    monkeypatch.setattr(api, "free_hours_left", lambda client, now=None: 0)
    assert auth(server, host_of(url))[0] == 402
