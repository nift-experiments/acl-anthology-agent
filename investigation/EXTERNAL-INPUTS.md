# External inputs / cache boundaries

| Input | Source | Pinning / boundary | Notes |
| --- | --- | --- | --- |
| Metadata XML | `$UPSTREAM/data/xml/*.xml` | Git commit `52af33d…` | Authoritative; no network fetch. |
| People / venues / SIGs JSON | `$UPSTREAM/data/json/*.json` | Git commit `52af33d…` | Authoritative; no network fetch. |
| Static assets | `$UPSTREAM/hugo/static/**` | Git commit `52af33d…` | Copied directly; not from Hugo output. |
| Informational markdown | `$UPSTREAM/hugo/content/**` | Git commit `52af33d…` | Rendered to static public pages by the pipeline. |
| Stylesheet | `$UPSTREAM/hugo/assets/css/main.scss` | Git commit `52af33d…` | Compiled with Dart Sass (faithful); agent uses project CSS. |
| Python toolchain | upstream `.venv` via `uv sync`; `bibutils` (`bib2xml`, `xml2end`) | host packages | Required for authoritative extraction and per-volume MODS/EndNote conversion. |
| Nift | v4.20.0 release binary | Linux x86_64 release artifact | Core unchanged. |
| Runtime-derived | date in consolidated citation headers | day of build | Semantic output unaffected except header date; citation cache members are deterministic gzip members. |
