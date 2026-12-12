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

function label(name) { return name.replace(/_/g, ' '); }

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
const SNAP_PORTS = { Eufy_: 8092, Blink_: 8093 };   // porte dei ponti che servono le foto
function onDemand(name) { return Object.keys(SNAP_PORTS).some((p) => name.startsWith(p)); }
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
  for (const name of names) {
    const tile = document.createElement('div');
    tile.className = 'tile';
    tile.dataset.name = name;
    tile.innerHTML = '<video playsinline autoplay muted></video><div class="status">Collegamento...</div><div class="label"><span class="dot"></span><span></span></div>';
    tile.querySelector('.label span:last-child').textContent = label(name);
    const img = document.createElement('img');
    img.className = 'poster';
    img.alt = '';
    const saved = storedPoster(name);
    if (onDemand(name)) {
      tile.dataset.ondemand = '1';
      tile.dataset.state = 'idle';
      tile.querySelector('.status').textContent = 'Tocca per la diretta';
      // prima la foto del ponte (piu' recente), se manca quella salvata qui
      img.onerror = () => { if (saved && img.src !== saved) img.src = saved; else img.remove(); };
      img.src = snapURL(name);
    } else if (saved) {
      img.src = saved;
    }
    if (img.getAttribute('src')) tile.insertBefore(img, tile.querySelector('.status'));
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
  stopAll();                       // libera banda e batteria mentre guardi una sola telecamera
  zoomPlayer = await play(zoomVideo, src, () => {});
}

function closeZoom() {
  if (zoomName) savePoster(zoomName, zoomVideo);
  zoomName = null;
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
  } catch (e) {
    showMessage('Il server delle telecamere non risponde. Controlla che Tailscale sia acceso.');
  }
}
load();
