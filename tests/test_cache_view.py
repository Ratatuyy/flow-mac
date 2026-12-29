"""Cache actions use the same controller and confirmation in both interfaces."""
import asyncio
import threading

import pytest

from flow import cache_storage as store
from flow.cache_view import CachePanel
from flow.config import save_config
from flow.menu_ui import Workspace

pytestmark = pytest.mark.asyncio


@pytest.fixture
def app(monkeypatch):
    save_config({"check_updates": False, "background": False})
    monkeypatch.setattr("flow.ui.remotes", lambda: [])
    monkeypatch.setattr("flow.capacity.mounted_volumes", lambda: [])
    return Workspace()


def sample():
    return store.Snapshot(sizes={"strips": 2_000_000, "browser": 1_000_000,
                                 "offline": 8_000_000, "protected": 4_000_000})


def fields(app):
    return {f["key"]: f for f in app.view()["fields"]}


def request(app, key, op="press", value=None):
    view = app.view()
    return dict(op=op, value=value, screen=view["screen"], revision=view["revision"],
                choices=view["choices"], id=fields(app)[key]["id"])


async def wait(pilot, ready):
    async with asyncio.timeout(5):
        while not ready():
            await pilot.pause(.025)


async def open_cache(app, pilot):
    assert app.apply(dict(op="tab", value="settings", id="cache"))
    await wait(pilot, lambda: "cache-chart" in fields(app) and not app.query_one(CachePanel).phase)


async def test_select_preview_cancel_confirm_and_rescan(app, monkeypatch):
    original = sample()
    calls = []
    main = threading.get_ident()

    def scan():
        assert threading.get_ident() != main
        return original

    def clear(snapshot, selected):
        assert threading.get_ident() != main
        calls.append((snapshot, selected))
        updated = sample()
        updated.sizes.update(offline=0, strips=0)
        return updated, 10_000_000

    monkeypatch.setattr(store, "scan", scan)
    monkeypatch.setattr(store, "clear", clear)
    async with app.run_test(size=(120, 45)) as pilot:
        await open_cache(app, pilot)
        items = fields(app)
        assert items["cache-chart"]["facts"]["total"] == "15,0 МБ"
        assert items["cache-chart"]["facts"]["available"] == "11,0 МБ"
        assert items["cache-strips"]["on"] and items["cache-browser"]["on"]
        assert not items["cache-offline"]["on"]
        assert items["cache-protected"]["kind"] == "text"
        assert not app.apply(request(app, "cache-protected", "check", True))
        assert "3,0 МБ" in items["cache-clear"]["text"]
        assert app.apply(request(app, "cache-all"))
        await wait(pilot, lambda: fields(app)["cache-offline"]["on"])
        assert app.apply(request(app, "cache-browser", "check", False))
        await wait(pilot, lambda: "10,0 МБ" in fields(app)["cache-clear"]["text"])
        assert app.apply(request(app, "cache-clear"))
        await wait(pilot, lambda: app.view()["modal"] == "Confirm")
        prompt = app.screen.message
        assert "Google" in prompt and "без сети" in prompt and "10,0 МБ" in prompt
        assert not calls and app.screen.destructive
        assert app.apply(request(app, "no"))
        await wait(pilot, lambda: not app.view()["modal"])
        assert not calls
        stale = request(app, "cache-clear")
        assert app.apply(stale)
        await wait(pilot, lambda: app.view()["modal"] == "Confirm")
        assert app.apply(request(app, "yes"))
        await wait(pilot, lambda: calls and not app.view()["modal"] and not app.query_one(CachePanel).phase)
        assert calls == [(original, {"offline", "strips"})]
        assert not app.apply(stale)
        assert fields(app)["cache-clear"]["disabled"]
        assert "10,0 МБ" in fields(app)["cache-notice"]["text"]
        assert fields(app)["cache-chart"]["facts"]["total"] == "5,0 МБ"


async def test_cache_scan_does_not_block_or_run_on_startup_or_after_close(app, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_scan():
        calls.append(1)
        started.set()
        release.wait(timeout=5)
        return sample()

    monkeypatch.setattr(store, "scan", slow_scan)
    try:
        async with app.run_test(size=(120, 45)) as pilot:
            assert not started.is_set()
            assert app.apply(dict(op="tab", value="settings", id="cache"))
            await wait(pilot, started.is_set)
            assert fields(app)["cache-refresh"]["disabled"]
            assert fields(app)["cache-clear"]["disabled"]
            app.query_one(CachePanel).scan()
            assert calls == [1]
            assert app.apply(dict(op="tab", value="settings", id="look"))
            await wait(pilot, lambda: "cache-chart" not in fields(app))
            release.set()
            await wait(pilot, lambda: not app.query_one(CachePanel).phase)
            assert app.view()["page"] == "settings" and "cache-chart" not in fields(app)
    finally:
        release.set()


async def test_cache_errors_do_not_leak_paths_and_can_retry(app, monkeypatch):
    def failed():
        raise OSError("personal path")

    monkeypatch.setattr(store, "scan", failed)
    async with app.run_test(size=(110, 38)) as pilot:
        await open_cache(app, pilot)
        assert fields(app)["cache-clear"]["disabled"]
        assert "personal path" not in str(app.view())
        assert "Обновите" in fields(app)["cache-notice"]["text"]
        monkeypatch.setattr(store, "scan", store.Snapshot)
        assert app.apply(request(app, "cache-refresh"))
        await wait(pilot, lambda: "Кэш пуст" in fields(app)["cache-notice"]["text"])
        assert fields(app)["cache-all"]["disabled"] and fields(app)["cache-clear"]["disabled"]
