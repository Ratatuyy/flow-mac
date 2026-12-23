"""Short, localised recovery advice for the menu. Do not persist source responses."""
import re
from urllib.parse import parse_qs, urlsplit

from . import i18n
from .safety import redacted


def temporary_failure(message):
    text = str(message).lower()
    if any(p in text for p in ("sign in", "not a bot", "forbidden", "429", "login required", "private video")):
        return False
    return any(p in text for p in ("timed out", "connection reset", "temporary failure in name resolution",
                                   "connection aborted", "http error 502", "http error 503", "http error 504"))


def youtube_video_id(source):
    """Only relay the video ID from the failed input, never a URL from stderr."""
    try:
        url = urlsplit(source)
    except ValueError:
        return ""
    if url.scheme not in ("https", "http"):
        return ""
    host = url.netloc.lower()
    if host == "youtu.be":
        video = url.path.removeprefix("/")
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if url.path == "/watch":
            video = parse_qs(url.query).get("v", [""])[0]
        elif url.path.startswith(("/shorts/", "/live/", "/embed/")):
            video = url.path.split("/", 2)[2]
        else:
            return ""
    else:
        return ""
    return video if re.fullmatch(r"[a-zA-Z0-9_-]{11}", video) else ""


def explain(message, source=""):
    raw = redacted(str(message)).strip()
    text = raw.lower()

    def info(ru, en, action=""):
        title, steps = en if i18n.LANGUAGE == "en" else ru
        result = dict(title=title, steps=steps, action=action)
        if action == "tools" and video:
            result["youtubeID"] = video
        return result

    video = youtube_video_id(source) if source else ""
    if ("загрузчик не поддерживает данные входа" in text or "downloader cannot use sign-in data" in text
            or "cannot use a string pattern on a bytes-like object" in text):
        return info(("Загрузчик не смог использовать вход из Chrome",
                     "Проверьте yt-dlp в «Настройки → Обновления». Если обновлений нет, в диагностике выберите Safari или отключите вход. Повторять вход в Chrome не нужно."),
                    ("Chrome sign-in is incompatible",
                     "Signing in again won’t fix this. Check yt-dlp in Settings → Updates. If current, select a different sign-in method in Diagnostics."), "tools")
    if "chrome для flow" in text or "chrome window for flow" in text or "chrome profile for flow" in text:
        return info(("Проверьте вход через Chrome",
                     "В диагностике нажмите «Войти в YouTube…». Войдите в отдельном окне, закройте его и сохраните настройки. Если вход уже выполнен, повторите позже. YouTube может отклонить запрос даже после входа."),
                    ("Check Chrome sign-in",
                     "In Diagnostics click “Sign in to YouTube…”. Sign in in the separate window, close it and save settings. If already signed in, try later. YouTube can still reject a request."), "tools")
    if "нет доступа к cookies safari" in text or "cannot access safari cookies" in text:
        return info(("Не удалось прочитать cookies Safari",
                     "macOS не дала загрузчику прочитать данные Safari. Без входа YouTube просит проверку. Если ваш Chrome совместим, в диагностике нажмите «Войти в YouTube…», войдите и сохраните настройки. Не давайте программе полный доступ к диску ради одной загрузки."),
                    ("Safari cookies unavailable",
                     "macOS denied access to Safari. YouTube requires sign-in. In Diagnostics click “Sign in to YouTube…” to use a separate Chrome window, sign in and save. Avoid granting full disk access for one download."), "tools")
    if "youtube не принял вход из safari" in text or "youtube did not accept the safari session" in text:
        return info(("YouTube не принял вход из Safari",
                     "В обычном окне Safari откройте YouTube и проверьте, что виден ваш профиль. Если вход уже выполнен, повторите позже. YouTube может отклонять запросы загрузчика даже после входа."),
                    ("YouTube did not accept Safari sign-in",
                     "Check that your YouTube profile appears in a regular Safari window. If signed in, try again later. YouTube can reject downloader requests even when signed in."), "tools")
    if "not a bot" in text or "не робот" in text:
        if video or "youtube" in text:
            return info(
                ("YouTube просит пройти проверку",
                 "Сначала проверьте доступ в браузере. В диагностике можно войти через отдельное окно Chrome или включить Safari. Сохраните настройки. Файл cookies не нужен. YouTube может ограничить аккаунт."),
                ("YouTube wants to verify you’re human",
                 "Check access in your browser. In Diagnostics, use a separate Chrome window or enable Safari sign-in, save and retry. No cookies file needed. YouTube may restrict your account."),
                "tools")
        return info(
            ("Сайт просит подтвердить вход",
             "Откройте ролик в браузере и пройдите проверку. Flow работает отдельно от браузера. "
             "Если запрос повторяется, в диагностике укажите свой файл cookies в формате Netscape, сохраните настройки и повторите попытку. "
             "Не передавайте этот файл другим людям."),
            ("The site needs verification",
             "Open the video in your browser and complete the check. Flow uses a separate session. "
             "If prompted again, select your own Netscape cookies file under Diagnostics, save and retry. Never share this file."),
            "tools")
    if any(p in text for p in ("private video", "members-only", "login required", "sign in to confirm", "age-restricted")):
        return info(("Сайт ограничил доступ к видео", "Проверьте в браузере, доступно ли видео вашему аккаунту. Для YouTube выберите способ входа в «Настройки → Диагностика». Для других сайтов можно указать свой файл cookies. Никому его не отправляйте."),
                    ("The site restricted this video", "Check that your account can play it. For YouTube choose a sign-in method in Settings → Diagnostics. For other sites you can select your own cookies file. Never share it."), "tools")
    if any(p in text for p in ("video unavailable", "video is unavailable", "video has been removed", "clip was deleted")):
        return info(("Видео недоступно", "Откройте ссылку в браузере. Проверьте адрес и доступность видео у автора."),
                    ("Video unavailable", "Open the link in your browser. Check the address and whether the creator still offers this video."))
    if "http error 429" in text or "too many requests" in text:
        return info(("Сайт временно ограничил запросы", "Подождите и повторите позже. Частые попытки могут продлить ограничение."),
                    ("The site is limiting requests", "Wait before trying again. Repeated attempts can prolong the limit."))
    if temporary_failure(text) or "network is unreachable" in text or "не ответили за" in text:
        return info(("Нет ответа от сервера", "Проверьте подключение и повторите попытку через минуту. Если сайт работает, проверьте доступ к папке назначения."),
                    ("No server response", "Check your connection and retry in a minute. If the site works, check the destination folder."))
    if any(s in text for s in ("challenge solving failed", "n challenge", "signature extraction failed",
                               "no supported javascript", "unsupported url", "unable to extract",
                               "only images are available", "no video formats found", "no such option")):
        return info(("Загрузчик не смог прочитать страницу",
                     "Проверьте обновления yt-dlp и Deno. После обновления вернитесь к ссылке и повторите проверку. Если новых версий нет, сайт мог изменить правила доступа."),
                    ("The downloader couldn’t read the page",
                     "Check for yt-dlp and Deno updates, then retry this link. If both are current, the site may have changed its access rules."), "updates")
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
