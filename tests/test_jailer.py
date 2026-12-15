"""Launch through the Firecracker jailer (MICROVM_JAILER=1): chroot, dedicated uid, cpu.max cgroup."""
import json
import os

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401


@pytest.fixture
def jailed(host, monkeypatch):
    monkeypatch.setattr(api, "JAILER", True)
    host.chowns = []
    monkeypatch.setattr(api.os, "chown", lambda path, uid, gid: host.chowns.append((path, uid, gid)))
    return host


def root_of(vm_id):
    return f"{api.JAILER_CHROOT_BASE}/firecracker/{vm_id}/root"


def test_jailed_launch(jailed):
    vm = api.create_vm(mem_mib=512, vcpus=0.5)
    root, uid = root_of(vm["id"]), api.JAILER_UID_BASE + 1
    assert jailed.popens[0] == [
        api.JAILER_BIN, "--id", vm["id"], "--exec-file", api.FC_BIN, "--uid", str(uid), "--gid", str(uid),
        "--chroot-base-dir", api.JAILER_CHROOT_BASE, "--cgroup-version", "2",
        "--parent-cgroup", api.JAILER_PARENT_CGROUP, "--cgroup", "cpu.max=50000 100000",
        "--", "--api-sock", "/api.sock", "--config-file", "/config.json"]
    with open(f"{root}/config.json") as f:
        cfg = json.load(f)
    assert cfg["boot-source"]["kernel_image_path"] == "/vmlinux"
    assert cfg["drives"][0]["path_on_host"] == "/rootfs.ext4"
    assert cfg["machine-config"]["vcpu_count"] == 1
    assert os.stat(f"{root}/vmlinux").st_ino == os.stat(api.KERNEL).st_ino   # hard link, not a copy
    assert (root, uid, uid) in jailed.chowns and (f"{root}/rootfs.ext4", uid, uid) in jailed.chowns
    assert all(p != f"{root}/vmlinux" for p, *_ in jailed.chowns)            # the shared kernel stays owned by root
    assert ["ip", "tuntap", "add", "dev", f"fc-{vm['id']}", "mode", "tap",
            "user", str(uid), "group", str(uid)] in jailed.commands
    assert jailed.cgroups[f"{api.CGROUP_ROOT}/{api.JAILER_PARENT_CGROUP}/{vm['id']}"] == {"cpu.max": "50000 100000"}
    assert vm["vcpus"] == 0.5 and vm["state"] == "running"
    assert api.exec_vm(vm["id"], "true")["exit_code"] == 0


def test_each_vm_gets_its_own_uid(jailed):
    api.create_vm(vcpus=1)
    api.create_vm(vcpus=1)
    assert [r["--uid"] for r in jailed.jailer_runs] == [str(api.JAILER_UID_BASE + 1), str(api.JAILER_UID_BASE + 2)]


@pytest.mark.parametrize("vcpus, count, quota", [(0.5, 1, "50000"), (1, 1, "100000"), (1.5, 2, "150000"),
                                                 (0.25, 1, "25000"), (2, 2, "200000")])
def test_cpu_limit(jailed, vcpus, count, quota):
    vm = api.create_vm(vcpus=vcpus)
    with open(f"{root_of(vm['id'])}/config.json") as f:
        assert json.load(f)["machine-config"]["vcpu_count"] == count
    assert jailed.jailer_runs[0]["--cgroup"] == f"cpu.max={quota} 100000"


@pytest.mark.parametrize("vcpus", [0.05, 0, -1, 99, "0.5", True, float("nan")])
def test_bad_vcpus_with_jailer(jailed, vcpus):
    with pytest.raises(api.ApiError) as e:
        api.create_vm(vcpus=vcpus)
    assert e.value.status == 400


def test_fractional_vcpus_need_jailer(host):
    with pytest.raises(api.ApiError, match="jailer"):
        api.create_vm(vcpus=0.5)
    assert api.create_vm(vcpus=2.0)["vcpus"] == 2


def test_default_vcpus_over_http(jailed, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "DEFAULT_VCPUS", 0.5)
    assert call(server, "POST", "/vms", {})[1]["vcpus"] == 0.5


def test_jailed_hibernate_and_resume(jailed):
    vm = api.create_vm()
    root = root_of(vm["id"])
    api.hibernate_vm(vm["id"])
    snap = [c for c in jailed.procs[0].fc.calls if c[1] == "/snapshot/create"][0][2]
    assert (snap["snapshot_path"], snap["mem_file_path"]) == ("/vm1.snap", "/vm1.mem")
    assert os.path.exists(f"{root}/vm1.mem")
    # Restarting the jailer on the same chroot: /dev, the copied binary and the previous session's cgroup
    # must be removed, otherwise the real jailer fails (mknod on an existing node).
    out = api.resume_vm(vm["id"])
    assert out["state"] == "running"
    assert jailed.popens[1][-3:] == ["--", "--api-sock", "/api.sock"]
    load = jailed.procs[1].fc.calls[0][2]
    assert load["snapshot_path"] == "/vm1.snap" and load["mem_backend"]["backend_path"] == "/vm1.mem"
    api.hibernate_vm(vm["id"])
    assert api.resume_vm(vm["id"])["state"] == "running"
    assert sorted(f for f in os.listdir(root) if f.endswith((".snap", ".mem"))) == ["vm2.mem", "vm2.snap"]


def test_jailed_resume_failure_is_reported(jailed, monkeypatch):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    monkeypatch.setattr(api, "_reset_jail", lambda vm: None)   # without cleanup, the jailer fails
    with pytest.raises(RuntimeError, match="exited at startup"):
        api.resume_vm(vm["id"])
    assert api.VMS[vm["id"]]["state"] == "hibernated"


def test_jailed_destroy_removes_chroot_and_cgroup(jailed):
    vm = api.create_vm()
    api.destroy_vm(vm["id"])
    assert not os.path.exists(f"{api.JAILER_CHROOT_BASE}/firecracker/{vm['id']}")
    assert not os.path.exists(f"{api.CGROUP_ROOT}/{api.JAILER_PARENT_CGROUP}/{vm['id']}")


def test_jailed_failed_launch_cleans_chroot(jailed):
    jailed.fail_cmd = ["ip", "tuntap"]
    with pytest.raises(Exception):
        api.create_vm()
    assert os.listdir(f"{api.JAILER_CHROOT_BASE}/firecracker") == []


def test_prepare_jailer_host(host, monkeypatch):
    jailer = f"{host.workdir}/jailer"
    monkeypatch.setattr(api, "JAILER_BIN", jailer)
    with pytest.raises(SystemExit, match="is missing"):
        api.prepare_jailer_host()
    with open(jailer, "w") as f:
        f.write("#!/bin/sh\n")
    os.chmod(jailer, 0o755)
    with pytest.raises(SystemExit, match="cgroup v2"):
        api.prepare_jailer_host()
    os.makedirs(api.CGROUP_ROOT)
    open(f"{api.CGROUP_ROOT}/cgroup.controllers", "w").close()
    api.prepare_jailer_host()
    for d in (api.CGROUP_ROOT, f"{api.CGROUP_ROOT}/{api.JAILER_PARENT_CGROUP}"):
        with open(f"{d}/cgroup.subtree_control") as f:
            assert f.read() == "+cpu"
    assert os.path.isdir(api.JAILER_CHROOT_BASE)
