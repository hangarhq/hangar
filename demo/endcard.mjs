// Closing card of the terminal demo.
const rgb = (r, g, b) => (s) => `\x1b[38;2;${r};${g};${b}m${s}\x1b[0m`;
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
const gradient = (s) => [...s].map((ch, i, all) => rgb(...mix([47, 85, 255], [255, 138, 42], i / (all.length - 1)))(ch)).join("");
const dim = (s) => `\x1b[2m${s}\x1b[0m`, bold = (s) => `\x1b[1m${s}\x1b[0m`;
const ART = [
  "        ▁▂▃▄▅▅▆▆▆▆▅▅▄▃▂▁        ",
  "     ▂▅███▀▀▀      ▀▀▀███▅▂     ",
  "    ▟██▀                ▀██▙    ",
  "   ▟█▛   ▗▄▄▄▄▄▄▄▄▄▄▄▄▖   ▜█▙   ",
  "   ██▌   ▐            ▌   ▐██   ",
  "   ██▌   ▐            ▌   ▐██   ",
];
const pad = " ".repeat(10);
console.log("\n".repeat(5) + ART.map((l) => pad + "    " + gradient(l)).join("\n") + "\n");
console.log(`${pad}${bold("hangar")}  ${dim("a machine for every agent")}\n`);
console.log(`${pad}${rgb(244, 241, 234)("Firecracker microVMs for coding agents")}`);
console.log(`${pad}${rgb(244, 241, 234)("🇪🇺 hosted in Europe · zero data retention · ready in ~3 s")}\n`);
console.log(`${pad}${rgb(255, 138, 42)("❯")} npx @gethangar/mcp`);
console.log(`${pad}${rgb(255, 138, 42)("❯")} usehangar.ai\n`);
