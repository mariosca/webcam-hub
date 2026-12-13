// Webcam Hub - griglia di telecamere per iPhone.
// Legge l'elenco delle telecamere da go2rtc e mostra ogni flusso in un riquadro.
// Convenzione: "nome" = qualita' leggera per la griglia, "nome_hd" = piena qualita' per l'ingrandimento.
// Le telecamere a batteria (nomi che iniziano con "Eufy_" o "Blink_") nella griglia mostrano l'ultima foto:
// la diretta parte solo quando le tocchi, per non consumare la batteria.

const grid = document.getElementById('grid');
const message = document.getElementById('message');
const zoom = document.getElementById('zoom');
const zoomVideo = document.getElementById('zoom-video');
const players = new Map();      // nome -> { close() }
let streamNames = [];
let zoomPlayer = null;
let zoomSrc = null;

// ---------- Riproduzione ----------

// WebRTC: ritardo minimo. Safari su iPhone lo supporta.
async function playWebRTC(video, src) {
  const pc = new RTCPeerConnection({ iceServers: [] });
  pc.addTransceiver('video', { direction: 'recvonly' });
  pc.addTransceiver('audio', { direction: 'recvonly' });
  pc.ontrack = (e) => {
    if (!video.srcObject) video.srcObject = new MediaStream();
    video.srcObject.addTrack(e.track);
  };
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  await waitIceGathering(pc, 1500);
  const res = await fetch('api/webrtc?src=' + encodeURIComponent(src), {
    method: 'POST',
    headers: { 'Content-Type': 'application/sdp' },
    body: pc.localDescription.sdp,
  });
  if (!res.ok) { pc.close(); throw new Error('webrtc ' + res.status); }
  await pc.setRemoteDescription({ type: 'answer', sdp: await res.text() });
  return { close: () => { pc.close(); video.srcObject = null; }, pc };
}

function waitIceGathering(pc, ms) {
  if (pc.iceGatheringState === 'complete') return Promise.resolve();
  return new Promise((resolve) => {
    const t = setTimeout(resolve, ms);
    pc.addEventListener('icegatheringstatechange', () => {
      if (pc.iceGatheringState === 'complete') { clearTimeout(t); resolve(); }
    });
  });
}

// HLS: riserva, Safari lo riproduce da solo. Piu' ritardo ma molto robusto.
function playHLS(video, src) {
  video.srcObject = null;
  video.src = 'api/stream.m3u8?src=' + encodeURIComponent(src);
  return { close: () => { video.removeAttribute('src'); video.load(); } };
}

// Prova WebRTC; se entro 10 secondi non arriva immagine passa a HLS.
async function play(video, src, onState) {
  onState('loading');
  let player = null;
  try {
    player = await playWebRTC(video, src);
    const ok = await waitFrames(video, 10000);
    if (ok) { onState('live'); return player; }
    player.close();
  } catch (e) {
    if (player) player.close();
  }
  player = playHLS(video, src);
  const ok = await waitFrames(video, 15000);
  onState(ok ? 'live' : 'error');
  return player;
}

function waitFrames(video, ms) {
  return new Promise((resolve) => {
    const done = (v) => { clearTimeout(t); video.removeEventListener('playing', onPlay); resolve(v); };
    const onPlay = () => done(true);
    const t = setTimeout(() => done(video.readyState >= 2), ms);
    video.addEventListener('playing', onPlay);
    video.play().catch(() => {});
  });
}

// ---------- Griglia ----------

function label(name) { return name.replace(/^(Eufy|Blink|Netatmo|Tapo|Canary)_/, '').replace(/_/g, ' '); }

// ---------- Luoghi ----------
// Ogni telecamera va nel luogo che contiene una delle sue parole chiave (nome senza maiuscole).
const LUOGHI = [
  ['Cerbara', ['cerbara', 'soffitto', 'campo', 'giardino', 'tapo', 'canary']],
  ['Città di Castello', null],          // null = tutte quelle non assegnate altrove
  ['Perugia', ['bartolo']],
  ['Ponte Felcino', ['montescosso']],
];
function luogo(name) {
  if (name === 'Prova') return LUOGHI.length;   // la prova va in fondo, in "Altre"
  const n = name.toLowerCase();
  const i = LUOGHI.findIndex(([, parole]) => parole && parole.some((w) => n.includes(w)));
  return i < 0 ? LUOGHI.findIndex(([, parole]) => !parole) : i;
}

// ---------- Ora e meteo accanto al nome del luogo ----------
// Meteo da Open-Meteo (gratuito, senza account), aggiornato ogni 15 minuti.
const COORD = {
  'Cerbara': [43.49, 12.21],
  'Città di Castello': [43.457, 12.24],
  'Perugia': [43.112, 12.389],
  'Ponte Felcino': [43.135, 12.444],
};
const meteo = {};      // luogo -> testo del meteo
const CIELO = { 0: 'Sereno', 1: 'Poco nuvoloso', 2: 'Nubi sparse', 3: 'Nuvoloso', 45: 'Nebbia', 48: 'Nebbia',
  51: 'Pioviggine', 53: 'Pioviggine', 55: 'Pioviggine', 56: 'Pioviggine gelata', 57: 'Pioviggine gelata',
  61: 'Pioggia debole', 63: 'Pioggia', 65: 'Pioggia forte', 66: 'Pioggia gelata', 67: 'Pioggia gelata',
  71: 'Neve debole', 73: 'Neve', 75: 'Neve forte', 77: 'Nevischio', 80: 'Rovesci', 81: 'Rovesci', 82: 'Rovesci forti',
  85: 'Rovesci di neve', 86: 'Rovesci di neve', 95: 'Temporale', 96: 'Temporale con grandine', 99: 'Temporale con grandine' };

async function aggiornaMeteo() {
  const luoghi = Object.keys(COORD);
  const url = 'https://api.open-meteo.com/v1/forecast?latitude=' + luoghi.map((l) => COORD[l][0]).join(',') +
    '&longitude=' + luoghi.map((l) => COORD[l][1]).join(',') +
    '&current=temperature_2m,relative_humidity_2m,weather_code,pressure_msl,wind_speed_10m&timezone=Europe%2FRome';
  try {
    let data = await (await fetch(url)).json();
    if (!Array.isArray(data)) data = [data];
    data.forEach((d, i) => {
      const c = d.current;
      if (!c) return;
      meteo[luoghi[i]] = [(CIELO[c.weather_code] || '') + ' ' + Math.round(c.temperature_2m) + '°',
        Math.round(c.pressure_msl) + ' hPa'].filter(Boolean).join(' · ');
    });
  } catch (e) { /* senza internet si vede solo l'ora */ }
  mostraMeteo();
}
function mostraMeteo() {
  const ora = new Date().toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Rome' });
  document.querySelectorAll('.meteo').forEach((el) => {
    el.textContent = [ora, meteo[el.dataset.luogo]].filter(Boolean).join(' · ');
  });
}
setInterval(mostraMeteo, 15000);
setInterval(aggiornaMeteo, 15 * 60000);

// ---------- Ultima immagine ----------
// Ogni riquadro mostra l'ultima immagine vista di quella telecamera (salvata su questo dispositivo)
// finche' la diretta non parte, cosi' non resta mai nero.

function storedPoster(name) { try { return localStorage.getItem('poster:' + name); } catch (e) { return null; } }

function savePoster(name, video) {
  if (!video.videoWidth || video.readyState < 2) return;
  try {
    const w = 480, h = Math.round(w * video.videoHeight / video.videoWidth);
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    c.getContext('2d').drawImage(video, 0, 0, w, h);
    localStorage.setItem('poster:' + name, c.toDataURL('image/jpeg', 0.7));
  } catch (e) { /* spazio pieno o immagine non leggibile: pazienza */ }
}

setInterval(() => {
  grid.querySelectorAll('.tile[data-state="live"]').forEach((t) => savePoster(t.dataset.name, t.querySelector('video')));
  if (!zoom.hidden && zoomName) savePoster(zoomName, zoomVideo);
}, 10000);
let zoomName = null;
const SNAP_PORTS = { Eufy_: 8092, Blink_: 8093, Canary_: 8096 };   // porte dei ponti che servono le foto
function hasSnap(name) { return Object.keys(SNAP_PORTS).some((p) => name.startsWith(p)); }
// telecamere a corrente: la diretta parte subito anche se sono Eufy/Blink
const ALWAYS_LIVE = ['chiostro', 'cucina', 'blink_cerbara', 'eufy_cerbara', 'soffitto', 'bartolo', 'montescosso'];
function onDemand(name) {
  const n = name.toLowerCase();
  return hasSnap(name) && !ALWAYS_LIVE.some((w) => n.includes(w));
}
function posterURL(name) {      // ultima immagine salvata dal server (uguale su tutti i dispositivi)
  return `${location.protocol}//${location.hostname}:8094/poster/${encodeURIComponent(name)}?t=${Date.now()}`;
}
function snapURL(name) {
  const port = SNAP_PORTS[Object.keys(SNAP_PORTS).find((p) => name.startsWith(p))];
  return `${location.protocol}//${location.hostname}:${port}/snap/${encodeURIComponent(name)}?t=${Date.now()}`;
}

function buildGrid() {
  grid.innerHTML = '';
  const names = streamNames.filter((n) => !n.endsWith('_hd'));
  if (names.length === 0) {
    showMessage('Nessuna telecamera configurata. Aggiungile nel file config/go2rtc.yaml sul server.');
    return;
  }
  message.hidden = true;
  names.sort((a, b) => luogo(a) - luogo(b) || (a === 'Prova') - (b === 'Prova') || label(a).localeCompare(label(b)));
  let ultimo = -1;
  for (const name of names) {
    const g = luogo(name);
    if (g !== ultimo) {
      ultimo = g;
      const h = document.createElement('h2');
      h.className = 'luogo';
      const nomeLuogo = g < LUOGHI.length ? LUOGHI[g][0] : 'Altre';
      h.innerHTML = '<span class="luogo-nome"></span>';
      h.firstChild.textContent = nomeLuogo;
      if (COORD[nomeLuogo]) {
        const m = document.createElement('span');
        m.className = 'meteo';
        m.dataset.luogo = nomeLuogo;
        h.appendChild(m);
      }
      grid.appendChild(h);
    }
    const tile = document.createElement('div');
    tile.className = 'tile';
    tile.dataset.name = name;
    tile.innerHTML = '<video playsinline autoplay muted></video><div class="status">Collegamento...</div><div class="label"><span class="dot"></span><span></span></div>';
    tile.querySelector('.label span:last-child').textContent = label(name);
    const img = document.createElement('img');
    img.className = 'poster';
    img.alt = '';
    if (onDemand(name)) {
      tile.dataset.ondemand = '1';
      tile.dataset.state = 'idle';
      tile.querySelector('.status').textContent = 'Tocca per la diretta';
    }
    tile.insertBefore(img, tile.querySelector('.status'));
    loadPoster(img, name);
    tile.addEventListener('click', () => openZoom(name));
    grid.appendChild(tile);
  }
  startAll();
}

function setTileState(tile, state) {
  tile.dataset.state = state;
  const s = tile.querySelector('.status');
  s.textContent = state === 'error' ? 'Non raggiungibile (tocca per riprovare)' : 'Collegamento...';
}

async function startTile(tile) {
  const name = tile.dataset.name;
  stopTile(name);
  const video = tile.querySelector('video');
  const p = play(video, name, (st) => setTileState(tile, st));
  players.set(name, { pending: p, close() { p.then((pl) => pl.close()); } });
}

function stopTile(name) {
  const t = grid.querySelector(`.tile[data-name="${CSS.escape(name)}"]`);
  if (t && t.dataset.state === 'live') savePoster(name, t.querySelector('video'));
  const p = players.get(name);
  if (p) { p.close(); players.delete(name); }
}

// Prova in ordine: immagine del server, foto del cloud (Eufy/Blink), immagine salvata su questo dispositivo.
// Tra server e cloud sceglie la piu' recente.
async function loadPoster(img, name) {
  const candidates = [];
  for (const url of [posterURL(name), hasSnap(name) ? snapURL(name) : null]) {
    if (!url) continue;
    try {
      const r = await fetch(url, { cache: 'no-store' });
      if (r.ok) candidates.push({ blob: await r.blob(), time: Date.parse(r.headers.get('Last-Modified')) || 0 });
    } catch (e) { /* non disponibile */ }
  }
  candidates.sort((a, b) => b.time - a.time);
  if (candidates.length) {
    const old = img.dataset.blob;
    img.src = img.dataset.blob = URL.createObjectURL(candidates[0].blob);
    if (old) URL.revokeObjectURL(old);
  } else if (!img.getAttribute('src')) {
    const saved = storedPoster(name);
    if (saved) img.src = saved; else img.removeAttribute('src');
  }
}

// Aggiorna le immagini dei riquadri non in diretta ogni minuto
setInterval(() => {
  if (document.hidden) return;
  grid.querySelectorAll('.tile:not([data-state="live"])').forEach((t) => loadPoster(t.querySelector('img.poster'), t.dataset.name));
}, 60000);

function startAll() { grid.querySelectorAll('.tile:not([data-ondemand])').forEach(startTile); }
function stopAll() { for (const name of [...players.keys()]) stopTile(name); }

// ---------- Ingrandimento ----------

async function openZoom(name) {
  const tile = grid.querySelector(`.tile[data-name="${CSS.escape(name)}"]`);
  if (tile && tile.dataset.state === 'error') { startTile(tile); return; }
  const src = streamNames.includes(name + '_hd') ? name + '_hd' : name;
  document.getElementById('zoom-name').textContent = label(name);
  zoomVideo.muted = true;
  document.getElementById('zoom-audio').textContent = 'Audio';
  zoom.hidden = false;
  zoomName = name;
  zoomSrc = src;
  refreshRec();
  stopAll();                       // libera banda e batteria mentre guardi una sola telecamera
  zoomPlayer = await play(zoomVideo, src, () => {});
}

function closeZoom() {
  if (zoomName) savePoster(zoomName, zoomVideo);
  zoomName = null;
  zoomSrc = null;
  clearInterval(recTimer);
  if (zoomPlayer) { zoomPlayer.close(); zoomPlayer = null; }
  zoom.hidden = true;
  startAll();
}

document.getElementById('zoom-close').addEventListener('click', closeZoom);
document.getElementById('zoom-audio').addEventListener('click', (e) => {
  zoomVideo.muted = !zoomVideo.muted;
  e.target.textContent = zoomVideo.muted ? 'Audio' : 'Muto';
  zoomVideo.play().catch(() => {});
});

// ---------- Registrazione ----------
// Il filmato si registra sul server: continua anche se chiudi l'app, finche' non premi Ferma
// (o al massimo per un'ora).

function recURL(path) { return `${location.protocol}//${location.hostname}:8095${path}`; }
const recBtn = document.getElementById('zoom-rec');
let recTimer = null;

function fmtTime(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0');
}

async function refreshRec() {
  clearInterval(recTimer);
  recBtn.classList.remove('on');
  recBtn.querySelector('.rec-text').textContent = 'Registra';
  recBtn.disabled = false;
  if (!zoomSrc) return;
  try {
    const status = await (await fetch(recURL('/rec/status'))).json();
    const startedAt = status[zoomSrc];
    if (!startedAt || zoom.hidden) return;
    const t0 = new Date(startedAt).getTime();
    recBtn.classList.add('on');
    const tick = () => { recBtn.querySelector('.rec-text').textContent = 'Ferma ' + fmtTime((Date.now() - t0) / 1000); };
    tick();
    recTimer = setInterval(tick, 1000);
  } catch (e) { recBtn.disabled = true; recBtn.querySelector('.rec-text').textContent = 'Registra n/d'; }
}

recBtn.addEventListener('click', async () => {
  if (!zoomSrc) return;
  const action = recBtn.classList.contains('on') ? 'stop' : 'start';
  recBtn.disabled = true;
  try {
    const r = await fetch(recURL(`/rec/${action}?name=${encodeURIComponent(zoomSrc)}`), { method: 'POST' });
    if (!r.ok) throw new Error();
  } catch (e) { alertBar('Registrazione non riuscita'); }
  await refreshRec();
});

function alertBar(text) {
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = text;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 2500);
}

// ---------- Archivio ----------

const archive = document.getElementById('archive');
const archiveList = document.getElementById('archive-list');
const player = document.getElementById('player');
const playerVideo = document.getElementById('player-video');
let playerId = null;

function fmtSize(b) { return b > 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB'; }
function fmtDay(d) {
  const date = new Date(d + 'T12:00:00');
  const today = new Date(); const ieri = new Date(Date.now() - 86400000);
  if (date.toDateString() === today.toDateString()) return 'Oggi';
  if (date.toDateString() === ieri.toDateString()) return 'Ieri';
  const t = date.toLocaleDateString('it-IT', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  return t.charAt(0).toUpperCase() + t.slice(1);
}

// Numerino rosso su Archivio: filmati non ancora guardati (vale per tutti i dispositivi)
async function updateBadge(data) {
  try {
    if (!data) data = await (await fetch(recURL('/rec/list'), { cache: 'no-store' })).json();
    const n = data.days.reduce((t, d) => t + d.items.filter((it) => !it.seen && !it.recording).length, 0);
    const b = document.getElementById('archive-badge');
    b.textContent = n > 99 ? '99+' : n;
    b.hidden = n === 0;
  } catch (e) { /* archivio non raggiungibile: niente numerino */ }
}
setInterval(() => { if (!document.hidden) updateBadge(); }, 60000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) updateBadge(); });
updateBadge();

async function openArchive() {
  archive.hidden = false;
  archiveList.innerHTML = '<p class="sheet-info">Caricamento...</p>';
  let data;
  try { data = await (await fetch(recURL('/rec/list'), { cache: 'no-store' })).json(); }
  catch (e) { archiveList.innerHTML = '<p class="sheet-info">L\'archivio non risponde.</p>'; return; }
  updateBadge(data);
  document.getElementById('archive-info').textContent =
    `Spazio usato ${fmtSize(data.used)} su ${fmtSize(data.max)}. I filmati più vecchi di ${data.keep_days} giorni si cancellano da soli.`;
  archiveList.innerHTML = '';
  if (!data.days.length) { archiveList.innerHTML = '<p class="sheet-info">Nessun filmato registrato.</p>'; return; }
  for (const day of data.days) {
    const h = document.createElement('h3');
    h.className = 'day';
    h.textContent = fmtDay(day.date);
    archiveList.appendChild(h);
    const box = document.createElement('div');
    box.className = 'list';
    for (const it of day.items) {
      const row = document.createElement('button');
      row.className = 'row';
      const ora = it.start ? it.start.slice(11, 16) : '';
      const cam = label((it.cam || '').replace(/_hd$/, ''));
      const dur = it.recording ? 'in registrazione...' : (it.seconds != null ? fmtTime(it.seconds) : '') + ' · ' + fmtSize(it.size);
      row.innerHTML = '<span class="row-icon">▶</span><span class="row-main"><b></b><small></small></span><span class="row-time"></span>';
      row.querySelector('b').textContent = cam;
      row.querySelector('small').textContent = dur;
      if (it.label) {
        const tag = document.createElement('span');
        tag.className = 'tag';
        tag.textContent = { auto: '🚗 Auto', moto: '🏍️ Moto', bus: '🚌 Bus', persona: '🚶 Persona' }[it.label] || it.label;
        row.querySelector('b').after(tag);
      }
      row.querySelector('.row-time').textContent = ora;
      if (it.recording) {
        row.classList.add('recording');
        row.querySelector('.row-icon').textContent = '■';
        row.querySelector('small').textContent = 'in registrazione · tocca per fermare';
        row.addEventListener('click', async () => {
          await fetch(recURL('/rec/stop?name=' + encodeURIComponent(it.cam)), { method: 'POST' }).catch(() => {});
          openArchive();
        });
      } else {
        if (!it.seen) row.classList.add('unseen');
        row.addEventListener('click', () => {
          openPlayer(it.id, cam + ' · ' + fmtDay(day.date) + ' ' + ora);
          if (!it.seen) {
            it.seen = true;
            row.classList.remove('unseen');
            fetch(recURL('/rec/seen?id=' + encodeURIComponent(it.id)), { method: 'POST' }).then(() => updateBadge()).catch(() => {});
          }
        });
      }
      box.appendChild(row);
    }
    archiveList.appendChild(box);
  }
}

function openPlayer(id, title) {
  playerId = id;
  document.getElementById('player-name').textContent = title;
  const url = recURL('/rec/file/' + id + '.mp4');
  document.getElementById('player-download').href = url + '?download=1';
  playerVideo.src = url;
  player.hidden = false;
  playerVideo.play().catch(() => {});
}
function closePlayer() { playerVideo.pause(); playerVideo.removeAttribute('src'); playerVideo.load(); player.hidden = true; playerId = null; }

document.getElementById('archive-open').addEventListener('click', openArchive);
document.getElementById('archive-close').addEventListener('click', () => { archive.hidden = true; });
document.getElementById('player-close').addEventListener('click', closePlayer);
document.getElementById('player-delete').addEventListener('click', async () => {
  if (!playerId || !confirm('Eliminare questo filmato? Non si potrà recuperare.')) return;
  const id = playerId;
  closePlayer();
  try { await fetch(recURL('/rec/file/' + id), { method: 'DELETE' }); } catch (e) { alertBar('Eliminazione non riuscita'); }
  openArchive();
});

// ---------- Notifiche ----------
// Le notifiche arrivano con l'app gratuita ntfy: qui ci sono i passi per attivarle.

const notifySheet = document.getElementById('notify');
const notifyBody = document.getElementById('notify-body');
function notifyURL(path) { return `${location.protocol}//${location.hostname}:8094${path}`; }

async function openNotify() {
  notifySheet.hidden = false;
  notifyBody.innerHTML = '<p class="sheet-info">Caricamento...</p>';
  let info;
  try { info = await (await fetch(notifyURL('/notify/info'), { cache: 'no-store' })).json(); }
  catch (e) { notifyBody.innerHTML = '<p class="sheet-info">Il server non risponde.</p>'; return; }
  if (!info.enabled) {
    notifyBody.innerHTML = '<div class="list"><div class="step"><b>Non ancora attive</b><small>Sul server manca il nome del canale: lancia il comando di attivazione che ti ho dato.</small></div></div>';
    return;
  }
  notifyBody.innerHTML = `
    <div class="list">
      <div class="step"><span class="n">1</span><span><b>Installa l'app ntfy</b><small>È gratuita e non chiede account.</small></span>
        <a class="btn-red" href="https://apps.apple.com/app/ntfy/id1625396347" target="_blank" rel="noopener">App Store</a></div>
      <div class="step"><span class="n">2</span><span><b>Copia il nome del canale</b><small class="topic"></small></span>
        <button class="btn-red" id="notify-copy">Copia</button></div>
      <div class="step"><span class="n">3</span><span><b>In ntfy tocca + e incolla il nome</b><small>Lascia il server predefinito (ntfy.sh) e tocca Subscribe. Consenti le notifiche quando te lo chiede.</small></span></div>
      <div class="step"><span class="n">4</span><span><b>Prova</b><small>Ti arriva subito una notifica con una foto.</small></span>
        <button class="btn-red" id="notify-test">Prova</button></div>
    </div>
    <p class="sheet-info">La notifica arriva solo quando suonano al campanello, con la foto di chi c'è alla porta.</p>`;
  notifyBody.querySelector('.topic').textContent = info.topic;
  document.getElementById('notify-copy').addEventListener('click', async (e) => {
    try { await navigator.clipboard.writeText(info.topic); e.target.textContent = 'Copiato ✓'; }
    catch (err) { alertBar('Tieni premuto sul nome per copiarlo'); }
  });
  document.getElementById('notify-test').addEventListener('click', async (e) => {
    e.target.disabled = true;
    try {
      const r = await (await fetch(notifyURL('/notify/test'), { method: 'POST' })).json();
      e.target.textContent = r.ok ? 'Inviata ✓' : 'Non riuscita';
    } catch (err) { e.target.textContent = 'Non riuscita'; }
    setTimeout(() => { e.target.disabled = false; e.target.textContent = 'Prova'; }, 4000);
  });
}
document.getElementById('notify-open')?.addEventListener('click', openNotify);   // pulsante tolto: le notifiche arrivano su Home Assistant
document.getElementById('notify-close').addEventListener('click', () => { notifySheet.hidden = true; });

// ---------- Layout ----------

function setCols(n) {
  grid.style.setProperty('--cols', n);
  localStorage.setItem('cols', n);
  document.querySelectorAll('.layout button').forEach((b) => b.classList.toggle('on', b.dataset.cols === String(n)));
}
document.querySelectorAll('.layout button').forEach((b) => b.addEventListener('click', () => setCols(b.dataset.cols)));
setCols(localStorage.getItem('cols') || 2);

// Quando l'app va in secondo piano chiude i video (batteria), al ritorno li riapre.
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { stopAll(); if (zoomPlayer) { zoomPlayer.close(); zoomPlayer = null; zoom.hidden = true; } }
  else startAll();
});

function showMessage(text) { message.textContent = text; message.hidden = false; }

async function load() {
  try {
    const res = await fetch('api/streams');
    // ordine alfabetico, con la telecamera di prova sempre in fondo
    streamNames = Object.keys(await res.json()).sort((a, b) => (a === 'Prova') - (b === 'Prova') || a.localeCompare(b));
    buildGrid();
    aggiornaMeteo();
    apriDaNotifica();
  } catch (e) {
    showMessage('Il server delle telecamere non risponde. Controlla che Tailscale sia acceso.');
  }
}
// Aperta da una notifica (es. campanello): va subito sulla diretta di quella telecamera
function apriDaNotifica() {
  const m = location.hash.match(/^#zoom=(.+)$/);
  if (!m) return;
  const name = decodeURIComponent(m[1]);
  history.replaceState(null, '', location.pathname);
  if (streamNames.includes(name)) openZoom(name);
}
window.addEventListener('hashchange', apriDaNotifica);
load();
