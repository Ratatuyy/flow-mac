"""Write into a separate job-owned directory. The downloader's verified file is immutable."""
import re

from . import skip
from .config import tool
from .i18n import translate as _t
from .process import json_run, monitored
from .safety import FlowError, extra_output_bytes


def probe(path):
    return json_run([tool("ffprobe"), "-v", "error", "-of", "json", "-show_chapters",
                     "-show_format", "-show_streams", str(path)])


def shifted(t, cuts):
    return round(t - sum(max(0, min(t, b)-a) for a, b, _ in cuts), 3)


def stamp(ms):
    seconds, fraction = divmod(ms, 1000)
    m, s = divmod(seconds, 60)
    return f"{m//60:02d}:{m%60:02d}:{s:02d},{fraction:03d}"


def subtitles(text, cuts):
    cues = []
    for block in re.split(r"\n\n+", text.replace("\r", "").strip()):
        if not block:
            continue
        lines = block.splitlines()
        if len(lines) < 3:
            raise FlowError(_t("Не удалось проверить субтитры. Оригинал сохранён."))
        times = []
        for h, m, s, ms in re.findall(r"(\d+):(\d+):(\d+),(\d+)", lines[1]):
            t = int(h)*3600+int(m)*60+int(s)+int(ms)/1000
            times.append(round(shifted(t, cuts)*1000))
        if len(times) != 2:
            raise FlowError(_t("Не удалось проверить субтитры. Оригинал сохранён."))
        if times[0] < times[1]:
            cues.append(f"{len(cues)+1}\n{stamp(times[0])} --> {stamp(times[1])}\n" + "\n".join(lines[2:]))
    return "\n\n".join(cues)


def chapters(data, originals):
    marks, duration = data["spans"], data["duration"]
    cuts = marks if data["mode"] == "cut" else []
    titles = {}
    for row in originals:
        t = skip.seconds(row.get("start_time"))
        if t < duration:
            titles[t] = str(row.get("title") or row.get("tags", {}).get("title") or _t("Видео"))
    points = sorted({0, duration, *titles, *(t for a, b, _ in marks for t in (a, b))})
    result = [";FFMETADATA1"]
    name = _t("Видео")
    for a, b in zip(points, points[1:], strict=False):
        name = titles.get(a, name)
        start, end = [round(shifted(t, cuts)*1000) for t in (a, b)]
        if start >= end:
            continue
        ad = next((c for x, y, c in marks if x <= a < y), None)
        label = ("[Flow Skip] " + skip.CATEGORIES[ad] + " · " if ad else "") + name
        label = re.sub(r"([\\#;=])", r"\\\1", " ".join(label.splitlines()))[:512]
        result.append(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={start}\nEND={end}\ntitle={label}")
    return "\n".join(result)+"\n"


def tracks(info, kind):
    return [s for s in info["streams"] if s["codec_type"] == kind]


def contents(info):
    return {str(k).lower(): v for k, v in info.get("format", {}).get("tags", {}).items()}


def cut_args(path, info, cuts, folder, guard):
    # One streaming pass, bounded memory. Use original media timestamps for both
    # filters, avoiding drift from concatenating hundreds of rounded audio trims.
    video = [v for v in tracks(info, "video") if not v.get("disposition", {}).get("attached_pic")]
    if len(video) != 1 or video[0].get("color_transfer") in ("smpte2084", "arib-std-b67"):
        raise FlowError(_t("Для этого видео выберите умный пропуск, чтобы сохранить цвет и дорожки."))
    inputs, subs = [], []
    for i, stream in enumerate(tracks(info, "subtitle")):
        if stream["codec_name"] not in ("subrip", "mov_text", "webvtt", "ass", "ssa"):
            raise FlowError(_t("Для этого видео выберите умный пропуск, чтобы сохранить цвет и дорожки."))
        sub = folder / f"source{i}.srt"
        monitored([tool("ffmpeg"), "-nostdin", "-y", "-v", "error", "-i", str(path), "-map", f"0:s:{i}", str(sub)], guard)
        text = subtitles(sub.read_text(), cuts)
        if not text:
            continue  # No text outside the removed intervals.
        sub.write_text(text+"\n\n")
        number = len(inputs)//2
        inputs += ["-i", str(sub)]
        flags = "+".join(k for k in ("default", "forced", "hearing_impaired") if stream["disposition"].get(k)) or "0"
        subs += ["-map", f"{2+number}:0", f"-disposition:s:{number}", flags]
        for key in ("language", "title"):
            if value := stream.get("tags", {}).get(key):
                subs += [f"-metadata:s:s:{number}", f"{key}={value}"]
    cond = "+".join(f"gte(t,{a})*lt(t,{b})" for a, b, _ in cuts)
    offset = "+".join(f"gte(PTS*TB,{b})*{b-a:.3f}" for a, b, _ in cuts)
    vi = tracks(info, "video").index(video[0])
    args = ["-map", "0:v", "-map", "0:a?", *subs, "-c", "copy",
            f"-filter:v:{vi}", f"select='not({cond})',setpts='PTS-({offset})/TB'",
            f"-c:v:{vi}", "libx264", f"-crf:v:{vi}", "17", f"-preset:v:{vi}", "veryfast",
            f"-fps_mode:v:{vi}", "vfr", "-c:s", "mov_text" if path.suffix == ".mp4" else "srt"]
    if tracks(info, "audio"):
        args += ["-af", f"aselect='not({cond})',asetpts='PTS-({offset})/TB',aresample=async=1:min_hard_comp=0.01",
                 "-c:a", "aac", "-b:a", "256k"]
    return inputs, args, len(inputs)//2


def render(path, info, data, folder, guard, progress, originals=()):
    folder.mkdir(exist_ok=True)
    target = folder / ("result" + path.suffix)
    cut = data["mode"] == "cut"
    expected = data["duration"] - (data["total"] if cut else 0)
    if expected < .2 or path.suffix not in (".mp4", ".mkv"):
        raise FlowError(_t("Разметка не подходит для файла. Оригинал сохранён."))
    meta = folder / "chapters.txt"
    meta.write_text(chapters(data, info.get("chapters") or originals or []))
    args = [tool("ffmpeg"), "-nostdin", "-y", "-v", "error", "-xerror", "-progress", "pipe:1",
            "-i", str(path), "-f", "ffmetadata", "-i", str(meta)]
    tags = contents(info)
    comment = tags.get("comment", "")
    if cut:
        inputs, streams, sub_count = cut_args(path, info, data["spans"], folder, guard)
        args += inputs + streams
    else:
        sub_count = len(tracks(info, "subtitle"))
        args += ["-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-c", "copy"]
        comment = skip.comment(data)+"\n"+comment
    args += ["-map_metadata", "0", "-map_chapters", "1", "-metadata", "comment="+comment+"\n"+skip.CREDIT]
    if path.suffix == ".mp4":
        args += ["-movflags", "+faststart"]
    else:
        args += ["-map", "0:t?"]

    def tick(line):
        if line.startswith("out_time_us=") and line.split("=")[1].strip().isdigit():
            progress(min(.99, int(line.split("=")[1])/1e6/expected))

    monitored([*args, str(target)], guard, tick)
    result = probe(target)
    duration = skip.seconds(result["format"].get("duration"))
    valid = (abs(duration-expected) <= .5 and len(tracks(result, "subtitle")) == sub_count
             and len(result.get("chapters", [])) == meta.read_text().count("\n[CHAPTER]\n")
             and (cut or contents(result).get("comment", "").startswith(skip.comment(data))))
    for kind in ("video", "audio"):
        before, after = tracks(info, kind), tracks(result, kind)
        valid &= len(before) == len(after)
        for old, new in zip(before, after, strict=False):
            if old.get("disposition", {}).get("attached_pic"):
                continue
            if not cut:
                valid &= old["codec_name"] == new["codec_name"]
            length = skip.seconds(new.get("duration"))
            original = skip.seconds(old.get("duration"))
            if length and original and abs(original-data["duration"]) < .4:
                valid &= abs(length-expected) < .6
            if kind == "audio":
                valid &= old["channels"] == new["channels"]
                valid &= old.get("tags", {}).get("language", "und") == new.get("tags", {}).get("language", "und")
    if not valid:
        raise FlowError(_t("Проверка дорожек Flow Skip не пройдена. Оригинал сохранён."))
    monitored([tool("ffmpeg"), "-nostdin", "-xerror", "-v", "error", "-i", str(target), "-t", "1",
               "-map", "0:V", "-map", "0:a?", "-f", "null", "-"], guard)
    return target


def prepare(executor, path, lookup, reserve):
    if lookup is None:
        return path
    video, raw = lookup
    executor.guard()
    from .variants import fingerprint
    previous = executor.job["meta"].get("flow_skip") or {}
    source = fingerprint(path)
    folder = executor.stage / "flow-skip"
    target = folder / ("result" + path.suffix)
    # Resume an interrupted delivery byte for byte, including Matroska file IDs.
    if previous.get("applied") and previous.get("id") == video:
        if (previous.get("source") == source and target.is_file() and not target.is_symlink()
                and previous.get("result") == fingerprint(target)):
            return target
        raw = [dict(category=c, segment=[a, b], actionType="skip") for a, b, c in previous["candidates"]]
        if previous.get("highlight") is not None:
            raw.append(dict(category=skip.POINT, segment=[previous["highlight"]]*2, actionType="poi"))
    info = probe(path)
    data = skip.report(video, info["format"].get("duration"), executor.options, raw)
    executor.db.update_meta(executor.job["id"], flow_skip=data)
    if not data["duration"] or (data["mode"] == "cut" and not data["spans"]):
        return path
    executor.state("processing")
    reserve(extra_output_bytes(target, path.stat().st_size))
    target = render(path, info, data, folder, executor.guard, executor.progress, executor.job["meta"].get("chapters"))
    if fingerprint(path) != source:
        raise FlowError(_t("Проверка дорожек Flow Skip не пройдена. Оригинал сохранён."))
    executor.db.update_meta(executor.job["id"], flow_skip=dict(data, applied=True, source=source,
                                                             result=fingerprint(target)))
    return target
