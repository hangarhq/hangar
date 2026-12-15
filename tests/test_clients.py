"""Per-client API keys, isolation between clients, concurrent VM quotas, CLI."""
import sqlite3

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (reused fixture)


@pytest.fixture
def keys(server):  # noqa: F811
    return {"acme": api.add_client("acme", max_vms=2), "beta": api.add_client("beta", max_vms=1),
            "ops": api.add_client("ops", max_vms=0, admin=True)}


def test_keys_are_stored_hashed(host):
    key = api.add_client("acme")
    assert key.startswith("mvm_") and len(key) > 40
    raw = sqlite3.connect(api.DB_PATH).execute("SELECT * FROM clients").fetchall()
    assert key not in repr(raw)
    assert api.authenticate(f"Bearer {key}") == {"name": "acme", "max_vms": api.DEFAULT_CLIENT_MAX_VMS,
                                                 "admin": False}


@pytest.mark.parametrize("header", [None, "", "Bearer ", "Bearer faux", "Basic abc", "mvm_x"])
def test_bad_credentials_rejected(host, header):
    api.add_client("acme")
    assert api.authenticate(header) is None


@pytest.mark.parametrize("token", ["", "faux", "mvm_inconnue"])
def test_http_requires_valid_key(server, token):  # noqa: F811
    for method, path in (("GET", "/vms"), ("POST", "/vms"), ("GET", "/usage"), ("GET", "/me")):
        assert call(server, method, path, token=token) == (401, {"error": "unauthorized"})
    assert api.VMS == {}


def test_duplicate_and_invalid_client_names(host):
    api.add_client("acme")
    with pytest.raises(ValueError, match="already exists"):
        api.add_client("acme")
    for bad in ("", "a b", "x" * 65, "é/../"):
        with pytest.raises(ValueError):
            api.add_client(bad)


def test_client_is_taken_from_key_not_body(server, keys):  # noqa: F811
    s, vm = call(server, "POST", "/vms", {"client": "beta"}, token=keys["acme"])
    assert s == 201 and vm["client"] == "acme"


def test_clients_only_see_their_vms(server, keys):  # noqa: F811
    a = call(server, "POST", "/vms", {}, token=keys["acme"])[1]["id"]
    b = call(server, "POST", "/vms", {}, token=keys["beta"])[1]["id"]
    assert [v["id"] for v in call(server, "GET", "/vms", token=keys["acme"])[1]] == [a]
    for method, path, body in (("GET", f"/vms/{b}", None), ("POST", f"/vms/{b}/exec", {"cmd": "id"}),
                               ("POST", f"/vms/{b}/pause", None), ("POST", f"/vms/{b}/hibernate", None),
                               ("POST", f"/vms/{b}/resume", None), ("DELETE", f"/vms/{b}", None)):
        assert call(server, method, path, body, token=keys["acme"]) == (404, {"error": "unknown vm"})
    assert api.VMS[b]["state"] == "running"          # nothing was touched
    assert sorted(v["id"] for v in call(server, "GET", "/vms", token=keys["ops"])[1]) == sorted([a, b])
    assert call(server, "DELETE", f"/vms/{b}", token=keys["ops"])[0] == 200


def test_quota_of_simultaneous_vms(server, keys):  # noqa: F811
    ids = [call(server, "POST", "/vms", {}, token=keys["acme"])[1]["id"] for _ in range(2)]
    s, err = call(server, "POST", "/vms", {}, token=keys["acme"])
    assert s == 429 and "2 VM" in err["error"]
    assert call(server, "POST", "/vms", {}, token=keys["beta"])[0] == 201   # per-client quota
    call(server, "POST", f"/vms/{ids[0]}/hibernate", token=keys["acme"])
    assert call(server, "POST", "/vms", {}, token=keys["acme"])[0] == 429   # a hibernated VM counts
    call(server, "DELETE", f"/vms/{ids[0]}", token=keys["acme"])
    assert call(server, "POST", "/vms", {}, token=keys["acme"])[0] == 201


def test_quota_counts_vms_being_created(host):
    api.PENDING["x"] = {"slot": 1, "client": "acme"}
    with pytest.raises(api.ApiError) as e:
        api.create_vm(client="acme", max_vms=1)
    assert e.value.status == 429


def test_admin_has_no_per_client_quota_but_global_cap(server, keys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "MAX_VMS", 3)
    for _ in range(3):
        assert call(server, "POST", "/vms", {}, token=keys["ops"])[0] == 201
    assert call(server, "POST", "/vms", {}, token=keys["ops"])[0] == 503


def test_me(server, keys):  # noqa: F811
    call(server, "POST", "/vms", {}, token=keys["acme"])
    assert call(server, "GET", "/me", token=keys["acme"])[1] == {"client": "acme", "admin": False,
                                                                  "max_vms": 2, "vms": 1, "plan": "custom", "packs": 0, "max_lifetime_s": api.MAX_LIFETIME_PAID_S,
                                                                  "inference": {"spent_usd": 0, "budget_usd": api.INFERENCE_BUDGET_PRO_USD}}
    assert call(server, "GET", "/me", token=keys["ops"])[1]["max_vms"] is None


def test_usage_is_scoped_to_client(server, keys):  # noqa: F811
    for who in ("acme", "beta"):
        vid = call(server, "POST", "/vms", {}, token=keys[who])[1]["id"]
        call(server, "DELETE", f"/vms/{vid}", token=keys[who])
    assert [u["client"] for u in call(server, "GET", "/usage", token=keys["acme"])[1]] == ["acme"]
    assert sorted(u["client"] for u in call(server, "GET", "/usage", token=keys["ops"])[1]) == ["acme", "beta"]


def test_quota_change_rotate_and_revoke(server, keys):  # noqa: F811
    api.set_client_quota("beta", 2)
    assert api.authenticate(f"Bearer {keys['beta']}")["max_vms"] == 2
    new = api.rotate_client_key("beta")
    assert call(server, "GET", "/me", token=keys["beta"])[0] == 401
    assert call(server, "GET", "/me", token=new)[0] == 200
    api.revoke_client("beta")
    assert call(server, "GET", "/me", token=new)[0] == 401
    with pytest.raises(ValueError, match="unknown client"):
        api.revoke_client("personne")


def test_cli(host, capsys):
    api.main(["client", "add", "acme", "--max-vms", "3"])
    key = capsys.readouterr().out.strip()
    assert api.authenticate(f"Bearer {key}")["max_vms"] == 3
    api.main(["client", "add", "ops", "--admin"])
    capsys.readouterr()
    api.main(["client", "quota", "acme", "7"])
    api.main(["client", "revoke", "ops"])
    api.main(["client", "list"])
    out = capsys.readouterr().out
    assert "acme" in out and "7 VM" in out and "revoked" in out
    with pytest.raises(SystemExit, match="already exists"):
        api.main(["client", "add", "acme"])
