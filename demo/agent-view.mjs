// Renders a Claude Code headless session (--output-format stream-json) as a readable transcript,
// for the terminal demo. Reads stdin, writes to stdout. No dependencies.
import readline from "node:readline";

const c = (code) => (s) => `\x1b[${code}m${s}\x1b[0m`;
const rgb = (r, g, b) => c(`38;2;${r};${g};${b}`);
const dim = c("2"), bold = c("1"), ink = rgb(244, 241, 234), sodium = rgb(255, 138, 42), blue = rgb(120, 150, 255), green = rgb(80, 220, 130);
const out = (s = "") => process.stdout.write(s + "\n");
const wrap = (text, width = 92, pad = "  ") => text.split("\n").flatMap((line) => {
  const words = line.split(" "), lines = [];
  let cur = "";
  for (const w of words) { if ((cur + " " + w).trim().length > width) { lines.push(cur); cur = w; } else cur = (cur + " " + w).trim(); }
  lines.push(cur);
  return lines;
}).map((l) => pad + l).join("\n");

const t0 = Date.now();
out(`  ${sodium("✻")} ${dim("Claude Code · headless · Hangar MCP server")}`);
const pending = new Map();
const args = (input) => Object.entries(input).filter(([k]) => k !== "vm_id")
  .map(([k, v]) => `${k}: ${typeof v === "string" ? JSON.stringify(v.length > 70 ? v.slice(0, 67) + "…" : v) : v}`).join(", ");

for await (const line of readline.createInterface({ input: process.stdin })) {
  let ev; try { ev = JSON.parse(line); } catch { continue; }
  if (ev.type === "assistant") {
    for (const b of ev.message?.content || []) {
      if (b.type === "text" && b.text.trim()) { out(); out(wrap(ink(b.text.trim()))); }
      if (b.type === "tool_use") {
        const name = b.name.replace(/^mcp__hangar__/, "");
        pending.set(b.id, { name, start: Date.now() });
        out(); out(`  ${sodium("●")} ${bold(blue("hangar"))} ${dim("·")} ${ink(name)}${dim("(" + args(b.input || {}) + ")")}`);
      }
    }
  } else if (ev.type === "user") {
    for (const b of ev.message?.content || []) {
      if (b.type !== "tool_result") continue;
      const p = pending.get(b.tool_use_id) || {};
      let text = Array.isArray(b.content) ? b.content.map((x) => x.text || "").join("") : String(b.content || "");
      let shown = text;
      try {
        const j = JSON.parse(text);
        if (p.name === "create_vm") shown = `VM ${j.id} running · ${j.mem_mib} MiB · internet ${j.internet ? "on" : "off"} · booted in ${(j.boot_ms / 1000).toFixed(1)} s`;
        else if (p.name === "run_command") shown = ((j.stdout || "") + (j.stderr || "")).trim() + (j.exit_code ? `\n[exit ${j.exit_code}]` : "");
        else if (p.name === "destroy_vm") shown = "destroyed · nothing kept";
      } catch { /* plain text */ }
      const lines = shown.trim().split("\n").filter((l) => l.trim());
      const keep = p.name === "run_command" ? 3 : 6;
      const tail = lines.length > keep ? [dim(`… ${lines.length - keep} more lines`), ...lines.slice(-keep)] : lines;
      const secs = p.start ? ` ${dim(((Date.now() - p.start) / 1000).toFixed(1) + " s")}` : "";
      tail.forEach((l, i) => out(`    ${i === 0 ? dim("⎿") : " "} ${dim(l.length > 88 ? l.slice(0, 87) + "…" : l)}${i === tail.length - 1 ? secs : ""}`));
    }
  } else if (ev.type === "result") {
    out(); out(`  ${green("✔")} ${dim(`session finished in ${((Date.now() - t0) / 1000).toFixed(0)} s`)}`);
  }
}
