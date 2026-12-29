import json
import time
from types import SimpleNamespace

import pytest

from flow import i18n
from flow.config import save_config
from flow.db import Database
from flow.menu_ui import Workspace
from flow.torrent import Transmission, TransmissionUnavailable, poll_download
from flow.torrent_stats import sections, snapshot, tracker_report
from flow.worker import Executor
from test_menu_workspace import act, find, tab, wait_for_fields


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
    # One connected peer no longer invalidates the tracker report.
    peers = 1
    assert tr.info("fixture", with_peers=True).get("tracker_state") == code
    assert not tr.info("other", with_peers=True).get("tracker_state")
    assert not tr.info("fixture", with_peers=True).get("tracker_state")
    assert probes == [110, 140]


def test_tracker_counts_separate_swarm_from_addresses_and_sources(monkeypatch):
    tr = Transmission()
    probes = []
    now = 100
    tracker = dict(hasAnnounced=True, lastAnnounceSucceeded=True, seederCount=160,
                   lastAnnouncePeerCount=40, announce="private-url", lastAnnounceResult="private-result")

    def rpc(method, args):
        assert method == "torrent-get"
        result = dict(status=4, peersConnected=1, peersSendingToUs=1, rateDownload=500_000,
                      peers=[dict(progress=1)], error=2, errorString="private-message",
                      uploadLimited=False, uploadLimit=1)
        if "trackerStats" in args["fields"]:
            probes.append(now)
            result["trackerStats"] = [tracker, dict(tracker, seederCount=90, lastAnnouncePeerCount=50),
                                      dict(tracker, seederCount=999, isBackup=True),
                                      dict(tracker, seederCount=888, lastAnnounceSucceeded=False)]
        return {"torrents": [result]}

    monkeypatch.setattr(tr, "call", rpc)
    monkeypatch.setattr("flow.torrent.time", SimpleNamespace(monotonic=lambda: now))
    for now in (100, 109, 110, 111, 140):
        info = tr.info("fixture", with_peers=True)
        assert "private-" not in str((info, vars(tr)))
        stats = dict(snapshot(info, {}), at=now)
        assert ("tracker_peers" in stats) == (now >= 110)
        assert ("slow_source" in stats) == (now >= 110)
    assert probes == [110, 140]
    job = dict(state="downloading", progress_at=now, meta=dict(torrent_stats=stats))
    rows = sections(job, now=now)
    summary = dict(rows["torrent-summary"])
    assert "один пир" in rows["torrent-summary"][0][0]
    assert summary["Сидов по трекерам · макс."] == "160"
    assert summary["Пиров в ответе · макс."] == "50"
    assert summary["Подключено пиров"] == summary["Из них сидов"] == summary["Отдают нам"] == "1"
    assert dict(rows["torrent-recipients"])["Лимит отдачи"] == "Без ограничений"
    assert "Сидов по трекерам · макс." not in dict(sections(job, now=now + 9)["torrent-summary"])
    monkeypatch.setattr(i18n, "LANGUAGE", "en")
    rows = sections(job, now=now)
    assert dict(rows["torrent-recipients"])["Upload limit"] == "Unlimited"
    assert dict(rows["torrent-summary"])["Seeds reported by trackers · max"] == "160"
    stats.update(limit=1, unlimited=False)
    assert "low upload limit" in sections(job, now=now)["torrent-summary"][0][0]
    for now, rate in ((141, 20_000_000), (142, 40_000), (151, 50_000), (152, 50_000)):
        monkeypatch.setattr(tr, "call", lambda *_, speed=rate: {"torrents": [dict(poll(), rateDownload=speed)]})
        assert bool(tr.info("fixture", with_peers=True).get("slow_source")) == (now == 152)


@pytest.mark.parametrize("count", [-1, None, True, 1.5, "0", 2**64])
def test_invalid_tracker_counts_are_unknown_not_empty(count):
    row = dict(hasAnnounced=True, lastAnnounceSucceeded=True, seederCount=count, lastAnnouncePeerCount=count)
    result = tracker_report([row])
    assert result == {"tracker_peers": None, "tracker_seeds": None}
    assert tracker_report([dict(row, lastAnnounceSucceeded=False, lastScrapeSucceeded=True,
                                seederCount=0)])["tracker_seeds"] == 0
    stats = dict(snapshot(dict(poll(), **result), {}), at=10)
    job = dict(state="downloading", progress_at=10, meta=dict(torrent_stats=stats))
    summary = dict(sections(job, now=10)["torrent-summary"])
    assert summary["Сидов по трекерам · макс."] == summary["Пиров в ответе · макс."] == "—"


def test_lost_heavy_poll_falls_back_to_light_counts_then_restores_details(monkeypatch):
    tr = Transmission()
    requests, guards = [], []
    now = 100

    def rpc(method, args):
        assert method == "torrent-get"
        fields = set(args["fields"])
        requests.append(fields)
        assert {"peersConnected", "sizeWhenDone", "leftUntilDone", "percentDone", "status", "error"} <= fields
        assert "files" not in fields
        if len(requests) == 2:
            raise TransmissionUnavailable("timeout")
        return {"torrents": [{k: v for k, v in poll().items() if k in fields}]}

    monkeypatch.setattr(tr, "call", rpc)
    monkeypatch.setattr("flow.torrent.time", SimpleNamespace(monotonic=lambda: now, sleep=lambda _: None))
    for now in (100, 110, 139, 140):
        info = poll_download(tr, "fixture", lambda at=now: guards.append(at))
        stats = snapshot(info, {})
        assert stats["connected"] == 3 and stats["sending"] == 2
        assert stats["seeds"] == (None if 110 <= now < 140 else 1)
    assert guards == [100, 110, 110, 139, 140]
    assert all({"peers", "trackerStats"} <= requests[i] for i in (1, 4))
    assert all(not {"peers", "trackerStats"}.intersection(requests[i]) for i in (2, 3))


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
    # There is no worker refreshing this single synthetic poll. Keep it fresh
    # while the UI mounts, regardless of runner speed. Expiry is tested above.
    monkeypatch.setattr("flow.torrent_stats.time", SimpleNamespace(time=lambda: job["progress_at"] + 1))
    app = Workspace()
    async with app.run_test(size=(140, 45)) as pilot:
        await tab(app, pilot, "queue")
        view = await act(app, pilot, "details")
        summary = dict(find(view, "torrent-summary-rows")["rows"])
        assert summary == {"Подключено пиров": "3", "Из них сидов": "1", "Отдают нам": "2",
                           "Скачивают у нас": "1", "Скорость скачивания": "1,5 МБ/с", "Скорость отдачи": "250 Б/с"}
        await act(app, pilot, "torrent-sources", "check", True)
        view = await wait_for_fields(app, pilot, lambda fields: "torrent-sources-rows" in fields)
        assert find(view, "torrent-sources-rows")["rows"][:2] == [
            ["1. Сид · TCP", "1 МБ/с"], ["2. Пир · 42% · µTP", "500 КБ/с"]]
        await act(app, pilot, "torrent-recipients", "check", True)
        view = await wait_for_fields(app, pilot, lambda fields: "torrent-recipients-rows" in fields)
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
