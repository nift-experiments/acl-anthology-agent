# Baseline

- Upstream repository: `acl-org/acl-anthology`
- Upstream pinned commit: `52af33d12cd14ff3fb543df3fd6ff2b00953ffce`
- Production pipeline: authoritative `data/xml` + `data/json` → `acl_anthology` parsing → `bin/create_hugo_data.py` data JSON + volume BibTeX → `bin/create_extra_bib.py` citation exports/MODS/EndNote → Hugo → sitemap split.
- Source model: rendered/authoritative-data hybrid; upstream metadata remains authoritative.
- Frozen reference: pinned upstream checkout data + generated upstream output evidence from round one (commit `058a4a96…` lab-evidence).
- Route inventory: 300,278 HTML routes (139,893 papers; 150,065 people; 3,773 aliases; 3,573 volumes; 551 venues; 2,334 events; 35 SIGs; plus static/info/section/top-level routes).
- Upstream nondeterminism: semantic deterministic; SIG volume list order derives from Python set iteration, while our output sorts deterministically. Consolidated citation headers include a generation date.
- Historical baseline (8 GiB dedicated + 24 GiB swap): complete `make site` 94m46s, peak RSS 7.31 GiB, output 12.53 GB / 311,111 files.
- Round-three host: Linode `g6-standard-6` (114625411), 6 shared vCPU, 16 GiB RAM, 320 GB SSD, Sydney; same pinned upstream and Hugo baseline retained (Hugo baseline was not repeated). Round-three pre-change baseline: faithful prep 390.1 s / 1.88 GiB, Nift fresh 93.31 s, warm 39.77 s, no-op 2.08–2.19 s, prep no-op 0.72 s; agent prep 320.53 s / 1.98 GiB, Nift fresh 72.67 s, warm 42.60 s, no-op 1.81–2.16 s.
- Round-two host: Linode `g6-standard-6`, 6 shared vCPU, 16 GiB RAM, 320 GB SSD, Sydney. Unconstrained 16 GiB Hugo build was OOM-killed during the Hugo generation phase (≈15.8 GiB anon RSS); a swap-backed baseline is recorded separately in `CAMPAIGN.md`.
