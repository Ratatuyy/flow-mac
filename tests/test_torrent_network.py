"""Network policies are tested without a router, public tracker or live daemon."""
from __future__ import annotations

import httpx
import pytest

from flow import services, torrent
from flow.config import HOME, config, save_config
from flow.safety import FlowError


@pytest.mark.parametrize("key,invalid", [
    ("torrent_upload_kbps", -1), ("torrent_upload_kbps", 1_000_001),
    ("torrent_upload_kbps", True), ("torrent_upload_kbps", 0.5),
    ("torrent_port_mapping", "true"), ("torrent_port_mapping", 1),
])
def test_invalid_network_preferences_are_not_saved(key, invalid):
    before = config()
    with pytest.raises(ValueError):
        save_config({key: invalid})
    assert config() == before


def test_peer_mapping_is_opt_in_and_does_not_expose_rpc(monkeypatch):
    monkeypatch.setattr(services, "tool", lambda name: name)
    assert not config()["torrent_port_mapping"]
    for enabled in (False, True, False):
        save_config({"torrent_port_mapping": enabled})
        args = services.torrent_command()
        assert ("--portmap" in args) == enabled
        assert ("--no-portmap" in args) != enabled
        for option in ("--rpc-bind-address", "--allowed"):
            assert args[args.index(option) + 1] == "127.0.0.1"
        assert "--paused" in args


@pytest.fixture
def rpc(monkeypatch):
    session = {"config-dir": str(HOME / "transmission"), "port-forwarding-enabled": False, "peer-port": 51413}
    calls = []
    response = {}

    def invoke(self, method, args=None):
        calls.append(method)
        if method == "session-get":
            return session.copy()
        if method == "session-set":
            assert set(args) == {"port-forwarding-enabled"}
            session.update(args)
            return {}
        assert method == "port-test"
        return response

    monkeypatch.setattr(torrent.Transmission, "call", invoke)
    return session, calls, response


def test_live_mapping_changes_only_the_peer_option(rpc):
    session, calls, _ = rpc
    for enabled in (True, True, False):
        torrent.apply_peer_mapping(enabled)
        assert session["port-forwarding-enabled"] is enabled
    assert calls.count("session-set") == 2
    assert "port-test" not in calls


@pytest.mark.parametrize("profile", [None, "/tmp/not-flow"])
def test_do_not_modify_a_foreign_session_or_send_a_probe(rpc, profile):
    session, calls, _ = rpc
    session["config-dir"] = profile
    with pytest.raises(FlowError):
        torrent.apply_peer_mapping(True)
    with pytest.raises(FlowError):
        torrent.check_peer_port()
    assert set(calls) == {"session-get"}


def test_check_distinguishes_closed_from_failed_and_never_maps(rpc):
    session, calls, response = rpc
    for field in ("port-is-open", "port_is_open"):
        response.clear()
        for opened in (True, False):
            response[field] = opened
            answer = torrent.check_peer_port()
            assert "51413" in answer and str(config()["torrent_port"]) not in answer
            assert ("недоступен" in answer) != opened
    response.clear()
    with pytest.raises(FlowError, match="не удалась"):
        torrent.check_peer_port()
    assert not session["port-forwarding-enabled"] and "session-set" not in calls


def test_mapping_does_not_start_daemon_and_timeout_is_reported(monkeypatch):
    def offline(*args, **kw):
        raise error
    monkeypatch.setattr(httpx, "post", offline)
    error = httpx.ConnectError("refused")
    torrent.apply_peer_mapping(False)
    error = httpx.ReadTimeout("daemon busy")
    with pytest.raises(torrent.TransmissionUnavailable):
        torrent.apply_peer_mapping(False)


def test_malformed_local_reply_is_retryable(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(200, content=b'{"arguments":'))
    with pytest.raises(torrent.TransmissionUnavailable):
        torrent.Transmission().call("session-get")
