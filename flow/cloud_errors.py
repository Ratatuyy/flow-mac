from .safety import redacted
from .i18n import translate as _t


def cloud_problem(error):
    detail = redacted(str(error))
    text = detail.lower()
    if any(s in text for s in ("storagequotaexceeded", "storage quota has been exceeded")):
        return {"code": "storage_full", "error": _t("В Google Drive закончилось свободное место."), "retry": False}
    if any(s in text for s in ("ratelimit", "rate_limit", "quota exceeded", "too many requests", "429")):
        return {
            "code": "rate_limit",
            "error": _t("Google Drive временно ограничил запросы подключения. Подождите около минуты и повторите. Если это повторяется, подключите собственный Client ID rclone."),
            "retry": True,
        }
    if any(s in text for s in ("invalid_grant", "unauthorized", "invalid credentials", "token has been expired")):
        return {
            "code": "authorization",
            "error": _t("Google Drive требует повторного входа в подключении rclone."),
            "retry": False,
        }
    return {
        "code": "cloud_error",
        "error": _t("Не удалось получить данные из облака. Проверьте подключение и повторите."),
        "retry": True,
        "details": detail[-1500:],
    }
