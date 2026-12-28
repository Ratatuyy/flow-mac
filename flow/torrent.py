from __future__ import annotations

import base64
import time
from pathlib import Path
import httpx
from .config import HOME, config
from .safety import FlowError, NetworkInterruption, WaitSpace
from .i18n import translate as _t


class TorrentRetry(NetworkInterruption):
    """Only the active Flow transfer can be retried by the queue."""


class TransmissionUnavailable(TorrentRetry):
    """Communication with the local Transmission process was interrupted."""


def poll_download(tr, tid, guard):
    # A missed read must not stop a healthy transfer. Retry only read-only
    # polls here. The queue owns restarts and serializes pause/cancel with them.
    for retry_in in (0.25, 0.75, None):
        guard()
        try:
            info = tr.info(tid, with_peers=True)
            break
        except TransmissionUnavailable:
            if retry_in is None:
                raise
            time.sleep(retry_in)

    # Transmission tr_stat: 1/2 describe one tracker, not the torrent.
    # Other trackers, DHT, web seeds and connected peers may still work.
    # Do not copy tracker messages (which can include private URLs) to the DB.
    code, text = info.get("error"), info.get("errorString") or ""
    if code not in (0, 1, 2) and (text or code):
        if "no space left" in text.lower() or "disk quota exceeded" in text.lower():
            raise WaitSpace(_t("Не хватает места для записи. Освободите место на накопителе."))
        raise FlowError(text or _t("Transmission не смог записать данные. Проверьте папку и свободное место."))
    return info


class Transmission:
    def __init__(self):
        self.address = f"http://127.0.0.1:{config()['torrent_port']}/transmission/rpc"
        self.session = ""
        self._tracker_tid = None
        self._tracker_due = 0
        self._tracker_report = {}
        self._light_until = 0
        self._slow_since = None

    def call(self, method, args=None):
        # Bound the time until a lost service can be recovered. Large metadata
        # reads and operations that flush files keep the longer timeout.
        poll = method == "session-get" or (method == "torrent-get" and "peersConnected" in (args or {}).get("fields", []))
        for _ in range(2):
            try:
                r = httpx.post(
                    self.address,
                    json={"method": method, "arguments": args or {}},
                    headers={"X-Transmission-Session-Id": self.session},
                    timeout=3 if poll else 15,
                    trust_env=False,
                )
            except httpx.ConnectError as exc:
                raise TransmissionUnavailable(_t("Transmission Flow недоступен.")) from exc
            except httpx.HTTPError:
                raise TransmissionUnavailable(_t("Transmission Flow недоступен.")) from None
            if r.status_code == 409:
                self.session = r.headers.get("X-Transmission-Session-Id", "")
                continue
            if r.status_code in (408, 429) or 500 <= r.status_code < 600:
                raise TransmissionUnavailable(_t('Transmission: ошибка связи {}').format(r.status_code))
            if r.status_code != 200:
                raise FlowError(_t('Transmission: ошибка связи {}').format(r.status_code))
            try:
                data = r.json()
            except ValueError:
                raise TransmissionUnavailable(_t("Transmission Flow недоступен.")) from None
            if not isinstance(data, dict) or not isinstance(data.get("arguments", {}), dict):
                raise TransmissionUnavailable(_t("Transmission Flow недоступен."))
            if data.get("result") != "success":
                raise FlowError("Transmission: " + str(data.get("result")))
            return data.get("arguments", {})
        raise FlowError(_t("Transmission отклонил идентификатор сеанса"))

    def ensure(self):
        try:
            session = self.call("session-get")
        except TransmissionUnavailable:
            from .torrent_supervisor import request_daemon

            request_daemon()
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline:
                time.sleep(0.3)
                try:
                    session = self.call("session-get")
                    break
                except TransmissionUnavailable:
                    continue
            else:
                raise TransmissionUnavailable(_t("Transmission не запустился")) from None
        _check_profile(session)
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
        # A transfer can have thousands of files. Fetch their names and
        # individual counters only at setup, stop or inventory time.
        extra = (["peersConnected", "peersSendingToUs", "peersGettingFromUs",
                  "webseedsSendingToUs", "uploadLimit", "uploadLimited", "sizeWhenDone", "leftUntilDone"]
                 if with_peers else ["name", "files", "totalSize"])
        # Include the local daemon's cached reply even with connected peers.
        # Never request a fresh announce or keep private tracker details.
        now = time.monotonic()
        detailed = with_peers and now >= self._light_until
        if detailed:
            extra.append("peers")
        probe = detailed and tid == self._tracker_tid and now >= self._tracker_due
        if probe:
            extra.append("trackerStats")
        fields = [
            "id", "hashString", "error", "percentDone", "rateDownload", "rateUpload",
            "downloadedEver", "uploadedEver", *extra, "eta", "status", "errorString",
            "metadataPercentComplete", "downloadDir", "isFinished",
        ]
        try:
            r = self.call("torrent-get", {"ids": [tid], "fields": fields})
        except TransmissionUnavailable:
            # poll_download checks the user's pause/cancel before retrying.
            # A busy daemon may still serve progress without the large lists.
            if detailed:
                self._light_until = time.monotonic() + 30
            raise
        if not r.get("torrents"):
            raise FlowError(_t("Торрент отсутствует в отдельной службе Flow"))
        info = r["torrents"][0]
        trackers = info.pop("trackerStats", None)
        if info.get("error") in (1, 2):
            info.pop("errorString", None)
        if with_peers:
            # Avoid flickering advice during startup and brief rate dips.
            from .torrent_stats import slow_source, tracker_report

            if not slow_source(info):
                self._slow_since = None
            elif self._tracker_tid != tid or self._slow_since is None:
                self._slow_since = now
            elif now - self._slow_since >= 10:
                info["slow_source"] = True
            if info.get("status") != 4 or info.get("percentDone") == 1:
                self._tracker_tid, self._tracker_report = None, {}
            elif self._tracker_tid != tid:
                self._tracker_tid, self._tracker_due, self._tracker_report = tid, now + 10, {}
            elif probe:
                self._tracker_report = tracker_report(trackers)
                self._tracker_due = now + 30
            elif now >= self._tracker_due:
                self._tracker_report = {}
            info.update(self._tracker_report)
        return info

    def select(self, tid, indices):
        info = self.info(tid)
        all_ids = set(range(len(info.get("files", []))))
        chosen = set(map(int, indices))
        if not chosen or not chosen <= all_ids:
            raise FlowError(_t("Неверный номер файла торрента"))
        self.call(
            "torrent-set", {"ids": [tid], "files-wanted": sorted(chosen), "files-unwanted": sorted(all_ids - chosen)}
        )

    def start(self, tid, *, metadata_only=False, guard=None):
        # Even outgoing requests for incoming blocks use Transmission's upload
        # budget. Never let a magnet preview throttle other active torrents.
        limit = 1 if metadata_only else config()["torrent_upload_kbps"]
        if type(limit) is not int or not 0 <= limit <= 1_000_000:
            raise FlowError(_t("Лимит отдачи должен быть целым числом от 0 до 1 000 000 КБ/с."))
        session_limits = {
            "speed-limit-down-enabled": False,
            "speed-limit-up-enabled": False,
            "alt-speed-enabled": False,
            "alt-speed-time-enabled": False,
            "start-added-torrents": False,
        }
        torrent_limits = {
            "downloadLimited": metadata_only,
            "uploadLimited": limit > 0,
            "seedRatioMode": 1,
            "seedRatioLimit": 0,
        }
        if limit:
            torrent_limits["uploadLimit"] = limit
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
        if guard:
            guard()  # Pause or deletion may have arrived while confirming the limits.
        self.call("torrent-start", {"ids": [tid]})

    def pause(self, tid):
        self.call("torrent-stop", {"ids": [tid]})

    def recheck(self, tid, guard):
        """Ask the stopped torrent to hash its files. Do not fetch file lists on every poll."""
        from .handoff import checkpoint

        self.call("torrent-verify", {"ids": [tid]})
        while True:
            guard()
            checkpoint()
            reply = self.call("torrent-get", {"ids": [tid], "fields": ["status", "error"]})
            results = reply.get("torrents", [])
            if len(results) != 1:
                raise FlowError(_t("Торрент отсутствует в отдельной службе Flow"))
            if results[0].get("error") == 3:
                raise FlowError(_t("Transmission не смог записать данные. Проверьте папку и свободное место."))
            status = results[0].get("status")
            if status == 0:
                return
            if status not in (1, 2):
                raise TorrentRetry(_t("Transmission не подтвердил остановку. Файлы сохранены."))
            time.sleep(0.25)


def _check_profile(session):
    # Never reconfigure a personal Transmission instance on an occupied RPC port.
    folder = session.get("config-dir", session.get("config_dir"))
    if not isinstance(folder, str) or Path(folder).resolve() != (HOME / "transmission").resolve():
        raise FlowError(_t("Порт управления Flow занят другим профилем Transmission."))


def apply_peer_mapping(enabled: bool):
    """A stopped daemon will read the saved choice on its next launch."""
    tr = Transmission()
    try:
        session = tr.call("session-get")
    except TransmissionUnavailable as exc:
        if isinstance(exc.__cause__, httpx.ConnectError):
            return
        raise
    _check_profile(session)
    key = "port-forwarding-enabled"
    if session.get(key) is enabled:
        return
    tr.call("session-set", {key: enabled})
    if tr.call("session-get", {"fields": [key]}).get(key) is not enabled:
        raise FlowError(_t("Transmission не подтвердил настройку входящих соединений."))


def check_peer_port() -> str:
    """Only called on a user's explicit request. Test the peer port, never RPC."""
    tr = Transmission()
    session = tr.ensure()
    port = session.get("peer-port")
    if not isinstance(port, int) or not 0 < port <= 65535:
        raise FlowError(_t("Не удалось определить входящий порт Transmission."))
    try:
        result = tr.call("port-test")
        opened = result.get("port-is-open", result.get("port_is_open"))
        if tr.call("session-get", {"fields": ["peer-port"]}).get("peer-port") != port:
            opened = None
    except FlowError:
        opened = None
    if opened is True:
        return _t("Входящий порт {} доступен.").format(port)
    if opened is False:
        return _t("Порт {} недоступен извне. Скачивание возможно через исходящие соединения.").format(port)
    raise FlowError(_t("Проверка порта не удалась. Повторите позже."))


def inspect(source, *, cancel=None):
    """Read torrent contents in Flow's isolated session before queueing payload data."""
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
