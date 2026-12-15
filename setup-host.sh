#!/usr/bin/env bash
# Prepares a Linux host (Ubuntu 22.04/24.04, x86_64) to run Firecracker micro VMs.
# Usage: sudo ./setup-host.sh <uplink_interface>   (e.g. sudo ./setup-host.sh enp5s0)
set -euo pipefail

UPLINK="${1:?Give the outbound network interface, e.g. enp5s0 (see: ip route | grep default)}"
WORKDIR="${WORKDIR:-/srv/microvm}"
ARCH="$(uname -m)"

[ "$(id -u)" -eq 0 ] || { echo "Must be run as root (sudo)"; exit 1; }
[ "$ARCH" = "x86_64" ] || { echo "This script targets x86_64"; exit 1; }

echo "== 1. KVM check"
if [ ! -e /dev/kvm ]; then
  echo "/dev/kvm missing: enable virtualization (SVM/VT-x) in the BIOS, then modprobe kvm_amd or kvm_intel."
  exit 1
fi

echo "== 2. Packages"
apt-get update -y
apt-get install -y curl jq debootstrap e2fsprogs nftables iproute2 openssh-client python3 python3-venv cryptsetup

mkdir -p "$WORKDIR"/{bin,images,vms,keys}

echo "== 3. Firecracker (official binary, open source Apache 2.0)"
# Pinned version: the one validated on the server. "latest" would change the binary without warning.
TAG="${FC_VERSION:-v1.18.0}"
if [ ! -x "$WORKDIR/bin/firecracker" ]; then
  TMP="$(mktemp -d)"
  REL="https://github.com/firecracker-microvm/firecracker/releases/download/${TAG}"
  curl -fsSL -o "$TMP/firecracker-${TAG}-${ARCH}.tgz" "$REL/firecracker-${TAG}-${ARCH}.tgz"
  curl -fsSL -o "$TMP/sha256.txt" "$REL/firecracker-${TAG}-${ARCH}.tgz.sha256.txt"
  # Checksum published with the release: a corrupted or tampered download stops the install.
  (cd "$TMP" && sha256sum -c sha256.txt) || { echo "Firecracker SHA-256 checksum mismatch"; exit 1; }
  tar -xzf "$TMP/firecracker-${TAG}-${ARCH}.tgz" -C "$TMP"
  install -m 0755 "$TMP/release-${TAG}-${ARCH}/firecracker-${TAG}-${ARCH}" "$WORKDIR/bin/firecracker"
  install -m 0755 "$TMP/release-${TAG}-${ARCH}/jailer-${TAG}-${ARCH}" "$WORKDIR/bin/jailer"
  rm -rf "$TMP"
fi
"$WORKDIR/bin/firecracker" --version

echo "== 4. Host -> micro VM SSH key"
[ -f "$WORKDIR/keys/id_ed25519" ] || ssh-keygen -t ed25519 -N "" -f "$WORKDIR/keys/id_ed25519" -C microvm-host

echo "== 5. Network: forwarding + nftables (Internet egress blocked by default)"
sysctl -w net.ipv4.ip_forward=1 >/dev/null
echo "net.ipv4.ip_forward=1" > /etc/sysctl.d/99-microvm.conf

# Rules live in a file: reloaded every time the hangar-api service starts (they survive a reboot).
# The empty declaration followed by the delete makes the file safe to replay.
mkdir -p /etc/hangar
cat > /etc/hangar/nftables.nft <<EOF
table inet microvm
delete table inet microvm
table inet microvm {
  set allowed_ifaces { type ifname; }
  # A VM never talks to the host itself (SSH, API, other services): only replies to connections
  # the host opened to it (the exec SSH) get through.
  chain input {
    type filter hook input priority 0; policy accept;
    iifname "fc-*" ct state established,related accept
    iifname "fc-*" drop
  }
  chain forward {
    type filter hook forward priority 0; policy accept;
    iifname "fc-*" ct state established,related accept
    oifname "fc-*" ct state established,related accept
    # No direct mail sending from a VM: a single spamming customer would get the server's IP blocklisted.
    iifname "fc-*" tcp dport 25 drop
    iifname @allowed_ifaces oifname "$UPLINK" accept
    # Explicit reject rather than silence: without internet, pip or curl fail at once instead of waiting
    # for a DNS timeout.
    iifname "fc-*" reject with icmpx type admin-prohibited
    oifname "fc-*" drop
  }
  chain postrouting {
    type nat hook postrouting priority 100; policy accept;
    ip saddr 10.200.0.0/16 oifname "$UPLINK" masquerade
  }
}
EOF
nft -f /etc/hangar/nftables.nft
echo "nftables rules loaded (table inet microvm, /etc/hangar/nftables.nft)."

echo "== 6. Zero data retention (ZDR): no swap, no memory dumps"
# VM RAM must never be written in clear outside its encrypted volume: swap is turned off.
swapoff -a
sed -i -E 's@^([^#].*[[:space:]]swap[[:space:]].*)$@# disabled for ZDR (micro VMs): \1@' /etc/fstab
echo "Swap disabled (and removed from /etc/fstab)."
# Same reason for crash reports: apport would copy a crashed process's memory to /var/crash
# (the API's holds customer commands, Firecracker's holds a VM's RAM).
systemctl disable --now apport.service >/dev/null 2>&1 || true
echo 'kernel.core_pattern=|/bin/false' > /etc/sysctl.d/99-hangar-zdr.conf
sysctl -q -p /etc/sysctl.d/99-hangar-zdr.conf
echo "Crash reports disabled (kernel.core_pattern)."

echo "== 7. hangar-api service (systemd)"
SRC="$(cd "$(dirname "$0")" && pwd)"
# Service settings; the file is only created once so local changes are not overwritten.
[ -f /etc/hangar/api.env ] || cat > /etc/hangar/api.env <<EOF
WORKDIR=$WORKDIR
MICROVM_JAILER=1
MICROVM_ZDR=1
MICROVM_LISTEN=127.0.0.1:8080
EOF
cat > /etc/systemd/system/hangar-api.service <<EOF
[Unit]
Description=Hangar: micro VM API
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/hangar/api.env
Environment=PYTHONUNBUFFERED=1
ExecStartPre=/usr/sbin/nft -f /etc/hangar/nftables.nft
ExecStart=/usr/bin/python3 $SRC/microvm_api.py
# Whatever happens to the API (stop, crash, kill), no VM outlives it.
ExecStopPost=/usr/bin/python3 $SRC/microvm_api.py cleanup
Restart=on-failure
RestartSec=2
LimitCORE=0
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
EOF
# With ZDR, restarting the API wipes every VM: automatic updates (needrestart) must never
# restart it on their own. A manual restart is still possible.
mkdir -p /etc/needrestart/conf.d
cat > /etc/needrestart/conf.d/hangar.conf <<'EOF'
$nrconf{override_rc}{qr(^hangar-api\.service$)} = 0;
EOF
systemctl daemon-reload
systemctl enable hangar-api.service >/dev/null
echo "hangar-api service installed (settings: /etc/hangar/api.env). Start it with: sudo systemctl start hangar-api"

echo "== 8. Host SSH: key only, never as root"
# The 10- file is read before 50-cloud-init.conf, which allows passwords on cloud images.
if [ -s "${SUDO_USER:+/home/$SUDO_USER}/.ssh/authorized_keys" ]; then
  printf "%s\n" "# Hangar: key-based login only, never as root." "PasswordAuthentication no" \
    "KbdInteractiveAuthentication no" "PermitRootLogin no" > /etc/ssh/sshd_config.d/10-hangar.conf
  sshd -t && systemctl reload ssh
else
  echo "No authorized SSH key for ${SUDO_USER:-this user}: passwords left enabled so access is not locked out."
fi

echo
echo "Host ready. Next step: sudo ./build-images.sh"
