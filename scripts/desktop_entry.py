"""Only the frozen application uses this entry point."""
import asyncio
import os
import sys
import tempfile


async def check_setup():
    from flow.config import init_paths
    from flow.menu_ui import Workspace
    from flow.setup_view import QuickSetup, PACKAGES

    init_paths()
    # Exercise the packaged resources and the actual menu protocol offline.
    # Never scan volumes, launch services or request an account in this probe.
    QuickSetup.scan = lambda self: None
    QuickSetup.check_packages = lambda self, selected: self.show_packages(dict.fromkeys(("brew", *PACKAGES), "missing"), selected)
    app = Workspace()
    app.storage_refresh = lambda: None
    async with app.run_test(size=(140, 45)) as pilot:
        async with asyncio.timeout(8):
            while (app.view()["modal"] != "QuickSetup"
                   or not any(f["key"] == "setup-youtube-note" for f in app.view()["fields"])):
                await pilot.pause(.05)
        page = app.view()
        assert page["modal"] == "QuickSetup", page["modal"]
        assert any(f["key"] == "setup-youtube-note" for f in page["fields"])
        app.screen.action_skip()
        async with asyncio.timeout(8):
            # Textual removes the sheet before delivering its completion.
            # Wait for both so shutdown cannot hide a late focus change.
            while app.view()["modal"] or app.show_welcome:
                await pilot.pause(.05)
        assert app.apply({"op": "tab", "value": "queue"})
        async with asyncio.timeout(8):
            while app.view()["page"] != "queue" or app.view()["modal"]:
                await pilot.pause(.05)
        assert app.view()["page"] == "queue" and not app.view()["modal"]
    print("Offline setup and queue OK")


if sys.argv[1:] == ["--check-ui"]:
    with tempfile.TemporaryDirectory() as home:
        os.environ.update(HOME=home, FLOW_HOME=home, PATH="/usr/bin:/bin")
        asyncio.run(check_setup())
else:
    from flow.desktop import launch
    launch()
