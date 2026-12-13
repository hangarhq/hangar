# Hangar

[![MCP Registry](https://img.shields.io/badge/MCP_Registry-io.github.hangarhq%2Fhangar-blue)](https://registry.modelcontextprotocol.io/v0/servers/io.github.hangarhq%2Fhangar/versions/latest) [![npm downloads](https://img.shields.io/npm/dm/@gethangar/mcp?label=npm%20downloads)](https://www.npmjs.com/package/@gethangar/mcp)

Disposable Linux microVMs for coding agents, with zero data retention.

Hangar gives an AI agent (Claude Code, Cursor, anything that speaks MCP) its own machine to run code in. Each sandbox is a [Firecracker](https://firecracker-microvm.github.io/) microVM with its own kernel. When the VM is destroyed, nothing of what ran in it can be recovered, by us or by anyone holding the disks.

This repository is the whole thing: the control plane (one Python file, standard library only), the host setup scripts, the MCP server published as [`@gethangar/mcp`](https://www.npmjs.com/package/@gethangar/mcp), and the tests. A hosted version runs in France at [usehangar.ai](https://usehangar.ai), in open beta.

![Hangar in a terminal: guided setup, then Claude Code running a test suite in a microVM](demo/hangar-demo.gif)

Version française : [README.fr.md](README.fr.md). Code comments are in French.

## What a sandbox is

- Ubuntu 24.04, root, Python 3 with pip and venv, git, curl, build-essential (gcc, make), Node.js 24 LTS with npm, Docker with Compose and Buildx, 8 GB disk.
- 128 MiB to 8 GiB of memory, 0.5 to 4 vCPUs.
- Ready about 3 seconds after the API call.
- No network at all by default. Outbound internet is opt-in, at creation or later on a running VM. Nothing can connect in unless you open a preview URL to a port, VMs cannot reach each other or the host, and outbound port 25 is closed.
- Commands run in a bounded cgroup, so a fork bomb cannot lock you out of your own VM. A VM that stops answering is reported as such.
- Hibernated to disk after 10 minutes without a command, woken by the next one. Destroyed 30 minutes after creation unless given another timeout (`POST /vms/<id>/timeout`, up to 24 hours on paid plans).
- Preview URLs: `POST /vms/<id>/ports {"port": 5173}` returns `https://5173-<token>.vm.usehangar.ai`, a public HTTPS URL to that port of the VM (paid plans).

## Zero data retention

| What | How |
| --- | --- |
| Disk, hibernated memory, console | One dm-crypt volume per VM (AES-XTS, 512-bit key). The key is random, passed to the kernel over stdin, never written to disk and not kept by the API process. |
| Destroying a VM | Closes the volume, which drops the key. What is left on the drive is unreadable. |
| Swap and core dumps | The host has no swap. `core_pattern` discards dumps, the API process is not dumpable, and the service refuses to start otherwise. |
| Logs | Commands and their output are never logged. The API logs method, path and status. |
| Restart or crash | Every VM is destroyed on shutdown, and leftovers from a crash are wiped at the next start. |
| What is kept | Billing records: key name, VM id, memory, vCPUs, start, end, running time. |

Limits you should know about:

- While a VM runs, its memory is in clear on the host. A host administrator could read it. Confidential computing (SEV-SNP, TDX) is not used.
- A command can linger briefly in the memory of the API process after it ran.
- Nothing here has been audited by a third party.

## Measurements

One server: Ryzen 7 5800X (16 threads), 128 GB, Ubuntu 24.04, Firecracker 1.18, jailer and encryption on. 8 December 2026. Each VM has 1 GiB and 0.5 vCPU and ran a real session: clone a repository, build a virtualenv, `pip install`, run the test suite. Then 90 seconds idle with one small command every 30 seconds.

| VMs running | Host RAM used | Real RAM per VM (median) | Host CPU while idle | Wake from hibernation | Boot | API call to shell |
| --- | --- | --- | --- | --- | --- | --- |
| 50 | 15.7 GB | 314 MiB | 2.1% | 24 ms | 2.27 s | 2.89 s |
| 100 | 28.2 GB | 314 MiB | 4.1% | 24 ms | 2.27 s | 2.89 s |
| 150 | 40.7 GB | 314 MiB | 5.9% | 24 ms | 2.27 s | 2.90 s |
| 200 | 53.3 GB | 314 MiB | 7.7% | 25 ms | 2.27 s | 2.89 s |
| 250 | 65.8 GB | 314 MiB | 9.4% | 34 ms | 2.27 s | 2.90 s |

250 sessions out of 250 succeeded. No ballooning, no KSM, no memory overcommit. Resume from an in-memory pause takes about 1 ms. Not measured: CPU with 250 sessions running at the same instant, sessions that fill the VM's memory, and anything beyond 250 VMs. Reproduce with `bench_density.py`.

## Use the hosted version

You need an API key (`mvm_...`). Get a free one at [usehangar.ai](https://usehangar.ai): 20 VM hours a month during the beta. The quickest setup is the guided one:

```bash
npx @gethangar/mcp
```

Or add it to Claude Code by hand:

```bash
claude mcp add hangar -e HANGAR_API_KEY=mvm_... -- npx -y @gethangar/mcp
```

Or call the API directly:

```bash
curl -X POST https://api.usehangar.ai/vms -H "Authorization: Bearer $HANGAR_API_KEY" \
  -d '{"mem_mib": 2048, "vcpus": 1, "internet": true}'
curl -X POST https://api.usehangar.ai/vms/VM_ID/exec -H "Authorization: Bearer $HANGAR_API_KEY" \
  -d '{"cmd": "python3 -c \"print(6*7)\""}'
curl -X DELETE https://api.usehangar.ai/vms/VM_ID -H "Authorization: Bearer $HANGAR_API_KEY"
```

Full reference: [usehangar.ai/docs](https://usehangar.ai/docs).

## Run it yourself

Requirements: Linux x86_64 (Ubuntu 22.04 or 24.04) on bare metal or with nested virtualization (`/dev/kvm`), root access.

```bash
sudo ./setup-host.sh enp5s0          # outbound interface: ip route | grep default
sudo ./build-images.sh               # guest kernel and Ubuntu 24.04 root filesystem
sudo python3 microvm_api.py client add me --admin   # prints the key once
sudo systemctl start hangar-api      # installed by setup-host.sh, jailer and encryption on
HANGAR_URL=http://127.0.0.1:8080 HANGAR_API_KEY=mvm_... npx -y @gethangar/mcp
```

Settings live in `/etc/hangar/api.env`. Restarting the service destroys every running VM: that is the point.

`setup-host.sh` installs a pinned Firecracker release and checks its SHA-256, writes the nftables rules, turns swap and core dumps off, and installs the systemd unit. `Caddyfile` puts HTTPS in front of the API.

## What is in the repository

| Path | Role |
| --- | --- |
| `microvm_api.py` | The control plane: HTTP API, VM lifecycle, per-VM encryption, API keys and quotas, usage records, waitlist. Python standard library only. |
| `setup-host.sh`, `build-images.sh` | Host preparation and guest image build. |
| `npm/hangar-mcp/` | The MCP server, `@gethangar/mcp`. No dependencies. |
| `dashboard.html` | Operations dashboard served at `/dash`. Data requires an admin key. |
| `bench.sh`, `bench_density.py` | Benchmarks. |
| `tests/` | pytest suite on a simulated host: no root, no KVM. |

### Self-service signup

Off by default. When on, a visitor enters an email on the website (`POST /signup`), receives a link valid for one hour, and the site's `/key` page exchanges the token for a key (`POST /signup/confirm`), shown once. The account is named `free-<email>-<6 chars>` and is managed like any other (`client list | quota | rotate | revoke`).

To turn it on, set this in `/etc/hangar/api.env`, then `sudo systemctl restart hangar-api` (this destroys running VMs):

```
SIGNUP_OPEN=1
SMTP_HOST=...            # outgoing mail server (STARTTLS, port 587 by default: SMTP_PORT)
SMTP_USER=...
SMTP_PASS=...
MAIL_FROM=Hangar <hello@usehangar.ai>
SIGNUP_MAX_VMS=1         # VMs at once for a free account
SIGNUP_MAX_CLIENTS=100   # free accounts in total; beyond that, the site falls back to the waitlist
SIGNUP_INTERNET=1        # 0: free accounts cannot create VMs with internet access
SIGNUP_MAX_MEM_MIB=1024  # largest free VM (and SIGNUP_MAX_VCPUS=1)
SIGNUP_HOURS_MONTH=20    # VM hours per calendar month (UTC) for a free account; 0 = no limit
```

Safeguards: one account per email, 3 links per email per hour, 5 requests per IP per hour, token and key stored hashed. To close it, remove `SIGNUP_OPEN` and restart; the site goes back to the waitlist by itself. Once the month's hours are used, the API answers 402 to creations and commands and stops the account's VMs; `GET /me` shows `hours_left`.

## Tests

They run anywhere, macOS included: Firecracker is replaced by a fake server on a Unix socket, and `ip`, `nft`, `cp`, `cryptsetup` and `ssh` are intercepted.

```bash
python3 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/pytest -q
```

## Known limits

- One server, one region. A VM does not survive a restart of the API.
- No per-cgroup memory limit and no ballooning yet.
- The base disk is copied in full at each creation (about 0.8 s). Copy-on-write snapshots are next.
- No global disk quota.
- The guest kernel is the reference build published by the Firecracker project, not one we compile.
- No inbound SSH, no GPU, no nested virtualization.
- TLS certificates come from Let's Encrypt and the website is hosted on Vercel, both US services. The sandboxes and the API run on a server in France.

## License

MIT. See [LICENSE](LICENSE).
