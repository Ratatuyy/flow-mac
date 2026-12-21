"""Searchable task cards, with the short and complete guides one click away."""
from pathlib import Path

from rich.text import Text
from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Collapsible, Input, Markdown, Static


def words(value):
    aliases = {"флешка": "флеш", "флешки": "флеш", "флешку": "флеш", "торренты": "торрент",
               "ютуб": "youtube", "рутуб": "rutube", "вк": "vk", "гугл": "google", "гугла": "google",
               "хоумбрю": "homebrew", "айна": "iina", "иина": "iina", "плеер": "iina",
               "сжать": "сжатие", "память": "места", "ошибки": "ошибка"}
    return [aliases.get(term, term) for term in value.casefold().replace("ё", "е").split()]


def topics():
    source = Path(__file__).with_name("help-basic.md").read_text()
    for block in source.split("\n## ")[1:]:
        title, path, answer = block.strip().split("\n", 2)
        yield title, path, answer


class HelpView(Vertical):
    def compose(self):
        with Horizontal(id="help-nav"):
            yield Button("Быстрая настройка", id="help-setup", classes="text-action")
            yield Button("Кратко / подробно…", id="help-more", classes="text-action")
            yield Button("← К вопросам", id="help-home", classes="text-action")
        with Horizontal(id="help-levels"):
            yield Button("Если лень читать", id="help-brief", classes="text-action")
            yield Button("Хочу знать всё", id="help-detailed", classes="text-action")
        yield Input(placeholder="Найти ответ  ·  размер, флешка, IINA, пауза…", id="help-search")
        with VerticalScroll(id="help-scroll"):
            with Vertical(id="help-questions"):
                yield Static("Как работает Flow", id="help-heading", classes="section")
                yield Static("①  Файл или ссылка    →    ②  Папка    →    ③  Начать загрузку", id="help-map")
                yield Static("Следите за прогрессом в «Очереди». Сжатие по умолчанию выключено.", id="help-hint")
                self.index = []
                for i, (title, path, answer) in enumerate(topics()):
                    self.index.append(words(" ".join((title, path, answer))))
                    with Collapsible(title=title, id=f"faq-{i}"):
                        yield Static(Text(path), classes="help-route")
                        yield Static(Text(answer))
                yield Static("Попробуйте одно слово, например «диск», или откройте подробную инструкцию.", id="help-empty")
            yield Markdown(id="help-content")

    def on_mount(self):
        self.show_page("basic")

    def show_page(self, page):
        self.page = page
        basic = page == "basic"
        for name in ("setup", "more", "search", "questions"):
            self.query_one("#help-" + name).display = basic
        self.query_one("#help-home").display = not basic
        self.query_one("#help-levels").display = False
        content = self.query_one("#help-content", Markdown)
        content.display = not basic
        if basic:
            self.query_one("#help-search", Input).value = ""
            self.filter_topics()
        else:
            source = "help-brief.md" if page == "brief" else "help.md"
            content.update(Path(__file__).with_name(source).read_text())
        self.query_one("#help-scroll", VerticalScroll).scroll_home(animate=False)

    @on(Input.Changed, "#help-search")
    def filter_topics(self):
        terms = words(self.query_one("#help-search", Input).value)
        matches = []
        for card, index in zip(self.query(Collapsible), self.index, strict=True):
            card.display = all(any(term in w for w in index) for term in terms)
            if card.display:
                matches.append(card)
            card.collapsed = True
        if terms and len(matches) == 1:
            matches[0].collapsed = False
        self.query_one("#help-empty").display = not matches
        for name in ("heading", "map", "hint"):
            self.query_one("#help-" + name).display = not terms
        self.query_one("#help-scroll", VerticalScroll).scroll_home(animate=False)

    @on(Button.Pressed)
    def navigate(self, event):
        event.stop()
        action = event.button.id
        if action == "help-setup":
            self.app.open_setup()
        elif action == "help-more":
            levels = self.query_one("#help-levels")
            levels.display = not levels.display
        else:
            self.show_page({"help-home": "basic", "help-brief": "brief", "help-detailed": "detailed"}[action])
