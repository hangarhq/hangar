// "npx @gethangar/mcp dpa ...": read and accept Hangar's data processing agreement (GDPR art. 28)
// from a terminal or an agent. No dependencies; nothing is written to the local disk.
const HELP = `Hangar data processing agreement (DPA)

  npx @gethangar/mcp dpa                 version in force, and whether your account accepted it
  npx @gethangar/mcp dpa text            print the full text (Markdown)
  npx @gethangar/mcp dpa accept --company "Acme SAS" --name "Ada Martin" [--title "CTO"] --yes
                                         accept it for the account of HANGAR_API_KEY
  npx @gethangar/mcp dpa changes         how to ask for changes or a countersigned copy

Accepting binds the company named, as controller. Use --yes only if you are allowed to sign for it.`;

function flag(args, name) {
  const i = args.indexOf(`--${name}`);
  return i >= 0 && i + 1 < args.length && !args[i + 1].startsWith("--") ? args[i + 1] : undefined;
}

async function getJson(url, apiKey, init = {}) {
  const res = await fetch(url, {
    ...init,
    headers: { "Content-Type": "application/json", ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}) },
    signal: AbortSignal.timeout(30000),
  });
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { error: text.slice(0, 300) }; }
  if (!res.ok) throw new Error(`Hangar ${res.status}: ${data.error || "error"}`);
  return data;
}

export async function dpa(args, { urlBase, apiKey }) {
  const cmd = args[0] && !args[0].startsWith("--") ? args[0] : "status";
  try {
    if (cmd === "help" || args.includes("--help")) { console.log(HELP); return 0; }
    if (cmd === "changes") {
      console.log("Write to hello@usehangar.ai with your account name and the clauses you want changed,\n" +
        "or to ask for a countersigned PDF. Until a changed version is signed, the published one applies.");
      return 0;
    }
    const info = await getJson(`${urlBase}/dpa`, apiKey);
    if (cmd === "text") {
      const res = await fetch(info.text_url, { signal: AbortSignal.timeout(30000) });
      if (!res.ok) throw new Error(`could not fetch ${info.text_url} (${res.status})`);
      process.stdout.write(await res.text());
      return 0;
    }
    if (cmd === "status") {
      console.log(`Hangar DPA, version ${info.version}\nRead it: ${info.url}`);
      if (!apiKey) console.log("Set HANGAR_API_KEY to see whether your account accepted it.");
      else if (info.accepted) {
        const a = info.accepted;
        console.log(`Accepted on ${a.accepted_at} for ${a.company} by ${a.name}${a.title ? `, ${a.title}` : ""}.`);
      } else console.log("Not accepted yet for this account: npx @gethangar/mcp dpa accept --help");
      return 0;
    }
    if (cmd === "accept") {
      if (!apiKey) throw new Error("HANGAR_API_KEY is missing: the agreement is accepted for the account of that key.");
      const company = flag(args, "company"), name = flag(args, "name"), title = flag(args, "title");
      if (!company || !name) { console.error(HELP); return 1; }
      console.log(`You are accepting the Hangar DPA version ${info.version} (${info.url})\n` +
        `as ${name}${title ? `, ${title}` : ""}, for ${company}, controller.`);
      if (!args.includes("--yes")) {
        console.error("Nothing was recorded. Read the text first, then run the same command with --yes.");
        return 1;
      }
      const body = { version: info.version, company, name, ...(title ? { title } : {}) };
      const r = await getJson(`${urlBase}/dpa/accept`, apiKey, { method: "POST", body: JSON.stringify(body) });
      console.log(`Recorded on ${r.accepted.accepted_at}. Check it any time with: npx @gethangar/mcp dpa`);
      return 0;
    }
    console.error(HELP);
    return 1;
  } catch (e) {
    console.error(e.message);
    return 1;
  }
}
