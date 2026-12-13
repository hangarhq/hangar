"""Accord de sous-traitance (DPA) : version publique, acceptation datée par client, rien d'écrasé."""
import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture réutilisée)


@pytest.fixture(autouse=True)
def published(monkeypatch):
    monkeypatch.setattr(api, "DPA_PUBLISHED", True)


def test_dpa_routes_hidden_until_published(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "DPA_PUBLISHED", False)
    assert call(server, "GET", "/dpa", token="")[0] == 401
    assert call(server, "POST", "/dpa/accept", {})[0] == 404
    assert "dpa" not in call(server, "GET", "/me")[1]


@pytest.fixture
def keys(server):  # noqa: F811
    return {"acme": api.add_client("acme"), "ops": api.add_client("ops", max_vms=0, admin=True)}


def sign(server, key, **over):  # noqa: F811
    body = {"version": api.DPA_VERSION, "company": "Acme SAS", "name": "Ada Martin", "title": "CTO", **over}
    return call(server, "POST", "/dpa/accept", body, token=key)


def test_dpa_info_is_public(server):  # noqa: F811
    s, info = call(server, "GET", "/dpa", token="")
    assert s == 200 and info["version"] == api.DPA_VERSION and info["url"].startswith("https://")
    assert "accepted" not in info


def test_accept_requires_a_key(server):  # noqa: F811
    assert sign(server, "")[0] == 401


def test_accept_and_read_back(server, keys):  # noqa: F811
    assert call(server, "GET", "/me", token=keys["acme"])[1]["dpa"] is None
    s, r = sign(server, keys["acme"])
    assert s == 200
    a = r["accepted"]
    assert (a["version"], a["company"], a["name"], a["title"]) == (api.DPA_VERSION, "Acme SAS", "Ada Martin", "CTO")
    assert a["accepted_at"].endswith("Z")
    assert call(server, "GET", "/me", token=keys["acme"])[1]["dpa"] == a
    assert call(server, "GET", "/dpa", token=keys["acme"])[1]["accepted"] == a


def test_accepting_again_keeps_the_first_record(server, keys):  # noqa: F811
    first = sign(server, keys["acme"])[1]["accepted"]
    again = sign(server, keys["acme"], company="Autre", name="Bob")[1]["accepted"]
    assert again == first


def test_wrong_version_is_refused(server, keys):  # noqa: F811
    s, r = sign(server, keys["acme"], version="2000-01-01")
    assert s == 409 and api.DPA_VERSION in r["error"]
    assert call(server, "GET", "/me", token=keys["acme"])[1]["dpa"] is None


@pytest.mark.parametrize("over", [{"company": ""}, {"name": "  "}, {"company": 3}, {"name": "x" * 201},
                                  {"title": "a\nb"}, {"company": None}])
def test_bad_fields_are_refused(server, keys, over):  # noqa: F811
    assert sign(server, keys["acme"], **over)[0] == 400


def test_title_is_optional(server, keys):  # noqa: F811
    body = {"version": api.DPA_VERSION, "company": "Acme SAS", "name": "Ada Martin"}
    s, r = call(server, "POST", "/dpa/accept", body, token=keys["acme"])
    assert s == 200 and r["accepted"]["title"] is None


def test_admin_list(server, keys):  # noqa: F811
    sign(server, keys["acme"])
    assert call(server, "GET", "/admin/dpa", token=keys["acme"])[0] == 403
    s, rows = call(server, "GET", "/admin/dpa", token=keys["ops"])
    assert s == 200 and [(r["client"], r["company"]) for r in rows] == [("acme", "Acme SAS")]
