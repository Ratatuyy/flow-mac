"use strict";
// A file opts in via an embedded, versioned comment. Never open paths/URLs from tags.
const {mpv, core, event, overlay, menu, preferences: pref} = iina;
const names = {
  sponsor:["Реклама","Sponsor"], selfpromo:["Самореклама","Self-promotion"],
  intro:["Вступление","Intro"], outro:["Концовка","Outro"], preview:["Анонс","Preview"],
  interaction:["Подписка","Subscribe"], filler:["Лишний фрагмент","Filler"]
};
const categories = Object.keys(names);
const lang = () => pref.get("language") === "en" ? 1 : 0;
const tr = (ru, en) => lang() ? en : ru;
const seconds = n => {
  const s = Math.max(1, Math.round(n));
  return s < 60 ? s + tr(" с", "s") : Math.floor(s/60)+":"+String(s%60).padStart(2,"0");
};
const num = (k, max) => Math.max(0, Math.min(max, Number(pref.get(k)) || 0));
const key = m => [Math.round(m[0]*1000), Math.round(m[1]*1000), m[2]].join("-");
const validPoint = (t, d) => Number.isFinite(t) && t >= 0 && t < d;

function decode(tags, duration) {
  const comment = tags && (tags.COMMENT || tags.comment || tags.Comment);
  if (typeof comment !== "string" || comment.length > 100000 || !comment.startsWith("FlowSkip1:")) return null;
  let meta;
  try { meta = JSON.parse(comment.split("\n")[0].slice(10)); } catch (_) { return null; }
  if (!meta || !Number.isFinite(meta.duration) || meta.duration <= 0 ||
      !Number.isFinite(duration) || Math.abs(meta.duration-duration) > 1 ||
      typeof meta.id !== "string" || !/^[a-zA-Z0-9_-]{11}$/.test(meta.id) ||
      typeof meta.prefix !== "string" || !/^[a-f0-9]{4}$/.test(meta.prefix) ||
      !Array.isArray(meta.segments) || meta.segments.length > 128 ||
      !Array.isArray(meta.cats) || !Array.isArray(meta.excluded)) return null;
  return meta;
}

function spans(meta) {
  const chosen = categories.filter(c => meta.cats.includes(c) && pref.get(c));
  const result = [];
  const rows = meta.segments.filter(m => Array.isArray(m) && m.length === 3 &&
    chosen.includes(m[2]) && validPoint(m[0],meta.duration) && Number.isFinite(m[1]) &&
    m[1]-m[0] >= .1 && m[1] <= meta.duration && !meta.excluded.includes(key(m)));
  rows.sort((a,b) => a[0]-b[0]);
  for (const [a,b,c] of rows) {
    const prev = result[result.length-1];
    if (prev && a <= prev.b+.01) prev.b = Math.max(b, prev.b);
    else result.push({a,b,c});
  }
  return result;
}

let file, marks = [], allowed = new Set(), ready = false, mounted = false;
let notice = null, last = null, undoUntil = 0, prevTime = null, seeking = false;
let timer, generation = 0, seenPrefs = 0, inFlight = null;
function paint(value) {
  if (!notice && !value) return;
  const wasVisible = ready && !!notice;
  notice = value;
  if (!ready) return;
  // IINA synchronously asks the WebView about each mouse event while clickable.
  if (wasVisible !== !!value) overlay.setClickable(!!value);
  if (!value) { overlay.postMessage("paint", {hide:true}); return; }
  const m = value.mark;
  const done = value.done;
  const duration = seconds(m.b-m.a);
  const warning = m.c === "sponsor" && !lang() ? duration+" рекламы" : names[m.c][lang()]+" "+duration;
  overlay.postMessage("paint", {
    title: done ? tr("Пропущено ","Skipped ")+duration : warning,
    wide: warning.length > 14 || m.b-m.a >= 60,
    action: done ? tr("Отменить","Undo") : tr("Смотреть","Watch"),
    done, fill:value.fill, size:pref.get("size"), position:pref.get("position"),
    opacity:num("opacity",95), accent:pref.get("accent"), id:generation+":"+m.a
  });
}
function stats(m, sign) {
  pref.set("saved", Math.max(0, num("saved",1e12)+sign*(m.b-m.a)));
  pref.set("count", Math.max(0, num("count",1e9)+sign));
  pref.sync();
}
function restore() {
  if (!last) return;
  const m = last;
  allowed.add(m.a);
  last = inFlight = null;
  paint(null);
  stats(m,-1);
  mpv.command("seek",[String(m.a),"absolute+exact"]);
}
function act(id) {
  if (!notice || id !== generation+":"+notice.mark.a) return;
  if (notice.done) restore();
  else { allowed.add(notice.mark.a); paint(null); }
}

function tick() {
  if (!file) return;
  const now = Date.now();
  const t = mpv.getNumber("time-pos");
  if (!Number.isFinite(t)) return;
  const speed = Math.max(.05,mpv.getNumber("speed") || 1);
  if (now >= seenPrefs) {
    marks = spans(file);
    seenPrefs = now+750;
  }
  const prev = prevTime;
  prevTime = t;
  const manual = seeking || (prev !== null && (t < prev-.25 || t-prev > Math.max(1.5,speed)));
  seeking = false;
  if (!pref.get("enabled")) { paint(null); return; }
  // Automatic skips can play again after rewinding. Explicit "Watch" and
  // "Undo" decisions last until the next file, even across another seek.
  if (inFlight && (t >= inFlight.b || t < inFlight.a - .25)) inFlight = null;
  const m = marks.find(row => row.b > t && !allowed.has(row.a) && (!inFlight || row.a !== inFlight.a));
  if (m && t >= m.a && (manual || (prev === null && t > m.a+.3))) {
    allowed.add(m.a);
    paint(null);
    return;
  }
  const quiet = pref.get("quiet");
  const paused = mpv.getFlag("pause");
  const lead = num("lead",15)*speed;
  if (m && !paused && t >= m.a-.025*speed) {
    // Mark the in-flight seek so a delayed mpv callback cannot skip twice.
    last = inFlight = m;
    undoUntil = now+num("after",30)*1000;
    mpv.command("seek",[String(m.b),"absolute+exact"]);
    stats(m,1);
    paint(!quiet && pref.get("undo") && now < undoUntil ? {mark:m,done:true,fill:1} : null);
  } else if (m && lead && t >= m.a-lead && !quiet && pref.get("notice")) {
    paint({mark:m,done:false,fill:Math.min(1,1-(m.a-t)/lead)});
  } else if (!notice || !notice.done || now >= undoUntil || quiet || !pref.get("undo")) {
    paint(null);
  }
}
function step() {
  if (!file) return;
  tick();
  // A past chapter must not keep a 32 ms timer alive for the rest of the film.
  const near = notice || marks.some(m => m.b > prevTime && !allowed.has(m.a) && m.a-prevTime < 5);
  timer = setTimeout(step, near ? 32 : 250);
}
function reset() {
  generation++;
  if (timer) clearTimeout(timer);
  timer = file = prevTime = last = inFlight = null;
  marks = [];
  allowed.clear();
  seenPrefs = undoUntil = 0;
  seeking = false;
  paint(null);
}
function readFile() {
  reset();
  const current = generation;
  function attempt(n) {
    if (current !== generation) return;
    file = decode(mpv.getNative("metadata"),mpv.getNumber("duration"));
    if (file) step();
    else if (n < 3) timer = setTimeout(() => attempt(n+1), 450);
  }
  attempt(0);
}
function mount() {
  if (mounted) return;
  mounted = true;
  overlay.loadFile("overlay.html");
  // loadFile creates the WebView asynchronously on IINA's main queue.
  setTimeout(() => {
    if (!mounted) return;
    overlay.show();
    overlay.onMessage("ready",() => {
      overlay.show();
      overlay.postMessage("ack", true);
      if (ready) return;
      const pending = notice;
      notice = null;
      ready = true;
      paint(pending);
    });
    overlay.onMessage("action", act);
  }, 60);
}
event.on("iina.window-loaded",mount);
event.on("iina.file-started",reset);
event.on("iina.file-loaded",readFile);
event.on("mpv.end-file",reset);
event.on("mpv.seek",() => { if (file) seeking = true; });
event.on("iina.window-will-close",() => { reset(); mounted = ready = false; });

function refresh() {
  if (!file) { core.osd(tr("Откройте видео с умным пропуском","Open a Smart Skip video")); return; }
  const origin = file;
  const params = "?categories="+encodeURIComponent(JSON.stringify(categories.concat(["poi_highlight"])))+
    "&actionTypes="+encodeURIComponent('["skip","poi"]');
  iina.http.get("https://sponsor.ajay.app/api/skipSegments/"+file.prefix+params,{}).then(response => {
    if (origin !== file) return;
    const video = response.data.find(row => row && row.videoID === file.id);
    if (!video || !Array.isArray(video.segments)) throw Error();
    const rows = [];
    for (const r of video.segments.slice(0,512)) {
      if (!r || !Array.isArray(r.segment) || (r.videoDuration && Math.abs(r.videoDuration-file.duration)>1)) continue;
      const [a,b] = r.segment;
      if (r.actionType === "poi" && r.category === "poi_highlight" && validPoint(a,file.duration)) file.highlight = a;
      if (r.actionType === "skip" && categories.includes(r.category) && validPoint(a,file.duration) &&
          Number.isFinite(b) && b > a && b <= file.duration+.5) rows.push([a,Math.min(b,file.duration),r.category]);
    }
    file.segments = rows.slice(0,128);
    seenPrefs = 0;
    core.osd(tr("Метки обновлены для этого просмотра","Marks updated for this session"));
  }).catch(() => {
    if (origin === file) core.osd(tr("Нет обновлений. Сохранены прежние метки","No update. Kept previous marks"));
  });
}
const hotkey = pref.get("key");
menu.addItem(menu.item(tr("Вернуть фрагмент","Undo skip"),restore,hotkey ? {keyBinding:hotkey} : {}));
menu.addItem(menu.item(tr("Главный момент","Highlight"),() => {
  if (file && validPoint(file.highlight,file.duration)) core.seekTo(file.highlight);
  else core.osd(tr("Момент не отмечен","No highlight"));
}));
menu.addItem(menu.item(tr("Обновить метки SponsorBlock","Refresh SponsorBlock marks"),refresh));
menu.addItem(menu.item(tr("Статистика Flow Skip","Flow Skip stats"),() => {
  const saved = num("saved",1e12);
  core.osd(tr("Пропущено","Skipped")+" · "+num("count",1e9)+" · "+(saved ? seconds(saved) : "0"));
}));
