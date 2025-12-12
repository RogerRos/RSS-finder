#!/usr/bin/env python3
import sys
import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

COMMON_FEED_PATHS = [
    "/rss", "/rss.xml", "/feed", "/feed.xml", "/atom.xml",
    "/index.xml", "/feeds/posts/default",  # común en Blogger
]

FEED_MIME_HINTS = {
    "application/rss+xml",
    "application/atom+xml",
    "application/xml",
    "text/xml",
    "application/rdf+xml",
}

def norm_url(u: str) -> str:
    u = u.strip()
    if not u:
        return u
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    return u

def fetch(client: httpx.Client, url: str) -> httpx.Response | None:
    try:
        r = client.get(url, follow_redirects=True)
        return r
    except Exception:
        return None

def looks_like_feed(content: str) -> bool:
    c = content.lstrip()
    # RSS 2.0, RSS 1.0/RDF, Atom
    return (
        c.startswith("<?xml")
        or "<rss" in c[:5000].lower()
        or "<feed" in c[:5000].lower()
        or "<rdf:rdf" in c[:5000].lower()
    )

def validate_feed(client: httpx.Client, url: str) -> tuple[bool, str]:
    r = fetch(client, url)
    if r is None:
        return (False, "request_failed")

    if r.status_code >= 400:
        return (False, f"http_{r.status_code}")

    ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    text = r.text if r.text is not None else ""

    # A veces devuelven HTML pero el feed está embebido o hay redirect raro.
    # Validamos por contenido, no solo por Content-Type.
    if ct in FEED_MIME_HINTS or "xml" in ct or "rss" in ct or "atom" in ct:
        if looks_like_feed(text):
            return (True, ct or "content_validated")
        return (False, "mime_xml_but_not_feed")

    # Si el Content-Type es HTML pero el contenido es feed, lo aceptamos.
    if looks_like_feed(text):
        return (True, ct or "content_validated")

    return (False, f"not_feed_content_type_{ct or 'unknown'}")

def discover_from_html(client: httpx.Client, page_url: str) -> list[str]:
    r = fetch(client, page_url)
    if r is None or r.status_code >= 400:
        return []

    soup = BeautifulSoup(r.text, "lxml")
    feeds: list[str] = []

    # Estándar: <link rel="alternate" type="application/rss+xml" href="...">
    for link in soup.find_all("link"):
        rel = link.get("rel") or []
        rel = [x.lower() for x in rel] if isinstance(rel, list) else [str(rel).lower()]
        if "alternate" not in rel:
            continue

        t = (link.get("type") or "").lower().strip()
        href = (link.get("href") or "").strip()
        if not href:
            continue

        if "rss" in t or "atom" in t or "xml" in t:
            feeds.append(urljoin(page_url, href))

    # Algunos sitios usan <a> con “RSS” visible (menos fiable, pero útil como fallback)
    for a in soup.find_all("a"):
        txt = (a.get_text() or "").strip().lower()
        href = (a.get("href") or "").strip()
        if not href:
            continue
        if txt in {"rss", "atom", "feed"} or "rss" in href.lower() or "feed" in href.lower():
            feeds.append(urljoin(page_url, href))

    # Dedup conservando orden
    seen = set()
    out = []
    for f in feeds:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out

def root_url(u: str) -> str:
    p = urlparse(u)
    return f"{p.scheme}://{p.netloc}/"

def discover_from_common_paths(client: httpx.Client, base: str) -> list[str]:
    candidates = [urljoin(base, p) for p in COMMON_FEED_PATHS]
    return candidates

def discover_sitemaps_from_robots(client: httpx.Client, base: str) -> list[str]:
    robots = urljoin(base, "/robots.txt")
    r = fetch(client, robots)
    if r is None or r.status_code >= 400:
        return []
    sitemaps = []
    for line in r.text.splitlines():
        if line.lower().startswith("sitemap:"):
            sm = line.split(":", 1)[1].strip()
            if sm:
                sitemaps.append(sm)
    # Dedup
    seen = set()
    out = []
    for s in sitemaps:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out

def main():
    if len(sys.argv) < 2:
        print("Uso: discover_rss.py <url>")
        print("Ejemplo: discover_rss.py https://www.bbc.com/news")
        sys.exit(2)

    start_url = norm_url(sys.argv[1])
    base = root_url(start_url)

    with httpx.Client(timeout=12, headers={
        "User-Agent": "rss-discovery-bot/1.0 (+local; python-httpx)"
    }) as client:

        candidates: list[str] = []

        # 1) Desde HTML (método estándar)
        candidates.extend(discover_from_html(client, start_url))

        # 2) Rutas comunes desde la raíz
        candidates.extend(discover_from_common_paths(client, base))

        # 3) Sitemaps desde robots.txt (para inspección futura; aquí no parseamos el sitemap completo)
        sitemaps = discover_sitemaps_from_robots(client, base)

        # Dedup de candidatos
        seen = set()
        uniq_candidates = []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                uniq_candidates.append(c)

        valid = []
        invalid = []

        for c in uniq_candidates:
            ok, reason = validate_feed(client, c)
            if ok:
                valid.append((c, reason))
            else:
                invalid.append((c, reason))

        print(f"URL inicial: {start_url}")
        print(f"Base: {base}")
        if sitemaps:
            print("\nSitemaps detectados en robots.txt:")
            for sm in sitemaps:
                print(f"  - {sm}")

        if valid:
            print("\nFeeds RSS/Atom válidos encontrados:")
            for url, reason in valid:
                print(f"  - {url}   ({reason})")
        else:
            print("\nNo se detectaron feeds válidos con los métodos estándar.")

        # Opcional: muestra candidatos inválidos (útil para debug)
        if "--debug" in sys.argv:
            print("\nCandidatos probados (inválidos):")
            for url, reason in invalid:
                print(f"  - {url}   ({reason})")

if __name__ == "__main__":
    main()
