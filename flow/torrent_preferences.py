"""Torrent policy labels shared by the menu, the terminal and scripts."""
from .i18n import translate as _t


def upload_choices(current):
    # Preserve custom CLI limits when editing unrelated settings.
    rates = sorted({1, 16, 64, 256, 1024, current} - {0})
    return [(_t("Без ограничений"), "0")] + [(_t("{} КБ/с").format(rate), str(rate)) for rate in rates]


def sharing_notice(limit):
    if limit:
        return _t("При скачивании возможна отдача до {} КБ/с. После загрузки раздача остановится.").format(limit)
    return _t("При скачивании возможна отдача без ограничения скорости. После загрузки раздача остановится.")


def mapping_consent():
    return _t("Разрешить Transmission автоматически открывать порт на роутере? "
              "Другие участники смогут подключаться к торрент-клиенту из интернета. "
              "Настройку можно выключить в разделе «Торренты».")


def check_notice():
    return _t("При проверке внешний сервис Transmission увидит ваш IP-адрес и номер порта.")


def mapping_warning():
    return _t("Настройка сохранена, но Transmission не подтвердил изменение порта. "
              "После завершения загрузок перезапустите Flow и проверьте порт.")
