#!/usr/bin/env python3
"""Minimal Firecracker microVM API (POC).

API keys (one per client, stored hashed in the SQLite database):
  sudo python3 microvm_api.py client add acme --max-vms 5     # prints the key only once
  sudo python3 microvm_api.py client add ops --admin           # sees and manages all VMs
  sudo python3 microvm_api.py client list | quota acme 10 | rotate acme | revoke acme | bench-revoke

Run as root on the host:  sudo python3 microvm_api.py
Listens on 127.0.0.1:8080 by default (MICROVM_LISTEN=0.0.0.0:8080 to expose it).

Routes (required header: Authorization: Bearer <client API key>)
A client sees only its own VMs; an admin client sees everything and has no per-client quota.
  GET    /me                  client, quota, running VMs
  POST   /vms                 {"mem_mib":1024,"vcpus":1,"internet":false,"timeout":1800}  -> creates and boots
  POST   /vms/<id>/internet   {"enabled":true}                             -> opens or cuts outbound access
  POST   /vms/<id>/timeout    {"timeout":3600} -> the VM will be destroyed in 3600 s (extends or shortens;
                               cap since creation: MAX_LIFETIME_S on free, MAX_LIFETIME_PAID_S otherwise)
  POST   /vms/<id>/keep_awake {"enabled":true} -> the VM no longer hibernates for lack of API calls (paid plans);
                               also "keep_awake":true at creation. For an agent running on its own in the VM.
                              429 if the client's concurrent VM quota is reached
  GET    /vms                 list
  GET    /vms/<id>            details
  POST   /vms/<id>/exec       {"cmd":"python3 -c 'print(42)'","timeout":60}
  POST   /vms/<id>/ports      {"port":5173} -> {"port","url"}: preview URL https://<port>-<token>.<PREVIEW_DOMAIN>
                               to this VM port (paid plans); GET lists them, DELETE /vms/<id>/ports/<port> closes one
  GET    /_preview/auth       internal, called by Caddy for each preview request: wakes the VM, returns the upstream
  POST   /vms             also "image":"desktop" (paid plans): XFCE desktop, Chromium and VS Code (code-server)
  POST   /vms/<id>/desktop    starts the desktop and the IDE -> {"desktop_url","ide_url"} (preview URLs)
  GET    /vms/<id>/screenshot -> {"mime","data"}: JPEG of the desktop, base64
  POST   /vms/<id>/pause      pauses (RAM kept, CPU freed)
  POST   /vms/<id>/hibernate  snapshot to disk, then stops the process (RAM freed)
  POST   /vms/<id>/resume     resumes (from pause or hibernation)
  DELETE /vms/<id>            destroys the VM and erases its disk
  GET    /usage               VM-hours used (for billing); all clients for an admin
  GET    /dpa                 no key: current version of the data processing agreement (DPA) and where to read it;
                               with a key, also says whether the client accepted it
  POST   /dpa/accept          {"version":"...","company":"...","name":"...","title":"..."} -> records the acceptance
  GET    /admin/dpa           admin clients only: who accepted which version, and when
  GET    /admin/stats         admin clients only: host state (RAM, CPU, disk), VMs, clients
  POST   /billing/checkout    {"packs":0} -> {"url"} Stripe payment page for the Pro subscription (+ VM packs);
                              already Pro: changes the number of packs -> {"updated":true,"packs","max_vms"}
  POST   /billing/portal      -> {"url"} Stripe portal: card, invoices, packs, cancellation
  POST   /billing/link        no key: {"email":"...","lang":"fr"} -> sends a link to the /billing page, valid for 1 h;
                              checkout and portal then accept {"token":"..."} instead of the key
  POST   /stripe/webhook      no key, signed by Stripe: updates the client's plan and quota
  GET    /v1/models           no key: models served by the inference gateway (European provider), with prices
  POST   /v1/chat/completions OpenAI-compatible (stream included); relayed without logging or storing any content,
                              counts tokens; 402 when the client's monthly budget is used up
  GET    /dash                dashboard (static page; the data requires an admin key)
  GET    /health              no key: {"status":"ok"} (200) or "degraded" (503), for the status page;
                              check details are only given with an admin key

Self-service sign-up (no key; closed unless SIGNUP_OPEN=1 and SMTP_HOST are set):
  GET    /signup              {"open": true|false}
  POST   /signup              {"email":"...","lang":"fr"}  -> sends a confirmation link valid for 1 h
  POST   /signup/confirm      {"token":"..."}              -> creates the client and returns its key, only once
  Sign-up by an agent: POST /signup {"email":"...","agent":true} -> {"poll_token":...}; the human clicks
  the link in the email (the page says the key goes to the agent), and the agent polls
  POST   /signup/poll         {"poll_token":"..."}         -> 202 {"status":"pending"} then 200 {"status":"ready","key":...}

Isolation by the Firecracker jailer (MICROVM_JAILER=1): each VM runs in a chroot
(JAILER_CHROOT_BASE/firecracker/<id>/root), under a dedicated uid/gid (JAILER_UID_BASE + network slot),
in a cgroup v2 limited by cpu.max. vcpus then accepts fractions (0.5 by default):
Firecracker gets ceil(vcpus) vCPUs and the cgroup caps CPU time at vcpus cores.

Zero retention of client data (MICROVM_ZDR, on by default):
- each VM lives in an encrypted volume (dm-crypt, AES-XTS 512-bit) whose randomly drawn key
  is never written to disk nor kept by the API: only the kernel holds it while the volume
  is open. Disk, hibernated RAM, console: everything is inside. Destroying the VM closes the volume:
  the data left on the NVMe is unreadable (cryptographic erasure);
- refuses to start if the host has active swap (VM RAM could be written there in clear);
- no core dumps of Firecracker processes; no command or output is logged;
- on shutdown (SIGTERM), the API destroys all VMs and records their usage; on startup, it
  erases anything a crash may have left behind. `microvm_api.py cleanup` does this cleanup alone.
Only billing metadata is kept (client, VM, size, durations).

Automatic lifecycle: hibernation (disk snapshot) after IDLE_PAUSE_S without activity,
destruction at expiry (MAX_LIFETIME_S by default, adjustable per VM with /timeout), destruction if the Firecracker
process dies.
Python standard library only.
"""
import argparse
import calendar
import collections
import ctypes
import email.message
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import resource
import secrets
import shlex
import shutil
import signal
import smtplib
import socket
import stat
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WORKDIR = os.environ.get("WORKDIR", "/srv/microvm")
FC_BIN = f"{WORKDIR}/bin/firecracker"
KERNEL = f"{WORKDIR}/images/vmlinux"
BASE_ROOTFS = f"{WORKDIR}/images/rootfs.ext4"
IMAGES = ("base", "desktop")     # "desktop": images/rootfs-desktop.ext4, built by IMAGE=desktop ./build-images.sh
DESKTOP_MIN_MEM_MIB = 2048
DESKTOP_PORT, IDE_PORT = 6080, 8080      # noVNC and code-server inside the desktop image
SSH_KEY = f"{WORKDIR}/keys/id_ed25519"
VMS_DIR = f"{WORKDIR}/vms"
DB_PATH = f"{WORKDIR}/usage.sqlite"
DEFAULT_CLIENT_MAX_VMS = int(os.environ.get("DEFAULT_CLIENT_MAX_VMS", 5))
LISTEN = os.environ.get("MICROVM_LISTEN", "127.0.0.1:8080")
IDLE_PAUSE_S = int(os.environ.get("IDLE_PAUSE_S", 600))        # 10 min
MAX_LIFETIME_S = int(os.environ.get("MAX_LIFETIME_S", 1800))   # 30 min: default lifetime, and free plan cap
MAX_LIFETIME_PAID_S = int(os.environ.get("MAX_LIFETIME_PAID_S", 86400))   # 24 h: cap for paid accounts
PREVIEW_DOMAIN = os.environ.get("PREVIEW_DOMAIN", "vm.usehangar.ai")    # *.PREVIEW_DOMAIN points to this server
PREVIEW_MAX_PORTS = 5            # max exposed ports per VM
PREVIEW_TOKEN_LEN = 12           # a-z0-9: 62 bits, impossible to guess
MAX_VMS = int(os.environ.get("MAX_VMS", 100))
MAX_MEM_MIB = int(os.environ.get("MAX_MEM_MIB", 8192))
MAX_VCPUS = int(os.environ.get("MAX_VCPUS", 4))
BOOT_TIMEOUT_S = float(os.environ.get("BOOT_TIMEOUT_S", 30))
# Each launch writes the whole base image into its own encrypted volume. Run a few at a time: a burst of
# creations then queues (slower) instead of all fighting for the disk until some miss BOOT_TIMEOUT_S.
LAUNCH_CONCURRENCY = int(os.environ.get("LAUNCH_CONCURRENCY", 4))
_LAUNCH_SLOTS = threading.BoundedSemaphore(LAUNCH_CONCURRENCY)
MAX_BODY_BYTES = 1 << 20        # request body: 1 MiB
HTTP_TIMEOUT_S = 30             # a client that stops sending does not hold a thread forever
JAILER = os.environ.get("MICROVM_JAILER", "").lower() in ("1", "true", "yes", "on")
JAILER_BIN = f"{WORKDIR}/bin/jailer"
JAILER_CHROOT_BASE = os.environ.get("JAILER_CHROOT_BASE", f"{WORKDIR}/jail")  # same FS as images/ (hard links)
JAILER_UID_BASE = int(os.environ.get("JAILER_UID_BASE", 100000))   # uid = gid = base + slot, one per VM
JAILER_PARENT_CGROUP = os.environ.get("JAILER_PARENT_CGROUP", "microvm")
CGROUP_ROOT = "/sys/fs/cgroup"
ZDR = os.environ.get("MICROVM_ZDR", "1").lower() not in ("0", "false", "no", "off")
CRYPT_DIR = f"{WORKDIR}/crypt"     # backing files of encrypted volumes (unreadable without the key)
CRYPT_PREFIX = "hangar-"           # volume names in /dev/mapper
SNAP_PREFIX = "hangarcow-"         # copy-on-write disks in /dev/mapper (not "hangar-": those are volumes)
# Encrypted VMs start from the base image shared read-only, with their writes in a copy-on-write layer kept in
# their encrypted volume, instead of a full copy of the image at each launch (1 s and 1.2 GB of disk per VM).
SHARED_BASE = os.environ.get("MICROVM_SHARED_BASE", "1").lower() not in ("0", "false", "no", "off")
PROC_ROOT = "/proc"
DEV_MAPPER = "/dev/mapper"
CPU_PERIOD_US = 100000
MIN_VCPUS = 0.1


def _vcpus_from_env():
    v = float(os.environ.get("DEFAULT_VCPUS", "0.5" if JAILER else "1"))
    return int(v) if v.is_integer() else v


DEFAULT_VCPUS = _vcpus_from_env()
FC_TIMEOUT_S = 10            # simple Firecracker API calls
SNAPSHOT_TIMEOUT_S = 300     # writing or reading back several GB of RAM can be slow
NET = ipaddress.ip_network("10.200.0.0/16")                    # one /30 per VM

VMS = {}        # launched VMs (Firecracker process started), by id
PENDING = {}    # VMs being created: they reserve a network slot, invisible in the API
LOCK = threading.Lock()
STARTED = time.time()
DASHBOARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
clock = time.time   # billing and lifecycle clock (replaced in tests)


class ApiError(Exception):
    """Error returned as is to the HTTP client, with its status code."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# ---------- Firecracker API (HTTP over Unix socket) ----------
class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=FC_TIMEOUT_S):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def fc_call(vm, method, path, body, timeout=FC_TIMEOUT_S):
    conn = UnixHTTPConnection(vm["api_sock"], timeout=timeout)
    try:
        conn.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
    finally:
        conn.close()
    if resp.status >= 300:
        raise RuntimeError(f"Firecracker {method} {path}: {resp.status} {data!r}")


# ---------- Utilities ----------
def sh(*args):
    subprocess.run(args, check=True, capture_output=True)


def free_slot():
    used = {vm["slot"] for vm in VMS.values()} | {p["slot"] for p in PENDING.values()}
    for i in range(1, NET.num_addresses // 4):
        if i not in used:
            return i
    raise ApiError(503, "no network address available")


def wait_ssh(ip, timeout=None):
    end = time.monotonic() + (BOOT_TIMEOUT_S if timeout is None else timeout)
    while time.monotonic() < end:
        try:
            # Short timeout: as long as the VM does not answer ARP, connect() waits for the whole timeout,
            # which rounded the measured boot time up to the second.
            with socket.create_connection((ip, 22), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.02)
    return False


_WAL_SET = []


def db():
    con = sqlite3.connect(DB_PATH, timeout=30)      # a burst of VM launches saturates the disk
    if not _WAL_SET:
        con.execute("PRAGMA journal_mode=WAL")     # readers (dashboard, quotas) no longer block writers
        _WAL_SET.append(True)
    con.execute("CREATE TABLE IF NOT EXISTS usage (vm TEXT, client TEXT, mem_mib INT, vcpus INT,"
                " started REAL, ended REAL, running_s REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS clients (name TEXT PRIMARY KEY, key_sha256 TEXT UNIQUE NOT NULL,"
                " max_vms INT NOT NULL, admin INT NOT NULL DEFAULT 0, created REAL, revoked REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS waitlist (email TEXT PRIMARY KEY, source TEXT, created REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS signups (token_sha256 TEXT PRIMARY KEY, email TEXT NOT NULL, lang TEXT,"
                " created REAL, used REAL, client TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS billing (client TEXT PRIMARY KEY, customer TEXT, subscription TEXT,"
                " status TEXT, packs INT NOT NULL DEFAULT 0, prev_max_vms INT, updated REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS billing_links (token_sha256 TEXT PRIMARY KEY, client TEXT NOT NULL,"
                " created REAL NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS inference_usage (client TEXT NOT NULL, month REAL NOT NULL,"
                " model TEXT NOT NULL, requests INT NOT NULL DEFAULT 0, prompt_tokens INT NOT NULL DEFAULT 0,"
                " completion_tokens INT NOT NULL DEFAULT 0, cost_usd REAL NOT NULL DEFAULT 0,"
                " PRIMARY KEY (client, month, model))")
    con.execute("CREATE TABLE IF NOT EXISTS dpa (client TEXT NOT NULL, version TEXT NOT NULL, accepted REAL NOT NULL,"
                " company TEXT NOT NULL, signer TEXT NOT NULL, title TEXT, PRIMARY KEY (client, version))")
    have = {r[1] for r in con.execute("PRAGMA table_info(signups)")}
    for col in ("poll_sha256 TEXT", "confirmed REAL"):
        if col.split()[0] not in have:
            con.execute(f"ALTER TABLE signups ADD COLUMN {col}")
    have = {r[1] for r in con.execute("PRAGMA table_info(waitlist)")}
    for col in ("company TEXT", "plan TEXT", "usecase TEXT", "lang TEXT", "invited REAL", "client TEXT"):
        if col.split()[0] not in have:
            con.execute(f"ALTER TABLE waitlist ADD COLUMN {col}")
    if "image" not in {r[1] for r in con.execute("PRAGMA table_info(usage)")}:
        con.execute("ALTER TABLE usage ADD COLUMN image TEXT")
    return con


# ---------- Waitlist (site form) ----------
# Only public route that writes: everything is bounded. We keep only the email, the source page and the date;
# the IP address is used only in memory, for rate limiting, and is never stored or logged.
WAITLIST_ORIGINS = {o.strip() for o in os.environ.get(
    "WAITLIST_ORIGINS", "https://usehangar.ai,https://www.usehangar.ai").split(",") if o.strip()}
WAITLIST_PER_IP_HOUR = 5
WAITLIST_MAX_ROWS = 100_000
_WAITLIST_HITS = {}      # ip -> times of the latest sign-ups
_WAITLIST_LOCK = threading.Lock()


def waitlist_allowed(ip, bucket="", limit=None):
    """Rate per IP and per hour. bucket separates the counters (link request, token exchange)."""
    now, key = time.time(), bucket + ip
    limit = WAITLIST_PER_IP_HOUR if limit is None else limit
    with _WAITLIST_LOCK:
        if len(_WAITLIST_HITS) > 50_000:        # bounded memory
            _WAITLIST_HITS.clear()
        hits = [t for t in _WAITLIST_HITS.get(key, []) if now - t < 3600]
        if len(hits) >= limit:
            _WAITLIST_HITS[key] = hits
            return False
        _WAITLIST_HITS[key] = hits + [now]
        return True


WAITLIST_PLANS = ("free", "pro", "sovereign")


def _clip(value, n):
    """Free text from the form: bounded, no control characters."""
    if not isinstance(value, str):
        return ""
    return "".join(c if c.isprintable() else " " for c in value).strip()[:n]


def _check_email(email):
    if not isinstance(email, str):
        raise ApiError(400, "email is required")
    email = email.strip().lower()
    local, _, domain = email.partition("@")
    if (len(email) > 254 or not local or len(local) > 64 or "." not in domain or domain.startswith(".")
            or domain.endswith(".") or ".." in domain
            or any(c.isspace() or c in '<>"\'(),;:' or ord(c) < 33 or ord(c) == 127 for c in email)
            or "@" in domain):
        raise ApiError(400, "invalid email address")
    return email


def add_waitlist(email, source="", company="", plan="", usecase="", lang=""):
    """Adds an email. Returns True if it is new; never tells the caller whether it already existed."""
    email = _check_email(email)
    source = source[:40] if isinstance(source, str) and all(c.isalnum() or c in "-_./" for c in source[:40]) else ""
    with db() as con:
        if con.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] >= WAITLIST_MAX_ROWS:
            raise ApiError(503, "waitlist is full")
        cur = con.execute(
            "INSERT OR IGNORE INTO waitlist (email, source, created, company, plan, usecase, lang) VALUES (?,?,?,?,?,?,?)",
            (email, source, time.time(), _clip(company, 200), plan if plan in WAITLIST_PLANS else "free",
             _clip(usecase, 1000), "fr" if lang == "fr" else "en"))
        return cur.rowcount == 1


WAITLIST_COLS = ("email", "source", "created", "company", "plan", "usecase", "lang", "invited", "client")


def list_waitlist():
    with db() as con:
        return [dict(zip(WAITLIST_COLS, row)) for row in
                con.execute(f"SELECT {', '.join(WAITLIST_COLS)} FROM waitlist ORDER BY created")]


INVITE_TEXT = {
    "en": """Subject: Your Hangar API key

Hi,

Your slot is open. Here is your Hangar API key, shown only in this email:

    {key}

Add Hangar to Claude Code (needs Node.js 18 or later):

    claude mcp add hangar -e HANGAR_API_KEY={key} -- npx -y @gethangar/mcp

Then ask your agent, for example: "Create a Hangar VM with internet access, clone
https://github.com/pallets/click, run the tests and tell me how many pass."

Good to know: {max_vms} VMs at once, each lives 30 minutes at most, and nothing is kept
once a VM is destroyed. Docs: https://usehangar.ai/docs

Tell us what breaks and what is missing: just reply to this email.

The Hangar team
""",
    "fr": """Objet : Votre clé d'API Hangar

Bonjour,

Votre place est ouverte. Voici votre clé d'API Hangar, affichée uniquement dans cet e-mail :

    {key}

Pour ajouter Hangar à Claude Code (Node.js 18 ou plus récent) :

    claude mcp add hangar -e HANGAR_API_KEY={key} -- npx -y @gethangar/mcp

Demandez ensuite à votre agent, par exemple : « Crée une VM Hangar avec accès Internet, clone
https://github.com/pallets/click, lance les tests et dis-moi combien passent. »

À savoir : {max_vms} VM en même temps, chacune vit 30 minutes au plus, et rien n'est conservé
une fois une VM détruite. Documentation : https://usehangar.ai/fr/docs

Dites-nous ce qui casse et ce qui manque : répondez simplement à cet e-mail.

L'équipe Hangar
""",
}


def invite_waitlist(email, max_vms=None):
    """Creates the client for a waitlist entry and returns the email to send (the only place the key appears)."""
    email = _check_email(email)
    with db() as con:
        row = con.execute("SELECT lang, invited FROM waitlist WHERE email = ?", (email,)).fetchone()
    if row is None:
        raise ValueError(f"{email} is not on the waitlist")
    if row[1]:
        raise ValueError(f"{email} has already been invited (for a new key: client rotate)")
    name = ("wl-" + "".join(c if c.isalnum() or c in "-_." else "-" for c in email))[:64]
    key = add_client(name, max_vms)
    with db() as con:
        con.execute("UPDATE waitlist SET invited = ?, client = ? WHERE email = ?", (time.time(), name, email))
    text = INVITE_TEXT["fr" if row[0] == "fr" else "en"]
    return f"To: {email}\n" + text.format(key=key, max_vms=max_vms or DEFAULT_CLIENT_MAX_VMS)


# ---------- Self-service sign-up ----------
# The visitor gives an email, receives a link, and the site page exchanges the token for a key.
# Closed by default: requires SIGNUP_OPEN=1 and an SMTP server. Everything is bounded: rate per IP (like the
# waitlist), links per email and per hour, total number of free accounts, a single account per email.
SIGNUP_OPEN = os.environ.get("SIGNUP_OPEN", "").lower() in ("1", "true", "yes", "on")
SIGNUP_MAX_VMS = int(os.environ.get("SIGNUP_MAX_VMS", 1))              # concurrent VMs of a free account
SIGNUP_MAX_CLIENTS = int(os.environ.get("SIGNUP_MAX_CLIENTS", 100))    # active free accounts, in total
SIGNUP_INTERNET = os.environ.get("SIGNUP_INTERNET", "1").lower() not in ("0", "false", "no", "off")
SIGNUP_MAX_MEM_MIB = int(os.environ.get("SIGNUP_MAX_MEM_MIB", 1024))    # maximum size of a free VM
SIGNUP_MAX_VCPUS = float(os.environ.get("SIGNUP_MAX_VCPUS", 1))
SIGNUP_HOURS_MONTH = float(os.environ.get("SIGNUP_HOURS_MONTH", 20))   # VM hours per UTC calendar month; 0 = unlimited
SIGNUP_TOKEN_TTL_S = 3600
SIGNUP_LINKS_PER_EMAIL_HOUR = 3
SIGNUP_CONFIRMS_PER_IP_HOUR = 30
SIGNUP_POLLS_PER_IP_HOUR = 1200          # an agent polling every 3 s for an hour
SIGNUP_PREFIX = "free-"
# Lane reserved for agent benchmarks (hundreds of sign-ups, migrations and payments in a row): addresses
# on the declared domains bypass the per-IP limits and the free account cap, have their own cap on
# accounts and concurrent VMs, are named free-bench-… and pay in Stripe test mode. Empty = lane closed.
BENCH_EMAIL_DOMAINS = {d.strip().lower() for d in os.environ.get("BENCH_EMAIL_DOMAINS", "").split(",") if d.strip()}
BENCH_PREFIX = SIGNUP_PREFIX + "bench-"
BENCH_MAX_CLIENTS = int(os.environ.get("BENCH_MAX_CLIENTS", 2000))     # active benchmark accounts, in total
BENCH_MAX_VMS = int(os.environ.get("BENCH_MAX_VMS", 20))               # concurrent VMs, across all benchmark accounts
SITE_URL = os.environ.get("SITE_URL", "https://usehangar.ai").rstrip("/")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "Hangar <hello@usehangar.ai>")

# Emails in English, whatever the site language: only the link follows the visitor's language.
SIGNUP_MAIL = ("Confirm your email to get your Hangar API key",
               "Hi,\n\nOpen this link to create your Hangar API key. It works once and expires in one hour:\n\n"
               "    {link}\n\nIf you did not ask for it, ignore this email: no account is created.\n",
               "Create your Hangar API key",
               "Your email is one click away from a real VM for your agents. The button works once and expires in one hour.",
               "Create my API key",
               "If you did not ask for it, ignore this email: no account is created.")
SIGNUP_MAIL_EXISTS = ("You already have a Hangar API key",
                      "Hi,\n\nThis address already has a Hangar account, so no new key was created. A key is shown only "
                      "once: if you lost yours, reply to this email and we will issue a new one.\n",
                      "You already have a Hangar API key",
                      "This address already has a Hangar account, so no new key was created. A key is shown only once: "
                      "if you lost yours, reply to this email and we will issue a new one.",
                      "", "")
MAIL_BANNER = "/assets/mail-banner.png"     # served by the site; 1200 x 360, shown 600 wide


def mail_html(title, body, button="", link="", note=""):
    """HTML version of the email: banner, title, text, button. Inline styles, table layout (mail clients)."""
    btn = (f'<tr><td style="padding:8px 32px 4px"><a href="{link}" style="display:inline-block;background:#F4F1EA;color:#0A0A0A;'
           f'font:600 15px Helvetica,Arial,sans-serif;text-decoration:none;padding:13px 22px;border-radius:999px">{button}</a></td></tr>'
           f'<tr><td style="padding:14px 32px 0;font:13px/1.5 Helvetica,Arial,sans-serif;color:#8C8A85">Or paste this link in your '
           f'browser:<br><a href="{link}" style="color:#B9C6FF;word-break:break-all">{link}</a></td></tr>') if button else ""
    foot = f'<tr><td style="padding:22px 32px 0;font:13px/1.5 Helvetica,Arial,sans-serif;color:#8C8A85">{note}</td></tr>' if note else ""
    return (f'<!doctype html><html lang="en"><body style="margin:0;background:#000000">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#000000"><tr><td align="center" '
            f'style="padding:24px 12px"><table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;'
            f'width:100%;background:#0A0A0A;border:1px solid #262626;border-radius:16px;overflow:hidden">'
            f'<tr><td><a href="{SITE_URL}"><img src="{SITE_URL}{MAIL_BANNER}" width="600" alt="Hangar" style="display:block;width:100%;'
            f'height:auto;border:0"></a></td></tr>'
            f'<tr><td style="padding:30px 32px 8px;font:300 26px/1.25 Georgia,serif;color:#F4F1EA">{title}</td></tr>'
            f'<tr><td style="padding:6px 32px 18px;font:16px/1.55 Helvetica,Arial,sans-serif;color:#BEBAB1">{body}</td></tr>'
            f'{btn}{foot}'
            f'<tr><td style="padding:28px 32px 30px;font:12px/1.5 Helvetica,Arial,sans-serif;color:#5f5d58">Hangar · VMs for AI agents, '
            f'hosted in Europe · <a href="{SITE_URL}" style="color:#5f5d58">usehangar.ai</a></td></tr>'
            f'</table></td></tr></table></body></html>')


def signup_open():
    return SIGNUP_OPEN and bool(SMTP_HOST)


def send_mail(to, subject, text, html=None):
    msg = email.message.EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = MAIL_FROM, to, subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if SMTP_USER:
            smtp.login(SMTP_USER, SMTP_PASS)
        smtp.send_message(msg)


def _email_client(con, email_addr):
    """Name of the client already created for this email (direct sign-up or invitation), or None."""
    row = con.execute("SELECT client FROM signups WHERE email = ? AND client IS NOT NULL", (email_addr,)).fetchone()
    if row is None:
        row = con.execute("SELECT client FROM waitlist WHERE email = ? AND client IS NOT NULL", (email_addr,)).fetchone()
    return row[0] if row else None


def _free_clients(con):
    return con.execute("SELECT COUNT(*) FROM clients WHERE revoked IS NULL AND name LIKE ? AND name NOT LIKE ?",
                       (SIGNUP_PREFIX + "%", BENCH_PREFIX + "%")).fetchone()[0]


def is_bench_email(email_addr):
    return bool(BENCH_EMAIL_DOMAINS) and email_addr.rpartition("@")[2] in BENCH_EMAIL_DOMAINS


def is_bench_client(client):
    return client.startswith(BENCH_PREFIX)


def _slots_full(con, email_addr):
    """No room for a new account: benchmark and regular sign-ups each have their own cap."""
    if is_bench_email(email_addr):
        return con.execute("SELECT COUNT(*) FROM clients WHERE revoked IS NULL AND name LIKE ?",
                           (BENCH_PREFIX + "%",)).fetchone()[0] >= BENCH_MAX_CLIENTS
    return _free_clients(con) >= SIGNUP_MAX_CLIENTS


def bench_signup(column, secret):
    """Does the token (link or poll_token) belong to a benchmark sign-up? Used to lift the per-IP limit."""
    if not BENCH_EMAIL_DOMAINS or not isinstance(secret, str) or not 20 <= len(secret) <= 100:
        return False
    with db() as con:
        row = con.execute(f"SELECT email FROM signups WHERE {column} = ?", (_hash_key(secret),)).fetchone()
    return bool(row) and is_bench_email(row[0])


def request_signup(email_addr, lang="", agent=False, plan=""):
    """Sends the confirmation link. The response is the same whether or not the address already has an account.

    plan="pro": the visitor asked for Pro. The link opens the key page with ?plan=pro, which offers the payment
    right after the key is created, so paying takes one email and not two.

    agent=True: sign-up driven by an agent. It receives a poll_token and polls /signup/poll;
    when the human clicks the link in the email, the key is handed to the agent (only once), not to the browser.
    The poll_token is returned in every case, even when no link is sent: it reveals nothing."""
    if not signup_open():
        raise ApiError(503, "sign-ups are closed")
    email_addr = _check_email(email_addr)
    lang = "fr" if lang == "fr" else "en"
    now = time.time()
    poll = _new_poll_token(now) if agent else None
    with db() as con:
        con.execute("DELETE FROM signups WHERE client IS NULL AND created < ?", (now - 24 * 3600,))
        if _email_client(con, email_addr):
            subject, text, title, body, button, note = SIGNUP_MAIL_EXISTS
            link = ""
        else:
            if _slots_full(con, email_addr):
                raise ApiError(503, "no free slot right now")
            recent = con.execute("SELECT COUNT(*) FROM signups WHERE email = ? AND created > ?",
                                 (email_addr, now - 3600)).fetchone()[0]
            if recent >= SIGNUP_LINKS_PER_EMAIL_HOUR:
                return poll                     # already sent: same response, no new email
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO signups (token_sha256, email, lang, created, poll_sha256) VALUES (?,?,?,?,?)",
                        (_hash_key(token), email_addr, lang, now, _hash_key(poll) if poll else None))
            subject, text, title, body, button, note = SIGNUP_MAIL
            # Token in the fragment: it reaches neither the site's server nor its logs.
            link = f"{SITE_URL}{'/fr' if lang == 'fr' else ''}/key{'?plan=pro' if plan == 'pro' else ''}#t={token}"
            text = text.format(link=link)
    send_mail(email_addr, subject, text, mail_html(title, body, button, link, note))
    return poll


def _new_poll_token(now):
    """Poll token: the issue time in clear (to expire even with no database row), then the random part."""
    return f"p{int(now):x}_{secrets.token_urlsafe(32)}"


def _poll_token_age(poll, now):
    try:
        age = now - int(poll[1:poll.index("_")], 16)
    except ValueError:
        return float("inf")
    return age if age >= -60 else float("inf")         # date in the future: forged token


def _create_free_client(con, email_addr):
    """Creates the free account for a confirmed email. Call inside a BEGIN IMMEDIATE transaction."""
    if _slots_full(con, email_addr):
        raise ApiError(503, "no free slot right now")
    slug = "".join(c if c.isalnum() or c in "-_." else "-" for c in email_addr)[:40]
    if is_bench_email(email_addr):
        name = f"{BENCH_PREFIX}{slug}-{secrets.token_hex(3)}"
    else:
        if slug.startswith("bench"):        # the free-bench- prefix is reserved for benchmark accounts
            slug = "u-" + slug[:38]
        name = f"{SIGNUP_PREFIX}{slug}-{secrets.token_hex(3)}"
    key = _new_key()
    con.execute("INSERT INTO clients VALUES (?,?,?,?,?,NULL)", (name, _hash_key(key), SIGNUP_MAX_VMS, 0, clock()))
    return name, key


def _free_limits():
    return {"max_vms": SIGNUP_MAX_VMS, "lifetime_s": MAX_LIFETIME_S, "internet": SIGNUP_INTERNET,
            "max_mem_mib": SIGNUP_MAX_MEM_MIB, "hours_month": SIGNUP_HOURS_MONTH}


def confirm_signup(token):
    """Exchanges a valid token for an API key. The token works only once."""
    if not signup_open():
        raise ApiError(503, "sign-ups are closed")
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        raise ApiError(400, "invalid or expired link")
    now, h = time.time(), _hash_key(token)
    con = db()
    try:
        with con:       # one transaction: two simultaneous clicks do not create two accounts
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT email, poll_sha256 FROM signups WHERE token_sha256 = ? AND used IS NULL"
                              " AND confirmed IS NULL AND created > ?", (h, now - SIGNUP_TOKEN_TTL_S)).fetchone()
            if row is None or _email_client(con, row[0]):
                raise ApiError(400, "invalid or expired link")
            if row[1]:      # sign-up started by an agent: the key goes to it, not to the browser
                if _slots_full(con, row[0]):
                    raise ApiError(503, "no free slot right now")
                con.execute("UPDATE signups SET confirmed = ? WHERE token_sha256 = ?", (now, h))
                return {"agent": True, **_free_limits()}
            name, key = _create_free_client(con, row[0])
            con.execute("UPDATE signups SET used = ?, client = ? WHERE token_sha256 = ?", (now, name, h))
    finally:
        con.close()
    return {"key": key, **_free_limits()}


def poll_signup(poll):
    """Polled by the agent: 202 until the human has clicked, then the key, only once."""
    if not signup_open():
        raise ApiError(503, "sign-ups are closed")
    if not isinstance(poll, str) or not 20 <= len(poll) <= 100:
        raise ApiError(400, "invalid poll_token")
    now, h = time.time(), _hash_key(poll)
    con = db()
    try:
        with con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT token_sha256, email, confirmed, used FROM signups WHERE poll_sha256 = ?"
                              " AND created > ?", (h, now - 2 * SIGNUP_TOKEN_TTL_S)).fetchone()
            if row is None:
                # No link behind this token (address already signed up, email limit reached, bot): it stays
                # "pending" until it expires, like a real one, so as to reveal nothing about the address.
                if _poll_token_age(poll, now) < 2 * SIGNUP_TOKEN_TTL_S:
                    return {"status": "pending"}
                raise ApiError(410, "expired: ask for a new link")
            if row[3]:
                raise ApiError(410, "already delivered")
            if not row[2]:
                return {"status": "pending"}
            if _email_client(con, row[1]):
                raise ApiError(410, "already delivered")
            name, key = _create_free_client(con, row[1])
            con.execute("UPDATE signups SET used = ?, client = ? WHERE token_sha256 = ?", (now, name, row[0]))
    finally:
        con.close()
    return {"status": "ready", "key": key, **_free_limits()}


# ---------- Clients and API keys ----------
def _hash_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _new_key():
    return "mvm_" + secrets.token_urlsafe(32)


def _check_client_name(name):
    if not name or len(name) > 64 or not all(c.isalnum() or c in "-_." for c in name):
        raise ValueError("client name: 1 to 64 characters among letters, digits, - _ .")


def add_client(name, max_vms=None, admin=False):
    """Creates a client and returns its API key (the only time it is visible: only the hash is stored)."""
    _check_client_name(name)
    max_vms = DEFAULT_CLIENT_MAX_VMS if max_vms is None else int(max_vms)
    if max_vms < 0:
        raise ValueError("negative quota")
    key = _new_key()
    con = db()
    try:
        with con:
            con.execute("INSERT INTO clients VALUES (?,?,?,?,?,NULL)",
                        (name, _hash_key(key), max_vms, int(bool(admin)), clock()))
    except sqlite3.IntegrityError:
        raise ValueError(f"client {name} already exists") from None
    finally:
        con.close()
    return key


def _update_client(name, sql, *args):
    con = db()
    with con:
        n = con.execute(f"UPDATE clients SET {sql} WHERE name=?", (*args, name)).rowcount
    con.close()
    if not n:
        raise ValueError(f"unknown client {name}")


def rotate_client_key(name):
    key = _new_key()
    _update_client(name, "key_sha256=?, revoked=NULL", _hash_key(key))
    return key


def revoke_client(name):
    _update_client(name, "revoked=?", clock())


def revoke_bench_clients():
    """End of a benchmark campaign: disables all free-bench-… accounts at once."""
    with db() as con:
        return con.execute("UPDATE clients SET revoked=? WHERE revoked IS NULL AND name LIKE ?",
                           (clock(), BENCH_PREFIX + "%")).rowcount


def set_client_quota(name, max_vms):
    if int(max_vms) < 0:
        raise ValueError("negative quota")
    _update_client(name, "max_vms=?", int(max_vms))


def list_clients():
    con = db()
    rows = con.execute("SELECT name, max_vms, admin, created, revoked FROM clients ORDER BY name").fetchall()
    con.close()
    return [{"name": n, "max_vms": q, "admin": bool(a), "created": c, "revoked": r} for n, q, a, c, r in rows]


def authenticate(header):
    """Returns the client matching the Authorization header, or None."""
    if not header or not header.startswith("Bearer "):
        return None
    key = header[len("Bearer "):].strip()
    if not key:
        return None
    con = db()
    row = con.execute("SELECT name, max_vms, admin FROM clients WHERE key_sha256=? AND revoked IS NULL",
                      (_hash_key(key),)).fetchone()
    con.close()
    return {"name": row[0], "max_vms": row[1], "admin": bool(row[2])} if row else None


def client_vm_count(name):
    return (sum(1 for v in VMS.values() if v["client"] == name)
            + sum(1 for p in PENDING.values() if p["client"] == name))


def bench_vm_count():
    return (sum(1 for v in VMS.values() if is_bench_client(v["client"]))
            + sum(1 for p in PENDING.values() if is_bench_client(p["client"])))


def _check_size(mem_mib, vcpus, jailed):
    if isinstance(mem_mib, bool) or not isinstance(mem_mib, int) or not 128 <= mem_mib <= MAX_MEM_MIB:
        raise ApiError(400, f"mem_mib must be an integer between 128 and {MAX_MEM_MIB}")
    if isinstance(vcpus, bool) or not isinstance(vcpus, (int, float)) or not math.isfinite(vcpus):
        raise ApiError(400, "vcpus must be a number")
    if not jailed:
        if not float(vcpus).is_integer():
            raise ApiError(400, "fractional vCPUs need the jailer (MICROVM_JAILER=1)")
        if not 1 <= vcpus <= MAX_VCPUS:
            raise ApiError(400, f"vcpus must be an integer between 1 and {MAX_VCPUS}")
        return mem_mib, int(vcpus)
    if not MIN_VCPUS <= vcpus <= MAX_VCPUS:
        raise ApiError(400, f"vcpus must be between {MIN_VCPUS} and {MAX_VCPUS}")
    return mem_mib, int(vcpus) if float(vcpus).is_integer() else round(float(vcpus), 2)


def _snap_paths(vm, gen):
    return f"{vm['dir']}/vm{gen}.snap", f"{vm['dir']}/vm{gen}.mem"


def fc_path(vm, host_path):
    """Path as Firecracker sees it: relative to the chroot when the VM runs under the jailer."""
    if not vm["jailed"]:
        return host_path
    return "/" + os.path.relpath(host_path, vm["dir"])


def get_vm(vm_id):
    with LOCK:
        vm = VMS.get(vm_id)
    if vm is None:
        raise ApiError(404, "unknown vm")
    return vm


def _require(vm, *states):
    if vm["state"] == "destroyed":
        raise ApiError(404, "unknown vm")
    if vm["state"] not in states:
        raise ApiError(409, f"not possible in state {vm['state']}")


# ---------- Lifecycle ----------
def create_vm(mem_mib=1024, vcpus=1, internet=False, client="default", max_vms=None, lifetime_s=None, keep_awake=False,
              image="base"):
    """max_vms: the client's concurrent VM quota (None = no quota). Hibernated VMs count:
    they keep their disk and network slot and can resume at any time.
    lifetime_s: time before automatic destruction (MAX_LIFETIME_S by default), already validated by the caller.
    keep_awake: the VM never hibernates for inactivity (an agent running on its own inside); billed until expiry."""
    jailed = JAILER
    mem_mib, vcpus = _check_size(mem_mib, vcpus, jailed)
    with LOCK:
        if max_vms is not None and client_vm_count(client) >= max_vms:
            raise ApiError(429, f"quota reached: at most {max_vms} VMs at once")
        if is_bench_client(client) and bench_vm_count() >= BENCH_MAX_VMS:
            raise ApiError(429, f"benchmark capacity reached: at most {BENCH_MAX_VMS} benchmark VMs at once, retry shortly")
        if len(VMS) + len(PENDING) >= MAX_VMS:
            raise ApiError(503, "capacity reached")
        vm_id = uuid.uuid4().hex[:10]
        slot = free_slot()
        PENDING[vm_id] = {"slot": slot, "client": client}
    base = NET.network_address + slot * 4
    host_ip, guest_ip = str(base + 1), str(base + 2)
    if jailed:
        jail_dir = f"{JAILER_CHROOT_BASE}/{os.path.basename(FC_BIN)}/{vm_id}"
        vdir = f"{jail_dir}/root"
    else:
        jail_dir, vdir = None, f"{VMS_DIR}/{vm_id}"
    now = clock()
    vm = {"id": vm_id, "slot": slot, "tap": f"fc-{vm_id}"[:15], "host_ip": host_ip, "ip": guest_ip,
          "dir": vdir, "api_sock": f"{vdir}/api.sock", "proc": None, "mem_mib": mem_mib, "vcpus": vcpus,
          "internet": bool(internet), "keep_awake": bool(keep_awake), "client": client, "state": "booting", "created": now,
          "expires": now + (MAX_LIFETIME_S if lifetime_s is None else lifetime_s),
          "last_active": now, "running_s": 0.0, "resumed_at": now, "snap_gen": 0,
          "lock": threading.RLock(), "busy": 0, "jailed": jailed, "jail_dir": jail_dir,
          "uid": JAILER_UID_BASE + slot if jailed else None, "zdr": ZDR, "image": image}
    try:
        with _LAUNCH_SLOTS:
            _launch(vm)
    except BaseException:
        # Nothing may leak if the launch fails: slot, tap, nft rule, directory.
        _teardown(vm)
        with LOCK:
            PENDING.pop(vm_id, None)
        raise
    with LOCK:
        PENDING.pop(vm_id, None)
        VMS[vm_id] = vm
    t0 = time.monotonic()
    if not wait_ssh(guest_ip):
        destroy_vm(vm_id)
        raise RuntimeError("the VM did not boot (see console.log)")
    with vm["lock"]:
        if vm["state"] == "booting":   # otherwise destroyed during boot
            vm["state"] = "running"
            vm["boot_ms"] = int((time.monotonic() - t0) * 1000)
        return public(vm)


def image_path(image):
    return BASE_ROOTFS if image == "base" else f"{os.path.dirname(BASE_ROOTFS)}/rootfs-{image}.ext4"


def _image_arg(image, client):
    if image not in IMAGES:
        raise ApiError(400, f"image must be one of: {', '.join(IMAGES)}")
    if image != "base" and on_free_plan(client):
        raise ApiError(403, f"the {image} image is included in the Pro plan")
    if not os.path.exists(image_path(image)):
        raise ApiError(503, f"the {image} image is not available on this server yet")
    return image


def _launch(vm):
    os.makedirs(vm["dir"])
    if vm["zdr"]:
        _open_encrypted_volume(vm)
    rootfs = f"{vm['dir']}/rootfs.ext4"
    img = image_path(vm.get("image", "base"))
    if vm["zdr"] and SHARED_BASE:
        _attach_overlay(vm, img, rootfs)
    else:
        # Copy-on-write copy if the filesystem allows it (XFS, btrfs), otherwise a full copy.
        sh("cp", "--reflink=auto", "--sparse=always", img, rootfs)
    kernel = KERNEL
    if vm["jailed"]:
        # Everything Firecracker reads must be in the chroot. Kernel as a hard link (read-only, shared),
        # disk and root directory owned by the VM's user (Firecracker creates its socket and snapshots there).
        kernel = f"{vm['dir']}/vmlinux"
        try:
            os.link(KERNEL, kernel)
        except OSError:
            shutil.copyfile(KERNEL, kernel)
        os.chown(vm["dir"], vm["uid"], vm["uid"])
        os.chown(rootfs, vm["uid"], vm["uid"])
    tap = vm["tap"]
    owner = ["user", str(vm["uid"]), "group", str(vm["uid"])] if vm["jailed"] else []
    sh("ip", "tuntap", "add", "dev", tap, "mode", "tap", *owner)   # non-root Firecracker must be able to open it
    vm["tap_created"] = True
    sh("ip", "addr", "add", f"{vm['host_ip']}/30", "dev", tap)
    sh("ip", "link", "set", tap, "up")
    if vm["internet"]:
        sh("nft", "add", "element", "inet", "microvm", "allowed_ifaces", "{", tap, "}")
    mac = "06:00:%02x:%02x:%02x:%02x" % tuple(int(x) for x in vm["ip"].split("."))
    config = {
        "boot-source": {
            "kernel_image_path": fc_path(vm, kernel),
            "boot_args": f"console=ttyS0 reboot=k panic=1 pci=off quiet fcip={vm['ip']},{vm['host_ip']}",
        },
        "drives": [{"drive_id": "rootfs", "path_on_host": fc_path(vm, rootfs),
                    "is_root_device": True, "is_read_only": False}],
        "machine-config": {"vcpu_count": math.ceil(vm["vcpus"]), "mem_size_mib": vm["mem_mib"]},
        "network-interfaces": [{"iface_id": "eth0", "guest_mac": mac, "host_dev_name": tap}],
    }
    with open(f"{vm['dir']}/config.json", "w") as f:
        json.dump(config, f)
    _spawn(vm, ["--api-sock", fc_path(vm, vm["api_sock"]), "--config-file", fc_path(vm, f"{vm['dir']}/config.json")])


_BASE_LOOPS = {}       # image path -> ((inode, mtime), read-only loop device shared by every VM on it)
_BASE_LOCK = threading.Lock()


def _losetup(*args):
    return subprocess.run(["losetup", "--find", "--show", *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _base_loop(img):
    st = os.stat(img)
    key = (st.st_ino, st.st_mtime_ns)
    with _BASE_LOCK:
        cur = _BASE_LOOPS.get(img)
        if cur is None or cur[0] != key:
            # A rebuilt image gets a new device; the old one stays for the VMs still running on it.
            _BASE_LOOPS[img] = (key, _losetup("--read-only", img))
        return _BASE_LOOPS[img][1]


def _make_block_node(path, dev):
    """Device node of the VM's disk inside its directory (the jailer's chroot sees nothing else)."""
    os.mknod(path, 0o600 | stat.S_IFBLK, os.stat(dev).st_rdev)


def _attach_overlay(vm, img, rootfs):
    """The VM's disk: the base image, shared and read-only, under a copy-on-write layer whose file lives in the
    VM's encrypted volume. Nothing is copied at launch; what the VM writes is encrypted like the rest of it.
    The base image holds no client data."""
    base = _base_loop(img)
    size = os.path.getsize(img)
    cow = f"{vm['dir']}/cow.img"
    fd = os.open(cow, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.ftruncate(fd, size)        # sparse: holds only the blocks the VM writes, at most the whole image
    finally:
        os.close(fd)
    vm["cow_loop"] = _losetup(cow)
    name = f"{SNAP_PREFIX}{vm['id']}"
    sh("dmsetup", "create", name, "--table", f"0 {size // 512} snapshot {base} {vm['cow_loop']} N 16")
    vm["snap_name"] = name
    _make_block_node(rootfs, f"{DEV_MAPPER}/{name}")


def _detach_overlay(vm):
    if vm.get("snap_name"):
        r = subprocess.run(["dmsetup", "remove", "--retry", vm["snap_name"]], capture_output=True)
        if r.returncode != 0:
            print("copy-on-write disk not removed:", vm["snap_name"], r.stderr[-200:])
        vm["snap_name"] = None
    if vm.get("cow_loop"):
        subprocess.run(["losetup", "-d", vm["cow_loop"]], capture_output=True)
        vm["cow_loop"] = None


def _open_encrypted_volume(vm):
    """Mounts a dm-crypt volume with an ephemeral key on vm["dir"]: the key goes through stdin and is kept nowhere."""
    os.makedirs(CRYPT_DIR, mode=0o700, exist_ok=True)
    img = f"{CRYPT_DIR}/{vm['id']}.img"
    # Base disk + two generations of memory snapshot (the old one lives until the new one is done) + margin.
    size = os.path.getsize(image_path(vm.get("image", "base"))) + 2 * vm["mem_mib"] * 2**20 + 256 * 2**20
    fd = os.open(img, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.ftruncate(fd, size)    # sparse file: only written blocks take up disk space, encrypted
    finally:
        os.close(fd)
    vm["crypt_img"] = img
    name = f"{CRYPT_PREFIX}{vm['id']}"
    subprocess.run(["cryptsetup", "open", "--type", "plain", "--cipher", "aes-xts-plain64", "--key-size", "512",
                    "--key-file", "-", "--keyfile-size", "64", img, name],
                   input=os.urandom(64), check=True, capture_output=True)
    vm["crypt_name"] = name
    dev = f"{DEV_MAPPER}/{name}"
    sh("mkfs.ext4", "-q", "-m", "0", "-E", "nodiscard,lazy_itable_init=1,lazy_journal_init=1", dev)
    sh("mount", "-o", "nosuid,noatime", dev, vm["dir"])
    vm["mounted"] = True


def _close_encrypted_volume(vm):
    if vm.pop("mounted", False):
        if subprocess.run(["umount", vm["dir"]], capture_output=True).returncode != 0:
            subprocess.run(["umount", "-l", vm["dir"]], capture_output=True)
    if vm.get("crypt_name"):
        r = subprocess.run(["cryptsetup", "close", vm["crypt_name"]], capture_output=True)
        if r.returncode != 0:
            print("encrypted volume not closed:", vm["crypt_name"], r.stderr[-200:])
        vm["crypt_name"] = None
    if vm.get("crypt_img"):
        try:
            os.unlink(vm["crypt_img"])
        except FileNotFoundError:
            pass
        vm["crypt_img"] = None


def _no_core_dump():
    # Firecracker's memory is the VM's memory: a core dump would write it to disk in clear.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def jailer_cmd(vm, fc_args):
    quota = max(1000, int(vm["vcpus"] * CPU_PERIOD_US))
    return [JAILER_BIN, "--id", vm["id"], "--exec-file", FC_BIN,
            "--uid", str(vm["uid"]), "--gid", str(vm["uid"]),
            "--chroot-base-dir", JAILER_CHROOT_BASE,
            "--cgroup-version", "2", "--parent-cgroup", JAILER_PARENT_CGROUP,
            "--cgroup", f"cpu.max={quota} {CPU_PERIOD_US}",
            "--", *fc_args]


def _spawn(vm, fc_args):
    argv = jailer_cmd(vm, fc_args) if vm["jailed"] else [FC_BIN, *fc_args]
    # The log file stays open in the child process only: no descriptor leaks here.
    # Without --daemonize or --new-pid-ns, the jailer execs Firecracker: same pid, direct kill().
    with open(f"{vm['dir']}/console.log", "ab") as log:
        vm["proc"] = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      preexec_fn=_no_core_dump)


def _cgroup_dir(vm):
    return f"{CGROUP_ROOT}/{JAILER_PARENT_CGROUP}/{vm['id']}"


def _reset_jail(vm):
    """Erases what the jailer created on the previous launch, so the same VM can be relaunched."""
    shutil.rmtree(f"{vm['dir']}/dev", ignore_errors=True)       # mknod would fail on an existing node
    # The jailer also refuses to relaunch if its pid file exists (seen on Firecracker 1.18).
    for f in (os.path.basename(FC_BIN), f"{os.path.basename(FC_BIN)}.pid"):
        if os.path.exists(f"{vm['dir']}/{f}"):
            os.unlink(f"{vm['dir']}/{f}")
    _remove_cgroup(vm)


def _remove_cgroup(vm):
    try:
        os.rmdir(_cgroup_dir(vm))
    except FileNotFoundError:
        pass
    except OSError as e:
        print("cgroup not removed:", _cgroup_dir(vm), e)


def _teardown(vm):
    proc = vm.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()
        proc.wait()
    if vm.get("tap_created"):
        if vm["internet"]:
            subprocess.run(["nft", "delete", "element", "inet", "microvm", "allowed_ifaces",
                            "{", vm["tap"], "}"], capture_output=True)
        subprocess.run(["ip", "link", "del", vm["tap"]], capture_output=True)
    _detach_overlay(vm)           # its layer file lives in the encrypted volume: release it first
    _close_encrypted_volume(vm)   # before the rmtree: otherwise we would erase a still-open volume file by file
    shutil.rmtree(vm["jail_dir"] or vm["dir"], ignore_errors=True)  # erases the session disk
    if vm["jailed"]:
        _remove_cgroup(vm)


# Client commands run in their own control group, limited in number of processes and with lower
# priority than the rest. Without it, a fork bomb exhausts sshd's quota (1174 tasks) and the VM, though
# still running, refuses any new connection.
AGENT_SCOPE = ("exec systemd-run --quiet --scope --slice=hangar-agent.slice -p TasksMax=2048 -p CPUWeight=20"
               " -- bash -c ")
SSH_DOWN = (b"kex_exchange_identification", b"Connection refused", b"Connection timed out", b"Connection reset",
            b"Connection closed by", b"ssh: connect to host", b"No route to host")


# Without outbound access, a VM's packets are dropped by the host: pip, git or curl fail with one of these
# messages. We say so in the response, otherwise the agent only sees a DNS error and looks elsewhere for the fault.
NET_ERRORS = (b"Temporary failure in name resolution", b"Temporary failure resolving", b"Could not resolve host",
              b"Name or service not known", b"Network is unreachable", b"No route to host", b"Failed to connect to",
              b"Failed to establish a new connection", b"unable to resolve host", b"EAI_AGAIN", b"ENETUNREACH",
              b"Connection timed out", b"network is unreachable", b"dial tcp", b"Unable to connect to")


def network_hint(vm, exit_code, stdout, stderr):
    """Sentence to attach to the result of a command that failed on the network in a VM without internet, else None.
    The output is read in memory for the time of the response; nothing of it is kept."""
    if exit_code == 0 or vm["internet"] or not any(m in stderr or m in stdout[-20000:] for m in NET_ERRORS):
        return None
    if not SIGNUP_INTERNET and on_free_plan(vm["client"]):
        return ("this VM has no internet access, so network calls fail. Internet access is not included in the free "
                f"plan: upgrade to Pro with POST /billing/checkout or at {SITE_URL}/billing.")
    return ("this VM has no internet access, so network calls fail. Create the VM with \"internet\": true, or open it "
            "now with POST /vms/{id}/internet {\"enabled\": true} (MCP tool set_internet).")


def set_internet(vm_id, enabled):
    """Opens or cuts outbound access of an existing VM, without recreating it."""
    vm = get_vm(vm_id)
    with vm["lock"]:
        _require(vm, "running", "paused", "hibernated")
        if bool(enabled) != vm["internet"]:
            sh("nft", "add" if enabled else "delete", "element", "inet", "microvm", "allowed_ifaces",
               "{", vm["tap"], "}")
            vm["internet"] = bool(enabled)
        return public(vm)


def exec_vm(vm_id, cmd, timeout=60, max_out=100000):
    vm = get_vm(vm_id)
    with vm["lock"]:
        _require(vm, "running", "paused", "hibernated")
        _resume(vm)
        vm["busy"] += 1          # the reaper does not hibernate a VM that is running a command
        vm["last_active"] = clock()
    try:
        r = subprocess.run(["ssh", "-i", SSH_KEY, "-o", "StrictHostKeyChecking=no",
                            "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                            "-o", "ConnectTimeout=10", f"root@{vm['ip']}", AGENT_SCOPE + shlex.quote(cmd)],
                           capture_output=True, timeout=timeout)
    finally:
        with vm["lock"]:
            vm["busy"] -= 1
            vm["last_active"] = clock()
    # 255 is ssh's own exit code: if its message is about the connection, the VM no longer responds.
    vm["responsive"] = not (r.returncode == 255 and not r.stdout and any(m in r.stderr for m in SSH_DOWN))
    if not vm["responsive"]:
        raise ApiError(503, "the VM no longer responds (saturated or crashed from the inside): "
                            "destroy it and create a new one")
    # Output as bytes, decoded here: binary output (cat of an executable) must not make the call fail.
    out = {"exit_code": r.returncode, "stdout": r.stdout[-max_out:].decode(errors="replace"),
           "stderr": r.stderr[-20000:].decode(errors="replace")}
    hint = network_hint(vm, r.returncode, r.stdout, r.stderr)
    if hint:
        out["hint"] = hint
    return out


def pause_vm(vm_id):
    vm = get_vm(vm_id)
    with vm["lock"]:
        _require(vm, "running", "paused", "hibernated")
        if vm["state"] == "running":
            _pause(vm)
        return public(vm)


def _pause(vm):
    fc_call(vm, "PATCH", "/vm", {"state": "Paused"})
    vm["running_s"] += clock() - vm["resumed_at"]
    vm["state"] = "paused"


def hibernate_vm(vm_id):
    vm = get_vm(vm_id)
    with vm["lock"]:
        _hibernate(vm)
        return public(vm)


def _hibernate(vm):
    """Full snapshot (memory + state) to disk, then Firecracker is stopped: the RAM goes back to the host."""
    _require(vm, "running", "paused", "hibernated")
    if vm["state"] == "hibernated":
        return
    if vm["state"] == "running":
        _pause(vm)
    # New pair of files on each hibernation: after a resume, Firecracker keeps the previous memory
    # file mapped in memory (MAP_PRIVATE); overwriting it would corrupt the running VM.
    gen = vm["snap_gen"] + 1
    snap, mem = _snap_paths(vm, gen)
    fc_call(vm, "PUT", "/snapshot/create", {"snapshot_type": "Full", "snapshot_path": fc_path(vm, snap),
                                            "mem_file_path": fc_path(vm, mem)}, timeout=SNAPSHOT_TIMEOUT_S)
    vm["proc"].kill()
    vm["proc"].wait()
    for old in _snap_paths(vm, vm["snap_gen"]):
        if os.path.exists(old):
            os.unlink(old)
    vm["snap_gen"] = gen
    vm["state"] = "hibernated"


def _wait_api_socket(vm, timeout=5):
    end = time.monotonic() + timeout
    while True:
        if vm["proc"].poll() is not None:
            raise RuntimeError("Firecracker exited at startup (see console.log)")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(vm["api_sock"])
            return
        except OSError:
            if time.monotonic() > end:
                raise RuntimeError("Firecracker did not open its socket") from None
            time.sleep(0.01)


def _restore(vm):
    if os.path.exists(vm["api_sock"]):
        os.unlink(vm["api_sock"])
    if vm["jailed"]:
        _reset_jail(vm)
    t0 = time.monotonic()
    _spawn(vm, ["--api-sock", fc_path(vm, vm["api_sock"])])
    snap, mem = _snap_paths(vm, vm["snap_gen"])
    try:
        _wait_api_socket(vm)
        fc_call(vm, "PUT", "/snapshot/load", {"snapshot_path": fc_path(vm, snap),
                                              "mem_backend": {"backend_type": "File",
                                                              "backend_path": fc_path(vm, mem)},
                                              "resume_vm": True}, timeout=SNAPSHOT_TIMEOUT_S)
    except BaseException:
        # No orphan process: the VM stays hibernated and can be resumed later.
        if vm["proc"].poll() is None:
            vm["proc"].kill()
            vm["proc"].wait()
        raise
    vm["restore_ms"] = int((time.monotonic() - t0) * 1000)


def resume_vm(vm_id):
    vm = get_vm(vm_id)
    with vm["lock"]:
        _require(vm, "running", "paused", "hibernated")
        _resume(vm)
        return public(vm)


def _resume(vm):
    if vm["state"] == "hibernated":
        _restore(vm)
    elif vm["state"] == "paused":
        fc_call(vm, "PATCH", "/vm", {"state": "Resumed"})
    else:
        return
    vm["resumed_at"] = vm["last_active"] = clock()
    vm["state"] = "running"


# ---------- Preview URLs ----------
# https://<port>-<token>.<PREVIEW_DOMAIN>: Caddy asks /_preview/auth where to send the request, then relays it
# to the VM's port. The token exists only in the in-memory VM: it disappears with it.
_PREVIEW_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def _preview_host_re():
    return re.compile(r"([0-9]{1,5})-([a-z0-9]{%d})\.%s" % (PREVIEW_TOKEN_LEN, re.escape(PREVIEW_DOMAIN)))


def preview_url(port, token):
    return f"https://{port}-{token}.{PREVIEW_DOMAIN}"


def list_ports(vm):
    return [{"port": p, "url": preview_url(p, t)} for p, t in sorted(vm.get("ports", {}).items())]


def _port_arg(port):
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ApiError(400, "port must be an integer between 1 and 65535")
    if port == 22:
        raise ApiError(400, "port 22 (SSH) cannot be exposed")
    return port


def open_port(vm_id, port, client):
    if on_free_plan(client):
        raise ApiError(403, "preview URLs are included in the Pro plan")
    port = _port_arg(port)
    vm = get_vm(vm_id)
    with vm["lock"]:
        if vm["state"] == "destroyed":
            raise ApiError(404, "unknown vm")
        ports = vm.setdefault("ports", {})
        if port not in ports:
            if len(ports) >= PREVIEW_MAX_PORTS:
                raise ApiError(409, f"at most {PREVIEW_MAX_PORTS} ports per VM: close one first")
            ports[port] = "".join(secrets.choice(_PREVIEW_ALPHABET) for _ in range(PREVIEW_TOKEN_LEN))
        return {"port": port, "url": preview_url(port, ports[port])}


def close_port(vm_id, port):
    vm = get_vm(vm_id)
    with vm["lock"]:
        if vm.get("ports", {}).pop(port, None) is None:
            raise ApiError(404, "this port is not exposed")
    return {"closed": port}


def _desktop_vm(vm_id):
    vm = get_vm(vm_id)
    if vm.get("image") != "desktop":
        raise ApiError(409, 'this VM has no desktop: create it with "image": "desktop"')
    return vm


def start_desktop(vm_id, client):
    """Starts the desktop (Xvnc, XFCE, noVNC) and the IDE in the VM, then exposes both as preview URLs."""
    _desktop_vm(vm_id)
    r = exec_vm(vm_id, "hangar-desktop start", timeout=90)
    if r["exit_code"] != 0:
        raise ApiError(502, "the desktop did not start: " + (r["stderr"] or r["stdout"])[-500:])
    desktop = open_port(vm_id, DESKTOP_PORT, client)["url"]
    ide = open_port(vm_id, IDE_PORT, client)["url"]
    return {"desktop_url": desktop + "/", "ide_url": ide + "/"}


def desktop_screenshot(vm_id):
    """JPEG of the desktop as the human sees it, so an agent can check what it built."""
    _desktop_vm(vm_id)
    r = exec_vm(vm_id, "hangar-desktop screenshot", timeout=30, max_out=8 * 2**20)
    if r["exit_code"] != 0:
        raise ApiError(409, "no desktop to capture: start it with POST /vms/<id>/desktop")
    return {"mime": "image/jpeg", "data": "".join(r["stdout"].split())}


def _proxied_ips(ports_of):
    """Guest IPs with an established TCP connection from the host to one of their exposed ports.
    Caddy relays previews from the host: an open WebSocket (desktop, IDE, dev server) is a user at work."""
    out = set()
    try:
        with open(f"{PROC_ROOT}/net/tcp") as f:
            lines = f.read().splitlines()[1:]
    except OSError:
        return out
    for line in lines:
        fields = line.split()
        if len(fields) < 4 or fields[3] != "01":            # 01 = ESTABLISHED
            continue
        ip_hex, port_hex = fields[2].split(":")
        ip = socket.inet_ntoa(int(ip_hex, 16).to_bytes(4, "little"))
        if int(port_hex, 16) in ports_of.get(ip, ()):
            out.add(ip)
    return out


def preview_target(host):
    """Host of a preview request -> (vm, port), woken up if needed. ApiError if the link leads nowhere."""
    m = _preview_host_re().fullmatch((host or "").lower().split(":")[0])
    if not m:
        raise ApiError(404, "unknown preview")
    port, token = int(m.group(1)), m.group(2)
    with LOCK:
        vms = list(VMS.values())
    vm = next((v for v in vms if hmac.compare_digest(v.get("ports", {}).get(port, ""), token)), None)
    if vm is None:
        raise ApiError(404, "unknown preview")
    if free_hours_left(vm["client"]) == 0:
        raise ApiError(402, "the free VM hours of this account are used up")
    with vm["lock"]:
        if vm["state"] not in ("running", "paused", "hibernated"):
            raise ApiError(404 if vm["state"] == "destroyed" else 503, "unknown preview"
                           if vm["state"] == "destroyed" else "the VM is not ready")
        _resume(vm)
        vm["last_active"] = clock()      # a page view counts as activity: no hibernation
    return vm, port


PREVIEW_PAGES = {
    404: ("This preview does not exist", "The link is wrong, the port was closed, or its VM was destroyed."),
    402: ("Preview paused", "The free VM hours of this account are used up for this month."),
    503: ("Preview not ready", "The VM is starting. Reload in a moment."),
}


def preview_page(status):
    title, text = PREVIEW_PAGES.get(status, ("Preview unavailable", "Try again in a moment."))
    return (f'<!DOCTYPE html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<meta name="robots" content="noindex"><title>{title} · Hangar</title>'
            f'<body style="font:15px/1.5 system-ui,sans-serif;max-width:520px;margin:18vh auto;padding:0 24px;color:#18181b">'
            f'<h1 style="font-size:20px">{title}</h1><p>{text}</p>'
            f'<p style="color:#71717a;font-size:13px">Served by <a href="https://usehangar.ai" style="color:inherit">Hangar</a>, '
            f'sovereign microVMs in Europe.</p></body></html>').encode()


def destroy_vm(vm_id):
    with LOCK:
        vm = VMS.pop(vm_id, None)
    if vm is None:
        return False
    with vm["lock"]:     # waits for an ongoing pause or hibernation to finish
        booted = "boot_ms" in vm
        if vm["state"] in ("running", "booting"):
            vm["running_s"] += clock() - vm["resumed_at"]
        vm["state"] = "destroyed"
        _teardown(vm)
    if booted:   # a VM that never booted is not billed
        record_usage((vm_id, vm["client"], vm["mem_mib"], vm["vcpus"], vm["created"], clock(), vm["running_s"],
                      vm.get("image", "base")))
    return True


def destroy_all():
    """Clean shutdown: destroys all VMs (usage recorded, volumes closed). Returns their count."""
    n = 0
    for vm_id in list(VMS):
        try:
            n += destroy_vm(vm_id)
        except Exception as e:  # noqa: BLE001
            print("shutdown:", vm_id, type(e).__name__, e)
    return n


def reap_once(now=None):
    now = clock() if now is None else now
    spent = {}      # free accounts that used up their hours for the month: their VMs stop
    ports_of = {v["ip"]: set(v["ports"]) for v in list(VMS.values()) if v.get("ports")}
    watched = _proxied_ips(ports_of) if ports_of else set()
    for vm_id, vm in list(VMS.items()):
        try:
            if now >= vm["expires"]:
                destroy_vm(vm_id)
                continue
            name = vm["client"]
            if name not in spent:
                spent[name] = free_hours_left(name, now) == 0
            if spent[name]:
                destroy_vm(vm_id)
                continue
            with vm["lock"]:
                if vm["state"] in ("running", "paused") and vm["proc"].poll() is not None:
                    crashed = True
                else:
                    crashed = False
                    if vm["state"] == "running" and vm["ip"] in watched:
                        vm["last_active"] = now
                    if (vm["state"] in ("running", "paused") and not vm["busy"] and not vm.get("keep_awake")
                            and now - vm["last_active"] > IDLE_PAUSE_S):
                        _hibernate(vm)
            if crashed:
                print("reaper: Firecracker stopped, VM destroyed:", vm_id)
                destroy_vm(vm_id)
        except Exception as e:  # noqa: BLE001
            print("reaper:", vm_id, e)


HEALTH = {"reaped": None, "boot_ok": None}     # last cleanup pass, outcome of the last VM boot


def reaper():
    while True:
        time.sleep(10)
        reap_once()
        HEALTH["reaped"] = time.time()


def health():
    """Public state of the VM API, revealing nothing about load or clients. Does not create a VM."""
    checks = {
        "images": all(os.path.exists(f) for f in (FC_BIN, KERNEL, BASE_ROOTFS)),          # what it takes to boot a VM
        "lifecycle": HEALTH["reaped"] is not None and time.time() - HEALTH["reaped"] < 60
                     or time.time() - STARTED < 60,                                         # the cleanup is running
        "capacity": len(VMS) + len(PENDING) < MAX_VMS,                                      # there is room left
        "last_boot": HEALTH["boot_ok"] is not False,                                        # the last VM booted
    }
    return {"status": "ok" if all(checks.values()) else "degraded", "checks": checks}


def public(vm):
    keys = ("id", "ip", "state", "image", "mem_mib", "vcpus", "internet", "keep_awake", "client", "created",
            "last_active", "boot_ms", "restore_ms", "expires")
    out = {k: vm.get(k) for k in keys}
    out["ports"] = list_ports(vm)
    out["expires_in_s"] = max(0, round(vm["expires"] - clock()))
    out["responsive"] = vm.get("responsive", True)     # false if the last command could not get into the VM
    running = clock() - vm["resumed_at"] if vm["state"] == "running" else 0
    out["running_s"] = round(vm["running_s"] + running, 1)
    return out


def record_usage(row, attempts=10):
    """Billing row of a destroyed VM. The VM is already gone: retry rather than lose the hours to a busy database."""
    for i in range(attempts):
        try:
            con = db()
            try:
                con.execute("INSERT INTO usage (vm, client, mem_mib, vcpus, started, ended, running_s, image)"
                            " VALUES (?,?,?,?,?,?,?,?)", row)
                con.commit()
                return
            finally:
                con.close()
        except sqlite3.OperationalError:
            if i == attempts - 1:
                print("usage NOT recorded, database busy:", row)
                return
            time.sleep(1 + i)


def usage(client=None):
    con = db()
    rows = con.execute("SELECT client, COUNT(*), SUM(running_s)/3600.0, SUM(running_s*mem_mib/1024.0)/3600.0 "
                       "FROM usage WHERE ? IS NULL OR client = ? GROUP BY client", (client, client)).fetchall()
    con.close()
    return [{"client": c, "vms": n, "vm_hours": round(h or 0, 3), "gb_hours": round(g or 0, 3)} for c, n, h, g in rows]


def month_start(now):
    t = time.gmtime(now)
    return calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0))


def hours_this_month(client, now=None):
    """Client's VM hours since the 1st of the month (UTC): VMs ended this month plus running VMs."""
    now = clock() if now is None else now
    con = db()
    done = con.execute("SELECT SUM(running_s) FROM usage WHERE client = ? AND ended >= ?",
                       (client, month_start(now))).fetchone()[0] or 0.0
    con.close()
    live = sum(v["running_s"] + (now - v["resumed_at"] if v["state"] == "running" else 0)
               for v in list(VMS.values()) if v["client"] == client)
    return (done + live) / 3600.0


def free_hours_left(client, now=None):
    """Hours left this month for a free account; None if the client is not limited."""
    if not on_free_plan(client) or SIGNUP_HOURS_MONTH <= 0:
        return None
    return max(0.0, SIGNUP_HOURS_MONTH - hours_this_month(client, now))


def check_free_hours(client):
    if free_hours_left(client) == 0:
        raise ApiError(402, f"free plan used up: {SIGNUP_HOURS_MONTH:g} VM hours this month. "
                            f"It resets on the 1st (UTC), or upgrade to Pro at {SITE_URL}/billing")


# ---------- Billing (Stripe) ----------
# Disabled until STRIPE_SECRET_KEY and STRIPE_PRICE_PRO are set. The API calls Stripe directly
# (HTTPS, standard library) and Stripe notifies it by webhook; we keep only the Stripe ids, the
# subscription status and the number of packs. No card data goes through us.
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
STRIPE_PRICE_PRO = os.environ.get("STRIPE_PRICE_PRO", "")
STRIPE_PRICE_PACK = os.environ.get("STRIPE_PRICE_PACK", "")
STRIPE_PORTAL_CONFIG = os.environ.get("STRIPE_PORTAL_CONFIG", "")
# Stripe account in test mode: only benchmark accounts (free-bench-…) pay there, with test cards.
STRIPE_TEST_SECRET_KEY = os.environ.get("STRIPE_TEST_SECRET_KEY", "")
STRIPE_TEST_WEBHOOK_SECRET = os.environ.get("STRIPE_TEST_WEBHOOK_SECRET", "")
STRIPE_TEST_PRICE_PRO = os.environ.get("STRIPE_TEST_PRICE_PRO", "")
STRIPE_TEST_PRICE_PACK = os.environ.get("STRIPE_TEST_PRICE_PACK", "")
STRIPE_TEST_PORTAL_CONFIG = os.environ.get("STRIPE_TEST_PORTAL_CONFIG", "")
PRO_MAX_VMS = int(os.environ.get("PRO_MAX_VMS", 5))          # concurrent VMs included in Pro
PACK_VMS = int(os.environ.get("PACK_VMS", 5))                # VMs added per pack
MAX_PACKS = 20
PAID_STATUSES = ("active", "trialing", "past_due")           # past_due: Stripe is still retrying the payment
WEBHOOK_TOLERANCE_S = 300


def billing_enabled(test=False):
    if test:
        return bool(STRIPE_TEST_SECRET_KEY and STRIPE_TEST_PRICE_PRO)
    return bool(STRIPE_SECRET_KEY and STRIPE_PRICE_PRO)


def _prices(test):
    """(Pro price, pack price) for the requested Stripe mode."""
    return (STRIPE_TEST_PRICE_PRO, STRIPE_TEST_PRICE_PACK) if test else (STRIPE_PRICE_PRO, STRIPE_PRICE_PACK)


def _form(params, prefix=""):
    """Encodes a nested dictionary the Stripe way: a[b][0][c]=v."""
    out = []
    for k, v in params.items():
        key = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, dict):
            out += _form(v, key)
        elif isinstance(v, list):
            for i, item in enumerate(v):
                out += _form(item, f"{key}[{i}]") if isinstance(item, dict) else [(f"{key}[{i}]", str(item))]
        elif isinstance(v, bool):
            out.append((key, "true" if v else "false"))
        elif v is not None:
            out.append((key, str(v)))
    return out


def stripe_call(method, path, params=None, test=False):
    """Calls the Stripe API; returns the decoded JSON. Errors become a 502 with no sensitive detail.
    test=True: test mode account (benchmark accounts)."""
    data = urllib.parse.urlencode(_form(params or {})).encode() if method == "POST" else None
    url = "https://api.stripe.com/v1" + path
    if method != "POST" and params:
        url += "?" + urllib.parse.urlencode(_form(params))
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {STRIPE_TEST_SECRET_KEY if test else STRIPE_SECRET_KEY}",
        "Stripe-Version": "2024-06-20"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error", {})
        except ValueError:
            err = {}
        print(f"Stripe {method} {path} : {e.code} {err.get('type', '')} {err.get('code', '')}")
        raise ApiError(502, "payment provider error, try again later") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        print(f"Stripe {method} {path} : injoignable")
        raise ApiError(502, "payment provider unreachable, try again later") from None


def billing_row(client):
    con = db()
    row = con.execute("SELECT customer, subscription, status, packs, prev_max_vms FROM billing WHERE client=?",
                      (client,)).fetchone()
    con.close()
    if not row:
        return None
    return dict(zip(("customer", "subscription", "status", "packs", "prev_max_vms"), row))


def is_pro(client):
    b = billing_row(client)
    return bool(b and b["status"] in PAID_STATUSES)


def on_free_plan(client):
    """An account from self-service sign-up stays limited until it has a paid subscription."""
    return client.startswith(SIGNUP_PREFIX) and not is_pro(client)


def plan_of(client):
    if is_pro(client):
        return "pro"
    return "free" if client.startswith(SIGNUP_PREFIX) else "custom"


def max_lifetime(client):
    """Maximum lifetime of a VM, counted from its creation."""
    return MAX_LIFETIME_S if on_free_plan(client) else max(MAX_LIFETIME_S, MAX_LIFETIME_PAID_S)


def _lifetime_arg(value, client, age=0.0):
    """Validates a VM "timeout" (seconds left before destruction): an integer, and the VM does not exceed
    the plan's cap since its creation (age = current age of the VM)."""
    cap = max_lifetime(client)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ApiError(400, "timeout must be a positive integer (seconds)")
    if age + value > cap:
        left = max(0, int(cap - age))
        hint = " Upgrade to Pro for VMs that live up to 24 hours." if on_free_plan(client) and cap < MAX_LIFETIME_PAID_S else ""
        raise ApiError(400, f"a VM lives at most {cap} s on your plan: timeout can be {left} at most for this VM.{hint}")
    return value


def _keep_awake_arg(value, client):
    if not isinstance(value, bool):
        raise ApiError(400, "keep_awake must be true or false")
    if value and on_free_plan(client):
        raise ApiError(403, "keep_awake is included in the Pro plan: free VMs hibernate after "
                            f"{IDLE_PAUSE_S // 60} minutes without an API call")
    return value


def set_keep_awake(vm_id, value, client):
    """Turns keep-awake on or off. Turning it on wakes a sleeping VM."""
    value = _keep_awake_arg(value, client)
    vm = get_vm(vm_id)
    with vm["lock"]:
        if vm["state"] == "destroyed":
            raise ApiError(404, "unknown vm")
        vm["keep_awake"] = value
        if value and vm["state"] in ("paused", "hibernated"):
            _resume(vm)
        vm["last_active"] = clock()
        return public(vm)


def set_vm_timeout(vm_id, value, client):
    vm = get_vm(vm_id)
    with vm["lock"]:
        if vm["state"] == "destroyed":
            raise ApiError(404, "unknown vm")
        now = clock()
        vm["expires"] = now + _lifetime_arg(value, client, now - vm["created"])
        return public(vm)


# Shown under Stripe's payment button (Markdown links, 1200 characters at most).
CHECKOUT_TERMS = {
    "en": (f"By subscribing you accept the [terms of service]({SITE_URL}/terms). Billed monthly, no commitment: "
           f"[cancel any time]({SITE_URL}/terms#stopping) from the billing portal, and your key goes back to the "
           "free plan at the end of the paid month."),
    "fr": (f"En vous abonnant, vous acceptez les [conditions d'utilisation]({SITE_URL}/fr/terms). Facturé chaque mois, "
           f"sans engagement : [résiliation à tout moment]({SITE_URL}/fr/terms#stopping) depuis le portail de "
           "facturation ; votre clé revient à l'offre gratuite à la fin du mois payé."),
}
BILLING_LINK_TTL_S = 3600
BILLING_LINKS_PER_CLIENT_HOUR = 3
BILLING_MAIL = ("Your Hangar billing link",
                "Hi,\n\nOpen this link to upgrade your Hangar key to Pro or manage your subscription. It expires in "
                "one hour:\n\n    {link}\n\nIf you did not ask for it, ignore this email: nothing changes.\n",
                "Your Hangar billing link",
                "Open the billing page for your key: upgrade to Pro, change the number of VMs, or manage your "
                "subscription. The button expires in one hour.",
                "Open billing",
                "If you did not ask for it, ignore this email: nothing changes.")


def request_billing_link(email_addr, lang=""):
    """Emails a link to the billing page of the account tied to this address: nobody has to paste their key
    into a web page. The response is the same whether the address has an account or not.

    An address with no account gets the sign-up link instead, marked plan=pro: the key page then offers the
    payment. Before, such a visitor was told to check their inbox and never received anything."""
    if not billing_enabled() or not SMTP_HOST:
        raise ApiError(503, "payments are not open yet")
    email_addr = _check_email(email_addr)
    now = time.time()
    with db() as con:
        con.execute("DELETE FROM billing_links WHERE created < ?", (now - BILLING_LINK_TTL_S,))
        client = _email_client(con, email_addr)
        if client and con.execute("SELECT 1 FROM clients WHERE name = ? AND revoked IS NULL", (client,)).fetchone() is None:
            return
        token = None
        if not client:
            pass
        elif con.execute("SELECT COUNT(*) FROM billing_links WHERE client = ?", (client,)).fetchone()[0] >= BILLING_LINKS_PER_CLIENT_HOUR:
            return
        else:
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO billing_links VALUES (?,?,?)", (_hash_key(token), client, now))
    if token is None:                       # no account yet: sign-up link first, outside the transaction above
        try:
            request_signup(email_addr, lang, plan="pro")
        except ApiError:                    # sign-ups closed or no free slot: same silent response as before
            pass
        return
    subject, text, title, body, button, note = BILLING_MAIL
    link = f"{_billing_page(lang)}#t={token}"       # token in the fragment: it never reaches the site's server
    send_mail(email_addr, subject, text.format(link=link), mail_html(title, body, button, link, note))


def billing_link_client(token):
    """Client named by a billing link that is still valid, else None. The link works several times for an
    hour: the page uses it for checkout, then for the portal."""
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        return None
    con = db()
    row = con.execute("SELECT l.client FROM billing_links l JOIN clients c ON c.name = l.client "
                      "WHERE l.token_sha256 = ? AND l.created > ? AND c.revoked IS NULL",
                      (_hash_key(token), time.time() - BILLING_LINK_TTL_S)).fetchone()
    con.close()
    return row[0] if row else None


def _billing_page(lang):
    return f"{SITE_URL}{'/fr' if lang == 'fr' else ''}/billing"


def create_checkout(client, packs=0, lang="en"):
    test = is_bench_client(client)
    if not billing_enabled(test):
        raise ApiError(503, "test payments are not configured" if test else "payments are not open yet")
    price_pro, price_pack = _prices(test)
    if isinstance(packs, bool) or not isinstance(packs, int) or not 0 <= packs <= MAX_PACKS:
        raise ApiError(400, f"packs must be an integer between 0 and {MAX_PACKS}")
    if packs and not price_pack:
        raise ApiError(503, "VM packs are not on sale yet")
    if is_pro(client):
        return update_packs(client, packs)
    b = billing_row(client) or {}
    items = [{"price": price_pro, "quantity": 1}]
    if packs:
        items.append({"price": price_pack, "quantity": packs})
    params = {"mode": "subscription", "line_items": items, "client_reference_id": client,
              "metadata": {"client": client}, "subscription_data": {"metadata": {"client": client}},
              "allow_promotion_codes": True, "billing_address_collection": "required",
              "tax_id_collection": {"enabled": True},
              "success_url": f"{_billing_page(lang)}?done=1", "cancel_url": _billing_page(lang),
              "locale": "fr" if lang == "fr" else "en",
              "custom_text": {"submit": {"message": CHECKOUT_TERMS["fr" if lang == "fr" else "en"]}}}
    if b.get("customer"):
        params["customer"] = b["customer"]
        params["customer_update"] = {"name": "auto", "address": "auto"}
    else:
        email = client_emails().get(client)
        if email:
            params["customer_email"] = email
    s = stripe_call("POST", "/checkout/sessions", params, test=test)
    return {"url": s["url"]}


def update_packs(client, packs):
    """Client already on Pro: changes the number of packs on its subscription; the difference is billed right away."""
    test = is_bench_client(client)
    price_pack = _prices(test)[1]
    b = billing_row(client)
    sub = stripe_call("GET", f"/subscriptions/{b['subscription']}", test=test)
    item = next((it for it in sub["items"]["data"] if it["price"]["id"] == price_pack), None)
    pr = {"proration_behavior": "always_invoice"}
    if packs == (int(item["quantity"]) if item else 0):
        pass
    elif packs == 0:
        stripe_call("DELETE", f"/subscription_items/{item['id']}", pr, test=test)
    elif item:
        stripe_call("POST", f"/subscription_items/{item['id']}", {"quantity": packs, **pr}, test=test)
    else:
        stripe_call("POST", "/subscription_items", {"subscription": sub["id"], "price": price_pack,
                                                     "quantity": packs, **pr}, test=test)
    done = apply_subscription(stripe_call("GET", f"/subscriptions/{sub['id']}", test=test), test=test) or {}
    return {"updated": True, "packs": done.get("packs", packs), "max_vms": done.get("max_vms")}


def create_portal(client, lang="en"):
    test = is_bench_client(client)
    if not billing_enabled(test):
        raise ApiError(503, "test payments are not configured" if test else "payments are not open yet")
    b = billing_row(client)
    if not b or not b["customer"]:
        raise ApiError(404, "no subscription yet: subscribe to Pro first")
    params = {"customer": b["customer"], "return_url": _billing_page(lang), "locale": "fr" if lang == "fr" else "en"}
    config = STRIPE_TEST_PORTAL_CONFIG if test else STRIPE_PORTAL_CONFIG
    if config:
        params["configuration"] = config
    return {"url": stripe_call("POST", "/billing_portal/sessions", params, test=test)["url"]}


def verify_stripe_signature(payload, header, now=None):
    """Checks the Stripe-Signature header (HMAC-SHA256 of "t.body"); raises ApiError(400) otherwise.
    Returns "live" or "test" depending on the secret that signed: it, not the body, sets the mode."""
    keys = [(m, k) for m, k in (("live", STRIPE_WEBHOOK_SECRET), ("test", STRIPE_TEST_WEBHOOK_SECRET)) if k]
    if not keys:
        raise ApiError(503, "webhook not configured")
    now = time.time() if now is None else now
    parts = [p.split("=", 1) for p in (header or "").split(",") if "=" in p]
    ts = next((v for k, v in parts if k.strip() == "t"), None)
    sigs = [v for k, v in parts if k.strip() == "v1"]
    try:
        ts_i = int(ts)
    except (TypeError, ValueError):
        raise ApiError(400, "bad signature") from None
    if abs(now - ts_i) > WEBHOOK_TOLERANCE_S:
        raise ApiError(400, "bad signature")
    for mode, key in keys:
        expected = hmac.new(key.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(expected, s) for s in sigs):
            return mode
    raise ApiError(400, "bad signature")


def apply_subscription(sub, test=False):
    """Syncs the client with a Stripe subscription object: status, packs, concurrent VM quota.
    test=True: subscription from the Stripe test account, which only applies to a benchmark account."""
    client = (sub.get("metadata") or {}).get("client")
    if not client or (test and not is_bench_client(client)):
        return None
    price_pro, price_pack = _prices(test)
    items = (sub.get("items") or {}).get("data") or []
    has_pro = any((it.get("price") or {}).get("id") == price_pro for it in items)
    packs = sum(int(it.get("quantity") or 0) for it in items
                if price_pack and (it.get("price") or {}).get("id") == price_pack)
    status = sub.get("status") or ""
    if not has_pro and status in PAID_STATUSES:
        status = "no_pro_item"
    con = db()
    try:
        with con:
            cl = con.execute("SELECT max_vms FROM clients WHERE name=?", (client,)).fetchone()
            if not cl:
                return None
            old = con.execute("SELECT subscription, status, prev_max_vms FROM billing WHERE client=?",
                              (client,)).fetchone()
            if old and old[0] and old[0] != sub.get("id") and old[1] in PAID_STATUSES and status not in PAID_STATUSES:
                return None             # end of an old subscription while another one is active: ignore it
            was_paid = bool(old and old[1] in PAID_STATUSES)
            prev = old[2] if old and old[2] is not None else cl[0]
            paid = status in PAID_STATUSES
            if paid:
                max_vms = PRO_MAX_VMS + PACK_VMS * packs
                if not was_paid:
                    prev = cl[0]        # pre-Pro quota, restored on cancellation
            else:
                max_vms = SIGNUP_MAX_VMS if client.startswith(SIGNUP_PREFIX) else prev
            con.execute("INSERT INTO billing (client, customer, subscription, status, packs, prev_max_vms, updated) "
                        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(client) DO UPDATE SET customer=excluded.customer, "
                        "subscription=excluded.subscription, status=excluded.status, packs=excluded.packs, "
                        "prev_max_vms=excluded.prev_max_vms, updated=excluded.updated",
                        (client, sub.get("customer"), sub.get("id"), status, packs, prev, clock()))
            con.execute("UPDATE clients SET max_vms=? WHERE name=?", (max_vms, client))
    finally:
        con.close()
    print(f"facturation : {client} -> {status}, {packs} pack(s), {max_vms} VM")
    return {"client": client, "status": status, "packs": packs, "max_vms": max_vms}


def handle_stripe_event(event, test=False):
    t = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    if t.startswith("customer.subscription."):
        return apply_subscription(obj, test=test)
    if t == "checkout.session.completed" and obj.get("mode") == "subscription" and obj.get("subscription"):
        # The subscription already carries the client in its metadata; re-read it to get its exact state.
        return apply_subscription(stripe_call("GET", f"/subscriptions/{obj['subscription']}", test=test), test=test)
    return None


# ---------- Monitoring (admin clients) ----------
def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _vm_resources(vm):
    """Memory actually used on the host and CPU time consumed by the VM's Firecracker."""
    proc = vm.get("proc")
    pid = getattr(proc, "pid", None)
    if vm["state"] not in ("running", "paused", "booting") or pid is None:
        return {"rss_mib": 0, "cpu_usec": None}      # hibernated: no process left, RAM returned to the host
    rss = None
    for line in _read(f"{PROC_ROOT}/{pid}/status").splitlines():
        if line.startswith("VmRSS:"):
            rss = int(line.split()[1]) // 1024
    cpu = None
    if vm["jailed"]:
        for line in _read(f"{_cgroup_dir(vm)}/cpu.stat").splitlines():
            if line.startswith("usage_usec "):
                cpu = int(line.split()[1])
    else:
        fields = _read(f"{PROC_ROOT}/{pid}/stat").rsplit(")", 1)[-1].split()
        if len(fields) > 12:     # utime and stime, in clock ticks
            cpu = (int(fields[11]) + int(fields[12])) * 1_000_000 // os.sysconf("SC_CLK_TCK")
    return {"rss_mib": rss, "cpu_usec": cpu}


HISTORY_PERIOD_S = 10
HISTORY = collections.deque(maxlen=24 * 3600 // HISTORY_PERIOD_S)     # (time, RAM used MiB, CPU %, VMs), 24 h


def sample_history():
    """Host RAM and CPU every HISTORY_PERIOD_S for the dashboard charts, in memory only (lost on restart)."""
    prev = None
    while True:
        h = host_stats()
        cpu = None
        if prev and h["cpu_total_ticks"] is not None and h["cpu_total_ticks"] > prev[0]:
            cpu = round(100 * (1 - (h["cpu_idle_ticks"] - prev[1]) / (h["cpu_total_ticks"] - prev[0])), 1)
        prev = (h["cpu_total_ticks"], h["cpu_idle_ticks"])
        used = h["mem_total_mib"] - h["mem_available_mib"] if h["mem_total_mib"] is not None else None
        HISTORY.append((round(time.time()), used, cpu, len(VMS)))
        time.sleep(HISTORY_PERIOD_S)


def host_stats():
    mem = {}
    for line in _read(f"{PROC_ROOT}/meminfo").splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable") and v.split():
            mem[k] = int(v.split()[0]) // 1024
    ticks = _read(f"{PROC_ROOT}/stat").split("\n", 1)[0].split()[1:]      # "cpu" line: all cores
    ticks = [int(t) for t in ticks] if ticks else []
    load = _read(f"{PROC_ROOT}/loadavg").split()
    try:
        disk = shutil.disk_usage(WORKDIR)
    except OSError:
        disk = None
    return {"mem_total_mib": mem.get("MemTotal"), "mem_available_mib": mem.get("MemAvailable"),
            "cpus": os.cpu_count(), "load1": float(load[0]) if load else None,
            "cpu_total_ticks": sum(ticks) if ticks else None,
            "cpu_idle_ticks": ticks[3] + ticks[4] if len(ticks) > 4 else None,       # idle + iowait
            "disk_total_gb": round(disk.total / 2**30, 1) if disk else None,
            "disk_used_gb": round(disk.used / 2**30, 1) if disk else None}


def client_emails():
    """Email of each client from self-service sign-up or the waitlist (for the admin dashboard)."""
    con = db()
    rows = con.execute("SELECT client, email FROM waitlist WHERE client IS NOT NULL "
                       "UNION ALL SELECT client, email FROM signups WHERE client IS NOT NULL").fetchall()
    con.close()
    return dict(rows)


def admin_stats():
    """Overview for the dashboard. No VM data: only sizes, states and counters."""
    vms = []
    for vm in list(VMS.values()):
        vms.append({**public(vm), **_vm_resources(vm), "jailed": vm["jailed"], "zdr": vm["zdr"]})
    billed = {u["client"]: u for u in usage()}
    emails = client_emails()
    clients = []
    for c in list_clients():
        u = billed.get(c["name"], {})
        clients.append({"name": c["name"], "email": emails.get(c["name"]), "created": c["created"],
                        "admin": c["admin"], "revoked": bool(c["revoked"]),
                        "max_vms": None if c["admin"] else c["max_vms"], "vms": client_vm_count(c["name"]),
                        "sessions": u.get("vms", 0), "vm_hours": u.get("vm_hours", 0), "gb_hours": u.get("gb_hours", 0)})
    analytics = admin_analytics()
    per = analytics.pop("per_client")
    for c in clients:
        c.update(per.get(c["name"], {}))
    return {"time": time.time(), "uptime_s": int(time.time() - STARTED), "host": host_stats(),
            "limits": {"max_vms": MAX_VMS, "idle_s": IDLE_PAUSE_S, "lifetime_s": MAX_LIFETIME_S,
                       "free_hours_month": SIGNUP_HOURS_MONTH},
            "jailer": JAILER, "zdr": ZDR, "vms": sorted(vms, key=lambda v: v["created"]), "clients": clients,
            "analytics": analytics, "history": list(HISTORY)}


ANALYTICS_DAYS = 30


def _kind(name, admin):
    """Account category for the dashboard: admin, bench, free (self-service), custom (key made by hand)."""
    if admin:
        return "admin"
    if is_bench_client(name):
        return "bench"
    return "signup" if name.startswith(SIGNUP_PREFIX) else "custom"


def admin_analytics(now=None):
    """Aggregates for the dashboard: sign-up funnel, VM sessions and hours per day and per client.
    Counters only; nothing from inside the VMs. A session is counted on the day it started, and the
    hours of live VMs are added to today's figures."""
    now = clock() if now is None else now
    day0 = now - now % 86400 - (ANALYTICS_DAYS - 1) * 86400          # UTC midnight, ANALYTICS_DAYS ago
    month0 = month_start(now)
    con = db()
    kinds = {n: _kind(n, bool(a)) for n, a in con.execute("SELECT name, admin FROM clients")}
    sessions = con.execute("SELECT client, started, ended, running_s, mem_mib, COALESCE(image, 'base') "
                           "FROM usage").fetchall()
    signups = con.execute("SELECT created, COALESCE(confirmed, used), client FROM signups").fetchall()
    created = dict(con.execute("SELECT name, created FROM clients"))
    pro = {c for c, st in con.execute("SELECT client, status FROM billing") if st in PAID_STATUSES}
    inference = dict(con.execute("SELECT client, SUM(cost_usd) FROM inference_usage WHERE month = ? GROUP BY client",
                                 (month0,)))
    waitlist = con.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0]
    con.close()
    for v in list(VMS.values()):                                      # live VMs count as unfinished sessions
        run = v["running_s"] + (now - v["resumed_at"] if v["state"] == "running" else 0)
        sessions.append((v["client"], v["created"], None, run, v["mem_mib"], v.get("image", "base")))

    days = [{"day": day0 + i * 86400, "sessions": 0, "vm_hours": 0.0, "new_clients": 0, "active_clients": set()}
            for i in range(ANALYTICS_DAYS)]
    per = {}
    images = {}
    totals = {"sessions": 0, "vm_hours": 0.0, "gb_hours": 0.0, "month_hours": 0.0, "day_hours": 0.0}
    for client, started, ended, run, mem, image in sessions:
        if kinds.get(client) == "admin":
            continue
        h = (run or 0) / 3600
        p = per.setdefault(client, {"sessions": 0, "hours_total": 0.0, "hours_month": 0.0, "first_vm": None,
                                    "last_vm": None, "desktop_sessions": 0})
        p["sessions"] += 1
        p["hours_total"] += h
        last = ended or now
        p["hours_month"] += h if last >= month0 else 0
        p["first_vm"] = started if p["first_vm"] is None else min(p["first_vm"], started)
        p["last_vm"] = last if p["last_vm"] is None else max(p["last_vm"], last)
        p["desktop_sessions"] += image == "desktop"
        images[image] = images.get(image, 0) + 1
        totals["sessions"] += 1
        totals["vm_hours"] += h
        totals["gb_hours"] += h * (mem or 0) / 1024
        totals["month_hours"] += h if last >= month0 else 0
        totals["day_hours"] += h if last >= now - 86400 else 0
        i = int((started - day0) // 86400)
        if 0 <= i < ANALYTICS_DAYS:
            days[i]["sessions"] += 1
            days[i]["vm_hours"] += h
            days[i]["active_clients"].add(client)
    for name, t in created.items():
        i = int(((t or 0) - day0) // 86400)
        if kinds.get(name) in ("signup", "custom") and 0 <= i < ANALYTICS_DAYS:
            days[i]["new_clients"] += 1
    for d in days:
        d["active_clients"] = len(d["active_clients"])
        d["vm_hours"] = round(d["vm_hours"], 2)

    real = [n for n, k in kinds.items() if k in ("signup", "custom")]
    with_vm = [n for n in real if n in per]
    active = lambda span: sum(1 for n in real if n in per and (per[n]["last_vm"] or 0) >= now - span)
    for p in per.values():
        p["hours_total"] = round(p["hours_total"], 2)
        p["hours_month"] = round(p["hours_month"], 2)
        p["avg_session_min"] = round(60 * p["hours_total"] / p["sessions"], 1) if p["sessions"] else 0
    for n in kinds:
        per.setdefault(n, {"sessions": 0, "hours_total": 0, "hours_month": 0, "first_vm": None, "last_vm": None,
                           "desktop_sessions": 0, "avg_session_min": 0})
        per[n]["kind"] = kinds[n]
        per[n]["plan"] = "pro" if n in pro else ("free" if kinds[n] == "signup" else kinds[n])
        per[n]["inference_usd_month"] = round(inference.get(n) or 0, 4)
    return {
        "funnel": {"waitlist": waitlist, "signups": len(signups),
                   "confirmed": sum(1 for _, c, _ in signups if c), "accounts": len(real),
                   "with_vm": len(with_vm), "active_7d": active(7 * 86400), "active_24h": active(86400),
                   "pro": sum(1 for n in real if n in pro),
                   "bench": sum(1 for k in kinds.values() if k == "bench")},
        "totals": {k: round(v, 2) for k, v in totals.items()},
        "images": images, "days": days, "per_client": per,
        "inference_usd_month": round(sum(v or 0 for v in inference.values()), 4),
    }


# ---------- Inference (gateway to models served in Europe) ----------
# OpenAI-compatible endpoint (/v1/models, /v1/chat/completions) that relays to a European provider
# (OVHcloud AI Endpoints by default, served from France). Same rule as for VMs: neither prompts nor
# responses are logged or stored; we keep only token counters per client, month and model.
INFERENCE_URL = os.environ.get("INFERENCE_URL", "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1").rstrip("/")
INFERENCE_KEY = os.environ.get("INFERENCE_KEY", "")
INFERENCE_PROVIDER = os.environ.get("INFERENCE_PROVIDER", "OVHcloud AI Endpoints (France)")
# Without a key, the provider serves anonymously at a very low rate, shared by all our clients: for trials only.
INFERENCE_ALLOW_ANON = os.environ.get("INFERENCE_ALLOW_ANON", "0").lower() in ("1", "true", "yes", "on")
INFERENCE_MODELS = [m.strip() for m in os.environ.get("INFERENCE_MODELS", ",".join((
    "Qwen3.5-397B-A17B", "Qwen3.8-27B", "qwen3.6-35b-a3b", "DeepSeek-V4.1-Flash-1017", "gpt-oss-120b",
    "gpt-oss-20b", "Mistral-Small-3.2-24B-Instruct-2506", "Meta-Llama-3_3-70B-Instruct", "gemma-4-26b-a4b",
    "nemotron3-nano-30b", "laguna-xs-2.1", "Qwen3.5-9B"))).split(",") if m.strip()]
# Monthly budget, at the provider's price (USD), included during the beta. Beyond it: 402 until the 1st of the month.
INFERENCE_BUDGET_FREE_USD = float(os.environ.get("INFERENCE_BUDGET_FREE_USD", 1))
INFERENCE_BUDGET_PRO_USD = float(os.environ.get("INFERENCE_BUDGET_PRO_USD", 10))
INFERENCE_TIMEOUT_S = 300
INFERENCE_MAX_BODY_BYTES = 8 << 20        # agents send long contexts
CATALOG_TTL_S = 3600
_CATALOG = {"at": 0.0, "models": {}}
_CATALOG_LOCK = threading.Lock()


def inference_enabled():
    return bool(INFERENCE_URL and (INFERENCE_KEY or INFERENCE_ALLOW_ANON))


def _upstream_headers():
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if INFERENCE_KEY:
        h["Authorization"] = f"Bearer {INFERENCE_KEY}"
    return h


def fetch_catalog():
    """Provider's list ({id: info}); raises OSError or ValueError if it is unavailable."""
    req = urllib.request.Request(INFERENCE_URL + "/models", headers=_upstream_headers())
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read()).get("data", [])
    out = {}
    for m in data:
        p = m.get("pricing") or {}
        out[m["id"]] = {"owned_by": m.get("owned_by", ""), "context_length": m.get("context_length") or None,
                        "prompt_usd": float(p.get("prompt") or 0), "completion_usd": float(p.get("completion") or 0),
                        "currency": p.get("currency_unit", "USD")}
    return out


def inference_catalog():
    """Models offered (allowlist ∩ provider catalogue), with their prices; cached for an hour."""
    with _CATALOG_LOCK:
        if clock() - _CATALOG["at"] > CATALOG_TTL_S or not _CATALOG["models"]:
            try:
                live = fetch_catalog()
                _CATALOG["models"] = {m: live[m] for m in INFERENCE_MODELS if m in live}
                _CATALOG["at"] = clock()
            except (OSError, ValueError, KeyError) as e:
                print(f"inference: catalogue unavailable ({type(e).__name__})")
                if not _CATALOG["models"]:
                    raise ApiError(502, "model catalogue unavailable, try again later") from None
        return dict(_CATALOG["models"])


def inference_budget(client):
    if client["admin"]:
        return None
    return INFERENCE_BUDGET_FREE_USD if on_free_plan(client["name"]) else INFERENCE_BUDGET_PRO_USD


def inference_spent(client_name, now=None):
    now = clock() if now is None else now
    con = db()
    v = con.execute("SELECT SUM(cost_usd) FROM inference_usage WHERE client = ? AND month = ?",
                    (client_name, month_start(now))).fetchone()[0]
    con.close()
    return v or 0.0


def record_inference(client_name, model, usage_obj, prices):
    """Adds a response's tokens to the month's counters. Only numbers are written."""
    if not isinstance(usage_obj, dict):
        return
    pt, ct = int(usage_obj.get("prompt_tokens") or 0), int(usage_obj.get("completion_tokens") or 0)
    cost = pt * prices["prompt_usd"] + ct * prices["completion_usd"]
    con = db()
    con.execute("INSERT INTO inference_usage (client, month, model, requests, prompt_tokens, completion_tokens, cost_usd)"
                " VALUES (?, ?, ?, 1, ?, ?, ?) ON CONFLICT (client, month, model) DO UPDATE SET"
                " requests = requests + 1, prompt_tokens = prompt_tokens + excluded.prompt_tokens,"
                " completion_tokens = completion_tokens + excluded.completion_tokens,"
                " cost_usd = cost_usd + excluded.cost_usd",
                (client_name, month_start(clock()), model, pt, ct, cost))
    con.commit()
    con.close()


def inference_usage(client_name=None):
    con = db()
    rows = con.execute("SELECT client, model, SUM(requests), SUM(prompt_tokens), SUM(completion_tokens), SUM(cost_usd)"
                       " FROM inference_usage WHERE month = ? AND (? IS NULL OR client = ?) GROUP BY client, model",
                       (month_start(clock()), client_name, client_name)).fetchall()
    con.close()
    return [{"client": c, "model": m, "requests": r, "prompt_tokens": p, "completion_tokens": o,
             "cost_usd": round(u or 0, 4)} for c, m, r, p, o, u in rows]


def public_models():
    cat = inference_catalog()
    return {"object": "list", "provider": INFERENCE_PROVIDER, "data": [
        {"id": m, "object": "model", "owned_by": i["owned_by"], "context_length": i["context_length"],
         "pricing": {"currency": i["currency"], "prompt_per_million": round(i["prompt_usd"] * 1e6, 4),
                     "completion_per_million": round(i["completion_usd"] * 1e6, 4)}}
        for m, i in cat.items()]}


def prepare_completion(client, body):
    """Checks the request and the budget; returns (body to forward, model price)."""
    if not inference_enabled():
        raise ApiError(503, "inference is not open yet")
    model = body.get("model")
    cat = inference_catalog()
    if model not in cat:
        raise ApiError(404, "unknown model, see GET /v1/models for the list")
    if not isinstance(body.get("messages"), list) or not body["messages"]:
        raise ApiError(400, "messages (non-empty list) is required")
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        raise ApiError(400, "stream must be true or false")
    budget = inference_budget(client)
    if budget is not None and inference_spent(client["name"]) >= budget:
        raise ApiError(402, f"inference budget used up for this month ({budget:g} USD at provider prices). "
                            f"It resets on the 1st (UTC)" + (f", or upgrade to Pro at {SITE_URL}/billing"
                                                             if on_free_plan(client["name"]) else ""))
    if stream:
        body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
    return body, cat[model]


# ---------- DPA (GDPR data processing agreement) ----------
# The text on the site is authoritative (/dpa, /dpa.md). The API keeps the current version and who accepted it,
# when, and on behalf of which company: nothing else.
# Until the text is published on the site, the DPA routes respond as if they did not exist.
DPA_PUBLISHED = os.environ.get("DPA_PUBLISHED", "").lower() in ("1", "true", "yes", "on")
DPA_VERSION = os.environ.get("DPA_VERSION", "2026-12-11")
DPA_URL = os.environ.get("DPA_URL", "https://usehangar.ai/dpa")
DPA_FIELD_MAX = 200


def _dpa_field(b, key, required=True):
    v = b.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.strip() or len(v) > DPA_FIELD_MAX or any(ord(ch) < 32 for ch in v):
        raise ApiError(400, f"{key} must be a non-empty string of {DPA_FIELD_MAX} characters at most")
    return v.strip()


def dpa_info():
    return {"version": DPA_VERSION, "url": DPA_URL, "text_url": DPA_URL + ".md",
            "accept": "POST /dpa/accept with version, company, name and optionally title"}


def dpa_accepted(client):
    with db() as con:
        r = con.execute("SELECT version, accepted, company, signer, title FROM dpa WHERE client=? AND version=?",
                        (client, DPA_VERSION)).fetchone()
    if not r:
        return None
    return {"version": r[0], "accepted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[1])),
            "company": r[2], "name": r[3], "title": r[4]}


def accept_dpa(client, b):
    if b.get("version") != DPA_VERSION:
        raise ApiError(409, f"the current DPA is version {DPA_VERSION}: read it at {DPA_URL}, then accept that version")
    company, signer, title = _dpa_field(b, "company"), _dpa_field(b, "name"), _dpa_field(b, "title", required=False)
    with db() as con:
        # An acceptance is a dated act: repeating it does not overwrite it.
        con.execute("INSERT OR IGNORE INTO dpa (client, version, accepted, company, signer, title) VALUES (?,?,?,?,?,?)",
                    (client, DPA_VERSION, time.time(), company, signer, title))
    return dpa_accepted(client)


def list_dpa():
    with db() as con:
        rows = con.execute("SELECT client, version, accepted, company, signer, title FROM dpa ORDER BY accepted").fetchall()
    return [{"client": r[0], "version": r[1], "accepted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[2])),
             "company": r[3], "name": r[4], "title": r[5]} for r in rows]


# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    timeout = HTTP_TIMEOUT_S

    def _send(self, code, obj, headers=()):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        self.client = authenticate(self.headers.get("Authorization"))
        if self.client is None:
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def _owned_vm(self, vm_id):
        vm = get_vm(vm_id)
        if not self.client["admin"] and vm["client"] != self.client["name"]:
            raise ApiError(404, "unknown vm")     # does not reveal that other clients' VMs exist
        return vm

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "invalid Content-Length") from None
        if n < 0:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BODY_BYTES:
            self.close_connection = True      # the body is not read: the connection cannot be reused
            raise ApiError(413, f"body too large ({MAX_BODY_BYTES} bytes at most)")
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ApiError(400, "invalid JSON body") from None
        if not isinstance(b, dict):
            raise ApiError(400, "the body must be a JSON object")
        return b

    def _dashboard(self):
        # Static page with no data at all: it asks for the admin key, then queries /admin/stats.
        try:
            with open(DASHBOARD, "rb") as f:
                body = f.read()
        except OSError:
            return self._send(404, {"error": "unknown route"})
        self.send_response(200)
        for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                     ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
                     ("X-Content-Type-Options", "nosniff"),
                     ("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                                                 "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _preview_auth(self):
        # Called by Caddy (forward_auth) with the original host; never exposed by the API site (blocked in Caddy).
        # 2xx: Caddy relays to X-Hangar-Upstream. Otherwise this response is shown as is to the visitor.
        try:
            vm, port = preview_target(self.headers.get("X-Forwarded-Host"))
        except ApiError as e:
            body = preview_page(e.status)
            self.send_response(e.status)
            for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                         ("Cache-Control", "no-store")):
                self.send_header(k, v)
            self.end_headers()
            return self.wfile.write(body)
        except Exception as e:  # noqa: BLE001
            print("preview:", type(e).__name__, e)
            return self._send(502, {"error": "the VM could not be woken up"})
        self.send_response(200)
        self.send_header("X-Hangar-Upstream", f"{vm['ip']}:{port}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _waitlist(self, method):
        """Public sign-up from the site: no key, but origin, rate and size are bounded."""
        origin = self.headers.get("Origin", "")
        cors = [("Vary", "Origin")]
        if origin in WAITLIST_ORIGINS:
            cors += [("Access-Control-Allow-Origin", origin), ("Access-Control-Allow-Methods", "POST, OPTIONS"),
                     ("Access-Control-Allow-Headers", "Content-Type"), ("Access-Control-Max-Age", "86400")]
        if method == "OPTIONS":
            return self._send(200, {}, cors)
        if method != "POST":
            return self._send(404, {"error": "unknown route"}, cors)
        try:
            b = self._body()
            # Behind Caddy, the last address in X-Forwarded-For is the one Caddy saw.
            ip = (self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or self.client_address[0])
            if not waitlist_allowed(ip):
                raise ApiError(429, "too many requests, try again later")
            if not b.get("website"):          # invisible honeypot field: only bots fill it in
                add_waitlist(b.get("email"), b.get("source", ""), b.get("company"), b.get("plan"),
                             b.get("usecase"), b.get("lang"))
            return self._send(200, {"ok": True}, cors)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"error 500 POST /waitlist: {type(e).__name__}")     # without the message: it could quote the email
            return self._send(500, {"error": "internal error"}, cors)

    def _signup(self, method, path):
        """Public sign-up: same origin and rate bounds as the waitlist."""
        origin = self.headers.get("Origin", "")
        cors = [("Vary", "Origin"), ("Cache-Control", "no-store")]
        if origin in WAITLIST_ORIGINS:
            cors += [("Access-Control-Allow-Origin", origin), ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                     ("Access-Control-Allow-Headers", "Content-Type"), ("Access-Control-Max-Age", "86400")]
        if method == "OPTIONS":
            return self._send(200, {}, cors)
        if method == "GET" and path == "/signup":
            return self._send(200, {"open": signup_open()}, cors)
        if method != "POST":
            return self._send(404, {"error": "unknown route"}, cors)
        try:
            b = self._body()
            ip = (self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or self.client_address[0])
            if path == "/signup/confirm":
                # Separate counter: clicking one's link must not hit the link request limit.
                if (not bench_signup("token_sha256", b.get("token"))
                        and not waitlist_allowed(ip, "confirm:", SIGNUP_CONFIRMS_PER_IP_HOUR)):
                    raise ApiError(429, "too many requests, try again later")
                return self._send(200, confirm_signup(b.get("token")), cors)
            if path == "/signup/poll":
                if (not bench_signup("poll_sha256", b.get("poll_token"))
                        and not waitlist_allowed(ip, "poll:", SIGNUP_POLLS_PER_IP_HOUR)):
                    raise ApiError(429, "too many requests, slow down")
                out = poll_signup(b.get("poll_token"))
                return self._send(200 if out["status"] == "ready" else 202, out, cors)
            bench = isinstance(b.get("email"), str) and is_bench_email(b["email"].strip().lower())
            if not bench and not waitlist_allowed(ip):
                raise ApiError(429, "too many requests, try again later")
            agent = b.get("agent") is True
            if not b.get("website"):          # invisible honeypot field: only bots fill it in
                poll = request_signup(b.get("email"), b.get("lang"), agent, b.get("plan"))
            else:
                poll = _new_poll_token(time.time()) if agent else None
            if not agent:
                return self._send(200, {"ok": True}, cors)
            return self._send(200, {"ok": True, "poll_token": poll, "poll_url": "/signup/poll", "poll_interval_s": 3,
                                    "expires_in_s": 2 * SIGNUP_TOKEN_TTL_S,
                                    "next": "Ask the human to open the link we just emailed them, then POST "
                                            "{\"poll_token\": ...} to /signup/poll until status is \"ready\"."}, cors)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"error 500 POST {path}: {type(e).__name__}")       # without the message: it could quote the email
            return self._send(500, {"error": "internal error"}, cors)

    def _stripe_webhook(self):
        """Stripe events: no API key, but an HMAC signature checked on the raw body."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= MAX_BODY_BYTES:
                raise ApiError(413, "body too large")
            payload = self.rfile.read(n)
            mode = verify_stripe_signature(payload, self.headers.get("Stripe-Signature"))
            event = json.loads(payload)
            handle_stripe_event(event, test=mode == "test")
            return self._send(200, {"received": True})
        except ApiError as e:
            return self._send(e.status, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            print(f"error 500 POST /stripe/webhook: {type(e).__name__}")
            return self._send(500, {"error": "internal error"})       # Stripe will retry

    def _billing(self, method, path):
        """Checkout and portal: with the client's API key (agent, curl), or from the site's /billing page with
        the token of the link received by email."""
        origin = self.headers.get("Origin", "")
        cors = [("Vary", "Origin"), ("Cache-Control", "no-store")]
        if origin in WAITLIST_ORIGINS:
            cors += [("Access-Control-Allow-Origin", origin), ("Access-Control-Allow-Methods", "POST, OPTIONS"),
                     ("Access-Control-Allow-Headers", "Authorization, Content-Type"), ("Access-Control-Max-Age", "86400")]
        if method == "OPTIONS":
            return self._send(200, {}, cors)
        if method != "POST":
            return self._send(404, {"error": "unknown route"}, cors)
        try:
            b = self._body()
            lang = "fr" if b.get("lang") == "fr" else "en"
            if path == "/billing/link":
                ip = (self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or self.client_address[0])
                if not waitlist_allowed(ip):
                    raise ApiError(429, "too many requests, try again later")
                request_billing_link(b.get("email"), lang)
                return self._send(200, {"ok": True}, cors)
            c = authenticate(self.headers.get("Authorization"))
            if c is None:                      # no key: the token of the emailed link names the account
                name = billing_link_client(b.get("token"))
                if name is None:
                    return self._send(401, {"error": "unauthorized"}, cors)
            elif c["admin"]:
                raise ApiError(403, "admin keys are not billed")
            else:
                name = c["name"]
            if path == "/billing/checkout":
                return self._send(200, create_checkout(name, b.get("packs", 0), lang), cors)
            return self._send(200, create_portal(name, lang), cors)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"error 500 POST {path}: {type(e).__name__}")
            return self._send(500, {"error": "internal error"}, cors)

    def _inference(self, method, path):
        """OpenAI gateway: /v1/models is public, /v1/chat/completions requires a Hangar key.
        No content is logged: only errors without details and token counters."""
        cors = [("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Headers", "Authorization, Content-Type"),
                ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"), ("Cache-Control", "no-store")]
        if method == "OPTIONS":
            return self._send(200, {}, cors)
        try:
            if path == "/v1/models" and method == "GET":
                if not inference_enabled():
                    raise ApiError(503, "inference is not open yet")
                return self._send(200, public_models(), cors)
            if path != "/v1/chat/completions" or method != "POST":
                return self._send(404, {"error": "unknown route"}, cors)
            c = authenticate(self.headers.get("Authorization"))
            if c is None:
                return self._send(401, {"error": "unauthorized"}, cors)
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "invalid Content-Length") from None
            if not 0 < n <= INFERENCE_MAX_BODY_BYTES:
                self.close_connection = True
                raise ApiError(413 if n > 0 else 400, f"body must be 1 to {INFERENCE_MAX_BODY_BYTES} bytes")
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                raise ApiError(400, "invalid JSON body") from None
            if not isinstance(body, dict):
                raise ApiError(400, "the body must be a JSON object")
            body, prices = prepare_completion(c, body)
            req = urllib.request.Request(INFERENCE_URL + "/chat/completions", data=json.dumps(body).encode(),
                                         method="POST", headers=_upstream_headers())
            try:
                up = urllib.request.urlopen(req, timeout=INFERENCE_TIMEOUT_S)
            except urllib.error.HTTPError as e:
                status = e.code if e.code in (400, 413, 422, 429) else 502
                print(f"inference: the provider returned {e.code}")
                detail = "rate limited by the model provider, retry shortly" if status == 429 else \
                    "the model provider rejected the request" if status != 502 else "model provider error"
                try:
                    up_err = json.loads(e.read(65536)).get("error")
                    if status != 502 and isinstance(up_err, dict) and isinstance(up_err.get("message"), str):
                        detail = up_err["message"][:500]
                except (ValueError, AttributeError, OSError):
                    pass
                raise ApiError(status, detail) from None
            except (urllib.error.URLError, TimeoutError, OSError):
                print("inference: provider unreachable")
                raise ApiError(502, "model provider unreachable, try again later") from None
            with up:
                if not body.get("stream"):
                    raw = up.read()
                    try:
                        record_inference(c["name"], body["model"], json.loads(raw).get("usage"), prices)
                    except (ValueError, AttributeError):
                        pass
                    self.send_response(200)
                    for k, v in [("Content-Type", "application/json"), ("Content-Length", str(len(raw)))] + cors:
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                # SSE stream relayed line by line; the last chunk carries the usage (stream_options.include_usage).
                self.close_connection = True
                self.send_response(200)
                for k, v in [("Content-Type", "text/event-stream"), ("X-Accel-Buffering", "no"),
                             ("Connection", "close")] + cors:
                    self.send_header(k, v)
                self.end_headers()
                used = None
                try:
                    for line in up:
                        if line.startswith(b"data: {") and b'"usage"' in line:
                            try:
                                u = json.loads(line[6:]).get("usage")
                                used = u or used
                            except ValueError:
                                pass
                        self.wfile.write(line)
                        if line in (b"\n", b"\r\n"):
                            self.wfile.flush()
                    self.wfile.flush()
                except (OSError, TimeoutError):
                    pass                        # client gone or provider cut off: count what was served
                finally:
                    record_inference(c["name"], body["model"], used, prices)
                return
        except ApiError as e:
            return self._send(e.status, {"error": {"message": str(e), "code": e.status}}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"error 500 {method} {path}: {type(e).__name__}")     # no message: it could quote the prompt
            return self._send(500, {"error": {"message": "internal error", "code": 500}}, cors)

    def _route(self, method):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == "/waitlist":
            return self._waitlist(method)
        if path in ("/signup", "/signup/confirm", "/signup/poll"):
            return self._signup(method, path)
        if path == "/stripe/webhook" and method == "POST":
            return self._stripe_webhook()
        if path in ("/billing/checkout", "/billing/portal", "/billing/link"):
            return self._billing(method, path)
        if path.startswith("/v1/"):
            return self._inference(method, path)
        if path == "/health" and method in ("GET", "OPTIONS"):     # public: read by the site's status page
            h = health()
            who = authenticate(self.headers.get("Authorization"))
            if not (who and who["admin"]):
                h = {"status": h["status"]}         # public: a single word. Check details require an admin key.
            return self._send(200 if method == "OPTIONS" or h["status"] == "ok" else 503, {} if method == "OPTIONS" else h,
                              [("Access-Control-Allow-Origin", "*"), ("Cache-Control", "no-store")])
        if DPA_PUBLISHED and path == "/dpa" and method in ("GET", "OPTIONS"):        # public: current version and where to read it
            who = authenticate(self.headers.get("Authorization"))
            info = dpa_info() if who is None else {**dpa_info(), "accepted": dpa_accepted(who["name"])}
            return self._send(200, {} if method == "OPTIONS" else info,
                              [("Access-Control-Allow-Origin", "*"), ("Cache-Control", "no-store")])
        if method == "GET" and path == "/dash":
            return self._dashboard()
        if path == "/_preview/auth":
            return self._preview_auth()
        if not self._auth():
            return
        parts = [p for p in self.path.split("?", 1)[0].split("/") if p]
        try:
            c = self.client
            if method == "GET" and parts == ["me"]:
                bill = billing_row(c["name"]) or {}
                return self._send(200, {"client": c["name"], "admin": c["admin"], "plan": plan_of(c["name"]),
                                        "packs": bill.get("packs", 0) if is_pro(c["name"]) else 0,
                                        "max_vms": None if c["admin"] else c["max_vms"],
                                        "max_lifetime_s": max_lifetime(c["name"]),
                                        "vms": client_vm_count(c["name"]),
                                        "inference": {"spent_usd": round(inference_spent(c["name"]), 4),
                                                      "budget_usd": inference_budget(c)},
                                        **({"dpa": dpa_accepted(c["name"])} if DPA_PUBLISHED else {}),
                                        **({} if free_hours_left(c["name"]) is None else
                                           {"hours_month": SIGNUP_HOURS_MONTH,
                                            "hours_left": round(free_hours_left(c["name"]), 2)})})
            if DPA_PUBLISHED and method == "POST" and parts == ["dpa", "accept"]:
                return self._send(200, {"accepted": accept_dpa(c["name"], self._body())})
            if DPA_PUBLISHED and method == "GET" and parts == ["admin", "dpa"]:
                if not c["admin"]:
                    raise ApiError(403, "admin clients only")
                return self._send(200, list_dpa())
            if method == "POST" and parts == ["vms"]:
                b = self._body()   # the client is the key's owner: a "client" field in the body is ignored
                internet = b.get("internet", False)
                if not isinstance(internet, bool):     # "false" (a string) would open the internet by mistake
                    raise ApiError(400, "internet must be true or false")
                if internet and not SIGNUP_INTERNET and on_free_plan(c["name"]):
                    raise ApiError(403, "internet access is not included in the free plan")
                check_free_hours(c["name"])
                if on_free_plan(c["name"]):
                    mem, cpus = b.get("mem_mib", 1024), b.get("vcpus", DEFAULT_VCPUS)
                    if (isinstance(mem, int) and mem > SIGNUP_MAX_MEM_MIB) or (
                            isinstance(cpus, (int, float)) and not isinstance(cpus, bool) and cpus > SIGNUP_MAX_VCPUS):
                        raise ApiError(403, f"the free plan is limited to {SIGNUP_MAX_MEM_MIB} MiB and "
                                            f"{SIGNUP_MAX_VCPUS:g} vCPU per VM")
                lifetime = None if b.get("timeout") is None else _lifetime_arg(b["timeout"], c["name"])
                keep_awake = _keep_awake_arg(b.get("keep_awake", False), c["name"])
                image = _image_arg(b.get("image", "base"), c["name"])
                desktop = image == "desktop"
                mem = b.get("mem_mib", DESKTOP_MIN_MEM_MIB if desktop else 1024)
                if desktop and isinstance(mem, int) and not isinstance(mem, bool) and mem < DESKTOP_MIN_MEM_MIB:
                    raise ApiError(400, f"the desktop image needs mem_mib >= {DESKTOP_MIN_MEM_MIB}")
                try:
                    vm = create_vm(mem, b.get("vcpus", 2 if desktop else DEFAULT_VCPUS), internet, c["name"],
                                   None if c["admin"] else c["max_vms"], lifetime, keep_awake, image)
                except ApiError:
                    raise                           # request refused (quota, size): the API is fine
                except Exception:
                    HEALTH["boot_ok"] = False       # the VM did not boot: visible on /health
                    raise
                HEALTH["boot_ok"] = True
                return self._send(201, vm)
            if method == "GET" and parts == ["vms"]:
                return self._send(200, [public(v) for v in list(VMS.values())
                                        if c["admin"] or v["client"] == c["name"]])
            if method == "GET" and parts == ["admin", "stats"]:
                if not c["admin"]:
                    raise ApiError(403, "admin clients only")
                return self._send(200, admin_stats())
            if method == "GET" and parts == ["admin", "waitlist"]:
                if not c["admin"]:
                    raise ApiError(403, "admin clients only")
                return self._send(200, list_waitlist())
            if method == "GET" and parts == ["usage"]:
                return self._send(200, usage(None if c["admin"] else c["name"]))
            if len(parts) >= 2 and parts[0] == "vms":
                vm_id = parts[1]
                vm = self._owned_vm(vm_id)
                if method == "GET" and len(parts) == 2:
                    return self._send(200, public(vm))
                if method == "DELETE" and len(parts) == 2:
                    if not destroy_vm(vm_id):
                        raise ApiError(404, "unknown vm")
                    return self._send(200, {"deleted": vm_id})
                if method == "POST" and parts[2:] == ["exec"]:
                    check_free_hours(vm["client"])
                    b = self._body()
                    cmd, timeout = b.get("cmd"), b.get("timeout", 60)
                    if not isinstance(cmd, str) or not cmd:
                        raise ApiError(400, "cmd (non-empty string) is required")
                    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= MAX_LIFETIME_S:
                        raise ApiError(400, f"timeout must be an integer between 1 and {MAX_LIFETIME_S}")
                    return self._send(200, exec_vm(vm_id, cmd, timeout))
                if method == "POST" and parts[2:] == ["internet"]:
                    enabled = self._body().get("enabled")
                    if not isinstance(enabled, bool):
                        raise ApiError(400, "enabled must be true or false")
                    if enabled and not SIGNUP_INTERNET and on_free_plan(c["name"]):
                        raise ApiError(403, "internet access is not included in the free plan")
                    return self._send(200, set_internet(vm_id, enabled))
                if parts[2:3] == ["ports"]:
                    if method == "POST" and len(parts) == 3:
                        return self._send(200, open_port(vm_id, self._body().get("port"), vm["client"]))
                    if method == "GET" and len(parts) == 3:
                        return self._send(200, list_ports(vm))
                    if method == "DELETE" and len(parts) == 4 and parts[3].isdigit():
                        return self._send(200, close_port(vm_id, int(parts[3])))
                if method == "POST" and parts[2:] == ["desktop"]:
                    check_free_hours(vm["client"])
                    return self._send(200, start_desktop(vm_id, vm["client"]))
                if method == "GET" and parts[2:] == ["screenshot"]:
                    return self._send(200, desktop_screenshot(vm_id))
                if method == "POST" and parts[2:] == ["keep_awake"]:
                    return self._send(200, set_keep_awake(vm_id, self._body().get("enabled"), vm["client"]))
                if method == "POST" and parts[2:] == ["timeout"]:
                    return self._send(200, set_vm_timeout(vm_id, self._body().get("timeout"), vm["client"]))
                if method == "POST" and parts[2:] == ["pause"]:
                    return self._send(200, pause_vm(vm_id))
                if method == "POST" and parts[2:] == ["hibernate"]:
                    return self._send(200, hibernate_vm(vm_id))
                if method == "POST" and parts[2:] == ["resume"]:
                    check_free_hours(vm["client"])
                    return self._send(200, resume_vm(vm_id))
            self._send(404, {"error": "unknown route"})
        except ApiError as e:
            self._send(e.status, {"error": str(e)})
        except subprocess.TimeoutExpired:
            self._send(504, {"error": "timeout"})
        except Exception as e:  # noqa: BLE001
            # Logged for diagnostics: these messages come from the host (Firecracker, ip, cryptsetup),
            # never from the client's commands or outputs.
            print(f"error 500 {method} {self.path.split('?', 1)[0]}: {type(e).__name__}: {e}")
            self._send(500, {"error": str(e)})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_DELETE(self):
        self._route("DELETE")

    def do_OPTIONS(self):
        self._route("OPTIONS")


def billing_setup(test=False):
    """Sets up Stripe once the secret key is in /etc/hangar/api.env: finds the prices of both products,
    creates the webhook and the portal configuration, and writes the ids to the environment file.
    test=True: same thing on the test mode account (STRIPE_TEST_…), for benchmark accounts; if they are missing,
    the products are recreated there at the same prices as the live ones. Prints no secret."""
    global STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PORTAL_CONFIG, STRIPE_TEST_SECRET_KEY
    env = "/etc/hangar/api.env"
    conf = {}
    if os.path.exists(env):           # read here: the file cannot be sourced (MAIL_FROM contains spaces)
        with open(env) as f:
            conf = dict(l.split("=", 1) for l in f.read().splitlines() if "=" in l and not l.startswith("#"))
    pre = "STRIPE_TEST_" if test else "STRIPE_"
    STRIPE_SECRET_KEY = STRIPE_SECRET_KEY or conf.get("STRIPE_SECRET_KEY", "").strip()
    STRIPE_TEST_SECRET_KEY = STRIPE_TEST_SECRET_KEY or conf.get("STRIPE_TEST_SECRET_KEY", "").strip()
    key = STRIPE_TEST_SECRET_KEY if test else STRIPE_SECRET_KEY
    hook_secret = os.environ.get(pre + "WEBHOOK_SECRET", "") or conf.get(pre + "WEBHOOK_SECRET", "").strip()
    portal = os.environ.get(pre + "PORTAL_CONFIG", "") or conf.get(pre + "PORTAL_CONFIG", "").strip()
    if not key:
        sys.exit(f"{pre}SECRET_KEY missing (in the environment or /etc/hangar/api.env)")
    if test and not key.startswith(("sk_test_", "rk_test_")):
        sys.exit("STRIPE_TEST_SECRET_KEY must be a test mode key (sk_test_… or rk_test_…)")

    def call(method, path, params=None):
        return stripe_call(method, path, params, test=test)

    def recurring(t):
        return stripe_call("GET", "/prices", {"active": True, "type": "recurring", "limit": 100,
                                              "expand": ["data.product"]}, test=t)["data"]
    prices = recurring(test)

    def find(name, pool, required=True):
        m = [p for p in pool if (p.get("product") or {}).get("name") == name and p.get("currency") == "eur"]
        if len(m) != 1 and required:
            sys.exit(f"product '{name}': {len(m)} monthly EUR price(s) found, exactly one is required")
        return m[0] if len(m) == 1 else None

    found = {}
    for name in ("Hangar Pro", "Hangar +5 VMs"):
        found[name] = find(name, prices, required=not test)
        if found[name] is None:       # empty test mode: copy of the live price (amount, currency, interval)
            if not STRIPE_SECRET_KEY:
                sys.exit(f"'{name}' missing from test mode and STRIPE_SECRET_KEY missing to copy it")
            live = find(name, recurring(False))
            prod = call("POST", "/products", {"name": name})
            found[name] = call("POST", "/prices", {
                "product": prod["id"], "currency": live["currency"], "unit_amount": live["unit_amount"],
                "recurring": {"interval": live["recurring"]["interval"]},
                "tax_behavior": live.get("tax_behavior") or "unspecified"})
            print(f"Test mode: product '{name}' created at the same price as the live one")
    pro, pack = found["Hangar Pro"], found["Hangar +5 VMs"]
    out = {pre + "PRICE_PRO": pro["id"], pre + "PRICE_PACK": pack["id"]}
    url = os.environ.get("PUBLIC_API_URL", "https://api.usehangar.ai") + "/stripe/webhook"
    hooks = call("GET", "/webhook_endpoints", {"limit": 100})["data"]
    if not hook_secret or not any(h["url"] == url for h in hooks):
        for h in hooks:
            if h["url"] == url:          # secret lost: recreate the endpoint to get a new one
                call("DELETE", f"/webhook_endpoints/{h['id']}")
        h = call("POST", "/webhook_endpoints", {"url": url, "api_version": "2024-06-20",
                 "description": "Hangar API: plan and VM quota" + (" (benchmark, test mode)" if test else ""),
                 "enabled_events": ["checkout.session.completed", "customer.subscription.created",
                                    "customer.subscription.updated", "customer.subscription.deleted"]})
        out[pre + "WEBHOOK_SECRET"] = h["secret"]
    if not portal:
        cfg = call("POST", "/billing_portal/configurations", {
            "business_profile": {"headline": "Hangar: manage your subscription",
                                 "privacy_policy_url": f"{SITE_URL}/privacy", "terms_of_service_url": f"{SITE_URL}/terms"},
            "default_return_url": f"{SITE_URL}/billing",
            "features": {"customer_update": {"enabled": True, "allowed_updates": ["email", "address", "tax_id"]},
                         "invoice_history": {"enabled": True}, "payment_method_update": {"enabled": True},
                         "subscription_cancel": {"enabled": True, "mode": "at_period_end"}}})
        out[pre + "PORTAL_CONFIG"] = cfg["id"]
    with open(env) as f:
        lines = [l for l in f.read().splitlines() if l.split("=", 1)[0] not in out]
    with open(env + ".tmp", "w") as f:
        f.write("\n".join(lines + [f"{k}={v}" for k, v in out.items()]) + "\n")
    os.chmod(env + ".tmp", 0o600)
    os.replace(env + ".tmp", env)
    print("Stripe" + (" (test mode)" if test else "") + " configured:", ", ".join(k for k in out), "written to", env)
    print(f"Pro price {pro['id']}, pack {pack['id']}. Restart hangar-api (with no running VMs) to apply them.")


def client_cli(argv):
    p = argparse.ArgumentParser(prog="microvm_api.py client", description="Manage clients and API keys")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="creates a client and prints its key (only once)")
    a.add_argument("name")
    a.add_argument("--max-vms", type=int, default=None, help=f"concurrent VMs (default {DEFAULT_CLIENT_MAX_VMS})")
    a.add_argument("--admin", action="store_true", help="sees and manages all VMs, no per-client quota")
    sub.add_parser("list")
    q = sub.add_parser("quota", help="changes the concurrent VM quota")
    q.add_argument("name")
    q.add_argument("max_vms", type=int)
    for name, help_ in (("rotate", "replaces the key (the old one stops working)"), ("revoke", "disables the key")):
        sub.add_parser(name, help=help_).add_argument("name")
    sub.add_parser("bench-revoke", help="disables all benchmark accounts (free-bench-…) after a campaign")
    args = p.parse_args(argv)
    try:
        if args.cmd == "add":
            print(add_client(args.name, args.max_vms, args.admin))
        elif args.cmd == "list":
            for c in list_clients():
                state = "revoked" if c["revoked"] else "active"
                quota = "admin" if c["admin"] else f"{c['max_vms']} VM"
                print(f"{c['name']:<24} {quota:<10} {state}")
        elif args.cmd == "quota":
            set_client_quota(args.name, args.max_vms)
        elif args.cmd == "rotate":
            print(rotate_client_key(args.name))
        elif args.cmd == "revoke":
            revoke_client(args.name)
        elif args.cmd == "bench-revoke":
            print(f"{revoke_bench_clients()} benchmark account(s) disabled")
    except ValueError as e:
        raise SystemExit(f"error: {e}") from None


def prepare_jailer_host():
    """Checks the jailer and enables the cpu controller for the VMs' parent cgroup (idempotent)."""
    if not os.access(JAILER_BIN, os.X_OK):
        raise SystemExit(f"MICROVM_JAILER=1 but {JAILER_BIN} is missing (see setup-host.sh)")
    os.makedirs(JAILER_CHROOT_BASE, exist_ok=True)
    parent = f"{CGROUP_ROOT}/{JAILER_PARENT_CGROUP}"
    if not os.path.exists(f"{CGROUP_ROOT}/cgroup.controllers"):
        raise SystemExit("cgroup v2 required (Ubuntu 22.04+: by default)")
    os.makedirs(parent, exist_ok=True)
    for d in (CGROUP_ROOT, parent):
        with open(f"{d}/cgroup.subtree_control", "w") as f:
            f.write("+cpu")


CORE_PATTERN_OFF = "|/bin/false"    # the kernel hands the memory image to a program that discards it


def no_process_dump():
    """Makes this process non-dumpable: no core dump, whatever the host setting. Client commands
    pass through the API's memory; they must never end up in a crash report."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)      # PR_SET_DUMPABLE = 4
    except (OSError, AttributeError):
        pass    # outside Linux (tests)


def check_zdr_host(swaps=f"{PROC_ROOT}/swaps", core_pattern=f"{PROC_ROOT}/sys/kernel/core_pattern"):
    """The host's swap could receive VM RAM, in clear and out of our control. Same for a
    crash collector (apport, systemd-coredump): when core_pattern points to a program, the kernel sends it
    the memory image even with RLIMIT_CORE at 0."""
    pattern = _read(core_pattern).strip()
    if pattern.startswith("|") and pattern != CORE_PATTERN_OFF:
        raise SystemExit(f"ZDR: the host sends crash memory images to a program ({pattern.split()[0]}). "
                         "Rerun sudo ./setup-host.sh (disables apport and sets kernel.core_pattern), "
                         "or run with MICROVM_ZDR=0 in development.")
    with open(swaps) as f:
        active = [line.split()[0] for line in f.read().splitlines()[1:] if line.strip()]
    if active:
        raise SystemExit(f"ZDR: swap active on the host ({', '.join(active)}). Disable it: sudo swapoff -a "
                         "(and remove it from /etc/fstab), or run with MICROVM_ZDR=0 in development.")


class ApiServer(ThreadingHTTPServer):
    # Python's default listen backlog is 5: a client opening 90 connections at once (one per VM it starts) saw
    # most of them reset by the kernel before the server could accept them.
    request_queue_size = int(os.environ.get("LISTEN_BACKLOG", 512))


def cleanup_orphans():
    """Erases anything a previous run of the API may have left: Firecracker processes, encrypted
    volumes, disks, taps, cgroups. Without the API that tracked them, these VMs are no longer reachable."""
    killed = []
    for pid in (d for d in os.listdir(PROC_ROOT) if d.isdigit()):
        try:
            with open(f"{PROC_ROOT}/{pid}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0")[0].decode(errors="replace")
            ours = argv0 in (FC_BIN, JAILER_BIN)
            if not ours and argv0 == "/" + os.path.basename(FC_BIN):
                # Firecracker under the jailer: pivot_root in its own mount namespace, so /proc/<pid>/root
                # is "/" as seen from the host. Its cgroup, however, identifies it unambiguously.
                with open(f"{PROC_ROOT}/{pid}/cgroup") as f:
                    ours = f"/{JAILER_PARENT_CGROUP}/" in f.read()
            if ours:
                os.kill(int(pid), 9)
                killed.append(pid)
        except (OSError, ValueError):
            continue
    end = time.monotonic() + 5   # as long as a process lives, it holds its encrypted volume open
    while any(os.path.exists(f"{PROC_ROOT}/{p}") for p in killed) and time.monotonic() < end:
        time.sleep(0.05)
    if os.path.isdir(DEV_MAPPER):    # copy-on-write disks hold loop devices on files in the volumes
        for name in os.listdir(DEV_MAPPER):
            if name.startswith(SNAP_PREFIX):
                subprocess.run(["dmsetup", "remove", "--retry", name], capture_output=True)
    ours = (VMS_DIR + "/", JAILER_CHROOT_BASE + "/", os.path.dirname(BASE_ROOTFS) + "/")
    r = subprocess.run(["losetup", "-n", "-l", "-O", "NAME,BACK-FILE"], capture_output=True, text=True)
    for line in (r.stdout or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].strip().startswith(ours):
            subprocess.run(["losetup", "-d", parts[0]], capture_output=True)
    _BASE_LOOPS.clear()
    roots = (VMS_DIR + "/", JAILER_CHROOT_BASE + "/")
    try:
        with open(f"{PROC_ROOT}/self/mounts") as f:
            mounts = [line.split()[1] for line in f if line.split()[1].startswith(roots)]
    except OSError:
        mounts = []
    for m in sorted(mounts, key=len, reverse=True):
        subprocess.run(["umount", "-l", m], capture_output=True)
    if os.path.isdir(DEV_MAPPER):
        for name in os.listdir(DEV_MAPPER):
            if name.startswith(CRYPT_PREFIX):
                subprocess.run(["cryptsetup", "close", name], capture_output=True)
    leftovers = 0
    for d in (CRYPT_DIR, VMS_DIR, f"{JAILER_CHROOT_BASE}/{os.path.basename(FC_BIN)}"):
        if os.path.isdir(d):
            for entry in os.listdir(d):
                leftovers += 1
                path = f"{d}/{entry}"
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.unlink(path)
    r = subprocess.run(["ip", "-o", "link", "show"], capture_output=True, text=True)
    for line in (r.stdout or "").splitlines():
        name = line.split(":")[1].strip().split("@")[0] if ":" in line else ""
        if name.startswith("fc-"):
            subprocess.run(["ip", "link", "del", name], capture_output=True)
    subprocess.run(["nft", "flush", "set", "inet", "microvm", "allowed_ifaces"], capture_output=True)
    parent = f"{CGROUP_ROOT}/{JAILER_PARENT_CGROUP}"
    if os.path.isdir(parent):
        for entry in os.listdir(parent):
            if os.path.isdir(f"{parent}/{entry}"):
                try:
                    os.rmdir(f"{parent}/{entry}")
                except OSError:
                    pass
    if killed or leftovers:
        print(f"Startup cleanup: {len(killed)} Firecracker processes stopped, {leftovers} leftovers erased")


def main(argv):
    if argv[:1] == ["client"]:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        return client_cli(argv[1:])
    if os.geteuid() != 0:
        raise SystemExit("Must run as root (tap, nftables)")
    if argv in (["billing", "setup"], ["billing", "setup", "--test"]):
        return billing_setup(test=argv[-1] == "--test")
    os.makedirs(VMS_DIR, exist_ok=True)
    if argv[:1] == ["waitlist"]:    # waitlist entries; "waitlist invite <email> [quota]" creates the key
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        if argv[1:2] == ["invite"] and len(argv) in (3, 4):
            try:
                print(invite_waitlist(argv[2], int(argv[3]) if len(argv) == 4 else None))
            except (ValueError, ApiError) as e:
                raise SystemExit(f"error: {e}") from None
            return
        for w in list_waitlist():
            state = f"invited ({w['client']})" if w["invited"] else "waiting"
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(w['created']))}  {w['email']:<40} {w['plan'] or '':<10}"
                  f" {w['lang'] or '':<3} {state}  {w['company'] or ''}  {(w['usecase'] or '')[:80]}")
        return
    if argv[:1] == ["cleanup"]:     # cleanup only (the service's ExecStopPost): nothing outlives the API
        return cleanup_orphans()
    if ZDR:
        check_zdr_host()
        no_process_dump()
        print("ZDR on: encrypted volume with an ephemeral key per VM, no swap, no core dump")
    cleanup_orphans()
    if JAILER:
        prepare_jailer_host()
        print(f"Jailer on: chroot {JAILER_CHROOT_BASE}, uid {JAILER_UID_BASE}+slot, "
              f"cgroup {CGROUP_ROOT}/{JAILER_PARENT_CGROUP}, {DEFAULT_VCPUS} vCPU by default")
    if not any(not c["revoked"] for c in list_clients()):
        print("WARNING: no active client, all requests will be refused. "
              "Create a key: python3 microvm_api.py client add <name>")
    threading.Thread(target=reaper, daemon=True).start()
    threading.Thread(target=sample_history, daemon=True).start()
    host, port = LISTEN.rsplit(":", 1)
    print(f"microVM API on http://{LISTEN}")
    server = ApiServer((host, int(port)), Handler)
    server.daemon_threads = True    # an in-flight request does not delay shutdown

    def stop(*_):
        raise SystemExit(0)

    # systemd sends SIGTERM. Under the jailer, the Firecracker processes are outside the service's cgroup: without
    # this clean shutdown, they would outlive the API with their decrypted volume still mounted.
    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        n = destroy_all()
        cleanup_orphans()           # VMs still being created at shutdown time
        print(f"Shutdown: {n} VMs destroyed")


if __name__ == "__main__":
    main(sys.argv[1:])
