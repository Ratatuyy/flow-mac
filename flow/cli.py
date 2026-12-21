from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from . import __version__
from .config import HOME, config, save_config
from .db import Database, STATES
from .safety import FlowError, destination, synced, volume_identity, planned_volume


def parser():
    p = argparse.ArgumentParser(prog="flow", description="Flow · загрузки и облачная медиатека", add_help=False)
    p.add_argument("--help", "-h", action="help", help="Показать справку")
    p.add_argument("--version", action="version", version="Flow " + __version__, help="Показать версию")
    p.add_argument(
        "command",
        nargs="?",
        default="",
        help="watch, upload, status, doctor, service, config, library, update, uninstall или ссылка",
    )
    p.add_argument("sources", nargs="*", help="Ссылки, пути или параметры команды")
    p.add_argument("--dest", help="Папка: gdrive:Путь или локальный путь")
    p.add_argument("--enqueue", action="store_true", help="Добавить без интерфейса (для скриптов)")
    p.add_argument("--move", action="store_true", help="Удалить локальный оригинал после проверки копии")
    p.add_argument("--yes", action="store_true", help="Подтверждение удаления исходника или установки обновления")
    p.add_argument("--dry-run", action="store_true", help="Показать план удаления Flow без изменений")
    p.add_argument("--stop", action="store_true", help="Остановить Flow Watch")
    p.add_argument("--no-open", action="store_true", help="Запустить просмотр без открытия браузера")
    p.add_argument("--json", action="store_true", help="Машиночитаемый вывод")
    p.add_argument("--offline", action="store_true", help="Диагностика без обращения к облаку")
    p.add_argument("--share", action="store_true", help="Только doctor. Вывести краткий отчёт без личных данных")
    p.add_argument("--root", help="Облачная папка для Flow Watch")
    p.add_argument("--mode", choices=("safe", "fast", "stream"), help="Режим обработки")
    p.add_argument("--quality", help="best или высота видео")
    p.add_argument("--container", choices=("mp4", "mkv"), help="Контейнер видео")
    p.add_argument("--audio-languages", help="Предпочитаемые языки видео, например ru,en")
    p.add_argument("--versions", help="Версии через запятую: original,high,qhd,fhd,small; без флага — только оригинал")
    p.add_argument("--keep-versions", help="Версии для сохранения локально через запятую")
    p.add_argument("--versions-dir", help="Локальная папка для --keep-versions")
    return p


def enqueue(sources, args, upload=False):
    from .catalog import analyze, compare_or_wait, upload_item
    from .services import ensure_worker

    dest = destination(args.dest or config()["destination"])
    options = config()
    options["volume"] = planned_volume(dest)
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
            raise FlowError("Для --move выберите original в --versions")
    options["delete_original"] = args.move
    if args.move and not args.yes:
        raise FlowError("Для удаления оригиналов после проверки нужны --move --yes или подтверждение в интерфейсе")
    ids = []
    torrent_group = uuid.uuid4().hex if len(sources) > 1 else None
    for source in sources:
        if upload and Path(source).expanduser().exists():
            source = str(Path(source).expanduser().absolute())
            result = {"kind": "upload", "items": [upload_item(source)]}
        else:
            result = analyze(source)
        if upload and result["kind"] != "upload":
            raise FlowError("flow upload принимает локальный файл или папку")
        rows = (
            compare_or_wait(result["items"], dest, options=options)
            if result["kind"] == "video"
            else [{"item": i, "state": "new"} for i in result["items"]]
        )
        if any(r["state"] == "uncertain" for r in rows):
            raise FlowError("Есть неоднозначные совпадения. Откройте интерфейс для выбора.")
        group = uuid.uuid4().hex if len(rows) > 1 else None
        if result["kind"] == "torrent":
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
                    raise FlowError("Удаление из синхронизируемой папки запрещено")
            ids.append(
                Database().add(result["kind"], item["webpage_url"], item.get("title", source),
                               row.get("dest", dest), opts, item, group)
            )
    ensure_worker()
    print(json.dumps({"added": ids}, ensure_ascii=False) if args.json else f"Добавлено заданий: {len(ids)}")


def main():
    # Child tools (notably yt-dlp launching Deno) need the same fallback as tool().
    paths = os.environ.get("PATH", os.defpath).split(os.pathsep)
    paths.extend(path for path in ("/opt/homebrew/bin", "/usr/local/bin") if path not in paths)
    os.environ["PATH"] = os.pathsep.join(paths)
    p = parser()
    args = p.parse_args()
    if args.dry_run and args.command != "uninstall":
        p.error("--dry-run доступен только для flow uninstall")
    if args.share and args.command != "doctor":
        p.error("--share доступен только для flow doctor")
    Database()
    try:
        command = args.command
        if command == "uninstall":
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
                    raise FlowError("Из отдельного профиля нельзя остановить основной Flow Watch.")
                print("Flow Watch остановлен")
            else:
                print(start(args.root or (args.sources[0] if args.sources else None), not args.no_open))
        elif command == "status":
            rows = Database().jobs()
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                if not rows:
                    print("Очередь пуста")
                for j in rows:
                    print(f"{j['id'][:8]}  {STATES[j['state']]:24} {j['progress']:6.0%}  {j['title']}")
                    if j["error"]:
                        print("          " + j["error"])
                print("\nВременные файлы и история:", HOME)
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
                print("Очередь в фоне:", "работает" if running("worker") else "остановлена")
                print("Папка загрузки Flow: " + config()["destination"])
        elif command == "service":
            from .services import install_service, stop_service, running

            action = args.sources[0] if args.sources else "status"
            if action == "start":
                install_service("worker")
                print("Фоновая очередь запущена; автозапуск при входе включён")
            elif action == "stop":
                if stop_service("worker") is False:
                    raise FlowError("Из отдельного профиля нельзя остановить основную очередь.")
                print("Фоновая очередь остановлена")
            elif action == "status":
                print("Работает" if running("worker") else "Остановлена")
            else:
                raise FlowError("flow service start | stop | status")
        elif command == "config":
            if not args.sources:
                print(json.dumps(config(), ensure_ascii=False, indent=2))
            elif len(args.sources) == 2:
                key, value = args.sources
                if key not in config():
                    raise FlowError("Неизвестная настройка")
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
                save_config({key: value})
                print("Настройка сохранена")
            else:
                raise FlowError("flow config [ключ значение]")
        elif command == "library":
            from .catalog import audit, import_library

            if args.sources and args.sources[0] == "import":
                print(import_library(destination(args.dest or config()["destination"])))
            else:
                print(json.dumps(audit(), ensure_ascii=False, indent=2))
        elif command == "update":
            from .installation import install
            from .updates import latest, apply_release

            if args.sources:
                if len(args.sources) != 1:
                    raise FlowError("Укажите одну папку исходников Flow")
                version = install(Path(args.sources[0]).expanduser().resolve(), report=print)
            else:
                tag = latest()
                if not tag:
                    print("У вас актуальная версия Flow " + __version__)
                    return
                if not args.yes:
                    print(f"Доступна версия {tag}. Для установки выполните flow update --yes")
                    return
                version = apply_release(tag)
            print(f"Flow {version} установлен. Заново откройте интерфейс. Уже открытый просмотр продолжит работу.")
        elif command in ("pause", "resume", "cancel"):
            if not args.sources:
                raise FlowError("Укажите ID задания")
            matches = [j for j in Database().jobs() if j["id"].startswith(args.sources[0])]
            if len(matches) != 1:
                raise FlowError("Нужен однозначный ID задания")
            Database().control(matches[0]["id"], command)
            if command == "resume":
                from .services import ensure_worker

                ensure_worker()
            print("Состояние обновлено")
        else:
            upload = command == "upload"
            sources = args.sources if upload else ([command] if command else []) + args.sources
            if args.enqueue:
                if not sources:
                    raise FlowError("Добавьте хотя бы один источник")
                enqueue(sources, args, upload)
            else:
                from .ui import FlowApp

                if FlowApp(sources, upload).run() == "relaunch":
                    launcher = str(Path.home() / ".local/bin/flow")
                    os.execv(launcher, [launcher])
    except KeyboardInterrupt:
        print("\nFlow закрыт. Фоновая очередь сохраняется.", file=sys.stderr)
    except Exception as e:
        from .safety import redacted

        print("Flow: " + redacted(str(e)), file=sys.stderr)
        raise SystemExit(1) from None
