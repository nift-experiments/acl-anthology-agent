# Hugo baseline on the 16 GiB shared Linode — round two

Host: Linode 114603347, `g6-standard-6`, 6 shared vCPU (AMD EPYC 7713), 16 GiB RAM,
320 GB SSD, Sydney (`ap-southeast`), Ubuntu 24.04.5. Nift v4.20.0 measurements were
run sequentially on the same instance before this baseline; campaign-owned evidence
and teardown are in nift-experiments/lab-evidence.

## Unconstrained attempt (no added swap)

- Only the default ~496 MiB swap partition existed.
- `make site` reached the Hugo generation phase, then the kernel OOM-killed `hugo`
  after ~415 s of Hugo runtime (monitor last sample t=415.2 s).
- OOM log: `anon-rss:15836496kB` (~15.1 GiB resident + page tables; `total-vm:18602924kB`).
- Conclusion: 16 GiB RAM alone does not make the documented upstream Hugo build
  unconstrained; memory pressure remains significant.

## Completed swap-backed baseline

- Added a 24 GiB `/swapfile` (the swap-backed approach documented by upstream;
  historical round-one host had 8 GiB RAM + 24 GiB swap).
- Because scenario verification had refreshed source file mtimes, `make build/.static
  build/.data build/.bib` rebuilt the upstream prerequisites first: **309 s**
  (data preparation ~195 s + citation exports ~106 s from same-host stage timing;
  progress logs: papers 1:59, people 0:46, +abstracts 0:13, MODS/EndNote 1:17).
- Hugo (`make hugo`): **2,746.81 s wall (45m46.81s)**; Hugo log reported total
  2,737,188 ms; peak RSS **13,351,516 KiB (12.73 GiB)**.
- Sitemap (`make sitemap`): **9.54 s**, peak RSS 1,073.6 MiB.
- Complete pipeline from clean prerequisite rebuild through sitemap:
  **3,069 s (51m09s)**.
- Output: **12,534,772,208 B / 311,111 files** (identical to round-one baseline).
- Monitor samples (5 s interval, 551 samples across Hugo+sitemap):
  - peak swap used: **13,181,460 KiB (~12.57 GiB)**
  - peak sampled Hugo RSS total: 12.68 GiB; peak HWM / GNU time max RSS: **12.73 GiB**
  - minimum MemAvailable: **1,503,856 KiB (~1.43 GiB)**
  - CPU busy fraction over 6 CPUs: **45.1%** (~2.7 cores average)
  - steal ticks: 49,878 (~499 CPU-seconds, ~3.1% of CPU time).
- Conclusion: swapping and memory pressure remained material, but the build completed
  successfully. Historical 8 GiB + 24 GiB swap baseline: 94m46s complete, 7.31 GiB
  reported peak RSS (swap-backed peak RSS understates true virtual demand).
