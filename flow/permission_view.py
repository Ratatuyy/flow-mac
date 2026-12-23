"""Optional Safari guidance for setup and for both settings surfaces."""
from __future__ import annotations

import subprocess

from rich.text import Text
from textual import on, work
from textual.widgets import Button, Collapsible, Static

from . import mac_agent
from .i18n import translate as _t


class SafariAccess(Collapsible):
    def __init__(self, prefix="prefs"):
        self.prefix = prefix + "-access"
        content = [Static(_t("Для обычных загрузок этот шаг можно пропустить. Если YouTube требует вход, включите «Вход в YouTube через Safari» в диагностике и сохраните настройки."))]
        self.bundle = mac_agent.installed_bundle()
        if self.bundle:
            content.extend([
                Static(_t("Если macOS блокирует Safari, откройте настройки конфиденциальности. Добавьте показанную в Finder программу Flow.app кнопкой «+» или перетащите её в список. Не добавляйте Python.")),
                Static(_t("Полный доступ к диску шире доступа к Safari. Он распространяется на личные данные других программ и процессы, которые запускает Flow. Включайте его только если доверяете сборке.")),
                Button(_t("Показать Flow.app в Finder"), id=self.prefix + "-finder", classes="text-action"),
                Button(_t("Открыть «Полный доступ к диску»"), id=self.prefix + "-privacy", classes="text-action"),
                Static(_t("После изменения разрешений перезапустите Flow, когда очередь свободна. Проверьте ссылку в строке меню через «Размер и сведения». После обновления macOS может запросить разрешение снова.")),
            ])
        else:
            content.append(Static(_t("Отдельная Flow.app в этой установке недоступна. Не выдавайте доступ Python. Для сборки на Mac установите Command Line Tools и повторите установку Flow.")))
        content.append(Static("", id=self.prefix + "-status"))
        super().__init__(*content, title=_t("Как разрешить доступ к Safari на Mac?"), id=self.prefix)

    @on(Button.Pressed)
    def open_settings(self, event):
        event.stop()
        self.open_target(event.button.id)

    @work(thread=True, exclusive=True)
    def open_target(self, action):
        try:
            mac_agent.reveal(self.bundle, privacy=action == self.prefix + "-privacy")
            message = ""
        except (OSError, ValueError, subprocess.SubprocessError):
            message = _t("Не удалось проверить Flow.app или открыть окно. Перезапустите Flow. Не добавляйте в разрешения другие программы.")
        if self.is_mounted:
            self.app.call_from_thread(self.query_one("#" + self.prefix + "-status", Static).update, Text(message))
