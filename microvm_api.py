#!/usr/bin/env python3
"""API minimale de micro VM Firecracker (POC).

Clés API (une par client, stockées hachées dans la base SQLite) :
  sudo python3 microvm_api.py client add acme --max-vms 5     # affiche la clé une seule fois
  sudo python3 microvm_api.py client add ops --admin           # voit et gère toutes les VM
  sudo python3 microvm_api.py client list | quota acme 10 | rotate acme | revoke acme

Lancer en root sur l'hôte :  sudo python3 microvm_api.py
Écoute sur 127.0.0.1:8080 par défaut (MICROVM_LISTEN=0.0.0.0:8080 pour l'exposer).

Routes (en-tête obligatoire : Authorization: Bearer <clé API du client>)
Un client ne voit que ses VM ; un client admin voit tout et n'a pas de quota par client.
  GET    /me                  client, quota, VM en cours
  POST   /vms                 {"mem_mib":1024,"vcpus":1,"internet":false,"timeout":1800}  -> crée et démarre
  POST   /vms/<id>/internet   {"enabled":true}                             -> ouvre ou coupe l'accès sortant
  POST   /vms/<id>/timeout    {"timeout":3600} -> la VM sera détruite dans 3600 s (prolonge ou raccourcit ;
                               plafond depuis la création : MAX_LIFETIME_S en gratuit, MAX_LIFETIME_PAID_S sinon)
  POST   /vms/<id>/keep_awake {"enabled":true} -> la VM n'hiberne plus faute d'appels API (offres payantes) ;
                               aussi "keep_awake":true à la création. Pour un agent qui tourne seul dans la VM.
                              429 si le quota de VM simultanées du client est atteint
  GET    /vms                 liste
  GET    /vms/<id>            détail
  POST   /vms/<id>/exec       {"cmd":"python3 -c 'print(42)'","timeout":60}
  POST   /vms/<id>/ports      {"port":5173} -> {"port","url"} : URL d'aperçu publique https://<port>-<jeton>.<PREVIEW_DOMAIN>
                               vers ce port de la VM (offres payantes) ; GET la liste, DELETE /vms/<id>/ports/<port> la ferme
  GET    /_preview/auth       interne, appelé par Caddy pour chaque requête d'aperçu : réveille la VM, renvoie l'amont
  POST   /vms/<id>/pause      met en pause (RAM gardée, CPU libéré)
  POST   /vms/<id>/hibernate  snapshot sur disque puis arrêt du processus (RAM libérée)
  POST   /vms/<id>/resume     reprend (depuis pause ou hibernation)
  DELETE /vms/<id>            détruit la VM et efface son disque
  GET    /usage               heures-VM consommées (pour la facturation) ; tous les clients pour un admin
  GET    /dpa                 sans clé : version en vigueur de l'accord de sous-traitance (DPA) et où la lire ;
                               avec une clé, dit aussi si le client l'a acceptée
  POST   /dpa/accept          {"version":"...","company":"...","name":"...","title":"..."} -> enregistre l'acceptation
  GET    /admin/dpa           clients admin seulement : qui a accepté quelle version, quand
  GET    /admin/stats         clients admin seulement : état de l'hôte (RAM, CPU, disque), VM, clients
  POST   /billing/checkout    {"packs":0} -> {"url"} page de paiement Stripe de l'abonnement Pro (+ packs de VM) ;
                              déjà Pro : change le nombre de packs -> {"updated":true,"packs","max_vms"}
  POST   /billing/portal      -> {"url"} portail Stripe : carte, factures, packs, résiliation
  POST   /stripe/webhook      sans clé, signé par Stripe : met à jour le plan et le quota du client
  GET    /v1/models           sans clé : modèles servis par la passerelle d'inférence (fournisseur européen), avec prix
  POST   /v1/chat/completions compatible OpenAI (stream compris) ; relayé sans rien journaliser ni stocker du contenu,
                              compte les tokens ; 402 quand le budget mensuel du client est épuisé
  GET    /dash                tableau de bord (page statique ; les données demandent une clé admin)
  GET    /health              sans clé : {"status":"ok"} (200) ou "degraded" (503), pour la page de statut ;
                              le détail des contrôles n'est donné qu'avec une clé admin

Inscription en libre-service (sans clé ; fermée tant que SIGNUP_OPEN=1 et SMTP_HOST ne sont pas définis) :
  GET    /signup              {"open": true|false}
  POST   /signup              {"email":"...","lang":"fr"}  -> envoie un lien de confirmation valable 1 h
  POST   /signup/confirm      {"token":"..."}              -> crée le client et renvoie sa clé, une seule fois
  Inscription par un agent : POST /signup {"email":"...","agent":true} -> {"poll_token":...} ; l'humain clique
  sur le lien du mail (la page dit que la clé part à l'agent), et l'agent interroge
  POST   /signup/poll         {"poll_token":"..."}         -> 202 {"status":"pending"} puis 200 {"status":"ready","key":...}

Isolation par le jailer Firecracker (MICROVM_JAILER=1) : chaque VM tourne dans un chroot
(JAILER_CHROOT_BASE/firecracker/<id>/root), sous un uid/gid dédié (JAILER_UID_BASE + slot réseau),
dans un cgroup v2 limité par cpu.max. vcpus accepte alors des fractions (0.5 par défaut) :
Firecracker reçoit ceil(vcpus) vCPU et le cgroup plafonne le temps CPU à vcpus cœurs.

Zéro rétention des données client (MICROVM_ZDR, actif par défaut) :
- chaque VM vit dans un volume chiffré (dm-crypt, AES-XTS 512 bits) dont la clé, tirée au hasard,
  n'est jamais écrite sur disque ni gardée par l'API : seul le noyau la détient tant que le volume
  est ouvert. Disque, RAM hibernée, console : tout est dedans. Détruire la VM ferme le volume :
  les données restantes sur le NVMe sont illisibles (effacement cryptographique) ;
- refus de démarrer si l'hôte a un swap actif (la RAM des VM pourrait y être écrite en clair) ;
- pas de core dump des processus Firecracker ; aucune commande ni sortie n'est journalisée ;
- à l'arrêt (SIGTERM), l'API détruit toutes les VM et enregistre leur usage ; au démarrage, elle
  efface tout ce qu'un arrêt brutal a pu laisser. `microvm_api.py cleanup` fait ce ménage seul.
Seules les métadonnées de facturation sont conservées (client, VM, taille, durées).

Cycle de vie automatique : hibernation (snapshot disque) après IDLE_PAUSE_S sans activité,
destruction à échéance (MAX_LIFETIME_S par défaut, réglable par VM avec /timeout), destruction si le processus Firecracker meurt.
Uniquement la bibliothèque standard Python.
"""
import argparse
import calendar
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
SSH_KEY = f"{WORKDIR}/keys/id_ed25519"
VMS_DIR = f"{WORKDIR}/vms"
DB_PATH = f"{WORKDIR}/usage.sqlite"
DEFAULT_CLIENT_MAX_VMS = int(os.environ.get("DEFAULT_CLIENT_MAX_VMS", 5))
LISTEN = os.environ.get("MICROVM_LISTEN", "127.0.0.1:8080")
IDLE_PAUSE_S = int(os.environ.get("IDLE_PAUSE_S", 600))        # 10 min
MAX_LIFETIME_S = int(os.environ.get("MAX_LIFETIME_S", 1800))   # 30 min : durée par défaut, et plafond du plan gratuit
MAX_LIFETIME_PAID_S = int(os.environ.get("MAX_LIFETIME_PAID_S", 86400))   # 24 h : plafond des comptes payants
PREVIEW_DOMAIN = os.environ.get("PREVIEW_DOMAIN", "vm.usehangar.ai")    # *.PREVIEW_DOMAIN pointe vers ce serveur
PREVIEW_MAX_PORTS = 5            # ports exposés au plus par VM
PREVIEW_TOKEN_LEN = 12           # a-z0-9 : 62 bits, impossible à deviner
MAX_VMS = int(os.environ.get("MAX_VMS", 100))
MAX_MEM_MIB = int(os.environ.get("MAX_MEM_MIB", 8192))
MAX_VCPUS = int(os.environ.get("MAX_VCPUS", 4))
BOOT_TIMEOUT_S = float(os.environ.get("BOOT_TIMEOUT_S", 15))
MAX_BODY_BYTES = 1 << 20        # corps de requête : 1 Mio
HTTP_TIMEOUT_S = 30             # un client qui n'envoie plus rien ne garde pas un thread indéfiniment
JAILER = os.environ.get("MICROVM_JAILER", "").lower() in ("1", "true", "yes", "on")
JAILER_BIN = f"{WORKDIR}/bin/jailer"
JAILER_CHROOT_BASE = os.environ.get("JAILER_CHROOT_BASE", f"{WORKDIR}/jail")  # même FS que images/ (liens durs)
JAILER_UID_BASE = int(os.environ.get("JAILER_UID_BASE", 100000))   # uid = gid = base + slot, un par VM
JAILER_PARENT_CGROUP = os.environ.get("JAILER_PARENT_CGROUP", "microvm")
CGROUP_ROOT = "/sys/fs/cgroup"
ZDR = os.environ.get("MICROVM_ZDR", "1").lower() not in ("0", "false", "no", "off")
CRYPT_DIR = f"{WORKDIR}/crypt"     # fichiers support des volumes chiffrés (contenu illisible sans la clé)
CRYPT_PREFIX = "hangar-"           # nom des volumes dans /dev/mapper
PROC_ROOT = "/proc"
DEV_MAPPER = "/dev/mapper"
CPU_PERIOD_US = 100000
MIN_VCPUS = 0.1


def _vcpus_from_env():
    v = float(os.environ.get("DEFAULT_VCPUS", "0.5" if JAILER else "1"))
    return int(v) if v.is_integer() else v


DEFAULT_VCPUS = _vcpus_from_env()
FC_TIMEOUT_S = 10            # appels simples à l'API Firecracker
SNAPSHOT_TIMEOUT_S = 300     # écrire ou relire plusieurs Go de RAM peut être long
NET = ipaddress.ip_network("10.200.0.0/16")                    # un /30 par VM

VMS = {}        # VM lancées (processus Firecracker démarré), par identifiant
PENDING = {}    # VM en cours de création : réservent un slot réseau, invisibles dans l'API
LOCK = threading.Lock()
STARTED = time.time()
DASHBOARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
clock = time.time   # horloge de facturation et de cycle de vie (remplacée dans les tests)


class ApiError(Exception):
    """Erreur renvoyée telle quelle au client HTTP, avec son code."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# ---------- Firecracker API (HTTP sur socket Unix) ----------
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


# ---------- Utilitaires ----------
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
            # Timeout court : tant que la VM ne répond pas à l'ARP, connect() attend tout le timeout,
            # ce qui arrondissait le temps de démarrage mesuré à la seconde.
            with socket.create_connection((ip, 22), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.02)
    return False


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS usage (vm TEXT, client TEXT, mem_mib INT, vcpus INT,"
                " started REAL, ended REAL, running_s REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS clients (name TEXT PRIMARY KEY, key_sha256 TEXT UNIQUE NOT NULL,"
                " max_vms INT NOT NULL, admin INT NOT NULL DEFAULT 0, created REAL, revoked REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS waitlist (email TEXT PRIMARY KEY, source TEXT, created REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS signups (token_sha256 TEXT PRIMARY KEY, email TEXT NOT NULL, lang TEXT,"
                " created REAL, used REAL, client TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS billing (client TEXT PRIMARY KEY, customer TEXT, subscription TEXT,"
                " status TEXT, packs INT NOT NULL DEFAULT 0, prev_max_vms INT, updated REAL)")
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
    return con


# ---------- Liste d'attente (formulaire du site) ----------
# Seule route publique qui écrit : tout y est borné. On ne garde que l'e-mail, la page d'origine et la date ;
# l'adresse IP ne sert qu'en mémoire, pour limiter le débit, et n'est jamais enregistrée ni journalisée.
WAITLIST_ORIGINS = {o.strip() for o in os.environ.get(
    "WAITLIST_ORIGINS", "https://usehangar.ai,https://www.usehangar.ai").split(",") if o.strip()}
WAITLIST_PER_IP_HOUR = 5
WAITLIST_MAX_ROWS = 100_000
_WAITLIST_HITS = {}      # ip -> instants des dernières inscriptions
_WAITLIST_LOCK = threading.Lock()


def waitlist_allowed(ip, bucket="", limit=None):
    """Débit par IP et par heure. bucket sépare les compteurs (demande de lien, échange du jeton)."""
    now, key = time.time(), bucket + ip
    limit = WAITLIST_PER_IP_HOUR if limit is None else limit
    with _WAITLIST_LOCK:
        if len(_WAITLIST_HITS) > 50_000:        # mémoire bornée
            _WAITLIST_HITS.clear()
        hits = [t for t in _WAITLIST_HITS.get(key, []) if now - t < 3600]
        if len(hits) >= limit:
            _WAITLIST_HITS[key] = hits
            return False
        _WAITLIST_HITS[key] = hits + [now]
        return True


WAITLIST_PLANS = ("free", "pro", "sovereign")


def _clip(value, n):
    """Texte libre du formulaire : borné, sans caractère de contrôle."""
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
    """Inscrit un e-mail. Renvoie True s'il est nouveau ; ne dit jamais à l'appelant s'il existait déjà."""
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
    """Crée le client d'un inscrit et renvoie l'e-mail à lui envoyer (la clé n'apparaît que là)."""
    email = _check_email(email)
    with db() as con:
        row = con.execute("SELECT lang, invited FROM waitlist WHERE email = ?", (email,)).fetchone()
    if row is None:
        raise ValueError(f"{email} n'est pas dans la liste d'attente")
    if row[1]:
        raise ValueError(f"{email} a déjà été invité (pour une nouvelle clé : client rotate)")
    name = ("wl-" + "".join(c if c.isalnum() or c in "-_." else "-" for c in email))[:64]
    key = add_client(name, max_vms)
    with db() as con:
        con.execute("UPDATE waitlist SET invited = ?, client = ? WHERE email = ?", (time.time(), name, email))
    text = INVITE_TEXT["fr" if row[0] == "fr" else "en"]
    return f"To: {email}\n" + text.format(key=key, max_vms=max_vms or DEFAULT_CLIENT_MAX_VMS)


# ---------- Inscription en libre-service ----------
# Le visiteur donne son e-mail, reçoit un lien, et la page du site échange le jeton contre une clé.
# Fermée par défaut : il faut SIGNUP_OPEN=1 et un serveur SMTP. Tout est borné : débit par IP (comme la liste
# d'attente), liens par e-mail et par heure, nombre total de comptes gratuits, un seul compte par e-mail.
SIGNUP_OPEN = os.environ.get("SIGNUP_OPEN", "").lower() in ("1", "true", "yes", "on")
SIGNUP_MAX_VMS = int(os.environ.get("SIGNUP_MAX_VMS", 1))              # VM simultanées d'un compte gratuit
SIGNUP_MAX_CLIENTS = int(os.environ.get("SIGNUP_MAX_CLIENTS", 100))    # comptes gratuits actifs, au total
SIGNUP_INTERNET = os.environ.get("SIGNUP_INTERNET", "1").lower() not in ("0", "false", "no", "off")
SIGNUP_MAX_MEM_MIB = int(os.environ.get("SIGNUP_MAX_MEM_MIB", 1024))    # taille maximale d'une VM gratuite
SIGNUP_MAX_VCPUS = float(os.environ.get("SIGNUP_MAX_VCPUS", 1))
SIGNUP_HOURS_MONTH = float(os.environ.get("SIGNUP_HOURS_MONTH", 20))   # heures de VM par mois civil (UTC) ; 0 = sans limite
SIGNUP_TOKEN_TTL_S = 3600
SIGNUP_LINKS_PER_EMAIL_HOUR = 3
SIGNUP_CONFIRMS_PER_IP_HOUR = 30
SIGNUP_POLLS_PER_IP_HOUR = 1200          # un agent qui interroge toutes les 3 s pendant une heure
SIGNUP_PREFIX = "free-"
SITE_URL = os.environ.get("SITE_URL", "https://usehangar.ai").rstrip("/")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "Hangar <hello@usehangar.ai>")

# Mails en anglais, quelle que soit la langue du site : seul le lien suit la langue du visiteur.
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
MAIL_BANNER = "/assets/mail-banner.png"     # servie par le site ; 1200 x 360, affichée en 600 de large


def mail_html(title, body, button="", link="", note=""):
    """Version HTML du mail : bannière, titre, texte, bouton. Styles en ligne, mise en page en tableaux (clients mail)."""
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
    """Nom du client déjà créé pour cet e-mail (inscription directe ou invitation), ou None."""
    row = con.execute("SELECT client FROM signups WHERE email = ? AND client IS NOT NULL", (email_addr,)).fetchone()
    if row is None:
        row = con.execute("SELECT client FROM waitlist WHERE email = ? AND client IS NOT NULL", (email_addr,)).fetchone()
    return row[0] if row else None


def _free_clients(con):
    return con.execute("SELECT COUNT(*) FROM clients WHERE revoked IS NULL AND name LIKE ?",
                       (SIGNUP_PREFIX + "%",)).fetchone()[0]


def request_signup(email_addr, lang="", agent=False):
    """Envoie le lien de confirmation. La réponse est la même que l'adresse ait déjà un compte ou non.

    agent=True : inscription menée par un agent. Il reçoit un poll_token et interroge /signup/poll ;
    quand l'humain clique sur le lien du mail, la clé est remise à l'agent (une seule fois), pas au navigateur.
    Le poll_token est renvoyé dans tous les cas, même quand aucun lien n'est envoyé : il ne révèle rien."""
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
            if _free_clients(con) >= SIGNUP_MAX_CLIENTS:
                raise ApiError(503, "no free slot right now")
            recent = con.execute("SELECT COUNT(*) FROM signups WHERE email = ? AND created > ?",
                                 (email_addr, now - 3600)).fetchone()[0]
            if recent >= SIGNUP_LINKS_PER_EMAIL_HOUR:
                return poll                     # déjà envoyé : même réponse, pas de nouveau mail
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO signups (token_sha256, email, lang, created, poll_sha256) VALUES (?,?,?,?,?)",
                        (_hash_key(token), email_addr, lang, now, _hash_key(poll) if poll else None))
            subject, text, title, body, button, note = SIGNUP_MAIL
            # Jeton dans le fragment : il n'atteint ni le serveur du site ni ses journaux.
            link = f"{SITE_URL}{'/fr' if lang == 'fr' else ''}/key#t={token}"
            text = text.format(link=link)
    send_mail(email_addr, subject, text, mail_html(title, body, button, link, note))
    return poll


def _new_poll_token(now):
    """Jeton d'interrogation : l'heure d'émission en clair (pour expirer même sans ligne en base), puis l'aléa."""
    return f"p{int(now):x}_{secrets.token_urlsafe(32)}"


def _poll_token_age(poll, now):
    try:
        age = now - int(poll[1:poll.index("_")], 16)
    except ValueError:
        return float("inf")
    return age if age >= -60 else float("inf")         # date dans le futur : jeton forgé


def _create_free_client(con, email_addr):
    """Crée le compte gratuit d'un e-mail confirmé. À appeler dans une transaction BEGIN IMMEDIATE."""
    if _free_clients(con) >= SIGNUP_MAX_CLIENTS:
        raise ApiError(503, "no free slot right now")
    slug = "".join(c if c.isalnum() or c in "-_." else "-" for c in email_addr)[:40]
    name = f"{SIGNUP_PREFIX}{slug}-{secrets.token_hex(3)}"
    key = _new_key()
    con.execute("INSERT INTO clients VALUES (?,?,?,?,?,NULL)", (name, _hash_key(key), SIGNUP_MAX_VMS, 0, clock()))
    return name, key


def _free_limits():
    return {"max_vms": SIGNUP_MAX_VMS, "lifetime_s": MAX_LIFETIME_S, "internet": SIGNUP_INTERNET,
            "max_mem_mib": SIGNUP_MAX_MEM_MIB, "hours_month": SIGNUP_HOURS_MONTH}


def confirm_signup(token):
    """Échange un jeton valide contre une clé API. Le jeton ne sert qu'une fois."""
    if not signup_open():
        raise ApiError(503, "sign-ups are closed")
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        raise ApiError(400, "invalid or expired link")
    now, h = time.time(), _hash_key(token)
    con = db()
    try:
        with con:       # une transaction : deux clics simultanés ne créent pas deux comptes
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT email, poll_sha256 FROM signups WHERE token_sha256 = ? AND used IS NULL"
                              " AND confirmed IS NULL AND created > ?", (h, now - SIGNUP_TOKEN_TTL_S)).fetchone()
            if row is None or _email_client(con, row[0]):
                raise ApiError(400, "invalid or expired link")
            if row[1]:      # inscription lancée par un agent : la clé lui sera remise, pas au navigateur
                if _free_clients(con) >= SIGNUP_MAX_CLIENTS:
                    raise ApiError(503, "no free slot right now")
                con.execute("UPDATE signups SET confirmed = ? WHERE token_sha256 = ?", (now, h))
                return {"agent": True, **_free_limits()}
            name, key = _create_free_client(con, row[0])
            con.execute("UPDATE signups SET used = ?, client = ? WHERE token_sha256 = ?", (now, name, h))
    finally:
        con.close()
    return {"key": key, **_free_limits()}


def poll_signup(poll):
    """Interrogé par l'agent : 202 tant que l'humain n'a pas cliqué, puis la clé, une seule fois."""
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
                # Aucun lien derrière ce jeton (adresse déjà inscrite, limite de mails atteinte, robot) : il reste
                # « pending » jusqu'à son expiration, comme un vrai, pour ne rien révéler de l'adresse.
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


# ---------- Clients et clés API ----------
def _hash_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _new_key():
    return "mvm_" + secrets.token_urlsafe(32)


def _check_client_name(name):
    if not name or len(name) > 64 or not all(c.isalnum() or c in "-_." for c in name):
        raise ValueError("nom de client : 1 à 64 caractères parmi lettres, chiffres, - _ .")


def add_client(name, max_vms=None, admin=False):
    """Crée un client et renvoie sa clé API (seule fois où elle est visible : seul le hachage est stocké)."""
    _check_client_name(name)
    max_vms = DEFAULT_CLIENT_MAX_VMS if max_vms is None else int(max_vms)
    if max_vms < 0:
        raise ValueError("quota négatif")
    key = _new_key()
    con = db()
    try:
        with con:
            con.execute("INSERT INTO clients VALUES (?,?,?,?,?,NULL)",
                        (name, _hash_key(key), max_vms, int(bool(admin)), clock()))
    except sqlite3.IntegrityError:
        raise ValueError(f"le client {name} existe déjà") from None
    finally:
        con.close()
    return key


def _update_client(name, sql, *args):
    con = db()
    with con:
        n = con.execute(f"UPDATE clients SET {sql} WHERE name=?", (*args, name)).rowcount
    con.close()
    if not n:
        raise ValueError(f"client {name} inconnu")


def rotate_client_key(name):
    key = _new_key()
    _update_client(name, "key_sha256=?, revoked=NULL", _hash_key(key))
    return key


def revoke_client(name):
    _update_client(name, "revoked=?", clock())


def set_client_quota(name, max_vms):
    if int(max_vms) < 0:
        raise ValueError("quota négatif")
    _update_client(name, "max_vms=?", int(max_vms))


def list_clients():
    con = db()
    rows = con.execute("SELECT name, max_vms, admin, created, revoked FROM clients ORDER BY name").fetchall()
    con.close()
    return [{"name": n, "max_vms": q, "admin": bool(a), "created": c, "revoked": r} for n, q, a, c, r in rows]


def authenticate(header):
    """Renvoie le client correspondant à l'en-tête Authorization, ou None."""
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
    """Chemin tel que Firecracker le voit : relatif au chroot quand la VM est sous jailer."""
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


# ---------- Cycle de vie ----------
def create_vm(mem_mib=1024, vcpus=1, internet=False, client="default", max_vms=None, lifetime_s=None, keep_awake=False):
    """max_vms : quota de VM simultanées du client (None = pas de quota). Les VM hibernées comptent :
    elles gardent leur disque, leur slot réseau et peuvent repartir à tout moment.
    lifetime_s : durée avant destruction automatique (MAX_LIFETIME_S par défaut), déjà validée par l'appelant.
    keep_awake : la VM n'hiberne jamais faute d'activité (un agent qui tourne seul dedans) ; facturée jusqu'à son terme."""
    jailed = JAILER
    mem_mib, vcpus = _check_size(mem_mib, vcpus, jailed)
    with LOCK:
        if max_vms is not None and client_vm_count(client) >= max_vms:
            raise ApiError(429, f"quota reached: at most {max_vms} VMs at once")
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
          "uid": JAILER_UID_BASE + slot if jailed else None, "zdr": ZDR}
    try:
        _launch(vm)
    except BaseException:
        # Rien ne doit fuir si le lancement échoue : slot, tap, règle nft, dossier.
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
        if vm["state"] == "booting":   # sinon détruite pendant le démarrage
            vm["state"] = "running"
            vm["boot_ms"] = int((time.monotonic() - t0) * 1000)
        return public(vm)


def _launch(vm):
    os.makedirs(vm["dir"])
    if vm["zdr"]:
        _open_encrypted_volume(vm)
    rootfs = f"{vm['dir']}/rootfs.ext4"
    # Copie en copie-sur-écriture si le système de fichiers le permet (XFS, btrfs), sinon copie pleine.
    sh("cp", "--reflink=auto", "--sparse=always", BASE_ROOTFS, rootfs)
    kernel = KERNEL
    if vm["jailed"]:
        # Tout ce que Firecracker lit doit être dans le chroot. Noyau en lien dur (lecture seule, partagé),
        # disque et dossier racine au propriétaire de la VM (Firecracker y crée socket et snapshots).
        kernel = f"{vm['dir']}/vmlinux"
        try:
            os.link(KERNEL, kernel)
        except OSError:
            shutil.copyfile(KERNEL, kernel)
        os.chown(vm["dir"], vm["uid"], vm["uid"])
        os.chown(rootfs, vm["uid"], vm["uid"])
    tap = vm["tap"]
    owner = ["user", str(vm["uid"]), "group", str(vm["uid"])] if vm["jailed"] else []
    sh("ip", "tuntap", "add", "dev", tap, "mode", "tap", *owner)   # Firecracker non root doit pouvoir l'ouvrir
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


def _open_encrypted_volume(vm):
    """Monte sur vm["dir"] un volume dm-crypt à clé éphémère : la clé passe par stdin et n'est gardée nulle part."""
    os.makedirs(CRYPT_DIR, mode=0o700, exist_ok=True)
    img = f"{CRYPT_DIR}/{vm['id']}.img"
    # Disque de base + deux générations de snapshot mémoire (l'ancienne vit jusqu'à la fin de la nouvelle) + marge.
    size = os.path.getsize(BASE_ROOTFS) + 2 * vm["mem_mib"] * 2**20 + 256 * 2**20
    fd = os.open(img, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.ftruncate(fd, size)    # fichier creux : seuls les blocs écrits occupent le disque, chiffrés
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
            print("volume chiffré non fermé :", vm["crypt_name"], r.stderr[-200:])
        vm["crypt_name"] = None
    if vm.get("crypt_img"):
        try:
            os.unlink(vm["crypt_img"])
        except FileNotFoundError:
            pass
        vm["crypt_img"] = None


def _no_core_dump():
    # La mémoire de Firecracker est celle de la VM : un core dump l'écrirait en clair sur le disque.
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
    # Le fichier de log reste ouvert dans le processus fils seulement : pas de descripteur qui fuit ici.
    # Sans --daemonize ni --new-pid-ns, le jailer fait un exec de Firecracker : même pid, kill() direct.
    with open(f"{vm['dir']}/console.log", "ab") as log:
        vm["proc"] = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      preexec_fn=_no_core_dump)


def _cgroup_dir(vm):
    return f"{CGROUP_ROOT}/{JAILER_PARENT_CGROUP}/{vm['id']}"


def _reset_jail(vm):
    """Efface ce que le jailer a créé au lancement précédent, pour pouvoir relancer la même VM."""
    shutil.rmtree(f"{vm['dir']}/dev", ignore_errors=True)       # mknod échouerait sur un nœud existant
    # Le jailer refuse aussi de relancer si son fichier pid existe (vu sur Firecracker 1.18).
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
        print("cgroup non supprimé :", _cgroup_dir(vm), e)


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
    _close_encrypted_volume(vm)   # avant le rmtree : sinon on effacerait fichier par fichier un volume encore ouvert
    shutil.rmtree(vm["jail_dir"] or vm["dir"], ignore_errors=True)  # efface le disque de la session
    if vm["jailed"]:
        _remove_cgroup(vm)


# Les commandes du client tournent dans leur propre groupe de contrôle, borné en nombre de processus et moins
# prioritaire que le reste. Sans cela une fork bomb épuise le quota de sshd (1174 tâches) et la VM, bien
# qu'en marche, refuse toute nouvelle connexion.
AGENT_SCOPE = ("exec systemd-run --quiet --scope --slice=hangar-agent.slice -p TasksMax=2048 -p CPUWeight=20"
               " -- bash -c ")
SSH_DOWN = (b"kex_exchange_identification", b"Connection refused", b"Connection timed out", b"Connection reset",
            b"Connection closed by", b"ssh: connect to host", b"No route to host")


def set_internet(vm_id, enabled):
    """Ouvre ou coupe l'accès sortant d'une VM existante, sans la recréer."""
    vm = get_vm(vm_id)
    with vm["lock"]:
        _require(vm, "running", "paused", "hibernated")
        if bool(enabled) != vm["internet"]:
            sh("nft", "add" if enabled else "delete", "element", "inet", "microvm", "allowed_ifaces",
               "{", vm["tap"], "}")
            vm["internet"] = bool(enabled)
        return public(vm)


def exec_vm(vm_id, cmd, timeout=60):
    vm = get_vm(vm_id)
    with vm["lock"]:
        _require(vm, "running", "paused", "hibernated")
        _resume(vm)
        vm["busy"] += 1          # le reaper n'hiberne pas une VM qui exécute une commande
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
    # 255 est le code de ssh lui-même : si son message parle de connexion, la VM ne répond plus.
    vm["responsive"] = not (r.returncode == 255 and not r.stdout and any(m in r.stderr for m in SSH_DOWN))
    if not vm["responsive"]:
        raise ApiError(503, "the VM no longer responds (saturated or crashed from the inside): "
                            "destroy it and create a new one")
    # Sortie en octets, décodée ici : une sortie binaire (cat d'un exécutable) ne doit pas faire échouer l'appel.
    return {"exit_code": r.returncode, "stdout": r.stdout[-100000:].decode(errors="replace"),
            "stderr": r.stderr[-20000:].decode(errors="replace")}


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
    """Snapshot complet (mémoire + état) sur disque, puis arrêt de Firecracker : la RAM est rendue à l'hôte."""
    _require(vm, "running", "paused", "hibernated")
    if vm["state"] == "hibernated":
        return
    if vm["state"] == "running":
        _pause(vm)
    # Nouveau couple de fichiers à chaque hibernation : après une reprise, Firecracker garde le fichier
    # mémoire précédent projeté en mémoire (MAP_PRIVATE) ; l'écraser corromprait la VM en cours.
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
        # Pas de processus orphelin : la VM reste hibernée et pourra être reprise plus tard.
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


# ---------- URL d'aperçu ----------
# https://<port>-<jeton>.<PREVIEW_DOMAIN> : Caddy demande à /_preview/auth où envoyer la requête, puis la relaie
# au port de la VM. Le jeton n'existe que dans la VM en mémoire : il disparaît avec elle.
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


def preview_target(host):
    """Hôte d'une requête d'aperçu -> (vm, port), réveillée si besoin. ApiError si le lien ne mène nulle part."""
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
        vm["last_active"] = clock()      # une page consultée compte comme une activité : pas d'hibernation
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
    with vm["lock"]:     # attend la fin d'une pause ou d'une hibernation en cours
        booted = "boot_ms" in vm
        if vm["state"] in ("running", "booting"):
            vm["running_s"] += clock() - vm["resumed_at"]
        vm["state"] = "destroyed"
        _teardown(vm)
    if booted:   # une VM qui n'a jamais démarré n'est pas facturée
        con = db()
        con.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?)",
                    (vm_id, vm["client"], vm["mem_mib"], vm["vcpus"], vm["created"], clock(), vm["running_s"]))
        con.commit()
        con.close()
    return True


def destroy_all():
    """Arrêt propre : détruit toutes les VM (usage enregistré, volumes fermés). Renvoie leur nombre."""
    n = 0
    for vm_id in list(VMS):
        try:
            n += destroy_vm(vm_id)
        except Exception as e:  # noqa: BLE001
            print("arrêt :", vm_id, type(e).__name__, e)
    return n


def reap_once(now=None):
    now = clock() if now is None else now
    spent = {}      # comptes gratuits ayant épuisé leurs heures du mois : leurs VM s'arrêtent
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
                    if (vm["state"] in ("running", "paused") and not vm["busy"] and not vm.get("keep_awake")
                            and now - vm["last_active"] > IDLE_PAUSE_S):
                        _hibernate(vm)
            if crashed:
                print("reaper: Firecracker arrêté, VM détruite :", vm_id)
                destroy_vm(vm_id)
        except Exception as e:  # noqa: BLE001
            print("reaper:", vm_id, e)


HEALTH = {"reaped": None, "boot_ok": None}     # dernier passage du nettoyage, issue du dernier démarrage de VM


def reaper():
    while True:
        time.sleep(10)
        reap_once()
        HEALTH["reaped"] = time.time()


def health():
    """État public de l'API des VM, sans rien révéler de la charge ni des clients. Ne crée pas de VM."""
    checks = {
        "images": all(os.path.exists(f) for f in (FC_BIN, KERNEL, BASE_ROOTFS)),          # de quoi démarrer une VM
        "lifecycle": HEALTH["reaped"] is not None and time.time() - HEALTH["reaped"] < 60
                     or time.time() - STARTED < 60,                                         # le nettoyage tourne
        "capacity": len(VMS) + len(PENDING) < MAX_VMS,                                      # il reste de la place
        "last_boot": HEALTH["boot_ok"] is not False,                                        # la dernière VM a démarré
    }
    return {"status": "ok" if all(checks.values()) else "degraded", "checks": checks}


def public(vm):
    keys = ("id", "ip", "state", "mem_mib", "vcpus", "internet", "keep_awake", "client", "created", "last_active",
            "boot_ms", "restore_ms", "expires")
    out = {k: vm.get(k) for k in keys}
    out["ports"] = list_ports(vm)
    out["expires_in_s"] = max(0, round(vm["expires"] - clock()))
    out["responsive"] = vm.get("responsive", True)     # faux si la dernière commande n'a pas pu entrer dans la VM
    running = clock() - vm["resumed_at"] if vm["state"] == "running" else 0
    out["running_s"] = round(vm["running_s"] + running, 1)
    return out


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
    """Heures de VM du client depuis le 1er du mois (UTC) : VM terminées ce mois-ci plus VM en cours."""
    now = clock() if now is None else now
    con = db()
    done = con.execute("SELECT SUM(running_s) FROM usage WHERE client = ? AND ended >= ?",
                       (client, month_start(now))).fetchone()[0] or 0.0
    con.close()
    live = sum(v["running_s"] + (now - v["resumed_at"] if v["state"] == "running" else 0)
               for v in list(VMS.values()) if v["client"] == client)
    return (done + live) / 3600.0


def free_hours_left(client, now=None):
    """Heures restantes ce mois-ci pour un compte gratuit ; None si le client n'est pas limité."""
    if not on_free_plan(client) or SIGNUP_HOURS_MONTH <= 0:
        return None
    return max(0.0, SIGNUP_HOURS_MONTH - hours_this_month(client, now))


def check_free_hours(client):
    if free_hours_left(client) == 0:
        raise ApiError(402, f"free plan used up: {SIGNUP_HOURS_MONTH:g} VM hours this month. "
                            f"It resets on the 1st (UTC), or upgrade to Pro at {SITE_URL}/billing")


# ---------- Facturation (Stripe) ----------
# Désactivée tant que STRIPE_SECRET_KEY et STRIPE_PRICE_PRO ne sont pas définis. L'API appelle Stripe directement
# (HTTPS, bibliothèque standard) et Stripe la prévient par webhook ; on ne garde que les identifiants Stripe, le
# statut de l'abonnement et le nombre de packs. Aucune donnée de carte ne passe par nous.
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
STRIPE_PRICE_PRO = os.environ.get("STRIPE_PRICE_PRO", "")
STRIPE_PRICE_PACK = os.environ.get("STRIPE_PRICE_PACK", "")
STRIPE_PORTAL_CONFIG = os.environ.get("STRIPE_PORTAL_CONFIG", "")
PRO_MAX_VMS = int(os.environ.get("PRO_MAX_VMS", 5))          # VM simultanées incluses dans Pro
PACK_VMS = int(os.environ.get("PACK_VMS", 5))                # VM ajoutées par pack
MAX_PACKS = 20
PAID_STATUSES = ("active", "trialing", "past_due")           # past_due : Stripe relance encore le paiement
WEBHOOK_TOLERANCE_S = 300


def billing_enabled():
    return bool(STRIPE_SECRET_KEY and STRIPE_PRICE_PRO)


def _form(params, prefix=""):
    """Encode un dictionnaire imbriqué à la manière de Stripe : a[b][0][c]=v."""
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


def stripe_call(method, path, params=None):
    """Appel à l'API Stripe ; renvoie le JSON décodé. Les erreurs deviennent un 502 sans détail sensible."""
    data = urllib.parse.urlencode(_form(params or {})).encode() if method == "POST" else None
    url = "https://api.stripe.com/v1" + path
    if method != "POST" and params:
        url += "?" + urllib.parse.urlencode(_form(params))
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {STRIPE_SECRET_KEY}", "Stripe-Version": "2024-06-20"})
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
    """Un compte venu de l'inscription libre reste limité tant qu'il n'a pas d'abonnement payé."""
    return client.startswith(SIGNUP_PREFIX) and not is_pro(client)


def plan_of(client):
    if is_pro(client):
        return "pro"
    return "free" if client.startswith(SIGNUP_PREFIX) else "custom"


def max_lifetime(client):
    """Durée de vie maximale d'une VM, comptée depuis sa création."""
    return MAX_LIFETIME_S if on_free_plan(client) else max(MAX_LIFETIME_S, MAX_LIFETIME_PAID_S)


def _lifetime_arg(value, client, age=0.0):
    """Valide un "timeout" de VM (secondes restantes avant destruction) : entier, et la VM ne dépasse pas
    le plafond du plan depuis sa création (age = âge actuel de la VM)."""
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
    """Active ou coupe le maintien en éveil. L'activer réveille une VM endormie."""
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


def _billing_page(lang):
    return f"{SITE_URL}{'/fr' if lang == 'fr' else ''}/billing"


def create_checkout(client, packs=0, lang="en"):
    if not billing_enabled():
        raise ApiError(503, "payments are not open yet")
    if isinstance(packs, bool) or not isinstance(packs, int) or not 0 <= packs <= MAX_PACKS:
        raise ApiError(400, f"packs must be an integer between 0 and {MAX_PACKS}")
    if packs and not STRIPE_PRICE_PACK:
        raise ApiError(503, "VM packs are not on sale yet")
    if is_pro(client):
        return update_packs(client, packs)
    b = billing_row(client) or {}
    items = [{"price": STRIPE_PRICE_PRO, "quantity": 1}]
    if packs:
        items.append({"price": STRIPE_PRICE_PACK, "quantity": packs})
    params = {"mode": "subscription", "line_items": items, "client_reference_id": client,
              "metadata": {"client": client}, "subscription_data": {"metadata": {"client": client}},
              "allow_promotion_codes": True, "billing_address_collection": "required",
              "tax_id_collection": {"enabled": True},
              "success_url": f"{_billing_page(lang)}?done=1", "cancel_url": _billing_page(lang),
              "locale": "fr" if lang == "fr" else "en"}
    if b.get("customer"):
        params["customer"] = b["customer"]
        params["customer_update"] = {"name": "auto", "address": "auto"}
    else:
        email = client_emails().get(client)
        if email:
            params["customer_email"] = email
    s = stripe_call("POST", "/checkout/sessions", params)
    return {"url": s["url"]}


def update_packs(client, packs):
    """Client déjà Pro : change le nombre de packs sur son abonnement ; la différence est facturée tout de suite."""
    b = billing_row(client)
    sub = stripe_call("GET", f"/subscriptions/{b['subscription']}")
    item = next((it for it in sub["items"]["data"] if it["price"]["id"] == STRIPE_PRICE_PACK), None)
    pr = {"proration_behavior": "always_invoice"}
    if packs == (int(item["quantity"]) if item else 0):
        pass
    elif packs == 0:
        stripe_call("DELETE", f"/subscription_items/{item['id']}", pr)
    elif item:
        stripe_call("POST", f"/subscription_items/{item['id']}", {"quantity": packs, **pr})
    else:
        stripe_call("POST", "/subscription_items", {"subscription": sub["id"], "price": STRIPE_PRICE_PACK,
                                                     "quantity": packs, **pr})
    done = apply_subscription(stripe_call("GET", f"/subscriptions/{sub['id']}")) or {}
    return {"updated": True, "packs": done.get("packs", packs), "max_vms": done.get("max_vms")}


def create_portal(client, lang="en"):
    if not billing_enabled():
        raise ApiError(503, "payments are not open yet")
    b = billing_row(client)
    if not b or not b["customer"]:
        raise ApiError(404, "no subscription yet: subscribe to Pro first")
    params = {"customer": b["customer"], "return_url": _billing_page(lang), "locale": "fr" if lang == "fr" else "en"}
    if STRIPE_PORTAL_CONFIG:
        params["configuration"] = STRIPE_PORTAL_CONFIG
    return {"url": stripe_call("POST", "/billing_portal/sessions", params)["url"]}


def verify_stripe_signature(payload, header, now=None):
    """Vérifie l'en-tête Stripe-Signature (HMAC-SHA256 de « t.corps ») ; lève ApiError(400) sinon."""
    if not STRIPE_WEBHOOK_SECRET:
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
    expected = hmac.new(STRIPE_WEBHOOK_SECRET.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, s) for s in sigs):
        raise ApiError(400, "bad signature")


def apply_subscription(sub):
    """Met le client en phase avec un objet abonnement Stripe : statut, packs, quota de VM simultanées."""
    client = (sub.get("metadata") or {}).get("client")
    if not client:
        return None
    items = (sub.get("items") or {}).get("data") or []
    has_pro = any((it.get("price") or {}).get("id") == STRIPE_PRICE_PRO for it in items)
    packs = sum(int(it.get("quantity") or 0) for it in items
                if STRIPE_PRICE_PACK and (it.get("price") or {}).get("id") == STRIPE_PRICE_PACK)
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
                return None             # fin d'un ancien abonnement alors qu'un autre est actif : on l'ignore
            was_paid = bool(old and old[1] in PAID_STATUSES)
            prev = old[2] if old and old[2] is not None else cl[0]
            paid = status in PAID_STATUSES
            if paid:
                max_vms = PRO_MAX_VMS + PACK_VMS * packs
                if not was_paid:
                    prev = cl[0]        # quota d'avant Pro, rendu à la résiliation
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


def handle_stripe_event(event):
    t = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    if t.startswith("customer.subscription."):
        return apply_subscription(obj)
    if t == "checkout.session.completed" and obj.get("mode") == "subscription" and obj.get("subscription"):
        # L'abonnement porte déjà le client dans ses métadonnées ; on le relit pour avoir son état exact.
        return apply_subscription(stripe_call("GET", f"/subscriptions/{obj['subscription']}"))
    return None


# ---------- Supervision (clients admin) ----------
def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _vm_resources(vm):
    """Mémoire réellement occupée sur l'hôte et temps CPU consommé par le Firecracker de la VM."""
    proc = vm.get("proc")
    pid = getattr(proc, "pid", None)
    if vm["state"] not in ("running", "paused", "booting") or pid is None:
        return {"rss_mib": 0, "cpu_usec": None}      # hibernée : plus de processus, RAM rendue à l'hôte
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
        if len(fields) > 12:     # utime et stime, en ticks d'horloge
            cpu = (int(fields[11]) + int(fields[12])) * 1_000_000 // os.sysconf("SC_CLK_TCK")
    return {"rss_mib": rss, "cpu_usec": cpu}


def host_stats():
    mem = {}
    for line in _read(f"{PROC_ROOT}/meminfo").splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable") and v.split():
            mem[k] = int(v.split()[0]) // 1024
    ticks = _read(f"{PROC_ROOT}/stat").split("\n", 1)[0].split()[1:]      # ligne « cpu » : tous les cœurs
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
    """E-mail de chaque client venu de l'inscription libre ou de la liste d'attente (pour le tableau de bord admin)."""
    con = db()
    rows = con.execute("SELECT client, email FROM waitlist WHERE client IS NOT NULL "
                       "UNION ALL SELECT client, email FROM signups WHERE client IS NOT NULL").fetchall()
    con.close()
    return dict(rows)


def admin_stats():
    """Vue d'ensemble pour le tableau de bord. Aucune donnée de VM : seulement tailles, états et compteurs."""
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
    return {"time": time.time(), "uptime_s": int(time.time() - STARTED), "host": host_stats(),
            "limits": {"max_vms": MAX_VMS, "idle_s": IDLE_PAUSE_S, "lifetime_s": MAX_LIFETIME_S},
            "jailer": JAILER, "zdr": ZDR, "vms": sorted(vms, key=lambda v: v["created"]), "clients": clients}


# ---------- Inférence (passerelle vers des modèles servis en Europe) ----------
# Point d'accès compatible OpenAI (/v1/models, /v1/chat/completions) qui relaie vers un fournisseur européen
# (OVHcloud AI Endpoints par défaut, servi depuis la France). Même règle que pour les VM : ni les prompts ni les
# réponses ne sont journalisés ou stockés ; on ne garde que les compteurs de tokens par client, mois et modèle.
INFERENCE_URL = os.environ.get("INFERENCE_URL", "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1").rstrip("/")
INFERENCE_KEY = os.environ.get("INFERENCE_KEY", "")
INFERENCE_PROVIDER = os.environ.get("INFERENCE_PROVIDER", "OVHcloud AI Endpoints (France)")
# Sans clé, le fournisseur sert en anonyme avec un débit très bas, partagé par tous nos clients : réservé aux essais.
INFERENCE_ALLOW_ANON = os.environ.get("INFERENCE_ALLOW_ANON", "0").lower() in ("1", "true", "yes", "on")
INFERENCE_MODELS = [m.strip() for m in os.environ.get("INFERENCE_MODELS", ",".join((
    "Qwen3.5-397B-A17B", "Qwen3.8-27B", "qwen3.6-35b-a3b", "DeepSeek-V4.1-Flash-1017", "gpt-oss-120b",
    "gpt-oss-20b", "Mistral-Small-3.2-24B-Instruct-2506", "Meta-Llama-3_3-70B-Instruct", "gemma-4-26b-a4b",
    "nemotron3-nano-30b", "laguna-xs-2.1", "Qwen3.5-9B"))).split(",") if m.strip()]
# Budget mensuel, au prix du fournisseur (USD), inclus pendant la bêta. Au-delà : 402 jusqu'au 1er du mois.
INFERENCE_BUDGET_FREE_USD = float(os.environ.get("INFERENCE_BUDGET_FREE_USD", 1))
INFERENCE_BUDGET_PRO_USD = float(os.environ.get("INFERENCE_BUDGET_PRO_USD", 10))
INFERENCE_TIMEOUT_S = 300
INFERENCE_MAX_BODY_BYTES = 8 << 20        # les agents envoient de longs contextes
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
    """Liste du fournisseur ({id: infos}) ; lève OSError ou ValueError si elle est indisponible."""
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
    """Modèles proposés (liste blanche ∩ catalogue du fournisseur), avec leurs prix ; mis en cache une heure."""
    with _CATALOG_LOCK:
        if clock() - _CATALOG["at"] > CATALOG_TTL_S or not _CATALOG["models"]:
            try:
                live = fetch_catalog()
                _CATALOG["models"] = {m: live[m] for m in INFERENCE_MODELS if m in live}
                _CATALOG["at"] = clock()
            except (OSError, ValueError, KeyError) as e:
                print(f"inférence : catalogue indisponible ({type(e).__name__})")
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
    """Ajoute les tokens d'une réponse aux compteurs du mois. Seuls des nombres sont écrits."""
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
    """Vérifie la requête et le budget ; renvoie (corps à transmettre, prix du modèle)."""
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


# ---------- DPA (accord de sous-traitance RGPD) ----------
# Le texte fait foi sur le site (/dpa, /dpa.md). L'API garde la version en vigueur et qui l'a acceptée,
# quand et au nom de quelle société : rien d'autre.
# Tant que le texte n'est pas publié sur le site, les routes DPA répondent comme si elles n'existaient pas.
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
        # Une acceptation est un acte daté : la refaire ne l'écrase pas.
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
            raise ApiError(404, "unknown vm")     # ne révèle pas l'existence des VM des autres
        return vm

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "invalid Content-Length") from None
        if n < 0:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BODY_BYTES:
            self.close_connection = True      # le corps n'est pas lu : la connexion ne peut pas resservir
            raise ApiError(413, f"body too large ({MAX_BODY_BYTES} bytes at most)")
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ApiError(400, "invalid JSON body") from None
        if not isinstance(b, dict):
            raise ApiError(400, "the body must be a JSON object")
        return b

    def _dashboard(self):
        # Page statique sans aucune donnée : elle demande la clé admin puis interroge /admin/stats.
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
        # Appelé par Caddy (forward_auth) avec l'hôte d'origine ; jamais exposé par le site de l'API (bloqué dans Caddy).
        # 2xx : Caddy relaie vers X-Hangar-Upstream. Sinon cette réponse est montrée telle quelle au visiteur.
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
            print("aperçu :", type(e).__name__, e)
            return self._send(502, {"error": "the VM could not be woken up"})
        self.send_response(200)
        self.send_header("X-Hangar-Upstream", f"{vm['ip']}:{port}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _waitlist(self, method):
        """Inscription publique depuis le site : pas de clé, mais origine, débit et taille bornés."""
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
            # Derrière Caddy, la dernière adresse de X-Forwarded-For est celle que Caddy a vue.
            ip = (self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or self.client_address[0])
            if not waitlist_allowed(ip):
                raise ApiError(429, "too many requests, try again later")
            if not b.get("website"):          # champ piège invisible : seuls les robots le remplissent
                add_waitlist(b.get("email"), b.get("source", ""), b.get("company"), b.get("plan"),
                             b.get("usecase"), b.get("lang"))
            return self._send(200, {"ok": True}, cors)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"erreur 500 POST /waitlist : {type(e).__name__}")     # sans le message : il pourrait citer l'e-mail
            return self._send(500, {"error": "internal error"}, cors)

    def _signup(self, method, path):
        """Inscription publique : mêmes bornes d'origine et de débit que la liste d'attente."""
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
                # Compteur à part : cliquer sur son lien ne doit pas buter sur la limite des demandes de lien.
                if not waitlist_allowed(ip, "confirm:", SIGNUP_CONFIRMS_PER_IP_HOUR):
                    raise ApiError(429, "too many requests, try again later")
                return self._send(200, confirm_signup(b.get("token")), cors)
            if path == "/signup/poll":
                if not waitlist_allowed(ip, "poll:", SIGNUP_POLLS_PER_IP_HOUR):
                    raise ApiError(429, "too many requests, slow down")
                out = poll_signup(b.get("poll_token"))
                return self._send(200 if out["status"] == "ready" else 202, out, cors)
            if not waitlist_allowed(ip):
                raise ApiError(429, "too many requests, try again later")
            agent = b.get("agent") is True
            if not b.get("website"):          # champ piège invisible : seuls les robots le remplissent
                poll = request_signup(b.get("email"), b.get("lang"), agent)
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
            print(f"erreur 500 POST {path} : {type(e).__name__}")       # sans le message : il pourrait citer l'e-mail
            return self._send(500, {"error": "internal error"}, cors)

    def _stripe_webhook(self):
        """Événements Stripe : pas de clé API, mais une signature HMAC vérifiée sur le corps brut."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= MAX_BODY_BYTES:
                raise ApiError(413, "body too large")
            payload = self.rfile.read(n)
            verify_stripe_signature(payload, self.headers.get("Stripe-Signature"))
            event = json.loads(payload)
            handle_stripe_event(event)
            return self._send(200, {"received": True})
        except ApiError as e:
            return self._send(e.status, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            print(f"erreur 500 POST /stripe/webhook : {type(e).__name__}")
            return self._send(500, {"error": "internal error"})       # Stripe réessaiera

    def _billing(self, method, path):
        """Paiement et portail, appelés depuis la page /billing du site avec la clé API du client."""
        origin = self.headers.get("Origin", "")
        cors = [("Vary", "Origin"), ("Cache-Control", "no-store")]
        if origin in WAITLIST_ORIGINS:
            cors += [("Access-Control-Allow-Origin", origin), ("Access-Control-Allow-Methods", "POST, OPTIONS"),
                     ("Access-Control-Allow-Headers", "Authorization, Content-Type"), ("Access-Control-Max-Age", "86400")]
        if method == "OPTIONS":
            return self._send(200, {}, cors)
        if method != "POST":
            return self._send(404, {"error": "unknown route"}, cors)
        c = authenticate(self.headers.get("Authorization"))
        if c is None:
            return self._send(401, {"error": "unauthorized"}, cors)
        try:
            if c["admin"]:
                raise ApiError(403, "admin keys are not billed")
            b = self._body()
            lang = "fr" if b.get("lang") == "fr" else "en"
            if path == "/billing/checkout":
                return self._send(200, create_checkout(c["name"], b.get("packs", 0), lang), cors)
            return self._send(200, create_portal(c["name"], lang), cors)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"erreur 500 POST {path} : {type(e).__name__}")
            return self._send(500, {"error": "internal error"}, cors)

    def _inference(self, method, path):
        """Passerelle OpenAI : /v1/models est public, /v1/chat/completions demande une clé Hangar.
        Rien du contenu n'est journalisé : seules des erreurs sans détail et des compteurs de tokens."""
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
                print(f"inférence : le fournisseur a répondu {e.code}")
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
                print("inférence : fournisseur injoignable")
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
                # Flux SSE relayé ligne à ligne ; le dernier bloc porte l'usage (stream_options.include_usage).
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
                    pass                        # client parti ou fournisseur coupé : on compte ce qui a été servi
                finally:
                    record_inference(c["name"], body["model"], used, prices)
                return
        except ApiError as e:
            return self._send(e.status, {"error": {"message": str(e), "code": e.status}}, cors)
        except Exception as e:  # noqa: BLE001
            print(f"erreur 500 {method} {path} : {type(e).__name__}")     # sans message : il pourrait citer le prompt
            return self._send(500, {"error": {"message": "internal error", "code": 500}}, cors)

    def _route(self, method):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == "/waitlist":
            return self._waitlist(method)
        if path in ("/signup", "/signup/confirm", "/signup/poll"):
            return self._signup(method, path)
        if path == "/stripe/webhook" and method == "POST":
            return self._stripe_webhook()
        if path in ("/billing/checkout", "/billing/portal"):
            return self._billing(method, path)
        if path.startswith("/v1/"):
            return self._inference(method, path)
        if path == "/health" and method in ("GET", "OPTIONS"):     # public : lu par la page de statut du site
            h = health()
            who = authenticate(self.headers.get("Authorization"))
            if not (who and who["admin"]):
                h = {"status": h["status"]}         # public : un seul mot. Le détail des contrôles demande une clé admin.
            return self._send(200 if method == "OPTIONS" or h["status"] == "ok" else 503, {} if method == "OPTIONS" else h,
                              [("Access-Control-Allow-Origin", "*"), ("Cache-Control", "no-store")])
        if DPA_PUBLISHED and path == "/dpa" and method in ("GET", "OPTIONS"):        # public : la version en vigueur et où la lire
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
                b = self._body()   # le client est celui de la clé : un champ "client" du corps est ignoré
                internet = b.get("internet", False)
                if not isinstance(internet, bool):     # "false" (texte) ouvrirait Internet par erreur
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
                try:
                    vm = create_vm(b.get("mem_mib", 1024), b.get("vcpus", DEFAULT_VCPUS), internet, c["name"],
                                   None if c["admin"] else c["max_vms"], lifetime, keep_awake)
                except ApiError:
                    raise                           # demande refusée (quota, taille) : l'API va bien
                except Exception:
                    HEALTH["boot_ok"] = False       # la VM n'a pas démarré : visible sur /health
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
            # Journalisé pour le diagnostic : ces messages viennent de l'hôte (Firecracker, ip, cryptsetup),
            # jamais des commandes ni des sorties du client.
            print(f"erreur 500 {method} {self.path.split('?', 1)[0]} : {type(e).__name__}: {e}")
            self._send(500, {"error": str(e)})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_DELETE(self):
        self._route("DELETE")

    def do_OPTIONS(self):
        self._route("OPTIONS")


def billing_setup():
    """Configure Stripe une fois la clé secrète dans /etc/hangar/api.env : retrouve les prix des deux produits,
    crée le webhook et la configuration du portail, et écrit les identifiants dans le fichier d'environnement.
    N'affiche aucun secret."""
    global STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PORTAL_CONFIG
    env = "/etc/hangar/api.env"
    conf = {}
    if os.path.exists(env):           # lu ici : le fichier ne se « source » pas (MAIL_FROM contient des espaces)
        with open(env) as f:
            conf = dict(l.split("=", 1) for l in f.read().splitlines() if "=" in l and not l.startswith("#"))
    STRIPE_SECRET_KEY = STRIPE_SECRET_KEY or conf.get("STRIPE_SECRET_KEY", "").strip()
    STRIPE_WEBHOOK_SECRET = STRIPE_WEBHOOK_SECRET or conf.get("STRIPE_WEBHOOK_SECRET", "").strip()
    STRIPE_PORTAL_CONFIG = STRIPE_PORTAL_CONFIG or conf.get("STRIPE_PORTAL_CONFIG", "").strip()
    if not STRIPE_SECRET_KEY:
        sys.exit("STRIPE_SECRET_KEY manquant (dans l'environnement ou /etc/hangar/api.env)")
    prices = stripe_call("GET", "/prices", {"active": True, "type": "recurring", "limit": 100,
                                             "expand": ["data.product"]})["data"]
    def find(name):
        m = [p for p in prices if (p.get("product") or {}).get("name") == name and p.get("currency") == "eur"]
        if len(m) != 1:
            sys.exit(f"produit « {name} » : {len(m)} prix mensuel en EUR trouvé(s), il en faut exactement un")
        return m[0]
    pro, pack = find("Hangar Pro"), find("Hangar +5 VMs")
    out = {"STRIPE_PRICE_PRO": pro["id"], "STRIPE_PRICE_PACK": pack["id"]}
    url = os.environ.get("PUBLIC_API_URL", "https://api.usehangar.ai") + "/stripe/webhook"
    hooks = stripe_call("GET", "/webhook_endpoints", {"limit": 100})["data"]
    if not STRIPE_WEBHOOK_SECRET or not any(h["url"] == url for h in hooks):
        for h in hooks:
            if h["url"] == url:          # secret perdu : on recrée le point d'entrée pour en obtenir un nouveau
                stripe_call("DELETE", f"/webhook_endpoints/{h['id']}")
        h = stripe_call("POST", "/webhook_endpoints", {"url": url, "api_version": "2024-06-20",
                        "description": "Hangar API: plan and VM quota", "enabled_events": [
                            "checkout.session.completed", "customer.subscription.created",
                            "customer.subscription.updated", "customer.subscription.deleted"]})
        out["STRIPE_WEBHOOK_SECRET"] = h["secret"]
    if not STRIPE_PORTAL_CONFIG:
        cfg = stripe_call("POST", "/billing_portal/configurations", {
            "business_profile": {"headline": "Hangar: manage your subscription",
                                 "privacy_policy_url": f"{SITE_URL}/privacy", "terms_of_service_url": f"{SITE_URL}/terms"},
            "default_return_url": f"{SITE_URL}/billing",
            "features": {"customer_update": {"enabled": True, "allowed_updates": ["email", "address", "tax_id"]},
                         "invoice_history": {"enabled": True}, "payment_method_update": {"enabled": True},
                         "subscription_cancel": {"enabled": True, "mode": "at_period_end"}}})
        out["STRIPE_PORTAL_CONFIG"] = cfg["id"]
    with open(env) as f:
        lines = [l for l in f.read().splitlines() if l.split("=", 1)[0] not in out]
    with open(env + ".tmp", "w") as f:
        f.write("\n".join(lines + [f"{k}={v}" for k, v in out.items()]) + "\n")
    os.chmod(env + ".tmp", 0o600)
    os.replace(env + ".tmp", env)
    print("Stripe configuré :", ", ".join(k for k in out), "écrits dans", env)
    print(f"Prix Pro {pro['id']}, pack {pack['id']}. Redémarrer hangar-api (sans VM en cours) pour les prendre en compte.")


def client_cli(argv):
    p = argparse.ArgumentParser(prog="microvm_api.py client", description="Gestion des clients et clés API")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="crée un client et affiche sa clé (une seule fois)")
    a.add_argument("name")
    a.add_argument("--max-vms", type=int, default=None, help=f"VM simultanées (défaut {DEFAULT_CLIENT_MAX_VMS})")
    a.add_argument("--admin", action="store_true", help="voit et gère toutes les VM, sans quota par client")
    sub.add_parser("list")
    q = sub.add_parser("quota", help="change le quota de VM simultanées")
    q.add_argument("name")
    q.add_argument("max_vms", type=int)
    for name, help_ in (("rotate", "remplace la clé (l'ancienne cesse de marcher)"), ("revoke", "désactive la clé")):
        sub.add_parser(name, help=help_).add_argument("name")
    args = p.parse_args(argv)
    try:
        if args.cmd == "add":
            print(add_client(args.name, args.max_vms, args.admin))
        elif args.cmd == "list":
            for c in list_clients():
                state = "révoqué" if c["revoked"] else "actif"
                quota = "admin" if c["admin"] else f"{c['max_vms']} VM"
                print(f"{c['name']:<24} {quota:<10} {state}")
        elif args.cmd == "quota":
            set_client_quota(args.name, args.max_vms)
        elif args.cmd == "rotate":
            print(rotate_client_key(args.name))
        elif args.cmd == "revoke":
            revoke_client(args.name)
    except ValueError as e:
        raise SystemExit(f"erreur : {e}") from None


def prepare_jailer_host():
    """Vérifie le jailer et active le contrôleur cpu pour le cgroup parent des VM (idempotent)."""
    if not os.access(JAILER_BIN, os.X_OK):
        raise SystemExit(f"MICROVM_JAILER=1 mais {JAILER_BIN} est absent (voir setup-host.sh)")
    os.makedirs(JAILER_CHROOT_BASE, exist_ok=True)
    parent = f"{CGROUP_ROOT}/{JAILER_PARENT_CGROUP}"
    if not os.path.exists(f"{CGROUP_ROOT}/cgroup.controllers"):
        raise SystemExit("cgroup v2 requis (Ubuntu 22.04+ : par défaut)")
    os.makedirs(parent, exist_ok=True)
    for d in (CGROUP_ROOT, parent):
        with open(f"{d}/cgroup.subtree_control", "w") as f:
            f.write("+cpu")


CORE_PATTERN_OFF = "|/bin/false"    # le noyau donne l'image mémoire à un programme qui la jette


def no_process_dump():
    """Rend ce processus non « dumpable » : aucun core dump, quel que soit le réglage de l'hôte. Les commandes
    des clients traversent la mémoire de l'API ; elles ne doivent pas pouvoir finir dans un rapport de plantage."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)      # PR_SET_DUMPABLE = 4
    except (OSError, AttributeError):
        pass    # hors Linux (tests)


def check_zdr_host(swaps=f"{PROC_ROOT}/swaps", core_pattern=f"{PROC_ROOT}/sys/kernel/core_pattern"):
    """Le swap de l'hôte pourrait recevoir la RAM des VM, en clair et hors de notre contrôle. De même pour un
    collecteur de plantages (apport, systemd-coredump) : quand core_pattern désigne un programme, le noyau lui
    envoie l'image mémoire même avec RLIMIT_CORE à 0."""
    pattern = _read(core_pattern).strip()
    if pattern.startswith("|") and pattern != CORE_PATTERN_OFF:
        raise SystemExit(f"ZDR : l'hôte envoie les images mémoire des plantages à un programme ({pattern.split()[0]}). "
                         "Relancer sudo ./setup-host.sh (désactive apport et règle kernel.core_pattern), "
                         "ou lancer avec MICROVM_ZDR=0 en développement.")
    with open(swaps) as f:
        active = [line.split()[0] for line in f.read().splitlines()[1:] if line.strip()]
    if active:
        raise SystemExit(f"ZDR : swap actif sur l'hôte ({', '.join(active)}). Le désactiver : sudo swapoff -a "
                         "(et le retirer de /etc/fstab), ou lancer avec MICROVM_ZDR=0 en développement.")


def cleanup_orphans():
    """Efface tout ce qu'une exécution précédente de l'API a pu laisser : processus Firecracker, volumes
    chiffrés, disques, taps, cgroups. Sans l'API qui les suivait, ces VM ne sont plus accessibles."""
    killed = []
    for pid in (d for d in os.listdir(PROC_ROOT) if d.isdigit()):
        try:
            with open(f"{PROC_ROOT}/{pid}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0")[0].decode(errors="replace")
            ours = argv0 in (FC_BIN, JAILER_BIN)
            if not ours and argv0 == "/" + os.path.basename(FC_BIN):
                # Firecracker sous jailer : pivot_root dans son propre espace de montage, /proc/<pid>/root
                # vaut « / » vu de l'hôte. Son cgroup, lui, le désigne sans ambiguïté.
                with open(f"{PROC_ROOT}/{pid}/cgroup") as f:
                    ours = f"/{JAILER_PARENT_CGROUP}/" in f.read()
            if ours:
                os.kill(int(pid), 9)
                killed.append(pid)
        except (OSError, ValueError):
            continue
    end = time.monotonic() + 5   # tant qu'un processus vit, il tient son volume chiffré ouvert
    while any(os.path.exists(f"{PROC_ROOT}/{p}") for p in killed) and time.monotonic() < end:
        time.sleep(0.05)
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
        print(f"Nettoyage au démarrage : {len(killed)} processus Firecracker arrêtés, {leftovers} restes effacés")


def main(argv):
    if argv[:1] == ["client"]:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        return client_cli(argv[1:])
    if os.geteuid() != 0:
        raise SystemExit("À lancer en root (tap, nftables)")
    if argv == ["billing", "setup"]:
        return billing_setup()
    os.makedirs(VMS_DIR, exist_ok=True)
    if argv[:1] == ["waitlist"]:    # inscrits à la liste d'attente ; « waitlist invite <email> [quota] » crée la clé
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        if argv[1:2] == ["invite"] and len(argv) in (3, 4):
            try:
                print(invite_waitlist(argv[2], int(argv[3]) if len(argv) == 4 else None))
            except (ValueError, ApiError) as e:
                raise SystemExit(f"erreur : {e}") from None
            return
        for w in list_waitlist():
            state = f"invité ({w['client']})" if w["invited"] else "en attente"
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(w['created']))}  {w['email']:<40} {w['plan'] or '':<10}"
                  f" {w['lang'] or '':<3} {state}  {w['company'] or ''}  {(w['usecase'] or '')[:80]}")
        return
    if argv[:1] == ["cleanup"]:     # ménage seul (ExecStopPost du service) : rien ne survit à l'API
        return cleanup_orphans()
    if ZDR:
        check_zdr_host()
        no_process_dump()
        print("ZDR actif : volume chiffré à clé éphémère par VM, pas de swap, pas de core dump")
    cleanup_orphans()
    if JAILER:
        prepare_jailer_host()
        print(f"Jailer actif : chroot {JAILER_CHROOT_BASE}, uid {JAILER_UID_BASE}+slot, "
              f"cgroup {CGROUP_ROOT}/{JAILER_PARENT_CGROUP}, {DEFAULT_VCPUS} vCPU par défaut")
    if not any(not c["revoked"] for c in list_clients()):
        print("ATTENTION : aucun client actif, toutes les requêtes seront refusées. "
              "Créer une clé : python3 microvm_api.py client add <nom>")
    threading.Thread(target=reaper, daemon=True).start()
    host, port = LISTEN.rsplit(":", 1)
    print(f"API micro VM sur http://{LISTEN}")
    server = ThreadingHTTPServer((host, int(port)), Handler)
    server.daemon_threads = True    # une requête en cours ne retarde pas l'arrêt

    def stop(*_):
        raise SystemExit(0)

    # systemd envoie SIGTERM. Sous jailer, les Firecracker sont hors du cgroup du service : sans cet
    # arrêt propre, ils survivraient à l'API avec leur volume déchiffré encore monté.
    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        n = destroy_all()
        cleanup_orphans()           # VM encore en création au moment de l'arrêt
        print(f"Arrêt : {n} VM détruites")


if __name__ == "__main__":
    main(sys.argv[1:])
