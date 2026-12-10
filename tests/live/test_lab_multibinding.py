"""Live journey: several clients registered under one AOR.

One account is used from multiple devices (e.g. Linphone plus a push-proxy
softphone).  The edge must keep every binding, accept requests from any of
them, deliver incoming INVITEs to all of them, and let each client
unregister only itself.

Run with ``./tests/live/run-live.sh`` (marker ``live``).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from console.rpc import UnixDatagramRPC

from tests.live import lab

DOMAIN = "sip.alpha.home.example.net"
BETA = "sip.beta.home.example.net"
BIND = "127.0.0.21"
PORT1 = 5341
PORT2 = 5342
PUBLIC_EDGE = f"{lab.EDGE_HOSTS[0]}:{lab.EDGE_PORT}"
WG_EDGE = f"{lab.EDGE_HOSTS[1]}:{lab.EDGE_PORT}"
TRUSTED_SOURCE = "127.0.0.11"  # trusted row for alpha in seed-test.sql

_MISSING = lab.missing_requirements()
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(_MISSING is not None, reason=_MISSING or "live lab unavailable"),
]


def _register(repo: Path, port: int, *, expires: int = 600, cseq: int = 1,
              extra: tuple[str, ...] = (), user: str = "alice",
              domain: str = DOMAIN) -> dict[str, str]:
    return lab.uac_fields(
        repo, "--cmd", "register", "--user", user, "--password", "secret1",
        "--domain", domain, "--bind", BIND, "--sport", str(port),
        "--expires", str(expires), "--cseq", str(cseq), *extra,
    )


def _wait_no_keys(rpc, prefix: str, *, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        flat = lab.regcache(rpc)
        if not [key for key in flat if key.startswith(prefix)]:
            return
        time.sleep(0.2)
    raise AssertionError(f"regcache keys under {prefix!r} survived: {sorted(lab.regcache(rpc))}")


@contextmanager
def _edge():
    busy = lab.busy_edge_ports()
    if busy:
        pytest.skip("SIP edge port busy: " + ", ".join(busy))
    repo = lab.edge_repo()
    work = Path(tempfile.mkdtemp(prefix="voip-multibinding-live-"))
    kam = fake = None
    try:
        database = lab.seed_database(repo, work)
        port = lab.free_udp_port(5190)
        if port != 5190:
            lab.set_dispatcher_destination(
                database, 11, f"sip:127.0.0.1:{port};transport=udp"
            )
        sock = work / "console_rpc.sock"
        # CACHEGRACE=0: expiry tests need bindings to die at their Expires,
        # not 60s later (the production grace keeps flows briefly usable).
        # HTTIMER=1: sweep expired cells every second, not every 20s.
        kam = lab.start_kamailio(repo, work, database, sock,
                                 extra_defs=("CACHEGRACE=0", "HTTIMER=1"))
        fake = lab.start_fake(repo, work / "home1.log", port)
        yield repo, UnixDatagramRPC(str(sock), timeout_ms=5000), work, database
    except BaseException:
        if kam is not None:
            print("---- kamailio.log (tail) ----")
            print(lab.tail(kam.log, 80))
        if fake is not None:
            print("---- home1 fake log (tail) ----")
            print(lab.tail(fake.log, 80))
            print(lab.tail(fake.output))
        raise
    finally:
        if fake is not None:
            lab.stop_fake(fake)
        if kam is not None:
            lab.stop_kamailio(kam)
        shutil.rmtree(work, ignore_errors=True)


def _invite(repo: Path, port: int, *, ruser: str = "bob", cseq: int = 1) -> dict[str, str]:
    return lab.uac_fields(
        repo, "--cmd", "invite", "--edge", PUBLIC_EDGE, "--bind", BIND,
        "--sport", str(port), "--domain", DOMAIN, "--user", "alice",
        "--password", "secret1", "--ruser", ruser, "--auth", "--cseq", str(cseq),
    )


def test_invite_from_any_binding_passes_and_unregistered_source_403s():
    with _edge() as (repo, rpc, work, database):
        p1 = lab.free_udp_port(PORT1, host=BIND)
        p2 = lab.free_udp_port(PORT2, host=BIND)
        b1 = f"alice@{DOMAIN}|{BIND}:{p1}"

        assert _register(repo, p1)["RESULT"] == "200"
        assert _register(repo, p2, cseq=2)["RESULT"] == "200"
        lab.wait_regcache(rpc, f"alice@{DOMAIN}|{BIND}:{p2}", present=True)

        # both registered endpoints may originate calls
        assert _invite(repo, p1)["RESULT"] == "200"
        assert _invite(repo, p2, cseq=2)["RESULT"] == "200"

        # an unregistered source is rejected, the other binding keeps working
        assert _register(repo, p1, expires=0, cseq=3)["RESULT"] == "200"
        lab.wait_regcache(rpc, b1, present=False)
        assert _invite(repo, p1, cseq=4)["RESULT"] == "403"
        assert _invite(repo, p2, cseq=5)["RESULT"] == "200"


def _home_invite(repo: Path, ruser: str = "alice") -> dict[str, str]:
    return lab.uac_fields(
        repo, "--cmd", "invite", "--edge", WG_EDGE, "--bind", TRUSTED_SOURCE,
        "--domain", DOMAIN, "--user", "201", "--ruser", ruser,
    )


def _listen(repo: Path, port: int) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(lab.LOCAL_ASSETS / "uac.py"),
         "--cmd", "listen", "--bind", BIND, "--sport", str(port),
         "--domain", DOMAIN],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )


def _drain(proc: subprocess.Popen, timeout: float = 12.0) -> str:
    try:
        return proc.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.communicate()[0]


def test_incoming_invite_forks_to_all_bindings():
    with _edge() as (repo, rpc, work, database):
        p1 = lab.free_udp_port(PORT1, host=BIND)
        p2 = lab.free_udp_port(PORT2, host=BIND)
        assert _register(repo, p1)["RESULT"] == "200"
        assert _register(repo, p2, cseq=2)["RESULT"] == "200"
        lab.wait_regcache(rpc, f"alice@{DOMAIN}|{BIND}:{p2}", present=True)

        l1, l2 = _listen(repo, p1), _listen(repo, p2)
        try:
            time.sleep(0.5)  # let both listeners bind
            result = _home_invite(repo)
            assert result["RESULT"] == "200", result
            out1, out2 = _drain(l1), _drain(l2)
            assert "RECEIVED=INVITE" in out1, out1
            assert "RECEIVED=INVITE" in out2, out2
        finally:
            for proc in (l1, l2):
                if proc.poll() is None:
                    proc.kill()


def test_expired_binding_is_not_forked():
    with _edge() as (repo, rpc, work, database):
        p1 = lab.free_udp_port(PORT1, host=BIND)
        p2 = lab.free_udp_port(PORT2, host=BIND)
        assert _register(repo, p1, expires=2)["RESULT"] == "200"
        assert _register(repo, p2, cseq=2)["RESULT"] == "200"
        lab.wait_regcache(rpc, f"alice@{DOMAIN}|{BIND}:{p1}", present=False)

        l1, l2 = _listen(repo, p1), _listen(repo, p2)
        try:
            time.sleep(0.5)
            result = _home_invite(repo)
            assert result["RESULT"] == "200", result
            out1, out2 = _drain(l1), _drain(l2)
            assert "RECEIVED=INVITE" not in out1, out1
            assert "RESULT=TIMEOUT" in out1, out1
            assert "RECEIVED=INVITE" in out2, out2
        finally:
            for proc in (l1, l2):
                if proc.poll() is None:
                    proc.kill()


def test_pointer_drop_falls_back_to_live_binding():
    with _edge() as (repo, rpc, work, database):
        p1 = lab.free_udp_port(PORT1, host=BIND)
        p2 = lab.free_udp_port(PORT2, host=BIND)
        assert _register(repo, p1)["RESULT"] == "200"
        assert _register(repo, p2, cseq=2)["RESULT"] == "200"
        lab.wait_regcache(rpc, f"alice@{DOMAIN}|{BIND}:{p2}", present=True)
        # unregister the latest client: the pointer goes, binding 1 lives
        assert _register(repo, p2, expires=0, cseq=3)["RESULT"] == "200"
        flat = lab.wait_regcache(rpc, f"alice@{DOMAIN}", present=False)
        assert f"alice@{DOMAIN}|{BIND}:{p1}" in flat, sorted(flat)

        l1 = _listen(repo, p1)
        try:
            time.sleep(0.5)
            result = _home_invite(repo)
            assert result["RESULT"] == "200", result
            out1 = _drain(l1)
            assert "RECEIVED=INVITE" in out1, out1
        finally:
            if l1.poll() is None:
                l1.kill()


def test_reregister_from_new_address_replaces_same_instance_binding():
    with _edge() as (repo, rpc, work, database):
        p1 = lab.free_udp_port(PORT1, host=BIND)
        p2 = lab.free_udp_port(PORT2, host=BIND)
        b1 = f"alice@{DOMAIN}|{BIND}:{p1}"
        b2 = f"alice@{DOMAIN}|{BIND}:{p2}"
        inst1 = "<urn:uuid:lab-device-1>"

        assert _register(repo, p1, extra=("--instance", inst1))["RESULT"] == "200"
        lab.wait_regcache(rpc, b1, present=True)
        # same device, new address: the old binding must not stay trusted
        assert _register(repo, p2, cseq=2, extra=("--instance", inst1))["RESULT"] == "200"
        flat = lab.wait_regcache(rpc, b1, present=False)
        assert b2 in flat, sorted(flat)
        assert _invite(repo, p1, cseq=3)["RESULT"] == "403"
        assert _invite(repo, p2, cseq=4)["RESULT"] == "200"

        # a different device on the same account keeps its own binding
        p3 = lab.free_udp_port(PORT2 + 1, host=BIND)
        assert _register(repo, p3, cseq=5,
                         extra=("--instance", "<urn:uuid:lab-device-2>"))["RESULT"] == "200"
        flat = lab.wait_regcache(rpc, f"alice@{DOMAIN}|{BIND}:{p3}", present=True)
        assert b2 in flat, sorted(flat)


def test_two_bindings_coexist_and_unregister_is_per_client():
    with _edge() as (repo, rpc, work, database):
        p1 = lab.free_udp_port(PORT1, host=BIND)
        p2 = lab.free_udp_port(PORT2, host=BIND)
        b1 = f"alice@{DOMAIN}|{BIND}:{p1}"
        b2 = f"alice@{DOMAIN}|{BIND}:{p2}"

        assert _register(repo, p1)["RESULT"] == "200"
        assert _register(repo, p2, cseq=2)["RESULT"] == "200"
        flat = lab.wait_regcache(rpc, b2, present=True)
        assert b1 in flat, sorted(flat)
        assert flat[f"alice@{DOMAIN}"]["value"].endswith(f":{p2};transport=udp")

        # unregister from port 1 removes only that binding
        assert _register(repo, p1, expires=0, cseq=3)["RESULT"] == "200"
        flat = lab.wait_regcache(rpc, b1, present=False)
        assert b2 in flat, sorted(flat)
        assert f"alice@{DOMAIN}" in flat, sorted(flat)

        # Contact: * removes every binding of the AOR, other accounts live
        pb = lab.free_udp_port(5343, host=BIND)
        port_b = lab.free_udp_port(5191)
        if port_b != 5191:
            lab.set_dispatcher_destination(
                database, 12, f"sip:127.0.0.1:{port_b};transport=udp"
            )
            rpc.call("dispatcher.reload")
        fake_b = lab.start_fake(repo, work / "home2.log", port_b, user="bob")
        try:
            assert _register(repo, pb, user="bob", domain=BETA)["RESULT"] == "200"
            bob_key = f"bob@{BETA}|{BIND}:{pb}"
            lab.wait_regcache(rpc, bob_key, present=True)

            assert _register(repo, p1, cseq=4)["RESULT"] == "200"
            assert _register(repo, p2, cseq=5)["RESULT"] == "200"
            lab.wait_regcache(rpc, b2, present=True)
            assert _register(repo, p1, cseq=6, extra=("--unregister-all",))["RESULT"] == "200"
            _wait_no_keys(rpc, f"alice@{DOMAIN}")
            flat = lab.regcache(rpc)
            assert bob_key in flat, sorted(flat)
        finally:
            lab.stop_fake(fake_b)
