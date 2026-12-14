#!/usr/bin/env bash
# Prépare un hôte Linux (Ubuntu 22.04/24.04, x86_64) pour faire tourner des micro VM Firecracker.
# Usage : sudo ./setup-host.sh <interface_sortante>   (ex. sudo ./setup-host.sh enp5s0)
set -euo pipefail

UPLINK="${1:?Indique l interface reseau sortante, ex. enp5s0 (voir: ip route | grep default)}"
WORKDIR="${WORKDIR:-/srv/microvm}"
ARCH="$(uname -m)"

[ "$(id -u)" -eq 0 ] || { echo "À lancer en root (sudo)"; exit 1; }
[ "$ARCH" = "x86_64" ] || { echo "Ce script vise x86_64"; exit 1; }

echo "== 1. Vérification KVM"
if [ ! -e /dev/kvm ]; then
  echo "/dev/kvm absent : active la virtualisation (SVM/VT-x) dans le BIOS, puis modprobe kvm_amd ou kvm_intel."
  exit 1
fi

echo "== 2. Paquets"
apt-get update -y
apt-get install -y curl jq debootstrap e2fsprogs nftables iproute2 openssh-client python3 python3-venv cryptsetup

mkdir -p "$WORKDIR"/{bin,images,vms,keys}

echo "== 3. Firecracker (binaire officiel, open source Apache 2.0)"
# Version figée : celle qui a été validée sur le serveur. « latest » changerait le binaire sans prévenir.
TAG="${FC_VERSION:-v1.18.0}"
if [ ! -x "$WORKDIR/bin/firecracker" ]; then
  TMP="$(mktemp -d)"
  REL="https://github.com/firecracker-microvm/firecracker/releases/download/${TAG}"
  curl -fsSL -o "$TMP/firecracker-${TAG}-${ARCH}.tgz" "$REL/firecracker-${TAG}-${ARCH}.tgz"
  curl -fsSL -o "$TMP/sha256.txt" "$REL/firecracker-${TAG}-${ARCH}.tgz.sha256.txt"
  # Empreinte publiée avec la release : un téléchargement corrompu ou altéré arrête l'installation.
  (cd "$TMP" && sha256sum -c sha256.txt) || { echo "Empreinte SHA-256 de Firecracker incorrecte"; exit 1; }
  tar -xzf "$TMP/firecracker-${TAG}-${ARCH}.tgz" -C "$TMP"
  install -m 0755 "$TMP/release-${TAG}-${ARCH}/firecracker-${TAG}-${ARCH}" "$WORKDIR/bin/firecracker"
  install -m 0755 "$TMP/release-${TAG}-${ARCH}/jailer-${TAG}-${ARCH}" "$WORKDIR/bin/jailer"
  rm -rf "$TMP"
fi
"$WORKDIR/bin/firecracker" --version

echo "== 4. Clé SSH hôte -> micro VM"
[ -f "$WORKDIR/keys/id_ed25519" ] || ssh-keygen -t ed25519 -N "" -f "$WORKDIR/keys/id_ed25519" -C microvm-host

echo "== 5. Réseau : forwarding + nftables (sortie Internet coupée par défaut)"
sysctl -w net.ipv4.ip_forward=1 >/dev/null
echo "net.ipv4.ip_forward=1" > /etc/sysctl.d/99-microvm.conf

# Règles dans un fichier : rechargées à chaque démarrage du service hangar-api (survivent au reboot).
# La déclaration vide puis la suppression rendent le fichier rejouable sans erreur.
mkdir -p /etc/hangar
cat > /etc/hangar/nftables.nft <<EOF
table inet microvm
delete table inet microvm
table inet microvm {
  set allowed_ifaces { type ifname; }
  # Une VM ne parle jamais à l'hôte lui-même (SSH, API, autres services) : seules passent les
  # réponses aux connexions que l'hôte a ouvertes vers elle (le SSH de l'exec).
  chain input {
    type filter hook input priority 0; policy accept;
    iifname "fc-*" ct state established,related accept
    iifname "fc-*" drop
  }
  chain forward {
    type filter hook forward priority 0; policy accept;
    iifname "fc-*" ct state established,related accept
    oifname "fc-*" ct state established,related accept
    # Pas d'envoi de courrier direct depuis une VM : un seul client spammeur ferait bloquer l'IP du serveur.
    iifname "fc-*" tcp dport 25 drop
    iifname @allowed_ifaces oifname "$UPLINK" accept
    iifname "fc-*" drop
    oifname "fc-*" drop
  }
  chain postrouting {
    type nat hook postrouting priority 100; policy accept;
    ip saddr 10.200.0.0/16 oifname "$UPLINK" masquerade
  }
}
EOF
nft -f /etc/hangar/nftables.nft
echo "Règles nftables chargées (table inet microvm, /etc/hangar/nftables.nft)."

echo "== 6. Zéro rétention (ZDR) : pas de swap, pas d'image mémoire"
# La RAM des VM ne doit jamais être écrite en clair hors de leur volume chiffré : le swap est coupé.
swapoff -a
sed -i -E 's@^([^#].*[[:space:]]swap[[:space:]].*)$@# désactivé pour le ZDR (micro VM) : \1@' /etc/fstab
echo "Swap désactivé (et retiré de /etc/fstab)."
# Même raison pour les rapports de plantage : apport copierait dans /var/crash la mémoire d'un processus
# planté (celle de l'API contient des commandes de clients, celle de Firecracker la RAM d'une VM).
systemctl disable --now apport.service >/dev/null 2>&1 || true
echo 'kernel.core_pattern=|/bin/false' > /etc/sysctl.d/99-hangar-zdr.conf
sysctl -q -p /etc/sysctl.d/99-hangar-zdr.conf
echo "Rapports de plantage désactivés (kernel.core_pattern)."

echo "== 7. Service hangar-api (systemd)"
SRC="$(cd "$(dirname "$0")" && pwd)"
# Réglages du service ; le fichier n'est créé qu'une fois pour ne pas écraser des modifications locales.
[ -f /etc/hangar/api.env ] || cat > /etc/hangar/api.env <<EOF
WORKDIR=$WORKDIR
MICROVM_JAILER=1
MICROVM_ZDR=1
MICROVM_LISTEN=127.0.0.1:8080
EOF
cat > /etc/systemd/system/hangar-api.service <<EOF
[Unit]
Description=Hangar : API des micro VM
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/hangar/api.env
Environment=PYTHONUNBUFFERED=1
ExecStartPre=/usr/sbin/nft -f /etc/hangar/nftables.nft
ExecStart=/usr/bin/python3 $SRC/microvm_api.py
# Quoi qu'il arrive à l'API (arrêt, plantage, kill), aucune VM ne lui survit.
ExecStopPost=/usr/bin/python3 $SRC/microvm_api.py cleanup
Restart=on-failure
RestartSec=2
LimitCORE=0
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
EOF
# Avec le ZDR, redémarrer l'API efface toutes les VM : les mises à jour automatiques (needrestart)
# ne doivent jamais la relancer d'elles-mêmes. Un redémarrage reste possible à la main.
mkdir -p /etc/needrestart/conf.d
cat > /etc/needrestart/conf.d/hangar.conf <<'EOF'
$nrconf{override_rc}{qr(^hangar-api\.service$)} = 0;
EOF
systemctl daemon-reload
systemctl enable hangar-api.service >/dev/null
echo "Service hangar-api installé (réglages : /etc/hangar/api.env). Démarrage : sudo systemctl start hangar-api"

echo "== 8. SSH de l'hôte : clé uniquement, jamais en root"
# Le fichier 10- passe avant 50-cloud-init.conf, qui autorise les mots de passe sur les images cloud.
if [ -s "${SUDO_USER:+/home/$SUDO_USER}/.ssh/authorized_keys" ]; then
  printf "%s\n" "# Hangar : connexion uniquement par clé, jamais en root." "PasswordAuthentication no" \
    "KbdInteractiveAuthentication no" "PermitRootLogin no" > /etc/ssh/sshd_config.d/10-hangar.conf
  sshd -t && systemctl reload ssh
else
  echo "Aucune clé SSH autorisée pour ${SUDO_USER:-cet utilisateur} : mots de passe laissés actifs pour ne pas bloquer l'accès."
fi

echo
echo "Hôte prêt. Étape suivante : sudo ./build-images.sh"
