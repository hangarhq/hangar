# @gethangar/mcp

Disposable Linux microVMs, hosted in Europe 🇪🇺 (servers in France), for your coding agent. The agent runs its code there instead of on your machine: each VM is isolated, ready in about 3 seconds, and nothing is kept once it is destroyed (zero data retention).

You need a Hangar API key (`mvm_...`). No key yet? Install it without one and ask your agent to sign you up: it calls the `signup` tool with your email, you click the link Hangar sends, and the key comes straight back to the agent.

```bash
claude mcp add hangar -- npx -y @gethangar/mcp
```

## Guided setup

Run it in a terminal:

```bash
npx @gethangar/mcp
```

It checks your key, lets you pick the client (Claude Code, Cursor, Claude Desktop), the tools your agent may use, the default VM size and whether new VMs get internet access, then writes the configuration once you confirm. It can finish with a test flight: a real VM created, used and destroyed in about 5 seconds.

## Manual install

**Claude Code**

```bash
claude mcp add hangar -e HANGAR_API_KEY=mvm_your_key -- npx -y @gethangar/mcp
```

**Cursor, Claude Desktop, Le Chat and other MCP clients**: in the MCP servers configuration.

```json
{
  "mcpServers": {
    "hangar": {
      "command": "npx",
      "args": ["-y", "@gethangar/mcp"],
      "env": { "HANGAR_API_KEY": "mvm_your_key" }
    }
  }
}
```

Node.js 18 or later is required. The package has no dependencies.

Started by an MCP client, the package is the server. Started by hand in a terminal, it is the guided setup.

## Try it

Ask your agent, for example:

> Create a Hangar VM with internet access, clone https://github.com/pallets/click, run the tests and tell me how many pass. Destroy the VM when you are done.

## Tools

| Tool | What it does |
| --- | --- |
| `signup` | Gets a free API key: you give your email, click the link, and the key comes back to the agent. Only needed without `HANGAR_API_KEY`. |
| `upgrade` | Returns a Stripe link for the paid plan (you pay in your browser), or with `check: true` reads the current plan. |
| `create_vm` | Creates an Ubuntu 24.04 VM (root, Python 3 with pip, git, curl, Docker with Compose, 8 GB disk). Options: `mem_mib` (128 to 8192, default 1024), `vcpus` (0.5 to 4, default 0.5), `internet` (default `false`). |
| `run_command` | Runs a shell command and returns `exit_code`, `stdout`, `stderr`, plus a `hint` when it failed because the VM has no internet access. |
| `write_file` | Writes a text file in the VM (up to about 500 KB). |
| `set_internet` | Opens or cuts internet access on a live VM. |
| `expose_port` | Public HTTPS URL to a port of the VM, to show a web app or an API (paid plans). |
| `open_desktop` | For a VM created with `image: "desktop"`: starts its graphical desktop (XFCE, Chromium) and VS Code in the browser, and returns their URLs (paid plans). |
| `screenshot` | Screenshot of that desktop, as the user sees it, so the agent can check a UI. |
| `keep_awake` | Stops a VM from hibernating when no call reaches it, for a long job or an agent running inside (paid plans). Also an option of `create_vm`. |
| `set_timeout` | Extends (or shortens) the life of a VM: up to 24 hours on paid plans. |
| `upgrade_plan` | Returns the payment link to upgrade the key to Pro, for a person to open; or the billing portal link. |
| `list_vms` | Lists your current VMs, with the time each one has left. |
| `destroy_vm` | Destroys a VM and erases its disk and memory. |

## Good to know

- **Lifetime**: a VM hibernates after 10 minutes without a command (it wakes up by itself on the next one), unless it was created with `keep_awake` or switched with the `keep_awake` tool (paid plans) and is destroyed 30 minutes after creation, unless you set another timeout at creation or later with `set_timeout` (up to 24 hours on paid plans).
- **Internet**: off by default. With `internet: true`, the VM can make outbound connections (pip, git, curl) but nothing can connect to it.
- **Docker**: installed in every VM, it starts on the first `docker` command. To pull an image, create the VM with `internet: true`. Running containers survive hibernation.
- **Quota**: each key has a maximum number of simultaneous VMs. Destroy the ones you no longer need.
- **Data**: the disk and memory of each VM are encrypted with a key that only exists while the VM does. Hangar logs neither your commands nor their output. Only usage is recorded (size and duration of VMs).
- **What the package sends**: only your tool calls, over HTTPS, to `api.usehangar.ai`. The server writes nothing to your machine. The guided setup writes one thing, after you confirm: the Hangar entry in your MCP client's configuration (a backup of the file is kept next to it).

## Environment variables

| Variable | Role |
| --- | --- |
| `HANGAR_API_KEY` | Your API key. Without it, only `signup` works until the agent has signed you up. |
| `HANGAR_URL` | API address, if you host Hangar yourself. Default: `https://api.usehangar.ai`. |
| `HANGAR_TOOLS` | Comma-separated list of the tools to expose, for example `create_vm,run_command,destroy_vm`. Default: all. |
| `HANGAR_DEFAULT_MEM_MIB` | Memory of a new VM when the agent does not say. Default: `1024`. |
| `HANGAR_DEFAULT_INTERNET` | `1` to give new VMs internet access unless the agent says otherwise. Default: off. |

## Data processing agreement (DPA)

Hangar's GDPR data processing agreement (the European Commission's standard clauses, completed with our annexes) can be read and accepted from a terminal, by you or by your agent:

```bash
npx @gethangar/mcp dpa                 # version in force, and whether your account accepted it
npx @gethangar/mcp dpa text            # full text
HANGAR_API_KEY=mvm_... npx @gethangar/mcp dpa accept --company "Acme SAS" --name "Ada Martin" --title "CTO" --yes
npx @gethangar/mcp dpa changes         # ask for changes or a countersigned copy
```

Accepting is a signature for the company named. The text is at [usehangar.ai/dpa](https://usehangar.ai/dpa), the sub-processors at [usehangar.ai/subprocessors](https://usehangar.ai/subprocessors).

## License

MIT. Source: https://github.com/hangarhq/hangar
