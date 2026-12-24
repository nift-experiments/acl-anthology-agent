#!/usr/bin/env python3
"""Authoritative ACL Anthology data, citation and search sync.

Runs under the pinned upstream checkout's Python environment (it imports the
upstream ``acl_anthology`` library).  It replaces the dependency on previously
generated Hugo output: authoritative data/xml and data/json are read directly
and incrementally projected into the project's private cache.

Full sync uses the pinned upstream conversion helpers to preserve exact data
semantics.  Incremental sync detects changed authoritative sources, reparses
only affected collections or records, updates the SQLite state, and regenerates
only affected publication data, citation exports and search indexes.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".nift/acl-cache"
STATE_DB = ROOT / ".nift/acl-state.sqlite"
CACHE_DATA = CACHE / "data"
CACHE_EXPORT = CACHE / "data-export"
CACHE_STATIC = CACHE / "static"

AUTHOR_INDEX_BUCKETS = (*"abcdefghijklmnopqrstuvwxyz", "other")
AUTHOR_ID_FROM_NAME = 0
AUTHOR_ID_FROM_NAME_UNVERIFIED = 1
SITE = "https://aclanthology.org"


def now():
    return time.time()


def log_timing(timings, name, t0):
    if timings is not None:
        timings[name] = round(time.time() - t0, 3)


def file_fp(path: Path):
    st = path.stat()
    return [st.st_mtime_ns, st.st_size]


def write_if_changed(path: Path, data: bytes) -> bool:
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


def write_text_if_changed(path: Path, text: str) -> bool:
    return write_if_changed(path, text.encode("utf-8"))


def iter_json_object(path: Path):
    """Yield (key, value) pairs from a potentially huge JSON object."""
    dec = json.JSONDecoder()
    chunk_size = 1 << 20
    with open(path, "r", encoding="utf-8") as f:
        buf = ""
        eof = False
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                return
            buf += chunk
            idx = buf.find("{")
            if idx >= 0:
                buf = buf[idx + 1:]
                break
        pos = 0
        while True:
            # skip whitespace and commas
            while True:
                if pos >= len(buf):
                    if eof:
                        return
                    chunk = f.read(chunk_size)
                    if not chunk:
                        return
                    buf += chunk
                    continue
                c = buf[pos]
                if c in " \t\r\n,":
                    pos += 1
                    continue
                if c == "}":
                    return
                break
            # key
            while True:
                try:
                    key, end = dec.raw_decode(buf, pos)
                    break
                except json.JSONDecodeError:
                    chunk = f.read(chunk_size)
                    if not chunk:
                        raise
                    buf += chunk
            pos = end
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n":
                    pos += 1
                if pos < len(buf):
                    break
                chunk = f.read(chunk_size)
                if not chunk:
                    raise ValueError("unexpected EOF after key")
                buf += chunk
            if buf[pos] != ":":
                raise ValueError("expected ':' in JSON object")
            pos += 1
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n":
                    pos += 1
                try:
                    val, end = dec.raw_decode(buf, pos)
                    break
                except json.JSONDecodeError:
                    chunk = f.read(chunk_size)
                    if not chunk:
                        raise
                    buf += chunk
            pos = end
            yield key, val
            if pos > (4 << 20):
                buf = buf[pos:]
                pos = 0


def upstream_env(upstream: Path):
    sys.path.insert(0, str(upstream / "bin"))
    from omegaconf import OmegaConf
    from acl_anthology import Anthology, config
    import create_hugo_data as chd
    import create_extra_bib as ceb
    from acl_anthology.collections.types import EventLink
    from acl_anthology.utils.ids import build_id
    try:
        OmegaConf.resolve(config)
    except Exception:
        pass
    return Anthology, config, chd, ceb, EventLink, build_id


SQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sources(path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER);
CREATE TABLE IF NOT EXISTS papers(
  pid TEXT PRIMARY KEY, collection TEXT, title TEXT, year TEXT, booktitle TEXT,
  url TEXT, vid TEXT, venue TEXT, authors TEXT, editors TEXT, authors_short TEXT,
  ingest_date TEXT, is_frontmatter INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS paper_people(
  pid TEXT, paper_id TEXT, n INTEGER DEFAULT 1, PRIMARY KEY(pid, paper_id)
);
CREATE TABLE IF NOT EXISTS people(
  pid TEXT PRIMARY KEY, first TEXT, last TEXT, full TEXT, orcid TEXT, record TEXT
);
CREATE TABLE IF NOT EXISTS volumes(
  vid TEXT PRIMARY KEY, collection TEXT, ord INTEGER, year TEXT, ingest_date TEXT,
  venue_ids TEXT, sig_ids TEXT, events TEXT, record TEXT
);
CREATE TABLE IF NOT EXISTS venues(vid TEXT PRIMARY KEY, record TEXT);
CREATE TABLE IF NOT EXISTS events(eid TEXT PRIMARY KEY, record TEXT);
CREATE TABLE IF NOT EXISTS sigs(sid TEXT PRIMARY KEY, record TEXT);
CREATE TABLE IF NOT EXISTS explicit_event_volumes(event_id TEXT, vid TEXT, PRIMARY KEY(event_id, vid));
CREATE TABLE IF NOT EXISTS explicit_colocated(vid TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS collection_events(collection TEXT PRIMARY KEY, event_id TEXT);
"""

SQL_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_papers_collection ON papers(collection);
CREATE INDEX IF NOT EXISTS idx_papers_vid ON papers(vid);
CREATE INDEX IF NOT EXISTS idx_pp_paper ON paper_people(paper_id);
CREATE INDEX IF NOT EXISTS idx_pp_pid ON paper_people(pid);
CREATE INDEX IF NOT EXISTS idx_volumes_collection ON volumes(collection);
"""



def open_db(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not db_path.exists()
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA synchronous=NORMAL")
    if fresh:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SQL_SCHEMA)
    else:
        try:
            conn.execute("SELECT 1 FROM sources LIMIT 1")
        except sqlite3.OperationalError:
            conn.executescript(SQL_SCHEMA)
    return conn


def compact_json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def source_fingerprints(upstream: Path):
    out = {}
    data = upstream / "data"
    for sub, prefix, suffix in (("xml", "xml/", ".xml"), ("json", "json/", ".json")):
        d = data / sub
        with os.scandir(d) as it:
            names = sorted(e.name for e in it if e.is_file() and e.name.endswith(suffix))
        for name in names:
            st = (d / name).stat()
            out[prefix + name] = [st.st_mtime_ns, st.st_size]
    return out


def build_resolver_cache(upstream: Path, cache_root: Path, people_source=None):
    from acl_anthology.people.name import Name
    if people_source is None:
        people_source = json.loads((upstream / "data/json/people.json").read_text())
    slug_to_verified = collections.defaultdict(set)
    explicit_orcids = {}
    explicit_ids = []
    disable = []
    for pid, entry in people_source.items():
        explicit_ids.append(pid)
        if entry.get("orcid"):
            explicit_orcids[pid] = entry["orcid"]
        if entry.get("disable_name_matching"):
            disable.append(pid)
        for nd in entry.get("names", []):
            try:
                slug = Name.from_dict(nd).slugify()
            except Exception:
                continue
            if "/unverified" not in pid:
                slug_to_verified[slug].add(pid)
    data = {
        "slug_to_verified": {k: sorted(v) for k, v in slug_to_verified.items()},
        "explicit_orcids": explicit_orcids,
        "explicit_ids": explicit_ids,
        "disable": disable,
    }
    write_text_if_changed(cache_root / "resolver-cache.json", compact_json(data))
    return data


def paper_author_ids(p):
    authors = p.get("author") or []
    return [a.get("id", "") for a in authors if a.get("id")]


def paper_editor_ids(p):
    return [a.get("id", "") for a in (p.get("editor") or []) if a.get("id")]


def paper_authors_short(p):
    authors = p.get("author") or p.get("editor") or []
    return ", ".join(
        a.get("full") or f"{a.get('first', '')} {a.get('last', '')}".strip()
        for a in authors[:6]
    )


def insert_paper_row(conn, collection, pid, p, is_frontmatter=False, linked_editors=None):
    title = p.get("title") or pid
    year = p.get("year") or ""
    booktitle = p.get("booktitle") or ""
    url = p.get("url") or f"{SITE}/{pid}/"
    vid = p.get("parent_volume_id") or ""
    venue = compact_json(p.get("venue") or [])
    aids = paper_author_ids(p)
    eids = paper_editor_ids(p)
    ingest = p.get("ingest_date")
    conn.execute(
        "INSERT OR REPLACE INTO papers(pid,collection,title,year,booktitle,url,vid,venue,authors,editors,authors_short,ingest_date,is_frontmatter)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, collection, title, year, booktitle, url, vid, venue,
         compact_json(aids), compact_json(eids), paper_authors_short(p), ingest,
         1 if is_frontmatter else 0),
    )
    counts = collections.Counter(aids + list(linked_editors or []))
    for who, n in counts.items():
        if who:
            conn.execute(
                "INSERT INTO paper_people(pid,paper_id,n) VALUES(?,?,?) "
                "ON CONFLICT(pid,paper_id) DO UPDATE SET n=excluded.n",
                (who, pid, n),
            )


def insert_person_row(conn, pid, rec):
    conn.execute(
        "INSERT OR REPLACE INTO people(pid,first,last,full,orcid,record) VALUES(?,?,?,?,?,?)",
        (pid, rec.get("first", ""), rec.get("last", ""), rec.get("full", pid),
         rec.get("orcid"), compact_json(rec)),
    )


def sig_id_map_from_cache(cache_root: Path):
    sigs = json.loads((cache_root / "data/sigs.json").read_text())
    m = {}
    for key, rec in sigs.items():
        m[key] = rec.get("slug", key)
    return m


def build_state(anth, upstream: Path, cache_root: Path, db_path: Path, timings=None):
    t0 = now()
    if db_path.exists():
        db_path.unlink()
    for suffix in ("-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()
    conn = open_db(db_path)
    data = cache_root / "data"
    part_dir = data / ".state-parts"
    if not part_dir.exists():
        raise RuntimeError("full export did not produce state parts")
    order_path = data / "collection-order.json"
    cids = json.loads(order_path.read_text()) if order_path.exists() else sorted(
        p.stem for p in part_dir.glob("*.json"))
    insert_paper_sql = (
        "INSERT OR REPLACE INTO papers(pid,collection,title,year,booktitle,url,vid,venue,authors,editors,authors_short,ingest_date,is_frontmatter)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )
    insert_pp_sql = "INSERT INTO paper_people(pid,paper_id,n) VALUES(?,?,?) ON CONFLICT(pid,paper_id) DO UPDATE SET n=excluded.n"
    insert_vol_sql = (
        "INSERT OR REPLACE INTO volumes(vid,collection,ord,year,ingest_date,venue_ids,sig_ids,events,record)"
        " VALUES(?,?,?,?,?,?,?,?,?)"
    )
    paper_rows = []
    pp_rows = []
    vol_rows = []
    all_volumes = {}
    t_parts = now()
    for cid in cids:
        part_path = part_dir / f"{cid}.json"
        if not part_path.exists():
            continue
        part = json.loads(part_path.read_text())
        for row in part.get("papers", []):
            (pid, coll_id, title, year, booktitle, url, vid, venue, aids, eids,
             authors_short, ingest_date, is_fm, linked_editors) = row
            paper_rows.append((pid, coll_id, title, year, booktitle, url, vid,
                               compact_json(venue), compact_json(aids), compact_json(eids),
                               authors_short, ingest_date, 1 if is_fm else 0))
            counts = collections.Counter(list(aids) + list(linked_editors or []))
            for who, n in counts.items():
                if who:
                    pp_rows.append((who, pid, n))
        for row in part.get("volumes", []):
            (vid, coll_id, ord_idx, year, ingest_date, venue_ids, sig_ids, events, rec) = row
            vol_rows.append((vid, coll_id, ord_idx, year, ingest_date,
                             compact_json(venue_ids), compact_json(sig_ids),
                             compact_json(events), compact_json(rec)))
            all_volumes[vid] = rec
        if len(paper_rows) >= 4000:
            conn.executemany(insert_paper_sql, paper_rows)
            conn.executemany(insert_pp_sql, pp_rows)
            conn.executemany(insert_vol_sql, vol_rows)
            conn.commit()
            paper_rows.clear(); pp_rows.clear(); vol_rows.clear()
        part_path.unlink()
    if paper_rows or vol_rows:
        if paper_rows:
            conn.executemany(insert_paper_sql, paper_rows)
            conn.executemany(insert_pp_sql, pp_rows)
        if vol_rows:
            conn.executemany(insert_vol_sql, vol_rows)
        conn.commit()
    try:
        part_dir.rmdir()
        order_path.unlink(missing_ok=True)
    except OSError:
        pass
    write_text_if_changed(data / "volumes.json", compact_json(all_volumes))
    log_timing(timings, "state_parts_s", t_parts)
    t_people = now()
    # people streamed directly from cache/data/people.json
    conn.commit()
    batch = []
    for pid, rec in iter_json_object(data / "people.json"):
        batch.append((pid, rec.get("first", ""), rec.get("last", ""),
                      rec.get("full", pid), rec.get("orcid"), compact_json(rec)))
        if len(batch) >= 5000:
            conn.executemany(
                "INSERT OR REPLACE INTO people(pid,first,last,full,orcid,record) VALUES(?,?,?,?,?,?)",
                batch,
            )
            batch.clear()
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO people(pid,first,last,full,orcid,record) VALUES(?,?,?,?,?,?)",
            batch,
        )
    log_timing(timings, "state_people_s", t_people)
    t_rest = now()
    # venues / events / sigs
    for table, fname in (("venues", "venues.json"), ("events", "events.json"), ("sigs", "sigs.json")):
        d = json.loads((data / fname).read_text())
        conn.executemany(
            f"INSERT OR REPLACE INTO {table}({'vid' if table == 'venues' else 'eid' if table == 'events' else 'sid'},record) VALUES(?,?)",
            [(k, compact_json(v)) for k, v in d.items()],
        )
    # explicit event links and collection event definitions
    from acl_anthology.collections.types import EventLink
    from acl_anthology.utils.ids import build_id
    try:
        for event in anth.events.values():
            if getattr(event, "is_explicit", False):
                for vol in event.volumes():
                    conn.execute(
                        "INSERT OR IGNORE INTO explicit_event_volumes(event_id,vid) VALUES(?,?)",
                        (event.id, vol.full_id),
                    )
            for vol_tuple, link_type in event.colocated_ids.items():
                if link_type == EventLink.EXPLICIT:
                    try:
                        vid = build_id(*vol_tuple)
                    except Exception:
                        continue
                    conn.execute("INSERT OR IGNORE INTO explicit_colocated(vid) VALUES(?)", (vid,))
    except Exception:
        pass
    for cid, coll in anth.collections.items():
        ev = getattr(coll, "event", None)
        if ev is not None:
            conn.execute("INSERT OR REPLACE INTO collection_events(collection,event_id) VALUES(?,?)", (cid, ev.id))
    # sources
    fps = source_fingerprints(upstream)
    conn.executemany(
        "INSERT OR REPLACE INTO sources(path,mtime_ns,size) VALUES(?,?,?)",
        [(k, v[0], v[1]) for k, v in fps.items()],
    )
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema','1')")
    conn.executescript(SQL_INDEXES)
    conn.commit()
    conn.close()
    log_timing(timings, "state_rest_s", t_rest)
    log_timing(timings, "state_s", t0)

def batch_convert_volumes(cache_root: Path, volume_ids=None, max_workers=None):
    bib2xml = shutil.which("bib2xml")
    xml2end = shutil.which("xml2end")
    if not bib2xml or not xml2end:
        if os.environ.get("ACL_SKIP_BIBUTILS"):
            return
        raise RuntimeError("bibutils (bib2xml/xml2end) is required for citation conversion")
    vd = cache_root / "data-export/volumes"
    if not vd.exists():
        return
    if volume_ids is None:
        files = sorted(vd.glob("*.bib"))
    else:
        files = [vd / f"{v}.bib" for v in sorted(volume_ids) if (vd / f"{v}.bib").exists()]
    if not files:
        return
    entry_re = re.compile(rb"(?m)^@[A-Za-z]+\s*\{")
    bom = b"\xef\xbb\xbf"
    close = b"</modsCollection>\n"

    def convert_batch(batch):
        texts = []
        counts = []
        for f in batch:
            b = f.read_bytes()
            texts.append(b)
            counts.append(len(entry_re.findall(b)))
        if sum(counts) == 0:
            # no entries: match upstream by running per file
            for f in batch:
                b = f.read_bytes()
                mods = subprocess.run([bib2xml, "-nt"], input=b, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, check=True).stdout
                write_if_changed(f.with_suffix(".xml"), mods)
                endf = subprocess.run([xml2end], input=mods, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, check=True).stdout
                write_if_changed(f.with_suffix(".enw"), endf)
            return 0
        inp = b"\n".join(texts)
        mods = subprocess.run([bib2xml, "-nt"], input=inp, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True).stdout
        endf = subprocess.run([xml2end], input=mods, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True).stdout
        parts = re.split(rb"<mods ", mods)
        header = parts[0].lstrip(bom)
        entries = [b"<mods " + p for p in parts[1:]]
        if entries and entries[-1].endswith(close):
            entries[-1] = entries[-1][:-len(close)]
        raw = endf
        if raw.startswith(bom):
            raw = raw[len(bom):]
        records = raw.split(b"\n\n")
        if records and records[-1] == b"":
            records.pop()
        total = sum(counts)
        if len(entries) != total or len(records) != total:
            raise RuntimeError(f"bibutils batch count mismatch: entries={len(entries)} records={len(records)} expected={total}")
        idx = 0
        for f, c in zip(batch, counts):
            if c == 0:
                continue
            xml = bom + header + b"".join(entries[idx:idx + c]) + close
            enw = bom + b"\n\n".join(records[idx:idx + c]) + b"\n\n"
            write_if_changed(f.with_suffix(".xml"), xml)
            write_if_changed(f.with_suffix(".enw"), enw)
            idx += c
        return total

    # group volumes into batches by entry count to limit subprocess output size
    batches = []
    cur = []
    cur_entries = 0
    # estimate entries cheaply by file size? read once for grouping; batch converter reads again; ok
    for f in files:
        b = f.read_bytes()
        c = len(entry_re.findall(b))
        if cur and (cur_entries + c > 800 or len(cur) >= 64):
            batches.append(cur)
            cur = []
            cur_entries = 0
        cur.append(f)
        cur_entries += c
    if cur:
        batches.append(cur)
    workers = max_workers or min(6, os.cpu_count() or 1)
    if len(batches) <= 1 or workers <= 1:
        for batch in batches:
            convert_batch(batch)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(convert_batch, batches))



def _concise_volume_text(bibtex: str, url_prefix: str) -> str:
    concise = bibtex.replace(
        'publisher = "Association for Computational Linguistics",',
        "publisher = acl,",
    )
    concise = re.sub(rf'url = "{re.escape(url_prefix)}/(.*)"', r"url = anth # {\1}", concise)
    concise = re.sub(r",\n +", ",", concise)
    concise = re.sub(r"  and\n +", " and ", concise)
    concise = re.sub(r",?\n}", "}", concise)
    return concise


def _write_volume_cite_members(args):
    vf, cache_dir = args
    from acl_anthology import config
    vf = Path(vf)
    cache_dir = Path(cache_dir)
    vid = vf.stem
    bibtex = vf.read_text(encoding="utf-8")
    concise = _concise_volume_text(bibtex, config.url_prefix)
    (cache_dir / f"{vid}.concise").write_bytes((concise + "\n").encode("utf-8"))
    import gzip as _gzip
    (cache_dir / f"{vid}.gz").write_bytes(_gzip.compress((bibtex + "\n").encode("utf-8"), compresslevel=3, mtime=0))
    return vid


def _write_collection_abs_member(args):
    cf, cache_dir = args
    cf = Path(cf)
    cache_dir = Path(cache_dir)
    coll = json.loads(cf.read_text(encoding="utf-8"))
    chunks = []
    for entry in coll.values():
        if bibtex := entry.get("bibtex"):
            chunks.append(bibtex)
            chunks.append("\n")
    import gzip as _gzip
    (cache_dir / f"{cf.stem}.abs.gz").write_bytes(
        _gzip.compress("".join(chunks).encode("utf-8"), compresslevel=3, mtime=0)
    )
    return cf.stem


def _create_shards_fast(cache_root: Path, max_shard_mb=49, prefix="anthology"):
    from acl_anthology import config
    import hashlib, mmap
    cite_dir = cache_root / "citation-cache"
    cite_dir.mkdir(parents=True, exist_ok=True)
    bib_path = cache_root / "data-export" / f"{prefix}.bib"
    if not bib_path.exists():
        return
    max_bytes = int(max_shard_mb * 1024 * 1024)
    hash_path = cite_dir / "shards.json"
    old_hashes = {}
    try:
        old_hashes = json.loads(hash_path.read_text())
    except Exception:
        pass
    new_hashes = {}
    ws = b" \t\n\r\v\f"
    with open(bib_path, "rb") as fh:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        mv = memoryview(mm)
        try:
            nl = mm.find(b"\n")
            if nl < 0:
                header_b = mm[:]
                rest_start = len(mm)
            else:
                header_b = mm[:nl + 1]
                rest_start = nl + 1
            starts = [m.start() for m in re.finditer(rb"@[A-Za-z]+", mm, rest_start)]
            spans = []
            for i, p0 in enumerate(starts):
                p1 = starts[i + 1] if i + 1 < len(starts) else len(mm)
                while p0 < p1 and mm[p0] in ws:
                    p0 += 1
                while p1 > p0 and mm[p1 - 1] in ws:
                    p1 -= 1
                if p1 > p0:
                    spans.append((p0, p1))
            if not spans:
                return
            header_len = len(header_b)
            # group entries into shards
            shards = []
            cur_start = 0
            cur_size = header_len
            for idx, (a, b) in enumerate(spans):
                e_size = (b - a) + 1
                if idx > cur_start and cur_size + e_size > max_bytes:
                    shards.append((cur_start, idx))
                    cur_start = idx
                    cur_size = header_len
                cur_size += e_size
            shards.append((cur_start, len(spans)))
            shard_filenames = [f"{prefix}-{i}.bib" for i in range(1, len(shards) + 1)]
            year_re = re.compile(rb'year = "(\d{4})"')
            shard_ranges = []
            for a_idx, b_idx in shards:
                top = bottom = None
                m1 = year_re.search(mm[spans[a_idx][0]:spans[a_idx][1]])
                if m1:
                    top = int(m1.group(1))
                m2 = year_re.search(mm[spans[b_idx - 1][0]:spans[b_idx - 1][1]])
                if m2:
                    bottom = int(m2.group(1))
                shard_ranges.append(f"{bottom}-{top}" if top and bottom else "")
            header_lines = [
                "% This file is one of multiple shards of the consolidated anthology.bib file.",
                "% The shards have been created to fit under size limits.",
                "%",
            ]
            for fname, yr in zip(shard_filenames, shard_ranges):
                header_lines.append(f"% - {config.url_prefix}/{fname} ({yr})")
            shard_header = ("\n".join(header_lines) + "\n%\n").encode("utf-8")
            orig = b"% Original file:\n" + bytes(header_b).strip() + b"\n\n"
            for fname, (a_idx, b_idx) in zip(shard_filenames, shards):
                h = hashlib.sha256()
                h.update(shard_header); h.update(orig)
                for i in range(a_idx, b_idx):
                    a, b = spans[i]
                    h.update(mv[a:b]); h.update(b"\n")
                digest = h.hexdigest()
                new_hashes[fname] = digest
                if old_hashes.get(fname) == digest and (bib_path.with_name(fname)).exists():
                    continue
                out_path = bib_path.with_name(fname)
                tmp = out_path.with_name("." + fname + ".tmp")
                with open(tmp, "wb") as out:
                    out.write(shard_header); out.write(orig)
                    for i in range(a_idx, b_idx):
                        a, b = spans[i]
                        out.write(mv[a:b]); out.write(b"\n")
                os.replace(tmp, out_path)
            # remove stale sharder files from prior shard counts
            for fname in old_hashes:
                if fname not in new_hashes:
                    pth = bib_path.with_name(fname)
                    if pth.exists():
                        pth.unlink()
            write_text_if_changed(hash_path, compact_json(new_hashes))
        finally:
            mv.release()
            mm.close()



def _copy_file_to_fd(path: Path, out_fd):
    try:
        with open(path, "rb") as sf:
            size = os.fstat(sf.fileno()).st_size
            sent = 0
            while sent < size:
                n = os.sendfile(out_fd, sf.fileno(), sent, size - sent)
                if n <= 0:
                    break
                sent += n
            if sent == size:
                return
    except Exception:
        pass
    with open(path, "rb") as sf:
        shutil.copyfileobj(sf, os.fdopen(os.dup(out_fd), "wb"))


def generate_globals(cache_root: Path, ceb, changed_volumes=None, changed_collections=None, full=False, timings=None):
    """Generate consolidated citation bundles incrementally.

    Per-volume concise/gzip members and per-collection abstract gzip members
    are cached.  Unchanged members are copied verbatim into the consolidated
    bundles; only changed members are regenerated.  This keeps incremental
    citation publication proportional to the changed collection/volume rather
    than rereading all 700 MB of paper JSON on every edit.
    """
    from datetime import date
    from acl_anthology import config
    from acl_anthology.utils.ids import infer_year
    import concurrent.futures
    import gzip
    cite_dir = cache_root / "citation-cache"
    vol_cache = cite_dir / "volumes"
    coll_cache = cite_dir / "collections"
    vol_cache.mkdir(parents=True, exist_ok=True)
    coll_cache.mkdir(parents=True, exist_ok=True)
    de = cache_root / "data-export"
    vd = de / "volumes"
    vol_files = sorted(vd.glob("*.bib"), key=lambda p: (infer_year(p.stem), p.stem), reverse=True)
    coll_files = sorted((cache_root / "data/papers").glob("*.json"),
                        key=lambda p: (infer_year(p.stem), p.stem), reverse=True)
    workers = min(6, os.cpu_count() or 1)
    t = now()
    if full:
        for f in cite_dir.rglob("*"):
            if f.is_file():
                f.unlink()
        tasks = [(str(vf), str(vol_cache)) for vf in vol_files]
        if workers > 1 and len(tasks) > 8:
            import concurrent.futures as cf
            import multiprocessing as mp
            with cf.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as ex:
                list(ex.map(_write_volume_cite_members, tasks, chunksize=16))
        else:
            for tsk in tasks:
                _write_volume_cite_members(tsk)
        ctasks = [(str(cf_), str(coll_cache)) for cf_ in coll_files]
        if workers > 1 and len(ctasks) > 8:
            import concurrent.futures as cf
            import multiprocessing as mp
            with cf.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as ex:
                list(ex.map(_write_collection_abs_member, ctasks, chunksize=8))
        else:
            for tsk in ctasks:
                _write_collection_abs_member(tsk)
    else:
        want_vols = set(changed_volumes or [])
        for vid in want_vols:
            vf = vd / f"{vid}.bib"
            if vf.exists():
                _write_volume_cite_members((str(vf), str(vol_cache)))
            else:
                for ext in (".concise", ".gz"):
                    pth = vol_cache / f"{vid}{ext}"
                    if pth.exists():
                        pth.unlink()
        want_colls = set(changed_collections or [])
        for cid in want_colls:
            cf_ = cache_root / "data/papers" / f"{cid}.json"
            if cf_.exists():
                _write_collection_abs_member((str(cf_), str(coll_cache)))
    log_timing(timings, "citation_members_s", t)
    today = date.today().isoformat()
    need_vol_bundles = bool(full or changed_volumes)
    need_abs_bundle = bool(full or changed_volumes or changed_collections)
    if need_vol_bundles:
        t = now()
        raw_path = de / "anthology.bib"
        header_raw = (
            f"% {config.url_prefix}/{raw_path.name} generated on {today}\n\n"
            f"@string{{acl = {{Association for Computational Linguistics}}}}\n"
            f"@string{{anth = {{{config.url_prefix}/}}}}\n\n"
        ).encode("utf-8")
        with open(raw_path, "wb") as out:
            out.write(header_raw)
            out.flush()
            for vf in vol_files:
                _copy_file_to_fd(vol_cache / f"{vf.stem}.concise", out.fileno())
        log_timing(timings, "cite_raw_s", t)
        t = now()
        header_gz = gzip.compress(
            f"% {config.url_prefix}/anthology.bib.gz generated on {today}\n\n".encode("utf-8"),
            compresslevel=9, mtime=0,
        )
        with open(de / "anthology.bib.gz", "wb") as out:
            out.write(header_gz)
            out.flush()
            for vf in vol_files:
                _copy_file_to_fd(vol_cache / f"{vf.stem}.gz", out.fileno())
        log_timing(timings, "cite_gz_s", t)
        t = now()
        _create_shards_fast(cache_root, ceb.MAX_SHARD_MB, prefix="anthology")
        log_timing(timings, "cite_shards_s", t)
    if need_abs_bundle:
        t = now()
        with open(de / "anthology+abstracts.bib.gz", "wb") as out:
            for cf_ in coll_files:
                pth = coll_cache / f"{cf_.stem}.abs.gz"
                if pth.exists():
                    _copy_file_to_fd(pth, out.fileno())
        log_timing(timings, "cite_abs_s", t)
    log_timing(timings, "citation_assemble_s", t)


_FULL_ANTH = None
_FULL_CHD = None
_FULL_CACHE = None
_FULL_EXTRA_ALIASES = None
_FULL_PEOPLE_PARTS = None


def _export_collection_parallel(cid):
    anth = _FULL_ANTH
    chd = _FULL_CHD
    cache_root = Path(_FULL_CACHE)
    coll = anth.collections[cid]
    collection_papers = {}
    volume_bibtex = {}
    volume_part = {}
    state_papers = []
    state_volumes = []
    for ord_idx, volume in enumerate(coll.volumes()):
        volume_bibtex[volume.full_id] = []
        volume_data = {
            "booktitle": volume.title.as_text(),
            "parent_volume_id": volume.full_id,
            "year": volume.year,
            "venue": volume.venue_ids,
        }
        for key in ("address", "publisher", "isbn", "month"):
            if (value := getattr(volume, key)) is not None:
                volume_data[key] = value
        if events := volume.get_events():
            volume_data["events"] = sorted(event.id for event in events if event.is_explicit)
        for paper in volume.papers():
            data = volume_data.copy()
            try:
                data.update(chd.paper_to_dict(paper))
            except ValueError:
                continue
            collection_papers[paper.full_id] = data
            if "bibtex" in data:
                volume_bibtex[volume.full_id].append(paper.to_bibtex(with_abstract=False))
            linked_editors = []
            for ns in getattr(paper, "_editors", ()):
                try:
                    linked_editors.append(anth.people._resolve_namespec(ns, allow_creation=True).id)
                except Exception:
                    pass
            state_papers.append([
                paper.full_id, cid, data.get("title") or paper.full_id, data.get("year") or "",
                data.get("booktitle") or "", data.get("url") or "", data.get("parent_volume_id") or "",
                data.get("venue") or [], paper_author_ids(data), paper_editor_ids(data),
                paper_authors_short(data), data.get("ingest_date"),
                1 if paper.is_frontmatter else 0, linked_editors,
            ])
        vdict = chd.volume_to_dict(volume)
        volume_part[volume.full_id] = vdict
        state_volumes.append([
            volume.full_id, cid, ord_idx, volume.year,
            volume.ingest_date.isoformat(),
            list(volume.venue_ids), list(volume.sig_ids),
            sorted(e.id for e in volume.get_events()),
            vdict,
        ])
    out_papers = cache_root / "data/papers" / f"{cid}.json"
    out_papers.write_bytes(chd.ENCODER.encode(collection_papers))
    for vid, bibtex in volume_bibtex.items():
        (cache_root / "data-export/volumes" / f"{vid}.bib").write_text(
            "\n".join(bibtex) + "\n", encoding="utf-8")
    (cache_root / "data/.state-parts" / f"{cid}.json").write_text(
        compact_json({"papers": state_papers, "volumes": state_volumes}), encoding="utf-8")
    return cid


def _export_people_chunk(task):
    anth = _FULL_ANTH
    chd = _FULL_CHD
    cache_root = Path(_FULL_CACHE)
    extra_aliases = _FULL_EXTRA_ALIASES or {}
    part_no, pids = task
    from collections import Counter
    from datetime import date
    lines = []
    for person_id in pids:
        person = anth.people[person_id]
        cname = person.canonical_name
        papers = sorted(
            person.papers(),
            key=lambda paper: (paper.year, paper.full_id),
            reverse=True,
        )
        data = {
            "first": cname.first,
            "last": cname.last,
            "full": cname.as_full(),
            "slug": person_id,
            "papers": [paper.full_id for paper in papers],
            "coauthors": sorted(
                anth.people.find_coauthors_counter(person, include_volumes=False).most_common(),
                key=lambda item: (
                    -item[1],
                    anth.people[item[0]].canonical_name.last,
                    anth.people[item[0]].canonical_name.as_last_first(),
                    anth.people[item[0]].id,
                ),
            ),
            "venues": sorted(
                Counter(venue for paper in papers for venue in paper.venue_ids).most_common(),
                key=lambda item: (-item[1], item[0]),
            ),
        }
        latest_ingest_date = chd.latest_owned_ingest_date(papers, [])
        if latest_ingest_date == chd.UNKNOWN_INGEST_DATE:
            latest_ingest_date = date(2018, 1, 1)
        data["latest_ingest_date"] = latest_ingest_date.isoformat()
        debut_years = [int(paper.year) for paper in papers if paper.year.isdigit()]
        if debut_years:
            data["first_year"] = min(debut_years)
        if len(person.names) > 1:
            data["variant_entries"] = []
            diff_script_variants = []
            for n in person.names[1:]:
                data["variant_entries"].append({"first": n.first, "last": n.last, "full": n.as_full()})
                if n.script is not None:
                    diff_script_variants.append(n.as_full())
            if diff_script_variants and chd.is_verified_person_id(person_id):
                data["full"] = f"{data['full']} ({', '.join(diff_script_variants)})"
        name_variants = sorted({variant.as_full() for namespec in person.namespecs() for variant in namespec.variants})
        if name_variants:
            data["name_variants"] = name_variants
        if person.comment is not None:
            data["comment"] = person.comment
        if person.orcid is not None:
            data["orcid"] = person.orcid
        similar = person.similar()
        data["similar_verified"] = sorted(p.id for p in similar if p.is_explicit)
        data["similar_unverified"] = sorted(p.id for p in similar if not p.is_explicit)
        if person_id in extra_aliases:
            data["aliases"] = sorted(extra_aliases[person_id])
        lines.append(json.dumps(person_id, ensure_ascii=False) + ":" + compact_json(data))
    part_path = cache_root / "data/.people-parts" / f"part-{part_no:04d}.json"
    part_path.write_text(",\n".join(lines), encoding="utf-8")
    return part_no


def _export_people_parallel(anth, chd, cache_root: Path):
    import concurrent.futures, multiprocessing as mp
    global _FULL_ANTH, _FULL_CHD, _FULL_CACHE, _FULL_EXTRA_ALIASES, _FULL_PEOPLE_PARTS
    parts_dir = cache_root / "data/.people-parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    all_pids = [pid for pid, _ in anth.people.items()]
    existing_stripped = {pid.replace("/unverified", "") for pid in all_pids}
    extra_aliases = collections.defaultdict(list)
    for slug in set(anth.people.slugs_to_verified_ids.keys()) - existing_stripped:
        ids = anth.people.slugs_to_verified_ids[slug]
        if len(ids) > 1:
            target_id = sorted(ids, key=lambda pid: (len(list(anth.people[pid].anthology_items())), pid))[-1]
        else:
            target_id = list(ids)[0]
        extra_aliases[target_id].append(slug)
    _FULL_ANTH = anth
    _FULL_CHD = chd
    _FULL_CACHE = str(cache_root)
    _FULL_EXTRA_ALIASES = {k: sorted(v) for k, v in extra_aliases.items()}
    workers = min(6, os.cpu_count() or 1)
    chunks = max(workers * 4, 1)
    size = max(1, (len(all_pids) + chunks - 1) // chunks)
    tasks = [(i, all_pids[i * size:(i + 1) * size]) for i in range(chunks) if all_pids[i * size:(i + 1) * size]]
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as ex:
        list(ex.map(_export_people_chunk, tasks))
    out_path = cache_root / "data/people.json"
    with open(out_path, "wb") as out:
        out.write(b"{")
        first = True
        for i in range(chunks):
            part = parts_dir / f"part-{i:04d}.json"
            if not part.exists():
                continue
            data = part.read_bytes()
            if not data:
                part.unlink()
                continue
            if not first:
                out.write(b",\n")
            out.write(data)
            first = False
            part.unlink()
    try:
        parts_dir.rmdir()
    except OSError:
        pass
    with open(out_path, "ab") as out:
        out.write(b"}")


def generate_people_search_indexes(cache_root: Path, db_path: Path, chd):
    import shutil as _shutil
    from collections import Counter as _Counter
    conn = sqlite3.connect(str(db_path))
    buckets = {b: [] for b in chd.AUTHOR_INDEX_BUCKETS}
    orcids = {}
    verified_count = 0
    orcid_count = 0
    hist = _Counter()
    hist_v = _Counter()
    rows = conn.execute("SELECT pid,record FROM people")
    for pid, rec_json in rows:
        rec = json.loads(rec_json)
        # stats
        is_ver = "/unverified" not in pid
        if is_ver:
            verified_count += 1
        if rec.get("orcid"):
            orcid_count += 1
            orc = rec["orcid"]
            orcids.setdefault(orc[-1], {})[orc] = pid
        fy = rec.get("first_year")
        if fy is not None:
            hist[int(fy)] += 1
            if is_ver:
                hist_v[int(fy)] += 1
        # search row
        alternate_names = [v["full"] for v in rec.get("variant_entries", [])]
        name_variants = rec.get("name_variants", [])
        comment = rec.get("comment", "")
        orcid = rec.get("orcid", "")
        row = [rec.get("full", pid), chd.encode_author_id(pid, rec.get("full", pid)),
               len(rec.get("papers", [])), orcid, alternate_names, comment, name_variants]
        canonical_name = " ".join(x for x in (rec.get("first"), rec.get("last")) if x)
        if canonical_name and canonical_name != rec.get("full"):
            row.append(canonical_name)
        chd.trim_trailing_empty(row)
        searchable = " ".join([rec.get("full", ""), canonical_name, *alternate_names, *name_variants, orcid])
        for b in chd.collect_search_bucket_keys(searchable):
            buckets[b].append((pid, row))
    conn.close()
    index_dir = cache_root / "static/people/index"
    if index_dir.exists():
        _shutil.rmtree(index_dir)
    index_dir.mkdir(parents=True)
    for bucket, entries in buckets.items():
        entries.sort(key=lambda item: (item[1][0].casefold(), item[0]))
        (index_dir / f"{bucket}.json").write_bytes(chd.ENCODER.encode([row for _, row in entries]))
    orcid_dir = cache_root / "static/people/orcid"
    if orcid_dir.exists():
        _shutil.rmtree(orcid_dir)
    orcid_dir.mkdir(parents=True)
    for shard, mapping in orcids.items():
        (orcid_dir / f"{shard}.json").write_bytes(chd.ENCODER.encode(mapping))
    total_people = conn_total = None
    # author count via SQLite after close? reopen quick
    conn = sqlite3.connect(str(db_path))
    total = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    conn.close()
    if hist:
        lo, hi = min(hist), max(hist)
        histo = [{"year": y, "count": hist.get(y, 0), "verified_count": hist_v.get(y, 0)} for y in range(lo, hi + 1)]
    else:
        histo = []
    stats = {
        "author_count": total,
        "verified_author_count": verified_count,
        "unverified_author_count": total - verified_count,
        "orcid_author_count": orcid_count,
        "first_paper_year_hist": histo,
    }
    (cache_root / "data/people_stats.json").write_bytes(chd.ENCODER.encode(stats))


def _export_papers_volumes_parallel(anth, chd, cache_root: Path):
    import concurrent.futures
    global _FULL_ANTH, _FULL_CHD, _FULL_CACHE
    (cache_root / "data/papers").mkdir(parents=True, exist_ok=True)
    (cache_root / "data/.state-parts").mkdir(parents=True, exist_ok=True)
    (cache_root / "data-export/volumes").mkdir(parents=True, exist_ok=True)
    _FULL_ANTH = anth
    _FULL_CHD = chd
    _FULL_CACHE = str(cache_root)
    cids = list(anth.collections.keys())
    workers = min(6, os.cpu_count() or 1)
    import multiprocessing as mp
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as ex:
        for _ in ex.map(_export_collection_parallel, cids, chunksize=1):
            pass
    # volumes.json is assembled by build_state from compact state parts; keep only order
    (cache_root / "data/collection-order.json").write_text(compact_json(cids))


def full_sync(upstream: Path, cache_root: Path, db_path: Path, timings=None):
    from omegaconf import OmegaConf
    from acl_anthology import Anthology, config
    sys.path.insert(0, str(upstream / "bin"))
    import create_hugo_data as chd
    import create_extra_bib as ceb
    try:
        OmegaConf.resolve(config)
    except Exception:
        pass
    t0 = now()
    if cache_root.exists():
        shutil.rmtree(cache_root)
    cache_root.mkdir(parents=True)
    anth = Anthology(datadir=str(upstream / "data"), suppress_warnings=False, verbose=False).load_all()
    log_timing(timings, "load_anthology_s", t0)
    t1 = now()
    _export_papers_volumes_parallel(anth, chd, cache_root)
    chd.export_homepage_stats(anth, str(cache_root), dryrun=False)
    chd.export_venues(anth, str(cache_root), dryrun=False)
    chd.export_events(anth, str(cache_root), dryrun=False)
    chd.export_sigs(anth, str(cache_root), dryrun=False)
    _export_people_parallel(anth, chd, cache_root)
    chd.export_author_metrics(anth, str(cache_root), dryrun=False)
    log_timing(timings, "export_data_s", t1)
    t2 = now()
    shutil.copyfile(upstream / "data/json/people.json", cache_root / "source-people.json")
    build_resolver_cache(upstream, cache_root)
    build_state(anth, upstream, cache_root, db_path, timings)
    generate_people_search_indexes(cache_root, db_path, chd)
    # Normalize SIG volume lists deterministically (upstream uses set iteration order).
    conn = open_db(db_path)
    recompute_sigs(conn, cache_root)
    conn.close()
    log_timing(timings, "state_total_s", t2)
    t3 = now()
    generate_globals(cache_root, ceb, full=True, timings=timings)
    dirty_path = cache_root / "citation-bundles-dirty.json"
    if dirty_path.exists():
        dirty_path.unlink()
    log_timing(timings, "citation_globals_s", t3)
    t4 = now()
    batch_convert_volumes(cache_root)
    log_timing(timings, "citation_convert_s", t4)
    return {"mode": "full"}



# ---------------------------------------------------------------------------
# Incremental authoritative sync
# ---------------------------------------------------------------------------

def load_volume_rows(conn):
    rows = conn.execute(
        "SELECT vid,collection,ord,year,ingest_date,venue_ids,sig_ids,events,record FROM volumes"
    ).fetchall()
    out = {}
    for vid, cid, ordv, year, ingest, venue_ids, sig_ids, events, rec in rows:
        out[vid] = {
            "vid": vid, "collection": cid, "ord": ordv, "year": year,
            "ingest_date": ingest,
            "venue_ids": json.loads(venue_ids), "sig_ids": json.loads(sig_ids),
            "events": json.loads(events), "record": json.loads(rec),
        }
    return out


def _newly_ingested_years(vol_rows, excluded=frozenset()):
    from datetime import date, timedelta
    today = date.today()
    cutoff = today - timedelta(days=45)
    years = set()
    for v in vol_rows:
        if v["vid"] in excluded:
            continue
        try:
            d = date.fromisoformat(v["ingest_date"])
        except Exception:
            continue
        if cutoff <= d <= today:
            years.add(str(v["year"]))
    return sorted(years)


def _latest_owned_ingest(vol_rows, excluded=frozenset()):
    from acl_anthology.constants import UNKNOWN_INGEST_DATE
    best = None
    for v in vol_rows:
        if v["vid"] in excluded:
            continue
        try:
            d = date_from_iso(v["ingest_date"])
        except Exception:
            continue
        if best is None or d > best:
            best = d
    return (best or UNKNOWN_INGEST_DATE).isoformat()


def date_from_iso(s):
    from datetime import date
    return date.fromisoformat(s)


def recompute_venues(conn, cache_root, chd, explicit_colocated, timings=None, vols=None):
    old = json.loads((cache_root / "data/venues.json").read_text())
    if vols is None:
        vols = load_volume_rows(conn)
    for v in vols.values():
        v["local_id"] = v["vid"][len(v["collection"]) + 1:] if v["collection"] and v["vid"].startswith(v["collection"] + "-") else v["vid"]
    new = {}
    changed = []
    for venue_id, base in old.items():
        data = {k: base.get(k) for k in (
            "acronym", "is_acl", "is_toplevel", "name", "slug", "oldstyle_letter",
            "url", "description", "type", "related",
        ) if k in base}
        vlist = [v for v in vols.values() if venue_id in v["venue_ids"]]
        vlist.sort(key=lambda v: (v["year"], v["collection"], v["ord"]))
        by_year = {}
        for v in vlist:
            by_year.setdefault(v["year"], []).append(v["vid"])
        data["volumes_by_year"] = by_year
        data["years"] = list(by_year.keys())
        data["newly_ingested_years"] = _newly_ingested_years(vlist)
        owned = _newly_ingested_years(vlist, explicit_colocated)
        data["homepage_group"] = chd.homepage_venue_group(venue_id, owned)
        data["homepage_sort_key"] = chd.homepage_venue_sort_key(venue_id, base.get("acronym", ""), data["homepage_group"])
        data["latest_ingest_date"] = _latest_owned_ingest(vlist, explicit_colocated)
        if base != data:
            changed.append(venue_id)
        new[venue_id] = data
    if changed:
        write_text_if_changed(cache_root / "data/venues.json", compact_json(new))
        # venue search index
        rows = chd.build_venue_search_index(new)
        import msgspec
        write_if_changed(cache_root / "static/venues/index.json", msgspec.json.encode(rows))
    return changed


def recompute_events(conn, cache_root, chd, venues_data, explicit_updates, timings=None, affected_event_ids=None, vols=None):
    events_path = cache_root / "data/events.json"
    old = json.loads(events_path.read_text())
    if vols is None:
        vols = load_volume_rows(conn)
    for v in vols.values():
        v["local_id"] = v["vid"][len(v["collection"]) + 1:] if v["collection"] and v["vid"].startswith(v["collection"] + "-") else v["vid"]
    by_event = collections.defaultdict(list)
    for v in vols.values():
        for eid in v["events"]:
            by_event[eid].append(v)
    if affected_event_ids is None:
        event_ids = set(old) | set(by_event) | set(explicit_updates)
    else:
        event_ids = set(affected_event_ids) | set(explicit_updates)
    new = dict(old)
    changed = []
    for eid in sorted(event_ids):
        base = dict(old.get(eid, {}))
        if eid in explicit_updates:
            base.update(explicit_updates[eid])
        try:
            main_venue, year = eid.split("-")
        except ValueError:
            # Nonstandard event id; preserve existing record.
            if eid in old:
                new[eid] = old[eid]
                continue
            continue
        if main_venue not in venues_data:
            continue
        data = {
            "venue": main_venue,
            "links": base.get("links", []),
            "year": year,
        }
        if base.get("location"):
            data["location"] = base["location"]
        if base.get("dates"):
            data["dates"] = base["dates"]
        vlist = by_event.get(eid, [])
        old_rank = {vid: i for i, vid in enumerate(old.get(eid, {}).get("volumes", []))}
        ordered = []
        for v in vlist:
            venue_ids = v["venue_ids"]
            sort_order = min(venue_ids) if venue_ids else ""
            if main_venue in venue_ids:
                sort_order = f"{venue_ids.index(main_venue):04d}"
            elif ".findings" in v["collection"]:
                sort_order = "0100"
            elif main_venue == v["local_id"]:
                sort_order = "0200"
            ordered.append((sort_order, v))
        ordered.sort(key=lambda x: (x[0], old_rank.get(x[1]["vid"], 10**9), x[1]["vid"]))
        vids = [v["vid"] for _, v in ordered]
        data["volumes"] = vids
        data["volume_count"] = len(vids)
        paper_count = 0
        doi_count = 0
        for v in vlist:
            rec = v["record"]
            paper_count += rec.get("paper_count", 0)
            doi_count += rec.get("doi_paper_count", 0)
        author_count = 0
        orcid_count = 0
        if vids:
            marks = ",".join("?" * len(vids))
            try:
                row = conn.execute(
                    f"SELECT COUNT(DISTINCT j.value) FROM papers p, json_each(p.authors) j WHERE p.vid IN ({marks}) AND p.is_frontmatter=0",
                    vids,
                ).fetchone()
                author_count = row[0] or 0
                row = conn.execute(
                    f"SELECT COUNT(DISTINCT j.value) FROM papers p, json_each(p.authors) j JOIN people pe ON pe.pid=j.value WHERE p.vid IN ({marks}) AND p.is_frontmatter=0 AND pe.orcid IS NOT NULL",
                    vids,
                ).fetchone()
                orcid_count = row[0] or 0
            except Exception:
                authors = set()
                for v in vlist:
                    for (aj,) in conn.execute(
                        "SELECT authors FROM papers WHERE vid=? AND is_frontmatter=0", (v["vid"],)
                    ):
                        authors.update(json.loads(aj or "[]"))
                author_count = len(authors)
                if authors:
                    qmarks = ",".join("?" * len(authors))
                    orcid_count = conn.execute(
                        f"SELECT COUNT(*) FROM people WHERE orcid IS NOT NULL AND pid IN ({qmarks})",
                        list(authors),
                    ).fetchone()[0]
                else:
                    orcid_count = 0
        data["paper_count"] = paper_count
        data["doi_paper_count"] = doi_count
        data["author_count"] = author_count
        data["orcid_author_count"] = orcid_count
        vol_venues = {}
        for vid in vids:
            v = next(x for x in vlist if x["vid"] == vid)
            out = []
            for venue_id in v["venue_ids"]:
                rec = venues_data.get(venue_id, {})
                if rec.get("acronym", "").lower() == "ws":
                    continue
                out.append(venue_id)
            vol_venues[vid] = out
        data["vol_venues"] = vol_venues
        if base.get("title") is not None:
            data["title"] = base["title"]
        else:
            data["title"] = f"{venues_data[main_venue]['name']} ({year})"
        if old.get(eid) != data:
            changed.append(eid)
        new[eid] = data
    if changed:
        write_text_if_changed(events_path, compact_json(new))
    return changed


def recompute_sigs(conn, cache_root, timings=None, vols=None):
    sigs_path = cache_root / "data/sigs.json"
    old = json.loads(sigs_path.read_text())
    if vols is None:
        vols = load_volume_rows(conn)
    by_sig = collections.defaultdict(list)
    for v in vols.values():
        for sid in v["sig_ids"]:
            by_sig[sid].append(v)
    new = {}
    changed = []
    for key, base in old.items():
        data = {k: v for k, v in base.items() if k != "volumes_by_year"}
        slug = base.get("slug", key)
        vlist = sorted(by_sig.get(slug, []), key=lambda v: (v["year"], v["collection"], v["ord"]))
        by_year = {}
        # preserve external meetings from previous record
        for year, items in (base.get("volumes_by_year") or {}).items():
            ext = [x for x in items if isinstance(x, dict)]
            if ext:
                by_year[year] = ext
        for v in vlist:
            by_year.setdefault(v["year"], []).append(v["vid"])
        data["volumes_by_year"] = by_year
        data["years"] = sorted(by_year.keys())
        if base != data:
            changed.append(key)
        new[key] = data
    if changed:
        write_text_if_changed(sigs_path, compact_json(new))
    return changed


def _person_search_row(chd, pid, rec):
    alternate_names = [v["full"] for v in rec.get("variant_entries", [])]
    name_variants = rec.get("name_variants", [])
    comment = rec.get("comment", "")
    orcid = rec.get("orcid", "")
    row = [
        rec["full"],
        chd.encode_author_id(pid, rec["full"]),
        len(rec.get("papers", [])),
        orcid,
        alternate_names,
        comment,
        name_variants,
    ]
    canonical_name = " ".join(x for x in (rec.get("first"), rec.get("last")) if x)
    if canonical_name and canonical_name != rec["full"]:
        row.append(canonical_name)
    chd.trim_trailing_empty(row)
    searchable = " ".join([rec["full"], canonical_name, *alternate_names, *name_variants, orcid])
    return row, chd.collect_search_bucket_keys(searchable)


def _row_pid(chd, row):
    enc = row[1]
    if isinstance(enc, str):
        return enc
    slug = chd.slugify_display_name(row[0])
    if enc == 0:
        return slug
    if enc == 1:
        return slug + "/unverified"
    return slug


def update_search_for_people(cache_root, chd, old_records, new_records):
    index_dir = cache_root / "static/people/index"
    orcid_dir = cache_root / "static/people/orcid"
    index_dir.mkdir(parents=True, exist_ok=True)
    orcid_dir.mkdir(parents=True, exist_ok=True)
    bucket_cache = {}
    orcid_cache = {}
    for pid in set(old_records) | set(new_records):
        old_rec = old_records.get(pid)
        new_rec = new_records.get(pid)
        old_buckets = set()
        if old_rec is not None:
            old_row, old_buckets = _person_search_row(chd, pid, old_rec)
        new_buckets = set()
        new_row = None
        if new_rec is not None:
            new_row, new_buckets = _person_search_row(chd, pid, new_rec)
        for bucket in old_buckets | new_buckets:
            if bucket not in bucket_cache:
                p = index_dir / f"{bucket}.json"
                bucket_cache[bucket] = json.loads(p.read_text()) if p.exists() else []
            rows = [row for row in bucket_cache[bucket] if _row_pid(chd, row) != pid]
            if bucket in new_buckets and new_row is not None:
                rows.append(new_row)
            rows.sort(key=lambda row: (row[0].casefold(), _row_pid(chd, row)))
            bucket_cache[bucket] = rows
            write_text_if_changed(index_dir / f"{bucket}.json", compact_json(rows))
        old_orcid = old_rec.get("orcid") if old_rec else None
        new_orcid = new_rec.get("orcid") if new_rec else None
        shards = {x[-1] for x in (old_orcid, new_orcid) if x}
        for shard in shards:
            if shard not in orcid_cache:
                p = orcid_dir / f"{shard}.json"
                orcid_cache[shard] = json.loads(p.read_text()) if p.exists() else {}
            mapping = orcid_cache[shard]
            if old_orcid and old_orcid.endswith(shard) and mapping.get(old_orcid) == pid:
                mapping.pop(old_orcid, None)
            if new_orcid and new_orcid.endswith(shard):
                mapping[new_orcid] = pid
            orcid_cache[shard] = mapping
            write_text_if_changed(orcid_dir / f"{shard}.json", compact_json(mapping))
    # stats
    stats_path = cache_root / "data/people_stats.json"
    if stats_path.exists():
        stats = json.loads(stats_path.read_text())
    else:
        stats = {"author_count": 0, "verified_author_count": 0, "unverified_author_count": 0,
                 "orcid_author_count": 0, "first_paper_year_hist": []}
    from acl_anthology.utils.ids import is_verified_person_id
    hist = {int(x["year"]): [int(x["count"]), int(x["verified_count"])] for x in stats.get("first_paper_year_hist", [])}
    for pid in set(old_records) | set(new_records):
        old_rec = old_records.get(pid)
        new_rec = new_records.get(pid)
        if old_rec is None and new_rec is not None:
            stats["author_count"] += 1
            if is_verified_person_id(pid):
                stats["verified_author_count"] += 1
            else:
                stats["unverified_author_count"] += 1
            if new_rec.get("orcid"):
                stats["orcid_author_count"] += 1
        elif old_rec is not None and new_rec is None:
            stats["author_count"] -= 1
            if is_verified_person_id(pid):
                stats["verified_author_count"] -= 1
            else:
                stats["unverified_author_count"] -= 1
            if old_rec.get("orcid"):
                stats["orcid_author_count"] -= 1
        elif old_rec is not None and new_rec is not None:
            if bool(old_rec.get("orcid")) != bool(new_rec.get("orcid")):
                stats["orcid_author_count"] += 1 if new_rec.get("orcid") else -1
        for rec, sign in ((old_rec, -1), (new_rec, 1)):
            if rec is None:
                continue
            fy = rec.get("first_year")
            if fy is None:
                continue
            entry = hist.setdefault(int(fy), [0, 0])
            entry[0] += sign
            if is_verified_person_id(pid):
                entry[1] += sign
    if hist:
        lo, hi = min(hist), max(hist)
        stats["first_paper_year_hist"] = [
            {"year": y, "count": hist.get(y, [0, 0])[0], "verified_count": hist.get(y, [0, 0])[1]}
            for y in range(lo, hi + 1)
        ]
    write_text_if_changed(stats_path, compact_json(stats))


def _name_text(d):
    return d.get("full") or (f"{d.get('first', '')} {d.get('last', '')}".strip())


def rebuild_person_record(conn, pid, old_rec, partial_person=None, extra_names=None, explicit_entry=None):
    rec = dict(old_rec) if old_rec else {}
    if old_rec is None:
        rec = {"slug": pid}
    # dynamic paper/coauthor/venue fields from SQL state
    rows = conn.execute(
        "SELECT p.pid,p.title,p.year,p.booktitle,p.url,p.vid,p.venue,p.ingest_date,p.authors,p.editors "
        "FROM paper_people pp JOIN papers p ON p.pid=pp.paper_id WHERE pp.pid=? "
        "ORDER BY p.year DESC, p.pid DESC",
        (pid,),
    ).fetchall()
    paper_ids = [r[0] for r in rows]
    rec["papers"] = paper_ids
    coauthors = []
    for co_pid, cnt, last, first in conn.execute(
        "SELECT pp2.pid, SUM(pp2.n), COALESCE(pe.last,''), COALESCE(pe.first,'') "
        "FROM paper_people pp1 JOIN paper_people pp2 ON pp2.paper_id=pp1.paper_id "
        "LEFT JOIN people pe ON pe.pid=pp2.pid "
        "WHERE pp1.pid=? AND pp2.pid!=? GROUP BY pp2.pid",
        (pid, pid),
    ):
        last = last or co_pid
        coauthors.append((co_pid, int(cnt), last, f"{last}, {first}" if first else last))
    coauthors.sort(key=lambda item: (-item[1], item[2], item[3], item[0]))
    rec["coauthors"] = [[item[0], item[1]] for item in coauthors]
    vc = collections.Counter()
    for r in rows:
        for venue in json.loads(r[6] or "[]"):
            vc[venue] += 1
    rec["venues"] = [[v, n] for v, n in sorted(vc.items(), key=lambda kv: (-kv[1], kv[0]))]
    ingest_dates = [r[7] for r in rows if r[7]]
    rec["latest_ingest_date"] = max(ingest_dates) if ingest_dates else "2018-01-01"
    years = [int(r[2]) for r in rows if r[2] and str(r[2]).isdigit()]
    if years:
        rec["first_year"] = min(years)
    else:
        rec.pop("first_year", None)
    # name metadata
    if explicit_entry is not None:
        names = explicit_entry.get("names") or []
        if names:
            n0 = names[0]
            rec["first"] = n0.get("first", "")
            rec["last"] = n0.get("last", "")
            rec["full"] = f"{rec['first']} {rec['last']}".strip()
            old_variants = rec.get("variant_entries", [])
            variants = []
            for n in names[1:]:
                full = f"{n.get('first', '')} {n.get('last', '')}".strip()
                if full and full != rec["full"] and not any(v.get("full") == full for v in variants):
                    variants.append({"first": n.get("first", ""), "last": n.get("last", ""), "full": full})
            for v in old_variants:
                vf = v.get("full")
                if vf and vf != rec["full"] and not any(x.get("full") == vf for x in variants):
                    variants.append(v)
            if variants:
                rec["variant_entries"] = variants
            else:
                rec.pop("variant_entries", None)
        if explicit_entry.get("orcid"):
            rec["orcid"] = explicit_entry["orcid"]
        else:
            rec.pop("orcid", None)
        if explicit_entry.get("comment"):
            rec["comment"] = explicit_entry["comment"]
        else:
            rec.pop("comment", None)
        rec.setdefault("similar_verified", [])
        rec.setdefault("similar_unverified", [])
    elif old_rec is None:
        # new person created from parsed XML
        if partial_person is not None:
            names = partial_person.names
            if names:
                cname = partial_person.canonical_name
                rec["first"] = cname.first
                rec["last"] = cname.last
                rec["full"] = cname.as_full()
                if len(names) > 1:
                    rec["variant_entries"] = [
                        {"first": n.first, "last": n.last, "full": n.as_full()}
                        for n in names[1:]
                    ]
            if getattr(partial_person, "orcid", None):
                rec["orcid"] = partial_person.orcid
        if not rec.get("full"):
            if extra_names:
                first_name = extra_names[0]
                rec["first"] = first_name.get("first", "")
                rec["last"] = first_name.get("last", "")
                rec["full"] = first_name.get("full") or f"{rec['first']} {rec['last']}".strip()
                variants = []
                for nm in extra_names[1:]:
                    full = _name_text(nm)
                    if full and full != rec["full"] and not any(v.get("full") == full for v in variants):
                        variants.append({"first": nm.get("first", ""), "last": nm.get("last", ""), "full": full})
                if variants:
                    rec["variant_entries"] = variants
            else:
                rec["first"] = rec["last"] = rec["full"] = pid
        rec.setdefault("similar_verified", [])
        rec.setdefault("similar_unverified", [])
    else:
        # existing record: incorporate genuinely new author names as variants
        if extra_names:
            variants = list(rec.get("variant_entries", []))
            for nm in extra_names:
                full = _name_text(nm)
                if not full or full == rec.get("full"):
                    continue
                if not any(v.get("full") == full for v in variants):
                    variants.append({"first": nm.get("first", ""), "last": nm.get("last", ""), "full": full})
            if variants:
                rec["variant_entries"] = variants
        rec.setdefault("similar_verified", [])
        rec.setdefault("similar_unverified", [])
    rec["slug"] = pid
    return rec


def _extract_explicit_event(ev):
    eid = ev.id
    try:
        main_venue, year = eid.split("-")
    except ValueError:
        main_venue, year = eid, ""
    out = {
        "venue": main_venue,
        "year": year,
        "links": [{lt.capitalize(): ref.url} for lt, ref in ev.links.items()],
    }
    if ev.location:
        out["location"] = ev.location
    if ev.dates:
        out["dates"] = ev.dates
    if ev.title is not None:
        out["title"] = ev.title.as_text()
    return out


def incremental_sync(upstream: Path, cache_root: Path, db_path: Path, timings=None, citation_bundles=True):
    t0 = now()
    tphase = t0
    def mark(name):
        nonlocal tphase
        if timings is not None:
            timings[name] = round(now() - tphase, 3)
        tphase = now()
    conn = open_db(db_path)
    old_fps = {r[0]: [r[1], r[2]] for r in conn.execute("SELECT path,mtime_ns,size FROM sources")}
    new_fps = source_fingerprints(upstream)
    changed_paths = sorted(k for k in set(old_fps) | set(new_fps) if old_fps.get(k) != new_fps.get(k))
    changed_xml = [k[4:-4] for k in changed_paths if k.startswith("xml/") and k.endswith(".xml") and k in new_fps and k in old_fps]
    added_xml = [k[4:-4] for k in changed_paths if k.startswith("xml/") and k.endswith(".xml") and k in new_fps and k not in old_fps]
    removed_xml = [k[4:-4] for k in changed_paths if k.startswith("xml/") and k.endswith(".xml") and k in old_fps and k not in new_fps]
    changed_json = [k[5:] for k in changed_paths if k.startswith("json/")]
    dirty_path = cache_root / "citation-bundles-dirty.json"
    pending_dirty = {"volumes": set(), "collections": set()}
    try:
        dd = json.loads(dirty_path.read_text())
        pending_dirty["volumes"] = set(dd.get("volumes", []))
        pending_dirty["collections"] = set(dd.get("collections", []))
    except Exception:
        pass
    if not changed_paths:
        if pending_dirty["volumes"] or pending_dirty["collections"]:
            if citation_bundles:
                sys.path.insert(0, str(upstream / "bin"))
                import create_extra_bib as _ceb
                generate_globals(cache_root, _ceb, changed_volumes=pending_dirty["volumes"],
                                 changed_collections=pending_dirty["collections"], timings=timings)
                dirty_path.unlink(missing_ok=True)
                conn.close()
                return {"mode": "incremental", "changes": {"papers": [], "added_papers": [],
                        "removed_papers": [], "removed_people": [], "people": [],
                        "volumes": [], "venues": [], "events": [], "sigs": [],
                        "citations": sorted(pending_dirty["volumes"]),
                        "collections": sorted(pending_dirty["collections"]),
                        "homepage": False, "structure_changed": False,
                        "citation_bundles_dirty": False}}
        if timings is not None:
            timings["mode"] = "noop"
        conn.close()
        return {"mode": "noop", "changes": {}}
    # Complex structural changes fall back to full sync.
    if added_xml or removed_xml or any(name in ("venues.json", "sigs.json") for name in changed_json):
        conn.close()
        res = full_sync(upstream, cache_root, db_path, timings)
        res["fallback_from_incremental"] = True
        return res
    from acl_anthology import Anthology, config
    from acl_anthology.collections.volume import Volume
    from acl_anthology.people.index import PersonIndex
    from acl_anthology.utils.ids import build_id
    from omegaconf import OmegaConf
    sys.path.insert(0, str(upstream / "bin"))
    import create_hugo_data as chd
    import create_extra_bib as ceb
    try:
        OmegaConf.resolve(config)
    except Exception:
        pass
    timings = timings if timings is not None else None
    # Save old source copy before updates
    source_people_copy = cache_root / "source-people.json"
    source_venues_copy = cache_root / "source-venues.json"
    source_sigs_copy = cache_root / "source-sigs.json"
    people_source_changed = "people.json" in changed_json
    changed_explicit_pids = []
    if people_source_changed:
        old_people_source = json.loads(source_people_copy.read_text()) if source_people_copy.exists() else {}
        new_people_source = json.loads((upstream / "data/json/people.json").read_text())
        changed_explicit_pids = [pid for pid in set(old_people_source) | set(new_people_source)
                                 if old_people_source.get(pid) != new_people_source.get(pid)]
    else:
        old_people_source = {}
        new_people_source = {}
    # Snapshot old records we may modify
    old_people_records = {}
    new_people_records = {}
    real_changed_people = {}
    removed_people = set()
    # Load cache JSON roots
    papers_dir = cache_root / "data/papers"
    volumes_all = json.loads((cache_root / "data/volumes.json").read_text())
    old_volumes_json = {k: v for k, v in volumes_all.items()}
    changed_paper_ids = set()
    removed_paper_ids = set()
    added_paper_ids = set()
    changed_volume_ids = set()
    changed_volume_bibtex = set()
    partial_people = {}
    partial_events = {}
    new_person_names = collections.defaultdict(list)
    # load venue/sig base data for partial conversion
    venues_data = json.loads((cache_root / "data/venues.json").read_text())
    sigs_data = json.loads((cache_root / "data/sigs.json").read_text())

    affected_event_ids = set()
    for eid, _vid in conn.execute("SELECT DISTINCT event_id,vid FROM explicit_event_volumes"):
        pass
    explicit_event_volumes = collections.defaultdict(set)
    for eid, vid in conn.execute("SELECT event_id,vid FROM explicit_event_volumes"):
        explicit_event_volumes[eid].add(vid)
    collection_event_rows = {r[0]: r[1] for r in conn.execute("SELECT collection,event_id FROM collection_events")}

    # Parse changed collections partially
    anth = Anthology(datadir=str(upstream / "data"), suppress_warnings=False, verbose=False)
    anth.collections.load()
    event_lookup = {}
    explicit_ids_by_vol = {}
    for cid in changed_xml:
        if cid not in anth.collections:
            continue
        col = anth.collections[cid]
        col.load()
        old_coll_event = collection_event_rows.get(cid)
        new_event = getattr(col, "event", None)
        if new_event is not None and getattr(new_event, "is_explicit", False):
            eid = new_event.id
            partial_events[eid] = _extract_explicit_event(new_event)
            # rebuild explicit event volume mapping
            explicit_event_volumes.pop(eid, None)
            colocated = set()
            for vol_tuple in new_event.colocated_ids.keys():
                try:
                    colocated.add(build_id(*vol_tuple))
                except Exception:
                    pass
            for vol in col.data.values():
                colocated.add(vol.full_id)
            explicit_event_volumes[eid] = colocated
            collection_event_rows[cid] = eid
        else:
            if old_coll_event:
                explicit_event_volumes.pop(old_coll_event, None)
                collection_event_rows.pop(cid, None)
    # Prepare small read-only indexes and a lightweight authoritative resolver.
    anth.venues.no_item_ids = True
    anth.sigs.no_item_ids = True
    anth.venues.load()
    anth.sigs.load()
    from acl_anthology.constants import NO_PERSON_ID
    rc_path = cache_root / "resolver-cache.json"
    if not rc_path.exists():
        rc = build_resolver_cache(upstream, cache_root, new_people_source if people_source_changed else None)
    elif people_source_changed:
        from acl_anthology.people.name import Name
        rc = json.loads(rc_path.read_text())
        slug_map = {k: set(v) for k, v in rc.get("slug_to_verified", {}).items()}
        orcids = rc.setdefault("explicit_orcids", {})
        explicit_list = set(rc.setdefault("explicit_ids", []))
        disable = set(rc.setdefault("disable", []))
        for pid in changed_explicit_pids:
            old_e = old_people_source.get(pid, {})
            new_e = new_people_source.get(pid)
            if old_e:
                for nd in old_e.get("names", []):
                    try: slug = Name.from_dict(nd).slugify()
                    except Exception: continue
                    sset = slug_map.get(slug)
                    if sset and pid in sset:
                        sset.discard(pid)
                        if not sset: slug_map.pop(slug, None)
            if new_e is None:
                explicit_list.discard(pid); orcids.pop(pid, None); disable.discard(pid)
                continue
            explicit_list.add(pid)
            if new_e.get("orcid"): orcids[pid] = new_e["orcid"]
            else: orcids.pop(pid, None)
            if new_e.get("disable_name_matching"): disable.add(pid)
            else: disable.discard(pid)
            if "/unverified" not in pid:
                for nd in new_e.get("names", []):
                    try: slug = Name.from_dict(nd).slugify()
                    except Exception: continue
                    slug_map.setdefault(slug, set()).add(pid)
        rc = {"slug_to_verified": {k: sorted(v) for k, v in slug_map.items()},
              "explicit_orcids": orcids, "explicit_ids": sorted(explicit_list), "disable": sorted(disable)}
        write_text_if_changed(rc_path, compact_json(rc))
    else:
        rc = json.loads(rc_path.read_text())
    slug_to_verified = {k: set(v) for k, v in rc["slug_to_verified"].items()}
    explicit_orcids = rc["explicit_orcids"]
    explicit_ids = set(rc["explicit_ids"])
    disable_name_matching = set(rc["disable"])
    class _FastPerson:
        __slots__ = ("id", "orcid")
        def __init__(self, pid, orcid=None):
            self.id = pid
            self.orcid = orcid
        def __hash__(self):
            return hash(self.id)
        def __eq__(self, other):
            return getattr(other, "id", None) == self.id
    _fast_person_cache = {}
    def _fast_resolve(ns):
        pid = getattr(ns, "id", None)
        if pid is not None and pid != NO_PERSON_ID:
            if pid not in _fast_person_cache:
                _fast_person_cache[pid] = _FastPerson(pid, explicit_orcids.get(pid))
            return _fast_person_cache[pid]
        try:
            slug = ns.name.slugify()
        except Exception:
            slug = str(ns.name).lower().replace(" ", "-")
        mids = slug_to_verified.get(slug, ())
        if len(mids) == 1 and next(iter(mids)) not in disable_name_matching:
            rid = next(iter(mids))
        else:
            rid = slug + "/unverified"
        if rid not in _fast_person_cache:
            _fast_person_cache[rid] = _FastPerson(rid, explicit_orcids.get(rid))
        return _fast_person_cache[rid]
    orig_get_by_namespec = PersonIndex.get_by_namespec
    def _patched_get_by_namespec(self, name_spec):
        return _fast_resolve(name_spec)
    PersonIndex.get_by_namespec = _patched_get_by_namespec
    orig_get_events = Volume.get_events
    _CURRENT_EVENT_LOOKUP = event_lookup

    def _patched_get_events(self):
        lst = _CURRENT_EVENT_LOOKUP.get(self.full_id)
        if lst is None:
            return orig_get_events(self)
        ex = explicit_ids_by_vol.get(self.full_id, set())
        return [SimpleNamespace(id=x, is_explicit=(x in ex)) for x in lst]

    Volume.get_events = _patched_get_events
    linked_editors = {}
    structure_changed = False
    try:
        mark("incremental_setup_s")
        for cid in changed_xml:
            col = anth.collections[cid]
            # compute events for all volumes in this collection
            implicit_event_by_vol = {}
            for vol in col.volumes():
                ex = set()
                for eid, vids in explicit_event_volumes.items():
                    if vol.full_id in vids:
                        ex.add(eid)
                implicit = {f"{venue_id}-{vol.year}" for venue_id in vol.venue_ids}
                event_lookup[vol.full_id] = sorted(ex | implicit)
                explicit_ids_by_vol[vol.full_id] = ex
            old_papers_path = papers_dir / f"{cid}.json"
            old_papers = json.loads(old_papers_path.read_text()) if old_papers_path.exists() else {}
            new_papers = {}
            new_volumes = {}
            fm_pids = set()
            for vol in col.volumes():
                vid = vol.full_id
                vdict = chd.volume_to_dict(vol)
                new_volumes[vid] = vdict
                vol_bib = []
                volume_data = {
                    "booktitle": vol.title.as_text(),
                    "parent_volume_id": vol.full_id,
                    "year": vol.year,
                    "venue": list(vol.venue_ids),
                }
                for key in ("address", "publisher", "isbn", "month"):
                    if (value := getattr(vol, key)) is not None:
                        volume_data[key] = value
                all_v = vol.get_events()
                if all_v:
                    volume_data["events"] = sorted(
                        e.id for e in all_v if getattr(e, "is_explicit", False)
                    )
                for paper in vol.papers():
                    pid = paper.full_id
                    if paper.is_frontmatter:
                        fm_pids.add(pid)
                    pdata = {**volume_data, **chd.paper_to_dict(paper)}
                    new_papers[pid] = pdata
                    linked_editors[pid] = []
                    for _ns in getattr(paper, "_editors", ()):
                        _lepid = _fast_resolve(_ns).id
                        linked_editors[pid].append(_lepid)
                        new_person_names[_lepid].append({
                            "first": _ns.name.first or "", "last": _ns.name.last or "",
                            "full": _ns.name.as_full(), "id": _lepid,
                        })
                    for _a in (pdata.get("author") or []):
                        if _a.get("id"):
                            new_person_names[_a["id"]].append({
                                "first": _a.get("first", ""), "last": _a.get("last", ""),
                                "full": _a.get("full") or "", "id": _a["id"],
                            })
                    if "bibtex" in pdata:
                        vol_bib.append(paper.to_bibtex(with_abstract=False))
                new_volumes[vid]["_bib_count"] = len(vol_bib)
                vdict["_vol_bib"] = "\n".join(vol_bib) + "\n"
            old_coll_vids = {r[0] for r in conn.execute("SELECT vid FROM volumes WHERE collection=?", (cid,))}
            if old_coll_vids:
                pass
            old_events_by_vid = {
                r[0]: set(json.loads(r[1] or "[]"))
                for r in conn.execute("SELECT vid,events FROM volumes WHERE collection=?", (cid,))
            }
            if set(old_coll_vids) != set(new_volumes):
                structure_changed = True
            # determine changed papers/volumes
            event_recount_papers = set()
            if set(old_papers) != set(new_papers):
                structure_changed = True
            for pid in set(old_papers) | set(new_papers):
                if old_papers.get(pid) != new_papers.get(pid):
                    changed_paper_ids.add(pid)
                    if pid not in new_papers:
                        removed_paper_ids.add(pid)
                        event_recount_papers.add(pid)
                    elif pid not in old_papers:
                        added_papers_flag = True
                        added_paper_ids.add(pid)
                        event_recount_papers.add(pid)
                    else:
                        a_old = paper_author_ids(old_papers[pid])
                        a_new = paper_author_ids(new_papers[pid])
                        if a_old != a_new:
                            event_recount_papers.add(pid)
            for pid in event_recount_papers:
                d = old_papers.get(pid) or new_papers.get(pid)
                if d and d.get("parent_volume_id"):
                    vid = d["parent_volume_id"]
                    affected_event_ids.update(old_events_by_vid.get(vid, set()))
                    affected_event_ids.update(event_lookup.get(vid, []))
            # save old volume records for comparison
            old_vrecs = {vid: old_volumes_json.get(vid) for vid in old_coll_vids | set(new_volumes)}
            # write papers JSON
            write_text_if_changed(papers_dir / f"{cid}.json", compact_json(new_papers))
            # update DB papers/papers_people
            conn.execute(
                "DELETE FROM paper_people WHERE paper_id IN (SELECT pid FROM papers WHERE collection=?)",
                (cid,),
            )
            conn.execute("DELETE FROM papers WHERE collection=?", (cid,))
            for pid, p in new_papers.items():
                insert_paper_row(conn, cid, pid, p, is_frontmatter=(pid in fm_pids), linked_editors=linked_editors.get(pid))
            # update volumes json and DB
            for old_vid in old_coll_vids - set(new_volumes):
                old_volumes_json.pop(old_vid, None)
                changed_volume_bibtex.add(old_vid)
                for ext in (".bib", ".xml", ".enw"):
                    p = cache_root / "data-export/volumes" / f"{old_vid}{ext}"
                    if p.exists():
                        p.unlink()
            for idx, (vid, vdict) in enumerate(new_volumes.items()):
                vol_bib = vdict.pop("_vol_bib", "")
                vdict.pop("_bib_count", None)
                old_v = old_volumes_json.get(vid)
                old_volumes_json[vid] = vdict
                # volume record change detection
                if old_v != vdict:
                    changed_volume_ids.add(vid)
                # write volume bib using the exact no-abstract BibTeX generated from XML
                bib_text = vol_bib
                if write_text_if_changed(cache_root / "data-export/volumes" / f"{vid}.bib", bib_text):
                    changed_volume_bibtex.add(vid)
                # db volume row
                coll_obj = anth.collections[cid]
                vol_obj = coll_obj[vdict.get("_vol_local_id", "")] if False else None
                conn.execute(
                    "INSERT OR REPLACE INTO volumes(vid,collection,ord,year,ingest_date,venue_ids,sig_ids,events,record) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (vid, cid, idx, vdict.get("year", ""),
                     (col.volumes().__iter__() and "" or ""),
                     compact_json(vdict.get("venues") or []),
                     compact_json([x for x in (sigs_data.get(a, {}).get("slug", a) for a in (vdict.get("sigs") or []))]),
                     compact_json(event_lookup.get(vid, vdict.get("events") or [])), compact_json(vdict)),
                )
                old_volume_bibtex_map = getattr(conn, "_x", None)
            # Update volume ingest dates/ord from parsed objects
            for idx, vol in enumerate(col.volumes()):
                conn.execute(
                    "UPDATE volumes SET ord=?, ingest_date=?, venue_ids=?, sig_ids=? WHERE vid=?",
                    (idx, vol.ingest_date.isoformat(), compact_json(list(vol.venue_ids)),
                     compact_json(list(vol.sig_ids)), vol.full_id),
                )
            for vid in old_coll_vids | set(new_volumes):
                old_ev = old_events_by_vid.get(vid, set())
                new_ev = set(event_lookup.get(vid, []))
                if old_ev != new_ev:
                    affected_event_ids.update(old_ev | new_ev)
            # changed volume record fields affecting derived containers
            for vid in old_coll_vids | set(new_volumes):
                old_v = old_vrecs.get(vid)
                new_v = new_volumes.get(vid)
                if old_v != new_v:
                    affected_event_ids.update(old_events_by_vid.get(vid, set()))
                    affected_event_ids.update(event_lookup.get(vid, []))
            # collect namespec metadata for changed papers and affected people
            affected = set()
            for pid in changed_paper_ids:
                for src, old_or_new in ((old_papers.get(pid), new_papers.get(pid)),):
                    pass
            for pid in changed_paper_ids:
                for d in (old_papers.get(pid), new_papers.get(pid)):
                    if not d:
                        continue
                    for a in (d.get("author") or []):
                        if a.get("id"):
                            affected.add(a["id"])
                for aid in linked_editors.get(pid, []):
                    affected.add(aid)
            for pid in affected:
                if pid in old_people_records:
                    continue
                row = conn.execute("SELECT record FROM people WHERE pid=?", (pid,)).fetchone()
                if row:
                    old_people_records[pid] = json.loads(row[0])
                else:
                    old_people_records[pid] = None
            # Namespec names captured above provide lightweight new-person metadata.
            # Fix explicit event updates in DB maps
        # Update explicit event tables
        conn.execute("DELETE FROM explicit_event_volumes")
        for eid, vids in explicit_event_volumes.items():
            conn.executemany("INSERT OR IGNORE INTO explicit_event_volumes(event_id,vid) VALUES(?,?)",
                             [(eid, vid) for vid in vids])
        conn.execute("DELETE FROM collection_events")
        conn.executemany("INSERT OR REPLACE INTO collection_events(collection,event_id) VALUES(?,?)",
                         list(collection_event_rows.items()))
    finally:
        PersonIndex.get_by_namespec = orig_get_by_namespec
        Volume.get_events = orig_get_events

    mark("incremental_collections_s")
    # people.json authoritative changes
    if people_source_changed:
        for pid in changed_explicit_pids:
            row = conn.execute("SELECT record FROM people WHERE pid=?", (pid,)).fetchone()
            old_people_records.setdefault(pid, json.loads(row[0]) if row else None)
    # Rebuild affected person records
    for pid in list(old_people_records):
        old_rec = old_people_records[pid]
        explicit_entry = new_people_source.get(pid) if people_source_changed else None
        new_rec = rebuild_person_record(
            conn, pid, old_rec,
            partial_person=partial_people.get(pid),
            extra_names=new_person_names.get(pid),
            explicit_entry=explicit_entry,
        )
        old_people_records[pid] = old_rec
        if old_rec is not None and not new_rec.get("papers") and pid not in explicit_ids:
            removed_people.add(pid)
            continue
        new_people_records[pid] = new_rec
    # Remove orphaned unverified people that no longer have any papers/items.
    for pid in removed_people:
        conn.execute("DELETE FROM people WHERE pid=?", (pid,))
        real_changed_people[pid] = (old_people_records.get(pid), None)
        structure_changed = True
    # Apply person updates (only records that actually changed)
    for pid, rec in new_people_records.items():
        if old_people_records.get(pid) == rec:
            continue
        real_changed_people[pid] = (old_people_records.get(pid), rec)
        conn.execute(
            "INSERT OR REPLACE INTO people(pid,first,last,full,orcid,record) VALUES(?,?,?,?,?,?)",
            (pid, rec.get("first", ""), rec.get("last", ""), rec.get("full", pid), rec.get("orcid"), compact_json(rec)),
        )
    mark("incremental_people_s")
    # Recompute derived JSON
    write_text_if_changed(cache_root / "data/volumes.json", compact_json(old_volumes_json))
    write_text_if_changed(cache_root / "data/people.json", compact_json(new_people_records)) if False else None
    venues_data = json.loads((cache_root / "data/venues.json").read_text())
    old_event_keys = set(json.loads((cache_root / "data/events.json").read_text()))
    old_sig_keys = set(json.loads((cache_root / "data/sigs.json").read_text()))
    explicit_colocated = {r[0] for r in conn.execute("SELECT vid FROM explicit_colocated")}
    vol_rows_shared = load_volume_rows(conn)
    changed_venues = recompute_venues(conn, cache_root, chd, explicit_colocated, vols=vol_rows_shared)
    venues_data2 = json.loads((cache_root / "data/venues.json").read_text())
    changed_events = recompute_events(conn, cache_root, chd, venues_data2, partial_events,
                                      affected_event_ids=affected_event_ids, vols=vol_rows_shared)
    changed_sigs = recompute_sigs(conn, cache_root, vols=vol_rows_shared)
    new_event_keys = set(json.loads((cache_root / "data/events.json").read_text()))
    new_sig_keys = set(json.loads((cache_root / "data/sigs.json").read_text()))
    if old_event_keys != new_event_keys or old_sig_keys != new_sig_keys:
        structure_changed = True
    for pid, (old_rec, new_rec) in real_changed_people.items():
        if old_rec is None or new_rec is None:
            structure_changed = True
    # keep SQLite mirrors of derived JSON in sync for future incremental runs
    if changed_venues:
        vd = json.loads((cache_root / "data/venues.json").read_text())
        conn.executemany("INSERT OR REPLACE INTO venues(vid,record) VALUES(?,?)",
                         [(k, compact_json(vd[k])) for k in changed_venues if k in vd])
    if changed_events:
        ed = json.loads((cache_root / "data/events.json").read_text())
        conn.executemany("INSERT OR REPLACE INTO events(eid,record) VALUES(?,?)",
                         [(k, compact_json(ed[k])) for k in changed_events if k in ed])
    if changed_sigs:
        sd = json.loads((cache_root / "data/sigs.json").read_text())
        conn.executemany("INSERT OR REPLACE INTO sigs(sid,record) VALUES(?,?)",
                         [(k, compact_json(sd[k])) for k in changed_sigs if k in sd])
    mark("incremental_derived_s")
    update_search_for_people(cache_root, chd,
                             {k: v[0] for k, v in real_changed_people.items()},
                             {k: v[1] for k, v in real_changed_people.items()})
    mark("incremental_search_s")
    # citation conversion for changed volume bib files + globals
    if changed_volume_bibtex:
        batch_convert_volumes(cache_root, changed_volume_bibtex)
    mark("incremental_citation_convert_s")
    pending_dirty["volumes"].update(changed_volume_bibtex)
    pending_dirty["collections"].update(changed_xml)
    bundles_dirty = False
    if pending_dirty["volumes"] or pending_dirty["collections"]:
        if citation_bundles:
            generate_globals(cache_root, ceb, changed_volumes=pending_dirty["volumes"],
                             changed_collections=pending_dirty["collections"], timings=timings)
            dirty_path.unlink(missing_ok=True)
        else:
            bundles_dirty = True
            write_text_if_changed(dirty_path, compact_json({
                "volumes": sorted(pending_dirty["volumes"]),
                "collections": sorted(pending_dirty["collections"]),
            }))
    mark("incremental_globals_s")
    # update sources and source snapshots
    if people_source_changed:
        write_text_if_changed(source_people_copy, compact_json(new_people_source))
        write_if_changed(cache_root / "source-people.json", (upstream / "data/json/people.json").read_bytes())
    conn.executemany(
        "INSERT OR REPLACE INTO sources(path,mtime_ns,size) VALUES(?,?,?)",
        [(k, v[0], v[1]) for k, v in new_fps.items()],
    )
    if changed_paper_ids:
        qmarks = ",".join("?" * len(changed_paper_ids))
        changed_volume_ids.update(
            r[0] for r in conn.execute(f"SELECT DISTINCT vid FROM papers WHERE pid IN ({qmarks})", list(changed_paper_ids))
        )
    conn.commit()
    conn.close()
    changes = {
        "papers": sorted(changed_paper_ids),
        "added_papers": sorted(added_paper_ids),
        "removed_papers": sorted(removed_paper_ids),
        "people": sorted(real_changed_people),
        "removed_people": sorted(removed_people),
        "volumes": sorted(changed_volume_ids),
        "venues": changed_venues,
        "events": changed_events,
        "sigs": changed_sigs,
        "citations": sorted(changed_volume_bibtex),
        "collections": changed_xml,
        "homepage": True,
        "structure_changed": structure_changed,
        "citation_bundles_dirty": bundles_dirty,
    }
    write_text_if_changed(cache_root / "last-changes.json", compact_json(changes))
    if timings is not None:
        timings["mode"] = "incremental"
    return {"mode": "incremental", "changes": changes}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default=os.environ.get("UPSTREAM_DIR", "/root/src/acl-anthology"))
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--timings", action="store_true")
    ap.add_argument("--data-cache", default=str(CACHE))
    ap.add_argument("--state-db", default=str(STATE_DB))
    a = ap.parse_args()
    timings = {} if a.timings else None
    t0 = now()
    upstream = Path(a.upstream)
    cache_root = Path(a.data_cache)
    db_path = Path(a.state_db)
    if a.full or not db_path.exists() or not (cache_root / "data/volumes.json").exists():
        res = full_sync(upstream, cache_root, db_path, timings)
    else:
        res = incremental_sync(upstream, cache_root, db_path, timings)
    log_timing(timings, "total_s", t0)
    if timings is not None:
        print("SYNC_TIMINGS " + json.dumps(timings, sort_keys=True))
    print("SYNC_RESULT " + json.dumps({k: v for k, v in res.items() if k != "changes"}))


if __name__ == "__main__":
    main()
