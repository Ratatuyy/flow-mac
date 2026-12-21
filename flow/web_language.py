"""Translate only the shipped player UI, before any filenames or user data arrive."""
import base64
from pathlib import Path
import re
from functools import lru_cache

_STRINGS = {
    'Адрес скопирован. Вставьте его в сетевой поток плеера.': 'Address copied. Paste it into your media player as a network stream.',
    'Б': 'B',
    'Браузер запретил копирование. Разрешите доступ к буферу обмена.': 'Allow clipboard access in your browser to copy the address.',
    'Браузер не поддерживает оригинальный кодек. Откройте IINA или выберите совместимый режим.': 'This browser cannot play the original codec. Open IINA or select compatibility mode.',
    'Браузер не смог воспроизвести этот формат. Откройте видео в IINA / VLC или повторите попытку.': 'The browser could not play this format. Open IINA / VLC or try again.',
    'Браузер подготавливает видео…': 'The browser is preparing your video…',
    'В браузере:': 'In the browser:',
    'В этой папке пока нет видео или аудио.': 'This folder has no video or audio yet.',
    'ВАША ОБЛАЧНАЯ МЕДИАТЕКА': 'YOUR CLOUD LIBRARY',
    'Видео готово. Нажмите «Смотреть в браузере».': 'Video ready. Select “Play in browser”.',
    'Видео закончилось. Следующее можно открыть кнопкой ниже.': 'End of video. Use the button below to play the next one.',
    'Видео и папки': 'Videos and folders',
    'Воспроизведение': 'Playback',
    'ГБ': 'GB',
    'Готовим запас оригинала ·': 'Buffering original ·',
    'Готовим запас перед просмотром:': 'Buffering before playback:',
    'Готовим запас…': 'Buffering…',
    'Готово ·': 'Ready ·',
    'Готово · подготовлено вперёд:': 'Ready · buffered ahead:',
    'Закрыть видео': 'Close video',
    'Исходное качество': 'Original quality',
    'КБ': 'KB',
    'МБ': 'MB',
    'Мой диск': 'My Drive',
    'Нажмите': 'Press',
    'Нажмите «Обновить», чтобы повторить.': 'Select “Refresh” to try again.',
    'Назад': 'Back',
    'Название видео или папки…': 'Video or folder name…',
    'Найти в этой папке': 'Search this folder',
    'Не удалось загрузить плеер. Обновите страницу.': 'Could not load the player. Refresh the page.',
    'Не удалось открыть видео. Проверьте соединение и повторите.': 'Could not open video. Check your connection and retry.',
    'Не удалось открыть папку:': 'Could not open folder:',
    'Не удалось подготовить видео': 'Video preparation failed',
    'Не удалось получить оригинальный поток. Повторите или откройте IINA.': 'Could not load the original stream. Try again or open IINA.',
    'Не удалось получить позицию': 'Could not get position',
    'Не удалось получить позицию просмотра': 'Could not get playback position',
    'Не удалось получить следующий фрагмент. Повторите открытие или используйте IINA.': 'Could not load the next segment. Reopen the video or use IINA.',
    'Не удалось получить совместимый фрагмент. Повторите открытие или используйте IINA.': 'Could not load a compatible segment. Reopen the video or use IINA.',
    'Нет ответа от облака': 'No response from cloud storage',
    'Обновить': 'Refresh',
    'Оригинальное видео · без потери качества': 'Original video · full quality',
    'Открываем облачную папку…': 'Opening cloud folder…',
    'Открыто в': 'Opened in',
    'Открыть в': 'Open in',
    'Открыть в IINA / VLC': 'Open in IINA / VLC',
    'Ошибка потока оригинала': 'Original stream error',
    'Папка · открыть': 'Folder · open',
    'Папка медиатеки': 'Library folder',
    'Повторить': 'Try again',
    'Подготавливаем видео для браузера…': 'Preparing video for the browser…',
    'Подготавливаем видео и запас для просмотра…': 'Preparing video and buffering…',
    'Подготавливаем выбранное место…': 'Loading selected position…',
    'Подготовка…': 'Preparing…',
    'Подготовлено вперёд:': 'Buffered ahead:',
    'Подгружаем следующие фрагменты из облака…': 'Fetching the next segments from the cloud…',
    'Позиция фильма': 'Playback position',
    'Показано': 'Showing',
    'Поток браузера остановлен. Вернуться можно с последнего сохранённого места.': 'Browser stream paused. Resume from the last saved position.',
    'Предыдущее': 'Previous',
    'Продолжить в браузере': 'Resume in browser',
    'Просмотр': 'Watch',
    'Просмотр закрыт': 'Player closed',
    'Просмотр с Google Диска': 'Watch from Google Drive',
    'Скопировать адрес': 'Copy address',
    'Следующее →': 'Next →',
    'Смотреть в браузере': 'Play in browser',
    'Совместимый режим · до 1080p': 'Compatibility mode · up to 1080p',
    'Совпадений нет. Измените поиск.': 'No matches. Try another search.',
    'Соединение прервалось. Нажмите «Повторить».': 'Connection lost. Select “Try again”.',
    'ТБ': 'TB',
    'Только на этом Mac': 'Only on this Mac',
    'Этот браузер не поддерживает потоковый плеер. Откройте видео в IINA.': 'This browser cannot play the stream. Open the video in IINA.',
    'без перекодирования видео…': 'without re-encoding video…',
    'в самом видео для начала просмотра.': 'on the video to start playback.',
    'видео открывается кнопкой': 'open video with',
    'звук упаковывается в AAC. Поддержка HEVC/HDR зависит от браузера и экрана. Совместимый режим до 1080p выбирается отдельно. Кэш временный. Вся медиатека на Mac не скачивается. Адрес потока содержит локальный ключ доступа — не передавайте его другим людям.': 'audio is converted to AAC. HEVC/HDR support depends on the browser and display. Choose compatibility mode for up to 1080p. Flow caches data temporarily without downloading your entire library. Keep the stream address private. It contains a local access key.',
    'из': 'of',
    'оригинальная видеодорожка, без потери качества': 'original video track, full quality',
    'продолжить с': 'resume from',
    'с': 's',
    'с. Оригинал также можно открыть в IINA.': 's. You can also open the original in IINA.',
    'смотреть': 'play',
    'совместимый режим, до 1080p': 'compatibility mode, up to 1080p',
    'с…': 's…',
    'читает оригинал с подгрузкой в памяти. В браузере оригинальная видеодорожка, включая 4K, передаётся без перекодирования': 'buffers the original in memory. The browser receives the original video track, including 4K, without re-encoding',
}


def mark_uri():
    return b"data:image/svg+xml;base64," + base64.b64encode(Path(__file__).with_name("mark.svg").read_bytes())


@lru_cache(maxsize=6)
def asset(name, language):
    if name not in {"watch.html", "player.html", "watch.js"}:
        raise ValueError(name)
    source = Path(__file__).with_name(name).read_bytes()
    if name.endswith(".html"):
        # Embed the same artwork in the header and tab without a second authenticated request.
        source = source.replace(b"{{FLOW_MARK}}", mark_uri())
    if language != "en":
        return source
    # Match entire static text spans, never substrings in code or HTML.
    text = source.decode().replace('lang="ru"', 'lang="en"')

    def localize(match):
        part = match.group().rstrip()
        return _STRINGS.get(part, part) + match.group()[len(part):]

    return re.sub(r"[А-Яа-яЁё][А-Яа-яёЁa-zA-Z0-9 ·/«»–—…,.:?!()%→+\-]*", localize, text).encode()
