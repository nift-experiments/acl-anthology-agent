# Migration status — ACL Anthology (round three)

## Phases

| Phase | Status | Notes |
| --- | --- | --- |
| 1 Baseline frozen | done | Upstream `52af33d12cd14ff3fb543df3fd6ff2b00953ffce`; 300,278 routes; round-two Hugo baseline retained. |
| 2 Parity contract + fixtures | done | `PARITY-CONTRACT.md`, route inventory, sampled page/metadata checks. |
| 3 Initial Nift structure + compatibility proof | done | Nift v4.20.0 unchanged. |
| 4 Shared shells/templates | done | Faithful Bootstrap-compatible CSS compiled from upstream SCSS; agent compact CSS; both use injected per-page JSON contexts. |
| 5 Authored content | n/a | Rendered catalogue generated from authoritative upstream data. |
| 6 Source compatibility | done | Authoritative `data/xml` + `data/json` via `acl_anthology`; no Hugo output dependency. |
| 7 Route/content/render/browser/behaviour parity | done | Final route verification: 0 missing of 300,278 expected routes, 0 missing authors, 3,773 aliases, citation bundles present, sampled checks pass. |
| 8 Incremental correctness | done | XML title/abstract/author/add/remove/volume edits, 10/100 paper edits, shared templates/stylesheet, deferred bundle workflow, restore — all verified. |
| 9 Performance campaign | done | Parallel full sync/render; optional-content flat pages; cached citation members/bundles; incremental resolver/maps/static linking; shards/sendfile; deferred bundles. |
| 10 Final parity revalidation | done | Final route/alias/author/citation/sample checks after optimisation. |
| 11 Final benchmark campaign | done | Same-host final full, clean incremental matrix, deferred workflow, modes, scaling and recovery measurements (see `CAMPAIGN.md`). |
| 12 Clean-checkout verification | done | Fresh clones and fresh full sync/build (same tools as final benchmark). |
| 13 Handover / final report | in progress | README/PRODUCTION/CAMPAIGN/lab report updated; evidence/prospect register and commits pending. |

## Architecture

- `tools/acl_sync.py`: authoritative incremental data/citation/search sync. Full sync uses parallel export and batched citation conversion; incremental sync reparses only changed XML collections, updates SQLite state incrementally, reuses cached resolver/people data, refreshes affected citation members and invalidates/assembles bundles only when needed.
- `tools/prepare.py`: renders compact per-page contexts under `generated/data/<name>.json` and parallel Nift content for full builds; preserves unchanged bytes; emits flat tracked content; builds incremental render maps and static links; produces static/search/citation compatibility assets and informational pages without Hugo output.
- Nift: v4.20.0 unchanged, `optional-content: true`, line-oriented compact `.nift/tracked.json`, per-page inject.
- State: gitignored `.nift/acl-cache/`, `.nift/acl-state.sqlite`, `generated/`.

## Known scope limits

- Full authoritative preparation still loads the pinned upstream library: final peak RSS 1.26 GiB vs aspirational <1 GiB; incremental no-op ~0.09–0.10 s wall / ~23 MiB RSS and single-edit preparation ~2–5 s.
- Nift no-op scans 296,452 tracked entries: final median 0.97/0.98 s (variance observed ~0.9–1.4 s on shared vCPUs); complete no-op ~1.06/1.08 s, borderline against <1 s.
- Consolidated citation bundles remain multi-hundred-MB artifacts; complete single-paper edits measured 4.3–5.8 s (core edit scenarios) and add/remove 7.8–8.9 s, while deferred-bundle edits are ~3.8–4.0 s. Targets are improved but not uniformly <3 s.
- Nift mode/scaling benchmarks show `modified` is the right production mode; `hybrid` and `hash` are much slower at this corpus size.
- Simplified static catalogue widgets relative to full Hugo interactive features; upstream dynamic services/PDFs remain external.
- Shared-vCPU single/multi-sample timings show variance; no maintainer contact or production deployment change.
