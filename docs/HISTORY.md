# Session History

- 2026-09-06 — Created engine-beeble: gold-parity interface (engine-replicate
  datatypes verbatim), async job client (POST /v1/switchx/generations → poll
  → download render), `x-api-key` auth, SwitchX media routing (source_uri +
  reference_image_uri/alpha_uri named slots, optional prompt), 2-model TOML
  catalog generated from the docs snapshot + OpenAPI spec, VID/IMG standby
  shelves, 62 tests green. Live smoke test + ★ human review pending — no API
  key yet.
- 2026-09-06 — Standby YAMLs made exhaustive (all alpha_mode/max_resolution
  values + advanced options as comments). IMG model briefly removed for a
  video-only pass, then restored — both IMG (FC) and VID (MC) ships.
