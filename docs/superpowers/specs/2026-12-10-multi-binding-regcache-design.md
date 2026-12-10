# Multi-binding regcache + edge media/REGISTER fixes

Date: 2026-12-10
Status: approved (owner chose "ring all clients" delivery)

## Intent

One SIP account (e.g. `mobile1`) is used from several clients at once:
Linphone on the phone, Acrobits Groundwire whose SIPIS push proxy
re-registers every ~10 minutes, and the `house` account sharing devices.
Today the edge keeps a single regcache slot per AOR: the last REGISTER
overwrites the flow, `TENANT_RESOLVE`/`WITHINDLG` pin the request source
IP:port to that one flow, and unregister deletes everything. Observed
live: SIPIS overwrote Linphone's binding, then Linphone's INVITEs got
`403 Unknown Origin` until it re-registered. Separately, voip-stack
accepts only RTP/AVP/AVPF, so Linphone's SRTP (RTP/SAVP) offers get
`488 Not Acceptable Here`; the edge passes SAVP through unchanged.

## Goals

- Several clients register under one AOR without evicting each other.
- Out-of-dialog and in-dialog requests from any registered endpoint pass
  the origin check (same exact IP:port pinning, against any live binding).
- Unregister (expires=0) removes only that client's binding; `Contact: *`
  removes all bindings of the AOR.
- Incoming INVITE forks to every live binding; first answer wins, TM
  cancels the rest. Non-INVITE (SUBSCRIBE/MESSAGE/…) goes to the latest
  binding only.
- SRTP offers from public phones are terminated at the edge: the PBX leg
  is forced to plain RTP/AVP (initial INVITE and re-INVITE), the phone leg
  keeps its encryption. Answers toward the phone re-encrypt via rtpengine.
- Fix the `register.cfg` lval crash when the Contact expires parameter is
  missing/empty (`(int)` cast on a non-existing pvar).
- Console shows one row per registered client; park/destroy purge removes
  binding keys as well as the AOR pointer.

## Non-goals

- No relaxation of the source-pin security model (no digest-based trust at
  the edge; Digest stays end-to-end with the PBX).
- No SRTP support inside voip-stack; no early-180 change (PBX-side, separate
  task).
- No per-binding codec/crypto negotiation on forked branches: all branches
  share the single rtpengine-processed offer.
- No change to trunkflow/dlgflow, dispatcher, or tenant routing.

## Approaches considered

1. **Per-binding keys + latest pointer (chosen).** Binding key
   `AOR|ip:port` → flow URI with native `$shtex` TTL (expires + grace).
   Plain `AOR` key keeps the latest flow so console views, live-test
   `wait_regcache(AOR)` and OTHER_RELAY keep a stable entry point.
   Source check becomes one O(1) key lookup. Forking iterates the htable
   (small table) and `append_branch($ru, flow)` per extra binding;
   `branch_route` picks the send socket per branch transport.
2. Flows list in one cell. Keeps the key space but needs manual per-flow
   expiry pruning with string loops in cfg; htable cannot expire list
   members. More fragile code, rejected.
3. Latest-only delivery (no fork). Simplest, but SIPIS re-registers every
   10 min and would almost always own incoming calls; does not actually
   support multiple clients. Rejected by owner.

## Design

### regcache (kamailio.cfg comment, register.cfg, replies.cfg)

- `REGISTER_RELAY`: capture `reg_aor`, `reg_flow`, `reg_exp` as today;
  compute the binding suffix `ip:port` from `reg_flow` safely (no `(int)`
  cast on a possibly-missing Contact parameter; stage through a `$var`).
- `REGISTER_REPLY` 2xx with exp>0: store binding key and pointer key, both
  with TTL `exp + CACHEGRACE`. exp==0: delete the binding key for the
  request's flow; delete the pointer only if it equals that flow;
  `Contact: *` deletes every `AOR|…` key plus the pointer.
- regcache stays memory-only; a restart clears it (no migration).

### Origin checks (invite.cfg TENANT_RESOLVE, misc.cfg WITHINDLG)

- Public source passes when `regcache[AOR|si:sp]` exists. Keep the
  `does not match regcache flow` / `Unknown Dialog Source` wording and the
  403 semantics. NAT rebind without re-REGISTER still fails until the
  client re-registers (unchanged posture).

### Delivery (invite.cfg, misc.cfg)

- `REGCACHE_LOOKUP`: pointer first; if absent, fall back to the first live
  binding found by iteration (pointer can be dropped by an unregister
  while other bindings live).
- INVITE regcache-hit path: after setting `$du` to the looked-up flow,
  iterate bindings for the callee AOR and `append_branch($ru, flow)` for
  each additional one; arm `t_on_branch` with a branch route that sets
  `$fs` from the branch destination transport (tls/tcp/udp on PUBIP).
  Media offer/answer and From-rewrite stay request-level (shared by all
  branches).
- OTHER_RELAY keeps single-flow delivery via `REGCACHE_LOOKUP` (latest).
- REGPING pings binding keys only (skip the pointer to avoid double ping).

### Media (media.cfg, invite.cfg, misc.cfg)

- Offers toward a PBX (`DS_APPLY_ONNET`, `DS_APPLY_PSTN`, inter-home) add
  `RTP/AVP` to the rtpengine offer flags; set a `to_pbx` marker before
  `MEDIA_OFFER` (route order adjusted where needed).
- `rtpcache=>$ci` keeps the base flags (answers, BYE). When the far end is
  a PBX, also store `rtpcache=>$ci|pbx` = base + `RTP/AVP`; WITHINDLG
  re-INVITE/UPDATE toward an overlay destination uses that variant.
- Answers use base flags only: rtpengine re-encrypts toward the SRTP
  offerer automatically.

### Console (console/live.py, console/lifecycle.py)

- `build_regcache_view`: split keys at `|`; binding keys produce one row
  per client (same row shape: aor/user/domain/flow/transport). The plain
  AOR pointer row is suppressed when binding rows exist for that AOR.
- `_residual_keys`/purge: match the pointer (`endswith("@domain")`) and
  binding keys whose AOR part ends with `@domain`.

## Constraints

- One console worker; reloads only via ReloadWorker (unchanged).
- No template edits needed: row shape unchanged.
- Error strings kept verbatim where guards/tests assert them.
- Live gate is the serialized singleton (`tests/live/run-live.sh`), run
  capped via `/root/bin/voip-limited`.

## Proof

- Static config guards updated/added: binding-key source checks, fork +
  branch route, per-binding unregister, RTP/AVP toward PBX, lval-safe
  expires parsing.
- Unit tests: multi-binding `build_regcache_view`, purge of binding keys.
- Live gate: two simultaneous registrations under one AOR (different
  source ports), INVITE from both passes, incoming INVITE forks to both,
  unregister of one leaves the other working.
- Full baseline `.venv/bin/python -m pytest -q` (873 passed, 6 deselected
  before this change), `compileall console`, `tools/check-privacy.sh --all`.
