"""Public health of the VM API (the site's status page)."""
import http.client
import json

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)


def health(server, key=None):
    key = api.add_client("ops-health", admin=True) if key is None and not any(c["name"] == "ops-health" for c in api.list_clients()) else key
    key = key or api.rotate_client_key("ops-health")
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("GET", "/health", headers={"Authorization": f"Bearer {key}"} if key != "public" else {})
    r = conn.getresponse()
    out, headers = json.loads(r.read()), dict(r.getheaders())
    conn.close()
    return r.status, out, headers


def ready(monkeypatch, tmp_path):
    f = tmp_path / "x"
    f.write_text("")
    for name in ("FC_BIN", "KERNEL", "BASE_ROOTFS"):
        monkeypatch.setattr(api, name, str(f))
    monkeypatch.setattr(api, "HEALTH", {"reaped": api.time.time(), "boot_ok": None})


def test_health_is_public_and_reveals_no_load(server, monkeypatch, tmp_path):
    ready(monkeypatch, tmp_path)
    call(server, "POST", "/vms", {})
    status, out, headers = health(server)
    assert status == 200 and out["status"] == "ok" and all(out["checks"].values())
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert set(out) == {"status", "checks"} and all(isinstance(v, bool) for v in out["checks"].values())


def test_health_degrades_when_images_are_missing_or_lifecycle_stops(server, monkeypatch, tmp_path):
    ready(monkeypatch, tmp_path)
    monkeypatch.setattr(api, "KERNEL", str(tmp_path / "absent"))
    status, out, _ = health(server)
    assert status == 503 and out["status"] == "degraded" and out["checks"]["images"] is False
    ready(monkeypatch, tmp_path)
    monkeypatch.setattr(api, "STARTED", api.time.time() - 3600)
    monkeypatch.setattr(api, "HEALTH", {"reaped": api.time.time() - 600, "boot_ok": None})
    assert health(server)[1]["checks"]["lifecycle"] is False


def test_health_reports_a_failed_boot_but_not_a_refused_request(server, monkeypatch, tmp_path, host):
    ready(monkeypatch, tmp_path)
    assert call(server, "POST", "/vms", {"mem_mib": 1})[0] == 400              # invalid request: the API is fine
    assert health(server)[0] == 200
    host.ssh_up = False
    monkeypatch.setattr(api, "BOOT_TIMEOUT_S", 0.2)
    assert call(server, "POST", "/vms", {})[0] == 500                           # the VM does not start
    assert health(server)[1]["checks"]["last_boot"] is False
    host.ssh_up = True
    assert call(server, "POST", "/vms", {})[0] == 201
    assert health(server)[0] == 200


def test_public_health_is_a_single_word(server, monkeypatch, tmp_path):
    ready(monkeypatch, tmp_path)
    assert health(server, "public")[1] == {"status": "ok"}
    assert health(server, server.key)[1] == {"status": "ok"}                   # a client key sees no more than that
    monkeypatch.setattr(api, "KERNEL", str(tmp_path / "absent"))
    status, out, _ = health(server, "public")
    assert status == 503 and out == {"status": "degraded"}
