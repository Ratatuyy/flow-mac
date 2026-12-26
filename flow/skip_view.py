"""Shared Flow Skip controls. Only the selected preview can issue a lookup."""
from urllib.parse import urlsplit

from textual import on, work
from textual.widgets import Button, Checkbox, Collapsible, DataTable, Select, Static, TextArea

from . import skip
from .i18n import translate as _t


def youtube(text):
    for line in text.splitlines():
        try:
            if urlsplit(line.strip()).hostname in ("youtu.be", "youtube.com", "www.youtube.com",
                                                  "m.youtube.com", "music.youtube.com"):
                return True
        except ValueError:
            continue
    return False


class Summary(Static):
    info = None

    def show_marks(self, data):
        if self.info == data:
            return
        self.info = data
        if not data["available"]:
            self.update(_t("SponsorBlock недоступен. Интеграции останутся в видео."))
        elif not data["duration"]:
            self.update(_t("Ждём длительность видео"))
        elif not data["candidates"]:
            self.update(_t("Для выбранных категорий меток нет. Видео останется целым."))
        else:
            lines = [self.caption(), self.lengths()]
            for a, b, c in data["segments"]:
                lines.append(f"{skip.clock(a)} – {skip.clock(b)}  {skip.CATEGORIES[c]}")
            self.update("\n".join(lines + ["SponsorBlock · CC BY-NC-SA 4.0"]))

    def caption(self):
        return _t("Фрагментов {} · {}").format(len(self.info["spans"]), skip.clock(self.info["total"]))

    def lengths(self):
        duration = self.info["duration"]
        return _t("Всего {} · без вставок {}").format(skip.clock(duration), skip.clock(duration-self.info["total"]))

    def native(self):
        d = self.info
        if not d or not d["candidates"]:
            return {}
        rows = [[str(a), str(b), skip.CATEGORIES[c], skip.clock(b-a), skip.clock(a), skip.clock(b),
                 "off" if skip.key((a, b, c)) in d["excluded"] else "on"] for a, b, c in d["candidates"]]
        return dict(facts=dict(caption=self.caption(), lengths=self.lengths(), duration=str(d["duration"])), rows=rows)


class Options(Collapsible):
    def __init__(self, cfg):
        self.cache = {}
        self.excluded = {}
        self.pending = ""
        self.active = ""
        self.entries = None
        super().__init__(
            Select([(v, k) for k, v in skip.MODES.items()], value=cfg["skip_mode"], allow_blank=False, id="skip-mode"),
            Static("", id="skip-tip", classes="muted"),
            Collapsible(*(Checkbox(title, value=cfg["skip_"+k], id="skip-"+k) for k, title in skip.CATEGORIES.items()),
                        title=_t("Какие фрагменты"), id="skip-categories"),
            title=_t("Рекламные интеграции"), id="skip-options")

    def reset_options(self, cfg):
        self.cache.clear()
        self.excluded.clear()
        self.pending = self.active = ""
        self.entries = None
        self.collapsed = True
        self.query_one("#skip-categories", Collapsible).collapsed = True
        self.app.query_one("#skip-inspection", Collapsible).collapsed = True
        for key in skip.DEFAULTS:
            self.query_one("#"+key.replace("_", "-")).value = cfg[key]

    def options(self, source=""):
        values = {key: self.query_one("#"+key.replace("_", "-")).value for key in skip.DEFAULTS}
        video = skip.youtube_video_id(source)
        if video and values["skip_mode"] != "original":
            values["skip_excluded"] = sorted(self.excluded.get(video, set()))
            if self.cache.get(video) is not None:
                values["skip_snapshot"] = self.cache[video]
        return values

    def refresh_visible(self):
        app = self.app
        self.display = (app.query_one("#source-kind", Select).value == "link"
                        and not app.query_one("#audio-only", Checkbox).value
                        and youtube(app.query_one("#sources", TextArea).text))
        self.refresh_preview()

    @on(Checkbox.Changed)
    @on(Select.Changed)
    def mode_changed(self):
        if self.is_attached and self.app.query("#skip-inspection"):
            self.refresh_preview()

    def refresh_preview(self):
        app = self.app
        if not self.is_attached or not app.query("#skip-inspection"):
            return
        opts = self.options()
        mode = opts["skip_mode"]
        self.query_one("#skip-categories").display = mode != "original"
        tip = self.query_one("#skip-tip", Static)
        tip.update({"original": _t("Файл без изменений."),
                    "smart": _t("Главы в файле и автоматический пропуск в IINA с Flow Skip."),
                    "cut": _t("Удалить отмеченные фрагменты. Видео и звук будут перекодированы.")}[mode])
        i = app.query_one("#analysis", DataTable).cursor_row
        item = app.results[i]["item"] if self.display and 0 <= i < len(app.results) else {}
        video = skip.youtube_video_id(item.get("webpage_url", ""))
        preview = app.query_one("#skip-inspection", Collapsible)
        preview.display = bool(video)
        self.active = video
        if not video or preview.collapsed:
            return
        summary = app.query_one("#skip-summary", Summary)
        toggle = app.query_one("#skip-exclude", Select)
        refresh = app.query_one("#skip-reload", Button)
        refresh.display = video in self.cache
        if video not in self.cache:
            toggle.display = False
            summary.info = None
            summary.update(_t("Ищем метки SponsorBlock…"))
            if self.pending != video:
                self.pending = video
                self.set_timer(.18, lambda: self.lookup(video) if self.pending == video and self.is_attached else None)
            return
        duration = (item.get("_size") or {}).get("duration") or item.get("duration")
        data = skip.report(video, duration, self.options(item["webpage_url"]), self.cache[video])
        summary.show_marks(data)
        toggle.display = bool(data["candidates"] and mode != "original")
        if toggle.display and self.entries != data:
            self.entries = data
            toggle.set_options([
                (("✓  " if m in data["segments"] else "–  ") + skip.clock(m[0]) + " · " + skip.CATEGORIES[m[2]],
                 video + ":" + skip.key(m)) for m in data["candidates"]])

    def toggle(self, value):
        video, _, key = value.partition(":")
        if video == self.active and self.entries and key in {skip.key(m) for m in self.entries["candidates"]}:
            self.excluded.setdefault(video, set()).symmetric_difference_update({key})
            self.refresh_preview()

    @work(thread=True, exclusive=True)
    def lookup(self, video):
        raw = skip.fetch(video)
        if self.is_attached:
            self.app.call_from_thread(self.receive, video, raw)

    def receive(self, video, raw):
        if self.pending != video or not self.is_attached:
            return
        self.pending = ""
        self.cache[video] = raw
        self.refresh_preview()
