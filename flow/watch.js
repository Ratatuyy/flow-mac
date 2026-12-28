
const params = new URLSearchParams(location.search);
const token = params.get('token'), share = params.get('share');
let folder = '', playing = '', mediaURL = '', positions = {}, entries = [], playlist = [], loadVersion = 0, playerName = null, saved = 0, positionReady = false, hls = null, browserSession = '', playVersion = 0, hlsScriptPromise = null, serverReadySeconds = 0, loadTimer = null;
let originalPlayback = false, originalStart = 0, originalDuration = 0, originalFetch = null, originalObjectURL = null;
let browserSuspended = false, resumeWhenReady = false;
const $ = id => document.getElementById(id);
function endpoint(path, args = {}) { return path + '?' + new URLSearchParams({...args, token, ...(share ? {share} : {})}); }
function size(n) { for (const u of ['Б','КБ','МБ','ГБ','ТБ']) { if (n < 1000) return n.toFixed(1) + ' ' + u; n /= 1000; } }
function time(n) { return Math.floor(n/60)+':'+String(Math.floor(n%60)).padStart(2,'0'); }
function full(name) { return [folder,name].filter(Boolean).join('/'); }
function render() {
  const term = $('search').value.trim().toLocaleLowerCase('ru');
  const shown = entries.filter(f => f.Name.toLocaleLowerCase('ru').includes(term));
  $('items').replaceChildren();
  for (const f of shown) {
    const b = document.createElement('button'), path = full(f.Path || f.Name);
    b.classList.toggle('active', path === playing);
    b.textContent = (f.IsDir ? '▱  ' : '▷  ') + f.Name;
    const small = document.createElement('small');
    small.textContent = f.IsDir ? 'Папка · открыть' : size(f.Size) + (positions[path] > 5 ? ' · продолжить с ' + time(positions[path]) : ' · смотреть');
    if (f.Unavailable || (!f.IsDir && f.CanDownload === false)) {
      b.disabled = true;
      small.textContent = f.Unavailable || '🔒';
    }
    b.append(small);
    b.onclick = () => f.IsDir ? load(path) : play(path,f.Name);
    $('items').append(b);
  }
  $('message').className = '';
  $('message').textContent = entries.length ? (shown.length ? `Показано ${shown.length} из ${entries.length} · видео открывается кнопкой ▷` : 'Совпадений нет. Измените поиск.') : 'В этой папке пока нет видео или аудио.';
}
async function load(path = '', refresh = false) {
  const current = ++loadVersion;
  $('message').className = ''; $('message').textContent = 'Открываем облачную папку…';
  $('items').replaceChildren(); $('refresh').disabled = true; $('search').disabled = true;
  try {
    const r = await fetch(endpoint('/api/list', {path, refresh:refresh?'1':'0'}));
    const d = await r.json();
    if (current !== loadVersion) return;
    if (!r.ok) throw Error(d.error || 'Нет ответа от облака');
    folder = path; positions = d.positions; playerName = d.player;
    $('open-player').textContent = playerName ? 'Открыть в ' + playerName : 'Открыть в IINA / VLC';
    $('search').value = ''; $('up').disabled = !folder;
    $('crumb').replaceChildren();
    const labels = [d.title || (d.root.split(':').slice(1).join(':') || 'Мой диск'),...(d.breadcrumb || path).split('/').filter(Boolean)];
    labels.forEach((label,i) => { const b = document.createElement('button'); b.textContent = label; b.onclick = () => load(path.split('/').slice(0,i).join('/')); if(i === labels.length-1) b.setAttribute('aria-current','page'); $('crumb').append(b); });
    entries = d.entries.filter(f => f.IsDir || /\.(mp4|mkv|webm|mov|m4v|avi|ts|mpeg|mpg|m4a|mp3|opus|flac|ogg)$/i.test(f.Name)).sort((a,b) => Number(b.IsDir)-Number(a.IsDir) || a.Name.localeCompare(b.Name,'ru',{numeric:true}));
    render();
  } catch (e) {
    if (current !== loadVersion) return;
    $('message').textContent = 'Не удалось открыть папку: ' + e.message + ' Нажмите «Обновить», чтобы повторить.';
    $('message').className = 'error';
  } finally { if (current === loadVersion) { $('refresh').disabled = false; $('search').disabled = false; } }
}
async function playbackError(path, code) {
  let problem;
  try { const r = await fetch(endpoint('/api/media-error', {path})); if (r.ok) problem = (await r.json()).problem; } catch (_) {}
  if (playing !== path) return;
  $('play-status').textContent = '';
  $('codec').textContent = problem ? problem.error : code === 2 ? 'Соединение прервалось. Нажмите «Повторить».' : browserSession ? 'Не удалось получить совместимый фрагмент. Повторите открытие или используйте IINA.' : code === 3 || code === 4 ? 'Браузер не смог воспроизвести этот формат. Откройте видео в IINA / VLC или повторите попытку.' : 'Не удалось открыть видео. Проверьте соединение и повторите.';
  $('codec').hidden = false; $('retry-play').hidden = false;
}
function savePosition() {
  if (!positionReady || !playing || $('video').seeking || !Number.isFinite($('video').currentTime)) return;
  const position = $('video').currentTime + (originalPlayback ? originalStart : 0);
  positions[playing] = position;
  return fetch(endpoint('/api/position'), {method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:JSON.stringify({path:playing,position})}).catch(() => {});
}
function releaseBrowser() {
  if(originalFetch) {originalFetch.abort();originalFetch=null;}
  if(originalObjectURL) {URL.revokeObjectURL(originalObjectURL);originalObjectURL=null;}
  if(loadTimer) {clearInterval(loadTimer);loadTimer=null;}
  serverReadySeconds = 0;
  if (hls) { hls.destroy(); hls = null; }
  if (browserSession) {
    const session = browserSession; browserSession = '';
    return fetch(endpoint('/api/browser-stop'),{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:JSON.stringify({session})}).catch(()=>{});
  }
}
function ensureHls() {
  if (!hlsScriptPromise) hlsScriptPromise = new Promise((resolve,reject) => {
    const script = document.createElement('script'); script.src = endpoint('/hls.min.js');
    script.onload = resolve; script.onerror = () => reject(Error('Не удалось загрузить плеер. Обновите страницу.'));
    document.head.append(script);
  });
  return hlsScriptPromise;
}
function bufferedSeconds() {
  const video = $('video');
  for (let i=0;i<video.buffered.length;i++) if(video.buffered.start(i)<=video.currentTime+.2 && video.buffered.end(i)>video.currentTime) return browserSession ? Math.min(serverReadySeconds,video.buffered.end(i)-video.currentTime) : video.buffered.end(i)-video.currentTime;
  return 0;
}
function showBuffer() {
  const video = $('video'), seconds = bufferedSeconds();
  if (browserSuspended || !positionReady || video.hidden || !playing) return;
  // Native playback manages its own buffering; WebKit may expose no buffered
  // ranges even when it reports HAVE_ENOUGH_DATA. Do not block its play button.
  if (!originalPlayback && !browserSession) {
    const ready=video.readyState>=3;
    $('play-browser').disabled=!ready;
    $('play-browser').textContent=ready?'Смотреть в браузере':'Подготовка…';
    if(ready) video.controls=true;
    $('play-status').textContent=ready ? (video.paused?'Готово · ':'')+'Исходное качество'+(video.videoWidth?' · '+video.videoWidth+'×'+video.videoHeight:'') : 'Браузер подготавливает видео…';
    if(ready) resumeIfReady();
    return;
  }
  // Original mode has a bounded server-side reserve plus a MediaSource buffer.
  const target = Math.max(.1, Math.min(originalPlayback?12:browserSession?30:3, (originalPlayback?originalDuration-originalStart:video.duration)-video.currentTime-.1));
  $('play-browser').disabled = seconds < target;
  $('play-browser').textContent = seconds < target ? 'Готовим запас…' : 'Смотреть в браузере';
  if (video.paused) $('play-status').textContent = seconds < target ? 'Готовим запас перед просмотром: '+Math.floor(seconds)+' из '+Math.ceil(target)+' с…' : 'Готово · подготовлено вперёд: '+Math.floor(seconds)+' с';
  else $('play-status').textContent = 'Подготовлено вперёд: '+Math.floor(seconds)+' с'+(browserSession?' · совместимый режим, до 1080p':originalPlayback?' · оригинальная видеодорожка, без потери качества':'');
  if (!$('play-browser').disabled) video.controls = true;
  if (!$('play-browser').disabled) resumeIfReady();
}
function resumeIfReady() {
  if (!resumeWhenReady) return;
  resumeWhenReady=false;
  $('video').play().catch(()=>{ $('play-browser').hidden=false; $('play-status').textContent='Видео готово. Нажмите «Смотреть в браузере».'; });
}
async function originalSource(video,path,data,current) {
  const MS=window.MediaSource||window.ManagedMediaSource;
  const codec=data.codec==='hevc'?'hvc1.2.4.L153.B0':'avc1.640028';
  const mime='video/mp4; codecs="'+codec+',mp4a.40.2"';
  if(!MS || !MS.isTypeSupported(mime)) throw Error('Браузер не поддерживает оригинальный кодек. Откройте IINA или выберите совместимый режим.');
  const controller=new AbortController(); originalFetch=controller;
  const signal=controller.signal, ms=new MS();
  video.disableRemotePlayback=true;
  originalObjectURL=URL.createObjectURL(ms); video.src=originalObjectURL;
  const waitEvent=(target,name)=>new Promise((resolve,reject)=>{
    const clean=()=>{target.removeEventListener(name,ok);target.removeEventListener('error',bad);signal.removeEventListener('abort',bad);};
    const ok=()=>{clean();resolve();};
    const bad=()=>{clean();reject(Error(signal.aborted?'Просмотр закрыт':'Ошибка потока оригинала'));};
    target.addEventListener(name,ok,{once:true});target.addEventListener('error',bad,{once:true});signal.addEventListener('abort',bad,{once:true});
  });
  await waitEvent(ms,'sourceopen');
  if(current!==playVersion||signal.aborted) return;
  const sb=ms.addSourceBuffer(mime); ms.duration=data.duration-originalStart;
  const response=await fetch(endpoint('/browser-original',{path,start:originalStart}),{signal});
  if(!response.ok) throw Error('Не удалось получить оригинальный поток. Повторите или откройте IINA.');
  const reader=response.body.getReader();
  try {
    while(current===playVersion&&!signal.aborted) {
      while(bufferedSeconds()>60&&!signal.aborted) await new Promise(r=>setTimeout(r,200));
      if(signal.aborted) break;
      if(video.currentTime>45 && sb.buffered.length && sb.buffered.start(0)<video.currentTime-35) {
        const done=waitEvent(sb,'updateend');sb.remove(0,video.currentTime-30);await done;
      }
      const next=await reader.read();
      if(next.done) {if(ms.readyState==='open') ms.endOfStream();break;}
      const done=waitEvent(sb,'updateend');sb.appendBuffer(next.value);await done;
    }
  } finally {await reader.cancel().catch(()=>{});}
}
async function play(path, name, requestedPosition = null, autoplay = false) {
  savePosition(); const stopping=releaseBrowser();
  browserSuspended=false; resumeWhenReady=autoplay;
  originalPlayback=false; originalStart=0; $('original-seek').hidden=true;
  const current = ++playVersion;
  positionReady = false;
  const video = $('video'); video.pause(); video.hidden = true;
  video.removeAttribute('src'); video.load();
  if (!playlist.some(f => f.path === path)) playlist = entries.filter(f => !f.IsDir && !f.Unavailable && f.CanDownload !== false).map(f => ({path:full(f.Path || f.Name),name:f.Name}));
  playing = path; saved = 0; mediaURL = location.origin + endpoint('/media', {path});
  $('player').hidden = false; $('play-browser').hidden=false; $('play-browser').disabled=true; $('play-browser').textContent='Подготовка…'; video.controls=false; $('title').textContent = name; $('codec').hidden = true; $('retry-play').hidden = true;
  $('play-status').textContent = 'Подготавливаем видео и запас для просмотра…';
  const started = Date.now();
  const timer = setInterval(()=>{if(current===playVersion && !positionReady) $('play-status').textContent='Подготавливаем видео для браузера… '+Math.floor((Date.now()-started)/1000)+' с. Оригинал также можно открыть в IINA.';},1000);
  loadTimer=timer;
  video.onloadedmetadata = () => {
    if(current!==playVersion) return;
    clearInterval(timer);
    const position = requestedPosition ?? positions[path] ?? 0;
    if (!hls && !originalPlayback && position > 0 && position < video.duration-(requestedPosition===null?5:0)) video.currentTime = position;
    video.removeAttribute('poster'); video.style.aspectRatio='';
    video.hidden = false; $('codec').hidden = true; $('retry-play').hidden = true; positionReady = true; showBuffer();
  };
  video.onprogress = showBuffer;
  video.oncanplay = showBuffer;
  video.onplay = () => { $('play-browser').hidden=true; showBuffer(); };
  video.onseeking = () => { serverReadySeconds=0; $('play-status').textContent='Подготавливаем выбранное место…'; };
  video.onwaiting = () => { $('play-status').textContent='Подгружаем следующие фрагменты из облака…'; };
  video.onplaying = () => {showBuffer(); reportPlayback();};
  video.onerror = () => {if(current===playVersion && video.getAttribute('src')) playbackError(path,video.error?.code);};
  const index = playlist.findIndex(f => f.path === playing);
  $('previous').disabled = index <= 0; $('next').disabled = index < 0 || index >= playlist.length-1;
  render(); $('player').scrollIntoView({behavior:'smooth'});
  try {
    await stopping;
    if(current!==playVersion) return;
    const response = await fetch(endpoint('/api/browser-start'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path,quality:$('quality').value})});
    const data = await response.json();
    if(current!==playVersion) {
      if(data.session) fetch(endpoint('/api/browser-stop'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({session:data.session})}).catch(()=>{});
      return;
    }
    if(!response.ok) throw Error(data.error || 'Не удалось подготовить видео');
    if(data.mode==='original') {
      video.preload='auto';
      $('play-status').textContent='Готовим запас оригинала · '+data.width+'×'+data.height+' · '+data.codec.toUpperCase()+' · без перекодирования видео…';
      originalPlayback=true; originalDuration=data.duration;
      const requested=requestedPosition===null?(positions[path]||0):requestedPosition;
      originalStart=Math.max(0,Math.min(requested,data.duration-(requestedPosition===null?5:0.1)));
      $('seek').max=Math.floor(data.duration); $('seek').value=originalStart;
      $('seek-time').textContent=time(originalStart)+' / '+time(data.duration);
      $('original-seek').hidden=false;
      originalSource(video,path,data,current).catch(error=>{if(current===playVersion&&(!originalFetch||!originalFetch.signal.aborted)){clearInterval(timer);$('codec').textContent=error.message;$('codec').hidden=false;$('retry-play').hidden=false;}});
      return;
    }
    if(data.mode==='direct') {video.preload='auto';video.controls=true;video.src=mediaURL;return;}
    browserSession=data.session;
    const position=requestedPosition ?? ((positions[path]||0)<data.duration-5?(positions[path]||0):0);
    const source=endpoint('/browser-playlist',{session:browserSession,start:position});
    await ensureHls();
    if(current!==playVersion) return;
    if(Hls.isSupported()) {
      hls=new Hls({startPosition:position,maxBufferLength:45,maxMaxBufferLength:60,maxBufferSize:48*1024*1024,backBufferLength:18,fragLoadingTimeOut:110000,manifestLoadingTimeOut:45000});
      hls.on(Hls.Events.ERROR,(_event,detail)=>{
        if(detail.fatal && current===playVersion) {
          clearInterval(timer);
          $('codec').textContent='Не удалось получить следующий фрагмент. Повторите открытие или используйте IINA.';
          $('codec').hidden=false; $('retry-play').hidden=false;
        }
      });
      hls.loadSource(source); hls.attachMedia(video);
    } else if(video.canPlayType('application/vnd.apple.mpegurl')) video.src=source;
    else throw Error('Этот браузер не поддерживает потоковый плеер. Откройте видео в IINA.');
  } catch(error) {
    clearInterval(timer);
    if(current!==playVersion) return;
    $('codec').textContent=error.message; $('codec').hidden=false; $('retry-play').hidden=false;
    $('play-status').textContent='';
  } finally { if(positionReady || current!==playVersion) clearInterval(timer); }
}
function adjacent(offset) { const i = playlist.findIndex(f => f.path === playing), next = playlist[i+offset]; if(next) play(next.path,next.name); }
$('previous').onclick = () => adjacent(-1); $('next').onclick = () => adjacent(1);
async function continueInBrowser() {
  if (!browserSuspended) return $('video').play().catch(()=>{ $('play-status').textContent='Нажмите ▶ в самом видео для начала просмотра.'; $('video').controls=true; });
  const path=playing, version=playVersion;
  $('play-browser').disabled=true;
  try {
    const r=await fetch(endpoint('/api/browser-resume'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path})}), data=await r.json();
    if(version!==playVersion) return;
    if(!r.ok) throw Error(data.error || 'Не удалось получить позицию просмотра');
    positions=data.positions;
    await play(path,$('title').textContent,null,true);
  } catch(error) {
    if(version===playVersion) { $('play-status').textContent=error.message; $('play-browser').disabled=false; }
  }
}
$('play-browser').onclick = continueInBrowser;
$('quality').onchange=()=>{if(playing) play(playing,$('title').textContent);};
$('seek').oninput=()=>{$('seek-time').textContent=time(Number($('seek').value))+' / '+time(originalDuration);};
$('seek').onchange=()=>play(playing,$('title').textContent,Number($('seek').value));
$('video').ontimeupdate = () => {
  if(originalPlayback) {const at=originalStart+$('video').currentTime; $('seek').value=at; $('seek-time').textContent=time(at)+' / '+time(originalDuration);}
 if (Date.now()-saved >= 10000) { saved = Date.now(); savePosition(); } };
$('video').onpause = () => { savePosition(); showBuffer(); reportPlayback(); };
// Only a player opened by the menu sends this small, local observation.
// Never seek, probe a file or wait for the menu in the playback path.
let reporting = false;
const monitor = new URLSearchParams(location.search).get('monitor') === '1';
function reportPlayback() {
  const video = $('video');
  if (!monitor || reporting || !positionReady || !playing || video.hidden || browserSuspended || video.seeking || video.error) return;
  const sample = {
    path: playing, position: video.currentTime + (originalPlayback ? originalStart : 0),
    duration: originalPlayback ? originalDuration : video.duration, width: video.videoWidth, height: video.videoHeight,
    reserve: video.buffered.length ? bufferedSeconds() : null, paused: video.paused,
    buffering: !video.paused && video.readyState < 3, ended: video.ended
  };
  reporting = true;
  fetch(endpoint('/api/browser-sample'), {method:'POST', signal:AbortSignal.timeout?.(4000), headers:{'Content-Type':'application/json'},
    body:JSON.stringify(sample)}).catch(()=>{}).finally(()=>{reporting=false;});
}
setInterval(async()=>{
  reportPlayback();
  const session=browserSession; if(!session || !playing) return;
  try { const response=await fetch(endpoint('/api/browser-status',{session,position:$('video').currentTime}));
    if(response.ok && session===browserSession) {serverReadySeconds=(await response.json()).ready_seconds;showBuffer();}
  } catch(_) {}
},2500); window.addEventListener('pagehide',()=>{savePosition();releaseBrowser();});
$('video').onended = () => { savePosition(); $('play-status').textContent = 'Видео закончилось. Следующее можно открыть кнопкой ниже.'; };
$('close-player').onclick = () => { savePosition(); ++playVersion; releaseBrowser(); positionReady = false; playing = ''; $('video').pause(); $('video').removeAttribute('src'); $('video').load(); $('player').hidden = true; render(); };
$('retry-play').onclick = () => play(playing,$('title').textContent);
$('copy').onclick = async () => { try { await navigator.clipboard.writeText(mediaURL); $('play-status').textContent = 'Адрес скопирован. Вставьте его в сетевой поток плеера.'; } catch (_) { $('play-status').textContent = 'Браузер запретил копирование. Разрешите доступ к буферу обмена.'; } };
function suspendBrowser(poster) {
  const video=$('video');
  ++playVersion; positionReady=false; browserSuspended=true; resumeWhenReady=false;
  video.pause(); releaseBrowser();
  for(const name of ['onloadedmetadata','onprogress','oncanplay','onplay','onseeking','onwaiting','onplaying','onerror']) video[name]=null;
  video.style.aspectRatio=video.videoWidth && video.videoHeight ? video.videoWidth+'/'+video.videoHeight : '16/9';
  if(poster) video.poster=poster;
  video.removeAttribute('src'); video.preload='none'; video.controls=false; video.load(); video.hidden=false;
  $('original-seek').hidden=true; $('retry-play').hidden=true; $('codec').hidden=true;
  $('play-browser').hidden=false; $('play-browser').disabled=false; $('play-browser').textContent='Продолжить в браузере';
}
function pausedFrame() {
  const video=$('video');
  if(video.readyState<2 || !video.videoWidth) return video.poster;
  try {
    const canvas=document.createElement('canvas');
    canvas.width=Math.min(video.videoWidth,1280); canvas.height=Math.round(canvas.width*video.videoHeight/video.videoWidth);
    canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
    return canvas.toDataURL('image/jpeg',.85);
  } catch(_) { return video.poster; }
}
$('open-player').onclick = async () => {
  const path=playing, version=playVersion, poster=pausedFrame();
  $('open-player').disabled=true;
  try {
    $('video').pause();
    await savePosition();
    const r = await fetch(endpoint('/api/open-player'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path})});
    const d = await r.json(); if(!r.ok) throw Error(d.error);
    if(version!==playVersion) return;
    suspendBrowser(poster);
    $('play-status').textContent = 'Открыто в ' + d.opened + '. Поток браузера остановлен. Вернуться можно с последнего сохранённого места.';
  } catch(e) { if(version===playVersion) $('play-status').textContent = e.message; }
  finally { $('open-player').disabled=false; }
};
$('search').oninput = render; $('up').onclick = () => load(folder.split('/').slice(0,-1).join('/')); $('refresh').onclick = () => load(folder,true);
async function initialize() {
  const query=new URLSearchParams(location.search), path=query.get('path');
  if(location.pathname==='/player' && path) {
    try {
      const response=await fetch(endpoint('/api/positions', {path}));
      const data=await response.json();
      if(!response.ok) throw Error(data.error || 'Не удалось получить позицию');
      positions=data.positions;
      if(query.get('from_start')==='1') positions[path]=0;
      const name=data.name || path.split('/').pop();
      document.title=name+' · Flow';
      const start=query.has('start') ? Number(query.get('start')) : null;
      const seek=Number.isFinite(start) && start>=0 && start<=7*86400;
      await play(path,name,seek?start:null,seek);
    } catch(error) { $('player').hidden=false; $('codec').hidden=false; $('codec').textContent=error.message; }
  } else load();
}
initialize();
