#!/usr/bin/env bash
# Construit l'image de base des micro VM : noyau invité + rootfs Ubuntu minimal (ext4).
# Usage : sudo ./build-images.sh
set -euo pipefail

WORKDIR="${WORKDIR:-/srv/microvm}"
SUITE="${SUITE:-noble}"                                   # Ubuntu 24.04
MIRROR="${MIRROR:-http://fr.archive.ubuntu.com/ubuntu}"   # miroir français
# Taille du disque de chaque VM. Fichier creux : seul ce qu'une VM écrit occupe le disque de l'hôte.
# 8 Go laissent la place à des images Docker.
ROOTFS_SIZE="${ROOTFS_SIZE:-8G}"
# DNS des VM : par défaut celui de l'hôte (chez OVH, 213.186.33.99, opéré en France ; Quad9 y est injoignable),
# sinon Quad9 (fondation suisse).
GUEST_DNS="${GUEST_DNS:-$( (resolvectl status 2>/dev/null || true) | awk '/Current DNS Server/ && !d {print $4; d=1}')}"
GUEST_DNS="${GUEST_DNS:-9.9.9.9}"
IMG="$WORKDIR/images"
# Node.js LTS, depuis l'archive officielle de nodejs.org (vérifiée par SHASUMS256.txt).
NODE_VERSION="${NODE_VERSION:-24.14.1}"

[ "$(id -u)" -eq 0 ] || { echo "À lancer en root (sudo)"; exit 1; }
mkdir -p "$IMG"

echo "== 1. Noyau invité"
# POC : on récupère le noyau invité de référence publié par le projet Firecracker.
# Pour la version souveraine, compiler ce noyau nous-mêmes (config fournie dans le dépôt Firecracker,
# resources/guest_configs) et l'héberger sur notre propre infra.
if [ ! -f "$IMG/vmlinux" ]; then
  ARCH="$(uname -m)"
  # Le bucket CI n'a pas de noyau pour chaque release (rien pour v1.16 à v1.18 en décembre 2026) :
  # on redescend jusqu'à la version la plus récente qui en publie un. Le noyau invité 6.1 reste compatible.
  CI_VERSION="$(curl -fsSL https://api.github.com/repos/firecracker-microvm/firecracker/releases/latest | jq -r .tag_name | sed -E 's/^(v[0-9]+\.[0-9]+).*/\1/')"
  MAJOR="${CI_VERSION%%.*}"; MINOR="${CI_VERSION#*.}"
  KEY=""
  for m in $(seq "$MINOR" -1 $((MINOR > 10 ? MINOR - 10 : 0))); do
    KEY="$(curl -fsSL "http://spec.ccfc.min.s3.amazonaws.com/?prefix=firecracker-ci/${MAJOR}.${m}/${ARCH}/vmlinux-&list-type=2" \
          | grep -oP "(?<=<Key>)(firecracker-ci/${MAJOR}.${m}/${ARCH}/vmlinux-[0-9]+\.[0-9]+\.[0-9]{1,3})(?=</Key>)" | sort -V | tail -1 || true)"
    [ -n "$KEY" ] && break
  done
  [ -n "$KEY" ] || { echo "Noyau introuvable, voir docs/getting-started.md de Firecracker"; exit 1; }
  echo "Noyau : $KEY"
  curl -fsSL -o "$IMG/vmlinux" "https://s3.amazonaws.com/spec.ccfc.min/${KEY}"
fi

echo "== 2. Rootfs Ubuntu ${SUITE} (debootstrap depuis ${MIRROR})"
ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT
debootstrap --variant=minbase --components=main,universe \
  --include=systemd-sysv,openssh-server,iproute2,ca-certificates,python3,python3-pip,python3-venv,curl,git,less,iptables,docker.io,docker-compose-v2,docker-buildx,build-essential,unzip,python3-setuptools \
  "$SUITE" "$ROOT" "$MIRROR"

# Node.js dans /opt/node, liens dans /usr/local/bin.
case "$(uname -m)" in x86_64) NODE_ARCH=linux-x64 ;; aarch64) NODE_ARCH=linux-arm64 ;; *) echo "Architecture non gérée"; exit 1 ;; esac
NODE_TGZ="node-v${NODE_VERSION}-${NODE_ARCH}.tar.xz"
curl -fsSL -o "$ROOT/tmp/$NODE_TGZ" "https://nodejs.org/dist/v${NODE_VERSION}/${NODE_TGZ}"
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" | grep " ${NODE_TGZ}\$" | (cd "$ROOT/tmp" && sha256sum -c -)
mkdir -p "$ROOT/opt/node"
tar -xJf "$ROOT/tmp/$NODE_TGZ" -C "$ROOT/opt/node" --strip-components=1 --no-same-owner
rm -f "$ROOT/tmp/$NODE_TGZ"
for b in node npm npx corepack; do ln -sf "/opt/node/bin/$b" "$ROOT/usr/local/bin/$b"; done
chroot "$ROOT" apt-get clean

# apt dans la VM : mêmes dépôts que la construction, plus les mises à jour de sécurité.
cat > "$ROOT/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main universe
deb $MIRROR $SUITE-updates main universe
deb $MIRROR $SUITE-security main universe
EOF

# Docker. Le noyau invité n'a pas nftables : iptables doit utiliser l'ancien moteur, sinon dockerd ne démarre pas.
chroot "$ROOT" update-alternatives --set iptables /usr/sbin/iptables-legacy >/dev/null
chroot "$ROOT" update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy >/dev/null
# Démarrage à la demande (première commande docker) : une VM qui n'utilise pas Docker ne paie ni le temps
# de démarrage ni la mémoire du démon.
chroot "$ROOT" systemctl disable docker.service containerd.service >/dev/null 2>&1 || true
chroot "$ROOT" systemctl enable docker.socket >/dev/null 2>&1

# Tranche systemd des commandes du client (voir AGENT_SCOPE dans microvm_api.py) : bornée en nombre de
# processus et moins prioritaire que sshd, pour qu'une fork bomb ne coupe pas l'accès à la VM.
cat > "$ROOT/etc/systemd/system/hangar-agent.slice" <<EOF
[Unit]
Description=Commandes du client Hangar
[Slice]
TasksMax=4096
CPUWeight=20
EOF

# Accès SSH de l'hôte
mkdir -p "$ROOT/root/.ssh"
cp "$WORKDIR/keys/id_ed25519.pub" "$ROOT/root/.ssh/authorized_keys"
chmod 700 "$ROOT/root/.ssh"; chmod 600 "$ROOT/root/.ssh/authorized_keys"
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin prohibit-password/' "$ROOT/etc/ssh/sshd_config"
echo "microvm" > "$ROOT/etc/hostname"
echo "nameserver ${GUEST_DNS}" > "$ROOT/etc/resolv.conf"
echo "DNS des VM : ${GUEST_DNS}"

# Réseau : l'IP est passée par la ligne de commande du noyau (fcip=IP_INVITE,IP_HOTE)
cat > "$ROOT/usr/local/sbin/fc-net" <<'EOF'
#!/bin/sh
ARG="$(tr ' ' '\n' < /proc/cmdline | grep '^fcip=' | cut -d= -f2)"
[ -n "$ARG" ] || exit 0
GUEST="${ARG%,*}"; GW="${ARG#*,}"
ip link set eth0 up
ip addr add "$GUEST/30" dev eth0
ip route add default via "$GW"
EOF
chmod +x "$ROOT/usr/local/sbin/fc-net"
cat > "$ROOT/etc/systemd/system/fc-net.service" <<'EOF'
[Unit]
Description=Configure eth0 from kernel cmdline
Before=ssh.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/fc-net
[Install]
WantedBy=multi-user.target
EOF
chroot "$ROOT" systemctl enable fc-net.service ssh.service
chroot "$ROOT" passwd -d root >/dev/null

echo "== 3. Image ext4"
# Construite à côté puis renommée : l'API peut continuer à créer des VM avec l'ancienne image pendant ce temps.
rm -f "$IMG/rootfs.ext4.new"
truncate -s "$ROOTFS_SIZE" "$IMG/rootfs.ext4.new"
mkfs.ext4 -q -d "$ROOT" -F "$IMG/rootfs.ext4.new"
mv -f "$IMG/rootfs.ext4.new" "$IMG/rootfs.ext4"

ls -lh "$IMG"
echo "Images prêtes. Étape suivante : sudo python3 microvm_api.py"
