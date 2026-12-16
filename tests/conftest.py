"""Simulated host for testing microvm_api.py without KVM or root.

- `ip`, `nft`, `cp`, `ssh`: intercepted at subprocess.run (commands are recorded).
- Firecracker: subprocess.Popen starts a fake process that serves the Firecracker API on a real
  Unix socket (HTTP server in a thread), so the real client code (fc_call) is exercised.
- SSH startup: socket.create_connection answers for the 10.200.x.x IPs of started VMs.
"""
import http.server
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Short paths: a Unix socket path is limited to ~104 characters on macOS.
os.environ["WORKDIR"] = tempfile.mkdtemp(prefix="mvm", dir="/tmp")
sys.path.insert(0, ROOT)

import microvm_api as api  # noqa: E402

_real_create_connection = socket.create_connection


class FakeFirecracker:
    """A VM's state as Firecracker would see it, served on the API's Unix socket."""

    def __init__(self, host, api_sock, config_file, root=""):
        self.host = host
        self.root = root            # jailer chroot: received paths are relative to this directory
        self.api_sock = self.path(api_sock)
        self.calls = []
        self.mapped_mem = None
        self.ip = None
        if config_file:
            with open(self.path(config_file)) as f:
                self.config = json.load(f)
            # Like the real Firecracker: kernel and disk must be visible from its filesystem.
            for p in (self.config["boot-source"]["kernel_image_path"],
                      self.config["drives"][0]["path_on_host"]):
                assert os.path.exists(self.path(p)), f"not found from Firecracker: {p}"
            args = self.config["boot-source"]["boot_args"]
            self.ip = args.split("fcip=")[1].split(",")[0]
            self.state = "Running"
        else:
            self.config = None
            self.state = "NotStarted"
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                fake.calls.append((self.command, self.path, body))
                status, msg = fake.handle(self.command, self.path, body)
                data = json.dumps({"fault_message": msg} if msg else {}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_PUT = do_PATCH = do_GET = _handle

            def log_message(self, *a):
                pass

        class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

            def get_request(self):
                conn, _ = super().get_request()
                return conn, ("unix", 0)   # BaseHTTPRequestHandler expects a (host, port) pair

        self.server = S(self.api_sock, H)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    def path(self, p):
        if self.root:
            assert p.startswith("/") and not p.startswith(self.root), f"chemin hors chroot : {p}"
            return self.root + p
        return p

    def handle(self, method, path, body):
        if self.host.fail_next.get(path):
            self.host.fail_next[path] -= 1
            return 400, "simulated failure"
        if method == "PATCH" and path == "/vm":
            want = body.get("state")
            if want == "Paused" and self.state == "Running":
                self.state = "Paused"
                return 204, None
            if want == "Resumed" and self.state == "Paused":
                self.state = "Running"
                return 204, None
            return 400, f"invalid transition {self.state} -> {want}"
        if method == "PUT" and path == "/snapshot/create":
            if self.state != "Paused":
                return 400, "the VM must be paused"
            if self.path(body["mem_file_path"]) == self.mapped_mem:
                # The real Firecracker would corrupt the VM by rewriting the mapped memory file.
                return 400, "overwriting a memory file in use"
            with open(self.path(body["snapshot_path"]), "w") as f:
                json.dump({"ip": self.ip}, f)
            with open(self.path(body["mem_file_path"]), "wb") as f:
                f.write(b"\0" * 64)
            return 204, None
        if method == "PUT" and path == "/snapshot/load":
            if self.state != "NotStarted":
                return 400, "snapshot/load only before boot"
            mem = self.path(body["mem_backend"]["backend_path"])
            snap = self.path(body["snapshot_path"])
            if not (os.path.exists(snap) and os.path.exists(mem)):
                return 400, "snapshot files missing"
            with open(snap) as f:
                self.ip = json.load(f)["ip"]
            self.mapped_mem = mem
            self.state = "Running" if body.get("resume_vm") else "Paused"
            return 204, None
        return 400, f"unsimulated route {method} {path}"

    def stop(self):
        # Like a real kill: the socket file stays on disk.
        self.server.shutdown()
        self.server.server_close()
        self.state = "Dead"


class FakeProc:
    _next_pid = 4000

    def __init__(self, fc, returncode=None):
        FakeProc._next_pid += 1
        self.pid = FakeProc._next_pid
        self.fc = fc
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def kill(self):
        if self.returncode is None and self.fc:
            self.fc.stop()
            self.returncode = -9

    def crash(self):
        self.kill()
        self.returncode = 1

    def wait(self, timeout=None):
        return self.returncode


class FakeHost:
    def __init__(self):
        self.commands = []          # every subprocess.run command
        self.popens = []            # argv of each Popen
        self.procs = []
        self.fail_cmd = None        # argv prefix that must fail
        self.fail_next = {}         # Firecracker route -> number of failures to simulate
        self.ssh_up = True
        self.ssh_result = (0, "42\n", "")
        self.jailer_runs = []
        self.stdin_inputs = []      # (argv start, bytes received on stdin): encrypted volume keys
        self.mappings = {}          # open dm-crypt volumes: name -> backing file
        self.loops = {}             # loop devices: /dev/loopN -> (backing file, read-only)
        self.snaps = {}             # copy-on-write disks: name -> dm table
        self.mounts = set()
        self.cgroups = {}           # cgroup directory -> values written by the jailer

    def fcs(self):
        return [p.fc for p in self.procs if p.returncode is None and p.fc]

    def fc_for_ip(self, ip):
        return next((fc for fc in self.fcs() if fc.ip == ip), None)

    def cmds(self, prog):
        return [c for c in self.commands if c[0] == prog]

    # -- subprocess.run --
    def run(self, args, check=False, capture_output=False, text=False, timeout=None, input=None, **kw):
        args = list(args)
        self.commands.append(args)
        if input is not None and not isinstance(input, str):
            self.stdin_inputs.append((args[:2], input))
        if self.fail_cmd and args[:len(self.fail_cmd)] == self.fail_cmd:
            if check:
                raise subprocess.CalledProcessError(1, args, b"", b"simulated error")
            return subprocess.CompletedProcess(args, 1, b"", b"simulated error")
        if args[0] == "cp":
            src, dst = args[-2], args[-1]
            with open(dst, "wb") as f:
                f.write(b"rootfs")
        if args[:2] == ["cryptsetup", "open"] and not (self.fail_cmd and args[:2] == self.fail_cmd[:2]):
            assert input is not None and len(input) == 64, "key expected on stdin"
            self.mappings[args[-1]] = args[-2]
        if args[:2] == ["cryptsetup", "close"]:
            self.mappings.pop(args[2], None)
        if args[0] == "losetup" and "--show" in args:
            dev = f"/dev/loop{len(self.loops) + len(self.commands)}"
            self.loops[dev] = (args[-1], "--read-only" in args)
            return subprocess.CompletedProcess(args, 0, dev + "\n" if text else (dev + "\n").encode(), "" if text else b"")
        if args[:2] == ["losetup", "-d"]:
            self.loops.pop(args[2], None)
        if args[:2] == ["losetup", "-n"]:
            out = "".join(f"{d} {f}\n" for d, (f, _) in self.loops.items())
            return subprocess.CompletedProcess(args, 0, out if text else out.encode(), "" if text else b"")
        if args[:2] == ["dmsetup", "create"]:
            self.snaps[args[2]] = args[-1]
        if args[:2] == ["dmsetup", "remove"]:
            self.snaps.pop(args[-1], None)
        if args[0] == "mount":
            self.mounts.add(args[-1])
        if args[0] == "umount":
            self.mounts.discard(args[-1])
        if args[0] == "ssh":
            ip = args[-2].split("@")[1]
            fc = self.fc_for_ip(ip)
            if fc is None or fc.state != "Running":
                return subprocess.CompletedProcess(args, 255, b"", b"ssh: connect: No route to host")
            code, out, err = self.ssh_result
            enc = lambda v: v if isinstance(v, bytes) else v.encode()  # noqa: E731
            return subprocess.CompletedProcess(args, code, enc(out), enc(err))
        empty = "" if text else b""
        return subprocess.CompletedProcess(args, 0, empty, empty)

    # -- subprocess.Popen --
    def popen(self, argv, stdout=None, stderr=None, stdin=None, **kw):
        argv = list(argv)
        self.popens.append(argv)
        root = ""
        if argv[0] == api.JAILER_BIN:
            root = self.fake_jailer(argv)
            if root is None:                       # the jailer fails and exits immediately
                proc = FakeProc(None, returncode=1)
                self.procs.append(proc)
                return proc
            argv = argv[argv.index("--") + 1:]
        api_sock = argv[argv.index("--api-sock") + 1]
        config = argv[argv.index("--config-file") + 1] if "--config-file" in argv else None
        proc = FakeProc(FakeFirecracker(self, api_sock, config, root))
        self.procs.append(proc)
        return proc

    def fake_jailer(self, argv):
        """What the real jailer does before running Firecracker in the chroot."""
        opt = {argv[i]: argv[i + 1] for i in range(1, argv.index("--"), 2)}
        root = f"{opt['--chroot-base-dir']}/{os.path.basename(opt['--exec-file'])}/{opt['--id']}/root"
        assert os.path.isdir(root), "the chroot must be prepared before the jailer"
        exe = os.path.basename(opt["--exec-file"])
        if os.path.exists(f"{root}/dev/kvm") or os.path.exists(f"{root}/{exe}.pid"):
            return None                            # mknod or pid file: File exists
        with open(f"{root}/{exe}.pid", "w") as f:
            f.write("1234")
        os.makedirs(f"{root}/dev/net")
        for node in ("dev/kvm", "dev/net/tun"):
            open(f"{root}/{node}", "w").close()
        open(f"{root}/{os.path.basename(opt['--exec-file'])}", "w").close()
        cg = f"{api.CGROUP_ROOT}/{opt['--parent-cgroup']}/{opt['--id']}"
        os.makedirs(cg, exist_ok=True)   # empty: a real cgroup is removed with rmdir despite its files
        key, value = opt["--cgroup"].split("=", 1)
        self.cgroups[cg] = {key: value}
        self.jailer_runs.append(opt)
        return root

    # -- socket.create_connection (waiting for SSH) --
    def create_connection(self, address, timeout=None, *a, **kw):
        host, port = address
        if not host.startswith("10.200."):
            return _real_create_connection(address, timeout, *a, **kw)
        fc = self.fc_for_ip(host)
        if not self.ssh_up or fc is None or fc.state != "Running":
            raise ConnectionRefusedError(host)
        return _DummySock()


class _DummySock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(api, "clock", c)
    return c


@pytest.fixture
def host(monkeypatch, clock):
    workdir = tempfile.mkdtemp(prefix="mvm", dir="/tmp")
    h = FakeHost()
    h.workdir = workdir
    monkeypatch.setattr(api, "VMS_DIR", f"{workdir}/vms")
    monkeypatch.setattr(api, "DB_PATH", f"{workdir}/usage.sqlite")
    monkeypatch.setattr(api, "BOOT_TIMEOUT_S", 0.3)
    monkeypatch.setattr(api.subprocess, "run", h.run)
    monkeypatch.setattr(api.subprocess, "Popen", h.popen)
    monkeypatch.setattr(api.socket, "create_connection", h.create_connection)
    monkeypatch.setattr(api, "KERNEL", f"{workdir}/images/vmlinux")
    monkeypatch.setattr(api, "BASE_ROOTFS", f"{workdir}/images/rootfs.ext4")
    monkeypatch.setattr(api, "ZDR", False)       # enabled explicitly in test_zdr.py
    monkeypatch.setattr(api, "CRYPT_DIR", f"{workdir}/crypt")
    monkeypatch.setattr(api, "DEV_MAPPER", f"{workdir}/mapper")
    monkeypatch.setattr(api, "JAILER_CHROOT_BASE", f"{workdir}/jail")
    monkeypatch.setattr(api, "CGROUP_ROOT", f"{workdir}/cgroup")
    monkeypatch.setattr(api, "_make_block_node", lambda path, dev: open(path, "w").write(dev))   # no mknod as a user
    api._BASE_LOOPS.clear()
    os.makedirs(f"{workdir}/vms")
    os.makedirs(f"{workdir}/images")
    with open(api.KERNEL, "wb") as f:
        f.write(b"vmlinux")
    with open(api.BASE_ROOTFS, "wb") as f:
        f.truncate(2 * 2**30)                    # 2 GiB, sparse
    api.VMS.clear()
    api.PENDING.clear()
    yield h
    for p in h.procs:
        if p.returncode is None:
            p.kill()
    api.VMS.clear()
    api.PENDING.clear()
    shutil.rmtree(workdir, ignore_errors=True)
