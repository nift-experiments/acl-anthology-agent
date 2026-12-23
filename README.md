# ACL Anthology — agent-oriented Nift migration experiment

Experimental Nift v4.20.0 migration of the ACL Anthology website from Hugo.
Independent experiment; not affiliated with or endorsed by ACL or the ACL
Anthology maintainers. Upstream pinned commit:
`52af33d12cd14ff3fb543df3fd6ff2b00953ffce`.

## Build

The pinned upstream checkout's authoritative `data/xml` and `data/json` tree
is the only metadata input. The pipeline reads it directly through the
upstream `acl_anthology` library; no previously generated Hugo output is
required. It runs an incremental authoritative sync (papers, volumes, people,
venues, events, SIGs, citation exports and search indexes) and then renders the
Nift content and compatibility static assets.

```sh
export UPSTREAM_DIR=/path/to/acl-anthology   # pinned checkout, Python deps installed with `uv sync`
python3 tools/prepare.py --upstream "$UPSTREAM_DIR" --full --timings
nift build --all
# serve public/ with nginx; directory URLs map to index.html
```

`tools/prepare.py` re-executes itself with `$UPSTREAM_DIR/.venv/bin/python` when
the upstream library is not importable. On later runs omit `--full`:
preparation detects changed authoritative files, reparses only affected XML
collections or people records, updates only changed consolidated citation
members and search buckets, and renders only affected pages. State lives in the
gitignored `.nift/acl-cache/` and `.nift/acl-state.sqlite`.

Compiled faithful CSS is retained in the sibling faithful experiment; this agent variant uses its compact site stylesheet with Dart Sass from the pinned upstream SCSS; citation
volume files and consolidated BibTeX bundles, author/ORCID/venue search indexes,
static assets and informational/section pages are all produced by the pipeline
from authoritative inputs or pinned upstream static sources. The upstream Hugo
generator is not required.

See `investigation/STATUS.md` and `CAMPAIGN.md` for evidence, scope and
limitations.
