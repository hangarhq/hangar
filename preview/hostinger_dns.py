#!/usr/bin/env python3
"""Certbot hooks for the DNS-01 challenge of the *.vm.usehangar.ai certificate, using the Hostinger DNS API.

Use this when the registrar does not allow delegating _acme-challenge via an NS record
(see acme_dns.py for the delegated variant). The TXT record is added through the API,
then we wait until the authoritative servers serve it (queries over TCP).

The API token is read from HOSTINGER_TOKEN_FILE (default /etc/hangar/hostinger.token,
root:root, mode 600). It is never printed or logged.

Issuance:
    sudo certbot certonly --manual --preferred-challenges dns -d '*.vm.usehangar.ai' \\
      --manual-auth-hook '/usr/bin/python3 /home/ubuntu/vm-host/preview/hostinger_dns.py auth' \\
      --manual-cleanup-hook '/usr/bin/python3 /home/ubuntu/vm-host/preview/hostinger_dns.py cleanup' \\
      --deploy-hook '/usr/bin/python3 /home/ubuntu/vm-host/preview/acme_dns.py deploy'
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://developers.hostinger.com/api/dns/v1/zones/"
ZONE = os.environ.get("HOSTINGER_ZONE", "usehangar.ai")
TOKEN_FILE = os.environ.get("HOSTINGER_TOKEN_FILE", "/etc/hangar/hostinger.token")
NAMESERVERS = os.environ.get("HOSTINGER_NS", "hyperion.dns-parking.com,atlas.dns-parking.com").split(",")
WAIT_S = int(os.environ.get("HOSTINGER_WAIT_S", 300))


def record_name(domain):
    # *.vm.usehangar.ai -> _acme-challenge.vm (name relative to the zone)
    domain = domain.lstrip("*.").rstrip(".")
    if not domain.endswith("." + ZONE):
        sys.exit(f"{domain} is not in zone {ZONE}")
    return "_acme-challenge." + domain[: -len(ZONE) - 1]


def call(method, path, body):
    with open(TOKEN_FILE) as f:
        token = f.read().strip()
    req = urllib.request.Request(
        API + ZONE + path, method=method, data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "hangar-certbot-hook"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        # The error body is safe to print: it does not contain the token.
        sys.exit(f"Hostinger API {method} {path or '/'}: HTTP {e.code} {e.read()[:300]!r}")


def served_everywhere(fqdn, value):
    for ns in NAMESERVERS:
        out = subprocess.run(["dig", "+tcp", "+short", "+time=5", "TXT", fqdn, "@" + ns],
                             capture_output=True, text=True).stdout
        if f'"{value}"' not in out:
            return False
    return True


def auth():
    domain, value = os.environ["CERTBOT_DOMAIN"], os.environ["CERTBOT_VALIDATION"]
    name = record_name(domain)
    call("POST", "/records", {"name": name, "type": "TXT", "content": value, "ttl": 300})
    fqdn = f"{name}.{ZONE}"
    deadline = time.time() + WAIT_S
    while time.time() < deadline:
        if served_everywhere(fqdn, value):
            time.sleep(5)
            return
        time.sleep(10)
    sys.exit(f"{fqdn} TXT still not served after {WAIT_S} s")


def cleanup():
    domain, value = os.environ["CERTBOT_DOMAIN"], os.environ["CERTBOT_VALIDATION"]
    call("DELETE", "", {"filters": [{"name": record_name(domain), "type": "TXT", "content": value}]})


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"auth": auth, "cleanup": cleanup}.get(
        cmd, lambda: sys.exit("usage: hostinger_dns.py auth|cleanup"))()
