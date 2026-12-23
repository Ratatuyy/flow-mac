"""Short, localised recovery advice for the menu. Do not persist source responses."""
from . import i18n
from .safety import redacted


def temporary_failure(message):
    text = str(message).lower()
    if any(p in text for p in ("sign in", "not a bot", "forbidden", "429", "login required", "private video")):
        return False
    return any(p in text for p in ("timed out", "connection reset", "temporary failure in name resolution",
                                   "connection aborted", "http error 502", "http error 503", "http error 504"))


def explain(message):
    raw = redacted(str(message)).strip()
    text = raw.lower()

    def info(ru, en, action=""):
        title, steps = en if i18n.LANGUAGE == "en" else ru
        return dict(title=title, steps=steps, action=action)

    if "not a bot" in text or "не робот" in text:
        return info(
            ("YouTube просит подтвердить вход" if "youtube" in text else "Сайт просит подтвердить вход",
             "Откройте ролик в браузере и пройдите проверку. Flow работает отдельно от браузера. "
             "Если запрос повторяется, в диагностике укажите свой файл cookies в формате Netscape, сохраните настройки и повторите попытку. "
             "Не передавайте этот файл другим людям."),
            ("YouTube needs verification" if "youtube" in text else "The site needs verification",
             "Open the video in your browser and complete the check. Flow uses a separate session. "
             "If prompted again, select your own Netscape cookies file under Diagnostics, save and retry. Never share this file."),
            "tools")
    if any(p in text for p in ("private video", "members-only", "login required", "sign in to confirm", "age-restricted")):
        return info(("Сайт ограничил доступ к видео", "Проверьте, что ваш аккаунт может открыть видео. Для входа в Flow укажите свой файл cookies в диагностике. Не передавайте его другим людям."),
                    ("The site restricted this video", "Check that your account can play it. To sign in, select your own cookies file under Diagnostics. Never share it."), "tools")
    if any(p in text for p in ("video unavailable", "video is unavailable", "video has been removed", "clip was deleted")):
        return info(("Видео недоступно", "Откройте ссылку в браузере. Проверьте адрес и доступность видео у автора."),
                    ("Video unavailable", "Open the link in your browser. Check the address and whether the creator still offers this video."))
    if "http error 429" in text or "too many requests" in text:
        return info(("Сайт временно ограничил запросы", "Подождите и повторите позже. Частые попытки могут продлить ограничение."),
                    ("The site is limiting requests", "Wait before trying again. Repeated attempts can prolong the limit."))
    if temporary_failure(text) or "network is unreachable" in text or "не ответили за" in text:
        return info(("Нет ответа от сервера", "Проверьте подключение и повторите попытку через минуту. Если сайт работает, проверьте доступ к папке назначения."),
                    ("No server response", "Check your connection and retry in a minute. If the site works, check the destination folder."))
    if "requested format is not available" in text:
        return info(("Нет выбранного формата", "Выберите лучшее качество и автоматический выбор звука, затем обновите сведения."),
                    ("Format unavailable", "Select Best quality and automatic audio, then refresh the details."))
    if "invalid_grant" in text or "invalid credentials" in text:
        return info(("Нужно снова подключить облако", "Проверьте подключение в настройках Google Диска и повторите попытку."),
                    ("Reconnect your cloud account", "Check Google Drive settings and try again."))
    if any(p in text for p in ("no space left", "недостаточно места", "not enough space")):
        return info(("Не хватает места", "Освободите место на диске назначения и на Mac для временных файлов."),
                    ("Not enough space", "Free up space on the destination drive and on your Mac for temporary files."))
    if "cookies" in text:
        return info(("Проверьте файл cookies", "В диагностике выберите доступный файл в формате Netscape или очистите поле для загрузки без входа."),
                    ("Check your cookies file", "Select a readable Netscape file under Diagnostics or clear the field to continue signed out."), "tools")
    return info(("Не удалось выполнить действие", raw or "Проверьте источник и доступ к папке назначения."),
                ("Could not complete this action", raw or "Check the source and access to the destination folder."))
