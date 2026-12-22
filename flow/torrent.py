from __future__ import annotations

import base64
import time
from pathlib import Path
import httpx
from .config import config
from .safety import FlowError
from .i18n import translate as _t


class Transmission:
    def __init__(self):
        self.address = f"http://127.0.0.1:{config()['torrent_port']}/transmission/rpc"
        self.session = ""

    def call(self, method, args=None):
        for _ in range(2):
            try:
                r = httpx.post(
                    self.address,
                    json={"method": method, "arguments": args or {}},
                    headers={"X-Transmission-Session-Id": self.session},
                    timeout=15,
                    trust_env=False,
                )
            except httpx.HTTPError:
                raise FlowError(_t("Transmission Flow недоступен.")) from None
            if r.status_code == 409:
                self.session = r.headers.get("X-Transmission-Session-Id", "")
                continue
            if r.status_code != 200:
                raise FlowError(_t('Transmission: ошибка связи {}').format(r.status_code))
            data = r.json()
            if data.get("result") != "success":
                raise FlowError("Transmission: " + str(data.get("result")))
            return data.get("arguments", {})
        raise FlowError(_t("Transmission отклонил идентификатор сеанса"))

    def ensure(self):
        try:
            session = self.call("session-get")
        except FlowError:
            from .torrent_supervisor import request_daemon

            request_daemon()
            for _ in range(30):
                time.sleep(0.3)
                try:
                    session = self.call("session-get")
                    break
                except FlowError:
                    continue
            else:
                raise FlowError(_t("Transmission не запустился")) from None
        return self.prefer_transport(session)

    def prefer_transport(self, session):
        # Transmission >=4.1 exposes an ordered preference. Keep both transports
        # and respect sessions where a protocol was deliberately disabled.
        current = session.get("preferred_transports")
        desired = ["tcp", "utp"]
        if (config().get("torrent_transport") == "tcp_first"
                and current == ["utp", "tcp"]):
            try:
                self.call("session-set", {"preferred_transports": desired})
            except FlowError:
                # Optional tuning must never prevent starting a download.
                return session
            session = {**session, "preferred_transports": desired}
        return session

    def add(self, source, path, selected=None, *, return_created=False):
        args = {"download-dir": str(path), "paused": True}
        if source.startswith("magnet:"):
            args["filename"] = source
        else:
            args["metainfo"] = base64.b64encode(Path(source).read_bytes()).decode()
        r = self.call("torrent-add", args)
        t = r.get("torrent-added") or r.get("torrent-duplicate")
        if not t:
            raise FlowError(_t("Не удалось добавить торрент"))
        tid = t["hashString"]
        created = bool(r.get("torrent-added"))
        if not created:
            return (tid, False) if return_created else tid
        if selected is not None:
            self.select(tid, selected)
        return (tid, True) if return_created else tid

    def info(self, tid, *, with_peers=False):
        # Only the worker's existing progress poll needs the peer list.
        # Previews can become persistent job metadata, so never add peers there.
        extra = ["peers", "peersConnected", "peersSendingToUs", "peersGettingFromUs",
                 "webseedsSendingToUs", "uploadLimit", "uploadLimited"] if with_peers else []
        r = self.call(
            "torrent-get",
            {
                "ids": [tid],
                "fields": [
                    "id",
                    "hashString",
                    "name",
                    "files",
                    "fileStats",
                    "totalSize",
                    "percentDone",
                    "rateDownload",
                    "rateUpload",
                    "downloadedEver",
                    "uploadedEver",
                    *extra,
                    "eta",
                    "status",
                    "errorString",
                    "metadataPercentComplete",
                    "downloadDir",
                    "isFinished",
                ],
            },
        )
        if not r.get("torrents"):
            raise FlowError(_t("Торрент отсутствует в отдельной службе Flow"))
        return r["torrents"][0]

    def select(self, tid, indices):
        info = self.info(tid)
        all_ids = set(range(len(info.get("files", []))))
        chosen = set(map(int, indices))
        if not chosen or not chosen <= all_ids:
            raise FlowError(_t("Неверный номер файла торрента"))
        self.call(
            "torrent-set", {"ids": [tid], "files-wanted": sorted(chosen), "files-unwanted": sorted(all_ids - chosen)}
        )

    def start(self, tid, *, metadata_only=False):
        session_limits = {
            "speed-limit-down-enabled": False,
            "speed-limit-up": 1,
            "speed-limit-up-enabled": True,
            "alt-speed-enabled": False,
            "alt-speed-time-enabled": False,
            "start-added-torrents": False,
        }
        torrent_limits = {
            "downloadLimited": metadata_only,
            "uploadLimit": 1,
            "uploadLimited": True,
            "seedRatioMode": 1,
            "seedRatioLimit": 0,
        }
        if metadata_only:
            torrent_limits["downloadLimit"] = 16
        self.call("session-set", session_limits)
        self.call("torrent-set", {"ids": [tid], **torrent_limits})
        session = self.call("session-get", {"fields": list(session_limits)})
        torrents = self.call("torrent-get", {"ids": [tid], "fields": list(torrent_limits)}).get("torrents", [])
        if (any(session.get(key) != value for key, value in session_limits.items())
                or len(torrents) != 1
                or any(torrents[0].get(key) != value for key, value in torrent_limits.items())):
            raise FlowError(_t("Transmission не подтвердил настройки скорости. Торрент не запущен."))
        self.call("torrent-start", {"ids": [tid]})

    def pause(self, tid):
        self.call("torrent-stop", {"ids": [tid]})


def inspect(source, *, cancel=None):
    """Read torrent contents in Flow's isolated session before queueing payload data."""
    from .config import HOME
    from .safety import Interrupted
    import hashlib

    tr = Transmission()
    tr.ensure()
    directory = HOME / "staging" / ("metadata-" + hashlib.sha256(source.encode()).hexdigest()[:16])
    directory.mkdir(parents=True, exist_ok=True)
    tid, created = tr.add(source, directory, return_created=True)
    info = tr.info(tid)
    owned_preview = created or Path(info.get("downloadDir", "")).absolute() == directory.absolute()
    if info.get("metadataPercentComplete", 0) < 1:
        # Magnets require contacting peers; bound incidental payload while discovering metadata.
        if owned_preview:
            tr.start(tid, metadata_only=True)
        try:
            for _ in range(120):
                if cancel and cancel():
                    raise Interrupted(_t("Подготовка отменена"))
                time.sleep(0.5)
                info = tr.info(tid)
                if info.get("metadataPercentComplete", 0) >= 1:
                    break
            else:
                raise FlowError(_t("Метаданные magnet пока недоступны. Проверьте соединение и повторите анализ."))
        finally:
            if owned_preview:
                tr.pause(tid)
    return tid, info
