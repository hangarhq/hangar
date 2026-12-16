"""HTTP layer: routing, input validation, error codes."""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

import microvm_api as api


class Server:
    def __init__(self, port, key):
        self.port, self.key = port, key


@pytest.fixture
def server(host):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
    t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
    t.start()
    yield Server(srv.server_address[1], api.add_client("test", max_vms=10))
    srv.shutdown()
    srv.server_close()


def call(server, method, path, body=None, token=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    headers = {"Content-Type": "application/json"}
    token = server.key if token is None else token
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = raw if raw is not None else (json.dumps(body) if body is not None else None)
    conn.request(method, path, data, headers)
    r = conn.getresponse()
    out = json.loads(r.read())
    conn.close()
    return r.status, out


def test_full_cycle_over_http(server):
    s, vm = call(server, "POST", "/vms", {"mem_mib": 512})
    assert s == 201 and vm["state"] == "running"
    vid = vm["id"]
    assert call(server, "GET", "/vms")[1][0]["id"] == vid
    assert call(server, "GET", f"/vms/{vid}")[1]["mem_mib"] == 512
    assert call(server, "POST", f"/vms/{vid}/exec", {"cmd": "echo"})[1]["exit_code"] == 0
    assert call(server, "POST", f"/vms/{vid}/pause")[1]["state"] == "paused"
    assert call(server, "POST", f"/vms/{vid}/hibernate")[1]["state"] == "hibernated"
    assert call(server, "POST", f"/vms/{vid}/resume")[1]["state"] == "running"
    assert call(server, "DELETE", f"/vms/{vid}") == (200, {"deleted": vid})
    assert call(server, "GET", f"/vms/{vid}")[0] == 404
    assert call(server, "GET", "/usage")[1][0]["vms"] == 1


@pytest.mark.parametrize("raw, status", [("{pas du json", 400), ("[1, 2]", 400),
                                         ('{"mem_mib": 999999}', 400), ('{"vcpus": "deux"}', 400)])
def test_create_validation(server, raw, status):
    assert call(server, "POST", "/vms", raw=raw)[0] == status


@pytest.mark.parametrize("body", [{}, {"cmd": ""}, {"cmd": 3}, {"cmd": "ls", "timeout": 0},
                                  {"cmd": "ls", "timeout": 10**9}, {"cmd": "ls", "timeout": "5"}])
def test_exec_validation(server, body):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    assert call(server, "POST", f"/vms/{vid}/exec", body)[0] == 400


def test_unknown_routes_and_vms(server):
    assert call(server, "GET", "/nope")[0] == 404
    assert call(server, "POST", "/vms/abc/exec", {"cmd": "ls"})[0] == 404
    assert call(server, "DELETE", "/vms/abc")[0] == 404


def test_exec_timeout_is_504(server, host):
    vid = call(server, "POST", "/vms", {})[1]["id"]

    def timeout_run(args, **kw):
        if args[0] == "ssh":
            raise api.subprocess.TimeoutExpired(args, kw.get("timeout"))
        return host.run(args, **kw)

    api.subprocess.run = timeout_run
    assert call(server, "POST", f"/vms/{vid}/exec", {"cmd": "sleep 99", "timeout": 1})[0] == 504
    assert api.VMS[vid]["busy"] == 0


def test_conflict_when_booting(server, host):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    api.VMS[vid]["state"] = "booting"
    assert call(server, "POST", f"/vms/{vid}/hibernate")[0] == 409


def raw_request(server, head):
    """Hand-written request, to send headers that http.client would refuse to produce."""
    import socket
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as s:
        s.sendall(head.encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return int(data.split(b" ", 2)[1]), data


@pytest.mark.parametrize("length, status", [("abc", 400), ("-5", 400), (str(50 * 2**20), 413)])
def test_content_length_is_checked_before_reading(server, length, status):
    # Without a check: exception outside the router (connection dropped) or 50 MiB read into memory.
    head = f"POST /vms HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {server.key}\r\nContent-Length: {length}\r\n\r\n"
    assert raw_request(server, head)[0] == status
    assert api.VMS == {}


@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_internet_must_be_a_boolean(server, host, value):
    # bool("false") is True: a string would have opened the Internet to a VM that wanted it cut off.
    assert call(server, "POST", "/vms", {"internet": value})[0] == 400
    assert host.cmds("nft") == []


def test_exec_binary_output_does_not_fail(server, host):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    host.ssh_result = (0, b"\x7fELF\xff\xfe ok", b"\xc3")
    s, out = call(server, "POST", f"/vms/{vid}/exec", {"cmd": "cat /bin/ls"})
    assert s == 200 and out["stdout"].endswith(" ok") and out["exit_code"] == 0


def test_internal_errors_are_logged_without_the_command(server, host, capfd):
    vid = call(server, "POST", "/vms", {})[1]["id"]
    call(server, "POST", f"/vms/{vid}/pause")
    host.fcs()[0].stop()                      # Firecracker no longer responds: resume fails
    s, _ = call(server, "POST", f"/vms/{vid}/exec", {"cmd": "echo SECRET-CLIENT"})
    assert s == 500
    printed = capfd.readouterr()
    assert "error 500 POST" in printed.out and "SECRET-CLIENT" not in printed.out + printed.err


def test_admin_stats_is_admin_only_and_has_no_vm_content(server, host, monkeypatch, tmp_path):
    admin = api.add_client("ops", admin=True)
    vid = call(server, "POST", "/vms", {"mem_mib": 512})[1]["id"]
    assert call(server, "GET", "/admin/stats")[0] == 403                 # an ordinary client's key
    assert call(server, "GET", "/admin/stats", token="mvm_faux")[0] == 401
    # Simulated /proc: host memory and actual memory of the VM's Firecracker.
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemTotal:       131072000 kB\nMemFree: 1 kB\nMemAvailable:   104857600 kB\n")
    (proc / "stat").write_text("cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 1 1 1\n")
    (proc / "loadavg").write_text("0.42 0.30 0.20 1/300 999\n")
    api.VMS[vid]["proc"].pid = 4242
    (proc / "4242").mkdir()
    (proc / "4242" / "status").write_text("Name:\tfirecracker\nVmRSS:\t  204800 kB\n")
    (proc / "4242" / "stat").write_text("4242 (fire cracker) S 1 1 1 0 -1 0 0 0 0 0 300 100 0 0\n")
    monkeypatch.setattr(api, "PROC_ROOT", str(proc))
    s, d = call(server, "GET", "/admin/stats", token=admin)
    assert s == 200
    assert d["host"]["mem_total_mib"] == 128000 and d["host"]["mem_available_mib"] == 102400
    assert d["host"]["cpu_total_ticks"] == 1000 and d["host"]["cpu_idle_ticks"] == 850 and d["host"]["load1"] == 0.42
    vm = d["vms"][0]
    assert vm["id"] == vid and vm["rss_mib"] == 200 and vm["cpu_usec"] > 0 and vm["client"] == "test"
    assert {c["name"]: c["vms"] for c in d["clients"]} == {"ops": 0, "test": 1}
    assert all(c["email"] is None and c["created"] for c in d["clients"])
    con = api.db()                                                       # client from open signup
    con.execute("INSERT INTO signups (token_sha256, email, lang, created, used, client) VALUES ('h', 'a@example.org', 'en', 1, 2, 'test')")
    con.commit(); con.close()
    emails = {c["name"]: c["email"] for c in call(server, "GET", "/admin/stats", token=admin)[1]["clients"]}
    assert emails == {"ops": None, "test": "a@example.org"}
    assert not {"ip", "dir", "api_sock", "proc"} & set(vm) - {"ip"}       # nothing internal to the host
    call(server, "POST", f"/vms/{vid}/hibernate")
    assert call(server, "GET", "/admin/stats", token=admin)[1]["vms"][0]["rss_mib"] == 0


def test_dashboard_page_is_static_and_holds_no_secret(server):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.request("GET", "/dash")                    # without a key: the page contains no data
    r = conn.getresponse()
    body = r.read().decode()
    assert r.status == 200 and r.getheader("Content-Type").startswith("text/html")
    assert "frame-ancestors 'none'" in r.getheader("Content-Security-Policy")
    assert r.getheader("Cache-Control") == "no-store"
    assert "/admin/stats" in body and server.key not in body and "mvm_" + "A" not in body
    assert "http://" not in body.replace("http://www.w3.org/2000/svg", "") and "https://" not in body


# ---------- Waitlist ----------
def post_waitlist(server, body, origin="https://usehangar.ai", method="POST"):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request(method, "/waitlist", json.dumps(body) if body is not None else None,
                 {"Content-Type": "application/json", "Origin": origin})
    r = conn.getresponse()
    out, headers = json.loads(r.read()), dict(r.getheaders())
    conn.close()
    return r.status, out, headers


def test_waitlist_stores_email_without_key(server, monkeypatch):
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    status, out, headers = post_waitlist(server, {"email": "  Ada@Example.org ", "source": "home"})
    assert (status, out) == (200, {"ok": True})
    assert headers["Access-Control-Allow-Origin"] == "https://usehangar.ai"
    assert post_waitlist(server, {"email": "ada@example.org"})[0] == 200      # duplicate: same response
    rows = api.list_waitlist()
    assert [(r["email"], r["source"], r["plan"], r["lang"]) for r in rows] == [("ada@example.org", "home", "free", "en")]


def test_waitlist_keeps_form_fields_bounded(server, monkeypatch):
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    post_waitlist(server, {"email": "ada@example.org", "company": "Acme\x00 SAS", "plan": "pro", "lang": "fr",
                           "usecase": "x" * 5000})
    post_waitlist(server, {"email": "bob@example.org", "plan": "gratuit-illimité", "company": 12})
    ada, bob = api.list_waitlist()
    assert (ada["company"], ada["plan"], ada["lang"], len(ada["usecase"])) == ("Acme  SAS", "pro", "fr", 1000)
    assert (bob["company"], bob["plan"]) == ("", "free")


def test_invite_creates_client_once_and_writes_the_email(host):
    api.add_waitlist("Ada@Example.org", lang="fr")
    text = api.invite_waitlist("ada@example.org", 3)
    key = [w for w in text.split() if w.startswith("mvm_")][0]
    assert api.authenticate(f"Bearer {key}")["max_vms"] == 3
    assert "To: ada@example.org" in text and "Votre clé" in text and "@gethangar/mcp" in text
    row = api.list_waitlist()[0]
    assert row["invited"] and row["client"] == "wl-ada-example.org"
    with pytest.raises(ValueError):
        api.invite_waitlist("ada@example.org")
    with pytest.raises(ValueError):
        api.invite_waitlist("inconnue@example.org")


@pytest.mark.parametrize("email", ["", "pas-un-mail", "a@b", "a b@c.fr", "a@@c.fr", "<x>@c.fr", None, 3, "a@c..fr",
                                   "x" * 250 + "@c.fr"])
def test_waitlist_rejects_invalid_email(server, monkeypatch, email):
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    assert post_waitlist(server, {"email": email})[0] == 400
    assert api.list_waitlist() == []


def test_waitlist_rate_limit_honeypot_and_cors(server, monkeypatch):
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    assert post_waitlist(server, {"email": "robot@example.org", "website": "http://spam"})[0] == 200
    assert api.list_waitlist() == []                                           # honeypot field: nothing recorded
    status, _, headers = post_waitlist(server, {"email": "b@example.org"}, origin="https://ailleurs.example")
    assert status == 200 and "Access-Control-Allow-Origin" not in headers
    assert post_waitlist(server, None, method="OPTIONS")[0] == 200
    for i in range(api.WAITLIST_PER_IP_HOUR - 2):
        assert post_waitlist(server, {"email": f"c{i}@example.org"})[0] == 200
    assert post_waitlist(server, {"email": "trop@example.org"})[0] == 429
    assert "trop@example.org" not in [r["email"] for r in api.list_waitlist()]


def test_admin_waitlist_is_admin_only(server, monkeypatch):
    monkeypatch.setattr(api, "_WAITLIST_HITS", {})
    post_waitlist(server, {"email": "ada@example.org"})
    assert call(server, "GET", "/admin/waitlist")[0] == 403
    admin = api.add_client("chef", admin=True)
    status, out = call(server, "GET", "/admin/waitlist", token=admin)
    assert status == 200 and [r["email"] for r in out] == ["ada@example.org"]


def test_admin_analytics_funnel_and_usage_per_client(server, host, monkeypatch):
    admin = api.add_client("ops", admin=True)
    api.add_client("free-alice")
    api.add_client(api.BENCH_PREFIX + "x")
    api.add_client("free-idle")                                           # never ran a VM
    now = api.clock()
    con = api.db()
    rows = [("v1", "free-alice", 1024, 1, now - 3 * 86400, now - 3 * 86400 + 7200, 7200, "base"),
            ("v2", "free-alice", 2048, 2, now - 3600, now - 1800, 1800, "desktop"),
            ("v3", "ops", 512, 1, now - 100, now - 50, 50, "base")]           # admin: left out
    con.executemany("INSERT INTO usage (vm, client, mem_mib, vcpus, started, ended, running_s, image)"
                    " VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute("INSERT INTO signups (token_sha256, email, created, confirmed, client) VALUES ('t', 'a@x.io', 1, 2, 'free-alice')")
    con.commit(); con.close()
    vid = call(server, "POST", "/vms", {"mem_mib": 512})[1]["id"]           # live VM of client "test"
    d = call(server, "GET", "/admin/stats", token=admin)[1]
    a = d["analytics"]
    assert a["funnel"]["signups"] == 1 and a["funnel"]["confirmed"] == 1
    assert a["funnel"]["accounts"] == 3 and a["funnel"]["with_vm"] == 2 and a["funnel"]["active_7d"] == 2 and a["funnel"]["bench"] == 1
    assert isinstance(d["history"], list)
    assert a["totals"]["sessions"] == 3 and a["images"] == {"base": 2, "desktop": 1}
    assert len(a["days"]) == api.ANALYTICS_DAYS and sum(x["sessions"] for x in a["days"]) == 3
    alice = next(c for c in d["clients"] if c["name"] == "free-alice")
    assert alice["hours_total"] == 2.5 and alice["sessions"] == 2 and alice["desktop_sessions"] == 1
    assert alice["avg_session_min"] == 75 and alice["kind"] == "signup" and alice["plan"] == "free"
    assert next(c for c in d["clients"] if c["name"] == "ops")["kind"] == "admin"
    call(server, "DELETE", f"/vms/{vid}")
    con = api.db()
    assert con.execute("SELECT image FROM usage WHERE vm = ?", (vid,)).fetchone() == ("base",)
    con.close()


def test_server_accepts_a_burst_of_connections():
    # 90 clients connecting at once must not be reset by a 5-connection listen backlog.
    assert api.ApiServer.request_queue_size >= 256
