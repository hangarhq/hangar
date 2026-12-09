// Interactive setup for the Hangar MCP server. No dependencies: raw keypresses and ANSI escapes.
// It only writes the MCP configuration of the client you pick, and only after you confirm.
import readline from "node:readline";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const out = (s) => process.stdout.write(s);
const color = !process.env.NO_COLOR && process.stdout.isTTY;
const sgr = (code) => (s) => (color ? `\x1b[${code}m${s}\x1b[0m` : s);
const rgb = (r, g, b) => sgr(`38;2;${r};${g};${b}`);
const bold = sgr("1"), dim = sgr("2");
const blue = rgb(96, 132, 255), sodium = rgb(255, 138, 42), ink = rgb(244, 241, 234), green = rgb(80, 220, 130), red = rgb(255, 110, 100);
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
const gradient = (s, a = [47, 85, 255], b = [255, 138, 42]) =>
  [...s].map((c, i, all) => rgb(...mix(a, b, all.length > 1 ? i / (all.length - 1) : 0))(c)).join("");

const ART = [
  "        ▁▂▃▄▅▅▆▆▆▆▅▅▄▃▂▁        ",
  "     ▂▅███▀▀▀      ▀▀▀███▅▂     ",
  "    ▟██▀                ▀██▙    ",
  "   ▟█▛   ▗▄▄▄▄▄▄▄▄▄▄▄▄▖   ▜█▙   ",
  "   ██▌   ▐            ▌   ▐██   ",
  "   ██▌   ▐            ▌   ▐██   ",
];

function banner(version) {
  out("\n" + ART.map((l) => "  " + gradient(l)).join("\n") + "\n\n");
  out(`  ${bold(ink("hangar"))}  ${dim("a machine for every agent · v" + version)}\n`);
  out(`  🇪🇺 ${dim("hosted in Europe · nothing kept once a VM is destroyed")}\n\n`);
}

// One prompt at a time: `render(done)` returns the text to show, `onKey` returns { value } when finished.
function prompt(render, onKey) {
  return new Promise((resolve) => {
    let lines = 0;
    const draw = (done) => {
      if (lines) out(`\x1b[${lines}A`);
      out("\x1b[J");
      const text = render(done);
      out(text + "\n");
      lines = done ? 0 : text.split("\n").length;
    };
    const handler = (str, key = {}) => {
      if (key.ctrl && (key.name === "c" || key.name === "d")) { out("\x1b[?25h\n"); process.exit(130); }
      const r = onKey(str, key);
      if (r) { process.stdin.off("keypress", handler); draw(true); resolve(r.value); } else draw(false);
    };
    process.stdin.on("keypress", handler);
    draw(false);
  });
}

const head = (label) => `${sodium("◆")} ${bold(label)}`;
const doneLine = (label, value) => `${green("✔")} ${label} ${dim("·")} ${ink(value)}`;

function select(label, options, start = 0) {
  let i = start;
  return prompt(
    (done) => done ? doneLine(label, options[i].label) : [head(label),
      ...options.map((o, j) => `  ${j === i ? sodium("❯") + " " + ink(o.label) : "  " + dim(o.label)}${o.hint ? "  " + dim(o.hint) : ""}`),
      dim("  ↑↓ to move · enter to choose")].join("\n"),
    (_s, key) => {
      if (key.name === "up" || key.name === "k") i = (i + options.length - 1) % options.length;
      else if (key.name === "down" || key.name === "j") i = (i + 1) % options.length;
      else if (key.name === "return") return { value: options[i].value };
    });
}

function multi(label, options) {
  let i = 0;
  const on = options.map(() => true);
  return prompt(
    (done) => {
      const n = on.filter(Boolean).length;
      if (done) return doneLine(label, n === options.length ? "all " + n : options.filter((_, j) => on[j]).map((o) => o.label).join(", "));
      return [head(label),
        ...options.map((o, j) => `  ${j === i ? sodium("❯") : " "} ${on[j] ? green("◉") : dim("◯")} ${(j === i ? ink : (x) => x)(o.label.padEnd(12))} ${dim(o.hint)}`),
        dim("  ↑↓ to move · space to toggle · a for all · enter to confirm") + (n ? "" : red("  pick at least one"))].join("\n");
    },
    (s, key) => {
      if (key.name === "up" || key.name === "k") i = (i + options.length - 1) % options.length;
      else if (key.name === "down" || key.name === "j") i = (i + 1) % options.length;
      else if (key.name === "space") on[i] = !on[i];
      else if (s === "a") on.fill(!on.every(Boolean));
      else if (key.name === "return" && on.some(Boolean)) return { value: options.filter((_, j) => on[j]).map((o) => o.value) };
    });
}

function secret(label, hint) {
  let v = "";
  return prompt(
    (done) => done ? doneLine(label, mask(v)) : `${head(label)}\n  ${sodium("❯")} ${v ? "•".repeat(Math.min(v.length, 48)) : dim(hint)}\n${dim("  paste your key · enter to confirm")}`,
    (s, key) => {
      if (key.name === "return") { if (v.trim()) return { value: v.trim() }; }
      else if (key.name === "backspace") v = v.slice(0, -1);
      else if (s && !key.ctrl && !key.meta && s >= " ") v += s;
    });
}

const mask = (k) => (k.length > 12 ? k.slice(0, 8) + "…" + k.slice(-4) : "…");

async function spin(text, work) {
  const frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
  let n = 0;
  const t0 = Date.now();
  const tick = setInterval(() => out(`\r\x1b[K${blue(frames[n++ % frames.length])} ${text}`), 80);
  try { const r = await work(); clearInterval(tick); out("\r\x1b[K"); return [r, Date.now() - t0]; }
  catch (e) { clearInterval(tick); out("\r\x1b[K"); throw e; }
}

async function call(urlBase, key, method, p, body, timeoutS = 60) {
  const res = await fetch(urlBase + p, { method, headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(timeoutS * 1000) });
  let data = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { status: res.status });
  return data;
}

function jsonConfigPath(client) {
  const home = os.homedir();
  if (client === "cursor") return path.join(home, ".cursor", "mcp.json");
  if (process.platform === "darwin") return path.join(home, "Library", "Application Support", "Claude", "claude_desktop_config.json");
  if (process.platform === "win32") return path.join(process.env.APPDATA || path.join(home, "AppData", "Roaming"), "Claude", "claude_desktop_config.json");
  return path.join(home, ".config", "Claude", "claude_desktop_config.json");
}

// Adds or replaces the "hangar" entry and keeps everything else in the file as it is.
function writeJsonConfig(file, entry) {
  let cfg = {};
  if (fs.existsSync(file)) {
    const raw = fs.readFileSync(file, "utf8");
    if (raw.trim()) {
      try { cfg = JSON.parse(raw); } catch { throw new Error(`${file} is not valid JSON, so it was left untouched`); }
      if (!cfg || typeof cfg !== "object" || Array.isArray(cfg)) throw new Error(`${file} has an unexpected shape, so it was left untouched`);
      fs.copyFileSync(file, file + ".hangar-backup");
    }
  } else fs.mkdirSync(path.dirname(file), { recursive: true });
  cfg.mcpServers = { ...(cfg.mcpServers || {}), hangar: entry };
  fs.writeFileSync(file, JSON.stringify(cfg, null, 2) + "\n", { mode: 0o600 });
}

function installClaudeCode(env) {
  const args = ["mcp", "add", "--scope", "user", "hangar", ...Object.entries(env).flatMap(([k, v]) => ["-e", `${k}=${v}`]), "--", "npx", "-y", "@gethangar/mcp"];
  let r = spawnSync("claude", args, { encoding: "utf8" });
  if (r.status !== 0 && /already exists/i.test((r.stderr || "") + (r.stdout || ""))) {
    spawnSync("claude", ["mcp", "remove", "--scope", "user", "hangar"], { encoding: "utf8" });
    r = spawnSync("claude", args, { encoding: "utf8" });
  }
  if (r.error || r.status !== 0) throw new Error(((r.stderr || "") + (r.stdout || "")).trim().split("\n").pop() || r.error?.message || "claude mcp add failed");
}

export async function setup({ version, urlBase, defaultUrl, tools }) {
  readline.emitKeypressEvents(process.stdin);
  process.stdin.setRawMode(true);
  process.stdin.resume();
  out("\x1b[?25l");
  const finish = (code) => { out("\x1b[?25h"); process.stdin.setRawMode(false); process.stdin.pause(); process.exitCode = code; };
  try {
    banner(version);

    // 1. API key, checked against the API before anything is written
    let key = "", me = null;
    while (!me) {
      const envKey = process.env.HANGAR_API_KEY || "";
      if (envKey && !key && await select("API key", [
        { label: `Use HANGAR_API_KEY from this shell`, hint: mask(envKey), value: true },
        { label: "Enter another key", value: false }])) key = envKey;
      else key = await secret("API key", "mvm_…   no key yet? https://usehangar.ai");
      try {
        [me] = await spin("checking the key", () => call(urlBase, key, "GET", "/me", undefined, 20));
        out(`  ${dim(`key "${me.client}" · ${me.admin ? "admin, no quota" : me.max_vms + " VMs at once"} · ${me.vms} running`)}\n\n`);
      } catch (e) {
        out(`  ${red("✖")} ${e.status === 401 ? "This key is unknown or revoked." : "Could not reach Hangar: " + e.message}\n\n`);
        key = " ";      // ask again, without offering the environment key twice
      }
    }

    // 2. Where to install
    const has = (cmd) => spawnSync(cmd, ["--version"], { encoding: "utf8" }).status === 0;
    const found = { claude: has("claude"), cursor: fs.existsSync(path.join(os.homedir(), ".cursor")), desktop: fs.existsSync(path.dirname(jsonConfigPath("desktop"))) };
    const tag = (ok) => (ok ? "detected" : "");
    const client = await select("Where should your agent find Hangar?", [
      { label: "Claude Code", hint: tag(found.claude), value: "claude" },
      { label: "Cursor", hint: tag(found.cursor), value: "cursor" },
      { label: "Claude Desktop", hint: tag(found.desktop), value: "desktop" },
      { label: "Just show me the config", hint: "Le Chat, others", value: "print" }],
    found.claude ? 0 : found.cursor ? 1 : found.desktop ? 2 : 3);

    // 3. Tools and defaults
    const picked = await multi("Tools your agent may use", tools.map((t) => ({ label: t.name, hint: t.short, value: t.name })));
    const mem = await select("Default VM size", [
      { label: "1 GB", hint: "scripts, tests, most agent work", value: 1024 },
      { label: "2 GB", hint: "Docker, builds", value: 2048 },
      { label: "4 GB", hint: "heavy builds, several containers", value: 4096 }]);
    const internet = await select("Internet access in new VMs", [
      { label: "Off unless the agent asks", hint: "recommended", value: false },
      { label: "On by default", hint: "pip, git clone, docker pull just work", value: true }]);

    const env = { HANGAR_API_KEY: key };
    if (urlBase !== defaultUrl) env.HANGAR_URL = urlBase;
    if (picked.length !== tools.length) env.HANGAR_TOOLS = picked.join(",");
    if (mem !== 1024) env.HANGAR_DEFAULT_MEM_MIB = String(mem);
    if (internet) env.HANGAR_DEFAULT_INTERNET = "1";
    const entry = { command: "npx", args: ["-y", "@gethangar/mcp"], env };
    const snippet = JSON.stringify({ mcpServers: { hangar: entry } }, null, 2);

    // 4. Install
    out("\n");
    if (client === "print") {
      out(`${dim("Add this to your MCP client configuration:")}\n\n${snippet.split("\n").map((l) => "  " + l).join("\n")}\n\n`);
    } else {
      const target = client === "claude" ? "Claude Code (all your projects)" : jsonConfigPath(client);
      const go = await select(`Write the configuration to ${target}?`, [{ label: "Yes, install", value: true }, { label: "No, just show it", value: false }]);
      if (go) {
        try {
          if (client === "claude") installClaudeCode(env); else writeJsonConfig(jsonConfigPath(client), entry);
          out(`  ${green("✔")} Installed. ${dim(client === "claude" ? "Restart Claude Code, or run /mcp, to load it." : "Restart the app to load it.")}\n\n`);
        } catch (e) {
          out(`  ${red("✖")} ${e.message}\n  ${dim("Add it by hand:")}\n\n${snippet.split("\n").map((l) => "  " + l).join("\n")}\n\n`);
        }
      } else out(`\n${snippet.split("\n").map((l) => "  " + l).join("\n")}\n\n`);
    }

    // 5. Optional flight test: a real VM, created, used and destroyed
    if (await select("Run a 5 second test flight?", [{ label: "Yes", hint: "creates a VM, runs a command, destroys it", value: true }, { label: "Skip", value: false }])) {
      let vm = null;
      try {
        let ms;
        [vm, ms] = await spin("creating a microVM in Europe 🇪🇺", () => call(urlBase, key, "POST", "/vms", { mem_mib: mem, internet }));
        out(`  ${green("✔")} VM ${ink(vm.id)} ready in ${ink((ms / 1000).toFixed(1) + " s")} ${dim(`(boot ${vm.boot_ms} ms)`)}\n`);
        const [r, ms2] = await spin("running a command", () => call(urlBase, key, "POST", `/vms/${vm.id}/exec`, { cmd: "uname -sr; python3 --version; docker --version | cut -d, -f1", timeout: 30 }));
        out(`  ${green("✔")} ${r.stdout.trim().split("\n").join(dim(" · "))} ${dim(`(${ms2} ms)`)}\n`);
      } catch (e) {
        out(`  ${red("✖")} ${e.status === 429 ? "Your quota of VMs is reached: destroy one and try again." : e.message}\n`);
      } finally {
        if (vm) { try { await spin("destroying it", () => call(urlBase, key, "DELETE", `/vms/${vm.id}`)); out(`  ${green("✔")} destroyed, nothing kept\n`); } catch { out(`  ${dim("could not destroy it now: it disappears by itself within 30 minutes")}\n`); } }
      }
      out("\n");
    }

    out(`${gradient("  ─────────────────────────────────────────────────────")}\n`);
    out(`  ${bold(ink("Cleared for take-off."))} Try asking your agent:\n\n`);
    out(`  ${sodium("❯")} ${ink("Create a Hangar VM with internet access, clone")}\n    ${ink("https://github.com/pallets/click and run its tests.")}\n\n`);
    out(`  ${dim("Docs https://usehangar.ai/docs · run this setup again any time: npx @gethangar/mcp")}\n\n`);
    finish(0);
  } catch (e) {
    out(`\n${red("✖")} ${e.message}\n`);
    finish(1);
  }
}
