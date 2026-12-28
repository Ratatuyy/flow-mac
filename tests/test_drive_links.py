"""Shared libraries use synthetic Drive responses, never real accounts."""
import json
import os

import httpx
import pytest

from flow import drive_links as links
from flow.safety import FlowError, NetworkInterruption, join


@pytest.mark.parametrize("address", [
    "drive.google.com/drive/folders/item_ID?usp=sharing",
    "drive.google.com/drive/u/1/folders/item_ID/",
    "drive.google.com/file/d/item_ID/view?usp=drive_link",
    "drive.google.com/file/u/0/d/item_ID/preview",
    "drive.google.com/open?id=item_ID",
    "drive.google.com/uc?export=download&id=item_ID",
    "docs.google.com/document/d/item_ID/edit#heading=h.a",
    "docs.google.com/spreadsheets/d/item_ID/edit?gid=44",
    "docs.google.com/a/example.org/presentation/d/item_ID/present",
    "www.google.com/url?q=https%3A%2F%2Fdrive.google.com%2Fopen%3Fid%3Ditem_ID",
])
def test_valid_address_forms(address):
    assert links.parse_link("https://" + address) == ("item_ID", "")


@pytest.mark.parametrize("url", [
    "http://drive.google.com/open?id=file", "https://drive.google.com.invalid/open?id=file",
    "https://drive.google.com@localhost/open?id=file", "https://drive.google.com:81/open?id=file",
    "https://drive.google.com/drive/my-drive", "https://drive.google.com/drive/folders/..",
    "https://drive.google.com/open?id=a&id=b", "https://drive.google.com/open?id=file%2Fbad",
    "https://drive.google.com/open?id=file&resourcekey=a%0Ab", "https://drive.google.com/open?id=file&resourcekey=a,b",
    "https://drive.google.com/open?id=file&resourcekey=a&resourceKey=b", "https://drive.google.com/open?id=cc\ndd",
    "https://www.google.com/url?q=https%3A%2F%2Ffake.invalid%2Fd%2Fitem", "", None,
])
def test_no_arbitrary_fetch_or_secret_in_errors(url, monkeypatch):
    monkeypatch.setattr(links, "remote_config", lambda name: pytest.fail("invalid link contacted Drive"))
    with pytest.raises(FlowError, match="Вставьте"):
        links.open_link(url, "test:")


def item(uid, name, *, mime="video/mp4", parent=None, **kwargs):
    return dict(id=uid, name=name, mimeType=mime, parents=[parent] if parent else [],
                size="73", md5Checksum="a" * 32, modifiedTime="test-time",
                capabilities={"canDownload": True}, **kwargs)


@pytest.fixture
def drive(tmp_path, monkeypatch):
    records = {
        "rootId": item("rootId", "Shared", mime=links._FOLDER, driveId="team"),
        "series": item("series", "Shows", mime=links._FOLDER, parent="rootId"),
        "one": item("one", "Clip.mp4", parent="rootId", resourceKey="child-key"),
        "two": item("two", "Clip.mp4", parent="rootId"),
        "movie": item("movie", "../Example/Movie.MKV", parent="series"),
        "sheet": item("sheet", "Budget", parent="series", mime="application/vnd.google-apps.spreadsheet"),
    }
    calls = []
    settings = dict(token=json.dumps(dict(access_token="synthetic-token", refresh_token="synthetic-refresh")))

    def respond(request):
        assert request.method == "GET"
        assert request.url.host == "www.googleapis.com"
        assert request.url.params["supportsAllDrives"] == "true"
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        calls.append(request)
        if request.url.path.endswith("/files"):
            folder = request.url.params["q"].split("'")[1]
            children = [v for v in records.values() if folder in v["parents"]]
            if folder == "rootId" and not request.url.params.get("pageToken"):
                return httpx.Response(200, json=dict(files=children[:1], nextPageToken="second"))
            return httpx.Response(200, json=dict(files=children[1:] if folder == "rootId" else children))
        record = records.get(request.url.path.split("/")[-1])
        return httpx.Response(200, json=record) if record else httpx.Response(404)

    monkeypatch.setattr(links, "HOME", tmp_path)
    monkeypatch.setattr(links, "remote_config", lambda name: settings if name == "test:" else None)
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    return records, calls, settings


def test_shared_drive_nested_links_are_stable_private_and_paginated(drive, tmp_path):
    records, calls, settings = drive
    url = "https://drive.google.com/drive/folders/rootId?resourcekey=secret-key&usp=sharing"
    root = links.open_link(url, "test:Other")
    assert links.is_shared(root) and links.is_shared(root + "movie")
    assert not links.is_file(root) and links.title(root) == "Shared"
    assert "rootId" not in root and "secret-key" not in root
    assert calls[0].headers["X-Goog-Drive-Resource-Keys"] == "rootId/secret-key"
    first = links.list_folder(root)
    assert [f["ID"] for f in first] == ["series", "one", "two"]
    assert calls[-1].url.params["pageToken"] == "second"
    assert calls[-1].url.params["driveId"] == "team"
    assert calls[-1].url.params["includeItemsFromAllDrives"] == "true"
    assert len({r["Path"] for r in first}) == 3 and first[1]["Path"].endswith(".mp4")
    assert "secret-key" not in json.dumps(first) and "child-key" not in json.dumps(first)
    path = join(root, first[1]["Path"])
    assert links.stat_file(path)["Hashes"]["md5"] == "a" * 32
    remote, opts, headers = links.media_access(path, first[1])
    assert remote == "test:" and opts == settings
    assert "one/child-key" in headers["X-Goog-Drive-Resource-Keys"]
    assert "resourcekey=child-key" in links.web_url(path)
    assert all("secret-key" not in str(call.url) for call in calls)
    folder = first[0]["Path"]
    movie, sheet = links.list_folder(join(root, folder))
    assert "/" not in movie["Path"] and movie["Path"].endswith(".MKV")
    assert not sheet["CanDownload"] and sheet["Unavailable"]
    assert links.web_url(join(join(root, folder), sheet["Path"])) == "https://drive.google.com/open?id=sheet"
    links._load.cache_clear()
    assert links.folder_title(root, folder) == "Shows"
    assert links.title(root) == "Shared"
    assert links.open_link(url, "test:") == root
    for path in (tmp_path / "credentials").rglob("*.json"):
        assert os.stat(path).st_mode & 0o077 == 0
        assert not any(v in path.read_text() for v in (url, "synthetic-refresh", "synthetic-token"))
    assert os.stat(tmp_path / "credentials" / "drive-links").st_mode & 0o077 == 0


def test_single_file_uses_one_entry_and_rechecks_account_and_access(drive):
    records, calls, settings = drive
    root = links.open_link("https://drive.google.com/file/d/one/view", "test:")
    assert links.is_file(root)
    (entry,) = links.list_folder(root)
    path = join(root, entry["Path"])
    assert links.stat_file(path) == entry
    count = len(calls)
    live, (name, _, headers) = links.read_info(path)
    assert live == entry and name == "test:" and headers == {"X-Goog-Drive-Resource-Keys": "one/child-key"}
    assert len(calls) == count + 1
    assert links.web_url(root) == "https://drive.google.com/open?id=one&resourcekey=child-key"
    with pytest.raises(FlowError):
        links.media_access(path, {**entry, "ID": "two"})
    records["one"]["capabilities"]["canDownload"] = False
    assert not links.stat_file(path)["CanDownload"]
    with pytest.raises(FlowError, match="Владелец"):
        links.media_access(path, entry)
    settings["token"] = json.dumps(dict(access_token="synthetic-token", refresh_token="different"))
    count = len(calls)
    with pytest.raises(FlowError, match="Аккаунт"):
        links.list_folder(root)
    assert len(calls) == count


def test_unlisted_moved_and_stale_files_cannot_be_opened(drive):
    records, calls, _ = drive
    root = links.open_link("https://drive.google.com/open?id=rootId", "test:")
    _, first, other = links.list_folder(root)
    for key in ("../file", "not-a-member", links._component(records["movie"])):
        assert links.web_url(join(root, "") + key) is None
    records["one"]["parents"] = ["otherFolder"]
    with pytest.raises(FlowError):
        links.media_access(join(root, first["Path"]), first)
    records["two"]["size"] = "94"
    with pytest.raises(FlowError, match="изменился"):
        links.media_access(join(root, other["Path"]), other)
    del records["rootId"]
    with pytest.raises(FlowError, match="Нет доступа"):
        links.list_folder(root)
    assert all(call.url.host == "www.googleapis.com" for call in calls)


@pytest.mark.parametrize("page", [
    {"files": [], "nextPageToken": "repeat"},
    {"files": [], "incompleteSearch": True},
    {"files": [None]},
    {"files": [item(None, "bad")]},
    {"files": [item("bad", "x") | {"size": "-12"}]},
])
def test_failed_refresh_keeps_private_index_intact(drive, monkeypatch, page):
    root = links.open_link("https://drive.google.com/open?id=rootId", "test:")
    path = join(root, links.list_folder(root)[0]["Path"])
    before = links.web_url(path)
    request = links._request

    def faulty(client, url, nodes, **params):
        if url == links._FILES:
            return page
        return request(client, url, nodes, **params)

    monkeypatch.setattr(links, "_request", faulty)
    with pytest.raises(FlowError):
        links.list_folder(root)
    assert before and links.web_url(path) == before


def test_temporary_failure_has_safe_retryable_message(drive, monkeypatch):
    def outage(*args, **kwargs):
        raise ConnectionError("private-key")

    monkeypatch.setattr(links.Drive, "request", outage)
    with pytest.raises(NetworkInterruption) as error:
        links.open_link("https://drive.google.com/open?id=rootId&resourcekey=private-key", "test:")
    assert "private-key" not in str(error.value)


def test_access_token_only_import_is_bound_to_connection(drive):
    _, _, settings = drive
    settings["token"] = json.dumps({"access_token": "synthetic-token"})
    root = links.open_link("https://drive.google.com/open?id=rootId", "test:")
    settings["token"] = json.dumps({"access_token": "replacement"})
    with pytest.raises(FlowError, match="Аккаунт"):
        links.list_folder(root)
