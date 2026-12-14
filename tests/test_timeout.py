"""Durée de vie réglable d'une VM : timeout à la création, prolongation, plafond par plan."""
import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)


def test_default_lifetime_is_unchanged(host, clock):
    vm = api.create_vm()
    assert vm["expires"] == clock() + api.MAX_LIFETIME_S and vm["expires_in_s"] == api.MAX_LIFETIME_S
    clock.advance(api.MAX_LIFETIME_S - 1)
    api.reap_once()
    assert vm["id"] in api.VMS
    clock.advance(1)
    api.reap_once()
    assert vm["id"] not in api.VMS


def test_extend_keeps_vm_alive_then_reaps_it(server, clock):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    clock.advance(1700)
    s, vm = call(server, "POST", f"/vms/{vid}/timeout", {"timeout": 3600})
    assert s == 200 and vm["expires_in_s"] == 3600
    clock.advance(3599)
    api.reap_once()
    assert vid in api.VMS
    clock.advance(1)
    api.reap_once()
    assert vid not in api.VMS


def test_timeout_can_shorten(server, clock):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": 60})[1]["expires_in_s"] == 60
    clock.advance(60)
    api.reap_once()
    assert vid not in api.VMS


def test_timeout_at_creation(server, clock):
    s, vm = call(server, "POST", "/vms", {"timeout": 7200})
    assert s == 201 and vm["expires_in_s"] == 7200


def test_paid_cap_counts_from_creation(server, clock):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    clock.advance(1000)
    s, out = call(server, "POST", f"/vms/{vid}/timeout", {"timeout": api.MAX_LIFETIME_PAID_S})
    assert s == 400 and f"{api.MAX_LIFETIME_PAID_S - 1000} at most" in out["error"]
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": api.MAX_LIFETIME_PAID_S - 1000})[0] == 200


def test_free_plan_is_capped_at_default(server, clock, monkeypatch):
    monkeypatch.setattr(api, "on_free_plan", lambda client: True)
    s, out = call(server, "POST", "/vms", {"timeout": api.MAX_LIFETIME_S + 1})
    assert s == 400 and "Pro" in out["error"]
    vid = call(server, "POST", "/vms", {})[1]["id"]
    clock.advance(600)
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": api.MAX_LIFETIME_S})[0] == 400
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": api.MAX_LIFETIME_S - 600})[0] == 200
    assert call(server, "GET", "/me")[1]["max_lifetime_s"] == api.MAX_LIFETIME_S


@pytest.mark.parametrize("bad", [None, 0, -5, 1.5, "60", True])
def test_bad_timeout_is_rejected(server, bad):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": bad})[0] == 400


def test_bad_timeout_at_creation_creates_nothing(server):
    assert call(server, "POST", "/vms", {"timeout": "1h"})[0] == 400
    assert api.VMS == {}


def test_other_clients_vm_is_not_extendable(server):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    other = api.add_client("other")
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": 60}, token=other)[0] == 404


def test_destroyed_vm_cannot_be_extended(server):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    call(server, "DELETE", f"/vms/{vid}")
    assert call(server, "POST", f"/vms/{vid}/timeout", {"timeout": 60})[0] == 404


# ---------- keep_awake : pas d'hibernation faute d'appels API (agent autonome dans la VM) ----------
def test_keep_awake_vm_never_hibernates_until_its_end(server, clock):
    s, vm = call(server, "POST", "/vms", {"keep_awake": True, "timeout": 7200})
    assert s == 201 and vm["keep_awake"] is True
    clock.advance(api.IDLE_PAUSE_S * 5)
    api.reap_once()
    assert api.VMS[vm["id"]]["state"] == "running"
    clock.advance(7200)
    api.reap_once()
    assert vm["id"] not in api.VMS                     # détruite à son terme, comme les autres


def test_default_vm_still_hibernates(server, clock):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    clock.advance(api.IDLE_PAUSE_S + 11)
    api.reap_once()
    assert api.VMS[vid]["state"] == "hibernated"


def test_keep_awake_toggle_wakes_a_sleeping_vm(server, clock):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    clock.advance(api.IDLE_PAUSE_S + 11)
    api.reap_once()
    s, vm = call(server, "POST", f"/vms/{vid}/keep_awake", {"enabled": True})
    assert s == 200 and vm["keep_awake"] is True and vm["state"] == "running"
    assert call(server, "POST", f"/vms/{vid}/keep_awake", {"enabled": "yes"})[0] == 400
    call(server, "POST", f"/vms/{vid}/keep_awake", {"enabled": False})
    clock.advance(api.IDLE_PAUSE_S + 11)
    api.reap_once()
    assert api.VMS[vid]["state"] == "hibernated"


def test_keep_awake_is_a_paid_feature(server, clock, monkeypatch):
    monkeypatch.setattr(api, "on_free_plan", lambda client: True)
    s, out = call(server, "POST", "/vms", {"keep_awake": True})
    assert s == 403 and "Pro" in out["error"]
    vid = call(server, "POST", "/vms", {})[1]["id"]
    assert call(server, "POST", f"/vms/{vid}/keep_awake", {"enabled": True})[0] == 403
    assert call(server, "POST", f"/vms/{vid}/keep_awake", {"enabled": False})[0] == 200
