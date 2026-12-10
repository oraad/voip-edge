"""Static regression guards for config strings that have live failure modes."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _substdef_regex(text: str, name: str) -> str:
    match = re.search(rf'#!substdef "!{name}!(.*?)!"', text)
    assert match, f"{name} substdef not found"
    # The replacement parser needs the trailing anchor escaped; Kamailio sees
    # the single backslash-escaped dollar as a literal '$'.
    return match.group(1).replace(r"\$", "$")


def test_tenant_suffix_gate_uses_a_generated_substdef():
    cfg = (ROOT / "kamailio" / "kamailio.cfg").read_text()
    assert '#!include_file "tenant_suffix.cfg"' in cfg
    assert '#!define TENANTSUFFIXRE' not in cfg

    generated = (ROOT / "kamailio" / "tenant_suffix.cfg").read_text()
    assert "#!substdef" in generated
    regex = _substdef_regex(generated, "TENANTSUFFIXRE")
    assert re.fullmatch(regex, "sip.alpha.home.example.net")
    assert not re.fullmatch(regex, "sip.alpha.home.example.net.evil")
    assert not re.fullmatch(regex, "evil.example.net")


def test_both_call_paths_reference_the_suffix_gate():
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    register = (ROOT / "kamailio" / "register.cfg").read_text()
    assert '=~ "TENANTSUFFIXRE$"' in invite
    assert '=~ "TENANTSUFFIXRE$"' in register
    # REGISTER must check the To domain before the mtree prefix match.
    assert register.index("TENANTSUFFIXRE") < register.index('mt_match("tenantdom"')


def test_cert_promotion_avoids_gnu_only_mv_T():
    script = (ROOT / "acme" / "deploy-certs.sh").read_text()
    assert "mv -Tf" not in script
    assert 'ln -sfn "releases/$TAG" "$LIVE/current"' in script


def test_indialog_and_phone_media_guards_are_present():
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    media = (ROOT / "kamailio" / "media.cfg").read_text()
    assert "Unknown Dialog Source" in misc
    # Source pinning is a per-binding key lookup: any live binding passes.
    assert '$fU + "@" + $fd + "|" + $si + ":" + $sp' in misc
    assert '$fU + "@" + $fd + "|" + $si + ":" + $sp' in invite
    assert "does not match regcache flow" in invite
    assert "direction=public direction=public" in media


def test_trusted_sources_record_pbx_heartbeat():
    cfg = (ROOT / "kamailio" / "kamailio.cfg").read_text()
    assert '"trunkseen=>size=8;autoexpire=0;"' in cfg
    assert "$sht(trunkseen=>$si) = $Ts;" in cfg


def test_indialog_relays_guard_loops_and_pin_the_overlay():
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    assert '"482", "Loop Detected"' in misc
    assert "Loop Detected" in misc.split("t_relay")[0]  # guard precedes relay
    assert 'xlog("L_WARN"' in misc
    assert "route(TUNNEL_SOCKET)" in misc  # conditional pin inside WITHINDLG
    assert '!is_method("ACK") || !t_check_trans()' in misc  # ACK exemption
    assert "Unknown Dialog Source" in misc  # flow check stays intact


def test_indialog_guard_compares_exact_hosts_and_pins_the_full_overlay():
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    # Own-address detection compares the resolved destination host for exact
    # equality: a substring match would 482 prefix-colliding flows, e.g. peer
    # 100.64.0.90 against edge .0.9 or public 203.0.113.100 against a .10 edge.
    assert "$(du{uri.host})" in misc
    # with the last local Route stripped, $du is null and the R-URI is the
    # destination: the pin must fall back to $rd or relays leave on the public
    # socket and die on strict NATs (UPDATE -> 408 observed live).
    assert "$du == $null" in misc and "$rd" in misc
    assert "$var(dhost) == PUBIP || $var(dhost) == WGIP" in misc
    assert '[@:]" + PUBIP' not in misc
    match = re.search(r'\$var\(dhost\) =~ "\^(\(\?[^"]+\)|[^"]+)"', misc)
    assert match, "overlay pin must anchor the destination host from its start"
    pinned = re.compile("^(?:" + match.group(1) + ")")
    assert pinned.match("100.64.10.5")     # WireGuard peer
    assert pinned.match("100.89.0.42")     # tunnel pools inside 100.64.0.0/10
    assert pinned.match("10.87.4.10")      # home LANs, routed only via the hub
    assert pinned.match("192.168.86.5")
    assert pinned.match("172.20.1.1")
    assert not pinned.match("100.128.1.1")  # beyond the /10 boundary
    assert not pinned.match("8.8.8.8")      # public flows keep the default socket
    assert not pinned.match("192.0.2.10")


def test_interhome_legs_anchored_in_rtpengine():
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    media = (ROOT / "kamailio" / "media.cfg").read_text()
    assert "$avp(interhome) = 1" in invite
    assert "direction=internal direction=internal" in media
    branch = invite.split('# 2: landline -> on-net')[1].split("# 3:")[0]
    assert "$avp(interhome) = 1" in branch
    assert "route(MEDIA_DECIDE)" in branch and "route(MEDIA_OFFER)" in branch


def test_interhome_calls_prefer_the_home_pbx_trunk_flow():
    cfg = (ROOT / "kamailio" / "kamailio.cfg").read_text()
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    # The flow is learned only from a trusted PBX's TCP connection check, the
    # connection voip-stack 12.0 trusts as its static trunk.
    assert 'loadmodule "tcpops.so"' in cfg
    assert 'if (proto == TCP && is_method("OPTIONS")) {' in cfg
    assert cfg.index("route(TRUNK_FLOW_LEARN)") > cfg.index("if (allow_trusted()) {")
    # Only the landline (inter-home) branch picks it; relayed phone calls keep
    # the dispatcher connection so the PBX challenges them as accounts.
    branch = invite.split('# 2: landline -> on-net')[1].split("# 3:")[0]
    assert "route(TRUNK_FLOW_PICK)" in branch
    assert invite.count("route(TRUNK_FLOW_PICK)") == 1
    pick = invite.split("route[TRUNK_FLOW_PICK] {")[1].split("\n}\n")[0]
    assert 'tcp_conid_alive("$var(cid)")' in pick  # closed flow -> dispatcher
    assert "set_forward_no_connect();" in pick       # never dial the PBX's ephemeral port
    # In-dialog requests from the calling side follow the same flow.
    assert "route(TRUNK_FLOW_DIALOG);" in misc.split("route[WITHINDLG] {")[1].split("t_relay")[0]


def test_phone_relays_keep_the_signed_request_uri():
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    # voip-stack checks a phone's Digest uri against the Request-URI it
    # receives; rewriting the host to the PBX address makes every retry 401.
    phone_path = invite.split("# Public phone -> its home voip-stack")[1].split("\n}\n")[0]
    assert "route(DS_APPLY_ONNET);" in phone_path and "$ru =" not in phone_path
    other = misc.split("route[OTHER_RELAY] {")[1].split("\n}\n")[0]
    assert "route(DS_APPLY_ONNET);" in other and "$ru =" not in other


def test_phone_subscriptions_reach_the_pbx_and_keep_the_edge_in_the_dialog():
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    other = misc.split("route[OTHER_RELAY] {")[1].split("\n}\n")[0]
    # MWI targets the phone's own AOR, which is also in regcache; without the
    # self-address guard the edge relays the SUBSCRIBE back to the phone.
    assert '$rU == $fU && $rd == $fd' in other
    assert other.index("$rU == $fU") < other.index("route(REGCACHE_LOOKUP);")
    # NOTIFYs need the edge in the route set to reach a phone behind NAT/TLS.
    assert 'if (is_method("SUBSCRIBE")) {\n\t\trecord_route();' in other
    assert other.index("record_route();") < other.index("route(DS_APPLY_ONNET);")
    # voip-stack matches SUBSCRIBE/MESSAGE/PUBLISH to the account's REGISTER
    # flow, which REGISTER_RELAY sends as UDP from WGSOCK: these must match.
    tail = other.split("route(DS_APPLY_ONNET);")[1]
    assert '$du = "sip:" + $dd + ":" + $dp + ";transport=udp";' in tail
    assert "$fs = WGSOCK;" in tail and tail.index("$fs = WGSOCK;") < tail.index("t_relay()")


def test_home_to_phone_from_rewrite_spares_tenant_domains():
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    # An inter-home leg arrives with From already at the calling home's
    # tenant domain; rewriting to the callee tenant would misroute redial.
    assert 'if ($var(o_trusted) == 1 && !($fd =~ "TENANTSUFFIXRE$"))' in invite


def test_rtpe_flags_generate_rtcp_for_homer_stats():
    media = (ROOT / "kamailio" / "media.cfg").read_text()
    dockerfile = (ROOT / "Dockerfile.rtpengine").read_text()
    # generate-RTCP is kept on the base flags so real transcoding (mixed
    # codecs) gets measured and sent to Homer. The image must therefore
    # carry the codec module - it compiles only WITH_TRANSCODING. But no
    # call is forced onto the userspace codec path by these flags: plain
    # passthrough legs stay untouched.
    assert '$var(rtpe_flags) = "replace-origin replace-session-connection ICE=remove generate-RTCP";' in media
    assert '$sht(rtpcache=>$ci) = "replace-origin replace-session-connection ICE=remove generate-RTCP"' in media
    assert "force-transcoding" not in media
    assert 'DEB_BUILD_PROFILES="pkg.ngcp-rtpengine.nobcg729"' in dockerfile


def test_regcache_stores_per_binding_keys_and_a_latest_pointer():
    register = (ROOT / "kamailio" / "register.cfg").read_text()
    replies = (ROOT / "kamailio" / "replies.cfg").read_text()
    assert '$avp(reg_hp)' in register                      # ip:port captured
    assert '$avp(reg_aor) + "|" + $avp(reg_hp)' in replies  # binding key
    assert replies.count('$shtex(regcache=>') >= 2           # binding + pointer TTLs
    # unregister drops only its own binding; pointer only when it matches
    assert '$sht(regcache=>$var(bkey)) = $null;' in replies
    assert '$sht(regcache=>$avp(reg_aor)) == $avp(reg_flow)' in replies
    # wildcard flag comes from the request: the 200 lists remaining bindings
    assert '$avp(reg_star) = 1;' in register
    assert 'if ($avp(reg_star) == 1)' in replies
    assert 'if ($ct == "*")' not in replies
    # RFC 5626 instance replaces the same device's old binding
    assert '$avp(reg_instance) = $(ct{param.value,+sip.instance});' in register
    assert '$var(ikey) = $avp(reg_aor) + "#" + $avp(reg_instance);' in replies
    assert '$sht(regcache=>$var(oldb)) = $null;' in replies


def test_register_expires_parse_never_casts_a_missing_pvar():
    register = (ROOT / "kamailio" / "register.cfg").read_text()
    assert '(int)$(ct{param.value,expires})' not in register
    assert '$var(ctexp) = $(ct{param.value,expires});' in register


def test_regcache_delivery_forks_to_every_binding():
    cfg = (ROOT / "kamailio" / "kamailio.cfg").read_text()
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    # append_branch(uri, duri) is a corex export, not tm's, on Kamailio 6.1
    assert 'loadmodule "corex.so"' in cfg
    assert "route[REGCACHE_FORK]" in invite
    # corex append_branch() takes the current $du; the fork swaps it per
    # binding and restores the primary (the 2-arg form is (uri, q), not duri)
    fork = invite.split("route[REGCACHE_FORK]")[1].split("\n}\n")[0]
    assert "$var(bflow) = $sht(regcache=>$var(kk));" in fork  # expiry-aware
    assert "$du = $var(bflow);" in fork and "append_branch();" in fork
    assert "$du = $var(primary_du);" in fork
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


def test_pbx_bound_offers_force_plain_rtp():
    media = (ROOT / "kamailio" / "media.cfg").read_text()
    invite = (ROOT / "kamailio" / "invite.cfg").read_text()
    misc = (ROOT / "kamailio" / "misc.cfg").read_text()
    replies = (ROOT / "kamailio" / "replies.cfg").read_text()
    assert '$avp(to_pbx) == 1' in media and '" RTP/AVP"' in media
    assert '$var(pbxkey) = $ci + "|pbx"' in media
    assert '$sht(rtpcache=>$var(pbxkey))' in media
    # home->phone calls store the variant too: the phone's re-INVITE toward
    # the PBX must stay plain RTP even though the first offer faced a phone
    offer = media.split("route[MEDIA_OFFER]")[1].split("\n}\n")[0]
    assert '$avp(to_pbx) == 1 || $var(o_trusted) == 1' in offer
    # phone path selects the PBX destination before the media offer
    phone = invite.split("# Public phone -> its home voip-stack")[1].split("\n}\n")[0]
    assert phone.index("route(DS_APPLY_ONNET)") < phone.index("route(MEDIA_OFFER)")
    assert "$avp(to_pbx) = 1" in invite.split("route[DS_APPLY_ONNET]")[1]
    # re-INVITE toward the overlay uses the pbx variant when present
    assert "$var(pbxkey)" in misc and "$var(oflags)" in misc
    # answers keep base flags only: rtpengine re-encrypts toward the phone
    answer = replies.split("onreply_route[INVITE_REPLY]")[1].split("\n}\n")[0]
    assert "RTP/AVP" not in answer
