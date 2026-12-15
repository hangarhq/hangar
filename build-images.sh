#!/usr/bin/env bash
# Builds the micro VM images: guest kernel + Ubuntu rootfs (ext4).
# Usage: sudo ./build-images.sh                  -> images/rootfs.ext4 (base image)
#        sudo IMAGE=desktop ./build-images.sh    -> images/rootfs-desktop.ext4 (base + XFCE desktop, noVNC,
#                                                   Chromium, code-server; started on demand by hangar-desktop)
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
IMAGE="${IMAGE:-base}"
case "$IMAGE" in base) OUT="rootfs.ext4" ;; desktop) OUT="rootfs-desktop.ext4" ;; *) echo "IMAGE: base or desktop"; exit 1 ;; esac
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
cleanup() {
  mountpoint -q "$ROOT/proc" && umount -l "$ROOT/proc"
  # Never delete through a mount point that is still attached.
  if grep -q " $ROOT/" /proc/mounts; then echo "mounts left under $ROOT: not removed" >&2; else rm -rf "${ROOT:?}"; fi
}
trap cleanup EXIT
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

if [ "$IMAGE" = desktop ]; then
  echo "== 2b. Desktop: XFCE, TigerVNC, noVNC, Chromium, code-server"
  mount -t proc proc "$ROOT/proc"
  chroot "$ROOT" apt-get update -q
  chroot "$ROOT" env DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
    xfce4-session xfwm4 xfce4-panel xfdesktop4 xfce4-terminal xfce4-settings thunar dbus-x11 \
    tigervnc-standalone-server novnc python3-websockify scrot x11-xserver-utils xdg-utils \
    fonts-dejavu-core fonts-liberation fonts-noto-color-emoji
  # Chromium: Playwright's build (Ubuntu only ships a snap, which cannot run here). Shared with agents'
  # Playwright through PLAYWRIGHT_BROWSERS_PATH.
  echo "PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright" >> "$ROOT/etc/environment"
  chroot "$ROOT" env HOME=/root PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright DEBIAN_FRONTEND=noninteractive \
    npx -y playwright@latest install --with-deps chromium
  cat > "$ROOT/usr/local/bin/chromium" <<'EOF'
#!/bin/sh
# The VM is the sandbox: Chromium's own sandbox needs user namespaces the guest does not provide.
exec "$(ls -d /opt/ms-playwright/chromium-*/chrome-linux*/chrome | sort -V | tail -1)" \
  --no-sandbox --test-type --no-first-run --disable-dev-shm-usage "$@"
EOF
  chmod +x "$ROOT/usr/local/bin/chromium"
  chroot "$ROOT" update-alternatives --install /usr/bin/x-www-browser x-www-browser /usr/local/bin/chromium 200
  cat > "$ROOT/usr/share/applications/chromium.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Chromium
Exec=/usr/local/bin/chromium %U
Icon=web-browser
Categories=Network;WebBrowser;
MimeType=text/html;x-scheme-handler/http;x-scheme-handler/https;
EOF
  # code-server (VS Code in the browser), latest release, from the official GitHub releases.
  case "$(uname -m)" in x86_64) DEB_ARCH=amd64 ;; aarch64) DEB_ARCH=arm64 ;; esac
  CS_VERSION="$(curl -fsSL https://api.github.com/repos/coder/code-server/releases/latest | jq -r .tag_name | sed 's/^v//')"
  curl -fsSL -o "$ROOT/tmp/code-server.deb" \
    "https://github.com/coder/code-server/releases/download/v${CS_VERSION}/code-server_${CS_VERSION}_${DEB_ARCH}.deb"
  chroot "$ROOT" dpkg -i /tmp/code-server.deb >/dev/null
  rm -f "${ROOT:?}/tmp/code-server.deb"
  echo "code-server $CS_VERSION"
  # noVNC: opening the preview URL connects straight away, the desktop follows the browser window size.
  mkdir -p "$ROOT/opt/hangar"
  cp -rL "$ROOT/usr/share/novnc" "$ROOT/opt/hangar/novnc"
  cat > "$ROOT/opt/hangar/novnc/index.html" <<'EOF'
<!doctype html><meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=true&resize=remote&reconnect=true&path=websockify"><title>Hangar desktop</title>
EOF
  # Services, not enabled: a VM that does not use its desktop pays nothing for it.
  cat > "$ROOT/etc/systemd/system/hangar-vnc.service" <<'EOF'
[Unit]
Description=Hangar desktop: X server (TigerVNC, local only)
[Service]
ExecStart=/usr/bin/Xtigervnc :1 -rfbport 5901 -localhost -SecurityTypes None -geometry 1440x900 -depth 24 -AlwaysShared -AcceptSetDesktopSize
EOF
  cat > "$ROOT/etc/systemd/system/hangar-session.service" <<'EOF'
[Unit]
Description=Hangar desktop: XFCE session
Requires=hangar-vnc.service
After=hangar-vnc.service
[Service]
Environment=DISPLAY=:1 HOME=/root XDG_RUNTIME_DIR=/run/user/0
ExecStartPre=/bin/mkdir -p -m 700 /run/user/0
ExecStartPre=/bin/sh -c 'for i in $(seq 100); do [ -e /tmp/.X11-unix/X1 ] && exit 0; sleep 0.1; done; exit 1'
ExecStart=/usr/bin/dbus-launch --exit-with-session /usr/bin/startxfce4
EOF
  cat > "$ROOT/etc/systemd/system/hangar-novnc.service" <<'EOF'
[Unit]
Description=Hangar desktop: noVNC on port 6080
After=hangar-vnc.service
[Service]
ExecStart=/usr/bin/websockify --web /opt/hangar/novnc 0.0.0.0:6080 localhost:5901
EOF
  cat > "$ROOT/etc/systemd/system/hangar-ide.service" <<'EOF'
[Unit]
Description=Hangar IDE: code-server on port 8080
[Service]
Environment=HOME=/root
ExecStart=/usr/bin/code-server --bind-addr 0.0.0.0:8080 --auth none --disable-telemetry --disable-update-check /root
EOF
  cat > "$ROOT/usr/local/bin/hangar-desktop" <<'EOF'
#!/bin/sh
# hangar-desktop start|stop|screenshot (called by the Hangar API, also usable from inside the VM)
case "$1" in
  start)
    systemctl start hangar-vnc hangar-session hangar-novnc hangar-ide
    for i in $(seq 150); do
      ss -ltn | grep -q ':6080 ' && ss -ltn | grep -q ':8080 ' && [ -e /tmp/.X11-unix/X1 ] && exit 0
      sleep 0.2
    done
    echo "the desktop services did not come up" >&2
    systemctl --no-pager --lines=5 status hangar-vnc hangar-session hangar-novnc hangar-ide >&2
    exit 1 ;;
  stop)
    systemctl stop hangar-ide hangar-novnc hangar-session hangar-vnc ;;
  screenshot)
    [ -e /tmp/.X11-unix/X1 ] || { echo "the desktop is not started" >&2; exit 1; }
    f=/tmp/.hangar-screenshot.jpg
    DISPLAY=:1 scrot -o -q 70 "$f" && base64 -w0 "$f"; s=$?; rm -f /tmp/.hangar-screenshot.jpg; exit $s ;;
  *)
    echo "usage: hangar-desktop start|stop|screenshot" >&2; exit 2 ;;
esac
EOF
  chmod +x "$ROOT/usr/local/bin/hangar-desktop"
  chroot "$ROOT" apt-get clean
  find "${ROOT:?}/var/lib/apt/lists" -type f -delete
  umount -l "$ROOT/proc"
fi

echo "== 3. ext4 image ($OUT)"
# Built alongside then renamed: the API can keep creating VMs from the old image in the meantime.
rm -f "${IMG:?}/${OUT:?}.new"
truncate -s "$ROOTFS_SIZE" "$IMG/$OUT.new"
mkfs.ext4 -q -d "$ROOT" -F "$IMG/$OUT.new"
mv -f "$IMG/$OUT.new" "$IMG/$OUT"

ls -lh "$IMG"
echo "Images ready. Next step: sudo python3 microvm_api.py"
