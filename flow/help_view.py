"""Three reading lengths for the same help, without leaving the terminal."""
from pathlib import Path

from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Markdown


class HelpView(Vertical):
    def compose(self):
        with Horizontal(id="help-nav"):
            yield Button("Ещё короче / подробнее…", id="help-more", classes="text-action")
            yield Button("← К обычной справке", id="help-home", classes="text-action")
        with Horizontal(id="help-levels"):
            yield Button("Если лень читать", id="help-brief", classes="text-action")
            yield Button("Хочу знать всё", id="help-detailed", classes="text-action")
        with VerticalScroll(id="help-scroll"):
            yield Markdown(id="help-content")

    def on_mount(self):
        self.show_page("basic")

    def show_page(self, page):
        self.page = page
        source = {"basic": "help-basic.md", "brief": "help-brief.md", "detailed": "help.md"}[page]
        self.query_one("#help-content", Markdown).update(Path(__file__).with_name(source).read_text())
        self.query_one("#help-more").display = page == "basic"
        self.query_one("#help-home").display = page != "basic"
        self.query_one("#help-levels").display = False
        self.query_one("#help-scroll", VerticalScroll).scroll_home(animate=False)

    @on(Button.Pressed)
    def navigate(self, event):
        event.stop()
        action = event.button.id
        if action == "help-more":
            levels = self.query_one("#help-levels")
            levels.display = not levels.display
        else:
            self.show_page({"help-home": "basic", "help-brief": "brief", "help-detailed": "detailed"}[action])
