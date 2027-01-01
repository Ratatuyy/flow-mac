"""Short, localised recovery advice for the menu. Do not persist source responses."""
import re
from urllib.parse import parse_qs, urlsplit

from . import i18n
from .safety import redacted

_CHALLENGE = ("not a bot", "не робот", "пройдите проверку", "verify you are human", "verify you're human",
              "verify you’re human")
_SIGN_IN = ("login required", "sign-in required", "sign in required", "sign in to confirm", "sign in to watch",
            "sign in to view", "sign in to access", "sign in if you", "please sign in", "you must be signed in", "age-restricted",
            "requires sign-in", "требует вход", "требуется вход", "войдите в аккаунт", "подтвердите свой возраст")
_MEMBERS = ("members-only", "members only", "join this channel", "channel's members", "только для спонсоров")
_PRIVATE = ("private video", "частное видео", "закрытое видео")


def last_error(text):
    # yt-dlp may prefix a failure with warnings, video names and progress output.
    # An earlier line must never cause a retry with the user's account.
    lines = text.splitlines()
    for line in reversed(lines):
        if line.lstrip().lower().startswith("error:"):
            return line
    return lines[-1] if lines else ""


def _challenge(text):
    return any(p in text for p in _CHALLENGE) or bool(re.search(r"\b(?:re)?captcha\b", text))


def youtube_auth_required(message):
    """Only a clear access gate on a verified YouTube video warrants a signed-in attempt."""
    error = last_error(redacted(str(message)).strip().lower()).strip()
    if error.startswith(("warning:", "[download]", "download:", "flow:")):
        return False
    if re.search(r"\b(?:403|429)\b", error) or any(p in error for p in (
            "forbidden", "too many requests", "unable to download video data", "failed to download", "unable to upload")):
        return False
    return _challenge(error) or any(p in error for p in (*_SIGN_IN, *_MEMBERS))


def temporary_failure(message):
    text = str(message).lower()
    if _challenge(text) or any(p in text for p in ("sign in", "forbidden", "429", *_SIGN_IN, *_MEMBERS, *_PRIVATE)):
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

    def info(ru, en, action="", *, offer_chrome=False, open_video=False):
        title, steps = en if i18n.LANGUAGE == "en" else ru
        result = dict(title=title, steps=steps, action=action)
        if video and (action in ("tools", "updates") or open_video):
            result["youtubeID"] = video
            if offer_chrome and source.startswith("https://"):
                from .youtube_profile import chrome
                result["chromeAction"] = "signin" if chrome() else "install"
        return result

    video = youtube_video_id(source) if source else ""
    youtube = bool(video) or "youtube" in text
    if text.startswith(("загрузчик видео остановился (", "the video downloader stopped (")):
        return info(("Загрузка видео прервалась", raw), ("Video download interrupted", raw))
    if text == "error:" or text.startswith("flow:{"):
        # Older versions could store a local filename as the failure reason.
        return info(("Загрузка видео прервалась", "Загрузчик не сообщил причину. Нажмите «Продолжить», чтобы повторить попытку."),
                    ("Video download interrupted", "The downloader gave no reason. Click “Resume” to retry."))
    if youtube:
        text = last_error(text)
    if "http error 429" in text or "too many requests" in text:
        return info(("Сайт временно ограничил запросы", "Подождите и повторите позже. Частые попытки могут продлить ограничение."),
                    ("The site is limiting requests", "Wait before trying again. Repeated attempts can prolong the limit."))
    if youtube and "http error 403" in text:
        return info(("YouTube отклонил запрос", "Проверьте, открывается ли ролик в браузере. Если да, проверьте обновления yt-dlp и Deno, затем повторите попытку."),
                    ("YouTube declined the request", "Check that the video plays in your browser. If it does, check for yt-dlp and Deno updates and try again."), "updates")
    if ("macos не разрешила flow читать профиль chrome" in text
            or "macos did not allow flow to read the chrome profile" in text
            or "нет доступа к профилю chrome" in text or "chrome profile access denied" in text
            or "could not find chrome cookies database" in text):
        return info(("Нет доступа к профилю Chrome",
                     "В «Настройки → YouTube и диагностика» нажмите «Разрешить доступ к профилю Chrome…». Выберите только папку «Flow YouTube-…» и повторите попытку."),
                    ("Chrome profile access denied",
                     "In Settings → YouTube & Diagnostics click “Allow Chrome profile access…”. Select only the “Flow YouTube-…” folder and try again."),
                    "tools") | {"browser": "Chrome", "recovery": "chrome-folder"}
    if "связка ключей macos недоступна для chrome" in text or "macos keychain is unavailable for chrome" in text:
        return info(("Связка ключей macOS недоступна для Chrome",
                     "Убедитесь, что связка ключей для входа разблокирована, и проверьте подключение в диагностике."),
                    ("Chrome cannot access the macOS keychain",
                     "Make sure your login keychain is unlocked and check the connection in Diagnostics."), "tools") | {"browser": "Chrome"}
    if "старый профиль chrome для flow" in text or "previous chrome profile for flow" in text:
        return info(("Нужен новый профиль Chrome для Flow",
                     "В «Настройки → YouTube и диагностика» нажмите «Войти в YouTube…». Войдите в новом окне, закройте его и нажмите «Сохранить». Старый профиль останется на Mac."),
                    ("Flow needs a new Chrome profile",
                     "In Settings → YouTube & Diagnostics click “Sign in to YouTube…”. Sign in in the new window, close it and click Save. Your old profile stays on this Mac."), "tools", offer_chrome=True) | {"browser": "Chrome"}
    if ("загрузчик не поддерживает данные входа" in text or "downloader cannot use sign-in data" in text
            or "cannot use a string pattern on a bytes-like object" in text):
        return info(("Загрузчик не смог использовать вход из Chrome",
                     "Проверьте обновления yt-dlp в «Настройки → Обновления». Если обновлений нет, для роликов со входом можно выбрать Safari в «Диагностике»."),
                    ("Chrome sign-in is incompatible",
                     "Check for yt-dlp updates in Settings → Updates. If already up to date, you can select Safari in Diagnostics for videos that require sign-in."), "tools")
    challenge = _challenge(text)
    if youtube and challenge:
        name = "Safari" if "safari" in text else "Chrome" if "chrome" in text else ""
        if name == "Chrome":
            ru = "В «Диагностике» нажмите «Войти в YouTube…». Откройте ролик в отдельном окне Chrome для Flow, пройдите проверку, если она появится, и закройте окно. Сохраните настройки и повторите попытку."
            en = "In Diagnostics click “Sign in to YouTube…”. Open the video in the separate Chrome window for Flow, complete the check if shown and close the window. Save and retry."
        elif name == "Safari":
            ru = "Откройте ролик в обычном окне Safari, пройдите проверку, если она появится, и повторите попытку в Flow."
            en = "Open the video in a regular Safari window, complete the check if shown and try again in Flow."
        else:
            ru = "Если Chrome ещё нет, установите его. Войдите в YouTube в отдельном окне Chrome для Flow, пройдите проверку на странице ролика и сохраните выбор в Flow. Файл cookies не нужен."
            en = "Install Chrome if needed. Sign in to YouTube in the separate Chrome window for Flow, complete the check on the video page and save your choice in Flow. No cookies file needed."
        suffix = " · " + name if name else ""
        return info(("YouTube просит пройти проверку" + suffix, ru),
                    ("YouTube wants to verify you’re human" + suffix, en), "tools", offer_chrome=True) | {
                        "recovery": "challenge", "browser": name}
    if "данные входа safari не найдены" in text or "safari sign-in data not found" in text:
        return info(("Данные входа Safari не найдены", "Откройте YouTube в обычном окне Safari и войдите. Также можно выбрать отдельное окно Chrome в «Настройки → YouTube и диагностика»."),
                    ("Safari sign-in data not found", "Sign in to YouTube in a regular Safari window. You can also use the separate Chrome window in Settings → YouTube & Diagnostics."), "tools", offer_chrome=True) | {"recovery": "signin", "browser": "Safari"}
    if "не удалось прочитать данные входа safari" in text or "unable to read safari sign-in data" in text:
        return info(("Не удалось прочитать данные входа Safari",
                     "Проверьте обновления yt-dlp. Если ошибка повторяется, в «Настройки → YouTube и диагностика» нажмите «Войти в YouTube…» и войдите через отдельное окно Chrome."),
                    ("Unable to read Safari sign-in data",
                     "Check for yt-dlp updates. If this persists, click “Sign in to YouTube…” in Settings → YouTube & Diagnostics and sign in with the separate Chrome window."), "tools", offer_chrome=True)
    if ("профиль chrome для flow занят" in text or "chrome profile for flow is busy" in text
            or ("chrome" in text and any(p in text for p in ("database is locked", "profile is locked")))):
        return info(("Профиль Chrome для Flow занят",
                     "Закройте отдельное окно Chrome для Flow и повторите попытку через несколько секунд. Обычный браузер закрывать не нужно."),
                    ("The Chrome profile for Flow is busy",
                     "Close the separate Chrome window for Flow and retry in a few seconds. You can keep your regular browser open."), "tools") | {"browser": "Chrome"}
    if "не удалось открыть отдельный профиль chrome" in text or "could not open the separate chrome profile" in text:
        return info(("Не удалось открыть профиль Chrome",
                     "Проверьте, что Google Chrome установлен в «Программах». Закройте отдельное окно Chrome для Flow и повторите вход через «Настройки → YouTube и диагностика»."),
                    ("Could not open the Chrome profile",
                     "Check that Google Chrome is in Applications. Close the separate Chrome window for Flow and try again in Settings → YouTube & Diagnostics."), "tools", offer_chrome=True) | {"browser": "Chrome"}
    if "chrome для flow" in text or "chrome window for flow" in text or "chrome profile for flow" in text:
        return info(("Проверьте вход через Chrome",
                     "В диагностике нажмите «Войти в YouTube…». Войдите в отдельном окне, закройте его и сохраните настройки. Если вход уже выполнен, повторите позже. YouTube может отклонить запрос даже после входа."),
                    ("Check Chrome sign-in",
                     "In Diagnostics click “Sign in to YouTube…”. Sign in in the separate window, close it and save settings. If already signed in, try later. YouTube can still reject a request."), "tools", offer_chrome=True) | {"browser": "Chrome"}
    if "нет доступа к cookies safari" in text or "cannot access safari cookies" in text:
        return info(("Не удалось прочитать cookies Safari",
                     "Чтобы войти через отдельное окно Chrome, выберите «Настройки → YouTube и диагностика → Войти в YouTube…». Для Safari добавьте только текущую Flow.app в «Полный доступ к диску». Это открывает доступ и к другим личным данным."),
                    ("Safari cookies unavailable",
                     "To use a separate Chrome window, select “Sign in to YouTube…” in Settings → YouTube & Diagnostics. For Safari, add only the current Flow.app to Full Disk Access. This also allows access to other personal data."), "tools", offer_chrome=True) | {"recovery": "privacy"}
    if "youtube не принял вход из safari" in text or "youtube did not accept the safari session" in text:
        return info(("YouTube не принял вход из Safari",
                     "В обычном окне Safari откройте YouTube и проверьте, что виден ваш профиль. Если вход уже выполнен, повторите позже. YouTube может отклонять запросы загрузчика даже после входа."),
                    ("YouTube did not accept Safari sign-in",
                     "Check that your YouTube profile appears in a regular Safari window. If signed in, try again later. YouTube can reject downloader requests even when signed in."), "tools", offer_chrome=True) | {"recovery": "signin", "browser": "Safari"}
    if challenge:
        return info(
            ("Сайт просит подтвердить вход",
             "Откройте ролик в браузере и пройдите проверку. Flow работает отдельно от браузера. "
             "Если запрос повторяется, в диагностике укажите свой файл cookies в формате Netscape, сохраните настройки и повторите попытку. "
             "Не передавайте этот файл другим людям."),
            ("The site needs verification",
             "Open the video in your browser and complete the check. Flow uses a separate session. "
             "If prompted again, select your own Netscape cookies file under YouTube & Diagnostics, save and retry. Never share this file."),
            "tools")
    restricted = any(p in text for p in (*_PRIVATE, *_MEMBERS))
    sign_in = any(p in text for p in _SIGN_IN)
    if youtube and restricted:
        return info(("Доступ к ролику ограничен",
                     "Убедитесь, что ролик доступен вашему аккаунту. Для входа с этим аккаунтом выберите «Настройки → YouTube и диагностика → Войти в YouTube…». Ограничения автора сохраняются."),
                    ("Access to this video is restricted",
                     "Check that your account can play this video. To use that account, click “Sign in to YouTube…” in Settings → YouTube & Diagnostics. Creator restrictions still apply."), "tools", offer_chrome=youtube_auth_required(raw))
    if youtube and sign_in:
        return info(("YouTube требует вход",
                     "Выберите «Настройки → YouTube и диагностика → Войти в YouTube…». Войдите в отдельном окне Chrome для Flow, закройте его и сохраните настройки. Затем повторите попытку."),
                    ("YouTube requires sign-in",
                     "In Settings → YouTube & Diagnostics click “Sign in to YouTube…”. Sign in using the separate Chrome window for Flow, close it, save settings and retry."), "tools", offer_chrome=True) | {"recovery": "signin"}
    if restricted or sign_in:
        return info(("Сайт ограничил доступ к видео", "Проверьте в браузере, доступно ли видео вашему аккаунту. Для YouTube выберите способ входа в «Настройки → YouTube и диагностика». Для других сайтов можно указать свой файл cookies. Никому его не отправляйте."),
                    ("The site restricted this video", "Check that your account can play it. For YouTube choose a sign-in method in Settings → YouTube & Diagnostics. For other sites you can select your own cookies file. Never share it."), "tools")
    if any(p in text for p in ("video unavailable", "video is unavailable", "video has been removed", "clip was deleted",
                               "источник сообщает, что видео удалено", "video removed or unavailable")):
        return info(("Видео недоступно", "Откройте ссылку в браузере. Проверьте адрес и доступность видео у автора."),
                    ("Video unavailable", "Open the link in your browser. Check the address and whether the creator still offers this video."),
                    open_video=True)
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
    if any(p in text for p in ("requested format is not available", "источник не предлагает выбранное качество",
                               "selected quality or format unavailable")):
        return info(("Нет выбранного формата", "Выберите лучшее качество и автоматический выбор звука, затем обновите сведения."),
                    ("Format unavailable", "Select Best quality and automatic audio, then refresh the details."),
                    open_video=True)
    if "invalid_grant" in text or "invalid credentials" in text:
        return info(("Нужно снова подключить облако", "Проверьте подключение в настройках Google Диска и повторите попытку."),
                    ("Reconnect your cloud account", "Check Google Drive settings and try again."))
    if any(p in text for p in ("no space left", "недостаточно места", "not enough space")):
        return info(("Не хватает места", "Освободите место на диске назначения и на Mac для временных файлов."),
                    ("Not enough space", "Free up space on the destination drive and on your Mac for temporary files."))
    if "cookies" in text:
        return info(("Проверьте файл cookies", "В диагностике выберите доступный файл в формате Netscape или очистите поле для загрузки без входа."),
                    ("Check your cookies file", "Select a readable Netscape file under YouTube & Diagnostics or clear the field to continue signed out."), "tools")
    return info(("Не удалось выполнить действие", raw or "Проверьте источник и доступ к папке назначения."),
                ("Could not complete this action", raw or "Check the source and access to the destination folder."))
