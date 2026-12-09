#!/usr/bin/env python3
"""Construit le blog : python3 blog-src/build.py (depuis landing/).

Chaque article est un fichier blog-src/<lang>/<slug>.html qui commence par un
commentaire JSON (front matter) suivi du corps HTML de l'article :

<!--{"title": "...", "description": "...", "date": "2026-12-09",
     "alt": "slug-de-l-autre-langue", "tldr": ["...", "..."],
     "sources": [["Nom", "https://..."]], "related": ["/pricing", "/ai"]}-->
<h2>...</h2><p>...</p>

Sorties : blog/<slug>.html, fr/blog/<slug>.html, blog/index.html,
fr/blog/index.html, blog/feed.xml, fr/blog/feed.xml, et mise à jour de
sitemap.xml et llms.txt entre les marqueurs BLOG.
"""
import glob, html, json, os, re
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = 'https://usehangar.ai'
FONTS = '<link rel="preconnect" href="https://fonts.googleapis.com">\n<link href="https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,300;0,6..72,400;1,6..72,300;1,6..72,400&family=Geist:wght@400;500;700;800&family=Geist+Mono:wght@400&display=swap" rel="stylesheet">'
T = {
 'en': dict(prefix='', blog='Blog', home='Home', docs='Docs', pricing='Pricing', sov='Sovereignty', early='Get a key',
   index_title='Blog · Running AI agents in their own VMs · Hangar',
   index_desc='Guides and comparisons on running AI agent code in isolated VMs: microVMs vs containers, prices across providers, and keeping data in the EU.',
   index_h1='Notes on giving AI agents their own machines.', index_sub='Guides, comparisons and prices, written by the team building Hangar. Every figure is sourced and dated.',
   tldr='In short', sources='Sources', related='Read next', by='Hangar team', min='min read', cta_h='Give your agents their own VM.',
   cta_p='Hangar is in open beta. Get a free API key in a minute: an email, one click.', cta_b='Get an API key',
   locale='en_GB', months=['January','February','March','April','May','June','July','August','September','October','November','December'], other='fr', other_label='FR'),
 'fr': dict(prefix='/fr', blog='Blog', home='Accueil', docs='Docs', pricing='Tarifs', sov='Souveraineté', early='Obtenir une clé',
   index_title='Blog · Faire tourner des agents IA dans leurs propres VM · Hangar',
   index_desc="Guides et comparatifs pour exécuter le code des agents IA dans des VM isolées : microVM ou conteneur, prix des fournisseurs, données gardées dans l'UE.",
   index_h1='Donner à chaque agent IA sa propre machine.', index_sub="Guides, comparatifs et prix, écrits par l'équipe qui construit Hangar. Chaque chiffre est sourcé et daté.",
   tldr="L'essentiel", sources='Sources', related='À lire ensuite', by="L'équipe Hangar", min='min de lecture', cta_h='Donnez à vos agents leur propre VM.',
   cta_p="Hangar est en bêta ouverte. Obtenez une clé d'API gratuite en une minute : un e-mail, un clic.", cta_b="Obtenir une clé d'API",
   locale='fr_FR', months=['janvier','février','mars','avril','mai','juin','juillet','août','septembre','octobre','novembre','décembre'], other='en', other_label='EN'),
}
def fdate(d, lang):
    y, m, dd = map(int, d.split('-')); mo = T[lang]['months'][m-1]
    return f'{dd} {mo} {y}'
def url(lang, slug=''):
    return f"{SITE}{T[lang]['prefix']}/blog" + (f'/{slug}' if slug else '')
def esc(s): return html.escape(s, quote=True)
def nav(lang, alt_href):
    t = T[lang]; p = t['prefix']
    return (f'<nav class="nav"><a class="word" href="{p}/">hangar</a><div class="r"><a class="opt " href="{p}/docs">{t["docs"]}</a>'
            f'<a class="opt " href="{p}/pricing">{t["pricing"]}</a><a class="opt " href="{p}/sovereignty">{t["sov"]}</a>'
            f'<a class="opt cur" href="{p}/blog">{t["blog"]}</a>'
            f'<a href="#early-access" data-wl><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M9 12h7m-3-3 3 3-3 3"/></svg>{t["early"]}</a>'
            f'<a class="opt lang" href="{alt_href}" hreflang="{t["other"]}" lang="{t["other"]}">{t["other_label"]}</a></div></nav>')
def footer(lang):
    src = open(os.path.join(ROOT, ('fr/' if lang == 'fr' else '') + 'docs.html')).read()
    return src[src.index('<footer'):src.index('</footer>') + 9]
def head(lang, title, desc, canon, alts, og_type='website', extra=''):
    t = T[lang]
    alt = ''.join(f'<link rel="alternate" hreflang="{l}" href="{h}">\n' for l, h in alts)
    return f'''<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{canon}">
{alt}<link rel="alternate" type="application/rss+xml" title="Hangar blog" href="{url(lang)}/feed.xml">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="Hangar">
<meta property="og:locale" content="{t['locale']}">
<meta property="og:url" content="{canon}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:image" content="{SITE}/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{SITE}/og.png">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
{FONTS}
<link rel="stylesheet" href="/assets/site.css">
{extra}</head>
<body>
'''
def load():
    posts = {'en': [], 'fr': []}
    for lang in posts:
        for f in sorted(glob.glob(os.path.join(ROOT, 'blog-src', lang, '*.html'))):
            s = open(f).read()
            m = re.match(r'\s*<!--(.*?)-->\s*', s, re.S)
            meta = json.loads(m.group(1)); meta['body'] = s[m.end():]
            meta['slug'] = os.path.splitext(os.path.basename(f))[0]; meta['lang'] = lang
            words = len(re.sub('<[^>]+>', ' ', meta['body']).split())
            meta['mins'] = max(1, round(words / 220))
            posts[lang].append(meta)
        posts[lang].sort(key=lambda p: p['date'], reverse=True)
    return posts
BANNERS = ('ember', 'deep', 'europe', 'sodium', 'night')
def banner(p):
    """Ambiance du bandeau : champ « banner » de l'article, sinon choisie d'après son nom (stable d'un build à l'autre)."""
    b = p.get('banner')
    return b if b in BANNERS else BANNERS[sum(map(ord, p['slug'])) % len(BANNERS)]
def article(p):
    lang, t = p['lang'], T[p['lang']]
    canon = url(lang, p['slug'])
    alt_href = f"{T[t['other']]['prefix']}/blog/{p['alt']}" if p.get('alt') else f"{T[t['other']]['prefix']}/blog"
    alts = [(lang, canon)]
    if p.get('alt'):
        alts.append((t['other'], SITE + alt_href))
        en = canon if lang == 'en' else SITE + alt_href
        alts.append(('x-default', en))
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "BlogPosting", "headline": p['title'], "description": p['description'], "datePublished": p['date'],
         "dateModified": p.get('updated', p['date']), "inLanguage": lang, "mainEntityOfPage": canon, "image": SITE + '/og.png',
         "author": {"@type": "Organization", "name": "Hangar", "url": SITE + '/'},
         "publisher": {"@type": "Organization", "name": "Hangar", "logo": {"@type": "ImageObject", "url": SITE + '/og.png'}}},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": t['home'], "item": SITE + t['prefix'] + '/'},
            {"@type": "ListItem", "position": 2, "name": t['blog'], "item": url(lang)},
            {"@type": "ListItem", "position": 3, "name": p['title'], "item": canon}]}]}
    extra = (f'<meta property="article:published_time" content="{p["date"]}">\n'
             f'<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>\n')
    tldr = ''.join(f'<li>{x}</li>' for x in p.get('tldr', []))
    src = ''.join(f'<li><a href="{esc(u)}" rel="nofollow noopener" target="_blank">{n}</a></li>' for n, u in p.get('sources', []))
    rel = ''.join(f'<li><a href="{h}">{n}</a></li>' for n, h in p.get('related', []))
    out = head(lang, p['title'] + ' · Hangar', p['description'], canon, alts, 'article', extra) + nav(lang, alt_href)
    out += f'''
<header class="phero">
 <canvas class="glass" data-preset="{banner(p)}" data-vignette></canvas>
 <canvas class="grain"></canvas>
 <div class="in">
  <div class="crumbs"><a href="{t['prefix']}/blog">{t['blog']}</a></div>
  <h1>{p['title']}</h1>
  <div class="meta"><time datetime="{p['date']}">{fdate(p['date'], lang)}</time> · {p['mins']} {t['min']} · {t['by']}</div>
 </div>
</header>
<main class="post under">
 {f'<aside class="tldr"><b>{t["tldr"]}</b><ul>{tldr}</ul></aside>' if tldr else ''}
 <article>
{p['body']}
 </article>
 <section class="cta"><canvas class="glass" data-preset="night"></canvas><div><h2>{t['cta_h']}</h2><p>{t['cta_p']}</p><a class="b1" href="#early-access" data-wl>{t['cta_b']}</a></div></section>
 {f'<section class="refs"><b>{t["sources"]}</b><ol>{src}</ol></section>' if src else ''}
 {f'<section class="refs next"><b>{t["related"]}</b><ul>{rel}</ul></section>' if rel else ''}
</main>
{footer(lang)}
<script src="/assets/site.js"></script>
</body>
</html>
'''
    return out
def index(lang, posts):
    t = T[lang]; canon = url(lang)
    alts = [('en', url('en')), ('fr', url('fr')), ('x-default', url('en'))]
    items = ''.join(f'<a class="item" href="{t["prefix"]}/blog/{p["slug"]}"><span class="thumb"><canvas class="glass" data-preset="{banner(p)}"></canvas></span><span class="txt"><time datetime="{p["date"]}">{fdate(p["date"], lang)} · {p["mins"]} {t["min"]}</time><h2>{p["title"]}</h2><p>{p["description"]}</p></span></a>' for p in posts)
    return (head(lang, t['index_title'], t['index_desc'], canon, alts) + nav(lang, f"{T[t['other']]['prefix']}/blog") +
            f'\n<main class="post blogidx">\n <header class="bhead"><div class="kick">{t["blog"]}</div><h1>{t["index_h1"]}</h1>\n <p class="lead2">{t["index_sub"]}</p></header>\n <div class="list">{items}</div>\n</main>\n{footer(lang)}\n<script src="/assets/site.js"></script>\n</body>\n</html>\n')
def feed(lang, posts):
    t = T[lang]
    from email.utils import format_datetime
    from datetime import datetime, timezone
    it = ''.join(f'<item><title>{esc(p["title"])}</title><link>{url(lang, p["slug"])}</link><guid>{url(lang, p["slug"])}</guid>'
                 f'<pubDate>{format_datetime(datetime.fromisoformat(p["date"]).replace(tzinfo=timezone.utc))}</pubDate><description>{esc(p["description"])}</description></item>' for p in posts)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel><title>Hangar blog</title><link>{url(lang)}</link><description>{esc(t["index_desc"])}</description><language>{lang}</language>{it}</channel></rss>\n'
def between(s, a, b, new):
    if a in s: return s[:s.index(a)] + a + new + s[s.index(b):]
    return None
def main():
    posts = load()
    for lang, ps in posts.items():
        d = os.path.join(ROOT, ('fr/' if lang == 'fr' else '') + 'blog'); os.makedirs(d, exist_ok=True)
        for p in ps: open(os.path.join(d, p['slug'] + '.html'), 'w').write(article(p))
        open(os.path.join(d, 'index.html'), 'w').write(index(lang, ps))
        open(os.path.join(d, 'feed.xml'), 'w').write(feed(lang, ps))
    # sitemap
    sm = os.path.join(ROOT, 'sitemap.xml'); s = open(sm).read()
    urls = [(url(l), max([p['date'] for p in posts[l]] or ['2026-12-09'])) for l in posts] + [(url(p['lang'], p['slug']), p.get('updated', p['date'])) for l in posts for p in posts[l]]
    block = '\n' + ''.join(f'  <url><loc>{u}</loc><lastmod>{d}</lastmod></url>\n' for u, d in urls) + '  '
    if '<!--BLOG-->' not in s: s = s.replace('</urlset>', '  <!--BLOG--><!--/BLOG-->\n</urlset>')
    s = between(s, '<!--BLOG-->', '<!--/BLOG-->', block); open(sm, 'w').write(s)
    # llms.txt
    lt = os.path.join(ROOT, 'llms.txt'); s = open(lt).read()
    lines = '\n'.join(f'- [{p["title"]}]({url("en", p["slug"])}): {p["description"]}' for p in posts['en'])
    if '<!--BLOG-->' not in s: s = s.rstrip('\n') + '\n\n## Blog\n\n<!--BLOG--><!--/BLOG-->\n'
    s = between(s, '<!--BLOG-->', '<!--/BLOG-->', '\n' + lines + '\n'); open(lt, 'w').write(s)
    print({l: [p['slug'] for p in ps] for l, ps in posts.items()})
main()
