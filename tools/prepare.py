#!/usr/bin/env python3
"""Authoritative ACL Anthology -> Nift publication pipeline.

This tool establishes the publication pipeline directly from the pinned
upstream repository's authoritative data/xml and data/json inputs.  It performs
an incremental authoritative sync (data, citations and search indexes), then
renders the Nift content pages and compatibility static assets.  No previously
generated Hugo output is required.

Run with the upstream checkout's Python environment (the script re-executes
itself with $UPSTREAM/.venv/bin/python when needed).
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://aclanthology.org"
TEMPLATE_PAGE = "templates/page.html"
TEMPLATE_PAPER = "templates/paper.html"
TOOLS_DIR = Path(__file__).resolve().parent


def cli_value(flag, default):
    for i, a in enumerate(sys.argv):
        if a == flag and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return default


UPSTREAM_DEFAULT = cli_value("--upstream", os.environ.get("UPSTREAM_DIR", "/root/src/acl-anthology"))

if importlib.util.find_spec("acl_anthology") is None:
    venv_py = Path(UPSTREAM_DEFAULT) / ".venv/bin/python"
    if venv_py.exists() and os.environ.get("NIFT_PREPARE_REEXEC") != "1":
        env = dict(os.environ)
        env["NIFT_PREPARE_REEXEC"] = "1"
        os.execve(str(venv_py), [str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]], env)
for p in (Path(UPSTREAM_DEFAULT) / "python", Path(UPSTREAM_DEFAULT) / "bin", TOOLS_DIR):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)
if importlib.util.find_spec("acl_anthology") is None:
    raise SystemExit(
        "acl_anthology is not importable; run with the upstream checkout venv "
        "(uv sync in $UPSTREAM_DIR) or set UPSTREAM_DIR."
    )

import acl_sync  # noqa: E402

# Globals shared with forked render workers (copy-on-write).
G_VOLUMES = {}
G_PAPER_SUMMARY = {}
G_PEOPLE_NAMES = {}
G_DB_PATH = ""
G_CACHE_ROOT = ""
G_DATA_DIR = ""
G_TEMPLATE_PAGE = TEMPLATE_PAGE
G_TEMPLATE_PAPER = TEMPLATE_PAPER


def esc(v):
    import html
    return html.escape(str(v or ""), quote=True)


def attr(v):
    import html
    return html.escape(str(v or ""), quote=True)


_MKDIR_SEEN = set()


def write_if_changed(path: Path, text: str) -> bool:
    data = text.encode("utf-8")
    try:
        if path.exists() and path.read_bytes() == data:
            return False
    except OSError:
        pass
    parent = path.parent
    if parent not in _MKDIR_SEEN:
        parent.mkdir(parents=True, exist_ok=True)
        _MKDIR_SEEN.add(parent)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def fm_page(title, desc, canonical, head="", template=TEMPLATE_PAGE, body=""):
    fm = ["---"]
    fm.append(f"title: {json.dumps(title, ensure_ascii=False)}")
    fm.append(f"description: {json.dumps(desc, ensure_ascii=False)}")
    fm.append(f"canonical: {json.dumps(canonical, ensure_ascii=False)}")
    fm.append(f"head: {json.dumps(head, ensure_ascii=False)}")
    fm.append(f"template: {json.dumps(template)}")
    fm.append("---")
    return "\n".join(fm) + "\n" + body


def write_context(name, title, desc, canonical, head, body):
    obj = {"t": title, "d": desc, "c": canonical, "h": head, "b": body}
    return write_if_changed(Path(G_DATA_DIR) / f"{name}.json",
                            json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def load_json(path):
    with open(path, "rb") as f:
        return json.load(f)


def author_link(a, people_map=None):
    pid = a.get("id", "")
    full = (people_map.get(pid) if people_map else None) or None
    if isinstance(full, dict):
        full = full.get("full")
    name = esc(full or a.get("full") or f"{a.get('first','')} {a.get('last','')}".strip())
    if pid:
        return f'<a href="/people/{esc(pid)}/">{name}</a>'
    return name


def author_links(authors, people_map=None):
    return ", ".join(author_link(a, people_map) for a in (authors or []))


def citation_meta(paper, volume, people_map):
    lines = [f"<meta name='citation_title' content='{attr(paper.get('title', ''))}'>"]
    for a in paper.get("author", []) or []:
        full = (people_map.get(a.get("id")) if people_map else None) or a.get("full") or f"{a.get('first','')} {a.get('last','')}".strip()
        if isinstance(full, dict):
            full = full.get("full")
        lines.append(f"<meta name='citation_author' content='{attr(full)}'>")
    if volume:
        if volume.get("meta_journal_title"):
            lines.append(f"<meta name='citation_journal_title' content='{attr(volume.get('meta_journal_title'))}'>")
        else:
            lines.append(f"<meta name='citation_conference_title' content='{attr(volume.get('title', ''))}'>")
        for key, meta in [("meta_volume", "citation_volume"), ("meta_issue", "citation_issue"), ("meta_date", "citation_publication_date")]:
            if volume.get(key):
                lines.append(f"<meta name='{meta}' content='{attr(volume[key])}'>")
    if paper.get("pdf"):
        lines.append(f"<meta name='citation_pdf_url' content='{attr(paper['pdf'])}'>")
    if paper.get("page_first"):
        lines.append(f"<meta name='citation_firstpage' content='{attr(paper['page_first'])}'>")
    if paper.get("page_last"):
        lines.append(f"<meta name='citation_lastpage' content='{attr(paper['page_last'])}'>")
    if paper.get("doi"):
        lines.append(f"<meta name='citation_doi' content='{attr(paper['doi'])}'>")
    lines.append(f"<meta property='og:title' content='{attr(paper.get('title', ''))}'>")
    if paper.get("thumbnail"):
        lines.append(f"<meta property='og:image' content='{attr(paper['thumbnail'])}'>")
        lines.append("<meta property='og:image:alt' content='First page of paper PDF.'>")
    lines.append("<meta property='og:type' content='article'>")
    lines.append("<meta property='og:site_name' content='ACL Anthology'>")
    lines.append(f"<meta property='og:url' content='{attr(paper.get('url', ''))}'>")
    lines.append(f"<meta property='og:description' content='{attr((paper.get('author_string') or '') + '. ' + (paper.get('booktitle') or '') + '. ' + str(paper.get('year') or ''))}'>")
    return " ".join(lines)


def paper_body(paper, volume, people_map, full_id=None):
    pid = full_id or paper.get("paper_id", "")
    title = paper.get("title_html") or esc(paper.get("title", ""))
    authors = paper.get("author") or paper.get("editor") or []
    venue = ""
    if volume:
        venue = f'<a href="/volumes/{esc(volume.get("full_id", volume.get("id", "")))}/">{esc(volume.get("title", ""))}</a>'
    year = esc(paper.get("year", ""))
    links = []
    if paper.get("pdf"):
        links.append(f'<a class="btn btn-sm btn-primary" href="{attr(paper["pdf"])}">PDF</a>')
    if paper.get("doi"):
        links.append(f'<a class="btn btn-sm btn-outline-secondary" href="https://doi.org/{attr(paper["doi"])}">DOI</a>')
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
    variants = person.get("variant_entries") or []
    papers = person.get("papers", [])
    coauthors = person.get("coauthors") or []
    rows = []
    for x in papers:
        p = papers_map.get(x)
        if not p:
            continue
        if isinstance(p, dict):
            title, year, booktitle = p.get("title") or x, p.get("year") or "", p.get("booktitle") or ""
        else:
            title, year, booktitle = p
        rows.append(f'<li><a href="/{esc(x)}/">{esc(title)}</a> <span class="text-muted">({esc(year)}, {esc(booktitle)})</span></li>')
    co = []
    for cid, cnt in coauthors[:200]:
        name = None
        if people_map:
            v = people_map.get(cid)
            name = v.get("full") if isinstance(v, dict) else v
        co.append(f'<a href="/people/{esc(cid)}/">{esc(name or cid)}</a> ({cnt})')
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
            if isinstance(p, dict):
                title_p = p.get("title") or pid
                authors_short = p.get("authors_short") or ""
            else:
                title_p = p[0] if p else pid
                authors_short = ""
            rows.append(f'<li><a href="/{esc(pid)}/">{esc(title_p)}</a> <span class="text-muted">{authors_short}</span></li>')
    event_links = ", ".join(f'<a href="/events/{esc(e)}/">{esc(e)}</a>' for e in (volume.get("events") or []))
    venue_links = ", ".join(f'<a href="/venues/{esc((venues_map.get(v) or {}).get("slug", v))}/">{esc((venues_map.get(v) or {}).get("name", v))}</a>' for v in (volume.get("venues") or []))
    sig_links = ", ".join(esc(s) for s in (volume.get("sigs") or []))
    extra = ""
    for k, label in [("address", "Address"), ("publisher", "Publisher"), ("doi", "DOI"), ("isbn", "ISBN"), ("month", "Month"), ("shortbooktitle", "Short title")]:
        if volume.get(k):
            val = volume[k]
            if k == "doi":
                val = f'<a href="https://doi.org/{esc(val)}">{esc(val)}</a>'
            else:
                val = esc(val)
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
    stat_html = "".join(f'<div class="col"><div class="card text-center"><div class="card-body"><div class="display-6">{v:,}</div><div>{esc(k)}</div></div></div></div>' for k, v in stats)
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


def page_paper_context(pid, p):
    vol = G_VOLUMES.get(p.get("parent_volume_id", ""), {})
    url = p.get("url") or f"{SITE}/{pid}/"
    head = citation_meta(p, vol, G_PEOPLE_NAMES)
    body = paper_body(p, vol, G_PEOPLE_NAMES, full_id=pid)
    return ((p.get("title") or pid) + " - ACL Anthology",
            (p.get("title") or pid) + " — " + (p.get("author_string") or "") + ", " + str(p.get("year") or ""),
            url, head, body)


def render_paper_ids(tasks):
    """Worker: tasks is list of (pid, paper_dict)."""
    n = 0
    for pid, p in tasks:
        title, desc, canonical, head, body = page_paper_context(pid, p)
        if write_context(pid, title, desc, canonical, head, body):
            n += 1
    return n


def render_collection_file(cid):
    path = Path(G_CACHE_ROOT) / "data/papers" / f"{cid}.json"
    if not path.exists():
        return 0
    coll = load_json(path)
    n = 0
    for pid, p in coll.items():
        title, desc, canonical, head, body = page_paper_context(pid, p)
        if write_context(pid, title, desc, canonical, head, body):
            n += 1
    return n


def render_people_range(span):
    start, end = span
    conn = sqlite3.connect(G_DB_PATH)
    rows = conn.execute("SELECT pid,record FROM people WHERE rowid BETWEEN ? AND ?", (start, end)).fetchall()
    conn.close()
    n = 0
    for pid, rec in rows:
        person = json.loads(rec)
        person["id"] = pid
        body = person_body(person, G_PAPER_SUMMARY, G_PEOPLE_NAMES)
        title = (person.get("full") or pid) + " - ACL Anthology"
        desc = "Publications by " + (person.get("full") or pid) + " in the ACL Anthology"
        if write_context(f"people/{pid}", title, desc, f"{SITE}/people/{pid}/", "", body):
            n += 1
    return n


def render_person_ids(pids):
    conn = sqlite3.connect(G_DB_PATH)
    qmarks = ",".join("?" * len(pids)) if pids else ""
    rows = conn.execute(f"SELECT pid,record FROM people WHERE pid IN ({qmarks})", list(pids)).fetchall() if pids else []
    people = []
    all_papers = set()
    all_coauthors = set()
    for pid, rec in rows:
        person = json.loads(rec)
        person["id"] = pid
        people.append((pid, person))
        all_papers.update(person.get("papers") or [])
        for item in (person.get("coauthors") or []):
            if item:
                all_coauthors.add(item[0])
    papers_map = {}
    if all_papers:
        vals = list(all_papers)
        for i in range(0, len(vals), 500):
            chunk = vals[i:i+500]
            qm = ",".join("?" * len(chunk))
            for pid, title, year, booktitle in conn.execute(
                f"SELECT pid,title,year,booktitle FROM papers WHERE pid IN ({qm})", chunk):
                papers_map[pid] = (title, year, booktitle)
    people_map = {}
    if all_coauthors:
        vals = list(all_coauthors)
        for i in range(0, len(vals), 500):
            chunk = vals[i:i+500]
            qm = ",".join("?" * len(chunk))
            for pid, full in conn.execute(f"SELECT pid,full FROM people WHERE pid IN ({qm})", chunk):
                people_map[pid] = full
    conn.close()
    n = 0
    for pid, person in people:
        body = person_body(person, papers_map, people_map)
        title = (person.get("full") or pid) + " - ACL Anthology"
        desc = "Publications by " + (person.get("full") or pid) + " in the ACL Anthology"
        if write_context(f"people/{pid}", title, desc, f"{SITE}/people/{pid}/", "", body):
            n += 1
    return n


def write_person_aliases(people_records, public_dir):
    for pid, person in people_records:
        aliases = person.get("aliases", []) or []
        for alias in aliases:
            if not alias or alias == pid:
                continue
            target = f"/people/{pid}/"
            text = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Redirecting to {esc(person.get("full") or pid)}</title><link rel="canonical" href="{SITE}{target}"><meta http-equiv="refresh" content="0; url={target}"><script>location.replace("{target}");</script></head><body><p>Moved to <a href="{target}">{target}</a>.</p></body></html>\n'
            write_if_changed(Path(public_dir) / "people" / f"{alias}.html", text)
            old = Path(public_dir) / "people" / alias / "index.html"
            if old.exists():
                old.unlink()


def write_all_aliases(db_path, public_dir):
    conn = sqlite3.connect(db_path)
    n = 0
    for pid, rec in conn.execute("SELECT pid,record FROM people"):
        person = json.loads(rec)
        for alias in person.get("aliases", []) or []:
            if not alias or alias == pid:
                continue
            target = f"/people/{pid}/"
            text = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Redirecting to {esc(person.get("full") or pid)}</title><link rel="canonical" href="{SITE}{target}"><meta http-equiv="refresh" content="0; url={target}"><script>location.replace("{target}");</script></head><body><p>Moved to <a href="{target}">{target}</a>.</p></body></html>\n'
            if write_if_changed(Path(public_dir) / "people" / f"{alias}.html", text):
                n += 1
    conn.close()
    return n


def link_static(src: Path, dst: Path):
    if src.is_symlink() or not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists():
            ss, ds = src.stat(), dst.stat()
            if ds.st_size == ss.st_size and ds.st_mtime_ns == ss.st_mtime_ns:
                return False
            dst.unlink()
        os.link(src, dst)
    except OSError:
        try:
            shutil.copy2(src, dst)
        except Exception:
            return False
    return True


def sync_static(upstream: Path, cache_root: Path, public: Path, faithful: bool, citation_volumes=None):
    n = 0
    # 1. Upstream static assets directly from the pinned repository (not Hugo output)
    src_static = upstream / "hugo/static"
    if src_static.is_dir():
        for f in src_static.rglob("*"):
            if f.is_file() and not f.is_symlink():
                n += int(link_static(f, public / f.relative_to(src_static)))
    # 2. Citation exports from our authoritative pipeline
    de = cache_root / "data-export"
    if de.is_dir():
        for f in de.iterdir():
            if f.is_file() and not f.is_symlink():
                n += int(link_static(f, public / f.name))
        vd = de / "volumes"
        if vd.is_dir():
            if citation_volumes is None:
                for f in vd.iterdir():
                    if f.is_file() and not f.is_symlink():
                        n += int(link_static(f, public / "volumes" / f.name))
            else:
                for vid in citation_volumes:
                    for ext in (".bib", ".xml", ".enw"):
                        f = vd / f"{vid}{ext}"
                        if f.is_file() and not f.is_symlink():
                            n += int(link_static(f, public / "volumes" / f.name))
    # 3. Search indexes generated by our pipeline
    for sub in ("people/index", "people/orcid"):
        sp = cache_root / "static" / sub
        if sp.is_dir():
            for f in sp.iterdir():
                if f.is_file() and not f.is_symlink():
                    n += int(link_static(f, public / sub / f.name))
    vindex = cache_root / "static/venues/index.json"
    if vindex.is_file():
        n += int(link_static(vindex, public / "venues/index.json"))
    # 4. Faithful CSS compiled from upstream SCSS (no Hugo output needed)
    if faithful:
        scss = upstream / "hugo/assets/css/main.scss"
        out = public / "css/acl.css"
        sass = shutil.which("sass")
        if scss.exists() and sass and not os.environ.get("ACL_SKIP_SASS"):
            fresh = (not out.exists()) or out.stat().st_mtime_ns < scss.stat().st_mtime_ns
            if fresh:
                out.parent.mkdir(parents=True, exist_ok=True)
                env = dict(os.environ)
                env.setdefault("SASS_PATH", f"{upstream/'hugo/assets/css'}:{upstream/'hugo/assets/css/vendor/bootstrap-5/scss'}")
                subprocess.run([sass, "--style=compressed",
                                f"--load-path={upstream/'hugo/assets/css'}",
                                f"--load-path={upstream/'hugo/assets/css/vendor/bootstrap-5/scss'}",
                                str(scss), str(out)], check=True, env=env)
                n += 1
    return n


# --- Static auxiliary pages (section indexes, markdown pages) ---

def md_to_html(md: str) -> str:
    lines = md.replace("\r\n", "\n").split("\n")
    out = []
    in_code = False
    in_ul = False
    in_ol = False
    para = []

    def inline(s):
        s = esc(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img alt="\1" src="\2">', s)
        s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
        return s

    def flush_para():
        nonlocal para
        if para:
            out.append("<p>" + inline(" ".join(para)) + "</p>")
            para = []

    def close_lists():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>"); in_ul = False
        if in_ol:
            out.append("</ol>"); in_ol = False

    for line in lines:
        if line.startswith("```"):
            flush_para(); close_lists()
            if not in_code:
                out.append("<pre><code>"); in_code = True
            else:
                out.append("</code></pre>"); in_code = False
            continue
        if in_code:
            out.append(esc(line)); continue
        if not line.strip():
            flush_para(); close_lists(); continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            flush_para(); close_lists()
            lv = len(m.group(1))
            out.append(f"<h{lv}>{inline(m.group(2))}</h{lv}>")
            continue
        m = re.match(r"^\s*[-*+]\s+(.*)$", line)
        if m:
            flush_para()
            if in_ol: out.append("</ol>"); in_ol = False
            if not in_ul: out.append("<ul>"); in_ul = True
            out.append(f"<li>{inline(m.group(1))}</li>")
            continue
        m = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if m:
            flush_para()
            if in_ul: out.append("</ul>"); in_ul = False
            if not in_ol: out.append("<ol>"); in_ol = True
            out.append(f"<li>{inline(m.group(1))}</li>")
            continue
        if line.startswith(">"):
            flush_para(); close_lists()
            out.append("<blockquote>" + inline(line[1:].strip()) + "</blockquote>")
            continue
        para.append(line.strip())
    flush_para(); close_lists()
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out)


def parse_frontmatter(text):
    title = ""
    url = None
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            fm = parts[1]
            body = parts[2]
            m = re.search(r"^title:\s*[\"']?(.*?)[\"']?\s*$", fm, re.M)
            if m:
                title = m.group(1).strip()
            m2 = re.search(r"^url:\s*[\"']?([^\s\"']+)", fm, re.M)
            if m2:
                url = m2.group(1).strip()
    return title, body, url


def static_shell(title, desc, canonical, body, faithful):
    if faithful:
        return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, shrink-to-fit=no">
<title>{esc(title)}</title>
<meta name="description" content="{attr(desc)}">
<link rel="canonical" href="{attr(canonical)}">
<link rel="icon" href="/aclicon.ico" sizes="any">
<link rel="stylesheet" href="https://use.fontawesome.com/releases/v5.11.0/css/all.css" media="print" onload="this.media='all'">
<link rel="stylesheet" href="/css/acl.css">
<link rel="stylesheet" href="/css/academicons.min.css">
<link rel="stylesheet" href="/assets/acl-extra.css">
</head>
<body>
<a class="visually-hidden-focusable p-2 bg-light" href="#main">Skip to content</a>
<nav class="navbar navbar-expand-md navbar-light bg-light bg-gradient border-bottom shadow-sm py-0 mb-3 mb-md-4 mb-xl-5">
<div id="navbar-container" class="container-xl col-xl-11 mx-auto">
<a class="navbar-brand" href="/"><img src="/images/acl-logo.svg" width="56" alt="ACL Logo"><span class="d-inline ps-2">ACL Anthology</span></a>
<div class="navbar-collapse d-flex flex-wrap align-items-center py-2">
<ul class="navbar-nav flex-grow-1 pe-md-2">
<li class="nav-item"><a class="nav-link" href="/info/credits/">About</a></li>
<li class="nav-item"><a class="nav-link" href="/people/">Author directory</a></li>
<li class="nav-item"><a class="nav-link" href="/volumes/">Volumes</a></li>
<li class="nav-item"><a class="nav-link" href="/venues/">Venues</a></li>
<li class="nav-item"><a class="nav-link" href="/events/">Events</a></li>
<li class="nav-item"><a class="nav-link" href="/faq/">FAQ</a></li>
<li class="nav-item"><a class="nav-link" href="https://github.com/acl-org/acl-anthology/">GitHub</a></li>
</ul>
<form class="d-flex" action="/search/" method="get" role="search"><input class="form-control me-2" name="q" type="search" placeholder="Search..." aria-label="Search papers, authors, or venues"></form>
</div>
</div>
</nav>
<div id="main" tabindex="-1">{body}</div>
<footer class="border-top mt-5 py-4 text-muted"><div class="container-xl">
<p class="mb-1">ACL Anthology · static catalogue generated with Nift v4.20.0 from pinned upstream metadata.</p>
<p class="mb-1">Source data: <a href="https://github.com/acl-org/acl-anthology/">acl-org/acl-anthology</a> (Apache-2.0). Papers retain their publication licences; PDFs and attachments remain hosted upstream at <a href="https://aclanthology.org/">aclanthology.org</a>.</p>
<p class="mb-0"><a href="/info/development/">Development</a> · <a href="/search/">Search</a> · <a href="/people/">People</a> · <a href="/faq/">FAQ</a></p>
</div></footer>
</body>
</html>
"""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{attr(desc)}">
<link rel="canonical" href="{attr(canonical)}">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230b1f33'/%3E%3Ctext x='16' y='23' text-anchor='middle' font-size='19' fill='%23f5ecd8'%3EACL%3C/text%3E%3C/svg%3E">
<link rel="stylesheet" href="/assets/site.css">
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="mast"><div class="wrap">
<a class="brand" href="/" aria-label="ACL Anthology home"><span class="mark" aria-hidden="true">ACL</span><span><b>ACL Anthology</b><small>static catalogue</small></span></a>
<nav aria-label="Primary"><a href="/people/">People</a><a href="/volumes/">Volumes</a><a href="/venues/">Venues</a><a href="/events/">Events</a><a href="/info/credits/">About</a><a href="https://github.com/acl-org/acl-anthology/">GitHub</a></nav>
<form class="search" action="/search/" method="get" role="search"><input name="q" type="search" placeholder="Search Anthology…" aria-label="Search papers, authors, or venues"><button type="submit">Search</button></form>
</div></header>
<main id="main">{body}</main>
<footer class="foot"><div class="wrap">
<p><b>ACL Anthology</b> · static catalogue generated with Nift v4.20.0 from pinned upstream metadata. Source: <a href="https://github.com/acl-org/acl-anthology/">acl-org/acl-anthology</a> (Apache-2.0).</p>
<p>Papers retain their publication licences; PDFs and attachments remain hosted upstream at <a href="https://aclanthology.org/">aclanthology.org</a>.</p>
</div></footer>
</body>
</html>
"""


def render_aux_pages(upstream: Path, cache_root: Path, public: Path, db_path: str, faithful: bool, alias_pids=None, pages=True):
    n = 0
    if not pages:
        if alias_pids is None:
            return write_all_aliases(db_path, public)
        elif alias_pids:
            conn = sqlite3.connect(db_path)
            rows = []
            for pid in alias_pids:
                r = conn.execute("SELECT pid,record FROM people WHERE pid=?", (pid,)).fetchone()
                if r:
                    rows.append((r[0], json.loads(r[1])))
            conn.close()
            write_person_aliases(rows, public)
        return n
    data = cache_root / "data"
    # content markdown routes from upstream hugo content
    content_dir = upstream / "hugo/content"
    if content_dir.is_dir():
        for md in sorted(content_dir.rglob("*.md")):
            if md.name in ("_index.md",):
                # section index handled below (but still ensure route exists)
                continue
            rel = md.relative_to(content_dir)
            route = rel.with_suffix("")
            if route.name == "index":
                route = route.parent
            text = md.read_text(encoding="utf-8")
            title, body_md, fm_url = parse_frontmatter(text)
            title = title or route.name.replace("-", " ").title()
            html_body = f'<main class="container-xl py-4"><h1>{esc(title)}</h1>{md_to_html(body_md)}</main>'
            if fm_url:
                rel_out = fm_url.lstrip("/")
                route_url = "/" + rel_out
                page = static_shell(title + " - ACL Anthology", title, SITE + route_url, html_body, faithful)
                if write_if_changed(public / rel_out, page):
                    n += 1
            else:
                route_url = "/" + str(route).replace("\\", "/") + ("/" if str(route) not in ("", ".") else "")
                page = static_shell(title + " - ACL Anthology", title, SITE + route_url, html_body, faithful)
                if write_if_changed(public / route / "index.html", page):
                    n += 1
    # section index pages generated from data
    def section_page(route, title, desc, body_html):
        nonlocal n
        page = static_shell(title + " - ACL Anthology", desc, SITE + route,
                            f'<main class="container-xl py-4"><h1>{esc(title)}</h1>{body_html}</main>', faithful)
        if write_if_changed(public / route.strip("/") / "index.html", page):
            n += 1

    try:
        venues = load_json(data / "venues.json")
        events = load_json(data / "events.json")
        sigs = load_json(data / "sigs.json")
        volumes = load_json(data / "volumes.json")
        homepage = load_json(data / "homepage.json")
    except Exception:
        venues, events, sigs, volumes, homepage = {}, {}, {}, {}, {}
    conn = sqlite3.connect(db_path)
    people_count = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    conn.close()
    section_page("/people/", "Author directory",
                 "Author directory of the ACL Anthology",
                 f'<p>{people_count:,} authors. Search data: <a href="/people/index/a.json">author index</a>.</p><p><a href="/people/index/">Index</a></p>')
    vol_items = "".join(f'<li><a href="/volumes/{esc(vid)}/">{esc(v.get("title", vid))}</a></li>' for vid, v in sorted(volumes.items()))
    section_page("/volumes/", "Volumes", "ACL Anthology volumes", f'<ul class="acl-volume-list">{vol_items}</ul>')
    default_sections = [
        ("/venues/", "Venues", "ACL Anthology venues", venues, lambda k, v: f'<li><a href="/venues/{esc(v.get("slug", k))}/">{esc(v.get("name", k))}</a></li>'),
        ("/events/", "Events", "ACL Anthology events", events, lambda k, v: f'<li><a href="/events/{esc(k)}/">{esc(v.get("title", k))}</a></li>'),
        ("/sigs/", "SIGs", "ACL Anthology special interest groups", sigs, lambda k, v: f'<li><a href="/sigs/{esc(v.get("slug", k))}/">{esc(v.get("name", k))}</a></li>'),
    ]
    for route, title, desc, mapping, fn in default_sections:
        items = "".join(fn(k, v) for k, v in sorted(mapping.items()))
        section_page(route, title, desc, f'<ul class="acl-venue-list">{items}</ul>')
    # section roots for faq/info/posts/search/papers/tags/categories
    for route, title, desc in [
        ("/faq/", "FAQ", "Frequently asked questions"),
        ("/info/", "Information", "ACL Anthology information"),
        ("/posts/", "Posts", "ACL Anthology posts"),
        ("/search/", "Search Results", "Search the ACL Anthology"),
        ("/papers/", "Papers", "ACL Anthology papers"),
        ("/tags/", "Tags", "Tags"),
        ("/categories/", "Categories", "Categories"),
    ]:
        if not (public / route.strip("/") / "index.html").exists():
            section_page(route, title, desc, f'<p><a href="/">ACL Anthology</a></p>')
    # 404
    if not (public / "404.html").exists():
        p404 = static_shell("Page not found - ACL Anthology", "Page not found", SITE + "/",
                            '<main class="container-xl py-4"><h1>Page not found</h1><p><a href="/">Return to the ACL Anthology</a></p></main>', faithful)
        if write_if_changed(public / "404.html", p404):
            n += 1
    # alias redirects
    if alias_pids is None:
        n += write_all_aliases(db_path, public)
    elif alias_pids:
        conn = sqlite3.connect(db_path)
        rows = []
        for pid in alias_pids:
            r = conn.execute("SELECT pid,record FROM people WHERE pid=?", (pid,)).fetchone()
            if r:
                rows.append((r[0], json.loads(r[1])))
        conn.close()
        write_person_aliases(rows, public)
    return n


def rebuild_tracked(db_path: str):
    conn = sqlite3.connect(db_path)
    papers = [r[0] for r in conn.execute("SELECT pid FROM papers ORDER BY pid")]
    people = [r[0] for r in conn.execute("SELECT pid FROM people ORDER BY pid")]
    volumes = [r[0] for r in conn.execute("SELECT vid FROM volumes ORDER BY vid")]
    venues = [(r[0], json.loads(r[1]).get("slug", r[0])) for r in conn.execute("SELECT vid,record FROM venues")]
    events = [r[0] for r in conn.execute("SELECT eid FROM events ORDER BY eid")]
    sigs = [(r[0], json.loads(r[1]).get("slug", r[0])) for r in conn.execute("SELECT sid,record FROM sigs")]
    conn.close()
    entries = [("index", TEMPLATE_PAGE)]
    entries.extend((pid, TEMPLATE_PAPER) for pid in papers)
    entries.extend((f"people/{pid}", TEMPLATE_PAGE) for pid in people)
    entries.extend((f"volumes/{vid}", TEMPLATE_PAGE) for vid in volumes)
    for key, slug in sorted(venues, key=lambda x: (x[1], x[0])):
        entries.append((f"venues/{slug}", TEMPLATE_PAGE))
    entries.extend((f"events/{eid}", TEMPLATE_PAGE) for eid in events)
    for key, slug in sorted(sigs, key=lambda x: (x[1], x[0])):
        entries.append((f"sigs/{slug}", TEMPLATE_PAGE))
    lines = ['{"tracked":[\n']
    for i, (name, tpl) in enumerate(entries):
        line = json.dumps({"name": name, "title": "", "template": tpl}, ensure_ascii=False, separators=(",", ":"))
        lines.append(line + (",\n" if i < len(entries) - 1 else "\n"))
    lines.append("]}\n")
    path = ROOT / ".nift/tracked.json"
    write_if_changed(path, "".join(lines))
    return len(entries)


def load_compact_maps(db_path: str):
    conn = sqlite3.connect(db_path)
    paper_summary = {}
    for pid, title, year, booktitle in conn.execute("SELECT pid,title,year,booktitle FROM papers"):
        paper_summary[pid] = (title, year, booktitle)
    people_names = {pid: full for pid, full in conn.execute("SELECT pid,full FROM people")}
    conn.close()
    return paper_summary, people_names


def set_globals(volumes, paper_summary, people_names, db_path, cache_root):
    global G_VOLUMES, G_PAPER_SUMMARY, G_PEOPLE_NAMES, G_DB_PATH, G_CACHE_ROOT, G_DATA_DIR
    G_VOLUMES = volumes
    G_PAPER_SUMMARY = paper_summary
    G_PEOPLE_NAMES = people_names
    G_DB_PATH = db_path
    G_CACHE_ROOT = str(cache_root)
    G_DATA_DIR = str(ROOT / "generated/data")


def render_pages(upstream: Path, cache_root: Path, public: Path, db_path: str,
                 sync_result, faithful: bool, timings, workers=None):
    global G_PEOPLE_NAMES
    mode = sync_result.get("mode", "full")
    changes = sync_result.get("changes", {})
    if mode == "noop":
        return {"tracked": 0, "static": 0, "aux": 0, "papers": 0}
    generated = ROOT / "generated/data"
    generated.mkdir(parents=True, exist_ok=True)
    for _sub in ("people", "volumes", "venues", "events", "sigs"):
        (generated / _sub).mkdir(parents=True, exist_ok=True)
    data = cache_root / "data"
    volumes = load_json(data / "volumes.json")
    for vid, v in volumes.items():
        v["full_id"] = vid
    if mode == "full":
        paper_summary, people_names = load_compact_maps(db_path)
    else:
        paper_summary, people_names = {}, {}
    set_globals(volumes, paper_summary, people_names, db_path, cache_root)

    if workers is None:
        workers = min(6, os.cpu_count() or 1)

    def fork_pool():
        import multiprocessing as mp
        return mp.get_context("fork")

    if mode == "full":
        t = time.time()
        import concurrent.futures as cf
        coll_files = sorted((data / "papers").glob("*.json"))
        with cf.ProcessPoolExecutor(max_workers=workers, mp_context=fork_pool()) as ex:
            list(ex.map(render_collection_file, [f.stem for f in coll_files], chunksize=8))
        acl_sync.log_timing(timings, "render_papers_s", t)
        t = time.time()
        conn = sqlite3.connect(db_path)
        lo, hi = conn.execute("SELECT MIN(rowid), MAX(rowid) FROM people").fetchone()
        conn.close()
        spans = []
        if lo is not None:
            chunk = max(1, (hi - lo + workers * 8) // (workers * 8))
            s = lo
            while s <= hi:
                spans.append((s, min(hi, s + chunk - 1)))
                s += chunk
        with cf.ProcessPoolExecutor(max_workers=workers, mp_context=fork_pool()) as ex:
            list(ex.map(render_people_range, spans, chunksize=1))
        acl_sync.log_timing(timings, "render_people_s", t)
        t = time.time()
        for vid, vol in volumes.items():
            body = volume_body(vid, vol, paper_summary, people_names, {}, {})
            write_context(f"volumes/{vid}", (vol.get("title") or vid) + " - ACL Anthology",
                          "Volume " + vid + " — ACL Anthology", f"{SITE}/volumes/{vid}/", "", body)
        venues = load_json(data / "venues.json")
        events = load_json(data / "events.json")
        sigs = load_json(data / "sigs.json")
        for slug, venue in venues.items():
            body = venue_body(venue.get("slug", slug), venue, volumes)
            write_context(f"venues/{venue.get('slug', slug)}", (venue.get("name") or slug) + " - ACL Anthology",
                          "Venue " + (venue.get("name") or slug),
                          f"{SITE}/venues/{venue.get('slug', slug)}/", "", body)
        for eid, event in events.items():
            body = event_body(eid, event, volumes, venues)
            write_context(f"events/{eid}", (event.get("title") or eid) + " - ACL Anthology",
                          "Event " + eid, f"{SITE}/events/{eid}/", "", body)
        for slug, sig in sigs.items():
            body = sig_body(sig.get("slug", slug), sig, volumes)
            write_context(f"sigs/{sig.get('slug', slug)}", (sig.get("name") or slug) + " - ACL Anthology",
                          "SIG " + (sig.get("name") or slug),
                          f"{SITE}/sigs/{sig.get('slug', slug)}/", "", body)
        homepage = load_json(data / "homepage.json")
        write_context("index", "ACL Anthology", "ACL Anthology: computational linguistics research papers",
                      SITE + "/", "", home_body(homepage, venues))
        acl_sync.log_timing(timings, "render_other_s", t)
        t = time.time()
        n_tracked = rebuild_tracked(db_path)
        acl_sync.log_timing(timings, "tracked_s", t)
        t = time.time()
        n_static = sync_static(upstream, cache_root, public, faithful)
        n_aux = render_aux_pages(upstream, cache_root, public, db_path, faithful, alias_pids=None)
        acl_sync.log_timing(timings, "static_s", t)
        return {"tracked": n_tracked, "static": n_static, "aux": n_aux, "papers": len(paper_summary)}
    # incremental
    t = time.time()
    import concurrent.futures as cf
    changed_papers = set(changes.get("papers", []))
    removed_papers = set(changes.get("removed_papers", []))
    removed_people = set(changes.get("removed_people", []))
    changed_people = set(changes.get("people", [])) - removed_people
    for pid in removed_people:
        (generated / "people" / f"{pid}.json").unlink(missing_ok=True)
        (public / "people" / f"{pid}.html").unlink(missing_ok=True)
    # person name changes can affect paper pages of that person
    if changed_people:
        conn = sqlite3.connect(db_path)
        qmarks = ",".join("?" * len(changed_people))
        for (pid,) in conn.execute(f"SELECT DISTINCT paper_id FROM paper_people WHERE pid IN ({qmarks})", list(changed_people)):
            changed_papers.add(pid)
        conn.close()
    # render changed paper pages grouped by collection
    by_coll = collections.defaultdict(list)
    for pid in changed_papers:
        if pid in removed_papers:
            continue
        coll_id = pid.rsplit(".", 1)[0] if "." in pid else None
        by_coll[coll_id].append(pid)
    # Determine collection from SQLite for old-style ids
    if by_coll:
        conn = sqlite3.connect(db_path)
        qmarks = ",".join("?" * len(changed_papers - removed_papers))
        coll_map = {r[0]: r[1] for r in conn.execute(f"SELECT pid,collection FROM papers WHERE pid IN ({qmarks})", list(changed_papers - removed_papers))} if changed_papers - removed_papers else {}
        conn.close()
        by_coll = collections.defaultdict(list)
        for pid, cid in coll_map.items():
            by_coll[cid].append(pid)
    all_tasks = []
    for cid, pids in by_coll.items():
        cp = data / "papers" / f"{cid}.json"
        if not cp.exists():
            continue
        coll = load_json(cp)
        all_tasks.extend((pid, coll[pid]) for pid in pids if pid in coll)
    # small author-name map only for changed papers / people
    author_ids = set(changed_people)
    for _pid, _p in all_tasks:
        for _a in (_p.get("author") or []):
            if _a.get("id"):
                author_ids.add(_a["id"])
    if author_ids:
        _conn = sqlite3.connect(db_path)
        _vals = list(author_ids)
        _names = {}
        for _i in range(0, len(_vals), 500):
            _chunk = _vals[_i:_i+500]
            _qm = ",".join("?" * len(_chunk))
            for _pid, _full in _conn.execute(f"SELECT pid,full FROM people WHERE pid IN ({_qm})", _chunk):
                _names[_pid] = _full
        _conn.close()
        G_PEOPLE_NAMES = _names
    if all_tasks:
        if len(all_tasks) > 32 and workers > 1:
            with cf.ProcessPoolExecutor(max_workers=workers, mp_context=fork_pool()) as ex:
                list(ex.map(render_paper_ids, [all_tasks[i:i+64] for i in range(0, len(all_tasks), 64)]))
        else:
            render_paper_ids(all_tasks)
    for pid in removed_papers:
        (generated / f"{pid}.json").unlink(missing_ok=True)
        (public / f"{pid}.html").unlink(missing_ok=True)
    acl_sync.log_timing(timings, "render_papers_s", t)
    t = time.time()
    if changed_people:
        pids = list(changed_people)
        if len(pids) > 64 and workers > 1:
            with cf.ProcessPoolExecutor(max_workers=workers, mp_context=fork_pool()) as ex:
                list(ex.map(render_person_ids, [pids[i:i+128] for i in range(0, len(pids), 128)]))
        else:
            render_person_ids(pids)
    acl_sync.log_timing(timings, "render_people_s", t)
    t = time.time()
    venues = load_json(data / "venues.json")
    events = load_json(data / "events.json")
    sigs = load_json(data / "sigs.json")
    changed_volumes = set(changes.get("volumes", []))
    for vid in sorted(changed_volumes):
        vol = volumes.get(vid)
        if not vol:
            (generated / "volumes" / f"{vid}.json").unlink(missing_ok=True)
            (public / "volumes" / f"{vid}.html").unlink(missing_ok=True)
            continue
        _conn = sqlite3.connect(db_path)
        _vmap = {}
        _pmap = {}
        for _pid, _title, _year, _bt, _ashort in _conn.execute(
            "SELECT pid,title,year,booktitle,authors_short FROM papers WHERE vid=?", (vid,)):
            _vmap[_pid] = {"title": _title, "year": _year, "booktitle": _bt, "authors_short": _ashort or ""}
        _eids = [e.get("id") for e in (vol.get("editor") or []) if e.get("id")]
        if _eids:
            _qm = ",".join("?" * len(_eids))
            for _pid, _full in _conn.execute(f"SELECT pid,full FROM people WHERE pid IN ({_qm})", _eids):
                _pmap[_pid] = _full
        _conn.close()
        body = volume_body(vid, vol, _vmap, _pmap, events, venues)
        write_context(f"volumes/{vid}", (vol.get("title") or vid) + " - ACL Anthology",
                      "Volume " + vid + " — ACL Anthology", f"{SITE}/volumes/{vid}/", "", body)
    # volumes changed can affect venue/event/sig listing pages
    affected_venues = set(changes.get("venues", []))
    affected_events = set(changes.get("events", []))
    affected_sigs = set(changes.get("sigs", []))
    for vid in changed_volumes:
        vol = volumes.get(vid)
        if not vol:
            continue
        for v in vol.get("venues", []) or []:
            affected_venues.add(v)
        for e in vol.get("events", []) or []:
            affected_events.add(e)
        sig_key_by_id = {s.get("slug", k): k for k, s in sigs.items()}
        for s in vol.get("sigs", []) or []:
            # vol["sigs"] is acronym; mapping keyed by acronym
            if s in sigs:
                affected_sigs.add(s)
    for slug in affected_venues:
        key = slug
        venue = venues.get(key)
        if not venue:
            continue
        actual_slug = venue.get("slug", key)
        body = venue_body(actual_slug, venue, volumes)
        write_context(f"venues/{actual_slug}", (venue.get("name") or actual_slug) + " - ACL Anthology",
                      "Venue " + (venue.get("name") or actual_slug),
                      f"{SITE}/venues/{actual_slug}/", "", body)
    for eid in affected_events:
        event = events.get(eid)
        if not event:
            (generated / "events" / f"{eid}.json").unlink(missing_ok=True)
            (public / "events" / f"{eid}.html").unlink(missing_ok=True)
            continue
        body = event_body(eid, event, volumes, venues)
        write_context(f"events/{eid}", (event.get("title") or eid) + " - ACL Anthology",
                      "Event " + eid, f"{SITE}/events/{eid}/", "", body)
    for key in affected_sigs:
        sig = sigs.get(key)
        if not sig:
            continue
        actual_slug = sig.get("slug", key)
        body = sig_body(actual_slug, sig, volumes)
        write_context(f"sigs/{actual_slug}", (sig.get("name") or key) + " - ACL Anthology",
                      "SIG " + (sig.get("name") or key),
                      f"{SITE}/sigs/{actual_slug}/", "", body)
    # homepage stats
    homepage = load_json(data / "homepage.json")
    conn = sqlite3.connect(db_path)
    homepage["paper_count"] = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    homepage["author_count"] = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    conn.close()
    homepage["volume_count"] = len(volumes)
    homepage["venue_count"] = len(venues)
    write_context("index", "ACL Anthology", "ACL Anthology: computational linguistics research papers",
                  SITE + "/", "", home_body(homepage, venues))
    acl_sync.log_timing(timings, "render_other_s", t)
    t = time.time()
    structure_changed = (bool(changes.get("structure_changed")) or bool(changes.get("added_papers"))
                         or bool(changes.get("removed_papers")) or bool(changes.get("removed_people")))
    n_tracked = rebuild_tracked(db_path) if structure_changed else 0
    acl_sync.log_timing(timings, "tracked_s", t)
    t = time.time()
    n_static = sync_static(upstream, cache_root, public, faithful,
                           citation_volumes=set(changes.get("citations", [])))
    _aux_pages = structure_changed or bool(changes.get("volumes")) or bool(changes.get("venues")) or bool(changes.get("events")) or bool(changes.get("sigs"))
    n_aux = render_aux_pages(upstream, cache_root, public, db_path, faithful,
                             alias_pids=sorted(changed_people), pages=_aux_pages)
    acl_sync.log_timing(timings, "static_s", t)
    return {"tracked": n_tracked, "static": n_static, "aux": n_aux, "papers": len(paper_summary)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default=UPSTREAM_DEFAULT)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--timings", action="store_true")
    ap.add_argument("--sync-static", action="store_true")
    ap.add_argument("--data-cache", default=str(acl_sync.CACHE))
    ap.add_argument("--state-db", default=str(acl_sync.STATE_DB))
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--agent", action="store_true")
    ap.add_argument("--citation-bundles", choices=("complete", "deferred"), default="complete",
                    help="deferred skips consolidated citation bundle publication for development builds")
    a = ap.parse_args()
    # detect agent variant from templates/public assets
    faithful = not a.agent and not (ROOT / "public/assets/site.css").exists()
    timings = {} if a.timings else None
    t0 = time.time()
    cache_root = Path(a.data_cache)
    db_path = a.state_db
    sync_result = None
    if a.full or not Path(db_path).exists() or not (cache_root / "data/volumes.json").exists():
        sync_result = acl_sync.full_sync(Path(a.upstream), cache_root, Path(db_path), timings)
        sync_result["mode"] = "full"
    else:
        sync_result = acl_sync.incremental_sync(Path(a.upstream), cache_root, Path(db_path), timings,
                                                citation_bundles=(a.citation_bundles == "complete"))
        if sync_result.get("mode") == "full":
            sync_result["mode"] = "full"
    acl_sync.log_timing(timings, "sync_s", t0)
    t1 = time.time()
    res = render_pages(Path(a.upstream), cache_root, ROOT / "public", str(db_path),
                       sync_result, faithful, timings, a.workers)
    acl_sync.log_timing(timings, "render_s", t1)
    acl_sync.log_timing(timings, "total_s", t0)
    meta = {"upstream_commit": "52af33d12cd14ff3fb543df3fd6ff2b00953ffce",
            "mode": sync_result.get("mode"), "incremental": sync_result.get("mode") != "full",
            **res, "papers": res.get("papers", 0)}
    if timings is not None:
        print("PREP_TIMINGS " + json.dumps(timings, sort_keys=True))
    if not a.quiet:
        print(json.dumps(meta, sort_keys=True))


if __name__ == "__main__":
    main()
