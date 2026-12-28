"""A single privacy-preserving observation from Transmission's progress poll."""
from __future__ import annotations

import time

from .config import pretty_bytes
from .i18n import translate as _t

PEER_ROWS = 5


def _number(value):
    return value if type(value) in (int, float) and 0 <= value < 1e20 else None


def _count(value):
    # Transmission uses -1 for unknown. Never present a missing count as zero.
    return value if type(value) is int and 0 <= value < 2**63 else None


def tracker_report(trackers):
    """Reduce cached tracker results before they leave the RPC client. Never retain URLs or messages."""
    if not isinstance(trackers, list):
        return {}
    if not trackers:
        return {"tracker_state": "none"}
    active = [r for r in trackers if isinstance(r, dict) and not r.get("isBackup")]
    if not active:
        return {}
    tried = [r for r in active if r.get("hasAnnounced") is True]
    replies = [r for r in tried if r.get("lastAnnounceSucceeded") is True]
    # Several trackers can describe the same peers. An announce gives a
    # sample of addresses, whereas seederCount describes the whole swarm.
    addresses = [_count(r.get("lastAnnouncePeerCount")) for r in replies]
    seeds = [_count(r.get("seederCount")) for r in active
             if r.get("lastAnnounceSucceeded") is True or r.get("lastScrapeSucceeded") is True]
    report = {
        "tracker_peers": max((n for n in addresses if n is not None), default=None),
        "tracker_seeds": max((n for n in seeds if n is not None), default=None),
    }
    if all(r.get("hasAnnounced") is False for r in active):
        report["tracker_state"] = "pending"
    elif report["tracker_peers"]:
        report["tracker_state"] = "found"
    elif addresses and all(n == 0 for n in addresses):
        report["tracker_state"] = "empty"
    elif tried and all(r.get("lastAnnounceSucceeded") is False for r in tried):
        report["tracker_state"] = "failed"
    return report


def slow_source(info):
    rate = _number(info.get("rateDownload"))
    return (info.get("status") == 4 and info.get("percentDone") != 1
            and not info.get("webseedsSendingToUs") and bool(_count(info.get("peersConnected")))
            and rate is not None and rate < 1_000_000)


def _waiting(stats):
    if stats.get("checking"):
        return _t("Проверка файлов")
    if stats.get("queued"):
        return _t("Ждёт очереди")
    if stats.get("down") != 0 or stats.get("webseeds") or stats.get("sending"):
        return ""
    if stats.get("connected") == 0:
        return _t("Поиск пиров")
    if stats.get("connected") and stats.get("sending") == 0:
        return _t("Ждёт данные")
    return ""


def waiting(job, now=None):
    stats = job.get("meta", {}).get("torrent_stats", {})
    if (job.get("kind") != "torrent" or job["state"] != "downloading" or job.get("control")
            or not stats.get("at") or job.get("progress_at") != stats["at"]
            or not 0 <= (time.time() if now is None else now) - stats["at"] < 8):
        return ""
    return _waiting(stats)


def explanation(stats):
    if stats.get("checking") or stats.get("queued") or stats.get("webseeds"):
        return ""
    if stats.get("slow_source"):
        if stats.get("limit") is not None and stats["limit"] <= 4:
            return _t("Малый лимит отдачи может замедлять скачивание.")
        if stats.get("sending") == 1:
            return _t("Данные передаёт один пир. Проверьте входящий порт в настройках торрентов.")
    if not _waiting(stats):
        return ""
    if stats.get("connected"):
        return _t("Пиры подключены, но пока не передают данные.")
    return {
        "found": _t("Трекер нашёл пиров, но соединений пока нет."),
        "empty": _t("В ответах трекеров пока нет адресов пиров."),
        "failed": _t("Не удалось получить список пиров от трекеров."),
        "pending": _t("Ждём первого ответа от трекеров."),
        "none": _t("У торрента нет трекеров. Подключённых пиров пока нет."),
    }.get(stats.get("tracker"), "")


def snapshot(info, previous):
    """Keep only counts and anonymous numeric readings. Never store RPC peer objects."""
    stats = {}
    for key, field in (("downloaded", "downloadedEver"), ("uploaded", "uploadedEver")):
        value = _number(info.get(field))
        stats[key] = previous.get(key) if value is None else value
    peaks = stats["peaks"] = dict(previous.get("peaks", {}))
    if info.get("status") == 0:
        return stats  # The stopped poll confirms final totals, without live rows.

    if info.get("status") in (1, 2):
        stats["checking"] = True
    elif info.get("status") == 3:
        stats["queued"] = True
    if info.get("tracker_state") in ("found", "empty", "failed", "pending", "none"):
        stats["tracker"] = info["tracker_state"]
    for field in ("tracker_peers", "tracker_seeds"):
        if field in info:
            stats[field] = _count(info[field])
    if info.get("slow_source") is True:
        stats["slow_source"] = True
    rows = info.get("peers")
    peers = [p for p in rows if isinstance(p, dict)] if isinstance(rows, list) else []
    connected = _number(info.get("peersConnected"))
    if connected is None and isinstance(rows, list):
        connected = len(peers)
    complete_list = connected == len(peers)
    progress = [_number(p.get("progress")) for p in peers]
    seeds = (progress.count(1) if complete_list and all(v is not None and v <= 1 for v in progress)
             else None)
    stats.update(connected=connected, seeds=seeds, down=_number(info.get("rateDownload")),
                 up=_number(info.get("rateUpload")), webseeds=_number(info.get("webseedsSendingToUs")))
    if info.get("uploadLimited") is True:
        stats["limit"] = _number(info.get("uploadLimit"))
    elif info.get("uploadLimited") is False:
        stats["unlimited"] = True
    for group, count, field, rate, active in (
        ("sources", "sending", "peersSendingToUs", "rateToClient", "isDownloadingFrom"),
        ("recipients", "receiving", "peersGettingFromUs", "rateToPeer", "isUploadingTo"),
    ):
        transfers = []
        for p, fraction in zip(peers, progress, strict=True):
            speed = _number(p.get(rate))
            if not speed and p.get(active) is not True:
                continue
            percent = int(100 * fraction) if fraction is not None and fraction <= 1 else None
            utp = p.get("isUTP")
            transfers.append(dict(percent=percent, utp=utp if isinstance(utp, bool) else None, rate=speed))
        transfers.sort(key=lambda item: item["rate"] or 0, reverse=True)
        stats[group] = transfers[:PEER_ROWS]
        stats[count] = _number(info.get(field))
        if stats[count] is None and complete_list and all(
                isinstance(p.get(active), bool) or _number(p.get(rate)) is not None for p in peers):
            stats[count] = len(transfers)
    for key in ("connected", "seeds", "sending", "receiving"):
        if stats[key] is not None:
            peaks[key] = max(peaks.get(key, 0), stats[key])
    return stats


def _rate(value):
    return pretty_bytes(value) + _t("/с") if value is not None else "—"


def _peer_rows(peers, count):
    rows = []
    if len(peers) == PEER_ROWS and count is not None and count > PEER_ROWS:
        rows.append((_t("Самые быстрые пиры"), _t("{} из {}").format(PEER_ROWS, count)))
    for rank, peer in enumerate(peers, 1):
        progress = peer["percent"]
        label = _t("Сид") if progress == 100 else _t("Пир")
        if progress is not None and progress < 100:
            label += f" · {progress}%"
        if peer["utp"] is not None:
            label += " · µTP" if peer["utp"] else " · TCP"
        rows.append((f"{rank}. {label}", _rate(peer["rate"])))
    return rows


def sections(job, *, now=None):
    """Show peer rates only for the matching fresh download, never a later cloud stage."""
    meta = job["meta"]
    stats = meta.get("torrent_stats", {})
    now = time.time() if now is None else now
    at = stats.get("at")
    downloading = job["state"] == "downloading" and not job.get("control")
    live = (downloading and "connected" in stats and at is not None
            and at == job.get("progress_at") and 0 <= now - at < 8)
    summary, sources, recipients = [], [], []
    if live:
        if note := explanation(stats):
            summary.append((note, ""))
        for key, label in (("tracker_seeds", _t("Сидов по трекерам · макс.")),
                           ("tracker_peers", _t("Пиров в ответе · макс."))):
            if key in stats:
                summary.append((label, str(stats[key]) if stats[key] is not None else "—"))
        for key, label in (("connected", _t("Подключено пиров")), ("seeds", _t("Из них сидов")),
                           ("sending", _t("Отдают нам")), ("receiving", _t("Скачивают у нас"))):
            summary.append((label, str(stats[key]) if stats[key] is not None else "—"))
        summary.extend([(_t("Скорость скачивания"), _rate(stats["down"])),
                        (_t("Скорость отдачи"), _rate(stats["up"]))])
        sources.extend(_peer_rows(stats["sources"], stats["sending"]))
        recipients.extend(_peer_rows(stats["recipients"], stats["receiving"]))
        if stats["webseeds"] is not None:
            sources.append((_t("Активные веб-сиды"), str(stats["webseeds"])))
        if stats.get("limit") is not None:
            recipients.append((_t("Лимит отдачи"), _rate(stats["limit"] * 1000)))
        elif stats.get("unlimited"):
            recipients.append((_t("Лимит отдачи"), _t("Без ограничений")))
    else:
        if downloading and "connected" in stats:
            summary.append((_t("Нет свежих данных о пирах"), ""))
        for key, label in (("connected", _t("Максимум пиров")), ("seeds", _t("Максимум сидов")),
                           ("sending", _t("Максимум источников")), ("receiving", _t("Максимум получателей"))):
            if key in stats.get("peaks", {}):
                summary.append((label, str(stats["peaks"][key])))
    traffic = sources if live else summary
    if stats.get("downloaded") is not None:
        traffic.append((_t("Скачано через торрент"), pretty_bytes(stats["downloaded"])))
    elif not live and meta.get("torrent_downloaded_bytes") is not None:
        summary.append((_t("Получено из выбранных файлов"), pretty_bytes(meta["torrent_downloaded_bytes"])))
    uploaded = stats.get("uploaded", meta.get("torrent_uploaded_bytes"))
    if uploaded is not None:
        (recipients if live else summary).append((_t("Отдано через торрент"), pretty_bytes(uploaded)))
    return {"torrent-summary": summary, "torrent-sources": sources, "torrent-recipients": recipients}
