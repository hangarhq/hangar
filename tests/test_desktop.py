"""Desktop image: XFCE + Chromium + code-server, reached through preview URLs; open WebSockets keep it awake."""
import os

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)


@pytest.fixture
def desktop_image(host):
    path = api.image_path("desktop")
    with open(path, "wb") as f:
        f.truncate(3 * 2**30)
    return path


def test_desktop_vm_boots_from_the_desktop_image_with_desktop_defaults(server, host, desktop_image):
    s, vm = call(server, "POST", "/vms", {"image": "desktop"})
    assert s == 201 and vm["image"] == "desktop" and vm["mem_mib"] == 2048 and vm["vcpus"] == 2
    cp = [c for c in host.commands if c[0] == "cp"][-1]
    assert cp[-2] == desktop_image
    assert call(server, "POST", "/vms", {})[1]["image"] == "base"


def test_desktop_image_is_validated(server, host, desktop_image):
    assert call(server, "POST", "/vms", {"image": "windows"})[0] == 400
    assert call(server, "POST", "/vms", {"image": "desktop", "mem_mib": 1024})[0] == 400
    os.remove(desktop_image)
    assert call(server, "POST", "/vms", {"image": "desktop"})[0] == 503


def test_desktop_is_a_paid_feature(server, desktop_image):
    free = api.add_client("free-x-example.org-abc123", max_vms=1)
    s, out = call(server, "POST", "/vms", {"image": "desktop"}, token=free)
    assert s == 403 and "Pro" in out["error"]


def test_start_desktop_exposes_desktop_and_ide(server, host, desktop_image):
    vid = call(server, "POST", "/vms", {"image": "desktop"})[1]["id"]
    s, out = call(server, "POST", f"/vms/{vid}/desktop")
    assert s == 200
    assert out["desktop_url"].startswith(f"https://{api.DESKTOP_PORT}-") and out["ide_url"].startswith(f"https://{api.IDE_PORT}-")
    assert any(c[0] == "ssh" and "hangar-desktop start" in c[-1] for c in host.commands)
    assert {p["port"] for p in call(server, "GET", f"/vms/{vid}")[1]["ports"]} == {api.DESKTOP_PORT, api.IDE_PORT}
    host.ssh_result = (0, "/9j/4AAQ\nSkZJRg==\n", "")
    s, shot = call(server, "GET", f"/vms/{vid}/screenshot")
    assert s == 200 and shot == {"mime": "image/jpeg", "data": "/9j/4AAQSkZJRg=="}


def test_desktop_routes_need_a_desktop_vm(server, host):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    assert call(server, "POST", f"/vms/{vid}/desktop")[0] == 409
    assert call(server, "GET", f"/vms/{vid}/screenshot")[0] == 409


def test_failed_start_is_reported(server, host, desktop_image):
    vid = call(server, "POST", "/vms", {"image": "desktop"})[1]["id"]
    host.ssh_result = (1, "", "Xvnc: cannot start")
    s, out = call(server, "POST", f"/vms/{vid}/desktop")
    assert s == 502 and "Xvnc" in out["error"]


def tcp_line(ip, port, state="01"):
    a, b, c, d = (int(x) for x in ip.split("."))
    rem = f"{d:02X}{c:02X}{b:02X}{a:02X}:{port:04X}"
    return f"   0: 0100007F:C350 {rem} {state} 00000000:00000000 00:00000000 00000000     0        0 1"


def test_open_preview_connection_keeps_the_vm_awake(server, host, clock, monkeypatch, tmp_path):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    other = call(server, "POST", "/vms", {})[1]["id"]
    call(server, "POST", f"/vms/{vid}/ports", {"port": 6080})
    call(server, "POST", f"/vms/{other}/ports", {"port": 3000})
    ip, oip = api.VMS[vid]["ip"], api.VMS[other]["ip"]
    (tmp_path / "net").mkdir()
    (tmp_path / "net" / "tcp").write_text("  sl  local_address rem_address   st\n" + "\n".join([
        tcp_line(ip, 6080),            # a desktop open in a browser tab
        tcp_line(oip, 22),             # ssh is not a preview
        tcp_line(oip, 3000, "06"),     # TIME_WAIT: closed
    ]) + "\n")
    monkeypatch.setattr(api, "PROC_ROOT", str(tmp_path))
    clock.advance(api.IDLE_PAUSE_S + 1)
    api.reap_once()
    assert api.VMS[vid]["state"] == "running"
    assert api.VMS[other]["state"] == "hibernated"
