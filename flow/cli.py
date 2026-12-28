from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path
from . import __version__
from .config import HOME, config, save_config
from .db import Database, STATES
from .safety import FlowError, destination, synced, volume_identity, planned_volume
from .i18n import translate as _t


def parser():
    p = argparse.ArgumentParser(prog="flow", description=_t("Flow · загрузки и облачная медиатека"), add_help=False)
    p.add_argument("--help", "-h", action="help", help=_t("Показать справку"))
    p.add_argument("--version", action="version", version="Flow " + __version__, help=_t("Показать версию"))
    p.add_argument(
        "command",
        nargs="?",
        default="",
        help=_t("watch, upload, status, doctor, service, config, torrent-port, library, language, setup-test, menubar, update, uninstall или ссылка"),
    )
    p.add_argument("sources", nargs="*", help=_t("Ссылки, пути или параметры команды"))
    p.add_argument("--dest", help=_t("Папка: gdrive:Путь или локальный путь"))
    p.add_argument("--enqueue", action="store_true", help=_t("Добавить без интерфейса (для скриптов)"))
    p.add_argument("--move", action="store_true", help=_t("Удалить локальный оригинал после проверки копии"))
    p.add_argument("--yes", action="store_true", help=_t("Подтвердить удаление, обновление или действие с портом"))
    p.add_argument("--dry-run", action="store_true", help=_t("Показать план удаления Flow без изменений"))
    p.add_argument("--stop", action="store_true", help=_t("Остановить Flow Watch"))
    p.add_argument("--no-open", action="store_true", help=_t("Запустить просмотр без открытия браузера"))
    p.add_argument("--json", action="store_true", help=_t("Машиночитаемый вывод"))
    p.add_argument("--offline", action="store_true", help=_t("Диагностика без обращения к облаку"))
    p.add_argument("--share", action="store_true", help=_t("Только doctor. Вывести краткий отчёт без личных данных"))
    p.add_argument("--root", help=_t("Облачная папка для Flow Watch"))
    p.add_argument("--mode", choices=("safe", "fast", "stream"), help=_t("Режим обработки"))
    p.add_argument("--quality", help=_t("best или высота видео"))
    p.add_argument("--container", choices=("mp4", "mkv"), help=_t("Контейнер видео"))
    p.add_argument("--skip-mode", choices=("original", "smart", "cut"), help=_t("Интеграции YouTube"))
    p.add_argument("--audio-languages", help=_t("Предпочитаемые языки видео, например ru,en"))
    p.add_argument("--versions", help=_t("Версии через запятую: original,high,qhd,fhd,small; без флага — только оригинал"))
    p.add_argument("--keep-versions", help=_t("Версии для сохранения локально через запятую"))
    p.add_argument("--versions-dir", help=_t("Локальная папка для --keep-versions"))
    return p


def enqueue(sources, args, upload=False):
    from .catalog import analyze, compare_or_wait, upload_item
    from .services import ensure_worker

    dest = destination(args.dest or config()["destination"])
    options = config()
    options["volume"] = planned_volume(dest)
    if getattr(args, "skip_mode", None):
        options["skip_mode"] = args.skip_mode
    for key in ("mode", "quality", "container"):
        if getattr(args, key):
            options[key] = getattr(args, key)
    if args.versions is not None or args.keep_versions is not None:
        from .variants import selection
        plan = {}
        for raw, target in ((args.versions or "", "destination"), (args.keep_versions or "", "local")):
            for key in filter(None, (v.strip() for v in raw.split(","))):
                plan.setdefault(key, []).append(target)
        options["video_variants"] = plan
        options["split_variants"] = True
        options["variants_local_dir"] = args.versions_dir or ""
        if args.keep_versions:
            options["variants_local_volume"] = planned_volume(options["variants_local_dir"])
        selection(options)
        if args.move and "destination" not in plan.get("original", []):
            raise FlowError(_t("Для --move выберите original в --versions"))
    options["delete_original"] = args.move
    if args.move and not args.yes:
        raise FlowError(_t("Для удаления оригиналов после проверки нужны --move --yes или подтверждение в интерфейсе"))
    ids = []
    torrent_group = uuid.uuid4().hex if len(sources) > 1 else None
    for source in sources:
        if upload and Path(source).expanduser().exists():
            source = str(Path(source).expanduser().absolute())
            result = {"kind": "upload", "items": [upload_item(source)]}
        else:
            result = analyze(source)
        if upload and result["kind"] != "upload":
            raise FlowError(_t("flow upload принимает локальный файл или папку"))
        rows = (
            compare_or_wait(result["items"], dest, options=options)
            if result["kind"] == "video"
            else [{"item": i, "state": "new"} for i in result["items"]]
        )
        if any(r["state"] == "uncertain" for r in rows):
            raise FlowError(_t("Есть неоднозначные совпадения. Откройте интерфейс для выбора."))
        group = uuid.uuid4().hex if len(rows) > 1 else None
        if result["kind"] == "torrent":
            from .torrent_preferences import sharing_notice
            if not args.json:
                print(sharing_notice(options["torrent_upload_kbps"]), file=sys.stderr)
            group = torrent_group
        for row in rows:
            if row["state"] == "present":
                continue
            item = row["item"]
            opts = options.copy()
            if item.get("_size", {}).get("bytes"):
                opts["expected_bytes"] = item["_size"]["bytes"]
            if result["kind"] == "video":
                from .audio import preferred

                opts["preferred_audio"] = getattr(args, "audio_languages", None) or options.get("audio_language", "")
                preferred(opts["preferred_audio"])
            if result["kind"] == "upload":
                opts["source_volume"] = volume_identity(source)
                opts["preserve_source_folder"] = not args.move
                if args.move and synced(Path(source)):
                    raise FlowError(_t("Удаление из синхронизируемой папки запрещено"))
            ids.append(
                Database().add(result["kind"], item["webpage_url"], item.get("title", source),
                               row.get("dest", dest), opts, item, group)
            )
    ensure_worker()
    print(json.dumps({"added": ids}, ensure_ascii=False) if args.json else _t('Добавлено заданий: {}').format(len(ids)))


def main():
    # Child tools (notably yt-dlp launching Deno) need the same fallback as tool().
    paths = os.environ.get("PATH", os.defpath).split(os.pathsep)
    paths.extend(path for path in ("/opt/homebrew/bin", "/usr/local/bin") if path not in paths)
    os.environ["PATH"] = os.pathsep.join(paths)
    p = parser()
    args = p.parse_args()
    if args.dry_run and args.command != "uninstall":
        p.error(_t("--dry-run доступен только для flow uninstall"))
    if args.share and args.command != "doctor":
        p.error(_t("--share доступен только для flow doctor"))
    if args.command == "setup-test":
        from .trial import launch
        if args.sources or args.enqueue or args.move:
            p.error("flow setup-test")
        return launch()
    from . import recovery
    try:
        if not args.command and not args.enqueue:
            if not recovery.startup(gui=False):
                raise SystemExit(1)
        else:
            Database()
        command = args.command
        if command == "language":
            from .i18n import LANGUAGE, set_language
            if not args.sources:
                print(LANGUAGE)
            elif len(args.sources) == 1:
                set_language(args.sources[0])
                print("Language saved. Reopen Flow." if args.sources[0] == "en" else "Язык сохранён. Откройте Flow заново.")
            else:
                raise FlowError("flow language ru | en")
        elif command == "menubar":
            from .menubar import command as menu_command
            menu_command(args.sources)
        elif command == "uninstall":
            from .uninstall import uninstall
            if args.sources or args.enqueue or args.move:
                raise FlowError("flow uninstall [--dry-run | --yes]")
            uninstall(preview=args.dry_run, confirmed=args.yes)
        elif command == "worker":
            from .worker import worker

            worker()
        elif command == "watch-server":
            from .watch import serve

            serve()
        elif command == "watch":
            from .services import stop_service
            from .watch import start

            if args.stop:
                if stop_service("watch") is False:
                    raise FlowError(_t("Из отдельного профиля нельзя остановить основной Flow Watch."))
                print(_t("Flow Watch остановлен"))
            else:
                print(start(args.root or (args.sources[0] if args.sources else None), not args.no_open))
        elif command == "status":
            rows = Database().jobs()
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                if not rows:
                    print(_t("Очередь пуста"))
                for j in rows:
                    print(f"{j['id'][:8]}  {STATES[j['state']]:24} {j['progress']:6.0%}  {j['title']}")
                    if j["error"]:
                        print("          " + j["error"])
                print(_t("\nВременные файлы и история:"), HOME)
        elif command == "doctor":
            from .services import doctor, running

            if args.share:
                from .services import support_report

                print(json.dumps(support_report(), ensure_ascii=False, indent=2))
                return
            result = doctor(not args.offline)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                for name, ok, detail in result:
                    print(("✓ " if ok else "! ") + name + ": " + detail)
                print(_t("Очередь в фоне:"), _t("работает") if running("worker") else _t("остановлена"))
                print(_t("Папка загрузки Flow: ") + config()["destination"])
        elif command == "service":
            from .services import install_service, stop_service, running

            action = args.sources[0] if args.sources else "status"
            if action == "start":
                install_service("worker")
                print(_t("Фоновая очередь запущена; автозапуск при входе включён"))
            elif action == "stop":
                if stop_service("worker") is False:
                    raise FlowError(_t("Из отдельного профиля нельзя остановить основную очередь."))
                print(_t("Фоновая очередь остановлена"))
            elif action == "status":
                print(_t("Работает") if running("worker") else _t("Остановлена"))
            else:
                raise FlowError("flow service start | stop | status")
        elif command == "torrent-port":
            from .torrent import check_peer_port
            from .torrent_preferences import check_notice

            if not args.yes or args.sources or args.offline:
                raise FlowError(check_notice() + "  flow torrent-port --yes")
            print(check_peer_port())
        elif command == "config":
            if not args.sources:
                print(json.dumps(config(), ensure_ascii=False, indent=2))
            elif len(args.sources) == 2:
                key, value = args.sources
                if key not in config():
                    raise FlowError(_t("Неизвестная настройка"))
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
                if key == "torrent_port_mapping" and value is True and not args.yes:
                    from .torrent_preferences import mapping_consent
                    raise FlowError(mapping_consent() + "  flow config torrent_port_mapping true --yes")
                save_config({key: value})
                if key == "torrent_port_mapping":
                    from .torrent import apply_peer_mapping
                    from .torrent_preferences import mapping_warning
                    try:
                        apply_peer_mapping(value)
                    except (OSError, FlowError, ValueError):
                        raise FlowError(mapping_warning()) from None
                print(_t("Настройка сохранена"))
            else:
                raise FlowError(_t("flow config [ключ значение]"))
        elif command == "library":
            from .catalog import audit, import_library

            if args.sources and args.sources[0] == "import":
                print(import_library(destination(args.dest or config()["destination"])))
            else:
                print(json.dumps(audit(), ensure_ascii=False, indent=2))
        elif command == "update":
            from .installation import install
            from .updates import latest, apply_release, desktop_instructions, frozen

            if args.sources:
                if frozen():
                    raise FlowError(desktop_instructions())
                if len(args.sources) != 1:
                    raise FlowError(_t("Укажите одну папку исходников Flow"))
                version = install(Path(args.sources[0]).expanduser().resolve(), report=print)
            else:
                tag = latest()
                if not tag:
                    print(_t("У вас актуальная версия Flow ") + __version__)
                    return
                if not args.yes:
                    print(_t('Доступна версия {}. Для установки выполните flow update --yes').format(tag))
                    return
                version = apply_release(tag)
                if version is None:
                    print(desktop_instructions())
                    return
            print(_t('Flow {} установлен. Заново откройте интерфейс. Уже открытый просмотр продолжит работу.').format(version))
        elif command in ("pause", "resume", "cancel"):
            if not args.sources:
                raise FlowError(_t("Укажите ID задания"))
            matches = [j for j in Database().jobs() if j["id"].startswith(args.sources[0])]
            if len(matches) != 1:
                raise FlowError(_t("Нужен однозначный ID задания"))
            Database().control(matches[0]["id"], command)
            if command == "resume":
                from .services import ensure_worker

                ensure_worker()
            print(_t("Состояние обновлено"))
        else:
            upload = command == "upload"
            sources = args.sources if upload else ([command] if command else []) + args.sources
            if args.enqueue:
                if not sources:
                    raise FlowError(_t("Добавьте хотя бы один источник"))
                enqueue(sources, args, upload)
            else:
                from .ui import FlowApp

                result = FlowApp(sources, upload).run()
                if result in ("language", "language-setup"):
                    if result == "language-setup":
                        os.environ["FLOW_OPEN_SETUP"] = "1"
                    # A console-script restart must not import a "flow" from the working directory.
                    flags = ["-I"] if Path(sys.argv[0]).name == "flow" else []
                    os.execv(sys.executable, [sys.executable, *flags, "-m", "flow"])
                elif result == "relaunch":
                    launcher = str(Path.home() / ".local/bin/flow")
                    os.execv(launcher, [launcher])
    except (sqlite3.Error, BlockingIOError) as exc:
        print("Flow: " + recovery.explain(exc), file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        print(_t("\nFlow закрыт. Фоновая очередь сохраняется."), file=sys.stderr)
    except Exception as e:
        from .safety import redacted

        print("Flow: " + redacted(str(e)), file=sys.stderr)
        raise SystemExit(1) from None
