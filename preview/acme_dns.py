#!/usr/bin/env python3
"""Certificat générique *.vm.usehangar.ai (URL d'aperçu) par validation DNS-01, sans API de DNS ni clé stockée.

Une fois, chez le registraire du domaine (zone usehangar.ai) :
    *.vm                 A    57.128.22.34
    acme-ns              A    57.128.22.34
    _acme-challenge.vm   NS   acme-ns.usehangar.ai.
Le nom du défi est ainsi délégué à ce serveur. Certbot (root) appelle ce script :
    auth      ajoute la valeur du défi et démarre le serveur DNS ("serve") dans une unité systemd transitoire,
    cleanup   retire la valeur et arrête le serveur quand il n'en reste plus,
    deploy    copie le certificat pour Caddy et le recharge.
Le serveur DNS ne tourne que pendant la validation (quelques secondes, 10 minutes au plus), ne répond qu'au nom
du défi (REFUSED pour tout le reste) et seulement en UDP : il ne peut pas servir de relais d'amplification durable.

    sudo certbot certonly --manual --preferred-challenges dns -d '*.vm.usehangar.ai' \\
      --manual-auth-hook '/usr/bin/python3 /home/ubuntu/vm-host/preview/acme_dns.py auth' \\
      --manual-cleanup-hook '/usr/bin/python3 /home/ubuntu/vm-host/preview/acme_dns.py cleanup' \\
      --deploy-hook '/usr/bin/python3 /home/ubuntu/vm-host/preview/acme_dns.py deploy'
Le renouvellement (certbot.timer) réutilise ces crochets.
"""
import os
import shutil
import socket
import struct
import subprocess
import sys
import time

ZONE = os.environ.get("ACME_ZONE", "_acme-challenge.vm.usehangar.ai").lower().rstrip(".")
NS = os.environ.get("ACME_NS", "acme-ns.usehangar.ai").rstrip(".")
LISTEN = os.environ.get("ACME_LISTEN", "57.128.22.34")
PORT = int(os.environ.get("ACME_PORT", 53))
STATE_DIR = os.environ.get("ACME_STATE_DIR", "/run/hangar-acme")
STATE = f"{STATE_DIR}/txt"
CERT_DIR = "/etc/caddy/certs"
UNIT = "hangar-acme-dns"

TXT, NS_T, SOA, CLASS_IN = 16, 2, 6, 1
NOERROR, NOTIMP, REFUSED = 0, 4, 5


def encode_name(name):
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise ValueError("bad label")
        out += bytes([len(raw)]) + raw
    return out + b"\0"


def parse_query(pkt):
    """-> (id, flags, qname en minuscules, qtype, octets de la question) ; ValueError si malformé."""
    if len(pkt) < 12:
        raise ValueError("short")
    qid, flags, qd = struct.unpack("!HHH", pkt[:6])
    if flags & 0x8000 or qd != 1:
        raise ValueError("not a single query")
    i, labels = 12, []
    while True:
        if i >= len(pkt):
            raise ValueError("truncated name")
        n = pkt[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 or i + 1 + n > len(pkt):
            raise ValueError("bad label")
        labels.append(pkt[i + 1:i + 1 + n].decode("ascii", "replace").lower())
        i += 1 + n
    if i + 4 > len(pkt):
        raise ValueError("truncated question")
    qtype, _ = struct.unpack("!HH", pkt[i:i + 4])
    return qid, flags, ".".join(labels), qtype, pkt[12:i + 4]


def _rr(rtype, rdata, ttl=0):
    return struct.pack("!HHHIH", 0xC00C, rtype, CLASS_IN, ttl, len(rdata)) + rdata


def _soa():
    rdata = encode_name(NS) + encode_name("hostmaster." + NS.split(".", 1)[1])
    return rdata + struct.pack("!IIIII", int(time.time()) & 0xFFFFFFFF, 3600, 600, 86400, 0)


def answer(pkt, values):
    """Réponse DNS à une requête, ou None pour l'ignorer (paquet qui n'est pas une requête valide)."""
    try:
        qid, flags, name, qtype, question = parse_query(pkt)
    except ValueError:
        return None
    rd = flags & 0x0100
    if (flags >> 11) & 0xF:                       # opcode autre que QUERY
        return struct.pack("!HHHHHH", qid, 0x8000 | rd | NOTIMP, 1, 0, 0, 0) + question
    if name != ZONE:
        return struct.pack("!HHHHHH", qid, 0x8000 | rd | REFUSED, 1, 0, 0, 0) + question
    answers, authority = [], []
    if qtype == TXT:
        for v in values:
            raw = v.encode("ascii")[:255]
            answers.append(_rr(TXT, bytes([len(raw)]) + raw))
    elif qtype == NS_T:
        answers.append(_rr(NS_T, encode_name(NS), 300))
    elif qtype == SOA:
        answers.append(_rr(SOA, _soa()))
    if not answers:
        authority.append(_rr(SOA, _soa()))       # NODATA : rien à ce type, mais le nom existe
    head = struct.pack("!HHHHHH", qid, 0x8400 | rd | NOERROR, 1, len(answers), len(authority), 0)
    return head + question + b"".join(answers) + b"".join(authority)


def read_values():
    try:
        with open(STATE) as f:
            return [line.strip() for line in f if line.strip()]
    except OSError:
        return []


def serve():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((LISTEN, PORT))
    print(f"acme-dns : {ZONE} sur {LISTEN}:{PORT}", flush=True)
    while True:
        pkt, addr = sock.recvfrom(512)
        out = answer(pkt, read_values())
        if out is not None:
            sock.sendto(out, addr)


def _query_txt(value, timeout=1.0):
    q = struct.pack("!HHHHHH", 0x4242, 0, 1, 0, 0, 0) + encode_name(ZONE) + struct.pack("!HH", TXT, CLASS_IN)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(q, (LISTEN, PORT))
        return value.encode() in s.recvfrom(512)[0]
    except OSError:
        return False
    finally:
        s.close()


def auth():
    value = os.environ["CERTBOT_VALIDATION"]
    os.makedirs(STATE_DIR, mode=0o755, exist_ok=True)
    with open(STATE, "a") as f:
        f.write(value + "\n")
    os.chmod(STATE, 0o644)                       # valeurs publiques par nature : elles sont servies par le DNS
    if subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode != 0:
        subprocess.run(["systemd-run", "--unit", UNIT, "--collect",
                        "-p", "DynamicUser=yes", "-p", "AmbientCapabilities=CAP_NET_BIND_SERVICE",
                        "-p", "CapabilityBoundingSet=CAP_NET_BIND_SERVICE", "-p", "NoNewPrivileges=yes",
                        "-p", "ProtectSystem=strict", "-p", "ProtectHome=read-only", "-p", "PrivateTmp=yes",
                        "-p", "RuntimeMaxSec=600",
                        sys.executable, os.path.abspath(__file__), "serve"], check=True)
    for _ in range(50):
        if _query_txt(value):
            return
        time.sleep(0.1)
    raise SystemExit("acme-dns : le serveur DNS ne répond pas (port 53 bloqué ?)")


def cleanup():
    value = os.environ.get("CERTBOT_VALIDATION", "")
    rest = [v for v in read_values() if v != value]
    if rest:
        with open(STATE, "w") as f:
            f.write("".join(v + "\n" for v in rest))
        return
    subprocess.run(["systemctl", "stop", UNIT])
    try:
        os.remove(STATE)
    except OSError:
        pass


def deploy():
    lineage = os.environ["RENEWED_LINEAGE"]
    os.makedirs(CERT_DIR, mode=0o750, exist_ok=True)
    shutil.chown(CERT_DIR, "root", "caddy")
    for src, dst, mode in (("fullchain.pem", "vm.crt", 0o644), ("privkey.pem", "vm.key", 0o640)):
        tmp = f"{CERT_DIR}/.{dst}"
        shutil.copyfile(f"{lineage}/{src}", tmp)
        shutil.chown(tmp, "root", "caddy")
        os.chmod(tmp, mode)
        os.replace(tmp, f"{CERT_DIR}/{dst}")
    subprocess.run(["systemctl", "reload", "caddy"], check=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"serve": serve, "auth": auth, "cleanup": cleanup, "deploy": deploy}.get(
        cmd, lambda: sys.exit("usage : acme_dns.py serve|auth|cleanup|deploy"))()
