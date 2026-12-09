// Serveur statique minimal, sans dépendance : `npm run dev` puis http://localhost:4321
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = __dirname;
const PORT = Number(process.env.PORT) || 4321;
const TYPES = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8', '.json': 'application/json', '.txt': 'text/plain; charset=utf-8', '.xml': 'application/xml',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg',
  '.webp': 'image/webp', '.ico': 'image/x-icon', '.woff2': 'font/woff2',
};


http.createServer((req, res) => {
  let p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
  if (p === '/llm.txt') p = '/llms.txt'; // même alias que vercel.json
  if (p.endsWith('/')) p += 'index.html';
  else if (!path.extname(p) && fs.existsSync(path.join(ROOT, p, 'index.html'))) p += '/index.html';
  let file = path.normalize(path.join(ROOT, p));
  if (!file.startsWith(ROOT + path.sep)) { res.writeHead(403).end(); return; }
  if (!path.extname(file) && fs.existsSync(file + '.html')) file += '.html';
  if (/[\\/](server\.js|SELF_SERVICE\.md|PRICING\.md|package\.json|package-lock\.json|node_modules|api|waitlist\.jsonl|seo-geo|blog-src|BRIEF\.md|README\.md)/.test(file.slice(ROOT.length))) { res.writeHead(404).end('Not found'); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404, { 'content-type': 'text/plain' }).end('Not found'); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream', 'cache-control': 'no-cache' });
    res.end(data);
  });
}).listen(PORT, () => console.log(`Hangar landing: http://localhost:${PORT}`));
