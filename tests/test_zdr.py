"""Zéro rétention des données client : volume chiffré à clé éphémère, pas de swap, pas de core dump,
pas de journalisation du contenu, nettoyage des orphelins au démarrage."""
import os
import resource

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401


@pytest.fixture
def zdr(host, monkeypatch):
    monkeypatch.setattr(api, "ZDR", True)
    return host


def all_files(root):
    for d, _, files in os.walk(root):
        for f in files:
            path = os.path.join(d, f)
            if os.path.isfile(path):          # pas les sockets
                yield path


def test_vm_lives_in_encrypted_volume(zdr):
    vm = api.create_vm(mem_mib=1024)
    v = api.VMS[vm["id"]]
    name, img = f"hangar-{vm['id']}", f"{api.CRYPT_DIR}/{vm['id']}.img"
    vdir = f"{api.VMS_DIR}/{vm['id']}"
    opens = [c for c in zdr.commands if c[:2] == ["cryptsetup", "open"]]
    assert opens == [["cryptsetup", "open", "--type", "plain", "--cipher", "aes-xts-plain64", "--key-size", "512",
                      "--key-file", "-", "--keyfile-size", "64", img, name]]
    # Ordre : volume ouvert, formaté et monté AVANT que la moindre donnée de la VM soit écrite.
    i_mount = zdr.commands.index(["mount", "-o", "nosuid,noatime", f"{api.DEV_MAPPER}/{name}", vdir])
    i_cp = next(i for i, c in enumerate(zdr.commands) if c[0] == "cp")
    assert zdr.commands.index(opens[0]) < i_mount < i_cp
    assert ["mkfs.ext4", "-q", "-m", "0", "-E", "nodiscard,lazy_itable_init=1,lazy_journal_init=1",
            f"{api.DEV_MAPPER}/{name}"] in zdr.commands
    st = os.stat(img)
    assert st.st_mode & 0o777 == 0o600
    assert st.st_size == 2 * 2**30 + 2 * 1024 * 2**20 + 256 * 2**20     # disque + 2 snapshots RAM + marge
    assert st.st_blocks * 512 < 2**20                                   # fichier creux
    assert v["dir"] in zdr.mounts and name in zdr.mappings


def test_key_is_never_kept_or_written(zdr, server):  # noqa: F811
    vid = call(server, "POST", "/vms", {})[1]["id"]
    call(server, "POST", f"/vms/{vid}/hibernate")
    [(_, key)] = zdr.stdin_inputs
    assert len(key) == 64 and len(set(key)) > 16                         # aléatoire
    assert all(key.hex() not in " ".join(c) for c in zdr.commands)       # jamais en argument (visible dans ps)
    v = api.VMS[vid]
    assert not any(isinstance(x, bytes) and key in x for x in v.values())  # l'API ne la garde pas
    for path in all_files(zdr.workdir):                                  # ni sur disque
        with open(path, "rb") as f:
            assert key not in f.read(), path
    assert "key" not in str(call(server, "GET", f"/vms/{vid}")[1]).lower()


def test_each_vm_gets_a_different_key(zdr):
    api.create_vm()
    api.create_vm()
    assert len({k for _, k in zdr.stdin_inputs}) == 2


def test_destroy_closes_volume_and_deletes_it(zdr):
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])                                    # RAM sur disque, dans le volume
    name, vdir = f"hangar-{vm['id']}", f"{api.VMS_DIR}/{vm['id']}"
    api.destroy_vm(vm["id"])
    i_umount = zdr.commands.index(["umount", vdir])
    i_close = zdr.commands.index(["cryptsetup", "close", name])
    assert i_umount < i_close
    assert zdr.mappings == {} and zdr.mounts == set()
    assert os.listdir(api.CRYPT_DIR) == [] and not os.path.exists(vdir)


def test_failed_launch_closes_volume(zdr):
    zdr.fail_cmd = ["ip", "tuntap"]
    with pytest.raises(Exception):
        api.create_vm()
    assert zdr.mappings == {} and zdr.mounts == set() and os.listdir(api.CRYPT_DIR) == []


def test_failed_volume_open_leaves_nothing(zdr):
    zdr.fail_cmd = ["cryptsetup", "open"]
    with pytest.raises(Exception):
        api.create_vm()
    assert os.listdir(api.CRYPT_DIR) == [] and os.listdir(api.VMS_DIR) == []
    assert api.VMS == {} and api.PENDING == {}


def test_jailed_vm_is_also_encrypted(zdr, monkeypatch):
    monkeypatch.setattr(api, "JAILER", True)
    monkeypatch.setattr(api.os, "chown", lambda *a: None)
    vm = api.create_vm()
    root = f"{api.JAILER_CHROOT_BASE}/firecracker/{vm['id']}/root"
    assert root in zdr.mounts
    api.hibernate_vm(vm["id"])
    assert api.resume_vm(vm["id"])["state"] == "running"
    api.destroy_vm(vm["id"])
    assert zdr.mounts == set() and zdr.mappings == {}


def test_zdr_off_uses_plain_directory(host):
    api.create_vm()
    assert not any(c[0] in ("cryptsetup", "mount") for c in host.commands)


def test_firecracker_never_dumps_core(host):
    seen = []
    real = host.popen

    def popen(argv, **kw):
        seen.append(kw.get("preexec_fn"))
        return real(argv, **kw)

    api.subprocess.Popen = popen
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    api.resume_vm(vm["id"])
    assert seen == [api._no_core_dump, api._no_core_dump]
    soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
    try:
        api._no_core_dump()
        assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
    finally:
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (soft, hard))
        except ValueError:
            pass


def test_commands_and_outputs_are_not_logged(zdr, server, capfd):  # noqa: F811
    vid = call(server, "POST", "/vms", {})[1]["id"]
    zdr.ssh_result = (0, "SECRET-SORTIE-CLIENT\n", "SECRET-ERREUR-CLIENT\n")
    r = call(server, "POST", f"/vms/{vid}/exec", {"cmd": "echo SECRET-COMMANDE-CLIENT"})[1]
    assert r["stdout"] == "SECRET-SORTIE-CLIENT\n"                 # le client la reçoit…
    out, err = capfd.readouterr()
    assert "POST /vms" in err                                       # …le journal HTTP existe…
    for secret in ("SECRET-COMMANDE", "SECRET-SORTIE", "SECRET-ERREUR"):   # …mais sans le contenu
        assert secret not in out and secret not in err
    with open(api.DB_PATH, "rb") as f:
        assert b"SECRET" not in f.read()


def test_swap_blocks_startup(tmp_path):
    swaps = tmp_path / "swaps"
    swaps.write_text("Filename\tType\tSize\tUsed\tPriority\n/dev/nvme1n1p4  partition\t523260\t0\t-2\n")
    with pytest.raises(SystemExit, match="swapoff"):
        api.check_zdr_host(str(swaps), str(tmp_path / "absent"))
    swaps.write_text("Filename\tType\tSize\tUsed\tPriority\n")
    api.check_zdr_host(str(swaps), str(tmp_path / "absent"))


def test_crash_collector_blocks_startup(tmp_path):
    # Avec un core_pattern en « | programme », le noyau lui envoie l'image mémoire même si RLIMIT_CORE vaut 0.
    swaps, pattern = tmp_path / "swaps", tmp_path / "core_pattern"
    swaps.write_text("Filename\tType\tSize\tUsed\tPriority\n")
    pattern.write_text("|/usr/share/apport/apport -p%p -s%s -c%c -- %E\n")
    with pytest.raises(SystemExit, match="apport"):
        api.check_zdr_host(str(swaps), str(pattern))
    for ok in ("|/bin/false\n", "core\n"):          # jeté, ou fichier soumis à RLIMIT_CORE (0 pour nos processus)
        pattern.write_text(ok)
        api.check_zdr_host(str(swaps), str(pattern))


def test_cleanup_orphans_after_crash(zdr, monkeypatch):
    # Une VM tourne, puis l'API « plante » : son état en mémoire est perdu.
    vm = api.create_vm()
    api.hibernate_vm(vm["id"])
    api.VMS.clear()
    name = f"hangar-{vm['id']}"
    # /proc simulé : un Firecracker direct, un Firecracker sous jailer, un processus sans rapport.
    proc = f"{zdr.workdir}/proc"
    os.makedirs(f"{api.JAILER_CHROOT_BASE}/firecracker/abc/root")
    # Le Firecracker du jailer se reconnaît à son cgroup (/proc/<pid>/root vaut « / » après pivot_root).
    for pid, argv, cgroup in (("101", api.FC_BIN, "0::/system.slice/microvm-api.service"),
                              ("102", "/firecracker", "0::/microvm/abc"),
                              ("103", "/firecracker", "0::/user.slice/user-1000.slice"),
                              ("104", "/usr/bin/python3", "0::/microvm/abc")):
        os.makedirs(f"{proc}/{pid}")
        with open(f"{proc}/{pid}/cmdline", "wb") as f:
            f.write(argv.encode() + b"\0--api-sock\0x")
        with open(f"{proc}/{pid}/cgroup", "w") as f:
            f.write(cgroup + "\n")
    os.makedirs(f"{proc}/self")
    with open(f"{proc}/self/mounts", "w") as f:
        f.write(f"/dev/md3 / ext4 rw 0 0\n/dev/mapper/{name} {api.VMS_DIR}/{vm['id']} ext4 rw 0 0\n")
    os.makedirs(api.DEV_MAPPER)
    open(f"{api.DEV_MAPPER}/{name}", "w").close()
    open(f"{api.DEV_MAPPER}/control", "w").close()
    cg = f"{api.CGROUP_ROOT}/{api.JAILER_PARENT_CGROUP}/abc"
    os.makedirs(cg)
    killed = []
    monkeypatch.setattr(api, "PROC_ROOT", proc)
    import shutil

    def kill(pid, sig):
        killed.append((pid, sig))
        shutil.rmtree(f"{proc}/{pid}")          # le processus disparaît de /proc

    monkeypatch.setattr(api.os, "kill", kill)
    real_run = zdr.run

    def run(args, **kw):
        if args[:3] == ["ip", "-o", "link"]:
            return api.subprocess.CompletedProcess(args, 0, f"7: fc-{vm['id']}: <UP>\n2: enp1s0f0: <UP>\n", "")
        return real_run(args, **kw)

    api.subprocess.run = run
    api.cleanup_orphans()
    assert sorted(killed) == [(101, 9), (102, 9)]
    assert ["umount", "-l", f"{api.VMS_DIR}/{vm['id']}"] in zdr.commands
    assert ["cryptsetup", "close", name] in zdr.commands
    assert ["cryptsetup", "close", "control"] not in zdr.commands
    assert ["ip", "link", "del", f"fc-{vm['id']}"] in zdr.commands
    assert ["ip", "link", "del", "enp1s0f0"] not in zdr.commands
    assert ["nft", "flush", "set", "inet", "microvm", "allowed_ifaces"] in zdr.commands
    assert os.listdir(api.CRYPT_DIR) == [] and os.listdir(api.VMS_DIR) == []
    assert os.listdir(f"{api.JAILER_CHROOT_BASE}/firecracker") == []
    assert not os.path.exists(cg)
