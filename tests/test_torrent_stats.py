import json
import time

import pytest

from flow import i18n
from flow.config import save_config
from flow.db import Database
from flow.menu_ui import Workspace
from flow.torrent import Transmission
from flow.torrent_stats import sections, snapshot
from flow.worker import Executor
from test_menu_workspace import act, find, tab


def poll():
    return dict(status=4, peersConnected=3, peersSendingToUs=2, peersGettingFromUs=1,
                rateDownload=1_500_000, rateUpload=250, uploadedEver=800, downloadedEver=2_000_000,
                webseedsSendingToUs=0, uploadLimited=True, uploadLimit=1,
                peers=[
                    dict(progress=.424, rateToClient=500_000, rateToPeer=250, isUTP=True,
                         address="192.0.2.1", port=8462, clientName="private-client"),
                    dict(progress=1, rateToClient=1_000_000, rateToPeer=0, isUTP=False),
                    dict(progress=.9999, rateToClient=0, rateToPeer=0, isUTP=False),
                ])


def test_peer_fields_only_requested_in_worker_poll(monkeypatch):
    tr = Transmission()
    requests = []

    def rpc(method, args):
        assert method == "torrent-get" and args["ids"] == ["fixture"]
        requests.append(set(args["fields"]))
        return {"torrents": [{}]}

    monkeypatch.setattr(tr, "call", rpc)
    tr.info("fixture")
    tr.info("fixture", with_peers=True)
    ordinary, live = requests
    assert "peers" not in ordinary and "files" in ordinary
    assert "files" not in live and {"error", "sizeWhenDone", "leftUntilDone"} <= live
    assert {"peers", "peersSendingToUs", "peersGettingFromUs", "peersConnected"} <= live
    assert "trackerStats" not in live


@pytest.mark.parametrize("trackers,code", [
    ([], "none"),
    ([dict(hasAnnounced=False)], "pending"),
    ([dict(hasAnnounced=True, lastAnnounceSucceeded=False)], "failed"),
    ([dict(hasAnnounced=True, lastAnnounceSucceeded=True, lastAnnouncePeerCount=0)], "empty"),
    ([dict(hasAnnounced=True, lastAnnounceSucceeded=True, lastAnnouncePeerCount=-1)], None),
    ([dict(hasAnnounced=True, lastAnnounceSucceeded=False),
      dict(hasAnnounced=True, lastAnnounceSucceeded=True, lastAnnouncePeerCount=2)], "found"),
])
def test_waiting_for_peers_uses_only_coarse_local_reports(monkeypatch, trackers, code):
    from types import SimpleNamespace
    from flow.torrent_stats import waiting

    tr = Transmission()
    probes = []
    peers = 0
    now = 100

    def rpc(method, args):
        assert method == "torrent-get"
        result = dict(status=4, peersConnected=peers, peersSendingToUs=0, rateDownload=0)
        if "trackerStats" in args["fields"]:
            probes.append(now)
            result["trackerStats"] = [dict(r, host="private-host", lastAnnounceResult="private-message")
                                      for r in trackers]
        return {"torrents": [result]}

    monkeypatch.setattr(tr, "call", rpc)
    monkeypatch.setattr("flow.torrent.time", SimpleNamespace(monotonic=lambda: now))
    for now in (100, 109, 110, 139, 140):
        result = tr.info("fixture", with_peers=True)
        assert "trackerStats" not in result
        stats = dict(snapshot(result, {}), at=now)
        assert stats.get("tracker") == (code if now >= 110 else None)
        job = dict(state="downloading", kind="torrent", progress_at=now, meta=dict(torrent_stats=stats))
        assert waiting(job, now) == "Поиск пиров" and not waiting(job, now + 9)
        rows = sections(job, now=now)["torrent-summary"]
        assert "private-" not in str((result, stats, rows))
        assert (rows[0][1] == "") == bool(code and now >= 110)
    assert probes == [110, 140]
    peers = 1
    assert not tr.info("fixture", with_peers=True).get("tracker_state")
    peers = 0
    assert not tr.info("fixture", with_peers=True).get("tracker_state")
    assert probes == [110, 140]


def test_anonymous_peer_readings_are_bounded_and_missing_data_is_not_zero():
    data = poll()
    data["peers"] *= 10
    data.update(peersConnected=30, peersSendingToUs=20, peersGettingFromUs=10)
    stats = snapshot(data, {})
    assert stats["seeds"] == 10
    assert len(stats["sources"]) == len(stats["recipients"]) == 5
    assert all(peer["rate"] == 1_000_000 for peer in stats["sources"])
    job = dict(state="downloading", progress_at=100, meta=dict(torrent_stats=dict(stats, at=100)))
    assert sections(job, now=101)["torrent-sources"][0] == ("Самые быстрые пиры", "5 из 20")
    for private in ("192.0.2.1", "8462", "private-client"):
        assert private not in json.dumps(stats)
    partial = snapshot({"peersConnected": 2, "peers": [{"progress": 1}]}, stats)
    assert partial["seeds"] is partial["sending"] is partial["up"] is None
    empty = snapshot({"peers": [], "rateUpload": 0}, partial)
    assert empty["seeds"] == empty["sending"] == empty["up"] == 0
    stopped = snapshot({"status": 0, "uploadedEver": 900}, empty)
    assert stopped == {"downloaded": 2_000_000, "uploaded": 900,
                       "peaks": {"connected": 30, "seeds": 10, "sending": 20, "receiving": 10}}


@pytest.mark.parametrize("changes", [
    {"state": "paused"}, {"state": "done"}, {"state": "uploading"}, {"control": "pause"},
    {"progress_at": 102}, {},  # A new attempt, then a stale reading.
])
def test_inactive_peers_are_never_presented_as_live(changes):
    stats = dict(snapshot(poll(), {}), at=100)
    job = dict(state="downloading", progress_at=100, meta=dict(torrent_stats=stats)) | changes
    rows = sections(job, now=103 if changes else 109)
    assert not rows["torrent-sources"] and not rows["torrent-recipients"]
    summary = dict(rows["torrent-summary"])
    assert summary["Максимум сидов"] == "1"
    assert "Скорость отдачи" not in summary


async def test_live_torrent_menu_tracks_worker_progress_without_polling_peers(tmp_path, monkeypatch):
    save_config({"check_updates": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    monkeypatch.setattr(Transmission, "call", lambda *_: pytest.fail("Menu must not call Transmission"))
    db = Database()
    jid = db.add("torrent", "fixture.torrent", "Fixture", str(tmp_path), {})
    executor = Executor(db.claim())
    executor.state("downloading")
    db.update_meta(jid, retained=True)
    executor.progress(.5, 1_500_000, downloaded=2_000_000, total=4_000_000, torrent_stats=snapshot(poll(), {}))
    job = db.get(jid)
    assert job["meta"]["retained"]
    assert job["meta"]["torrent_stats"]["at"] == job["progress_at"]
    app = Workspace()
    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "queue")
        view = await act(app, pilot, "details")
        summary = dict(find(view, "torrent-summary-rows")["rows"])
        assert summary == {"Подключено пиров": "3", "Из них сидов": "1", "Отдают нам": "2",
                           "Скачивают у нас": "1", "Скорость скачивания": "1,5 МБ/с", "Скорость отдачи": "250 Б/с"}
        view = await act(app, pilot, "torrent-sources", "check", True)
        assert find(view, "torrent-sources-rows")["rows"][:2] == [
            ["1. Сид · TCP", "1 МБ/с"], ["2. Пир · 42% · µTP", "500 КБ/с"]]
        view = await act(app, pilot, "torrent-recipients", "check", True)
        assert find(view, "torrent-recipients-rows")["rows"] == [
            ["1. Пир · 42% · µTP", "250 Б/с"], ["Лимит отдачи", "1 КБ/с"], ["Отдано через торрент", "800 Б"]]
        assert "private-client" not in str(view) and "192.0.2.1" not in str(job)
        db.update(jid, state="done", finished=time.time())
        app.screen.refresh_details()
        view = app.view()
        assert not any(field["key"] in ("torrent-sources", "torrent-recipients") for field in view["fields"])
        assert dict(find(view, "torrent-summary-rows")["rows"])["Отдано через торрент"] == "800 Б"


def test_english_torrent_summary_for_older_history(monkeypatch):
    monkeypatch.setattr(i18n, "LANGUAGE", "en")
    job = dict(state="done", meta={"torrent_downloaded_bytes": 100, "torrent_uploaded_bytes": 0})
    assert sections(job)["torrent-summary"] == [
        ("Selected file data received", "100.0 B"), ("Torrent uploaded", "0.0 B")]
