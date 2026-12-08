"""Live journey: inter-home calls ride the home PBX's own trunk connection.

voip-stack 12.0 trusts requests that arrive on a static TCP trunk's own
connection (the one carrying its connection-check OPTIONS) as that trunk,
without an IP allowlist.  The edge therefore sends inter-home calls, and every
in-dialog request toward that home, down the connection the home opened.
Calls relayed for a registered remote phone keep using the dispatcher
connection, where the PBX challenges them and the phone authenticates as its
own account.

Run with ``./tests/live/run-live.sh`` (marker ``live``).
"""
from __future__ import annotations

import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from console.rpc import UnixDatagramRPC

from tests.live import lab

ALPHA = "sip.alpha.home.example.net"
BETA = "sip.beta.home.example.net"
ALPHA_ONNET_SET = 11
ALPHA_LANDLINE = "01111111"
ALPHA_PBX_HOST = "127.0.0.31"     # alpha PBX listener (dispatcher set 11)
ALPHA_PBX_SOURCE = "127.0.0.11"   # trusted row for alpha
BETA_PBX_SOURCE = "127.0.0.12"    # trusted row for beta
WG_EDGE = f"{lab.EDGE_HOSTS[1]}:{lab.EDGE_PORT}"
PUBLIC_EDGE = f"{lab.EDGE_HOSTS[0]}:{lab.EDGE_PORT}"
PHONE_BIND = "127.0.0.21"
PHONE_PORT = 5321

_MISSING = lab.missing_requirements()
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(_MISSING is not None, reason=_MISSING or "live lab unavailable"),
]


def _events(fake: lab.FakeLab, event: str) -> list[dict[str, str]]:
    rows = []
    for line in fake.log.read_text(errors="replace").splitlines():
        fields = dict(token.split("=", 1) for token in line.split() if "=" in token)
        if fields.get("event") == event:
            rows.append(fields)
    return rows


def _wait_for(predicate, *, timeout: float = 8.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


class _Lab:
    """A live edge plus the alpha PBX fake, which a test may restart."""

    def __init__(self, repo: Path, work: Path, port: int, kam: lab.KamailioLab, rpc):
        self.repo, self.work, self.port, self.kam, self.rpc = repo, work, port, kam, rpc
        self.fake: lab.FakeLab | None = None
        self.generation = 0

    def start_pbx(self, *fake_args: str) -> lab.FakeLab:
        if self.fake is not None:
            lab.stop_fake(self.fake)
        self.generation += 1
        self.fake = lab.start_fake(
            self.repo, self.work / f"alpha{self.generation}.log", self.port,
            extra=("--bind", ALPHA_PBX_HOST, *fake_args))
        return self.fake


@contextmanager
def _edge_with_alpha_pbx(*fake_args: str):
    busy = lab.busy_edge_ports()
    if busy:
        pytest.skip("SIP edge port busy: " + ", ".join(busy))
    repo = lab.edge_repo()
    work = Path(tempfile.mkdtemp(prefix="voip-trunkflow-live-"))
    kam = env = None
    try:
        database = lab.seed_database(repo, work)
        # The PBX needs its own address: the edge's in-dialog loop guard
        # rightly refuses requests addressed to the edge's own hosts.
        port = lab.free_udp_port(5190, host=ALPHA_PBX_HOST)
        lab.set_dispatcher_destination(
            database, ALPHA_ONNET_SET, f"sip:{ALPHA_PBX_HOST}:{port};transport=tcp"
        )
        sock = work / "console_rpc.sock"
        kam = lab.start_kamailio(repo, work, database, sock)
        env = _Lab(repo, work, port, kam, UnixDatagramRPC(str(sock), timeout_ms=5000))
        env.start_pbx(*fake_args)
        yield env
    except BaseException:
        if kam is not None:
            print("---- kamailio.log (tail) ----")
            print(lab.tail(kam.log, 80))
        if env is not None and env.fake is not None:
            print("---- alpha fake log ----")
            print(lab.tail(env.fake.log, 80))
            print(lab.tail(env.fake.output))
        raise
    finally:
        if env is not None and env.fake is not None:
            lab.stop_fake(env.fake)
        if kam is not None:
            lab.stop_kamailio(kam)
        shutil.rmtree(work, ignore_errors=True)


def _wait_flow_up(fake: lab.FakeLab) -> None:
    _wait_for(lambda: any(row.get("state") == "up" for row in _events(fake, "flow")),
              what="alpha PBX trunk connection")
    # let a few connection-check OPTIONS reach the edge
    time.sleep(1.5)


def _call_alpha_landline_from_beta(repo: Path) -> dict[str, str]:
    return lab.uac_fields(
        repo, "--cmd", "invite", "--edge", WG_EDGE, "--bind", BETA_PBX_SOURCE,
        "--domain", BETA, "--user", "201", "--ruser", ALPHA_LANDLINE, "--bye",
    )


def test_interhome_call_and_its_dialog_use_the_home_trunk_flow():
    with _edge_with_alpha_pbx(
        "--tcp", "--trunk-flow", WG_EDGE, "--flow-bind", ALPHA_PBX_SOURCE,
        "--options-interval", "0.5", "--challenge-untrusted",
    ) as env:
        repo, fake = env.repo, env.fake
        _wait_flow_up(fake)

        result = _call_alpha_landline_from_beta(repo)

        assert result["RESULT"] == "200", result
        assert result.get("BYE") == "200", result
        invites = _events(fake, "invite")
        assert [(row["ruri"], row["conn"]) for row in invites] == [("home", "flow")], invites
        assert [row["conn"] for row in _events(fake, "ack")] == ["flow"]
        assert [row["conn"] for row in _events(fake, "bye")] == ["flow"]


def test_relayed_phone_call_uses_the_pbx_listener_and_authenticates():
    with _edge_with_alpha_pbx(
        "--tcp", "--trunk-flow", WG_EDGE, "--flow-bind", ALPHA_PBX_SOURCE,
        "--options-interval", "0.5", "--challenge-untrusted",
    ) as env:
        repo, fake, rpc = env.repo, env.fake, env.rpc
        _wait_flow_up(fake)
        assert lab.run_uac(
            repo, "--cmd", "register", "--domain", ALPHA, "--bind", PHONE_BIND,
            "--sport", str(PHONE_PORT),
        ) == 200
        lab.wait_regcache(rpc, f"alice@{ALPHA}")

        result = lab.uac_fields(
            repo, "--cmd", "invite", "--edge", PUBLIC_EDGE, "--bind", PHONE_BIND,
            "--sport", str(PHONE_PORT), "--domain", ALPHA, "--ruser", "*97",
            "--auth", "--cseq", "5",
        )

        assert result["RESULT"] == "200", result
        invites = _events(fake, "invite")
        assert [(row["ruri"], row["conn"], row["auth"]) for row in invites] == [
            ("*97", "listener", "-"),
            ("*97", "listener", "alice"),
        ], invites


def test_phone_mwi_subscription_gets_notify_back_through_the_edge():
    with _edge_with_alpha_pbx(
        "--tcp", "--trunk-flow", WG_EDGE, "--flow-bind", ALPHA_PBX_SOURCE,
        "--options-interval", "0.5",
    ) as env:
        repo, fake, rpc = env.repo, env.fake, env.rpc
        _wait_flow_up(fake)
        assert lab.run_uac(
            repo, "--cmd", "register", "--domain", ALPHA, "--bind", PHONE_BIND,
            "--sport", str(PHONE_PORT),
        ) == 200
        lab.wait_regcache(rpc, f"alice@{ALPHA}")

        result = lab.uac_fields(
            repo, "--cmd", "subscribe", "--edge", PUBLIC_EDGE, "--bind", PHONE_BIND,
            "--sport", str(PHONE_PORT), "--domain", ALPHA, "--ruser", "alice", "--cseq", "7",
        )

        assert result["RESULT"] == "200", result
        subscribes = _events(fake, "subscribe")
        assert [(row["rr"], row["flow"]) for row in subscribes] == [("yes", "registered")], subscribes
        assert result.get("NOTIFY") == "received", result
        assert result.get("WAITING") == "yes", result


def test_interhome_call_without_a_trunk_flow_keeps_the_dispatcher_path():
    with _edge_with_alpha_pbx("--tcp") as env:
        repo, fake = env.repo, env.fake
        result = _call_alpha_landline_from_beta(repo)

        assert result["RESULT"] == "200", result
        invites = _events(fake, "invite")
        assert [(row["ruri"], row["conn"]) for row in invites] == [("home", "listener")], invites


def test_interhome_call_falls_back_to_the_dispatcher_when_the_flow_is_gone():
    with _edge_with_alpha_pbx(
        "--tcp", "--trunk-flow", WG_EDGE, "--flow-bind", ALPHA_PBX_SOURCE,
        "--options-interval", "0.5",
    ) as env:
        _wait_flow_up(env.fake)
        # The PBX restarts without its trunk connection; the edge still
        # remembers the old flow, which is now closed.
        fake = env.start_pbx("--tcp")

        result = _call_alpha_landline_from_beta(env.repo)

        assert result["RESULT"] == "200", result
        invites = _events(fake, "invite")
        assert [(row["ruri"], row["conn"]) for row in invites] == [("home", "listener")], invites
