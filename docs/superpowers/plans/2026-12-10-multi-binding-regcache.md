# Multi-binding regcache + edge fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Several clients register under one AOR without evicting each other; calls from any registered endpoint pass; incoming INVITE forks to all; SRTP offers are terminated toward the PBX; the REGISTER expires-parsing crash is fixed.

**Architecture:** regcache gains per-binding keys `AOR|ip:port` (native `$shtex` TTL) alongside the existing plain `AOR` key, which becomes a latest-flow pointer. Origin checks become one binding-key lookup. INVITE delivery forks via `append_branch` + a `branch_route` that picks the send socket per branch transport. rtpengine forces `RTP/AVP` on offers toward PBXs only.

**Tech Stack:** Kamailio 6.1 config (kamailio/*.cfg), FastAPI console (console/live.py, console/lifecycle.py), pytest unit + live gates (real kamailio binary at /usr/sbin/kamailio).

**Spec:** `docs/superpowers/specs/2026-12-10-multi-binding-regcache-design.md`

## Global Constraints

- Error strings verbatim: `403 Unknown Origin`, `403 Unknown Dialog Source`, log fragments `does not match regcache flow`, `regcache store`, `regcache drop`, `regcache MISS`, `regcache HIT`.
- No template edits (`web/` untouched); console row shape stays `aor/user/domain/domain_prefix/suffix/domain_suffix/flow/transport/expires`.
- Source-pin security model unchanged: exact `ip:port` match against a live binding; no digest trust at the edge.
- regcache stays memory-only; no migration (restart clears it).
- Live gate is a serialized singleton: run via `/root/bin/voip-limited ./tests/live/run-live.sh` (capped). Never run two live labs at once.
- Unit/API tests never touch the live edge; temporary DBs and injected clocks only.
- Baseline before change: `873 passed, 6 deselected`. Update both baseline mentions in `AGENTS.md` in Task 6.
- Commit identity: repo git config (Omar Raad). Conventional commits.

## Review Focus

- Mixed-transport bindings (UDP + TLS) on one AOR: each forked branch must leave on its own transport's socket (Task 3 static guard; lab is UDP-only).
- Binding expires while another client's pointer lives: fork must reach only live bindings (Task 3 live test, short-expires binding).
- `Contact: *` unregister removes every binding of the AOR, other AORs untouched (Task 1 live test via new uac flag).
- Pointer deleted by unregister while other bindings live: lookup falls back to a live binding (Task 3 live test).
- Callee AOR matched via To-user fallback: fork iterates the matched AOR, not the R-URI user (Task 3 static guard on `reg_aor_hit`).
- Phone re-INVITE/UPDATE toward PBX keeps plain RTP (Task 4 static guard; no rtpengine daemon in lab).

---

### Task 1: Per-binding storage, per-client unregister, safe expires parsing

**Files:**
- Modify: `kamailio/register.cfg` (expires parsing; capture binding suffix)
- Modify: `kamailio/replies.cfg:3-18` (REGISTER_REPLY store/drop)
- Modify: `kamailio/kamailio.cfg:173-174` (comment only)
- Modify: `tests/live/uac.py` (add `--unregister-all` flag)
- Create: `tests/live/test_lab_multibinding.py`
- Test: `tests/unit/test_config_guards.py`

**Interfaces:**
- Produces: regcache keys `AOR|ip:port` → flow URI (`sip:ip:port;transport=x`), TTL `exp + CACHEGRACE`; plain `AOR` key → latest flow, same TTL. `$avp(reg_hp)` = `ip:port` captured in REGISTER_RELAY, survives into REGISTER_REPLY. Later tasks look up `$sht(regcache=>$fU + "@" + $fd + "|" + $si + ":" + $sp)`.
- Consumes: `lab.register(repo, domain=..., bind=..., expires=..., cseq=...)`, `lab.uac_fields`, `lab.wait_regcache`, `lab.regcache` (tests/live/lab.py).

- [ ] **Step 1: Write failing static guards** in `tests/unit/test_config_guards.py`:

```python
def test_regcache_stores_per_binding_keys_and_a_latest_pointer():
    register = (ROOT / "kamailio" / "register.cfg").read_text()
    replies = (ROOT / "kamailio" / "replies.cfg").read_text()
    assert '$avp(reg_hp)' in register                      # ip:port captured
    assert '$avp(reg_aor) + "|" + $avp(reg_hp)' in replies  # binding key
    assert replies.count('$shtex(regcache=>') >= 2           # binding + pointer TTLs
    # unregister drops only its own binding; pointer only when it matches
    assert '$sht(regcache=>$var(bkey)) = $null;' in replies
    assert '$sht(regcache=>$avp(reg_aor)) == $avp(reg_flow)' in replies

def test_register_expires_parse_never_casts_a_missing_pvar():
    register = (ROOT / "kamailio" / "register.cfg").read_text()
    assert '(int)$(ct{param.value,expires})' not in register
    assert '$var(ctexp) = $(ct{param.value,expires});' in register
```

- [ ] **Step 2: Run guards, verify they fail**: `.venv/bin/python -m pytest tests/unit/test_config_guards.py -q` → 2 failures.

- [ ] **Step 3: Implement register.cfg** — replace the expires block (lines 26-35) with staged parsing, and capture the binding suffix after `$avp(reg_flow)` is set:

```
	$var(exp) = 0;
	$var(ctexp) = $(ct{param.value,expires});
	if ($var(ctexp) != $null && $var(ctexp) != "") {
		$var(exp) = (int)$var(ctexp);
	} else if ($hdr(Expires) != $null) {
		$var(exp) = (int)$hdr(Expires);
	} else {
		$var(exp) = REGEXPIRY;
	}
	$avp(reg_exp) = $var(exp);
	$var(hp) = $(avp(reg_flow){s.substr,4,0});
	$avp(reg_hp) = $(var(hp){s.select,0,;});
```

- [ ] **Step 4: Implement replies.cfg REGISTER_REPLY** — keep Flow-Timer handling and the `regcache store`/`regcache drop` log wording. Store path (exp>0): set binding key `$var(bkey) = $avp(reg_aor) + "|" + $avp(reg_hp)` and pointer `$avp(reg_aor)`, both value `$avp(reg_flow)`, both `$shtex` = `$avp(reg_exp) + CACHEGRACE`. Drop path (exp==0): delete `$var(bkey)`; delete pointer only if `$sht(regcache=>$avp(reg_aor)) == $avp(reg_flow)`; when `$ct == "*"` also delete every key whose `{s.select,0,|}` equals the AOR. Deletion-during-iteration is unsafe: collect keys into an AVP list first, then delete:

```
		if ($ct == "*") {
			sht_iterator_start("ru", "regcache");
			while (sht_iterator_next("ru")) {
				if ($(shtitkey(ru){s.select,0,|}) == $avp(reg_aor)) {
					$avp(ru_keys) = $shtitkey(ru);
				}
			}
			sht_iterator_end("ru");
			while ($avp(ru_keys) != $null) {
				$var(rk) = $(avp(ru_keys)[-1]);
				$sht(regcache=>$var(rk)) = $null;
				$(avp(ru_keys)[-1]) = $null;
			}
		}
```

Update `kamailio.cfg:173` comment: `regcache: AOR|ip:port -> client flow (per binding), AOR -> latest flow;`.

- [ ] **Step 5: Add `--unregister-all` to tests/live/uac.py**: argparse flag; in `build_register`, when set, emit `Contact: *\r\n` instead of the normal Contact and force `Expires: 0`.

- [ ] **Step 6: Write live test** `tests/live/test_lab_multibinding.py` — copy the boot/teardown pattern from `test_lab_edge.py` (seed, fake on free port, `start_kamailio`, skip on busy ports, dump logs on failure). Constants: `DOMAIN = "sip.alpha.home.example.net"`, `BIND = "127.0.0.21"`, `PORT1 = 5341`, `PORT2 = 5342` (use `lab.free_udp_port` per port, host=BIND). First test `test_two_bindings_coexist_and_unregister_is_per_client`:
  - register alice from BIND:PORT1 and BIND:PORT2 (pass `--sport` via `lab.uac_fields(repo, "--cmd", "register", ..., "--sport", str(port))`); both RESULT=200.
  - `flat = lab.regcache(rpc)`; assert keys `f"alice@{DOMAIN}|{BIND}:{PORT1}"` and `...PORT2` present, pointer `f"alice@{DOMAIN}"` present with value ending `:{PORT2};transport=udp`.
  - unregister from PORT1 (`--expires 0`); wait binding-1 key absent; binding-2 and pointer still present.
  - register both again; unregister-all from PORT1 (`--unregister-all`); wait until no key starts with `f"alice@{DOMAIN}"`.

- [ ] **Step 7: Run** guards pass: `.venv/bin/python -m pytest tests/unit/test_config_guards.py -q`; live: `/root/bin/voip-limited .venv/bin/python -m pytest -o addopts="" -m live tests/live/test_lab_multibinding.py -v` → PASS.

- [ ] **Step 8: Commit** `feat(edge): per-binding regcache storage and per-client unregister`.

### Task 2: Origin checks accept any live binding

**Files:**
- Modify: `kamailio/invite.cfg:93-109` (TENANT_RESOLVE public branch)
- Modify: `kamailio/misc.cfg:7-23` (WITHINDLG source check)
- Test: `tests/unit/test_config_guards.py`, `tests/live/test_lab_multibinding.py`

**Interfaces:**
- Consumes: binding keys from Task 1.
- Produces: public source passes iff `$sht(regcache=>$fU + "@" + $fd + "|" + $si + ":" + $sp)` non-null (both routes). Warning/error strings unchanged.

- [ ] **Step 1: Update guards** — in `test_indialog_and_phone_media_guards_are_present` replace `assert "s.substr,4,0" in misc` with:

```python
    assert '$fU + "@" + $fd + "|" + $si + ":" + $sp' in misc
    assert '$fU + "@" + $fd + "|" + $si + ":" + $sp' in invite
```

Add failing live test `test_invite_from_any_binding_passes_and_unregistered_source_403s` to `test_lab_multibinding.py`: register both ports; `lab.uac_fields(repo, "--cmd", "invite", "--edge", PUBLIC_EDGE, "--bind", BIND, "--sport", str(p), "--domain", DOMAIN, "--user", "alice", "--password", "secret1", "--ruser", "bob", "--auth")` for each port → RESULT=200 (fake answers INVITE). Unregister PORT1; invite from PORT1 → RESULT=403; from PORT2 → 200. (`PUBLIC_EDGE = f"{lab.EDGE_HOSTS[0]}:{lab.EDGE_PORT}"`.)

- [ ] **Step 2: Run** guard + live test, verify they fail (403 expected where 200 now required, old guard string gone).

- [ ] **Step 3: Implement** — TENANT_RESOLVE public branch becomes:

```
	if ($var(o_trusted) == 0) {
		# Public source must match a live registered binding.
		$var(o_key) = $fU + "@" + $fd + "|" + $si + ":" + $sp;
		if ($sht(regcache=>$var(o_key)) == $null) {
			xlog("L_WARN", "public source $fU@$fd ($si) does not match regcache flow\n");
			return 1;
		}
	}
```

WITHINDLG check becomes the same key lookup; on null → `sl_send_reply("403", "Unknown Dialog Source"); exit;`. Delete the now-dead `$var(cached_host)`/`$var(cached_port)` parsing in both routes.

- [ ] **Step 4: Run** guards + live file → PASS. Also `/root/bin/voip-limited ./tests/live/run-live.sh` → existing journeys still PASS.

- [ ] **Step 5: Commit** `fix(edge): accept any live binding in origin and dialog checks`.

### Task 3: Forked INVITE delivery to all bindings

**Files:**
- Modify: `kamailio/invite.cfg` (REGCACHE_LOOKUP, INVITE_DISPATCH hit path, new REGCACHE_FORK + branch_route)
- Modify: `kamailio/misc.cfg:136-153` (REGPING skips pointer)
- Test: `tests/unit/test_config_guards.py`, `tests/live/test_lab_multibinding.py`

**Interfaces:**
- Consumes: binding keys (Task 1), any-binding checks (Task 2).
- Produces: `$avp(reg_aor_hit)` = AOR that matched in REGCACHE_LOOKUP (rU first, then tU, then binding-scan fallback). `route[REGCACHE_FORK]` swaps `$du` per extra live binding (expiry-aware keyed re-read) and calls corex `append_branch()`, restoring the primary `$du`; arms `t_on_branch("REG_DELIVER_BRANCH")`. `branch_route[REG_DELIVER_BRANCH]` sets `$fs` from `$du` transport: tls → `tls:PUBIP:5061`, tcp → `tcp:PUBIP:5060`, else `udp:PUBIP:5060`. Requires `loadmodule "corex.so"` (append_branch is a corex export on 6.1; its 2-arg form is (uri, q), not duri). `HTTIMER` define (default 20) sets htable `timer_interval` so the lab can sweep expired cells fast.

- [ ] **Step 1: Write failing guards**:

```python
def test_regcache_delivery_forks_to_every_binding():
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    assert "route[REGCACHE_FORK]" in invite
    assert "append_branch();" in invite
    assert 't_on_branch("REG_DELIVER_BRANCH")' in invite
    assert "branch_route[REG_DELIVER_BRANCH]" in invite
    # fork iterates the AOR that matched, not blindly the R-URI user
    assert invite.count("$avp(reg_aor_hit)") >= 3
    # socket picked per branch, all three transports
    branch = invite.split("branch_route[REG_DELIVER_BRANCH]")[1]
    for sock in ('"tls:" + PUBIP + ":5061"', '"tcp:" + PUBIP + ":5060"', '"udp:" + PUBIP + ":5060"'):
        assert sock in branch
    # REGPING must not double-ping the pointer
    assert "{s.select,1,|}" in misc
```

- [ ] **Step 2: Run guard, verify fail.**

- [ ] **Step 3: Implement REGCACHE_LOOKUP** — keep pointer reads for rU then tU AOR; on each hit set `$avp(reg_aor_hit)` to that AOR. When both pointer reads miss, scan bindings: for candidate AOR in (rU, tU), iterate regcache, match `$(shtitkey(rf){s.select,0,|}) == candidate && shtitkey(rf) != candidate`, set `$avp(flow)`/`$avp(reg_aor_hit)` to the first hit and stop.

- [ ] **Step 4: Implement REGCACHE_FORK + branch route** (algorithm pinned below; iterate, skip pointer and the flow already in `$avp(flow)`):

```
route[REGCACHE_FORK] {
	$var(primary_du) = $du;
	sht_iterator_start("rf", "regcache");
	while (sht_iterator_next("rf")) {
		$var(kk) = $shtitkey(rf);
		if ($(var(kk){s.select,0,|}) == $avp(reg_aor_hit)
				&& $var(kk) != $avp(reg_aor_hit)
				&& $shtitval(rf) != $avp(flow)) {
			# Keyed re-read: the iterator can still see a cell whose expiry
			# passed but the sweep timer has not removed yet.
			$var(bflow) = $sht(regcache=>$var(kk));
			if ($var(bflow) != $null) {
				$du = $var(bflow);
				append_branch();
			}
		}
	}
	sht_iterator_end("rf");
	$du = $var(primary_du);
	t_on_branch("REG_DELIVER_BRANCH");
}
```

In INVITE_DISPATCH's regcache-hit path: call `route(REGCACHE_FORK)` after `$du = $avp(flow)`; **move** the `$fs` transport block out of INVITE_DISPATCH into `branch_route[REG_DELIVER_BRANCH]` keyed on `$du` (same three cases). Keep `$avp(force_rtpe) = 1`, MEDIA_DECIDE/MEDIA_OFFER, `t_on_reply`, `t_relay` request-level (one shared rtpengine offer for all branches).

- [ ] **Step 5: REGPING** — wrap the ping body in `if ($(shtitkey(kp){s.select,1,|}) != $null && $shtitval(kp) =~ ";transport=udp")` so pointer keys are skipped.

- [ ] **Step 6: Add live tests** to `test_lab_multibinding.py`:
  - `test_incoming_invite_forks_to_all_bindings`: register PORT1 (expires 600) and PORT2 (expires 600); start two `--cmd listen` uac subprocesses (`subprocess.Popen`, one per port, `--bind BIND --sport p --domain DOMAIN`); home-invite from trusted source: `lab.uac_fields(repo, "--cmd", "invite", "--edge", WG_EDGE, "--bind", "127.0.0.11", "--domain", DOMAIN, "--user", "201", "--ruser", "alice")` → RESULT=200; both listeners print `RECEIVED=INVITE` (read stdout, timeout 10s). `WG_EDGE = f"{lab.EDGE_HOSTS[1]}:{lab.EDGE_PORT}"`.
  - `test_expired_binding_is_not_forked`: register PORT1 with `--expires 2`, PORT2 with 600; sleep 3; home-invite → only PORT2 listener receives (PORT1 listen process times out with RESULT=TIMEOUT).
  - `test_pointer_drop_falls_back_to_live_binding`: register PORT1 then PORT2; unregister PORT2 (pointer matches it → dropped); home-invite → PORT1 listener receives INVITE, RESULT=200.

- [ ] **Step 7: Run** guard + full live file + `/root/bin/voip-limited ./tests/live/run-live.sh` → PASS (trunkflow journey proves single-binding delivery unchanged).

- [ ] **Step 8: Commit** `feat(edge): fork incoming INVITE to every live binding`.

### Task 4: SRTP termination toward PBX legs

**Files:**
- Modify: `kamailio/media.cfg` (MEDIA_DECIDE, MEDIA_OFFER, MEDIA_BYE)
- Modify: `kamailio/invite.cfg` (phone path order, `$avp(to_pbx)`, interhome marker)
- Modify: `kamailio/misc.cfg` (WITHINDLG re-INVITE flag pick)
- Test: `tests/unit/test_config_guards.py`

**Interfaces:**
- Produces: `$avp(to_pbx) = 1` set before MEDIA_OFFER whenever the offer's destination is a PBX. `rtpcache=>$ci` keeps base flags; `rtpcache=>$ci|pbx` (built as `$var(pbxkey) = $ci + "|pbx"`) stores base + ` RTP/AVP`. MEDIA_BYE deletes both.

- [ ] **Step 1: Write failing guard**:

```python
def test_pbx_bound_offers_force_plain_rtp():
    media = (ROOT / "kamailio" / "media.cfg").read_text()
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    assert '$avp(to_pbx) == 1' in media and '" RTP/AVP"' in media
    assert '$var(pbxkey) = $ci + "|pbx"' in media
    assert '$sht(rtpcache=>$var(pbxkey))' in media
    # phone path selects the PBX destination before the media offer
    phone = invite.split("# Public phone -> its home voip-stack")[1].split("\n}\n")[0]
    assert phone.index("route(DS_APPLY_ONNET)") < phone.index("route(MEDIA_OFFER)")
    assert "$avp(to_pbx) = 1" in invite.split("route[DS_APPLY_ONNET]")[1]
    # re-INVITE toward the overlay uses the pbx variant when present
    assert "$var(pbxkey)" in misc and "$var(oflags)" in misc
    # answers/BYE keep base flags only (re-encryption toward the phone)
    assert "RTP/AVP" not in misc.split("route[WITHINDLG]")[1].split("rtpengine_manage($var(oflags))")[0].replace("$sht(rtpcache=>$var(pbxkey))", "")
```

(If the last assertion is awkward to express, replace it with: the `INVITE_REPLY` route in replies.cfg contains no `RTP/AVP`.)

- [ ] **Step 2: Run guard, verify fail.**

- [ ] **Step 3: Implement** —
  - invite.cfg phone path: reorder to `route(DS_APPLY_ONNET); route(MEDIA_DECIDE); route(MEDIA_OFFER);` (DS_APPLY_ONNET only sets `$du`/`$fs` or exits 503; media does not read them). Set `$avp(to_pbx) = 1;` inside `route[DS_APPLY_ONNET]` and in the interhome branch before `route(MEDIA_DECIDE)`.
  - media.cfg MEDIA_DECIDE: after the direction branches, `if ($avp(to_pbx) == 1) { $var(rtpe_flags) = $var(rtpe_flags) + " RTP/AVP"; }`.
  - MEDIA_OFFER: after storing base rtpcache, `if ($avp(to_pbx) == 1) { $var(pbxkey) = $ci + "|pbx"; $sht(rtpcache=>$var(pbxkey)) = "replace-origin replace-session-connection ICE=remove generate-RTCP RTP/AVP"; }`.
  - MEDIA_BYE: also `$var(pbxkey) = $ci + "|pbx"; $sht(rtpcache=>$var(pbxkey)) = $null;`.
  - misc.cfg WITHINDLG: in the overlay-pin `if`, set `$var(overlay) = 1;`. In the re-INVITE/UPDATE branch: `$var(oflags) = $sht(rtpcache=>$ci); $var(pbxkey) = $ci + "|pbx"; if ($var(overlay) == 1 && $sht(rtpcache=>$var(pbxkey)) != $null) { $var(oflags) = $sht(rtpcache=>$var(pbxkey)); } rtpengine_manage($var(oflags));`.

- [ ] **Step 4: Run** guards + `/root/bin/voip-limited ./tests/live/run-live.sh` (config boots; lab has no rtpengine daemon, MEDIA_OFFER logs and continues — routing must stay green) → PASS.

- [ ] **Step 5: Commit** `fix(edge): terminate SRTP toward PBX legs (RTP/AVP offers)`.

### Task 5: Console — one row per client, purge covers bindings

**Files:**
- Modify: `console/live.py:97-128` (build_regcache_view)
- Modify: `console/lifecycle.py:759-763` (_residual_keys)
- Modify: `tests/live/test_lab_edge.py:168-170` (park assertion on AOR part)
- Test: `tests/unit/test_live_views.py`, `tests/unit/test_lifecycle.py`

**Interfaces:**
- Consumes: key format `AOR|ip:port` (Task 1).
- Produces: `build_regcache_view` rows unchanged in shape; binding keys yield one row each (aor/user/domain parsed from the part before `|`); the plain pointer row is suppressed when binding rows exist for that AOR. `_residual_keys` matches `key.partition("|")[0].endswith(f"@{domain}")`.

- [ ] **Step 1: Write failing unit tests** — in `test_live_views.py` add a dump with keys `mobile1@sip.alpha.home.example.net|198.51.100.20:2416` (tls flow), `mobile1@sip.alpha.home.example.net|198.51.100.20:9999` (udp flow), pointer `mobile1@sip.alpha.home.example.net`, plus `garden@...` pointer-only:

```python
def test_regcache_view_shows_one_row_per_binding_and_hides_redundant_pointer():
    rows = build_regcache_view(MULTIBINDING_DUMP)
    mobile = [r for r in rows if r["aor"] == "mobile1@sip.alpha.home.example.net"]
    assert len(mobile) == 2
    assert {r["transport"] for r in mobile} == {"tls", "udp"}
    assert all(r["domain"] == "sip.alpha.home.example.net" for r in mobile)
    assert any(r["aor"] == "garden@sip.beta.home.example.net" for r in rows)  # pointer-only stays
```

In `test_lifecycle.py` add a purge test: dump with `1001@{DOMAIN_A}`, `1001@{DOMAIN_A}|198.51.100.7:5060`, `2002@{DOMAIN_B}`; after `purge_regcache(env.fake, DOMAIN_A)` assert deleted params include both DOMAIN_A keys and `2002@{DOMAIN_B}` survives (reuse the `buckets` helper and env fixture patterns at lines 255-283).

- [ ] **Step 2: Run, verify fail**: `.venv/bin/python -m pytest tests/unit/test_live_views.py tests/unit/test_lifecycle.py -q`.

- [ ] **Step 3: Implement** the two console changes per Interfaces. In `build_regcache_view`, partition each key at `|`; collect binding rows first, then emit pointer rows only for AORs without bindings; keep `sorted(flat, key=str.lower)` ordering deterministic.

- [ ] **Step 4: Update live park assertion** in `test_lab_edge.py:170` to `assert not [key for key in flat if key.partition("|")[0].endswith(f"@{DOMAIN}")], flat`.

- [ ] **Step 5: Run** unit tests + `/root/bin/voip-limited ./tests/live/run-live.sh` → PASS.

- [ ] **Step 6: Commit** `feat(console): per-client registration rows and binding-aware purge`.

### Task 6: Full verification, changelog, baseline

**Files:**
- Modify: `CHANGELOG.md` (new entry at top, follow existing style)
- Modify: `AGENTS.md` (both baseline mentions)

- [ ] **Step 1: Full unit/API baseline**: `.venv/bin/python -m pytest -q` → all pass, 6 deselected (note new totals).
- [ ] **Step 2: Live gate**: `/root/bin/voip-limited ./tests/live/run-live.sh` → PASS, no leftover listeners.
- [ ] **Step 3: Offline smoke**: `.venv/bin/python -m compileall console` → exit 0.
- [ ] **Step 4: Privacy**: `./tools/check-privacy.sh --all` → clean.
- [ ] **Step 5: Update CHANGELOG.md and both AGENTS.md baseline numbers** to the measured totals.
- [ ] **Step 6: Commit** `docs: changelog and test baseline for multi-binding regcache`.

Deployment is out of scope for this plan (image rebuild + Arcane deploy is a separate, user-gated step).
