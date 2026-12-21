import pytest
from textual import events
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static, TabbedContent

from flow.config import save_config
from flow.db import Database
from flow.help_view import HelpView
from flow.ui import FlowApp


@pytest.mark.parametrize('size', [(110, 42), (80, 24), (64, 22)])
async def test_compact_versions_preserve_plan_and_conditional_local_folder(monkeypatch, tmp_path, size):
    save_config({'destination': 'cloud:Films'})
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        assert not app.query('#variants-enabled, #variants-all, #variants-default, #variants-fhd')
        assert not app.query_one('#destination').display
        assert not app.query_one('#variants-local-folder').display
        assert app.query_one('#movie-folders', Checkbox).value
        assert app.query_one('#viewing-options') in app.query_one('#movie-folders').ancestors
        assert app.variant_options() == {'split_variants': False, 'video_variants': None}
        assert 'сжатие выключено' in str(app.query_one('#version-plan', Static).content)
        app.query_one('#variant-dest-high', Checkbox).value = True
        await pilot.pause()
        assert app.version_plan()['high'] == ['destination']
        assert 'сжатое до 4K' in str(app.query_one('#version-plan', Static).content)
        assert 'Копии версий на Mac не выбраны' in str(app.query_one('#version-plan', Static).content)
        # The same two columns remain aligned even when other form rows stack.
        app.query_one('#viewing-options', Collapsible).collapsed = False
        app.query_one('#variant-local-qhd', Checkbox).value = True
        await pilot.pause()
        assert app.query_one('#variants-format-options').region.y > app.query_one('#movie-folders').region.bottom
        assert app.query_one('#variants-local-folder').display
        assert app.query_one('#variant-local-qhd').region.x == app.query_one('#variant-local-high').region.x
        assert app.query_one('#variant-local-qhd').region.x > app.query_one('#variant-dest-qhd').region.x
        local = tmp_path / 'saved versions'
        local.mkdir()
        app.query_one('#variants-local-dir', Input).value = str(local)
        await pilot.pause()
        assert str(local) in str(app.query_one('#version-plan', Static).content)
        app.results = [{'selected': True, 'kind': 'direct', 'group': 'own', 'state': 'new',
                        'item': {'id': 'own', 'title': 'Own clip', 'webpage_url': 'https://example.test/own.mp4'}}]
        app.enqueue()
        job = Database().jobs()[0]
        assert job['options']['video_variants']['qhd'] == ['local']
        assert job['options']['video_variants']['high'] == ['destination']
        assert job['options']['variants_local_dir'] == str(local)
        assert job['options']['movie_folders']
        assert app.variant_options()['video_variants'] is None


async def test_no_version_marks_means_original_and_options_are_not_lost(monkeypatch, tmp_path):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    dest = tmp_path / 'destination'
    dest.mkdir()
    save_config({'destination': str(dest)})
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        for box in app.query('.variant-row Checkbox'):
            box.value = False
        await pilot.pause()
        assert app.version_plan() is None
        assert 'Без дополнительного сжатия' in str(app.query_one('#version-plan', Static).content)
        app.query_one('#edit-versions', Button).press()
        await pilot.pause()
        assert not app.query_one('#viewing-options', Collapsible).collapsed
        app.query_one('#variant-dest-high', Checkbox).value = True
        app.query_one('#audio-only', Checkbox).value = True
        await pilot.pause()
        assert app.version_plan() is None
        assert app.query_one('#variant-dest-high', Checkbox).value
        assert app.query_one('#variant-dest-high', Checkbox).disabled
        app.query_one('#audio-only', Checkbox).value = False
        await pilot.pause()
        assert app.version_plan()['high'] == ['destination']
        app.query_one('#variant-dest-high', Checkbox).value = False
        await pilot.pause()
        app.results = [{'selected': True, 'kind': 'direct', 'group': 'own', 'state': 'new',
                        'item': {'id': 'own', 'title': 'Own clip', 'webpage_url': 'https://example.test/own.mp4'}}]
        app.enqueue()
        job = Database().jobs()[0]
        assert job['options']['video_variants'] is None and not job['options']['split_variants']


async def test_source_gap_and_precise_wheel_scroll(monkeypatch):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    app = FlowApp()
    async with app.run_test(size=(100, 40)) as pilot:
        app.query_one('#source-kind', Select).value = 'torrent'
        await pilot.pause()
        assert app.query_one('#source-actions').region.y == app.query_one('#source-type-row').region.bottom + 1
        form = app.query_one('#new-form')
        app.query_one('#viewing-options', Collapsible).collapsed = False
        await pilot.pause()
        # Even framework-requested animated movement must stop immediately.
        form.scroll_to(y=8, animate=True, duration=2, immediate=True)
        assert form.scroll_y == 8
        before = form.scroll_y
        event = events.MouseScrollDown(form, x=10, y=10, delta_x=0, delta_y=0,
                                       button=0, shift=False, meta=False, ctrl=False)
        form.post_message(event)
        await pilot.pause(.1)
        assert form.scroll_y == before + 1
        assert form.scroll_target_y == form.scroll_y
        from textual.geometry import Region
        form.scroll_to_region(Region(0, 30, 10, 1), immediate=True)
        assert form.scroll_y == before + 1  # A pending automatic reveal cannot override the wheel.
        await pilot.pause(.3)
        assert form.scroll_y == before + 1


@pytest.mark.parametrize('size', [(110, 42), (64, 22)])
async def test_help_three_lengths_and_return_to_basic(monkeypatch, size):
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    app = FlowApp()
    async with app.run_test(size=size) as pilot:
        app.query_one('#tabs', TabbedContent).active = 'help'
        await pilot.pause()
        view = app.query_one(HelpView)
        assert view.page == 'basic'
        assert not view.query_one('#help-home').display
        assert await pilot.click('#help-more')
        await pilot.pause()
        assert view.query_one('#help-levels').display
        assert await pilot.click('#help-brief')
        await pilot.pause()
        assert view.page == 'brief'
        assert view.query_one('#help-home').display
        assert await pilot.click('#help-home')
        await pilot.pause()
        assert view.page == 'basic'
        view.query_one('#help-more', Button).press()
        await pilot.pause()
        view.query_one('#help-detailed', Button).press()
        await pilot.pause()
        assert view.page == 'detailed'
        assert view.query_one('#help-home').region.bottom < size[1]
        await pilot.press('f1')
        assert view.page == 'basic'
