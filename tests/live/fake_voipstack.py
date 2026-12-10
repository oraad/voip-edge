#!/usr/bin/env python3
"""fake_voipstack.py — minimal asyncio stand-in for a home voip-stack / PSTN GW.

Simulates the server side the edge lab tests against (see TESTING.md):
  * REGISTER digest challenge with the fixed voip_stack realm, MD5 verify,
    200 OK echoing Contact (like sip_registrar.py);
  * OPTIONS -> 200 (dispatcher keepalive);
  * INVITE  -> 180 + 200 (--fail CODE returns CODE instead, for failover tests)
  * ACK / BYE / CANCEL handled; BYE -> 200
Everything noteworthy is appended to a log file as key=value lines that
the live tests assert on.

Optional voip-stack 12.0 trunk model:
  --tcp                 also listen on TCP at --bind:--port (the PBX listener)
  --trunk-flow H:P      open a TCP connection to the edge from --flow-bind and
                        send OPTIONS on it every --options-interval seconds,
                        like a static TCP trunk's connection check; requests the
                        edge sends back down it are logged with conn=flow
  --challenge-untrusted INVITEs that do not arrive on the trunk flow must carry
                        digest credentials for --user (else 401), modelling an
                        Edge trunk whose trusted address is a placeholder

Usage:
  fake_voipstack.py --bind 127.0.0.1 --port 5190 --log /tmp/fake1.log
                    [--user alice --password secret1] [--fail 480]
"""
import argparse
import asyncio
import hashlib
import os
import re
import uuid

REALM = "voip_stack"     # fixed realm, like custom_components/voip_stack


def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def hdrs(msg: str) -> dict:
    out = {}
    for line in msg.split("\r\n")[1:]:
        if ": " in line:
            k, v = line.split(": ", 1)
            out.setdefault(k.lower(), v)
    for line in msg.split("\r\n")[1:]:  # compact forms
        if line.startswith("f:"):
            out["from"] = line[2:].strip()
        if line.startswith("t:"):
            out["to"] = line[2:].strip()
    return out


def all_hdrs(msg: str, name: str) -> list:
    prefix = name.lower() + ":"
    return [line.split(":", 1)[1].strip() for line in msg.split("\r\n")[1:]
            if line.lower().startswith(prefix)]


def user_of(uri_hdr: str) -> str:
    m = re.search(r"sip:([^@;>]+)", uri_hdr)
    return m.group(1) if m else ""


class Fake:
    def __init__(self, a):
        self.a = a
        self.log = open(a.log, "a", buffering=1)
        self.nonce = "labnonce1234"
        self.reg_flows = {}      # user -> (ip, port, conn) of its REGISTER
        self.bindings = {}       # user -> {contact_uri: expires}, like voip-stack
        self.flow_send = None    # set while the trunk flow is up
        self.flow_local = None

    def rec(self, **kv):
        self.log.write(" ".join(f"{k}={v}" for k, v in kv.items()) + "\n")

    def reply(self, send, msg, code, reason, extra="", conn="udp"):
        h = hdrs(msg)
        top = msg.split("\r\n", 1)[0]
        cseq, method = h.get("cseq", "0 X").split(" ", 1)
        to = h.get("to", "")
        if code >= 200 and "tag=" not in to:
            to += f";tag={os.getpid()}fake"
        routes = ""
        if method.upper() == "INVITE" and 100 < code < 300:
            # dialog-forming responses echo the Record-Route set
            routes = "".join(f"Record-Route: {rr}\r\n" for rr in all_hdrs(msg, "record-route"))
        resp = (
            f"SIP/2.0 {code} {reason}\r\n"
            f"Via: {self.viasep(msg)}\r\n"
            f"From: {h.get('from','')}\r\n"
            f"To: {to}\r\n"
            f"Call-ID: {h.get('call-id','')}\r\n"
            f"CSeq: {cseq} {method.upper()}\r\n"
            + routes + extra +
            "Content-Length: 0\r\n\r\n"
        )
        send(resp.encode())
        self.rec(event="reply", code=code, conn=conn,
                 ruri=top.split(" ")[1] if top.startswith(tuple("INVR")) else "-")

    def viasep(self, msg):
        # echo ALL via headers verbatim (proxy chains)
        vias = [l[5:].strip() for l in msg.split("\r\n") if l.lower().startswith("via:")]
        return "\r\nVia: ".join(vias)

    def handle(self, msg, send, conn, peer):
        first = msg.split("\r\n", 1)[0]
        a = self.a
        if first.startswith("REGISTER"):
            h = hdrs(msg)
            auth = h.get("authorization", "")
            if not auth:
                self.reply(send, msg, 401, "Unauthorized",
                           f'WWW-Authenticate: Digest realm="{REALM}", nonce="{self.nonce}", algorithm=MD5, qop="auth"\r\n',
                           conn=conn)
                self.rec(event="register", result="challenge")
                return
            if self.check_digest(h, "REGISTER"):
                # voip-stack identifies later SUBSCRIBE/MESSAGE/PUBLISH by the
                # exact flow (address, port, transport) that registered.
                user = user_of(h.get("to", ""))
                self.reg_flows[user] = (peer[0], peer[1], conn)
                # Like sip_registrar.py: the 200 lists the bindings that
                # REMAIN, not the request's Contact. A wildcard unregister
                # leaves none, so the reply carries no Contact at all.
                contact = h.get("contact", "").strip()
                expires = int(h.get("expires", "600") or 600)
                m = re.search(r"expires=(\d+)", contact)
                if m:
                    expires = int(m.group(1))
                book = self.bindings.setdefault(user, {})
                uri_m = re.search(r"<([^>]+)>", contact)
                uri = uri_m.group(1) if uri_m else contact.split(";")[0]
                if contact == "*":
                    book.clear()
                elif expires > 0:
                    book[uri] = expires
                else:
                    book.pop(uri, None)
                extra = "".join(
                    f"Contact: <{u}>;expires={e}\r\n" for u, e in book.items()
                )
                self.reply(send, msg, 200, "OK", extra, conn=conn)
                self.rec(event="register", result="ok", user=user)
            else:
                self.reply(send, msg, 403, "Forbidden", conn=conn)
                self.rec(event="register", result="baddigest")
        elif first.startswith("OPTIONS"):
            self.reply(send, msg, 200, "Keepalive OK", conn=conn)
        elif first.startswith("INVITE"):
            ruri = first.split(" ")[1]
            h = hdrs(msg)
            auth = "-"
            if h.get("authorization"):
                auth = user_of("sip:" + dict(re.findall(r'(\w+)="?([^",\s]+)"?', h["authorization"])).get("username", "-") + "@x")
                if not self.check_digest(h, "INVITE", request_uri=ruri):
                    auth = "bad"
            self.rec(event="invite",
                     ruri=user_of(ruri),
                     fromuser=user_of(h.get("from", "")),
                     pai=h.get("p-asserted-identity", "-").strip(),
                     rpid="yes" if "remote-party-id" in h else "-",
                     src=f"{peer[0]}:{peer[1]}",
                     conn=conn,
                     auth=auth)
            if a.challenge_untrusted and conn != "flow" and auth in ("-", "bad"):
                self.reply(send, msg, 401, "Unauthorized",
                           f'WWW-Authenticate: Digest realm="{REALM}", nonce="{self.nonce}", algorithm=MD5, qop="auth"\r\n',
                           conn=conn)
                return
            if a.fail:
                self.reply(send, msg, a.fail, "Forced Failure", conn=conn)
                return
            transport = "udp" if conn == "udp" else "tcp"
            contact = f"Contact: <sip:{user_of(ruri) or 'pbx'}@{a.bind}:{a.port};transport={transport}>\r\n"
            self.reply(send, msg, 180, "Ringing", contact, conn=conn)
            self.reply(send, msg, 200, "OK", contact, conn=conn)
        elif first.startswith("SUBSCRIBE"):
            routes = all_hdrs(msg, "record-route")
            subscriber = user_of(hdrs(msg).get("from", ""))
            same_flow = self.reg_flows.get(subscriber) == (peer[0], peer[1], conn)
            self.rec(event="subscribe", conn=conn, rr="yes" if routes else "no",
                     ruri=user_of(first.split(" ")[1]), flow="registered" if same_flow else "other")
            if not same_flow:
                self.reply(send, msg, 403, "Forbidden", conn=conn)
                return
            self.reply(send, msg, 200, "OK", "Expires: 600\r\n" + "".join(
                f"Record-Route: {rr}\r\n" for rr in routes) + f"Contact: <sip:pbx@{a.bind}:{a.port}>\r\n", conn=conn)
            # A home PBX cannot reach a phone behind NAT/TLS directly: it can
            # only notify along the route set the edge recorded, from its
            # trusted address (the trunk flow).
            if routes and self.flow_send is not None:
                self.flow_send(self.notify_for(msg, routes))
                self.rec(event="notify", sent="via-route")
            else:
                self.rec(event="notify", sent="impossible")
        elif first.startswith("ACK"):
            self.rec(event="ack", conn=conn, src=f"{peer[0]}:{peer[1]}")
        elif first.startswith("BYE"):
            self.rec(event="bye", conn=conn, src=f"{peer[0]}:{peer[1]}")
            self.reply(send, msg, 200, "OK", conn=conn)
        elif first.startswith("CANCEL"):
            self.reply(send, msg, 200, "OK", conn=conn)
        elif first.startswith("SIP/2.0"):
            pass

    def notify_for(self, subscribe, routes):
        h = hdrs(subscribe)
        contact = re.search(r"<([^>]+)>", h.get("contact", "")).group(1)
        body = "Messages-Waiting: yes\r\nVoice-Message: 1/0\r\n"
        local = self.flow_local
        return (f"NOTIFY {contact} SIP/2.0\r\n"
                f"Via: SIP/2.0/TCP {local[0]}:{local[1]};branch=z9hG4bK{uuid.uuid4().hex[:10]};rport\r\n"
                + "".join(f"Route: {rr}\r\n" for rr in routes) +
                f"From: {h.get('to', '')};tag={os.getpid()}fake\r\nTo: {h.get('from', '')}\r\n"
                f"Call-ID: {h.get('call-id', '')}\r\nCSeq: 1 NOTIFY\r\nMax-Forwards: 70\r\n"
                f"Contact: <sip:pbx@{self.a.bind}:{self.a.port}>\r\n"
                "Event: message-summary\r\nSubscription-State: active;expires=600\r\n"
                f"Content-Type: application/simple-message-summary\r\nContent-Length: {len(body)}\r\n\r\n{body}"
                ).encode()

    def check_digest(self, h, method, request_uri=None):
        a = self.a
        p = dict(re.findall(r'(\w+)="?([^",\s]+)"?', h.get("authorization", "")))
        if p.get("username") != a.user:
            return False
        # Like voip-stack's registrar: the signed digest URI must be the
        # Request-URI the PBX received (only an omitted default port may differ).
        if request_uri is not None and not self.digest_uri_matches(p.get("uri", ""), request_uri):
            return False
        ha1 = md5(f"{p['username']}:{REALM}:{a.password}")
        ha2 = md5(f"{method}:{p.get('uri','')}")
        nc = p.get("nc", "")
        cnonce = p.get("cnonce", "")
        if nc and cnonce:
            expect = md5(f"{ha1}:{p.get('nonce')}:{nc}:{cnonce}:auth:{ha2}")
        else:
            expect = md5(f"{ha1}:{p.get('nonce')}:{ha2}")
        return expect == p.get("response")

    @staticmethod
    def digest_uri_matches(signed, request_uri):
        if signed == request_uri:
            return True
        pattern = r"^sip:([^@]+)@([^:;>]+)(?::(\d+))?(;.*)?$"
        s, r = re.match(pattern, signed), re.match(pattern, request_uri)
        if not s or not r:
            return False
        ports = {s.group(3), r.group(3)}
        return (s.group(1) == r.group(1) and s.group(2).lower() == r.group(2).lower()
                and (s.group(4) or "") == (r.group(4) or "") and None in ports and ports <= {None, "5060"})


class UdpSide(asyncio.DatagramProtocol):
    def __init__(self, fake):
        self.fake = fake

    def connection_made(self, tr):
        self.tr = tr

    def datagram_received(self, data, addr):
        self.fake.handle(data.decode(errors="replace"),
                         lambda raw: self.tr.sendto(raw, addr), "udp", addr)


async def read_messages(reader):
    """Yield complete SIP messages from a TCP stream (Content-Length framing)."""
    buffer = b""
    while True:
        chunk = await reader.read(65536)
        if not chunk:
            return
        buffer += chunk
        while True:
            buffer = buffer.lstrip(b"\r\n")
            end = buffer.find(b"\r\n\r\n")
            if end < 0:
                break
            head = buffer[:end].decode(errors="replace")
            m = re.search(r"^(?:Content-Length|l):\s*(\d+)", head, re.I | re.M)
            length = int(m.group(1)) if m else 0
            total = end + 4 + length
            if len(buffer) < total:
                break
            yield buffer[:total].decode(errors="replace")
            buffer = buffer[total:]


async def serve_tcp(fake, reader, writer):
    peer = writer.get_extra_info("peername")[:2]

    def send(raw):
        writer.write(raw)

    async for msg in read_messages(reader):
        fake.handle(msg, send, "listener", peer)


async def trunk_flow(fake, a):
    """Model the static TCP trunk: one persistent connection with OPTIONS."""
    host, port = a.trunk_flow.split(":")
    reader, writer = await asyncio.open_connection(host, int(port), local_addr=(a.flow_bind, 0))
    local = writer.get_extra_info("sockname")
    fake.rec(event="flow", state="up", local=f"{local[0]}:{local[1]}")
    peer = writer.get_extra_info("peername")[:2]

    def send(raw):
        writer.write(raw)

    fake.flow_send, fake.flow_local = send, local

    async def pinger():
        cseq = 0
        call_id = f"{uuid.uuid4()}@lab"
        tag = uuid.uuid4().hex[:8]
        while True:
            cseq += 1
            writer.write((
                f"OPTIONS sip:{host}:{port};transport=tcp SIP/2.0\r\n"
                f"Via: SIP/2.0/TCP {local[0]}:{local[1]};branch=z9hG4bK{uuid.uuid4().hex[:10]};rport\r\n"
                f"From: <sip:pbx@{local[0]}>;tag={tag}\r\n"
                f"To: <sip:{host}>\r\n"
                f"Call-ID: {call_id}\r\n"
                f"CSeq: {cseq} OPTIONS\r\n"
                "Max-Forwards: 70\r\n"
                "Content-Length: 0\r\n\r\n").encode())
            await writer.drain()
            await asyncio.sleep(a.options_interval)

    task = asyncio.create_task(pinger())
    try:
        async for msg in read_messages(reader):
            if not msg.startswith("SIP/2.0"):
                fake.handle(msg, send, "flow", peer)
    finally:
        task.cancel()
        fake.flow_send = None
        fake.rec(event="flow", state="down")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--user", default="alice")
    ap.add_argument("--password", default="secret1")
    ap.add_argument("--fail", type=int, default=0)
    ap.add_argument("--tcp", action="store_true")
    ap.add_argument("--trunk-flow", default="")
    ap.add_argument("--flow-bind", default="127.0.0.11")
    ap.add_argument("--options-interval", type=float, default=1.0)
    ap.add_argument("--challenge-untrusted", action="store_true")
    a = ap.parse_args()
    fake = Fake(a)
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(
        lambda: UdpSide(fake), local_addr=(a.bind, a.port))
    if a.tcp:
        await asyncio.start_server(lambda r, w: serve_tcp(fake, r, w), a.bind, a.port)
    print(f"fake_voipstack listening on {a.bind}:{a.port} log={a.log}")
    if a.trunk_flow:
        while True:
            try:
                await trunk_flow(fake, a)
            except OSError as err:
                fake.rec(event="flow", state="error", reason=type(err).__name__)
            await asyncio.sleep(0.5)
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
