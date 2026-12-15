#!/usr/bin/env node
// Hangar MCP server (stdio). No dependencies: line-delimited JSON-RPC on stdin/stdout,
// and the Hangar API over HTTPS with Node's fetch. Nothing is written to the local disk.
const VERSION = "0.6.0";
const DEFAULT_URL = "https://api.usehangar.ai";
const URL_BASE = (process.env.HANGAR_URL || DEFAULT_URL).replace(/\/+$/, "");
// Defaults chosen during setup (npx @gethangar/mcp): the agent can still override them per VM.
const DEFAULT_MEM = Math.min(8192, Math.max(128, parseInt(process.env.HANGAR_DEFAULT_MEM_MIB, 10) || 1024));
const DEFAULT_INTERNET = /^(1|true|yes|on)$/i.test(process.env.HANGAR_DEFAULT_INTERNET || "");
let API_KEY = process.env.HANGAR_API_KEY || "";   // replaced in memory after signup; never written to disk
let POLL_TOKEN = "";                                  // pending agent signup
const PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"];

async function api(method, path, body, timeoutS = 120) {
  if (!API_KEY) throw new Error("No Hangar API key yet. Call the signup tool with the user's email to get one (free), " +
    "or add HANGAR_API_KEY to the MCP server configuration.");
  let res;
  try {
    res = await fetch(URL_BASE + path, {
      method,
      headers: { Authorization: `Bearer ${API_KEY}`, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutS * 1000),
    });
  } catch (e) {
    throw new Error(e.name === "TimeoutError" ? `Hangar did not answer within ${timeoutS} s.` : `Hangar is unreachable (${URL_BASE}): ${e.message}`);
  }
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { error: text.slice(0, 300) }; }
  if (!res.ok) {
    const hint = res.status === 401 ? " Unknown or revoked API key."
      : res.status === 429 ? " Destroy a VM you no longer need (destroy_vm), then retry."
      : res.status === 503 && /no longer respond|ne r.pond plus/.test(data.error || "") ? " The VM no longer answers (saturated or crashed from inside): destroy it and create a new one."
      : res.status === 404 ? " The VM may have been destroyed (its lifetime ran out; 30 minutes unless extended with set_timeout): create a new one."
      : "";
    throw new Error(`Hangar ${res.status}: ${data.error || "error"}.${hint}`);
  }
  return data;
}

const str = (description) => ({ type: "string", description });

// Signup without a key: no Authorization header, and the key comes back to this process, not to a browser.
async function publicPost(path, body) {
  let res;
  try {
    res = await fetch(URL_BASE + path, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal: AbortSignal.timeout(30_000) });
  } catch (e) { throw new Error(`Hangar is unreachable (${URL_BASE}): ${e.message}`); }
  let data;
  try { data = JSON.parse(await res.text()); } catch { data = {}; }
  return { status: res.status, data };
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const configLine = (key) => `claude mcp add hangar -e HANGAR_API_KEY=${key} -- npx -y @gethangar/mcp`;

async function signup(a) {
  if (API_KEY && !a.email) return { status: "ready", note: "This server already has a Hangar API key. Go ahead with create_vm." };
  if (a.email) {
    const r = await publicPost("/signup", { email: a.email, agent: true });
    if (r.status === 503) throw new Error(`Sign-ups are closed right now (${r.data.error || "503"}). Join the waitlist at https://usehangar.ai.`);
    if (r.status !== 200 || !r.data.poll_token) throw new Error(`Hangar ${r.status}: ${r.data.error || "signup failed"}.`);
    POLL_TOKEN = r.data.poll_token;
  }
  if (!POLL_TOKEN) throw new Error("Call signup with the user's email first.");
  // Wait up to ~50 s for the click, so the user can do it while the agent waits; then the agent calls signup again.
  for (let i = 0; i < 17; i++) {
    const r = await publicPost("/signup/poll", { poll_token: POLL_TOKEN });
    if (r.status === 200 && r.data.key) {
      API_KEY = r.data.key;
      POLL_TOKEN = "";
      return {
        status: "ready",
        api_key: r.data.key,
        plan: { max_vms: r.data.max_vms, max_mem_mib: r.data.max_mem_mib, lifetime_s: r.data.lifetime_s,
          internet: r.data.internet, hours_month: r.data.hours_month },
        note: "Signed up. The key works in this session right away: you can call create_vm now. It lives only in memory, " +
          "so to keep it give the user this key and tell them to store it (a password manager or secrets store); " +
          `for Claude Code, this makes it permanent: ${configLine(r.data.key)}`,
      };
    }
    if (r.status !== 202) { POLL_TOKEN = ""; throw new Error(`Signup ${r.status}: ${r.data.error || "failed"}. Call signup with the email again.`); }
    await sleep(3000);
  }
  return { status: "pending", note: `We emailed ${a.email || "the user"} a link. Ask them to open it and click "Create my API key", ` +
    "then call signup again (without email) to collect the key. The link is valid for one hour. " +
    "If no email arrives, check spam; an address that already has a key gets a reminder instead of a link." };
}
const ALL_TOOLS = [
  {
    name: "signup",
    short: "get a free API key by email",
    description: "Gets a free Hangar API key without leaving the conversation. Ask the user for their email, call signup with it: " +
      "Hangar emails them a link, they click it, and the key comes back here (this call waits about 50 seconds for the click; " +
      "if it returns pending, call signup again without email). The key then works at once in this session. " +
      "Free plan: 1 VM at a time, 1 GB, 1 vCPU, 30 minutes per VM. Only needed when no HANGAR_API_KEY is configured.",
    inputSchema: { type: "object", additionalProperties: false, properties: {
      email: str("The user's email address. Leave it out to keep waiting for a signup already started."),
    } },
    run: signup,
  },
  {
    name: "upgrade",
    short: "paid plan via a Stripe link",
    description: "Returns a Stripe Checkout link for the paid plan (24-hour VMs, preview URLs, more VMs at once). " +
      "Give the link to the user: they pay in their browser, you never handle payment details. " +
      "Then call upgrade with check: true to see when the plan is active.",
    inputSchema: { type: "object", additionalProperties: false, properties: {
      check: { type: "boolean", description: "true to read the current plan instead of creating a payment link." },
      packs: { type: "integer", minimum: 0, maximum: 20, description: "Extra packs of simultaneous VMs on top of the plan (default 0)." },
    } },
    run: async (a) => {
      if (a.check) { const me = await api("GET", "/me"); return { plan: me.plan, max_vms: me.max_vms }; }
      const r = await api("POST", "/billing/checkout", { packs: a.packs ?? 0 });
      return r.url ? { checkout_url: r.url, note: "Give this link to the user. Call upgrade with check: true once they have paid." } : r;
    },
  },
  {
    name: "create_vm",
    short: "start a new microVM",
    description: "Creates an isolated Linux microVM hosted in Europe, on servers in France (Ubuntu 24.04, root, Python 3 with pip and venv, git, curl, " +
      "Docker with Compose and Buildx, 8 GB disk). " +
      "It is ready in about 3 seconds and returns its id. " +
      (DEFAULT_INTERNET ? "Internet access is on by default. " : "Internet access is off by default; set_internet can open it later. ") +
      "The VM is destroyed automatically after its timeout (30 minutes by default; set timeout here or extend it later with set_timeout) " +
      "and nothing is kept: copy out what you need before that, and call destroy_vm as soon as you are done.",
    inputSchema: { type: "object", additionalProperties: false, properties: {
      mem_mib: { type: "integer", minimum: 128, maximum: 8192, description: `Memory in MiB (default ${DEFAULT_MEM}). Use 2048 or more for Docker or a build.` },
      vcpus: { type: "number", minimum: 0.5, maximum: 4, description: "Number of vCPUs (default 0.5). Use 2 for builds or heavy test suites." },
      internet: { type: "boolean", description: `true to allow outbound internet access (pip install, git clone, docker pull). Default: ${DEFAULT_INTERNET}.` },
      timeout: { type: "integer", minimum: 1, maximum: 86400, description: "Seconds before the VM is destroyed (default 1800). Up to 1800 on the free plan, 86400 (24 h) on paid plans." },
      keep_awake: { type: "boolean", description: "true to keep the VM running even when no tool call reaches it, until its timeout: for a long job or an agent left running inside the VM. Without it, a VM hibernates after 10 minutes without a call. Paid plans; billed while awake." },
      image: { type: "string", enum: ["base", "desktop"], description: "\"desktop\" adds a graphical desktop (XFCE), Chromium and VS Code in the browser (code-server): then call open_desktop to get their URLs. Defaults to 2048 MiB and 2 vCPUs. Paid plans. Default: \"base\"." },
    } },
    run: (a) => {
      const desktop = a.image === "desktop";
      return api("POST", "/vms", { ...(a.mem_mib || !desktop ? { mem_mib: a.mem_mib ?? DEFAULT_MEM } : {}), internet: a.internet ?? DEFAULT_INTERNET, ...(desktop ? { image: "desktop" } : {}), ...(a.vcpus ? { vcpus: a.vcpus } : {}), ...(a.timeout ? { timeout: a.timeout } : {}), ...(a.keep_awake ? { keep_awake: true } : {}) });
    },
  },
  {
    name: "run_command",
    short: "run shell commands as root",
    description: "Runs a shell command (bash, as root) in a microVM and returns exit_code, stdout and stderr. " +
      "Each call is a new shell: the working directory and variables are not kept between calls, " +
      "but files are. Chain with && or use absolute paths. " +
      "stdout is limited to its last 100,000 characters.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id", "cmd"], properties: {
      vm_id: str("Id returned by create_vm."),
      cmd: str("Command to run, for example: cd /root/project && python3 -m pytest -q"),
      timeout: { type: "integer", minimum: 1, maximum: 1800, description: "Maximum duration in seconds (default 60)." },
    } },
    run: (a) => api("POST", `/vms/${encodeURIComponent(a.vm_id)}/exec`, { cmd: a.cmd, timeout: a.timeout ?? 60 }, (a.timeout ?? 60) + 20),
  },
  {
    name: "write_file",
    short: "write files without escaping",
    description: "Writes a text file in a microVM (creates parent folders, replaces the file if it exists). " +
      "Safer than echo or a heredoc in run_command: the content is sent as is, with no escaping. " +
      "Limit: about 500 KB per file.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id", "path", "content"], properties: {
      vm_id: str("Id returned by create_vm."),
      path: str("Absolute path in the VM, for example /root/project/main.py"),
      content: str("Full content of the file."),
    } },
    run: async (a) => {
      const q = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;
      const b64 = Buffer.from(a.content, "utf8").toString("base64");
      if (b64.length > 700_000) throw new Error("File too large (about 500 KB at most): split it or generate it inside the VM.");
      const exec = (cmd) => api("POST", `/vms/${encodeURIComponent(a.vm_id)}/exec`, { cmd, timeout: 30 }, 50);
      const check = (r) => { if (r.exit_code !== 0) throw new Error(`Write failed: ${r.stderr.trim() || "code " + r.exit_code}`); return r; };
      // Sent in chunks: a command cannot exceed 128 KB (kernel limit on one argument).
      const tmp = q(a.path + ".hangar-upload");
      check(await exec(`mkdir -p "$(dirname ${q(a.path)})" && : > ${tmp}`));
      for (let i = 0; i < b64.length; i += 60_000) check(await exec(`printf %s ${b64.slice(i, i + 60_000)} >> ${tmp}`));
      const r = check(await exec(`base64 -d ${tmp} > ${q(a.path)} && rm -f ${tmp} && wc -c < ${q(a.path)}`));
      return { path: a.path, bytes: Number(r.stdout.trim()) };
    },
  },
  {
    name: "set_internet",
    short: "open or cut internet on a live VM",
    description: "Opens or cuts outbound internet access of an existing microVM, without recreating it. " +
      "Use it when a VM created without internet needs pip install, git clone or docker pull, and cut it again afterwards if you can.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id", "enabled"], properties: {
      vm_id: str("Id returned by create_vm."),
      enabled: { type: "boolean", description: "true to open outbound access, false to cut it." },
    } },
    run: (a) => api("POST", `/vms/${encodeURIComponent(a.vm_id)}/internet`, { enabled: a.enabled === true }),
  },
  {
    name: "expose_port",
    short: "get a public URL to a port",
    description: "Gives a public HTTPS URL (https://<port>-<token>.vm.usehangar.ai) that serves a port of a microVM: " +
      "use it to show a web app, an API or a dev server to the user. Anyone with the URL can open it; it stops working when the port is closed or the VM is destroyed. " +
      "The server in the VM must listen on 0.0.0.0, not 127.0.0.1 or localhost. Dev servers that check the Host header need it allowed: " +
      "Vite: server.allowedHosts ['.vm.usehangar.ai'] (or --host 0.0.0.0 with allowedHosts true); Django: ALLOWED_HOSTS. " +
      "Calling it again for the same port returns the same URL. Paid plans only; up to 5 ports per VM.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id", "port"], properties: {
      vm_id: str("Id returned by create_vm."),
      port: { type: "integer", minimum: 1, maximum: 65535, description: "Port the server listens on inside the VM, for example 5173, 3000 or 8000." },
      close: { type: "boolean", description: "true to close this port's URL instead of opening it." },
    } },
    run: (a) => a.close
      ? api("DELETE", `/vms/${encodeURIComponent(a.vm_id)}/ports/${Number(a.port)}`)
      : api("POST", `/vms/${encodeURIComponent(a.vm_id)}/ports`, { port: a.port }),
  },
  {
    name: "open_desktop",
    short: "open the VM's desktop and IDE in a browser",
    description: "Starts the graphical desktop of a VM created with image \"desktop\" and returns two public HTTPS URLs: desktop_url " +
      "(the full desktop with Chromium, in the browser) and ide_url (VS Code in the browser, opened on /root). Give them to the user " +
      "so they can watch and use what you built, for example an app you started and opened in Chromium. Open apps in the desktop's " +
      "browser with: DISPLAY=:1 chromium <url> & (run it through run_command). Anyone with a URL can open it. " +
      "While a URL is open in a browser, the VM stays awake.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id"], properties: {
      vm_id: str("Id returned by create_vm (created with image \"desktop\")."),
    } },
    run: (a) => api("POST", `/vms/${encodeURIComponent(a.vm_id)}/desktop`, {}),
  },
  {
    name: "screenshot",
    short: "see the VM's desktop",
    description: "Returns a screenshot of the desktop of a VM created with image \"desktop\" (after open_desktop), exactly as the user sees it. " +
      "Use it to check a UI you built or what a browser shows.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id"], properties: {
      vm_id: str("Id returned by create_vm."),
    } },
    run: async (a) => {
      const shot = await api("GET", `/vms/${encodeURIComponent(a.vm_id)}/screenshot`);
      return { mcpContent: [{ type: "image", data: shot.data, mimeType: shot.mime }] };
    },
  },
  {
    name: "set_timeout",
    short: "keep a VM alive longer",
    description: "Sets how long an existing microVM has left before it is destroyed, counted from now: extends it for a long task, or shortens it. " +
      "The total life of a VM since its creation is capped: 30 minutes on the free plan, 24 hours on paid plans. " +
      "Returns the VM with expires_in_s. list_vms shows the time left of each VM.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id", "timeout"], properties: {
      vm_id: str("Id returned by create_vm."),
      timeout: { type: "integer", minimum: 1, maximum: 86400, description: "Seconds from now before the VM is destroyed, for example 3600." },
    } },
    run: (a) => api("POST", `/vms/${encodeURIComponent(a.vm_id)}/timeout`, { timeout: a.timeout }),
  },
  {
    name: "keep_awake",
    short: "stop a VM from hibernating",
    description: "Keeps an existing microVM running even when no tool call reaches it (true), or lets it hibernate again after 10 minutes without a call (false). " +
      "Use it before leaving a long job or another agent running in the background inside the VM, such as a build, a server or a nohup process. " +
      "Turning it on wakes a hibernated VM. The VM is still destroyed at its timeout (see set_timeout). Paid plans; billed while awake.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id", "enabled"], properties: {
      vm_id: str("Id returned by create_vm."),
      enabled: { type: "boolean", description: "true to keep it awake, false to allow hibernation again." },
    } },
    run: (a) => api("POST", `/vms/${encodeURIComponent(a.vm_id)}/keep_awake`, { enabled: a.enabled === true }),
  },
  {
    name: "list_vms",
    short: "see what is running",
    description: "Lists your current microVMs with their state (running, paused, hibernated), size, age and time left (expires_in_s). " +
      "A hibernated VM wakes up by itself on the next run_command. " +
      "responsive: false means the last command could not get in (the VM is saturated or crashed from inside): destroy it.",
    inputSchema: { type: "object", additionalProperties: false, properties: {} },
    run: () => api("GET", "/vms"),
  },
  {
    name: "destroy_vm",
    short: "erase a VM when done",
    description: "Destroys a microVM and permanently erases its disk and memory. " +
      "Call it as soon as the work is done: it frees your quota of simultaneous VMs.",
    inputSchema: { type: "object", additionalProperties: false, required: ["vm_id"], properties: {
      vm_id: str("Id returned by create_vm."),
    } },
    run: (a) => api("DELETE", `/vms/${encodeURIComponent(a.vm_id)}`),
  },
];

// HANGAR_TOOLS (comma-separated names) restricts what the agent sees; unknown names are ignored.
const WANTED = (process.env.HANGAR_TOOLS || "").split(",").map((t) => t.trim()).filter(Boolean);
const TOOLS = WANTED.length && ALL_TOOLS.some((t) => WANTED.includes(t.name)) ? ALL_TOOLS.filter((t) => WANTED.includes(t.name)) : ALL_TOOLS;

function send(msg) { process.stdout.write(JSON.stringify(msg) + "\n"); }

async function handle(msg) {
  const { id, method, params = {} } = msg;
  const reply = (result) => id !== undefined && send({ jsonrpc: "2.0", id, result });
  const fail = (code, message) => id !== undefined && send({ jsonrpc: "2.0", id, error: { code, message } });
  switch (method) {
    case "initialize":
      return reply({
        protocolVersion: PROTOCOLS.includes(params.protocolVersion) ? params.protocolVersion : PROTOCOLS[0],
        capabilities: { tools: {} },
        serverInfo: { name: "hangar", version: VERSION },
        instructions: (API_KEY ? "" : "No API key is configured yet: ask the user for their email and call signup first (free, takes one click in their inbox). ") +
          "Hangar provides disposable Linux microVMs hosted in Europe (France). Create a VM with create_vm, " +
          "work in it with run_command and write_file, then destroy it with destroy_vm. " +
          "A VM lives 30 minutes unless extended with set_timeout (up to 24 hours on paid plans), and nothing is kept once it is destroyed.",
      });
    case "ping":
      return reply({});
    case "tools/list":
      return reply({ tools: TOOLS.map(({ name, description, inputSchema }) => ({ name, description, inputSchema })) });
    case "tools/call": {
      const tool = TOOLS.find((t) => t.name === params.name);
      if (!tool) return fail(-32602, `unknown tool: ${params.name}`);
      const args = params.arguments || {};
      const missing = (tool.inputSchema.required || []).filter((k) => args[k] === undefined || args[k] === "");
      try {
        if (missing.length) throw new Error(`missing argument(s): ${missing.join(", ")}`);
        const out = await tool.run(args);
        if (out && out.mcpContent) return reply({ content: out.mcpContent });
        return reply({ content: [{ type: "text", text: JSON.stringify(out, null, 1) }] });
      } catch (e) {
        return reply({ content: [{ type: "text", text: e.message }], isError: true });
      }
    }
    default:
      if (id !== undefined) fail(-32601, `unknown method: ${method}`);   // notifications are ignored
  }
}

if (process.argv.includes("--version")) { console.log(VERSION); process.exit(0); }
if (process.argv[2] === "dpa") {                // data processing agreement: read, accept, status
  const { dpa } = await import("./dpa.js");
  process.exit(await dpa(process.argv.slice(3), { urlBase: URL_BASE, apiKey: API_KEY }));
}
// Started by hand in a terminal (or with "init"): interactive setup. Started by an MCP client: the server.
if (process.argv.includes("init") || (process.stdin.isTTY && process.stdout.isTTY)) {
  if (!process.stdin.isTTY || !process.stdout.isTTY) {
    console.error("hangar-mcp init needs an interactive terminal.\nClaude Code: claude mcp add hangar -e HANGAR_API_KEY=your_key -- npx -y @gethangar/mcp");
    process.exit(1);
  }
  const { setup } = await import("./setup.js");
  await setup({ version: VERSION, urlBase: URL_BASE, defaultUrl: DEFAULT_URL, tools: ALL_TOOLS.map(({ name, short }) => ({ name, short })) });
  process.exit(process.exitCode ?? 0);
}
let buffer = "", pending = 0, closed = false;
const done = () => { if (closed && pending === 0) process.exit(0); };
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  buffer += chunk;
  let nl;
  while ((nl = buffer.indexOf("\n")) >= 0) {
    const line = buffer.slice(0, nl).trim();
    buffer = buffer.slice(nl + 1);
    if (!line) continue;
    let msg;
    try { msg = JSON.parse(line); } catch { send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "invalid JSON" } }); continue; }
    pending++;
    handle(msg).catch((e) => console.error("hangar-mcp:", e.message)).finally(() => { pending--; done(); });
  }
});
process.stdin.on("end", () => { closed = true; done(); });
