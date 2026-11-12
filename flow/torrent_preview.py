"""Inspect local v1 torrent metadata without starting a client or using the network."""

from pathlib import Path

from .safety import FlowError, safe_relative


def _decode(data, pos=0, depth=0):
    if depth > 32:
        raise ValueError
    marker = data[pos:pos + 1]
    if marker in (b"d", b"l"):
        values = {} if marker == b"d" else []
        pos += 1
        while data[pos:pos + 1] != b"e":
            value, pos = _decode(data, pos, depth + 1)
            if isinstance(values, dict):
                if not isinstance(value, bytes) or value in values:
                    raise ValueError
                values[value], pos = _decode(data, pos, depth + 1)
            else:
                values.append(value)
        return values, pos + 1
    if marker == b"i":
        end = data.index(b"e", pos + 1)
        return int(data[pos + 1:end]), end + 1
    if b"0" <= marker <= b"9":
        colon = data.index(b":", pos)
        length = int(data[pos:colon])
        end = colon + 1 + length
        if length < 0 or end > len(data):
            raise ValueError
        return data[colon + 1:end], end
    raise ValueError


def _component(raw):
    if not isinstance(raw, bytes):
        raise ValueError
    name = raw.decode("utf-8", errors="replace")
    if not name or "/" in name:
        raise ValueError
    return safe_relative(name)


def _file(name, length):
    if not isinstance(length, int) or not 0 <= length <= 2**63 - 1:
        raise ValueError
    return {"name": name, "length": length}


def preview(path: Path):
    limit = 8 * 1024**2
    try:
        with path.open("rb") as source:
            data = source.read(limit + 1)
        if len(data) > limit:
            raise FlowError("Файл .torrent превышает лимит просмотра 8 МиБ.")
        metadata, end = _decode(data)
        if end != len(data):
            raise ValueError
        info = metadata[b"info"]
        name = _component(info.get(b"name.utf-8", info[b"name"]))
        if b"files" in info:
            files = []
            for entry in info[b"files"]:
                parts = entry.get(b"path.utf-8", entry[b"path"])
                if not isinstance(parts, list) or not parts:
                    raise ValueError
                relative = "/".join(_component(part) for part in parts)
                files.append(_file(f"{name}/{relative}", entry[b"length"]))
        elif b"length" in info:
            files = [_file(name, info[b"length"])]
        elif b"file tree" in info:
            raise FlowError("Локальный просмотр поддерживает .torrent с метаданными BitTorrent v1.")
        else:
            raise ValueError
        if not files:
            raise ValueError
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise FlowError("Не удалось прочитать список файлов из .torrent.") from exc
    return {"name": name, "files": files, "totalSize": sum(f["length"] for f in files), "preview_only": True}
