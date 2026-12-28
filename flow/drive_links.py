"""Read-only libraries rooted at a Google Drive share. Never fetch the pasted URL.

Only the connected Drive client sees resource keys. The local player and queue use
opaque paths so duplicate names (and names containing slashes) remain distinct.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .config import HOME
from .drive_upload import API, Drive, remote_config
from .i18n import translate as _t
from .safety import FlowError, NetworkInterruption, filename, remote, safe_relative

_FOLDER = "application/vnd.google-apps.folder"
_FIELDS = ("id,name,mimeType,size,modifiedTime,md5Checksum,trashed,resourceKey,driveId,"
           "parents,capabilities(canDownload,canListChildren)")
_FILES = API + "/drive/v3/files"
_ROOT = re.compile(r"flowshare-[0-9a-f]{32}:")
_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
_INVALID = _t("Вставьте ссылку на файл или папку Google Диска.")
_DENIED = _t("Нет доступа к файлу или папке. Проверьте ссылку и аккаунт Google Диска.")
_MISSING = _t("Общая папка недоступна. Откройте ссылку заново.")
_RETRY = _t("Не удалось получить данные Google Диска. Повторите позже.")


class MissingLink(FlowError):
    """A local reference or a previously listed child no longer exists."""


def parse_link(url):
    """Extract only a Drive ID and optional key, including Google email wrappers."""
    if not isinstance(url, str) or len(url) > 8192:
        raise FlowError(_INVALID)
    for attempt in range(2):
        url = url.strip()
        if any(ord(c) < 32 for c in url):
            break
        try:
            link = urlsplit(url)
            if link.scheme != "https" or link.netloc.lower() != link.hostname:
                break
            query = parse_qs(link.query, max_num_fields=64)
        except ValueError:
            break
        if not attempt and link.hostname in ("www.google.com", "google.com") and link.path == "/url":
            url = (query.get("q") or query.get("url") or [""])[0]
            continue
        if link.hostname not in ("drive.google.com", "docs.google.com"):
            break
        path = re.sub(r"^/a/[^/]+/", "/", unquote(link.path)).rstrip("/")
        match = re.fullmatch(
            r"/(?:(?:drive|file|document|spreadsheets|presentation|forms|drawings)/)?"
            r"(?:u/\d+/|mobile/)?(?:folders|d)/([^/]+)(?:/(?:view|edit|preview|copy|download|present|viewform))?",
            path)
        if match:
            item = match[1]
        elif re.fullmatch(r"/(?:drive/)?(?:u/\d+/)?(?:open|uc|folderview)", path) and len(query.get("id", [])) == 1:
            item = query["id"][0]
        else:
            break
        keys = query.get("resourcekey", []) + query.get("resourceKey", [])
        if _ID.fullmatch(item) and (not keys or len(keys) == 1 and _ID.fullmatch(keys[0])):
            return item, keys[0] if keys else ""
        break
    raise FlowError(_INVALID)


def is_shared(path):
    return isinstance(path, str) and bool(_ROOT.match(path))


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _component(row):
    suffix = Path(row['name']).suffix if row['mimeType'] != _FOLDER else ''
    return _digest(row['id']) + (suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,16}", suffix) else '')


def _registry(root, parent=None):
    if not _ROOT.fullmatch(root):
        raise MissingLink(_MISSING)
    folder = HOME / "credentials" / "drive-links" / root[:-1]
    if any(p.is_symlink() for p in (folder, folder.parent, folder.parent.parent)):
        raise MissingLink(_MISSING)
    return folder / ((_digest(parent) if parent else "source") + ".json")


def _write(path, value):
    try:
        for folder in (path.parents[2], path.parents[1], path.parent):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    except OSError:
        raise MissingLink(_MISSING) from None


@lru_cache(maxsize=12)
def _load(path, inode, stamp):
    return json.loads(path.read_text(encoding="utf-8"))


def _read(path):
    try:
        stat = path.lstat()
        if not path.is_symlink() and path.is_file():
            value = _load(path, stat.st_ino, stat.st_mtime_ns)
            if isinstance(value, dict):
                return value
    except (OSError, ValueError):
        pass
    raise MissingLink(_MISSING)


def _node(row, key=""):
    if not (isinstance(row, dict) and isinstance(row.get("id"), str) and _ID.fullmatch(row["id"])
            and isinstance(row.get("name"), str) and isinstance(row.get("mimeType"), str)):
        raise FlowError(_RETRY)
    resource = row.get("resourceKey") or key
    if resource and (not isinstance(resource, str) or not _ID.fullmatch(resource)):
        raise FlowError(_RETRY)
    return dict(id=row["id"], name=row["name"], mimeType=row["mimeType"], resourceKey=resource)


def _source(root):
    value = _read(_registry(root))
    name = value.get("remote")
    if (not isinstance(name, str) or not remote(name) or name.partition(":")[2] or
            not isinstance(value.get("account"), str)):
        raise MissingLink(_MISSING)
    return value, _node(value)


def _resolve(path):
    """Resolve only IDs returned by listing this library, never arbitrary user IDs."""
    root, _, rel = path.partition(":")
    root += ":"
    source, node = _source(root)
    chain = [node]
    if rel:
        for part in safe_relative(rel).split("/"):
            if node["mimeType"] == _FOLDER:
                child = _read(_registry(root, node["id"])).get(part)
                if not child:
                    raise MissingLink(_MISSING)
                node = _node(child)
                chain.append(node)
            elif len(chain) != 1 or "/" in rel:
                raise MissingLink(_MISSING)
            if part != _component(node):
                raise MissingLink(_MISSING)
    return root, source, chain


def title(root):
    return filename(_source(root)[1]["name"])


def is_file(root):
    return _source(root)[1]["mimeType"] != _FOLDER


def folder_title(root, path):
    return "/".join(filename(node["name"]) for node in _resolve(root + path)[2][1:])


def web_url(path):
    try:
        node = _resolve(path)[2][-1]
    except FlowError:
        return None
    params = {"id": node["id"]}
    if node["resourceKey"]:
        params["resourcekey"] = node["resourceKey"]
    return "https://drive.google.com/open?" + urlencode(params)


def _headers(nodes):
    pairs = [n["id"] + "/" + n["resourceKey"] for n in nodes if n["resourceKey"]]
    return {"X-Goog-Drive-Resource-Keys": ",".join(pairs)} if pairs else {}


@contextmanager
def _client(name, account=None):
    if not remote(name) or not (settings := remote_config(name)):
        raise FlowError(_t("Подключите Google Диск в настройках Flow и откройте ссылку снова."))
    drive = Drive(name, settings)
    try:
        # An imported, short-lived token might not have a refresh token. Never
        # allow two such connections to reuse the same account fingerprint.
        if not json.loads(settings["token"]).get("refresh_token"):
            drive.account = _digest(drive.account + "/" + drive.token)
        if account is not None and account != drive.account:
            raise FlowError(_t("Аккаунт Google Диска изменился. Откройте ссылку заново."))
        yield drive
    finally:
        drive.close()


def _request(drive, url, nodes, **params):
    try:
        response = drive.request("GET", url, params={"supportsAllDrives": "true", **params}, headers=_headers(nodes))
    except ConnectionError:
        raise NetworkInterruption(_RETRY) from None
    except FlowError:
        raise FlowError(_DENIED) from None
    if response.status_code in (404, 410):
        raise MissingLink(_DENIED)
    if response.status_code != 200:
        raise FlowError(_DENIED)
    try:
        body = response.json()
        if isinstance(body, dict):
            return body
    except ValueError:
        pass
    raise FlowError(_RETRY)


def _get(drive, nodes):
    item = nodes[-1]["id"]
    row = _request(drive, _FILES + "/" + item, nodes, fields=_FIELDS)
    if (row.get("trashed") or row.get("id") != item or len(nodes) > 1 and
            (not isinstance(row.get("parents"), list) or nodes[-2]["id"] not in row["parents"])):
        raise FlowError(_DENIED)
    _node(row)
    return row


def open_link(url, remote):
    item, key = parse_link(url)
    name = remote.partition(":")[0] + ":"
    with _client(name) as drive:
        row = _get(drive, [dict(id=item, resourceKey=key)])
        root = "flowshare-" + _digest(f"{name}/{drive.account}/{item}") + ":"
        _write(_registry(root), dict(remote=name, account=drive.account, **_node(row, key)))
        return root


def _entry(row):
    node = _node(row)
    directory = row["mimeType"] == _FOLDER
    caps = row.get("capabilities")
    can = isinstance(caps, dict) and caps.get("canDownload") is True
    size = row.get("size")
    if size is not None and not re.fullmatch(r"[0-9]{1,19}", str(size)):
        raise FlowError(_RETRY)
    reason = ""
    if not directory:
        if not can:
            reason = _t("Владелец запретил скачивание. Откройте файл на Google Диске.")
        elif row["mimeType"].startswith("application/vnd.google-apps.") or row.get("size") is None:
            reason = _t("Откройте файл на Google Диске и экспортируйте его в нужном формате.")
    return dict(Name=filename(row["name"]), Path=_component(node), ID=row["id"], IsDir=directory,
                Size=int(size or 0), ModTime=row.get("modifiedTime", ""), MimeType=row["mimeType"],
                Hashes={"md5": row["md5Checksum"]} if row.get("md5Checksum") else {},
                CanDownload=can and not reason, Unavailable=reason)


def list_folder(path):
    root, source, nodes = _resolve(path)
    with _client(source["remote"], source["account"]) as drive:
        row = _get(drive, nodes)
        if row["mimeType"] != _FOLDER:
            if path == root:
                return [_entry(row)]
            raise MissingLink(_MISSING)
        if not isinstance(row.get("capabilities", {}), dict) or row.get("capabilities", {}).get("canListChildren") is False:
            raise FlowError(_DENIED)
        folder = row["id"]
        params = dict(q=f"'{folder}' in parents and trashed = false", pageSize=1000,
                      includeItemsFromAllDrives="true", fields=f"nextPageToken,incompleteSearch,files({_FIELDS})")
        if row.get("driveId"):
            params.update(corpora="drive", driveId=row["driveId"])
        items, index, seen = [], {}, set()
        while True:
            data = _request(drive, _FILES, nodes, **params)
            if data.get("incompleteSearch") or not isinstance(data.get("files"), list):
                raise FlowError(_RETRY)
            for child in data["files"]:
                if not isinstance(child, dict):
                    raise FlowError(_RETRY)
                if child.get("trashed"):
                    continue
                item = _entry(child)
                if item["Path"] not in index:
                    index[item["Path"]] = _node(child)
                    items.append(item)
            token = data.get("nextPageToken")
            if not token:
                break
            if not isinstance(token, str) or token in seen or len(seen) >= 1000:
                raise FlowError(_RETRY)
            seen.add(token)
            params["pageToken"] = token
        _write(_registry(root, folder), index)
        return items


def stat_file(path):
    _, source, nodes = _resolve(path)
    with _client(source["remote"], source["account"]) as drive:
        return _entry(_get(drive, nodes))


def read_info(path):
    """Return metadata and private range-reader parameters from one live check."""
    _, source, nodes = _resolve(path)
    with _client(source["remote"], source["account"]) as drive:
        row = _get(drive, nodes)
        item = _entry(row)
        if item["IsDir"] or item["Unavailable"]:
            raise FlowError(item["Unavailable"] or _DENIED)
        headers = _headers([_node(row, nodes[-1]["resourceKey"])])
        return item, (source["remote"], drive.settings, headers)


def media_access(path, info):
    """Recheck access and identity before opening the authenticated range reader."""
    item, access = read_info(path)
    if not info.get("ID") or any(info[k] != item[k] for k in ("ID", "Size", "ModTime") if k in info):
        raise FlowError(_t("Файл на Google Диске изменился. Откройте его заново."))
    return access
