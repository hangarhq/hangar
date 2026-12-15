"""Micro VM lifecycle: creation, exec, pause, hibernation, resume, destruction."""
import json
import os
import subprocess

import pytest

import microvm_api as api


def test_create_configures_host_and_boots(host):
    vm = api.create_vm(mem_mib=2048, vcpus=2)
    assert vm["state"] == "running"
    assert vm["ip"] == "10.200.0.6" and vm["mem_mib"] == 2048 and vm["vcpus"] == 2
    assert isinstance(vm["boot_ms"], int)
    tap = f"fc-{vm['id']}"
    vdir = f"{api.VMS_DIR}/{vm['id']}"
    assert ["cp", "--reflink=auto", "--sparse=always", api.BASE_ROOTFS, f"{vdir}/rootfs.ext4"] in host.commands
    assert ["ip", "tuntap", "add", "dev", tap, "mode", "tap"] in host.commands
    assert ["ip", "addr", "add", "10.200.0.5/30", "dev", tap] in host.commands
    assert ["ip", "link", "set", tap, "up"] in host.commands
    assert host.cmds("nft") == []                     # Internet off by default
    with open(f"{vdir}/config.json") as f:
        cfg = json.load(f)
    assert cfg["machine-config"] == {"vcpu_count": 2, "mem_size_mib": 2048}
    assert cfg["network-interfaces"][0]["host_dev_name"] == tap
    assert cfg["network-interfaces"][0]["guest_mac"] == "06:00:0a:c8:00:06"
    assert "fcip=10.200.0.6,10.200.0.5" in cfg["boot-source"]["boot_args"]
    assert host.popens[0] == [api.FC_BIN, "--api-sock", f"{vdir}/api.sock", "--config-file", f"{vdir}/config.json"]


def test_create_with_internet_adds_tap_to_nft_set(host):
    vm = api.create_vm(internet=True)
    assert host.cmds("nft") == [["nft", "add", "element", "inet", "microvm", "allowed_ifaces",
                                 "{", f"fc-{vm['id']}", "}"]]


def test_slots_are_unique_and_reused(host):
    a, b = api.create_vm(), api.create_vm()
    assert (a["ip"], b["ip"]) == ("10.200.0.6", "10.200.0.10")
    api.destroy_vm(a["id"])
    c = api.create_vm()
    assert c["ip"] == "10.200.0.6"


@pytest.mark.parametrize("mem, vcpus", [(64, 1), (10**6, 1), (1024, 0), (1024, 99), ("1024", 1), (1024, True)])
def test_create_rejects_bad_sizes(host, mem, vcpus):
    with pytest.raises(api.ApiError) as e:
        api.create_vm(mem_mib=mem, vcpus=vcpus)
    assert e.value.status == 400
    assert host.popens == []


def test_capacity_limit(host, monkeypatch):
    monkeypatch.setattr(api, "MAX_VMS", 2)
    api.create_vm()
    api.create_vm()
    with pytest.raises(api.ApiError) as e:
        api.create_vm()
    assert e.value.status == 503


def test_failed_launch_releases_everything(host):
    host.fail_cmd = ["ip", "addr", "add"]
    with pytest.raises(subprocess.CalledProcessError):
        api.create_vm(internet=True)
    assert api.VMS == {} and api.PENDING == {}
    assert os.listdir(api.VMS_DIR) == []              # directory and disk removed
    tap_del = [c for c in host.commands if c[:3] == ["ip", "link", "del"]]
    assert len(tap_del) == 1                          # the created tap is deleted
    host.fail_cmd = None
    assert api.create_vm()["ip"] == "10.200.0.6"      # the slot is released


def test_boot_timeout_destroys_vm_without_billing(host):
    host.ssh_up = False
    with pytest.raises(RuntimeError, match="did not boot"):
        api.create_vm()
    assert api.VMS == {}
    assert host.procs[0].poll() is not None           # Firecracker killed
    assert os.listdir(api.VMS_DIR) == []
    assert api.usage() == []


def test_exec_runs_ssh_with_host_key(host):
    vm = api.create_vm()
    r = api.exec_vm(vm["id"], "python3 -c 'print(42)'")
    assert r == {"exit_code": 0, "stdout": "42\n", "stderr": ""}
    ssh = host.cmds("ssh")[0]
    assert ssh[ssh.index("-i") + 1] == api.SSH_KEY
    assert ssh[-2] == f"root@{vm['ip']}"
    # The command runs in the client's bounded command group, quoted.
    import shlex
    assert ssh[-1].startswith("exec systemd-run --quiet --scope --slice=hangar-agent.slice ")
    assert shlex.split(ssh[-1])[-3:] == ["bash", "-c", "python3 -c 'print(42)'"]


def test_exec_reports_vm_that_no_longer_answers(host):
    vm = api.create_vm()
    assert api.public(api.get_vm(vm["id"]))["responsive"] is True
    host.ssh_result = (255, "", "kex_exchange_identification: read: Connection reset by peer")
    with pytest.raises(api.ApiError) as e:
        api.exec_vm(vm["id"], "true")
    assert e.value.status == 503
    assert api.public(api.get_vm(vm["id"]))["responsive"] is False
    host.ssh_result = (255, "", "mon script a fini avec 255")      # exit code 255 from the command itself
    assert api.exec_vm(vm["id"], "exit 255")["exit_code"] == 255
    assert api.public(api.get_vm(vm["id"]))["responsive"] is True


def test_internet_can_be_toggled_on_a_live_vm(host):
    vm = api.create_vm()
    tap = api.get_vm(vm["id"])["tap"]
    assert api.set_internet(vm["id"], True)["internet"] is True
    assert ["nft", "add", "element", "inet", "microvm", "allowed_ifaces", "{", tap, "}"] in host.cmds("nft")
    n = len(host.cmds("nft"))
    api.set_internet(vm["id"], True)                               # already open: nothing to do
    assert len(host.cmds("nft")) == n
    assert api.set_internet(vm["id"], False)["internet"] is False
    assert host.cmds("nft")[-1][:2] == ["nft", "delete"]


def test_exec_updates_activity_and_unknown_vm(host, clock):
    vm = api.create_vm()
    clock.advance(100)
    api.exec_vm(vm["id"], "true")
    assert api.VMS[vm["id"]]["last_active"] == clock.t
    with pytest.raises(api.ApiError) as e:
        api.exec_vm("inconnue", "true")
    assert e.value.status == 404


def test_pause_and_resume(host):
    vm = api.create_vm()
    fc = host.fcs()[0]
    assert api.pause_vm(vm["id"])["state"] == "paused"
    assert fc.state == "Paused"
    assert api.pause_vm(vm["id"])["state"] == "paused"   # idempotent, no second call
    assert [c for c in fc.calls if c[1] == "/vm"] == [("PATCH", "/vm", {"state": "Paused"})]
    assert api.resume_vm(vm["id"])["state"] == "running"
    assert fc.state == "Running"


def test_exec_on_paused_vm_resumes_it(host):
    vm = api.create_vm()
    api.pause_vm(vm["id"])
    assert api.exec_vm(vm["id"], "echo")["exit_code"] == 0
    assert api.VMS[vm["id"]]["state"] == "running"


def test_hibernate_snapshots_and_frees_process(host):
    vm = api.create_vm()
    proc = host.procs[0]
    out = api.hibernate_vm(vm["id"])
    assert out["state"] == "hibernated"
    assert proc.poll() is not None                    # RAM released: process stopped
    snap = [c for c in proc.fc.calls if c[1] == "/snapshot/create"][0][2]
    assert snap["snapshot_type"] == "Full"
    assert os.path.exists(snap["snapshot_path"]) and os.path.exists(snap["mem_file_path"])
    assert api.hibernate_vm(vm["id"])["state"] == "hibernated"   # idempotent


def test_resume_from_hibernation_restores_snapshot(host):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    assert os.path.exists(api.VMS[vm["id"]]["api_sock"])      # stale socket left behind by the kill
    out = api.resume_vm(vm["id"])
    assert out["state"] == "running" and isinstance(out["restore_ms"], int)
    vdir = f"{api.VMS_DIR}/{vm['id']}"
    assert host.popens[1] == [api.FC_BIN, "--api-sock", f"{vdir}/api.sock"]
    fc = host.procs[1].fc
    load = fc.calls[0]
    assert load[:2] == ("PUT", "/snapshot/load") and load[2]["resume_vm"] is True
    assert fc.state == "Running" and fc.ip == vm["ip"]
    assert api.exec_vm(vm["id"], "true")["exit_code"] == 0


def test_exec_on_hibernated_vm_restores_it(host):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    assert api.exec_vm(vm["id"], "true")["exit_code"] == 0
    assert api.VMS[vm["id"]]["state"] == "running"


def test_second_hibernation_does_not_overwrite_mapped_memory(host):
    # Fixed bug: the 2nd hibernation rewrote vm.mem, still mapped by the restored Firecracker.
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    api.resume_vm(vm["id"])
    assert api.hibernate_vm(vm["id"])["state"] == "hibernated"
    files = sorted(f for f in os.listdir(f"{api.VMS_DIR}/{vm['id']}") if f.startswith("vm"))
    assert files == ["vm2.mem", "vm2.snap"]           # the previous generation is removed
    assert api.resume_vm(vm["id"])["state"] == "running"


def test_failed_restore_kills_process_and_stays_hibernated(host):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    host.fail_next["/snapshot/load"] = 1
    with pytest.raises(RuntimeError, match="snapshot/load"):
        api.resume_vm(vm["id"])
    assert host.procs[1].poll() is not None           # no orphaned Firecracker
    assert api.VMS[vm["id"]]["state"] == "hibernated"
    assert api.resume_vm(vm["id"])["state"] == "running"   # retry is possible


def test_failed_snapshot_leaves_vm_paused(host):
    vm = api.create_vm()
    host.fail_next["/snapshot/create"] = 1
    with pytest.raises(RuntimeError):
        api.hibernate_vm(vm["id"])
    assert api.VMS[vm["id"]]["state"] == "paused"
    assert host.procs[0].poll() is None


def test_destroy_cleans_host_and_records_usage(host):
    vm = api.create_vm(internet=True)
    tap = f"fc-{vm['id']}"
    assert api.destroy_vm(vm["id"]) is True
    assert host.procs[0].poll() is not None
    assert ["ip", "link", "del", tap] in host.commands
    assert ["nft", "delete", "element", "inet", "microvm", "allowed_ifaces", "{", tap, "}"] in host.commands
    assert not os.path.exists(f"{api.VMS_DIR}/{vm['id']}")
    assert api.VMS == {}
    assert api.usage()[0]["vms"] == 1
    assert api.destroy_vm(vm["id"]) is False


def test_destroy_hibernated_vm(host):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    assert api.destroy_vm(vm["id"]) is True
    assert not os.path.exists(f"{api.VMS_DIR}/{vm['id']}")


def test_operations_on_destroyed_vm_are_404(host):
    vm = api.create_vm()
    vm_obj = api.VMS[vm["id"]]
    api.destroy_vm(vm["id"])
    for fn in (api.pause_vm, api.hibernate_vm, api.resume_vm):
        with pytest.raises(api.ApiError) as e:
            fn(vm["id"])
        assert e.value.status == 404
    with pytest.raises(api.ApiError) as e:   # object still referenced by a late thread
        api._require(vm_obj, "running")
    assert e.value.status == 404


def test_fc_call_raises_on_error_status(host):
    vm = api.create_vm()
    with pytest.raises(RuntimeError, match="400"):
        api.fc_call(api.VMS[vm["id"]], "PUT", "/inconnu", {})


# ---------- a command that fails on the network in a VM without internet: the response says why ----------

def test_exec_explains_network_errors_when_the_vm_has_no_internet(host):
    vm = api.create_vm()
    host.ssh_result = (6, "", "curl: (6) Could not resolve host: pypi.org")
    r = api.exec_vm(vm["id"], "curl https://pypi.org")
    assert r["exit_code"] == 6 and "no internet access" in r["hint"] and "set_internet" in r["hint"]
    host.ssh_result = (1, "", "ZeroDivisionError: division by zero")        # other failure: no hint
    assert "hint" not in api.exec_vm(vm["id"], "python3 x.py")
    host.ssh_result = (0, "Could not resolve host", "")                     # success: no hint
    assert "hint" not in api.exec_vm(vm["id"], "grep host notes.txt")


def test_exec_gives_no_network_hint_when_internet_is_on(host):
    vm = api.create_vm(internet=True)
    host.ssh_result = (6, "", "curl: (6) Could not resolve host: nope.invalid")
    assert "hint" not in api.exec_vm(vm["id"], "curl https://nope.invalid")


def test_network_hint_on_the_free_plan_points_to_pro(host, monkeypatch):
    monkeypatch.setattr(api, "SIGNUP_INTERNET", False)
    api.add_client("free-a-example.org-abc123", max_vms=1)
    vm = api.create_vm(client="free-a-example.org-abc123")
    host.ssh_result = (1, "", "pip: Temporary failure in name resolution")
    hint = api.exec_vm(vm["id"], "pip install requests")["hint"]
    assert "not included in the free plan" in hint and "/billing" in hint
