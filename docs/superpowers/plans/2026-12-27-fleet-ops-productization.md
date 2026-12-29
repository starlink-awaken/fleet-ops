# Fleet Ops Productization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make HawkUI the evidence-led Fleet Ops workbench that unifies operational journeys and links to specialist tools without creating a second source of truth.

**Architecture:** Keep HawkUI as the Fleet Ops product surface, backed by existing `inventory/hosts.toml`, state snapshots, service health, Prometheus/Grafana, alert and backup APIs. First add a read-only, versioned entry catalog and explicit health/freshness semantics; then improve navigation and deep links while leaving Genesis Gap/World Observatory in the separate project-governance domain. No control-plane or production changes are in scope.

**Tech Stack:** Python 3.12+ / aiohttp, existing HawkUI Vue 3 global build + ECharts, Node.js built-in `node:test`, unittest/pytest through `make test`.

## Global Constraints

- Follow fleet-ops `AGENTS.md`; `docs/OPS-HANDBOOK.md` is L4 operational authority and `inventory/hosts.toml` is host inventory SSOT.
- `make test` is the repository test entry point; run it without concurrent heavy work.
- Preserve distinct `UNKNOWN`, `STALE`, expected offline, transient and confirmed fault states; stale data never counts as live health.
- All new product/catalog and API features remain read-only; do not add a generic remote execution surface.
- Do not modify inventory/config authority, ACL, DNS, reverse proxies, Launchd services, Fleet Hub deployment, secrets or runtime production data.
- Keep Grafana/Prometheus/Alertmanager/Loki/SwiftBar as specialist tools; link rather than duplicate their implementations.
- Keep Genesis Gap / World Observatory in a separately labeled project-governance domain, not Fleet Ops health or alert counts.
- No commit or push. Implementation stays in `/Users/xiamingxing/orca/workspaces/fleet-ops/productization-20261227`.

---

## File Structure

- Create `config/product-entrypoints.json`: versioned stable catalog of UI/tool entry identities, domains, roles, access classes, owner knowledge state, health check descriptions and deep-link templates. It must not contain secrets, live state or the private app identifier from the Genesis Gap URL.
- Create `hawkui/product_entries.py`: schema validation and read-only projection for the catalog, returning entry metadata and runtime observation state separately.
- Modify `hawkui/server.py`: add bounded GET-only catalog route; preserve current loopback/Host checks and return explicit UNKNOWN when a configured probe cannot be established.
- Modify `hawkui/web/index.html`: add grouped product/tool entry section in HawkUI center/overview without changing the dangerous command area.
- Modify `hawkui/web/app.js`: load/catalog entry projection, map documented probe results into neutral product states, and construct supported specialist-app deep links from stable IDs only.
- Modify `hawkui/web/style.css`: style grouped entry cards and their known/degraded/unknown states using existing tokens.
- Create `tests/test_product_entries.py`: schema, alias/ownership, secrets, external-origin and unknown-state contract tests.
- Modify `hawkui/tests/test_service_health_api.py`: add catalog endpoint method/host/response envelope and unknown-probe cases using the existing isolated aiohttp test harness.
- Create `tests/test_hawkui_product_entries.mjs`: frontend catalogue grouping, deep-link safety and UNKNOWN/stale rendering tests using the repository's existing vm/Vue harness convention.
- Modify `tests/test_hawkui_ui_contract.py`: structural navigation/accessible-label and read-only product surface invariants only.
- Modify `README.md` and `docs/INDEX.md`: document the single product workbench, specialist links and the separate Genesis governance observer boundary.
- Do not modify `inventory/hosts.toml`, generated inventory projections, `config/tailscale-service-registry.toml`, ACL evidence, Genesis Observability or remote deployment manifests in this plan.

## Implementation Waves

### Wave 0 — Check overlapping work and pin the public seam

- [ ] Run `git -C /Users/xiamingxing/Project/fleet-ops status --short` and `git -C /Users/xiamingxing/Project/fleet-ops worktree list --porcelain`; retain current report that `hawkui-center-unknown-states-20261227` already owns `hawkui/server.py`, `hawkui/web/app.js`, `hawkui/web/index.html`, `hawkui/web/style.css` and `hawkui/tests/test_ops_center_api.py`.
- [ ] Keep this plan's P1 edits out of those files until that worktree is reviewed and its branch integrated. If it remains in progress, implement only isolated config/schema/backend projection/test/doc files listed above, then stop before shared UI files.
- [ ] Treat Fleet Hub identity and owner as unknown. Only preserve a catalog row for the observed URL; never probe with credentials, alter Tailnet, change name resolution or infer a service owner from DNS.
- [ ] Use these public seams: `GET /api/product/entries` returns `{schema_version:1, state:'KNOWN'|'ERROR', reason:null|'catalog_invalid', entries:[{id,domain,label,role,href,access,owner_state,probe:{state,observed_at,reason}}]}`; each probe state is `KNOWN`, `UNKNOWN`, `STALE`, `UNAVAILABLE`, or `NOT_CONFIGURED`. Invalid catalog returns HTTP 200 with `{schema_version:1,state:'ERROR',reason:'catalog_invalid',entries:[]}`. An HTTP 401 from a named specialist probe is only `KNOWN` plus `reason:'auth_required'` (service responded; application health is not established). The endpoint accepts no query parameter or caller-supplied path/URL.
- [ ] Define catalog contract as stable identity + role only; use the existing HawkUI center/overview sections for visual grouping. If Task 1 discovers that entry projection is too coupled to `hawkui/server.py`, stop and report rather than creating a second full navigation model.
- [ ] Use `observation.STALE_AFTER_S` for per-host/current-snapshot health. Preserve independent upstream windows from fields like `fresh_until` and per-domain `stale_after_s`; do not assume the fleet status snapshot timestamp is fresh for every metric or service check.

### Wave 1 — Add a trustworthy read-only product-entry catalog

#### Task 1: Define catalog schema and pure projection

**Files:** Create `config/product-entrypoints.json`, `hawkui/product_entries.py`, `tests/test_product_entries.py`.

**Interfaces:** `load_catalog(path: Path) -> list[dict]` validates exact schema and returns canonical entries; `project_entries(catalog: list[dict], probes: dict[str, dict], now: float) -> list[dict]` merges only named probe observations into the catalog, never changes identity/owner/domain, and marks absent, malformed or expired probes as non-healthy states.

- [ ] Write tests for the six known entry roles: HawkUI, Grafana local, Prometheus, Alertmanager, Loki, SwiftBar, plus Genesis Gap/World Observatory as a separate domain and Fleet Hub with `owner_state="UNKNOWN"` and `probe.state="UNKNOWN"`.
- [ ] Test required/forbidden fields, duplicate IDs, invalid domain/state/access class, malformed origin, secret-shaped data, and forbidden client path/command fields. Verify a missing probe remains `UNKNOWN`, not `KNOWN` or `UP`.
- [ ] Run `uv run --with pytest --python 3.12 pytest tests/test_product_entries.py -q` and confirm the new tests fail before implementation.
- [ ] Implement exact schema validation with no network I/O; use a small fixed entry list and fixed health-check identifiers, never arbitrary URLs supplied by the caller.
- [ ] Add freshness projection tests: an expired observation becomes `STALE`; failed/absent probe becomes `UNKNOWN`/`UNAVAILABLE`; a valid observation stays `KNOWN` only within its declared freshness window.
- [ ] Run the same focused pytest command and require all tests to pass.

#### Task 2: Expose the read-only catalog endpoint

**Files:** Modify `hawkui/server.py`, `hawkui/tests/test_ops_center_api.py`, and test isolation in `hawkui/tests/test_service_health_api.py`.

**Interfaces:** `GET /api/product/entries` uses the catalog loader and fixed probe readers. Valid response is `{schema_version:1,state:'KNOWN',reason:null,entries:[...]}`. Invalid catalog returns HTTP 200 and `{schema_version:1,state:'ERROR',reason:'catalog_invalid',entries:[]}`. Every valid entry's `probe` envelope uses the catalog projection. Response is bounded, versioned and `Cache-Control: no-store`. No other HTTP method is registered for this route.

- [ ] Write tests for local trusted Host success, untrusted Host rejection, unsupported POST/PUT rejection, malformed catalog fail-closed envelope and no probe reads when `enable_live_http=False`.
- [ ] Run `uv run --with pytest --python 3.12 pytest hawkui/tests/test_product_entries_api.py -q` and verify red.
- [ ] Implement the endpoint as a pure projection; read only approved local checks or existing local service health snapshots. Do not use the catalog data to probe the Fleet Hub network name.
- [ ] An HTTP 401 from a named specialist endpoint may project as `KNOWN` with reason `auth_required` only to indicate that an authenticated HTTP service responded; render that as “需认证／应用健康未验证”, never “正常”. Unknown/timeout stays `UNKNOWN`/`UNAVAILABLE`.
- [ ] Run both `uv run --with pytest --python 3.12 pytest hawkui/tests/test_product_entries_api.py hawkui/tests/test_service_health_api.py -q` and `python3 tools/norm_check.py`.

### Wave 2 — Integrate navigation without blurring domains

#### Task 3: Present specialist tools and governance observer links

**Files:** Modify `hawkui/web/index.html`, `hawkui/web/app.js`, `hawkui/web/style.css`, `tests/test_hawkui_product_entries.mjs`, `tests/test_hawkui_ui_contract.py`.

**Interfaces:** Frontend consumes the `GET /api/product/entries` envelope; it never invents health states and never accepts raw user URLs as link targets. Known service links are same-origin or fixed HTTPS/HTTP origins explicitly declared by catalog policy; external links use `target="_blank" rel="noopener noreferrer"`.

- [ ] Write frontend tests for category grouping, keyboard focus labels, unknown owner/probe display, stale-vs-known, no URL rendering from probe response, and the governance-domain label.
- [ ] Run `node --test tests/test_hawkui_product_entries.mjs` and confirm the tests fail before adding UI.
- [ ] Add groups for **Fleet Ops**, **Monitoring & logs**, and **Project governance**. Place HawkUI-internal navigation separately from Grafana/Prometheus/Alertmanager/Loki specialist deep links and from Genesis Gap/World Observatory project-state links.
- [ ] Keep the existing dangerous remote-command component and write APIs untouched; use read-only copy and navigation only.
- [ ] For Fleet Hub render “待核验” with its current link and observation time; do not render a healthy badge, embed with iframe, or offer a repair action when the probe is unavailable.
- [ ] Add a clear total-data freshness banner: when the existing sample age exceeds `observation.STALE_AFTER_S`, label host counts as “最后已知” and live status “UNKNOWN/数据过期”. Keep historical host states visible with their sample time but exclude them from any “实时健康” or live-up ratio.
- [ ] Run `node --test tests/test_hawkui_product_entries.mjs tests/test_hawkui_service_health.mjs tests/test_hawkui_discovery_freshness.mjs` and `python3 -m unittest tests.test_hawkui_ui_contract -v`.

#### Task 4: Add cross-tool object deep links

**Files:** Modify `hawkui/web/app.js`, `hawkui/web/index.html`, `tests/test_hawkui_product_entries.mjs`.

**Interfaces:** `specialistLinks(host: {id:string, observed_at:number|null}) -> Array<{label:string,href:string,state:string}>` accepts only a validated host ID and constructs URLSearchParams for supported query fields. Unsupported dashboards receive no invented query parameter.

- [ ] Test host ID escaping, absent IDs, malformed IDs, fixed allowed origins, and stable dashboard path construction.
- [ ] Add Grafana node/detail link only after confirming its dashboard accepts the documented variable; otherwise use the existing static dashboard link and omit context.
- [ ] Add Prometheus/Alertmanager links to their existing local/native pages; never place bearer credentials or private query values in a link.
- [ ] Add Runbook/search links for host type/status based on fixed repository paths; prevent path traversal and unknown file paths.
- [ ] Run frontend tests and `git diff --check`.

#### Task 5: Document the product boundaries

**Files:** Modify `README.md`, `docs/INDEX.md`.

- [ ] Put HawkUI first as the Fleet Ops workbench, with clear links to Grafana/Prometheus/Alertmanager/Loki as specialist tools.
- [ ] Document Genesis Gap/World Observatory as separate project-governance observers; do not list them under fleet live-status providers.
- [ ] Document that `fleet-hub.starling-lungfish.ts.net` could not be identified/reached in the observation window and remains `UNKNOWN`; do not claim owner, health or equivalence.
- [ ] Verify all added Markdown relative links exist using `python3 tools/norm_check.py` and `git diff --check`.

### Wave 3 — End-to-end verification and rollout boundary

#### Task 6: Verify one complete product journey and regression suite

**Files:** Tests and implementation files from Tasks 1–5 only.

- [ ] Start local HawkUI only in an isolated test instance with temporary state/config and a loopback ephemeral port; do not attach to or restart the user's existing production process.
- [ ] Verified offline browser-independent Vue mounting/WS journey: load the mounted UI harness → receive a snapshot over the real handler → age past the collection TTL without a new sample → live counts become unknown; full browser host-detail-to-Grafana visual navigation remains outside this no-browser automated gate.
- [ ] Inject catalog missing/malformed/timeout/401/STALE cases and confirm no case is rendered as live healthy without evidence.
- [x] Verify non-GET, hostile Host/query-before-probe, external redirect, path traversal and token-shaped response negatives.
- [ ] Run `make norm`, `make check`, `node --test tests/test_hawkui_discovery_freshness.mjs tests/test_hawkui_service_health.mjs tests/hawkui_naming.test.cjs`, then full `make test` alone with no concurrent heavy jobs.
- [ ] Run `git diff --check`, inspect full diff and status, ensure no secrets, generated inventory drift, inventory/config edits or changes to the unrelated concurrent worktree are present.
- [ ] Run the independent review task over this worktree diff and address all Important/Critical findings. Keep `.superpowers/sdd/progress.md`, task briefs and reports outside the submitted change or in ignored scratch.
- [ ] Report tests separately from production deployment; do not restart Launchd, publish Tailnet services, alter ACL/DNS, or change Fleet Hub.

## External / Owner-Gated Work

- Fleet Hub service identity, service owner and remote access issue: `UNKNOWN`; a named owner/creator must provide or establish the service-side investigation path.
- Any ACL, DNS, reverse-proxy, authentication, deployment, production restart or write-operation change: excluded and requires a separate explicit, scoped authorization.
- Commit and push: not authorized by this plan.
