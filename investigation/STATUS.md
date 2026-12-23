# Migration status — ACL Anthology (round two)

## Phases

| Phase | Status | Notes |
| --- | --- | --- |
| 1 Baseline frozen | done | Upstream `52af33d12cd14ff3fb543df3fd6ff2b00953ffce`; 300,278 HTML routes; historical 8 GiB Hugo baseline retained. |
| 2 Parity contract + fixtures | done | `PARITY-CONTRACT.md`, route inventory, sampled page/metadata checks. |
| 3 Initial Nift structure + compatibility proof | done | Nift v4.20.0; unchanged core. |
| 4 Shared shells/templates | done | Faithful Bootstrap-compatible CSS compiled from upstream SCSS; agent compact site CSS. |
| 5 Authored content | n/a | Rendered catalogue generated from authoritative upstream data. |
| 6 Source compatibility | done | Authoritative `data/xml` + `data/json` read directly via `acl_anthology`; no Hugo output dependency. |
| 7 Route/content/render/browser/behaviour parity | done | Full route coverage + sampled metadata/content/browser checks; known simplifications documented. |
| 8 Incremental correctness | done | Authoritative XML/people edits, add/remove paper, template edit, restore; deterministic state. |
| 9 Performance campaign | done | Parallel full sync/render, cached citation members, incremental search buckets, compact tracked metadata. |
| 10 Final parity revalidation | done | Route count/static/alias/spot checks after optimisation. |
| 11 Final benchmark campaign | done | Same-host 16 GiB `g6-standard-6` full + incremental measurements (see `CAMPAIGN.md`). |
| 12 Clean-checkout verification | done | Fresh clones + clean build. |
| 13 Handover / final report | done | README/PRODUCTION/CAMPAIGN/lab report updated. |

## Architecture

- `tools/acl_sync.py`: authoritative incremental data/citation/search sync. Full sync uses the pinned upstream conversion helpers once; incremental sync reparses only changed XML collections, updates SQLite state, rebuilds affected people/venue/event/SIG records, refreshes affected search buckets and citation members.
- `tools/prepare.py`: re-executes under the upstream `.venv`, renders Nift content pages (parallel for full builds), preserves unchanged bytes, compacts tracked metadata (`title: ""`), emits generated static/search/citation compatibility assets and informational pages without Hugo output.
- State: gitignored `.nift/acl-cache/` and `.nift/acl-state.sqlite`.
- No Nift core modifications.

## Known scope limits

- Simplified static catalogue widgets relative to full upstream Hugo interactive features; upstream dynamic services/PDFs remain external.
- Full-dataset authoritative sync still loads the upstream Python library once (full preparation peak RSS is above the aspirational 1 GiB target); incremental preparation is far smaller.
- Nift no-op scans 296,452 tracked entries and remains ~2 s on the 6-vCPU shared host; target <1 s not met without core changes.
- Upstream Hugo on 16 GiB without swap was OOM-killed; constrained swap baseline used for comparison.
