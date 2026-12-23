#!/usr/bin/env python3
"""Prepare the faithful ACL Anthology Nift project from upstream prepared data.

Reads the upstream repository's generated `build/data` JSON (produced by the
upstream Python library and `bin/create_hugo_data.py`), plus upstream static
assets/citation exports, and writes Nift content pages for papers, people,
volumes, venues, events, SIGs and the home page. The authoritative XML/JSON data
and upstream library remain untouched.
"""
from __future__ import annotations
import argparse, collections, html, json, os, shutil, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://aclanthology.org"

def esc(v): return html.escape(str(v or ""), quote=True)
def attr(v): return html.escape(str(v or ""), quote=True)

def write_if_changed(path: Path, text: str) -> bool:
    data = text.encode("utf-8")
    try:
        if path.exists() and path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True

def fm_page(title, desc, canonical, head="", template="templates/page.html", body=""):
    fm = ["---"]
    fm.append(f"title: {json.dumps(title, ensure_ascii=False)}")
    fm.append(f"description: {json.dumps(desc, ensure_ascii=False)}")
    fm.append(f"canonical: {json.dumps(canonical, ensure_ascii=False)}")
    fm.append(f"head: {json.dumps(head, ensure_ascii=False)}")
    fm.append(f"template: {json.dumps(template)}")
    fm.append("---")
    return "\n".join(fm) + "\n" + body

def tracked_entry(name, title, template="templates/page.html"):
    return {"name": name, "title": title, "template": template}

def load_json(path):
    with open(path, "rb") as f:
        return json.load(f)

def author_link(a, people_map=None):
    pid = a.get("id", "")
    full = (people_map.get(pid, {}) or {}).get("full") if people_map else None
    name = esc(full or a.get("full") or f"{a.get('first','')} {a.get('last','')}".strip())
    if pid:
        return f'<a href="/people/{esc(pid)}/">{name}</a>'
    return name

def author_links(authors, people_map=None):
    return ", ".join(author_link(a, people_map) for a in (authors or []))

def citation_meta(paper, volume, people_map):
    lines = [f"<meta name='citation_title' content='{attr(paper.get('title', ''))}'>"]
    for a in paper.get("author", []) or []:
        full = a.get("full") or (people_map.get(a.get("id"), {}) or {}).get("full") or f"{a.get('first','')} {a.get('last','')}".strip()
        lines.append(f"<meta name='citation_author' content='{attr(full)}'>")
    if volume:
        if volume.get("meta_journal_title"):
            lines.append(f"<meta name='citation_journal_title' content='{attr(volume.get('meta_journal_title'))}'>")
        else:
            lines.append(f"<meta name='citation_conference_title' content='{attr(volume.get('title', ''))}'>")
        for key, meta in [("meta_volume", "citation_volume"), ("meta_issue", "citation_issue"), ("meta_date", "citation_publication_date")]:
            if volume.get(key): lines.append(f"<meta name='{meta}' content='{attr(volume[key])}'>")
    if paper.get("pdf"): lines.append(f"<meta name='citation_pdf_url' content='{attr(paper['pdf'])}'>")
    if paper.get("page_first"): lines.append(f"<meta name='citation_firstpage' content='{attr(paper['page_first'])}'>")
    if paper.get("page_last"): lines.append(f"<meta name='citation_lastpage' content='{attr(paper['page_last'])}'>")
    if paper.get("doi"): lines.append(f"<meta name='citation_doi' content='{attr(paper['doi'])}'>")
    lines.append(f"<meta property='og:title' content='{attr(paper.get('title', ''))}'>")
    if paper.get("thumbnail"):
        lines.append(f"<meta property='og:image' content='{attr(paper['thumbnail'])}'>")
        lines.append("<meta property='og:image:alt' content='First page of paper PDF.'>")
    lines.append("<meta property='og:type' content='article'>")
    lines.append("<meta property='og:site_name' content='ACL Anthology'>")
    lines.append(f"<meta property='og:url' content='{attr(paper.get('url', ''))}'>")
    lines.append(f"<meta property='og:description' content='{attr((paper.get('author_string') or '') + '. ' + (paper.get('booktitle') or '') + '. ' + str(paper.get('year') or ''))}'>")
    return " ".join(lines)

def paper_body(paper, volume, people_map):
    pid = paper.get("paper_id", "")
    title = paper.get("title_html") or esc(paper.get("title", ""))
    authors = paper.get("author") or paper.get("editor") or []
    venue = ""
    if volume:
        venue = f'<a href="/volumes/{esc(volume.get("full_id", volume.get("id", "")))}/">{esc(volume.get("title", ""))}</a>'
    year = esc(paper.get("year", ""))
    links = []
    if paper.get("pdf"): links.append(f'<a class="btn btn-sm btn-primary" href="{attr(paper["pdf"])}">PDF</a>')
    if paper.get("doi"): links.append(f'<a class="btn btn-sm btn-outline-secondary" href="https://doi.org/{attr(paper["doi"])}">DOI</a>')
    for u in paper.get("urls", []) or []:
        links.append(f'<a class="btn btn-sm btn-outline-secondary" href="{attr(u.get("url"))}">{esc(u.get("type") or "External")}</a>')
    for att in paper.get("attachment", []) or []:
        links.append(f'<a class="btn btn-sm btn-outline-secondary" href="{attr(att.get("url"))}">{esc(att.get("filename") or att.get("type") or "Attachment")}</a>')
    abstract = paper.get("abstract_html") or "<p>No abstract available.</p>"
    bib = paper.get("bibtex") or ""
    cite_md = paper.get("citation_acl") or paper.get("citation") or ""
    attachments = ""
    if paper.get("award"):
        attachments += '<div class="alert alert-success"><strong>Awards:</strong> ' + "; ".join(esc(a.get("name", "")) for a in paper["award"]) + '</div>'
    if paper.get("editorial_note"):
        en = paper["editorial_note"]
        attachments += f'<div class="alert alert-warning"><strong>{esc(en.get("heading", "Editorial note"))}:</strong> {en.get("html", "")}</div>'
    if paper.get("erratum"):
        attachments += '<div class="alert alert-secondary"><strong>Errata:</strong> ' + ", ".join(f'<a href="{attr(e.get("url"))}">{esc(e.get("value"))}</a>' for e in paper["erratum"]) + '</div>'
    if paper.get("revision"):
        attachments += '<div class="alert alert-secondary"><strong>Revisions:</strong> ' + ", ".join(f'<a href="{attr(r.get("url"))}">{esc(r.get("value"))}</a>' for r in paper["revision"]) + '</div>'
    if paper.get("retracted") is not None:
        attachments += f'<div class="alert alert-danger"><strong>Retracted:</strong> {esc(paper.get("retracted") or "")}</div>'
    if paper.get("removed") is not None:
        attachments += f'<div class="alert alert-danger"><strong>Removed:</strong> {esc(paper.get("removed") or "")}</div>'
    return f'''<main class="container-xl py-4">
  <div class="acl-paper-header">
    <h1 class="acl-paper-title">{title}</h1>
    <p class="acl-paper-authors">{author_links(authors, people_map) if authors else "&nbsp;"}</p>
    <p class="text-muted">{venue}{" · " if venue and year else ""}<span>{year}</span></p>
    <p class="acl-paper-links">{' '.join(links)}</p>
  </div>
  {attachments}
  <section id="abstract" class="mb-4"><h2>Abstract</h2>{abstract}</section>
  <section id="cite" class="mb-4"><h2>Cite</h2><pre class="acl-cite" tabindex="0">{esc(bib)}</pre><pre class="acl-cite" tabindex="0">{esc(cite_md)}</pre></section>
  <section id="citation-files" class="mb-4"><h2>Citation files</h2>
    <p><a href="/volumes/{esc(paper.get("parent_volume_id", ""))}.bib">BibTeX</a> · <a href="/volumes/{esc(paper.get("parent_volume_id", ""))}.xml">MODS XML</a> · <a href="/volumes/{esc(paper.get("parent_volume_id", ""))}.enw">EndNote</a></p>
  </section>
  <section id="details" class="mb-4"><h2>Details</h2><dl class="row">
    <dt class="col-sm-3">Anthology ID</dt><dd class="col-sm-9"><code>{esc(pid)}</code></dd>
    <dt class="col-sm-3">Volume</dt><dd class="col-sm-9"><a href="/volumes/{esc(paper.get("parent_volume_id", ""))}/">{esc(paper.get("parent_volume_id", ""))}</a></dd>
    {f'<dt class="col-sm-3">Pages</dt><dd class="col-sm-9">{esc(paper.get("pages"))}</dd>' if paper.get("pages") else ''}
    {f'<dt class="col-sm-3">Language</dt><dd class="col-sm-9">{esc(paper.get("language"))}</dd>' if paper.get("language") else ''}
    {f'<dt class="col-sm-3">Venues</dt><dd class="col-sm-9">{esc(", ".join(paper.get("venue", []) or []))}</dd>' if paper.get("venue") else ''}
  </dl></section>
</main>'''

def person_body(person, papers_map, people_map):
    pid = person.get("id") or person.get("slug")
    full = person.get("full") or pid
    name_variants = person.get("name_variants") or []
    variants = person.get("variant_entries") or []
    papers = sorted(person.get("papers", []), key=lambda x: (papers_map.get(x, {}).get("year") or "", x), reverse=True) if isinstance(person.get("papers"), list) else []
    coauthors = person.get("coauthors") or []
    rows = []
    for x in papers:
        p = papers_map.get(x)
        if not p: continue
        rows.append(f'<li><a href="/{esc(x)}/">{esc(p.get("title") or x)}</a> <span class="text-muted">({esc(p.get("year") or "")}, {esc(p.get("booktitle") or "")})</span></li>')
    co = []
    for cid, cnt in coauthors[:200]:
        cp = people_map.get(cid)
        if cp:
            co.append(f'<a href="/people/{esc(cid)}/">{esc(cp.get("full") or cid)}</a> ({cnt})')
    venues = ", ".join(f"{esc(v)}({n})" for v, n in (person.get("venues") or []))
    orcid = person.get("orcid")
    orcid_html = f'<p><a href="https://orcid.org/{esc(orcid)}">ORCID {esc(orcid)}</a></p>' if orcid else ''
    alias_html = ""
    if variants:
        alias_html = '<p class="text-muted">Also published as: ' + ", ".join(esc(v.get("full") or f"{v.get('first','')} {v.get('last','')}") for v in variants[:50]) + '</p>'
    return f'''<main class="container-xl py-4">
  <h1>{esc(full)}</h1>
  {orcid_html}
  <p class="text-muted">Person ID: <code>{esc(pid)}</code></p>
  {alias_html}
  <p>Venues: {venues or "—"}</p>
  <p>Publications: <strong>{len(papers)}</strong></p>
  <section id="papers"><h2>Publications</h2><ul class="acl-paper-list">{''.join(rows) or '<li>No publications listed.</li>'}</ul></section>
  <section id="coauthors" class="mt-4"><h2>Co-authors</h2><p>{', '.join(co) or "—"}</p></section>
</main>'''

def volume_body(vid, volume, papers_map, people_map, events_map, venues_map):
    title = volume.get("title_html") or esc(volume.get("title", ""))
    editors = author_links(volume.get("editor", []), people_map)
    rows = []
    for pid in volume.get("papers", []):
        p = papers_map.get(pid)
        if p:
            rows.append(f'<li><a href="/{esc(pid)}/">{esc(p.get("title") or pid)}</a> <span class="text-muted">{p.get("authors_short") or ""}</span></li>')
    event_links = ", ".join(f'<a href="/events/{esc(e)}/">{esc(e)}</a>' for e in (volume.get("events") or []))
    venue_links = ", ".join(f'<a href="/venues/{esc((venues_map.get(v) or {}).get("slug", v))}/">{esc((venues_map.get(v) or {}).get("name", v))}</a>' for v in (volume.get("venues") or []))
    sig_links = ", ".join(esc(s) for s in (volume.get("sigs") or []))
    extra = ""
    for k, label in [("address","Address"),("publisher","Publisher"),("doi","DOI"),("isbn","ISBN"),("month","Month"),("shortbooktitle","Short title")]:
        if volume.get(k):
            val = volume[k]
            if k == "doi": val = f'<a href="https://doi.org/{esc(val)}">{esc(val)}</a>'
            else: val = esc(val)
            extra += f'<dt class="col-sm-3">{label}</dt><dd class="col-sm-9">{val}</dd>'
    return f'''<main class="container-xl py-4">
  <nav aria-label="breadcrumb"><a href="/volumes/">Volumes</a></nav>
  <h1>{title}</h1>
  {f'<p class="text-muted">Editors: {editors}</p>' if editors else ''}
  <p>{f'Venues: {venue_links}' if venue_links else ''} {f' · Events: {event_links}' if event_links else ''} {f' · SIGs: {sig_links}' if sig_links else ''}</p>
  <p><a class="btn btn-sm btn-primary" href="/volumes/{esc(vid)}.bib">BibTeX</a> <a class="btn btn-sm btn-outline-secondary" href="/volumes/{esc(vid)}.xml">MODS XML</a> <a class="btn btn-sm btn-outline-secondary" href="/volumes/{esc(vid)}.enw">EndNote</a></p>
  <dl class="row">{extra}</dl>
  <p><strong>{volume.get("paper_count", len(rows))}</strong> papers · <strong>{volume.get("author_count", 0)}</strong> authors</p>
  <section id="papers"><h2>Papers</h2><ul class="acl-paper-list">{''.join(rows)}</ul></section>
</main>'''

def venue_body(slug, venue, volumes_map):
    rows = []
    for year in sorted(venue.get("volumes_by_year", {}), reverse=True):
        vids = venue["volumes_by_year"][year]
        for vid in vids:
            if isinstance(vid, dict):
                rows.append(f'<li>{esc(vid.get("name", ""))} <a href="{attr(vid.get("url"))}">external</a></li>')
                continue
            v = volumes_map.get(vid, {})
            rows.append(f'<li><a href="/volumes/{esc(vid)}/">{esc(v.get("title", vid))}</a> <span class="text-muted">{esc(str(year))} · {v.get("paper_count", "")} papers</span></li>')
    return f'''<main class="container-xl py-4">
  <nav aria-label="breadcrumb"><a href="/venues/">Venues</a></nav>
  <h1>{esc(venue.get("name", slug))}</h1>
  <p class="text-muted">Acronym: {esc(venue.get("acronym", ""))} · Type: {esc(venue.get("type", ""))} · ID: <code>{esc(slug)}</code></p>
  {f'<p><a href="{attr(venue.get("url"))}">External site</a></p>' if venue.get("url") else ''}
  <p>{len(venue.get("volumes_by_year", {}))} years · {sum(len(v) for v in venue.get("volumes_by_year", {}).values())} volume entries</p>
  <section id="volumes"><h2>Volumes</h2><ul class="acl-volume-list">{''.join(rows)}</ul></section>
</main>'''

def event_body(eid, event, volumes_map, venues_map):
    rows = []
    for vid in event.get("volumes", []):
        v = volumes_map.get(vid, {})
        rows.append(f'<li><a href="/volumes/{esc(vid)}/">{esc(v.get("title", vid))}</a> <span class="text-muted">{v.get("paper_count", "")} papers</span></li>')
    venue = event.get("venue")
    venue_link = f'<a href="/venues/{esc((venues_map.get(venue) or {}).get("slug", venue))}/">{esc((venues_map.get(venue) or {}).get("name", venue))}</a>' if venue else ''
    return f'''<main class="container-xl py-4">
  <nav aria-label="breadcrumb"><a href="/events/">Events</a></nav>
  <h1>{esc(event.get("title", eid))}</h1>
  <p class="text-muted">Year: {esc(event.get("year", ""))} · Venue: {venue_link} · {event.get("paper_count", 0)} papers</p>
  <p>Volumes: <strong>{event.get("volume_count", len(rows))}</strong> · Authors: <strong>{event.get("author_count", 0)}</strong></p>
  <section id="volumes"><h2>Volumes</h2><ul class="acl-volume-list">{''.join(rows)}</ul></section>
</main>'''

def sig_body(slug, sig, volumes_map):
    rows = []
    for year in sorted(sig.get("volumes_by_year", {}), reverse=True):
        for vid in sig["volumes_by_year"][year]:
            if isinstance(vid, dict):
                rows.append(f'<li>{esc(vid.get("name", ""))} <a href="{attr(vid.get("url"))}">external</a></li>')
                continue
            v = volumes_map.get(vid, {})
            rows.append(f'<li><a href="/volumes/{esc(vid)}/">{esc(v.get("title", vid))}</a> <span class="text-muted">{esc(str(year))} · {v.get("paper_count", "")} papers</span></li>')
    return f'''<main class="container-xl py-4">
  <nav aria-label="breadcrumb"><a href="/sigs/">SIGs</a></nav>
  <h1>{esc(sig.get("name", slug))}</h1>
  <p class="text-muted">Acronym: {esc(sig.get("acronym", ""))} · ID: <code>{esc(slug)}</code></p>
  {f'<p><a href="{attr(sig.get("url"))}">External site</a></p>' if sig.get("url") else ''}
  <section id="volumes"><h2>Volumes</h2><ul class="acl-volume-list">{''.join(rows)}</ul></section>
</main>'''

def home_body(homepage, venues_map):
    stats = [("Papers", homepage.get("paper_count", 0)), ("Authors", homepage.get("author_count", 0)), ("Volumes", homepage.get("volume_count", 0)), ("Venues", homepage.get("venue_count", 0))]
    stat_html = "".join(f'<div class="col"><div class="card text-center"><div class="card-body"><div class="display-6">{v:,}</div><div>{esc(k)}</div></div></div></div>' for k,v in stats)
    venue_rows = []
    for vid, v in sorted(venues_map.items(), key=lambda kv: (str(kv[1].get("homepage_group", 9)), kv[1].get("homepage_sort_key", kv[0])))[:200]:
        venue_rows.append(f'<li><a href="/venues/{esc(v.get("slug", vid))}/">{esc(v.get("name", vid))}</a> <span class="text-muted">{esc(v.get("acronym", ""))}</span></li>')
    return f'''<main class="container-xl py-4">
  <h1>ACL Anthology</h1>
  <p class="lead">The ACL Anthology is a digital archive of research papers in computational linguistics and natural language processing, maintained by the Association for Computational Linguistics.</p>
  <div class="row row-cols-2 row-cols-md-4 g-3 my-4">{stat_html}</div>
  <p><a class="btn btn-primary" href="/search/">Search the Anthology</a> <a class="btn btn-outline-secondary" href="/people/">Author directory</a> <a class="btn btn-outline-secondary" href="/volumes/">Volumes</a> <a class="btn btn-outline-secondary" href="/venues/">Venues</a> <a class="btn btn-outline-secondary" href="/events/">Events</a> <a class="btn btn-outline-secondary" href="/sigs/">SIGs</a></p>
  <section id="venues"><h2>Venues</h2><ul class="acl-venue-list">{''.join(venue_rows)}</ul></section>
  <section id="about" class="mt-4"><h2>About this experiment</h2><p>Static catalogue migrated to Nift from the pinned upstream data. Live search, citation exports and the authoritative data workflow remain upstream components. See <a href="/info/development/">development notes</a>.</p></section>
</main>'''

STATE_PATH = ROOT / ".nift/prepare-state.json"
STATE_SCHEMA = 1


def file_sig(path: Path):
    try:
        st = path.stat()
        return [st.st_mtime_ns, st.st_size]
    except OSError:
        return None


def load_state():
    try:
        st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if st.get("schema") == STATE_SCHEMA:
            return st
    except (OSError, ValueError, TypeError):
        pass
    return None


def save_state(st):
    text = json.dumps(st, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    write_if_changed(STATE_PATH, text)


def record_fp(obj):
    import hashlib
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def compact_paper(pid, p):
    authors = p.get("author") or p.get("editor") or []
    aid = [a.get("id", "") for a in authors]
    return {
        "title": p.get("title") or pid,
        "year": p.get("year"),
        "booktitle": p.get("booktitle") or "",
        "url": p.get("url") or f"{SITE}/{pid}/",
        "vid": p.get("parent_volume_id", ""),
        "venue": p.get("venue", []),
        "authors": aid,
        "authors_short": ", ".join(a.get("full") or f"{a.get('first','')} {a.get('last','')}".strip() for a in authors[:6]),
    }


def page_paper(pid, p, vol, people, pages, tracked_append=None):
    url = p.get("url") or f"{SITE}/{pid}/"
    head = citation_meta(p, vol, people)
    body = paper_body(p, vol, people)
    text = fm_page((p.get("title") or pid) + " - ACL Anthology", (p.get("title") or pid) + " — " + (p.get("author_string") or "") + ", " + str(p.get("year") or ""), url, head, "templates/paper.html", body)
    return write_if_changed(pages/pid/"index.html", text)


def page_person(pid, person, papers_map, people, pages):
    body = person_body(person, papers_map, people)
    text = fm_page((person.get("full") or pid) + " - ACL Anthology", "Publications by " + (person.get("full") or pid) + " in the ACL Anthology", f"{SITE}/people/{pid}/", "", "templates/page.html", body)
    return write_if_changed(pages/"people"/pid/"index.html", text)


def page_volume(vid, vol, papers_map, people, events, venues, pages):
    body = volume_body(vid, vol, papers_map, people, events, venues)
    text = fm_page((vol.get("title") or vid) + " - ACL Anthology", "Volume " + vid + " — ACL Anthology", f"{SITE}/volumes/{vid}/", "", "templates/page.html", body)
    return write_if_changed(pages/"volumes"/vid/"index.html", text)


def page_venue(slug, venue, volumes, pages):
    body = venue_body(slug, venue, volumes)
    text = fm_page((venue.get("name") or slug) + " - ACL Anthology", "Venue " + (venue.get("name") or slug), f"{SITE}/venues/{venue.get('slug', slug)}/", "", "templates/page.html", body)
    return write_if_changed(pages/"venues"/venue.get("slug", slug)/"index.html", text)


def page_event(eid, event, volumes, venues, pages):
    body = event_body(eid, event, volumes, venues)
    text = fm_page((event.get("title") or eid) + " - ACL Anthology", "Event " + eid, f"{SITE}/events/{eid}/", "", "templates/page.html", body)
    return write_if_changed(pages/"events"/eid/"index.html", text)


def page_sig(slug, sig, volumes, pages):
    body = sig_body(slug, sig, volumes)
    text = fm_page((sig.get("name") or slug) + " - ACL Anthology", "SIG " + (sig.get("name") or slug), f"{SITE}/sigs/{sig.get('slug', slug)}/", "", "templates/page.html", body)
    return write_if_changed(pages/"sigs"/sig.get("slug", slug)/"index.html", text)


def link_static(src: Path, dst: Path):
    if src.is_symlink() or not src.is_file(): return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists():
            if dst.stat().st_size == src.stat().st_size and dst.stat().st_mtime_ns == src.stat().st_mtime_ns:
                return False
            dst.unlink()
        os.link(src, dst)
    except OSError:
        try: shutil.copy2(src, dst)
        except Exception: return False
    return True


def sync_static(up: Path):
    src = up/"build/website"; dst = ROOT/"public"
    n = 0
    if not src.exists(): return 0
    # top-level static files except generated home/sitemaps
    for f in src.iterdir():
        if f.is_file() and f.name != "index.html":
            n += int(link_static(f, dst/f.name))
    # asset / static-page directories
    for d in ["css", "fonts", "images", "js", "info", "faq", "posts", "search", "submit-attachment", "categories", "papers", "tags"]:
        sp = src/d
        if sp.is_dir():
            for f in sp.rglob("*"):
                if f.is_file() and not f.is_symlink():
                    n += int(link_static(f, dst/d/f.relative_to(sp)))
    # section index files and directory listing data (not entity subpages)
    for d in ["people", "volumes", "venues", "events", "sigs"]:
        sp = src/d
        if sp.is_dir():
            for f in sp.iterdir():
                if f.is_file() and not f.is_symlink():
                    n += int(link_static(f, dst/d/f.name))
    # citation export files (generated by upstream; hardlinked as compatibility stage)
    de = up/"build/data-export"
    if de.is_dir():
        for f in de.iterdir():
            if f.is_file() and not f.is_symlink():
                n += int(link_static(f, dst/f.name))
        vd = de/"volumes"
        if vd.is_dir():
            for f in vd.iterdir():
                if f.is_file() and not f.is_symlink():
                    n += int(link_static(f, dst/"volumes"/f.name))
    # stable CSS alias
    css_src = next((dst/"css").glob("main.min.*.css"), None) if (dst/"css").exists() else None
    if css_src:
        dp = dst/"css/acl.css"
        try:
            if not dp.exists() or dp.read_bytes() != css_src.read_bytes():
                shutil.copy2(css_src, dp); n += 1
        except Exception: pass
    return n


def write_person_aliases(people, pages, people_meta):
    import html as _html
    pub = ROOT / "public"
    for pid, person in people.items():
        aliases = person.get("aliases", []) or []
        old_aliases = (people_meta.get(pid, {}) or {}).get("aliases", []) if people_meta else []
        for alias in aliases:
            if not alias or alias == pid:
                continue
            target = f"/people/{pid}/"
            text = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Redirecting to {_html.escape(str(person.get("full") or pid))}</title><link rel="canonical" href="{SITE}{target}"><meta http-equiv="refresh" content="0; url={target}"><script>location.replace("{target}");</script></head><body><p>Moved to <a href="{target}">{target}</a>.</p></body></html>\n'
            write_if_changed(pub/"people"/alias/"index.html", text)
        for old in set(old_aliases) - set(aliases):
            pth = pub/"people"/old/"index.html"
            if pth.exists():
                try: pth.unlink()
                except OSError: pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default=os.environ.get("UPSTREAM_DIR", "/root/src/acl-anthology"))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--timings", action="store_true")
    ap.add_argument("--sync-static", action="store_true")
    a = ap.parse_args()
    t0 = time.time(); up = Path(a.upstream); data = up/"build/data"; pages = ROOT/"content"
    (ROOT/"public").mkdir(exist_ok=True)
    state = None if (a.full or a.limit is not None) else load_state()
    incremental = state is not None
    # Load small indexes; people.json is loaded lazily when people pages change.
    volumes = load_json(data/"volumes.json")
    venues = load_json(data/"venues.json")
    events = load_json(data/"events.json")
    sigs = load_json(data/"sigs.json")
    homepage = load_json(data/"homepage.json")
    for pid, v in volumes.items(): v["full_id"] = pid
    people_sig = file_sig(data/"people.json")
    if incremental:
        old_papers = state.get("papers", {})
        papers_meta = dict(old_papers)
        people_meta = dict(state.get("people", {}))
        people_changed = state.get("people_file") != people_sig
        if people_changed:
            people = load_json(data/"people.json")
            for pid, p in people.items(): p["id"] = pid
        else:
            people = {pid: {"id": pid, "full": m.get("title") or pid} for pid, m in people_meta.items()}
    else:
        old_papers = {}; papers_meta = {}; people_meta = {}
        people = load_json(data/"people.json")
        for pid, p in people.items(): p["id"] = pid
        people_changed = True
    people_count = len(people) if not incremental else len(people_meta)
    t_load = time.time()-t0
    # Paper collection files
    file_sigs = {}
    changed_papers = set(); removed_papers = set(); rendered_papers = 0; affected_people = set(); affected_volumes = set(); affected_papers = set()
    coll_files = sorted((data/"papers").glob("*.json"))
    if a.limit is not None:
        # limited deterministic subset for smoke tests
        coll_files = coll_files[:8]
    old_files = state.get("paper_files", {}) if incremental else {}
    for cp in coll_files:
        rel = cp.name; sig = file_sig(cp); file_sigs[rel] = sig
        if incremental and old_files.get(rel) == sig:
            continue
        coll = load_json(cp)
        new_file_ids = set(coll)
        if incremental:
            old_file_ids = {pid for pid, o in old_papers.items() if o.get("meta", {}).get("f") == rel}
            for pid in old_file_ids - new_file_ids:
                old = papers_meta.pop(pid, None)
                if old:
                    (pages/pid/"index.html").unlink(missing_ok=True)
                    (ROOT/"public"/pid/"index.html").unlink(missing_ok=True)
                    removed_papers.add(pid)
                    meta = old.get("meta", {})
                    for aid in meta.get("authors", []):
                        if aid: affected_people.add(aid)
                    if meta.get("vid"): affected_volumes.add(meta["vid"])
        for pid, p in coll.items():
            if a.limit is not None and len(papers_meta) >= a.limit: break
            fp = record_fp(p)
            old = papers_meta.get(pid)
            if incremental and old is not None and old.get("fp") == fp:
                continue
            vol = volumes.get(p.get("parent_volume_id", ""), {})
            page_paper(pid, p, vol, people, pages); rendered_papers += 1
            new_meta = compact_paper(pid, p); new_meta["f"] = rel
            old_meta = old.get("meta") if old else None
            changed_papers.add(pid)
            if old is None or old_meta != new_meta:
                # dependents only when listing-relevant metadata changed
                for aid in set((old_meta or {}).get("authors", []) + new_meta.get("authors", [])):
                    if aid: affected_people.add(aid)
                for vid in {(old_meta or {}).get("vid", ""), new_meta.get("vid", "")}:
                    if vid: affected_volumes.add(vid)
            papers_meta[pid] = {"fp": fp, "meta": new_meta}
        if a.limit is not None and len(papers_meta) >= a.limit: break
    papers_map = {k:v.get("meta",{}) for k,v in papers_meta.items()}
    # People pages
    t_people = time.time()
    if a.limit is not None:
        people_items = list(people.items())[:a.limit]
    else:
        people_items = list(people.items())
    if people_changed:
        # Render all people on full/initial; on incremental render changed only by fp
        if incremental:
            cur_pids = set(people)
            old_people_meta = people_meta
            for pid, person in people_items:
                fp = record_fp(person)
                old = old_people_meta.get(pid)
                if old is not None and old.get("fp") == fp:
                    continue
                page_person(pid, person, papers_map, people, pages)
                new = {"fp": fp, "title": person.get("full") or pid, "pids": person.get("papers", [])}
                # if name/title changed, affected papers
                if old is None or old.get("title") != new["title"]:
                    for x in set((old or {}).get("pids", []) + new["pids"]):
                        affected_papers.add(x)
                for x in set((old or {}).get("pids", []) + new["pids"]):
                    if x not in papers_meta: continue
                people_meta[pid] = new
            write_person_aliases({pid: people[pid] for pid in people if pid in people_meta}, pages, people_meta)
            for pid, person in people_items:
                if pid in people_meta:
                    people_meta[pid]["aliases"] = person.get("aliases", []) or []
            for pid in set(old_people_meta) - cur_pids:
                old_aliases = old_people_meta.get(pid, {}).get("aliases", []) or []
                for old in old_aliases:
                    (ROOT/"public"/"people"/old/"index.html").unlink(missing_ok=True)
                people_meta.pop(pid, None)
                (pages/"people"/pid/"index.html").unlink(missing_ok=True)
                (ROOT/"public"/"people"/pid/"index.html").unlink(missing_ok=True)
        else:
            people_meta = {}
            for pid, person in people_items:
                page_person(pid, person, papers_map, people, pages)
                people_meta[pid] = {"fp": record_fp(person), "title": person.get("full") or pid, "pids": person.get("papers", [])}
            write_person_aliases(people, pages, people_meta)
            for pid, person in people_items:
                people_meta[pid]["aliases"] = person.get("aliases", []) or []
    # Re-render paper pages whose author names changed in people.json
    if affected_papers:
        wanted = set(affected_papers)
        by_file = collections.defaultdict(set)
        for pid in wanted:
            m = papers_meta.get(pid, {}).get("meta", {})
            if m.get("f"): by_file[m["f"]].add(pid)
        for rel, pids in by_file.items():
            cp = data/"papers"/rel
            if not cp.exists(): continue
            try: coll = load_json(cp)
            except Exception: continue
            for pid in pids:
                if pid in coll:
                    p = coll[pid]; vol = volumes.get(p.get("parent_volume_id", ""), {})
                    page_paper(pid, p, vol, people, pages); rendered_papers += 1
    t_people_s = time.time()-t_people
    # Volumes/venues/events/sigs/home
    t_global = time.time()
    vol_sig = file_sig(data/"volumes.json"); venues_sig = file_sig(data/"venues.json"); events_sig = file_sig(data/"events.json"); sigs_sig = file_sig(data/"sigs.json")
    vol_changed = (not incremental) or state.get("volumes_file") != vol_sig
    venues_changed = (not incremental) or state.get("venues_file") != venues_sig
    events_changed = (not incremental) or state.get("events_file") != events_sig
    sigs_changed = (not incremental) or state.get("sigs_file") != sigs_sig
    any_change = bool(changed_papers or removed_papers or people_changed or vol_changed or venues_changed or events_changed or sigs_changed or affected_people or affected_volumes)
    papers_map = {k:v.get("meta",{}) for k,v in papers_meta.items()}
    if vol_changed:
        for vid, vol in volumes.items(): page_volume(vid, vol, papers_map, people, events, venues, pages)
        if incremental:
            # refresh venues/events that may list changed volume titles/counts
            for slug, venue in venues.items(): page_venue(slug, venue, volumes, pages)
            for eid, event in events.items(): page_event(eid, event, volumes, venues, pages)
    elif affected_volumes:
        for vid in affected_volumes:
            if vid in volumes: page_volume(vid, volumes[vid], papers_map, people, events, venues, pages)
    if venues_changed or vol_changed:
        for slug, venue in venues.items(): page_venue(slug, venue, volumes, pages)
    if events_changed or vol_changed:
        for eid, event in events.items(): page_event(eid, event, volumes, venues, pages)
    if sigs_changed:
        for slug, sig in sigs.items(): page_sig(slug, sig, volumes, pages)
    # Home
    homepage2 = dict(homepage)
    homepage2["paper_count"] = len(papers_meta); homepage2["author_count"] = len(people) if people_changed else len(people_meta); homepage2["volume_count"] = len(volumes); homepage2["venue_count"] = len(venues)
    write_if_changed(pages/"index.html", fm_page("ACL Anthology", "ACL Anthology: computational linguistics research papers", SITE + "/", "", "templates/page.html", home_body(homepage2, venues)))
    t_global_s = time.time()-t_global
    # tracked metadata (skip entirely on a no-op)
    t_track = time.time()
    if incremental and not any_change:
        tracked_len = len(papers_meta) + len(people_meta) + len(volumes) + len(venues) + len(events) + len(sigs) + 1
        tracked_written = False
        tracked = None
    else:
        tracked = [tracked_entry("/", "ACL Anthology")]
        for pid in sorted(papers_meta):
            tracked.append(tracked_entry(pid + "/", papers_meta[pid]["meta"].get("title") or pid, "templates/paper.html"))
        for pid in sorted(people_meta):
            tracked.append(tracked_entry(f"people/{pid}/", people_meta[pid].get("title") or pid))
        for vid in sorted(volumes):
            tracked.append(tracked_entry(f"volumes/{vid}/", volumes[vid].get("title") or vid))
        for slug, v in sorted(venues.items()):
            tracked.append(tracked_entry(f"venues/{v.get('slug', slug)}/", v.get("name") or slug))
        for eid, e in sorted(events.items()):
            tracked.append(tracked_entry(f"events/{eid}/", e.get("title") or eid))
        for slug, s in sorted(sigs.items()):
            tracked.append(tracked_entry(f"sigs/{s.get('slug', slug)}/", s.get("name") or slug))
        tracked_len = len(tracked)
        write_if_changed(ROOT/".nift/tracked.json", json.dumps({"tracked": tracked}, ensure_ascii=False, separators=(",",":")) + "\n")
    t_track_s = time.time()-t_track
    # Static compatibility sync
    n_static = 0
    if a.limit is None and (not incremental or a.sync_static):
        n_static = sync_static(up)
    # Save state
    if a.limit is None and (not incremental or any_change or people_changed or vol_changed or venues_changed or events_changed or sigs_changed or changed_papers or removed_papers):
        state_out = {"schema": STATE_SCHEMA, "paper_files": file_sigs, "papers": papers_meta,
                     "people_file": people_sig, "people": people_meta,
                     "volumes_file": vol_sig, "venues_file": venues_sig, "events_file": events_sig, "sigs_file": sigs_sig}
        t_state = time.time(); save_state(state_out); t_state_s = time.time()-t_state
    else: t_state_s = 0
    meta = {"upstream_commit": "52af33d12cd14ff3fb543df3fd6ff2b00953ffce", "papers": len(papers_meta), "people": len(people) if people_changed else len(people_meta), "volumes": len(volumes), "venues": len(venues), "events": len(events), "sigs": len(sigs), "tracked": tracked_len if incremental and not any_change else len(tracked), "static_files": n_static, "changed_papers": len(changed_papers), "removed_papers": len(removed_papers), "rendered_papers": rendered_papers, "incremental": incremental, "seconds": round(time.time()-t0,2)}
    write_if_changed(ROOT/"data_manifest.json", json.dumps(meta, indent=2, sort_keys=True) + "\n")
    if a.timings:
        print("PREP_TIMINGS " + json.dumps({"load_s": round(t_load,3), "people_s": round(t_people_s,3), "global_s": round(t_global_s,3), "tracked_s": round(t_track_s,3), "state_s": round(t_state_s,3), "total_s": round(time.time()-t0,3)}, sort_keys=True))
    if not a.quiet: print(json.dumps(meta, sort_keys=True))

if __name__ == "__main__": main()
