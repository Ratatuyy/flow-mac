from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from .safety import FlowError, Interrupted, NetworkInterruption, redacted
from .i18n import translate as _t
from .source_issues import last_error, youtube_auth_required, youtube_video_id


class ToolTimeout(FlowError, TimeoutError):
    """Readable to the user and retryable by the background worker."""


class BrowserUnavailable(FlowError):
    """Browser data was inaccessible before the downloader made its request."""


class MediaStarted(FlowError):
    """Never change the account or repeat a partially completed transfer."""


PUBLIC_YOUTUBE = ("--no-plugin-dirs", "--use-extractors", "youtube.*")
_authenticated = ContextVar("youtube_in_this_job", default=None)


@contextmanager
def video_session():
    """Remember only which method worked during this job, never the session itself."""
    token = _authenticated.set(set())
    try:
        yield
    finally:
        _authenticated.reset(token)


def _youtube_access(source):
    from .config import config

    if not source.startswith("https://") or not youtube_video_id(source):
        return None, False
    cfg = config()
    if cfg.get("youtube_chrome_flow") is True:
        return "chrome", cfg.get("youtube_chrome_first") is True
    if cfg.get("youtube_safari") is True:
        return "safari", False
    return None, False


def youtube_browser(source):
    return _youtube_access(source)[0]


def video_request(source, options, request, *, public_only=False):
    """One policy for analysis, format selection, playback preparation and downloads."""
    if public_only:
        return request(list(PUBLIC_YOUTUBE))

    browser, direct = _youtube_access(source)
    if not browser:
        # Preserve explicit file-based authentication. A queued snapshot
        # must never re-enable a browser the user has since deselected.
        with cookie_options(options.get("cookie_file", "")) as args:
            return request(args)

    session = _authenticated.get()
    key = (youtube_video_id(source), browser)
    known = session is not None and key in session
    if not direct and not known:
        try:
            return request(list(PUBLIC_YOUTUBE))
        except FlowError as exc:
            if type(exc) is not FlowError or not youtube_auth_required(exc):
                raise
    # Re-read consent even when another part of this same video needed sign-in.
    try:
        with cookie_options(source=source, expected=browser) as args:
            result = request(args)
    except BrowserUnavailable as unavailable:
        # A missing local profile should not block an otherwise public video.
        # Never switch identities mid-job, on a site restriction, or after
        # the downloader has consumed any bytes.
        if not direct or known:
            raise
        try:
            return request(list(PUBLIC_YOUTUBE))
        except FlowError as exc:
            if type(exc) is FlowError and youtube_auth_required(exc):
                raise unavailable from None
            raise
    if session is not None:
        session.add(key)
    return result


def yt_dlp_env(args):
    """Let yt-dlp launched from Finder or launchd find Homebrew's Deno and FFmpeg."""
    if sys.platform != "darwin" or os.path.basename(args[0]) != "yt-dlp":
        return None
    env = os.environ.copy()
    paths = (env.get("PATH") or os.defpath).split(os.pathsep)
    paths.extend(path for path in ("/opt/homebrew/bin", "/usr/local/bin") if path not in paths)
    env["PATH"] = os.pathsep.join(paths)
    return env


def run(args: list[str], timeout=120, check=True, cancel=None) -> str:
    env = yt_dlp_env(args)
    if cancel is None:
        try:
            p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            raise ToolTimeout(_t('Источник или хранилище не ответили за {} с. Попробуйте ещё раз.').format(timeout)) from None
        output, error, code = p.stdout, p.stderr, p.returncode
    else:
        if cancel():
            raise Interrupted(_t("Подготовка отменена"))
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                             env=env)
        started = time.monotonic()
        try:
            while True:
                if cancel():
                    raise Interrupted(_t("Подготовка отменена"))
                if time.monotonic() - started > timeout:
                    raise ToolTimeout(_t('Источник или хранилище не ответили за {} с. Попробуйте ещё раз.').format(timeout))
                try:
                    output, error = p.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
            code = p.returncode
        finally:
            terminate(p)
            p.stdout.close()
            p.stderr.close()
    if check and code:
        raise FlowError(redacted(error or output or _t("Инструмент завершился с ошибкой")))
    return output


def _without_session(data):
    # yt-dlp JSON can contain per-format cookies and request headers. The
    # catalog is saved in the local database and must not retain those fields.
    if isinstance(data, dict):
        return {k: _without_session(v) for k, v in data.items()
                if k.lower() not in {"cookie", "cookies", "set-cookie", "authorization", "http_headers"}}
    if isinstance(data, list):
        return [_without_session(v) for v in data]
    return data


def json_run(args, timeout=120, cancel=None):
    try:
        data = json.loads(run(args, timeout, cancel=cancel))
        return _without_session(data) if "--cookies-from-browser" in args else data
    except json.JSONDecodeError:
        raise FlowError(_t("Инструмент вернул неполный ответ")) from None


def terminate(p):
    if p.poll() is not None:
        return
    try:
        p.wait(timeout=0.2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        # macOS may deny signalling the process group while still allowing the owned child.
        try:
            p.terminate()
        except ProcessLookupError:
            return
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except ProcessLookupError:
            pass
        p.wait(timeout=5)


class DownloadInterrupted(NetworkInterruption):
    """The downloader exited during transfer without reporting a cause."""


def _video_failure(code, lines, started):
    # A component's "finished" packet is not an error or proof of a usable
    # output. Never include progress JSON, local paths or login banners.
    for line in reversed(lines):
        text = line.strip()
        if text.lower().startswith("error:") and text[6:].strip():
            return FlowError(redacted(text))
    # Bare diagnostics may follow a blank ERROR line. Keep real disk, access
    # and network failures on their existing paths instead of blindly retrying.
    for line in reversed(lines):
        text = line.strip()
        if not text or text.lower() == "error:" or text.lower().startswith(("warning:", "flow:")):
            continue
        if text.startswith("[") and not text.lower().startswith(("[errno ", "[winerror ")):
            continue
        return FlowError(redacted(text))
    message = (_t("Загрузчик видео остановился (сигнал {}).").format(-code) if code < 0
               else _t("Загрузчик видео остановился (код {}).").format(code))
    return DownloadInterrupted(message) if started else FlowError(message)


def monitored(args, guard, progress=None, timeout=86400):
    p = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1, start_new_session=True,
        env=yt_dlp_env(args),
    )
    lines = queue.Queue()

    def reader():
        try:
            for line in p.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    tail = []
    start = time.monotonic()
    video = "--progress-template" in args and any(str(a).startswith("download:FLOW:") for a in args)
    started = False
    next_guard = start
    try:
        while True:
            now = time.monotonic()
            # A burst can contain hundreds of progress packets. Poll controls
            # and disk space on a clock, and always recheck on exit.
            if not video or now >= next_guard:
                guard()
                next_guard = now + 0.10
            if now - start > timeout:
                raise FlowError(_t("Превышено время ожидания инструмента"))
            try:
                line = lines.get(timeout=0.4)
            except queue.Empty:
                continue
            if line is None:
                break
            if video and line.startswith("FLOW:"):
                started = True
            else:
                tail.append(line)
                tail = tail[-25:]
            if progress:
                progress(line)
        code = p.wait()
        guard()
        if code:
            if video:
                raise _video_failure(code, tail, started)
            raise FlowError(redacted("".join(tail)))
        return "".join(tail)
    finally:
        terminate(p)
        p.stdout.close()
        thread.join(timeout=2)


@contextmanager
def cookie_options(path="", *, source="", expected=None):
    """yt-dlp may update its cookie jar; never hand it the user's original file."""
    browser = youtube_browser(source)
    if expected and browser != expected:
        raise FlowError(_t("Способ входа в YouTube изменился. Повторите попытку."))
    if browser == "chrome":
        from . import chrome_access
        from .youtube_profile import read_profile
        user = None
        try:
            with read_profile() as user:
                if youtube_browser(source) != browser:
                    raise FlowError(_t("Способ входа в YouTube изменился. Повторите попытку."))
                yield [*PUBLIC_YOUTUBE, "--cookies-from-browser",
                       "chrome:" + str(user), "--no-write-info-json", "--no-embed-info-json"]
        except FlowError as exc:
            if type(exc) not in (FlowError, MediaStarted):
                raise
            if user is None:
                raise BrowserUnavailable(str(exc)) from None
            # yt-dlp's normal progress starts with "Extracting cookies" and
            # "Extracted ... cookies". Those lines are NOT login failures.
            # Never save them, warning URLs or the local profile in job errors.
            reason = last_error(redacted(str(exc)).strip())
            text = reason.lower()
            if isinstance(exc, MediaStarted):
                if str(user).lower() in text or "cookie" in text or "keychain" in text:
                    raise MediaStarted(_t("Загрузка прервалась. Повторите попытку.")) from None
                raise MediaStarted(reason) from None
            if "cannot use a string pattern on a bytes-like object" in text:
                if user.name == "Default" and user.parent.name == "youtube-browser":
                    raise BrowserUnavailable(_t("Старый профиль Chrome для Flow несовместим с загрузчиком.")) from None
                raise BrowserUnavailable(_t("Загрузчик не поддерживает данные входа этого Chrome.")) from None
            if any(p in text for p in ("database is locked", "profile is locked", "database is busy")):
                raise BrowserUnavailable(_t("Профиль Chrome для Flow занят.")) from None
            if "not a bot" in text or "captcha" in text:
                raise FlowError(_t("YouTube просит подтвердить, что вы не робот в Chrome для Flow.")) from None
            if "keychain" in text or "chrome safe storage" in text:
                raise FlowError(_t("Связка ключей macOS недоступна для Chrome.")) from None
            # macOS can let the worker stat the store, but deny yt-dlp a
            # directory listing. Its "could not find" then means no read access.
            denied = "permission denied" in text or "operation not permitted" in text
            if (reason == chrome_access.blocked_message() or "could not find chrome cookies database" in text
                    or (denied and (str(user).lower() in text or "chrome cookies database" in text))):
                raise BrowserUnavailable(chrome_access.blocked_message()) from None
            if any(key in text for key in ("sign in", "login required", "chrome cookies database",
                                           "cookie database", "load cookies", "extract cookies",
                                           "decrypt cookies", str(user).lower())):
                raise FlowError(_t("Проверьте вход в YouTube в отдельном окне Chrome для Flow.")) from None
            raise FlowError(reason) from None
        return
    if browser == "safari":
        try:
            # Do not combine browser login with --cookies (would export the jar).
            yield [*PUBLIC_YOUTUBE, "--cookies-from-browser", "safari",
                   "--no-write-info-json", "--no-embed-info-json"]
        except FlowError as exc:
            if type(exc) is not FlowError:
                raise
            reason = last_error(redacted(str(exc)).strip())
            text = reason.lower()
            store = "cookies.binarycookies" in text or ("safari" in text and "cookie" in text)
            if store and any(key in text for key in ("permission denied", "operation not permitted")):
                raise BrowserUnavailable(_t("Нет доступа к cookies Safari. Проверьте вход в обычном окне Safari и разрешения macOS.")) from None
            if store and ("no such file" in text or "could not find" in text):
                raise BrowserUnavailable(_t("Данные входа Safari не найдены.")) from None
            if store and any(s in text for s in ("could not copy", "failed to load cookies", "invalid cookie")):
                raise BrowserUnavailable(_t("Не удалось прочитать данные входа Safari.")) from None
            if "not a bot" in text or "captcha" in text:
                raise FlowError(_t("YouTube просит подтвердить, что вы не робот в Safari.")) from None
            if "sign in to confirm" in text or "login required" in text:
                raise FlowError(_t("YouTube не принял вход из Safari. Проверьте вход в обычном окне Safari и повторите позже.")) from None
            raise FlowError(reason) from None
        return
    if not path:
        yield []
        return
    import tempfile
    from pathlib import Path
    from .config import HOME

    p = Path(path).expanduser()
    if not p.is_file():
        raise FlowError(_t("Выбранный файл cookies отсутствует"))
    folder = HOME / "credentials"
    folder.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="cookies-", suffix=".txt", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(p.read_bytes())
        yield ["--cookies", name]
    finally:
        os.unlink(name)
