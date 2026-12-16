"""Reaper (auto-hibernation, max lifetime, dead process) and usage accounting."""
import os
import threading

import microvm_api as api


def test_idle_vm_is_hibernated(host, clock):
    vm = api.create_vm()
    clock.advance(api.IDLE_PAUSE_S - 1)
    api.reap_once()
    assert api.VMS[vm["id"]]["state"] == "running"
    clock.advance(2)
    api.reap_once()
    assert api.VMS[vm["id"]]["state"] == "hibernated"
    assert host.procs[0].poll() is not None


def test_idle_paused_vm_is_hibernated(host, clock):
    vm = api.create_vm()
    api.pause_vm(vm["id"])
    clock.advance(api.IDLE_PAUSE_S + 1)
    api.reap_once()
    assert api.VMS[vm["id"]]["state"] == "hibernated"


def test_vm_running_a_command_is_not_hibernated(host, clock):
    vm = api.create_vm()
    started, release = threading.Event(), threading.Event()
    real_run = host.run

    def slow_ssh(args, **kw):
        if args[0] == "ssh":
            started.set()
            release.wait(5)
        return real_run(args, **kw)

    host.run = slow_ssh
    api.subprocess.run = slow_ssh
    t = threading.Thread(target=api.exec_vm, args=(vm["id"], "sleep 3600", 3600))
    t.start()
    assert started.wait(5)
    clock.advance(api.IDLE_PAUSE_S + 1)
    api.reap_once()
    assert api.VMS[vm["id"]]["state"] == "running"
    release.set()
    t.join(5)
    clock.advance(api.IDLE_PAUSE_S + 1)
    api.reap_once()
    assert api.VMS[vm["id"]]["state"] == "hibernated"


def test_lifetime_exceeded_destroys_vm(host, clock):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    clock.advance(api.MAX_LIFETIME_S + 1)
    api.reap_once()
    assert vm["id"] not in api.VMS
    assert api.usage()[0]["vms"] == 1


def test_crashed_firecracker_is_destroyed(host, clock):
    vm = api.create_vm()
    host.procs[0].crash()
    api.reap_once()
    assert vm["id"] not in api.VMS
    assert ["ip", "link", "del", f"fc-{vm['id']}"] in host.commands


def test_reaper_error_on_one_vm_does_not_stop_others(host, clock):
    a, b = api.create_vm(), api.create_vm()
    host.fail_next["/vm"] = 1                         # pausing the first VM fails
    clock.advance(api.IDLE_PAUSE_S + 1)
    api.reap_once()
    states = sorted(api.VMS[i]["state"] for i in (a["id"], b["id"]))
    assert states == ["hibernated", "running"]


def test_usage_counts_only_running_time(host, clock):
    vm = api.create_vm(mem_mib=2048)
    clock.advance(100)                                # 100 s running
    api.pause_vm(vm["id"])
    clock.advance(50)                                 # paused: not counted
    api.resume_vm(vm["id"])
    clock.advance(30)                                 # 30 s
    assert api.public(api.VMS[vm["id"]])["running_s"] == 130
    api.hibernate_vm(vm["id"])
    clock.advance(200)                                # hibernated: not counted
    api.resume_vm(vm["id"])
    clock.advance(20)                                 # 20 s
    api.destroy_vm(vm["id"])
    [u] = api.usage()
    assert u["client"] == "default" and u["vms"] == 1
    assert u["vm_hours"] == round(150 / 3600, 3)
    assert u["gb_hours"] == round(150 * 2 / 3600, 3)


def test_usage_groups_by_client(host, clock):
    for client in ("acme", "acme", "beta"):
        vm = api.create_vm(client=client)
        clock.advance(3600)
        api.destroy_vm(vm["id"])
    by = {u["client"]: u for u in api.usage()}
    assert by["acme"]["vms"] == 2 and by["acme"]["vm_hours"] == 2.0
    assert by["beta"]["vms"] == 1 and by["beta"]["gb_hours"] == 1.0


def test_destroy_all_bills_and_cleans_every_vm(host, clock):
    # Service shutdown: under the jailer, systemd does not kill the Firecracker processes, so the API must.
    a, b = api.create_vm(client="acme"), api.create_vm(client="acme")
    api.hibernate_vm(b["id"])
    clock.advance(3600)
    assert api.destroy_all() == 2
    assert api.VMS == {} and all(p.returncode is not None for p in host.procs)
    assert os.listdir(api.VMS_DIR) == []
    assert api.usage("acme")[0]["vms"] == 2 and api.usage("acme")[0]["vm_hours"] == 1.0


def test_usage_row_survives_a_busy_database(host, monkeypatch):
    real, calls = api.db, []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise api.sqlite3.OperationalError("database is locked")
        return real()
    monkeypatch.setattr(api, "db", flaky)
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    api.record_usage(("v-busy", "test", 512, 1, 1.0, 2.0, 1.0, "base"))
    monkeypatch.setattr(api, "db", real)
    con = api.db()
    assert con.execute("SELECT client FROM usage WHERE vm = 'v-busy'").fetchone() == ("test",) and len(calls) == 3
    con.close()
