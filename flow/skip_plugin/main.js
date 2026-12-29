"use strict";
// Opt in via a versioned comment or session-scoped IPC. Never open URLs from tags.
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
const warningSeconds = () => Math.max(3,Math.min(7,Math.round(Number(pref.get("lead")) || 5)));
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

// Flow's YouTube relay gets one random path per track. mpv user-data can
// survive a file change, so never use it for a different path or audio track.
function relayPrefix() {
  const path = mpv.getString("path");
  const match = /^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})(\/[A-Za-z0-9_-]{8})[A-Za-z0-9_-]{24}\/video\.(?:mp4|webm)$/.exec(path);
  return match && Number(match[1]) <= 65535 ? match[2] : null;
}
function relayMarks(prefix) {
  // Flow opens paused, attaches tracks and sets markers, then seeks to the
  // chosen start. Don't mistake that setup seek for a manual replay of an ad.
  if (mpv.getFlag("pause") || relayPrefix() !== prefix) return null;
  try {
    const raw = mpv.getNative("user-data/flow-skip");
    if (typeof raw !== "string" || raw.length > 200100) return null;
    const pair = JSON.parse(raw);
    if (!Array.isArray(pair) || pair.length !== 2 || pair[0] !== prefix) return null;
    return decode({comment:pair[1]}, mpv.getNumber("duration"));
  } catch (_) { return null; }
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

// Only read the layout numbers from our plugin's private data directory.
// No general file access, shell commands, or paths supplied by video metadata.
let layout = {mode:0,x:.5,y:.025,delay:2.5}, layoutAt = 0;
function readLayout(now) {
  if (now < layoutAt || !iina.file) return;
  layoutAt = now + 350;
  try {
    const path = "@data/layout.json";
    if (!iina.file.exists(path)) return;
    const {mode,x,y,delay} = JSON.parse(iina.file.read(path,{}));
    if ([0,1,2].includes(mode) && [x,y].every(n => Number.isFinite(n) && n>=0 && n<=1))
      layout = {mode,x,y,delay:Number.isFinite(delay) && delay>=0 && delay<=600 ? delay : 2.5};
  } catch (_) { /* Standalone playback retains the last valid position. */ }
}

// Keep the idle banner inside the picture when fullscreen has black bars.
let viewport = {}, viewportAt = 0;
function picture(now) {
  if (now < viewportAt) return viewport;
  viewportAt = now + 400;
  const full = !!core.window?.fullscreen;
  const osd = mpv.getNative("osd-dimensions");
  const inset = osd && osd.h>0 ? osd.mb/osd.h : null;
  const aspect = mpv.getNumber("video-params/aspect");
  viewport = {full, aspect:Number.isFinite(aspect) && aspect>0 ? aspect : 0, inset:Number.isFinite(inset)?Math.max(0,Math.min(.48,inset)):null};
  return viewport;
}

let file, marks = [], allowed = null, ready = false, mounted = false;
let opening = null, override = null, returning = null, prevAt = 0, frameTime = 1/24;
let notice = null, last = null, undoUntil = 0, prevTime = null, seeking = false;
let timer, metadataProbe = null, generation = 0, seenPrefs = 0, inFlight = null;
let dismissed = null, token = 0, rendered = "";
let tracking = false, canObserve = false;
function paint(value, anticipate = false) {
  // For automatic placement only, pick up pointer activity just before the
  // warning too. The WebView declines every click until it has a real button.
  const listen = ready && (!!value || (canObserve && anticipate));
  if (listen !== tracking) {
    overlay.setClickable(listen);
    tracking = listen;
  }
  if (!notice && !value) return;
  if (value && (!notice || notice.mark.a !== value.mark.a ||
      !!notice.manual !== !!value.manual || !!notice.done !== !!value.done)) token++;
  notice = value;
  if (!ready) return;
  if (!value) { rendered = ""; overlay.postMessage("paint", {hide:true}); return; }
  const m = value.mark;
  const done = value.done;
  const duration = seconds(m.b-(m.from ?? m.a));
  const warning = m.c === "sponsor" && !lang() ? duration+" рекламы" : names[m.c][lang()]+" "+duration;
  const fillStyle = pref.get("fillStyle"),assembly = pref.get("assembly");
  const motion = pref.get("motion");
  const payload = {
    name: names[m.c][lang()], duration, paused: !!value.paused,
    lead: value.lead ?? warningSeconds(), assembly: ["all","wave","stream"].includes(assembly) ? assembly : "blend",
    motion: ["classic","inertia","balanced","soft"].includes(motion) ? motion : "glide",
    matchExit: !!pref.get("matchExit"),
    classic: fillStyle==="bar", dissolve: ["grains","sweep","air","erosion","wash"].includes(fillStyle),
    ...picture(Date.now()), fillStyle, after: num("after",30),
    undoLabel: m.c === "sponsor" ? tr("Вернуться к рекламе","Replay ad") : tr("Вернуть фрагмент","Replay"),
    result: m.c === "sponsor" ? tr("Реклама пропущена","Ad skipped") : tr("Пропущено ","Skipped ")+duration,
    title: done ? tr("Пропущено ","Skipped ")+duration : warning,
    // A mm:ss duration fits the regular pill. Expanding it for every
    // minute-long ad used to stretch the same stream across an empty gap.
    wide: warning.length > 14,
    action: done ? tr("Отменить","Undo") : tr("Смотреть","Watch"),
    manual: !!value.manual, skip: tr("Пропустить","Skip"), close: tr("Закрыть","Dismiss"),
    material: pref.get("material"), layout, token,
    done, fill:value.fill, size:pref.get("size"), position:pref.get("position"),
    opacity:num("opacity",95), accent:pref.get("accent"), id:generation+":"+m.a
  };
  // A paused video or a long manual segment needs no repeated DOM writes.
  const key = JSON.stringify(payload);
  if (key !== rendered) {
    rendered = key;
    overlay.postMessage("paint",payload);
  }
}
function stats(m, sign) {
  pref.set("saved", Math.max(0, num("saved",1e12)+sign*(m.b-(m.from ?? m.a))));
  pref.set("count", Math.max(0, num("count",1e9)+sign));
  pref.sync();
}
// mpv reads start after on_preloaded and before it decodes the first frame.
// Change only an unset/zero start, never an explicit resume or other seek.
// Restore our own setting as soon as playback starts, also on failed loads.
function releaseStart() {
  const saved = override;
  override = null;
  if (saved && mpv.getString("start") === saved.value) mpv.set("start",saved.original);
}
function preload() {
  releaseStart();
  opening = null;
  if (!pref.get("enabled") || relayPrefix()) return;
  const original = mpv.getString("start");
  if (original !== "none" && original !== "0") return;
  const meta = decode(mpv.getNative("metadata"),mpv.getNumber("duration"));
  const mark = meta && spans(meta)[0];
  if (!mark || mark.a !== 0 || mark.b >= meta.duration) return;
  mpv.set("start",String(mark.b));
  const value = mpv.getString("start");
  if (value === original) return;
  override = {original,value};
  opening = {meta,mark};
}
function restore() {
  if (!last || inFlight || returning) return;
  const m = last;
  returning = {mark:m, at:Date.now()};
  dismissed = null;
  paint(null);
  mpv.command("seek",[String(m.from ?? m.a),"absolute+exact"]);
}
function skip(m, now, from=m.a) {
  allowed = dismissed = null;
  inFlight = {mark:{...m,from}, at:now, retries:1};
  mpv.command("seek",[String(m.b),"absolute+exact"]);
}
function confirm(m, now) {
  last = m;
  undoUntil = now+num("after",30)*1000;
  stats(m,1);
  readLayout(now);
  paint(!pref.get("quiet") && pref.get("undo") && now<undoUntil ? {mark:last,done:true,fill:1} : null);
}
function act(input) {
  if (inFlight || !notice || !input || input.token !== token ||
      input.id !== generation+":"+notice.mark.a || !pref.get("enabled") || pref.get("quiet")) return;
  const m = notice.mark;
  if (notice.done && input.op === "close") { paint(null); return; }
  if (notice.manual) {
    const t = mpv.getNumber("time-pos");
    if (!Number.isFinite(t) || t < m.a || t >= m.b) return;
    if (input.op === "skip") skip(m,Date.now(),t);
    if (input.op === "close") { dismissed = m; paint(null); }
  } else if (input.op === "primary") {
    if (notice.done) restore();
    else { allowed = m; paint(null); }
  }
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
  // time-pos can already be the requested target while mpv is still seeking.
  // Wait for a settled position before recording a skip or a manual choice.
  if (mpv.getFlag("seeking")) return 32;
  const prev = prevTime;
  const elapsed = prev === null ? 0 : Math.max(0,(now-prevAt)/1000);
  prevTime = t;
  prevAt = now;
  const moved = prev !== null && (t < prev-.12 ||
    t-prev > Math.max(1.5,speed,elapsed*speed+.5));
  const manual = seeking || moved;
  seeking = false;
  if (!pref.get("enabled")) { inFlight = returning = allowed = null; paint(null); return; }
  const undoing = !!returning;
  if (returning) {
    const m = returning.mark;
    if (t >= m.a-frameTime && t < m.b) {
      allowed = m;
      last = null;
      stats(m,-1);
    } else if (now-returning.at < 750) return 32;
    returning = null;
  }
  if (inFlight) {
    const {mark,at} = inFlight;
    if (t >= mark.b-frameTime/2 && t <= mark.b+Math.max(.45,elapsed*speed+.1)) {
      inFlight = null;
      confirm(mark,now);
      return 32;
    }
    if (t >= mark.a-.2 && t < mark.b && !moved) {
      if (now-at < 300) return 32;
      if (inFlight.retries > 0) {
        inFlight.retries--;
        inFlight.at = now;
        mpv.command("seek",[String(mark.b),"absolute+exact"]);
        return 32;
      }
      // Failed seek. Keep a manual skip available without retrying in a loop.
      allowed = mark;
    }
    inFlight = null;
    paint(null);
  }
  // Seeking away dismisses the previous confirmation, not its menu hotkey.
  if (notice?.done && (moved || t < notice.mark.b-frameTime)) paint(null);
  // Watch/Undo belongs to a single traversal, including a deliberate seek
  // into the segment. Crossing its end or rewinding before it arms it again.
  const replay = prev !== null && t <= .08 && prev > t+.12;
  if (allowed && !undoing && (t >= allowed.b || (t < allowed.a && (manual || prev >= allowed.a)) ||
      (replay && allowed.a === 0))) allowed = null;
  if (dismissed && (!allowed || t < dismissed.a || t >= dismissed.b)) dismissed = null;
  // A paused exact seek may land on the closest frame just before the end.
  const m = marks.find(row => row.b > t && !(last?.a === row.a && t >= row.b-frameTime/2));
  const quiet = pref.get("quiet");
  const explicit = prev === null && mpv.getString && Number(mpv.getString("start")) > 0;
  const fromStart = m && m.a === 0 && ((!explicit && prev === null) || replay || t <= .08);
  if (m && t >= m.a && !fromStart && (manual || (prev === null && t > m.a+.3))) allowed = m;
  if (m && allowed?.a === m.a && t >= m.a) {
    if (!quiet && dismissed?.a !== m.a) {
      readLayout(now);
      paint({mark:m,manual:true,fill:0});
    } else paint(null);
    return;
  }
  const paused = mpv.getFlag("pause");
  const secondsBefore = !quiet && pref.get("notice") ? warningSeconds() : 0;
  const lead = secondsBefore*speed;
  if (notice?.done) readLayout(now);
  const upcoming = m && allowed?.a !== m.a;
  // Budget one display refresh for the hand-off to the overlay. Keep the
  // countdown tied to media time, including speed changes and pauses.
  const presentation = paused ? 0 : Math.min(.06,frameTime/2 + speed/60);
  // mpv's reported time can be a frame behind the surface. Allow for a
  // timer tick and the queued frames IINA can display while seeking. Keep
  // the target exact and do not anticipate other types of chapter cuts.
  const advance = Math.min(.2,frameTime + (m?.c==="sponsor" ? .075 : .018)*speed);
  if (upcoming && !paused && t >= m.a-advance) {
    readLayout(now);
    skip(m,now);
  } else if (upcoming && lead && t >= m.a-lead-presentation) {
    readLayout(now);
    paint({mark:m,done:false,paused,lead:secondsBefore,fill:Math.max(0,Math.min(1,1-(m.a-t)/lead))});
  } else if (notice?.done && now < undoUntil && !quiet && pref.get("undo")) {
    paint(notice);
  } else {
    const until = m ? (m.a-t)/speed - (upcoming ? secondsBefore : 0) : Infinity;
    const anticipate = !quiet && !paused && (!upcoming || secondsBefore>0) &&
      until>=0 && until<Math.min(layout.delay,5)+.25 && pref.get("position")==="auto";
    paint(null,anticipate && layout.delay>0);
  }
  // Poll more closely at the boundary even when notices are disabled.
  if (upcoming && !paused && (m.a-t < .2*speed ||
      (lead && m.a-t > lead && m.a-t < lead+.12*speed))) return 12;
  if (upcoming && m.a-t < lead+.3*speed) return 32;
}
function step() {
  if (!file) return;
  const wait = tick();
  timer = setTimeout(step, wait || (notice?.manual ? 120 : notice ? 32 : 250));
}
function reset() {
  generation++;
  if (timer) clearTimeout(timer);
  timer = metadataProbe = file = prevTime = last = inFlight = null;
  marks = [];
  dismissed = null;
  allowed = returning = null;
  viewportAt = seenPrefs = undoUntil = 0;
  seeking = false;
  paint(null);
}
function readFile() {
  reset();
  const current = generation;
  const relay = relayPrefix();
  const prepared = relay ? null : opening;
  opening = null;
  const fps = mpv.getNumber("container-fps");
  frameTime = Number.isFinite(fps) && fps >= 10 ? 1/fps : 1/24;
  let probes = 0;
  function attempt() {
    if (current !== generation || file) return;
    if (timer) clearTimeout(timer);
    file = relay ? relayMarks(relay) : prepared?.meta || decode(mpv.getNative("metadata"),mpv.getNumber("duration"));
    if (file) {
      metadataProbe = null;
      // If mpv ignored start, seek as soon as its actual position settles.
      if (prepared) inFlight = {mark:prepared.mark,at:0,retries:1};
      readLayout(Date.now());
      step();
    } else {
      // Audio hookup may take longer than the bounded metadata retry window.
      // Unpause and playback-restart wake the relay immediately, even then.
      if (relay || probes >= 8) metadataProbe = attempt;
      if (probes < 8) timer = setTimeout(attempt, probes++ < 3 ? 60 : 400);
    }
  }
  attempt();
}
function mount() {
  if (mounted) return;
  mounted = true;
  overlay.loadFile("overlay.html");
  // loadFile creates the WebView asynchronously on IINA's main queue.
  setTimeout(() => {
    if (!mounted) return;
    overlay.show();
    overlay.onMessage("ready",capabilities => {
      canObserve = capabilities?.pointer === true;
      overlay.show();
      readLayout(Date.now());
      overlay.postMessage("ack", layout.delay);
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
// Synchronous IINA hooks are continued by the host after the callback.
if (mpv.addHook && mpv.getString && mpv.set) {
  mpv.addHook("on_preloaded",50,preload);
  mpv.addHook("on_unload",50,() => { releaseStart(); opening = null; });
}
function wake() {
  if (!file) {
    if (metadataProbe && relayPrefix()) metadataProbe();
    return;
  }
  if (timer) clearTimeout(timer);
  step();
}
event.on("mpv.playback-restart",() => { releaseStart(); wake(); });
event.on("mpv.metadata.changed",() => metadataProbe?.());
event.on("mpv.pause.changed",wake);
event.on("mpv.speed.changed",wake);
event.on("mpv.end-file",() => { releaseStart(); opening = null; reset(); });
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
