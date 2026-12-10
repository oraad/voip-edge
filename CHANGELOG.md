# Changelog

All notable changes to the VoIP Edge Console are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
While the project is pre-1.0, MINOR bumps carry feature sets and PATCH bumps
carry fixes.

## [Unreleased]

## [0.2.0] - 2026-12-10

### Fixed

- SRTP calls from remote phones no longer fail with 488: offers toward a
  home PBX are forced to plain RTP/AVP (initial INVITE and in-dialog
  re-INVITE/UPDATE), terminating the phone's SRTP at the edge. voip-stack
  accepts only RTP/AVP/AVPF; answers re-encrypt toward the phone.
- REGISTER parsing no longer logs `lval_assign` script errors when the
  Contact header carries no usable expires parameter; the value is staged
  through a `$var` before the integer cast.
- Remote phones receive message-waiting (MWI) notifications: a phone's
  SUBSCRIBE to its own account now reaches the home PBX instead of being
  relayed back to the phone's cached flow, and the edge record-routes it so
  the PBX's NOTIFYs come back through the edge.
- Phone SUBSCRIBE, MESSAGE and PUBLISH requests reach the home PBX over UDP
  from the overlay socket, like REGISTER. voip-stack identifies them by the
  exact flow the account registered on and answered 403 to the TCP relay.
- Calls and other requests relayed for registered remote phones keep the
  phone's Request-URI. voip-stack checks a phone's Digest answer against the
  Request-URI it receives, so the previous rewrite to the PBX address made
  every authenticated retry fail with 401.


### Added

- One account, several clients: regcache keeps one binding per registered
  endpoint (`AOR|ip:port`) plus a latest-flow pointer. Requests from any
  live binding pass the origin and in-dialog checks, unregister removes only
  that client (`Contact: *` removes all, detected on the request because the
  200 lists remaining bindings), and incoming INVITEs fork to every live
  binding with a per-branch send socket. A re-REGISTER carrying the same
  `+sip.instance` replaces that device's old binding, so a reused NAT
  address loses trust at once. Expired bindings are skipped even before the
  htable sweep (`HTTIMER` tunes the sweep interval).
- Console live view shows one row per registered client; park/destroy purge
  removes binding keys as well as the AOR pointer.
- Inter-home calls reach a home PBX on the PBX's own static TCP trunk
  connection, learned from its OPTIONS, and the calling side's in-dialog
  requests follow it. voip-stack 2026.12 trusts that connection as its trunk,
  so its Edge trunk can drop the edge's IP from its trusted addresses and
  remote phones relayed through the edge authenticate as their own accounts.
  Without a live connection the dispatcher path is used, as before.

- Table and field descriptors now carry operator-facing `label` values; table
  browser, forms and delete pages use them instead of humanizing column names.
  The registry-row link on the home detail page is `View registry row`; the
  redundant list action is gone.

- The onboarding wizard offers two domain input methods: a subdomain field
  plus a base-domain dropdown built from `TENANT_ALLOWED_SUFFIXES`, or the
  existing full custom-domain input. The composed domain is validated by the
  same tenant-domain rules.
- The wizard states the required PBX edge trunk and shows the literal edge
  address from optional `EDGE_TRUNK_HOST` / `EDGE_TRUNK_PORT` settings.
- A simplified Number rules page has Emergency, Blocked and Custom tabs with
  referenced-partition dropdowns, exact/prefix/range builders and a pattern
  preview. The Advanced dialplan table remains for existing rows.
- The home live panel reports a PBX-side trunk heartbeat from the last trusted
  SIP request Kamailio saw, and marks a silent static trunk `Unconfirmed`.
- The Homes list shows a DB-only coherence badge and links each home to a
  detail page with the full checklist, PBX/PSTN targets, last reload failure,
  registered phones and an on-demand live probe.
- Step 4 separates edge→PBX and PBX→edge checks, verifies the PSTN route set
  when the home has a trunk, and lists the manual call tests the edge cannot
  perform. An on-demand probe reads Kamailio's loaded dispatcher and trusted
  tables and reports each direction.
- `CONSOLE_RPC_REPLY_DIR`: bind the console's JSON-RPC reply socket to a
  filesystem path in a directory shared with Kamailio. This lets the console
  run on a Docker bridge instead of `network_mode: host`; abstract socket
  replies are scoped to the caller's network namespace.
- Optional Homer capture in the stack under the `homer` profile: PostgreSQL,
  heplify-server and homer-app. Kamailio `siptrace` sends SIP over HEP;
  rtpengine sends RTCP and control traffic. Stopping the profile does not
  affect SIP, media or the console.
- `Dockerfile.rtpengine` is now part of this repository, together with
  `.github/workflows/publish-rtpengine.yml`, so the rtpengine image is built and
  published from the same `v*` release tag as the console. The image is tagged
  with the upstream rtpengine release (`mr26.3.1.2` by default), not the console
  version.

### Changed

- Wizard and descriptor help now say PBX instead of voip-stack/HT813 so
  onboarding reads correctly for any PBX.
- Renamed `CONSOLE_ALLOWED_SUFFIXES` to `TENANT_ALLOWED_SUFFIXES`; the same
  comma-separated list feeds the console validator, onboarding dropdown and
  generated Kamailio suffix gate.
- Replaced PicoCSS with a token-based design system in `web/static/app.css`:
  dark-first surfaces, light theme toggle, responsive sidebar and topbar,
  icons, summary cards, consistent tables, forms, badges and dialogs. Page-
  local style blocks were removed so the theme is centralized.
- ACME scripts moved from `deploy/` to `acme/`; Compose mounts
  `acme/` scripts and `rtpengine/rtpengine.conf` relative to the repo.
- Kamailio's tenant suffix gate is generated from `TENANT_ALLOWED_SUFFIXES`
  by the container entrypoint, so adding a base domain updates both the console
  validator/wizard and the edge without editing `TENANTSUFFIXRE` by hand.
- Kamailio route configs flattened from `kamailio/routes/` into
  `kamailio/`; the includes and static guards use the flat paths.
- The Kamailio Compose service overrides the image entrypoint, because
  the upstream entrypoint ignores `command:` and would start with the
  default config.
- The repository is standalone: `compose.yaml` now runs Kamailio, rtpengine,
  ACME, the cert reloader and the console as one stack. The previous
  edge-stack is no longer referenced or required.
- `deploy/acme.env.example` was folded into `.env.example`; there is one env
  file for the stack.
- README rewritten as an overview and installation guide focused on the
  project's purpose and usage.

### Fixed

- Static assets send `Cache-Control: no-cache` and console asset URLs carry a
  version query, so an upgraded `app.js`/`app.css` is not hidden by browser
  cache after a console update.
- The onboarding domain-mode control stacks on narrow screens; nav labels no
  longer split mid-label on small viewports.
- Sidebar navigation no longer inherits PicoCSS's flex row and overflow across
  the main content. The console layout now uses an explicit block nav, starts
  content directly under the status strip, and has a responsive single-column
  mobile layout.
- The live page treats Kamailio's `No Destination Sets` dispatcher reply as an
  empty state instead of a red data-load error.

## [0.1.11] - 2026-11-06

### Changed

- Console image is built from `Dockerfile.console` (renamed from `Dockerfile`)
  and targets **Python 3.15** (`python:3.15-slim`). Dependencies are built in
  a disposable stage because PyYAML 6.0.3 has no cp315 wheel yet.
- Added GHCR publishing workflows for both images: `voip-edge-console` and
  `voip-edge-rtpengine`. Compose image references are parameterized by
  `CONSOLE_IMAGE` / `RTPENGINE_IMAGE` so deployments can pull from GitHub
  Packages instead of building locally.

## [0.1.10] - 2026-11-05

Third review round: closes the regressions found while verifying 0.1.9 and
finishes the operations/docs alignment.

### Security

- No default or derivable credentials: unset `CONSOLE_TOKEN`/`CONSOLE_SECRET`
  become per-process random values (never `dev-token` and never derived from
  each other); an empty token can never match at login. `.env.example` ships
  blank values; an SSO session cannot survive a switch to token-only mode.
- OIDC callback/logout validate the `state` cookie-name suffix and tolerate
  malformed flow signatures; `/auth/login` no longer counts starts in the
  failure bucket (a tab burst cannot lock out /login or the callback).
- Request bodies are counted as they are streamed (1 MiB cap) for every unsafe
  method, including chunked/HTTP-2 bodies with no trustworthy
  `Content-Length`; the capped bytes are replayed for form parsing.
- SSO startup validation now runs whenever OIDC is enabled, including `both`
  mode; the status strip prefers the fresh capability cache over a one-shot
  startup snapshot.
- Privacy guard file gate now actually fails the commit (the `fail` flag no
  longer dies in a pipeline subshell); vendored assets are served with
  `script-src 'self'` and no `unsafe-eval`.

### Fixes

- Kamailio tenant-suffix gate is now a `#!substdef` (defines are not expanded
  inside quoted strings) and is applied to the REGISTER path before the mtree
  prefix lookup; `sip.<stored-domain>.evil` is rejected on both INVITE and
  REGISTER.
- TLS promotion is busybox-safe: the `current` release symlink is replaced
  with `ln -sfn` (no GNU `mv -T`), the pair always resolves inside one release,
  and the acme hook can optionally chown the release to a non-root Kamailio.
- Backups now include a WAL-safe `.console.sqlite.bak` sidecar copy with
  atomic temp+rename, rotation removes all three companions, and the restore
  runbook documents the sidecar path and schema-version refusal.
- Lifecycle: the startup/sweeper calls use the real signatures, `resume_pending`
  takes the global operation lock, active destroy checks `htable.delete` before
  touching data when `CONSOLE_ENFORCE_CAPABILITIES=1` (enabled in the shipped
  example), and restore verifies row *presence* inside its transaction so
  a crash after the edge COMMIT but before the sidecar transition resumes
  cleanly. `CONSOLE_ENFORCE_CAPABILITIES=1` is fail-closed on an unreachable
  probe, and capability probes share the reload RPC lock.
- Reloads: enqueue persists the pending row synchronously (before the throttle
  window), in-flight intents persist on shutdown, and worker state is cleared
  in `finally` even when a store callback raises `BaseException`.
- Wizard: runs the cross-home landline prefix guard (no tenant-isolation
  bypass) and waits up to 30 s for reloads instead of falsely reporting
  "Kamailio unreachable" after 2 s.
- Forms: `row_hash` is mandatory on edit (missing = stale), the in-transaction
  conflict page carries the fresh row, both edit paths reject corrupt packed
  rows with 404, and landline `ds_onnet` is always derived from the home.
- Dialplan delete guard maps the row id to `dpid`, ignores `dpid 0`/empty block
  partitions, and names the referencing homes.
- Wizard reload warnings only mention tables from this apply batch; corrupt
  rows are skipped with a banner on list/detail/homes; status/capability,
  worker shutdown/restart, and pending-reload persistence are wired.
- UI: parked table moved out of `<title>`, active homes have a Destroy link,
  lifecycle rows hide Delete, landlines get a New-row action, stale
  "unimplemented" copy is gone, and read-only mode disables submit buttons,
  hides every write link (including the empty-state onboarding CTA) and keeps
  login/sign-out reachable.
- Static assets htmx 2.0.4, PicoCSS 2.0.6 and project `app.js` are vendored;
  `hx-on` handlers moved to external event listeners so the CSP can stay
  strict.

### Ops

- Lifecycle safety: the sweeper pauses in read-only/schema-mismatch mode;
  resumed park/active-destroy enforces the purge capability gate; lifecycle
  reads use `mode=rw` so a confirmation cannot create an empty DB; park/destroy
  refuses dispatcher sets shared with another home; reload faults persist their
  detail in the pending row and structured log; lifecycle POST failures render
  an HTML banner instead of JSON.
- Startup schema validation runs and refuses writes with a banner; transient
  database-lock errors are deferred instead of becoming a permanent mismatch.
- Kamailio: keepalive pinger is now bound to `rtimer:exec` (the timer's route
  was silent); in-dialog re-INVITE/UPDATE are re-anchored and their answers
  armed; a retransmitted request no longer re-runs full routing; cached-flow
  host/port transforms only run when a flow exists; `DBBusy` is raised for an
  edge locked at write start; renaming a cross-referenced `setid`/`dpid` is
  refused (not `force`-able by default); `.dockerignore` now covers keys/certs.
- `.dockerignore`, pinned dependency list, compose "own stack" guidance,
  environment-variable table, OIDC dependency note, release examples and
  version metadata aligned to 0.1.10.
- Privacy: guard rejects `.env.*` variants (except the reviewed `.env.example`);
  test/live fixtures and docs use the documented alpha/beta/gamma placeholders;
  repository history rewritten to remove the earlier deployment identifiers.
- Backups: the sidecar restore runbook quarantines WAL/SHM with the old file,
  and the live gate restores a T1 landline row instead of asserting a tautology.

## [0.1.9] - 2026-11-05

Second review round: hardening and correctness fixes across auth, lifecycle,
forms, backups and the Kamailio routes.

- OIDC flow/session domain separation (`typ`), CSRF bound to the signed
  session, per-state flow cookies, fail-closed allowlist with
  `email_verified`, `azp`/`sub`/`iat`, alg-aware `at_hash`, https-only endpoints,
  discovery/JWKS single-flight, failure-only rate limiting, logout state.
- Session `amr` claim and SSO-only mode enforcement; token sessions are
  rejected in `oidc` mode on every route.
- Security headers (CSP, nosniff, frame-ancestors), a 1 MiB body limit,
  OIDC-secret redaction, and SameSite=Lax cookies.
- Stale-edit re-check inside the write transaction, derived landline
  `ds_onnet`, dialplan delete guard, restore row-count verification, global
  lifecycle lock and capability gate, wizard reload warnings, corrupt-row
  tolerance, and worker resilience/persistence.
- Kamailio route fixes: pinger arguments, 403 delivery, one `direction=` pair,
  `dpid 0`, PSTN gating, re-INVITE anchoring, `WGIP`/`WGSOCK`, regcache
  `autoexpire`, TLS `!aNULL`, and atomic certificate release directories.

## [0.1.8] - 2026-11-05

First multi-lens review round.

- Fixed a critical OIDC flow-cookie-as-session bypass; removed the public
  fallback secret and empty-token login; bound CSRF to the session; moved
  cookies to SameSite=Lax.
- Added OIDC hardening (per-tab flow cookies, fail-closed allowlist,
  `email_verified`, `azp`/`sub`/`iat`, alg-aware `at_hash`, https-only,
  rate limits, audit, sign-out in read-only mode), and installed the image's
  OIDC dependencies.
- Fixed Kamailio route bugs (pinger iterator order, 403 replies, duplicate
  `direction=`, `dpid 0`, `pstn_on`, re-INVITE anchoring, `WGIP`/`WGSOCK`,
  regcache expiry, `aNULL`), wired the lifecycle UI/sweeper, and mapped the
  error taxonomy to HTTP statuses.
- Privacy guard checks staged blobs and blocks `.env.*`, keys and databases;
  deploy docs drop the nonexistent `dgram_max_size`.

## [0.1.7] - 2026-11-05

- OIDC sign-in: authorization code + PKCE, issuer-bound JWKS, allowlist,
  session rotation, logout, and the fake-provider negative matrix.

## [0.1.6] - 2026-11-05

- OIDC design and UX states: login/denied/expired/account chip, threat model,
  dependency decision and the T11 task breakdown.

## [0.1.5] - 2026-11-05

- Repository renamed to `voip-edge`; image/container remains
  `voip-edge-console`.

## [0.1.4] - 2026-11-05

- ACME/TLS deployment scripts: DNS-01 issue/renew, staged promotion, atomic
  release layout and the certificate reload watcher.

## [0.1.3] - 2026-11-05

- Neutralized example numbering data in docs/fixtures (alpha/beta/gamma and
  the documented landline range).

## [0.1.2] - 2026-11-05

- Removed seeded country-specific number profiles; number rules are
  configured through the console/UI.

## [0.1.1] - 2026-11-05

- Privacy hardening: sanitized configs/docs, pre-commit guard, `.gitignore`
  coverage, and the first history purge.

## [0.1.0] - 2026-11-05

### Added

- Descriptor-driven console (T0–T10 from `docs/plan.md`): pack/unpack engine,
  `tables.yaml` grammar, SQLite WAL layer, JSON-RPC unix-datagram client,
  coalescing reload worker with pending-intent persistence, auth/CSRF,
  generic read/edit/delete UI, validation families, stale-edit 409, landline
  prefix interruption, onboarding wizard, tenant lifecycle
  park/restore/destroy with durable resume, live dashboard, capability probes,
  read-only mode, audit/backups pages, Docker/compose packaging and ops docs.
- Live Kamailio integration gate (`tests/live/run-live.sh`): park → REGISTER
  403 → restore → 200.

### Notes

- `WITH_CONSOLE` ifdef added to the edge repo's `kamailio.cfg` (jsonrpcs
  datagram socket).
- The Docker image was authored and statically reviewed in an offline
  workspace; the first real `docker build` must be verified from a clean
  checkout (see `docs/ops/deploy.md`).
