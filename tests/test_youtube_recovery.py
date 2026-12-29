"""Synthetic downloader messages only. Never query a browser or the user's account."""
import pytest

from flow import i18n
from flow.source_issues import explain, temporary_failure, youtube_auth_required

VIDEO = "https://youtu.be/example_123?si=secret"


@pytest.mark.parametrize("message", [
    "ERROR: [youtube] example_429: Sign in to confirm you’re not a bot",
    "WARNING: HTTP Error 403\nERROR: [youtube] Sign in to confirm your age",
    "ERROR: [youtube] Private video. Sign in if you've been granted access to this video",
    "This video is age-restricted",
    "Join this channel to get access to members-only content",
    "Login required",
    "YouTube просит подтвердить, что вы не робот.",
    "Требуется вход в аккаунт",
    "CAPTCHA required",
])
def test_explicit_authentication_prompt(message):
    assert youtube_auth_required(message)


@pytest.mark.parametrize("message", [
    "Private video",
    "WARNING: cookies expired. Sign in to confirm your age",
    "WARNING: Sign in to confirm you're not a bot\nERROR: Video unavailable",
    "ERROR: Sign in to confirm your age\nERROR: Requested format is not available",
    "ERROR: unable to download video data: HTTP Error 403: Forbidden",
    "ERROR: HTTP Error 429: Too Many Requests. Please sign in later",
    "[download] Destination: Sign in to watch.mp4",
    'FLOW:{"filename":"Sign in to watch.mp4"}',
    "ERROR: [youtube] captcha_123: This video is unavailable",
    "ERROR: Cookies are stale",
    "ERROR: n challenge solving failed",
    "ERROR: failed to download https://example.invalid/captcha",
    "ERROR: [youtube] Video unavailable. This video has been removed",
    "Unable to read Safari sign-in data.",
])
def test_never_use_an_account_just_for_a_warning_or_media_error(message):
    assert not youtube_auth_required(message)


@pytest.mark.parametrize("language", ["ru", "en"])
def test_access_recovery_is_only_for_explicit_safari_denial(monkeypatch, language):
    monkeypatch.setattr(i18n, "LANGUAGE", language)
    permission = "Full Disk Access" if language == "en" else "Полный доступ к диску"
    for error in ("Cannot access Safari cookies", "Нет доступа к cookies Safari"):
        info = explain(error, VIDEO)
        assert info["recovery"] == "privacy"
        assert permission in info["steps"] and "Chrome" in info["steps"]
    for error in ("Safari sign-in data not found", "YouTube не принял вход из Safari"):
        info = explain(error, VIDEO)
        assert info["recovery"] == "signin" and info["browser"] == "Safari"
        assert permission not in info["steps"]
    for error in ("Не удалось прочитать данные входа Safari.", "Unable to read Safari sign-in data."):
        info = explain(error, VIDEO)
        assert "recovery" not in info and permission not in info["steps"]
        assert "yt-dlp" in info["steps"] and "Chrome" in info["steps"]
    info = explain("Sign in to confirm your age", VIDEO)
    assert info["recovery"] == "signin" and "Chrome" in info["steps"]
    assert info.get("browser") != "Safari" and permission not in info["steps"]
    info = explain("Private video. Sign in if you have access", VIDEO)
    assert "recovery" not in info and permission not in info["steps"]


@pytest.mark.parametrize("language", ["ru", "en"])
def test_suggest_the_separate_chrome_window_only(monkeypatch, language):
    monkeypatch.setattr(i18n, "LANGUAGE", language)
    for error in ("Chrome profile for Flow is busy.", "Профиль Chrome для Flow занят.",
                  "Could not open the separate Chrome profile for Flow.",
                  "Проверьте вход в YouTube в отдельном окне Chrome для Flow.",
                  "YouTube asks you to confirm you are not a bot in Chrome for Flow."):
        info = explain(error + " /private/secret", VIDEO)
        assert info["browser"] == "Chrome" and info["action"] == "tools"
        assert "secret" not in str(info) and "Safari" not in str(info)
        assert info.get("recovery") == ("challenge" if "bot" in error else None)
    busy = explain("ERROR: Chrome database is locked", VIDEO)
    assert ("seconds" if language == "en" else "секунд") in busy["steps"]


def test_verification_warning_cannot_mask_a_different_failure():
    info = explain("WARNING: [youtube] Sign in to confirm your age\nERROR: HTTP Error 429", VIDEO)
    assert not info["action"] and "youtubeID" not in info
    info = explain("WARNING: [youtube] Sign in to confirm your age\nERROR: HTTP Error 403", VIDEO)
    assert info["action"] == "updates" and "recovery" not in info
    assert not temporary_failure("CAPTCHA required after connection reset")
