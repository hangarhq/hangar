#!/usr/bin/env bash
# Builds the micro VM base image: guest kernel + minimal Ubuntu rootfs (ext4).
# Usage: sudo ./build-images.sh
set -euo pipefail

WORKDIR="${WORKDIR:-/srv/microvm}"
SUITE="${SUITE:-noble}"                                   # Ubuntu 24.04
MIRROR="${MIRROR:-http://fr.archive.ubuntu.com/ubuntu}"   # French mirror
# Disk size of each VM. Sparse file: only what a VM writes takes up space on the host disk.
# 8 GB leaves room for Docker images.
ROOTFS_SIZE="${ROOTFS_SIZE:-8G}"
# VM DNS: defaults to the host's (at OVH, 213.186.33.99, operated in France; Quad9 is unreachable there),
# otherwise Quad9 (Swiss foundation).
GUEST_DNS="${GUEST_DNS:-$( (resolvectl status 2>/dev/null || true) | awk '/Current DNS Server/ && !d {print $4; d=1}')}"
GUEST_DNS="${GUEST_DNS:-9.9.9.9}"
IMG="$WORKDIR/images"
# Node.js LTS, from the official nodejs.org archive (verified against SHASUMS256.txt).
NODE_VERSION="${NODE_VERSION:-24.14.1}"

[ "$(id -u)" -eq 0 ] || { echo "Must be run as root (sudo)"; exit 1; }
mkdir -p "$IMG"

echo "== 1. Guest kernel"
# POC: we fetch the reference guest kernel published by the Firecracker project.
# For the sovereign version, build this kernel ourselves (config provided in the Firecracker repo,
# resources/guest_configs) and host it on our own infrastructure.
if [ ! -f "$IMG/vmlinux" ]; then
  ARCH="$(uname -m)"
  # The CI bucket does not have a kernel for every release (none for v1.16 to v1.18 as of December 2026):
  # walk back to the most recent version that publishes one. The 6.1 guest kernel remains compatible.
  CI_VERSION="$(curl -fsSL https://api.github.com/repos/firecracker-microvm/firecracker/releases/latest | jq -r .tag_name | sed -E 's/^(v[0-9]+\.[0-9]+).*/\1/')"
  MAJOR="${CI_VERSION%%.*}"; MINOR="${CI_VERSION#*.}"
  KEY=""
  for m in $(seq "$MINOR" -1 $((MINOR > 10 ? MINOR - 10 : 0))); do
    KEY="$(curl -fsSL "http://spec.ccfc.min.s3.amazonaws.com/?prefix=firecracker-ci/${MAJOR}.${m}/${ARCH}/vmlinux-&list-type=2" \
          | grep -oP "(?<=<Key>)(firecracker-ci/${MAJOR}.${m}/${ARCH}/vmlinux-[0-9]+\.[0-9]+\.[0-9]{1,3})(?=</Key>)" | sort -V | tail -1 || true)"
    [ -n "$KEY" ] && break
  done
  [ -n "$KEY" ] || { echo "Kernel not found, see Firecracker's docs/getting-started.md"; exit 1; }
  echo "Kernel: $KEY"
  curl -fsSL -o "$IMG/vmlinux" "https://s3.amazonaws.com/spec.ccfc.min/${KEY}"
fi

echo "== 2. Ubuntu ${SUITE} rootfs (debootstrap from ${MIRROR})"
ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT
debootstrap --variant=minbase --components=main,universe \
  --include=systemd-sysv,openssh-server,iproute2,ca-certificates,python3,python3-pip,python3-venv,curl,git,less,iptables,docker.io,docker-compose-v2,docker-buildx,build-essential,unzip,python3-setuptools \
  "$SUITE" "$ROOT" "$MIRROR"

# Node.js in /opt/node, symlinks in /usr/local/bin.
case "$(uname -m)" in x86_64) NODE_ARCH=linux-x64 ;; aarch64) NODE_ARCH=linux-arm64 ;; *) echo "Unsupported architecture"; exit 1 ;; esac
NODE_TGZ="node-v${NODE_VERSION}-${NODE_ARCH}.tar.xz"
curl -fsSL -o "$ROOT/tmp/$NODE_TGZ" "https://nodejs.org/dist/v${NODE_VERSION}/${NODE_TGZ}"
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" | grep " ${NODE_TGZ}\$" | (cd "$ROOT/tmp" && sha256sum -c -)
mkdir -p "$ROOT/opt/node"
tar -xJf "$ROOT/tmp/$NODE_TGZ" -C "$ROOT/opt/node" --strip-components=1 --no-same-owner
rm -f "$ROOT/tmp/$NODE_TGZ"
for b in node npm npx corepack; do ln -sf "/opt/node/bin/$b" "$ROOT/usr/local/bin/$b"; done
chroot "$ROOT" apt-get clean

# apt inside the VM: same repositories as the build, plus security updates.
cat > "$ROOT/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main universe
deb $MIRROR $SUITE-updates main universe
deb $MIRROR $SUITE-security main universe
EOF

# Docker. The guest kernel has no nftables: iptables must use the legacy backend, otherwise dockerd won't start.
chroot "$ROOT" update-alternatives --set iptables /usr/sbin/iptables-legacy >/dev/null
chroot "$ROOT" update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy >/dev/null
# Socket activation (first docker command): a VM that doesn't use Docker pays neither the daemon's
# startup time nor its memory.
chroot "$ROOT" systemctl disable docker.service containerd.service >/dev/null 2>&1 || true
chroot "$ROOT" systemctl enable docker.socket >/dev/null 2>&1

# systemd slice for customer commands (see AGENT_SCOPE in microvm_api.py): capped in process count
# and lower priority than sshd, so a fork bomb cannot cut off access to the VM.
cat > "$ROOT/etc/systemd/system/hangar-agent.slice" <<EOF
[Unit]
Description=Hangar customer commands
[Slice]
TasksMax=4096
CPUWeight=20
EOF

# Host SSH access
mkdir -p "$ROOT/root/.ssh"
cp "$WORKDIR/keys/id_ed25519.pub" "$ROOT/root/.ssh/authorized_keys"
chmod 700 "$ROOT/root/.ssh"; chmod 600 "$ROOT/root/.ssh/authorized_keys"
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin prohibit-password/' "$ROOT/etc/ssh/sshd_config"
echo "microvm" > "$ROOT/etc/hostname"
echo "nameserver ${GUEST_DNS}" > "$ROOT/etc/resolv.conf"
echo "VM DNS: ${GUEST_DNS}"

# Network: the IP is passed on the kernel command line (fcip=GUEST_IP,HOST_IP)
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

echo "== 3. ext4 image"
# Built alongside then renamed: the API can keep creating VMs from the old image in the meantime.
rm -f "$IMG/rootfs.ext4.new"
truncate -s "$ROOTFS_SIZE" "$IMG/rootfs.ext4.new"
mkfs.ext4 -q -d "$ROOT" -F "$IMG/rootfs.ext4.new"
mv -f "$IMG/rootfs.ext4.new" "$IMG/rootfs.ext4"

ls -lh "$IMG"
echo "Images ready. Next step: sudo python3 microvm_api.py"
