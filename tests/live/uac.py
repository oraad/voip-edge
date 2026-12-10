#!/usr/bin/env python3
"""uac.py — scripted UDP UAC for the edge lab (see TESTING.md).

Covers the client roles the edge talks to:
  register        REGISTER with digest resubmission (like a softphone)
  invite          INVITE through the edge (phone-originated)
  home-invite     INVITE as a home voip-stack trunk call (bound source IP)
  options-answer  (implicit) every client answers OPTIONS keepalives

Usage examples are in run-lab.sh. Prints RESULT=<code> on stdout; assertions
on what the fakes received happen via their log files.
"""
import argparse
import asyncio
import hashlib
import re
import uuid


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class UAC(asyncio.DatagramProtocol):
    def __init__(self, a):
        self.a = a
        self.queue = asyncio.Queue()
        self.done = None
        self.notify = None

    def connection_made(self, tr):
        self.tr = tr

    def datagram_received(self, data, addr):
        msg = data.decode(errors="replace")
        first = msg.split("\r\n", 1)[0]
        if first.startswith("SIP/2.0"):
            self.queue.put_nowait(msg)
        elif first.startswith("INVITE") and self.a.cmd == "listen":
            # auto-answer: 180 + 200 so the relaying edge can complete the call
            h = dict(l.split(": ", 1) for l in msg.split("\r\n")[1:] if ": " in l)
            cs, m = h.get("CSeq", "0 INVITE").split(" ", 1)
            to = h.get("To", "")
            if "tag=" not in to:
                to += ";tag=lab"
            vias = "\r\n".join(l for l in msg.split("\r\n") if l.lower().startswith("via:"))
            for code in ("180 Ringing", "200 OK"):
                self.tr.sendto((
                    f"SIP/2.0 {code}\r\n" + vias + f"\r\nFrom: {h.get('From','')}\r\n"
                    f"To: {to}\r\nCall-ID: {h.get('Call-ID','')}\r\nCSeq: {cs} {m}\r\n"
                    "Content-Length: 0\r\n\r\n").encode(), addr)
            # queue carries the real From so tests can assert rewrites
            self.queue.put_nowait("SIP/2.0 200 OK\r\nFrom: " + h.get("From", "") + "\r\n")
        elif first.startswith("NOTIFY"):
            h = dict(l.split(": ", 1) for l in msg.split("\r\n")[1:] if ": " in l)
            vias = "\r\n".join(l for l in msg.split("\r\n") if l.lower().startswith("via:"))
            self.tr.sendto((
                "SIP/2.0 200 OK\r\n" + vias + f"\r\nFrom: {h.get('From','')}\r\n"
                f"To: {h.get('To','')}\r\nCall-ID: {h.get('Call-ID','')}\r\nCSeq: {h.get('CSeq','')}\r\n"
                "Content-Length: 0\r\n\r\n").encode(), addr)
            self.notify = msg
        elif first.startswith("OPTIONS"):
            h = dict(l.split(": ", 1) for l in msg.split("\r\n")[1:] if ": " in l)
            m, cs = h.get("CSeq", "0 OPTIONS").split(" ", 1)
            to = h.get("To", "")
            if "tag=" not in to:
                to += ";tag=lab"
            vias = "\r\n".join(l for l in msg.split("\r\n") if l.lower().startswith("via:"))
            self.tr.sendto((
                "SIP/2.0 200 OK\r\n" + vias + f"\r\nFrom: {h.get('From','')}\r\n"
                f"To: {to}\r\nCall-ID: {h.get('Call-ID','')}\r\nCSeq: {cs} {m}\r\n"
                "Content-Length: 0\r\n\r\n").encode(), addr)

    async def next_reply(self, timeout=10):
        msg = await asyncio.wait_for(self.queue.get(), timeout)
        code = int(msg.split(" ")[1])
        return code, msg

    def base_headers(self, method, ruri, user, domain):
        a = self.a
        cid = f"{uuid.uuid4()}@lab"
        return (
            f"Via: SIP/2.0/UDP {a.bind}:{a.sport};branch=z9hG4bK{uuid.uuid4().hex[:8]};rport\r\n"
            f"From: <sip:{a.fromuser or a.user}@{a.fromhost or domain}>;tag={uuid.uuid4().hex[:8]}\r\n"
            f"To: <sip:{user}@{domain}>\r\n"
            f"Call-ID: {cid}\r\n"
            f"CSeq: {a.cseq} {method}\r\n"
            f"Max-Forwards: 10\r\n"
        )

    def build_register(self, auth=""):
        a = self.a
        if a.unregister_all:
            contact = "Contact: *\r\n"
        else:
            instance = f';+sip.instance="{a.instance}"' if a.instance else ""
            contact = f"Contact: <sip:{a.user}@{a.bind}:{a.sport};transport=udp>;expires={a.expires}{instance}\r\n"
        req = (f"REGISTER sip:{a.domain} SIP/2.0\r\n"
               + self.base_headers("REGISTER", f"sip:{a.domain}", a.user, a.domain)
               + contact + auth
               + f"Expires: {a.expires}\r\nContent-Length: 0\r\n\r\n")
        return req

    def build_invite(self, auth=""):
        a = self.a
        ruri = f"sip:{a.ruser}@{a.domain}"
        body = ""
        req = (f"INVITE {ruri} SIP/2.0\r\n"
               + self.base_headers("INVITE", ruri, a.touser or a.ruser, a.domain)
               + f"Contact: <sip:{a.user}@{a.bind}:{a.sport};transport=udp>\r\n"
               + auth
               + "Content-Length: 0\r\n\r\n")
        return req

    def digest_auth(self, challenge, method, uri):
        p = dict(re.findall(r'(\w+)="?([^",\s]+)"?',
                            re.search(r"WWW-Authenticate: (.*)\r\n", challenge, re.I).group(1)))
        a = self.a
        nonce = p["nonce"]
        cnonce = uuid.uuid4().hex[:16]
        nc = "00000001"
        ha1 = md5(f"{a.user}:{p['realm']}:{a.password}")
        ha2 = md5(f"{method}:{uri}")
        resp = md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        return (f'Authorization: Digest username="{a.user}", realm="{p["realm"]}",'
                f' nonce="{nonce}", uri="{uri}", response="{resp}", algorithm=MD5,'
                f' qop=auth, nc={nc}, cnonce="{cnonce}"\r\n')

    async def run(self):
        a = self.a
        dest = (a.edge.split(":")[0], int(a.edge.split(":")[1]))
        if a.cmd == "register":
            self.tr.sendto(self.build_register().encode(), dest)
            code, msg = await self.next_reply()
            if code == 401:
                a.cseq += 1
                auth = self.digest_auth(msg, "REGISTER", f"sip:{a.domain}")
                self.tr.sendto(self.build_register(auth).encode(), dest)
                code, msg = await self.next_reply()
            print(f"RESULT={code}")
        elif a.cmd == "subscribe":
            uri = f"sip:{a.ruser}@{a.domain}"
            sub = (f"SUBSCRIBE {uri} SIP/2.0\r\n"
                   + self.base_headers("SUBSCRIBE", uri, a.touser or a.ruser, a.domain)
                   + f"Contact: <sip:{a.user}@{a.bind}:{a.sport};transport=udp>\r\n"
                   "Event: message-summary\r\nAccept: application/simple-message-summary\r\n"
                   "Expires: 600\r\nContent-Length: 0\r\n\r\n")
            self.tr.sendto(sub.encode(), dest)
            code, _ = await self.final_reply()
            for _ in range(50):
                if self.notify:
                    break
                await asyncio.sleep(0.1)
            waiting = re.search(r"Messages-Waiting:\s*(\w+)", self.notify or "")
            print(f"NOTIFY={'received' if self.notify else 'none'} WAITING={waiting.group(1) if waiting else '-'}")
            print(f"RESULT={code}")
        elif a.cmd == "listen":
            # phone side: registered already; wait for an INVITE down the flow
            code, msg = await self.next_reply(8)
            m = re.search(r"^From:\s*(.+?)\s*$", msg, re.I | re.M)
            print(f"RECEIVED=INVITE FROM={m.group(1) if m else '-'} RESULT={code}")
        else:
            request = self.build_invite()
            self.tr.sendto(request.encode(), dest)
            final, msg = await self.final_reply()
            if final == 401 and a.auth:
                self.send_ack(request, msg, dest)
                a.cseq += 1
                auth = self.digest_auth(msg, "INVITE", f"sip:{a.ruser}@{a.domain}")
                request = self.build_invite(auth)
                self.tr.sendto(request.encode(), dest)
                final, msg = await self.final_reply()
            if final == 200 and a.bye:
                self.send_ack(request, msg, dest)
                bye = self.in_dialog(request, msg, "BYE", a.cseq + 1)
                self.tr.sendto(bye.encode(), dest)
                code, _ = await self.final_reply()
                print(f"BYE={code}")
            print(f"RESULT={final}")
        self.tr.close()

    async def final_reply(self):
        final = None
        msg = ""
        while final is None or final < 200:
            final, msg = await self.next_reply()
        return final, msg

    @staticmethod
    def _header(msg, name):
        m = re.search(rf"^{name}:\s*(.+?)\s*$", msg, re.I | re.M)
        return m.group(1) if m else ""

    def send_ack(self, request, response, dest):
        """ACK a final response: end-to-end for 2xx, same branch otherwise."""
        code = int(response.split(" ")[1])
        if code >= 300:
            via = self._header(request, "Via")
            to = self._header(response, "To")
            ruri = request.split(" ")[1]
            cseq = self._header(request, "CSeq").split(" ")[0]
            ack = (f"ACK {ruri} SIP/2.0\r\nVia: {via}\r\n"
                   f"From: {self._header(request, 'From')}\r\nTo: {to}\r\n"
                   f"Call-ID: {self._header(request, 'Call-ID')}\r\nCSeq: {cseq} ACK\r\n"
                   "Max-Forwards: 10\r\nContent-Length: 0\r\n\r\n")
        else:
            ack = self.in_dialog(request, response, "ACK",
                                 int(self._header(request, "CSeq").split(" ")[0]))
        self.tr.sendto(ack.encode(), dest)

    def in_dialog(self, request, response, method, cseq):
        """Build an in-dialog request that follows the response's route set."""
        a = self.a
        contact = re.search(r"<([^>]+)>", self._header(response, "Contact") or "<sip:x>").group(1)
        routes = [line.split(":", 1)[1].strip() for line in response.split("\r\n")
                  if line.lower().startswith("record-route:")]
        # RFC 3261 12.1.2: the UAC route set is the Record-Route list reversed.
        route_hdrs = "".join(f"Route: {r}\r\n" for r in reversed(routes))
        return (f"{method} {contact} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {a.bind}:{a.sport};branch=z9hG4bK{uuid.uuid4().hex[:8]};rport\r\n"
                f"From: {self._header(request, 'From')}\r\n"
                f"To: {self._header(response, 'To')}\r\n"
                f"Call-ID: {self._header(request, 'Call-ID')}\r\n"
                f"CSeq: {cseq} {method}\r\n" + route_hdrs +
                "Max-Forwards: 10\r\nContent-Length: 0\r\n\r\n")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cmd", choices=["register", "invite", "listen", "subscribe"], required=True)
    ap.add_argument("--edge", default="127.0.0.1:5060")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="source address (use a 127.0.0.x alias to impersonate a home)")
    ap.add_argument("--sport", type=int, default=0)
    ap.add_argument("--user", default="alice")       # account user (auth user)
    ap.add_argument("--password", default="secret1")
    ap.add_argument("--domain", default="home1.test")
    ap.add_argument("--ruser", default="bob")        # R-URI user for invites
    ap.add_argument("--touser", default="")
    ap.add_argument("--fromuser", default="")
    ap.add_argument("--fromhost", default="")      # override From URI host (default: domain)
    ap.add_argument("--expires", type=int, default=600)
    ap.add_argument("--cseq", type=int, default=1)
    ap.add_argument("--auth", action="store_true",
                    help="answer a 401 on INVITE with digest credentials")
    ap.add_argument("--bye", action="store_true",
                    help="after a 200 to INVITE, ACK and send BYE along the route set")
    ap.add_argument("--unregister-all", action="store_true",
                    help="REGISTER with Contact: * and Expires: 0 (remove all bindings)")
    ap.add_argument("--instance", default="",
                    help="+sip.instance URN for the Contact (RFC 5626 device id)")
    a = ap.parse_args()
    if a.unregister_all:
        a.expires = 0
    loop = asyncio.get_running_loop()
    tr, proto = await loop.create_datagram_endpoint(lambda: UAC(a), local_addr=(a.bind, a.sport))
    proto.tr = tr
    try:
        await proto.run()
    except asyncio.TimeoutError:
        print("RESULT=TIMEOUT")


if __name__ == "__main__":
    asyncio.run(main())
