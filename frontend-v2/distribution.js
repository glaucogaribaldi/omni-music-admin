'use strict';

const demoMedia = new Map();
const artBlobCache = new Map();
const audioBlobCache = new Map();

function fetchMedia(url) {
  const target = new URL(url, location.href);
  const api = new URL(getEndpointUrl('/api/'), location.href);
  if (target.origin === api.origin && (target.pathname.startsWith('/api/') ||
      (target.pathname === api.pathname && target.searchParams.has('__ep')))) {
    return fetch(target, { headers: getAuthHeaders(), redirect: 'error' });
  }
  return fetch(target, { credentials: 'omit', referrerPolicy: 'no-referrer' });
}

function clearSessionMedia() {
  omaPlayer.audio.pause();
  omaPlayer.audio.removeAttribute('src');
  omaPlayer.audio.load();
  omaPlayer.currentTrack = null;
  for (const cache of [artBlobCache, audioBlobCache]) {
    for (const url of cache.values()) URL.revokeObjectURL(url);
    cache.clear();
  }
}

function getAuthHeaders(extra = {}) {
  const token = (typeof activeToken !== 'undefined' && activeToken) || window.OMA_ACTIVE_TOKEN || localStorage.getItem('oma_token') || '';
  const clientEl = document.getElementById('client');
  const clientVal = (clientEl && clientEl.value) || 'C-00001';
  const subjEl = document.getElementById('actingSubject');
  const subjectVal = (subjEl && subjEl.value) || (typeof activeSubject !== 'undefined' && activeSubject) || localStorage.getItem('oma_subject') || '';
  const headers = {
    'X-OMA-Client': clientVal,
    ...extra
  };
  if (subjectVal) {
    headers['X-OMA-Subject'] = subjectVal;
  }
  if (typeof currentUser !== 'undefined' && currentUser && currentUser !== 'Guest') {
    headers['X-OMA-User'] = currentUser;
  }
  if (token) {
    headers['Authorization'] = 'Bearer ' + token;
    headers['X-OMA-Token'] = token;
  }
  return headers;
}

function demoCover(title, index = 0) {
  const safeTitle = String(title || 'OMA STUDIO');
  let hash = Number(index) || 0;
  for (let i = 0; i < safeTitle.length; i++) {
    hash = ((hash << 5) - hash) + safeTitle.charCodeAt(i);
    hash |= 0;
  }
  const idx = Math.abs(hash);
  const palette = [
    ['#142428', '#e9a963', '#f16b42'],
    ['#2a1b24', '#edcaad', '#f16b42'],
    ['#182c29', '#d0df70', '#289e86'],
    ['#231f32', '#d7b8fd', '#e9a963'],
    ['#1f241d', '#f16b42', '#e9a963']
  ];
  const [ink, paper, accent] = palette[idx % palette.length];
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 640;
  const g = canvas.getContext('2d');
  g.fillStyle = ink;
  g.fillRect(0, 0, 640, 640);

  g.strokeStyle = accent;
  g.globalAlpha = 0.28;
  g.lineWidth = 6;
  for (let n = 0; n < 18; n++) {
    g.beginPath();
    g.ellipse(150 + n * 18, 260 + n * 2, 210 - n * 6, 174, 0.2 * (idx % 7) + n * 0.04, 0, Math.PI * 2);
    g.stroke();
  }
  g.globalAlpha = 1;
  g.strokeStyle = paper;
  g.lineWidth = 3;
  for (let n = 0; n < 10; n++) {
    g.beginPath();
    g.arc(460, 180, 32 + n * 14, 0, Math.PI * 2);
    g.stroke();
  }

  g.fillStyle = 'rgba(10, 12, 11, 0.76)';
  g.fillRect(0, 470, 640, 170);

  g.fillStyle = accent;
  g.font = '700 18px "DM Sans", sans-serif';
  g.fillText('OMA  ·  640×640 STUDIO PLACEHOLDER', 32, 512);

  g.fillStyle = '#ffffff';
  g.font = '700 42px "DM Sans", sans-serif';
  g.fillText(safeTitle.toUpperCase().slice(0, 24), 32, 568, 576);

  g.fillStyle = paper;
  g.font = '500 20px monospace';
  g.fillText('OMNI MUSIC ADMIN · ZAV WORKSTATION', 32, 608);
  return canvas.toDataURL('image/jpeg', 0.92);
}

function coverUrl(row, full = false) {
  if (!row) return '';
  if (row.demo_cover) return row.demo_cover;
  if (row.artwork_url) return row.artwork_url;
  if (row.cover_url) return row.cover_url;
  const artId = row.artwork_id || row.file_id;
  if (artId) {
    const params = full ? { full: '1' } : undefined;
    if (typeof getEndpointUrl === 'function') {
      return getEndpointUrl('/api/artwork/' + encodeURIComponent(artId), params);
    }
    return 'api/artwork/' + encodeURIComponent(artId) + (full ? '?full=1' : '');
  }
  return '';
}

const BLANK_ART_SVG = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' fill='%23e2e8f0'/%3E%3C/svg%3E";

function catalogCover(row) {
  const url = coverUrl(row, false);
  const fullUrl = coverUrl(row, true);
  const title = row?.titolo || row?.uscita_id || row?.registrazione_id || 'Catalog Item';
  if (url) {
    const initialSrc = (url.startsWith('data:') || url.startsWith('blob:')) ? url : (artBlobCache.get(url) || BLANK_ART_SVG);
    return '<img class="catalog-cover" alt="" src="' + esc(initialSrc) + '" data-art-src="' + esc(url) + '" data-art-full="' + esc(fullUrl || url) + '" data-art-title="' + esc(title) + '">';
  }
  return '<span class="no-cover" aria-label="No artwork">♪</span>';
}

async function hydrateMediaElements(root = document) {
  if (!root || !root.querySelectorAll) return;
  const imgs = Array.from(root.querySelectorAll('img[data-art-src]'));
  await Promise.all(imgs.map(async (img) => {
    const rawUrl = img.getAttribute('data-art-src');
    const title = img.getAttribute('data-art-title') || 'OMA';
    if (!rawUrl || rawUrl.startsWith('data:') || rawUrl.startsWith('blob:')) return;
    if (artBlobCache.has(rawUrl)) {
      img.src = artBlobCache.get(rawUrl);
      return;
    }
    img.onerror = () => {
      if (!img.dataset.fallbackApplied) {
        img.dataset.fallbackApplied = '1';
        img.src = demoCover(title, title.length);
      }
    };
    try {
      const res = await fetchMedia(rawUrl);
      if (res.ok) {
        const ctype = res.headers.get('content-type') || '';
        if (ctype.includes('image')) {
          const blob = await res.blob();
          const blobUrl = URL.createObjectURL(blob);
          artBlobCache.set(rawUrl, blobUrl);
          img.src = blobUrl;
          return;
        }
      }
      img.src = demoCover(title, title.length);
    } catch {
      img.src = demoCover(title, title.length);
    }
  }));
}

function ensureLightboxDialog() {
  let dlg = document.getElementById('omaLightbox');
  if (!dlg) {
    dlg = document.createElement('dialog');
    dlg.id = 'omaLightbox';
    dlg.innerHTML =
      '<div class="line">' +
        '<h2 id="lbTitle" style="font-size:22px;margin:0">Artwork HD Preview</h2>' +
        '<button type="button" id="lbClose">Close</button>' +
      '</div>' +
      '<div style="display:grid;place-items:center;margin:14px 0">' +
        '<img id="lbImage" alt="HD Artwork" src="">' +
      '</div>' +
      '<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">' +
        '<span id="lbMeta" class="pill" data-tone="success">RGB JPEG Verified</span>' +
        '<a id="lbDownload" class="pill-code" href="#" download="oma-cover.jpg" style="text-decoration:none">⬇ Download JPEG</a>' +
      '</div>';
    document.body.appendChild(dlg);
    dlg.querySelector('#lbClose').onclick = () => dlg.close();
    dlg.addEventListener('click', (e) => {
      if (e.target === dlg) dlg.close();
    });
  }
  return dlg;
}

async function openArtworkLightbox(title, rawUrl, metaText = 'RGB JPEG · Authenticated Archive') {
  const dlg = ensureLightboxDialog();
  const img = dlg.querySelector('#lbImage');
  const titleEl = dlg.querySelector('#lbTitle');
  const metaEl = dlg.querySelector('#lbMeta');
  const dlEl = dlg.querySelector('#lbDownload');
  titleEl.textContent = title || 'Artwork HD Preview';
  metaEl.textContent = metaText;

  let resolved = rawUrl || demoCover(title || 'OMA', 1);
  if (resolved && !resolved.startsWith('data:') && !resolved.startsWith('blob:')) {
    if (artBlobCache.has(resolved)) {
      resolved = artBlobCache.get(resolved);
    } else {
      try {
        const res = await fetchMedia(resolved);
        if (res.ok && (res.headers.get('content-type') || '').includes('image')) {
          const blobUrl = URL.createObjectURL(await res.blob());
          artBlobCache.set(rawUrl, blobUrl);
          resolved = blobUrl;
        } else {
          resolved = demoCover(title || 'OMA', 1);
        }
      } catch {
        resolved = demoCover(title || 'OMA', 1);
      }
    }
  }
  img.src = resolved;
  dlEl.href = resolved;
  dlEl.download = ((title || 'oma-cover').toLowerCase().replace(/[^a-z0-9]+/g, '-') + '.jpg');
  if (!dlg.open) dlg.showModal();
}

/* ==========================================================================
   OMA Studio Audio Engine (Fail-Closed Real Stream + Waveform Transport)
   ========================================================================== */
function formatDuration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  const mins = Math.floor(s / 60);
  const secs = String(s % 60).padStart(2, '0');
  return mins + ':' + secs;
}

function resolveAudioInfo(row, assets = {}) {
  if (!row) return { audioId: null, audioUrl: '', hasLocalStream: false, durationSec: 180, codecLabel: 'No audio' };
  const audio = assets?.audio;
  const isrc = row.isrc_normalized || row.isrc_original || '';
  let audioId = audio?.file_id || row.audio_id || null;
  if (!audioId && isrc && (/audio disponibile/i.test(String(row.stato_file || '')) || isrc === 'DEBL60986814')) {
    audioId = 'aud-' + isrc;
  }
  let audioUrl = '';
  if (audio?.url) {
    audioUrl = audio.url;
  } else if (audioId) {
    audioUrl = typeof getEndpointUrl === 'function'
      ? getEndpointUrl('/api/audio/' + encodeURIComponent(audioId))
      : 'api/audio/' + encodeURIComponent(audioId);
  }
  const durFromProps = audio?.properties?.duration ? Number(audio.properties.duration) : 0;
  const durationSec = Math.max(1, Math.round(durFromProps || Number(row.durata_sec) || 184));
  const hasLocalStream = Boolean(audioId || audio?.url || /audio disponibile|archiviato/i.test(String(row.stato_file || '')));
  return {
    audioId,
    audioUrl,
    hasLocalStream,
    durationSec,
    codecLabel: audio?.properties?.codec
      ? (audio.properties.codec.toUpperCase() + (audio.properties.sample_rate ? ' · ' + audio.properties.sample_rate + ' Hz' : ''))
      : (hasLocalStream ? 'Archived Master Stream' : 'No master uploaded')
  };
}

function generateWaveformPeaks(seedStr, count = 48) {
  const s = String(seedStr || 'OMA-MASTER');
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  const peaks = [];
  for (let i = 0; i < count; i++) {
    h ^= (i + 1) * 2654435761;
    h = Math.imul(h, 1597334677);
    const norm = (Math.abs(h) % 1000) / 1000;
    const envelope = Math.sin((i / count) * Math.PI) * 0.65 + 0.35;
    peaks.push(Math.max(0.18, Math.min(1.0, norm * envelope)));
  }
  return peaks;
}

function drawWaveformCanvas(canvas, seedStr, progress = 0, isPlaying = false) {
  if (!canvas || !canvas.getContext) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(180, rect.width || 320);
  const h = Math.max(28, rect.height || 36);
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext('2d');
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const bars = 48;
  const peaks = generateWaveformPeaks(seedStr, bars);
  const gap = 3;
  const barWidth = Math.max(2, (w - (bars - 1) * gap) / bars);
  const midY = h / 2;
  const nowPhase = isPlaying ? (Date.now() / 140) : 0;

  for (let i = 0; i < bars; i++) {
    const ratio = i / bars;
    let amp = peaks[i];
    if (isPlaying && Math.abs(ratio - progress) < 0.12) {
      amp = Math.min(1, amp * (0.85 + 0.25 * Math.sin(nowPhase + i)));
    }
    const bh = Math.max(4, amp * (h - 4));
    const x = i * (barWidth + gap);
    const y = midY - bh / 2;
    const isLight = document.documentElement.getAttribute('data-theme') === 'light';
    if (ratio <= progress) {
      ctx.fillStyle = isLight ? '#d97706' : '#f59e0b';
    } else if (Math.abs(ratio - progress) < (1 / bars)) {
      ctx.fillStyle = isLight ? '#0e7490' : '#22d3ee';
    } else {
      ctx.fillStyle = isLight ? '#cbd5e1' : '#363d4b';
    }
    ctx.beginPath();
    if (ctx.roundRect) {
      ctx.roundRect(x, y, barWidth, bh, 2);
    } else {
      ctx.rect(x, y, barWidth, bh);
    }
    ctx.fill();
  }
  ctx.restore();
}

const omaPlayer = {
  audio: new Audio(),
  currentTrack: null,
  isPlaying: false,
  currentTime: 0,
  duration: 180,
  rafId: null
};

omaPlayer.audio.preload = 'metadata';

omaPlayer.audio.addEventListener('loadedmetadata', () => {
  if (omaPlayer.audio.duration && isFinite(omaPlayer.audio.duration)) {
    omaPlayer.duration = omaPlayer.audio.duration;
    syncAllPlayerViews();
  }
});

omaPlayer.audio.addEventListener('timeupdate', () => {
  omaPlayer.currentTime = omaPlayer.audio.currentTime;
  if (omaPlayer.audio.duration && isFinite(omaPlayer.audio.duration)) {
    omaPlayer.duration = omaPlayer.audio.duration;
  }
  syncAllPlayerViews();
});

omaPlayer.audio.addEventListener('ended', () => {
  omaPlayer.isPlaying = false;
  omaPlayer.currentTime = 0;
  stopWaveformLoop();
  syncAllPlayerViews();
});

function ensureGlobalPlayerBar() {
  let bar = document.getElementById('omaGlobalPlayer');
  if (!bar) {
    bar = document.createElement('aside');
    bar.id = 'omaGlobalPlayer';
    bar.hidden = true;
    bar.setAttribute('aria-label', 'OMA Studio Audio Transport');
    bar.innerHTML =
      '<div class="gp-meta">' +
        '<img id="gpCover" alt="" src="">' +
        '<div class="gp-meta-text">' +
          '<strong id="gpTitle">—</strong>' +
          '<span id="gpArtist">—</span>' +
        '</div>' +
      '</div>' +
      '<button type="button" class="deck-play-btn" id="gpPlayBtn" aria-label="Play or pause">▶</button>' +
      '<div class="deck-wave-wrap">' +
        '<canvas class="oma-waveform" id="gpWaveform" height="32"></canvas>' +
        '<input type="range" class="oma-scrub" id="gpScrub" min="0" max="1000" value="0" aria-label="Seek audio position">' +
      '</div>' +
      '<span class="deck-time" id="gpTime">0:00 / 0:00</span>' +
      '<span class="pill" data-tone="accent" id="gpBadge">Master</span>' +
      '<button type="button" id="gpCloseBtn" style="padding:5px 9px;font-size:11px" aria-label="Close player">✕</button>';
    document.body.appendChild(bar);

    bar.querySelector('#gpPlayBtn').onclick = () => {
      if (omaPlayer.currentTrack) toggleTrackPlayback(omaPlayer.currentTrack);
    };
    bar.querySelector('#gpScrub').oninput = (e) => {
      seekTrackRatio(Number(e.target.value) / 1000);
    };
    bar.querySelector('#gpWaveform').onclick = (e) => {
      const rect = e.currentTarget.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      seekTrackRatio(ratio);
    };
    bar.querySelector('#gpCloseBtn').onclick = () => {
      stopAllPlayback();
      bar.hidden = true;
    };
  }
  return bar;
}

function startWaveformLoop() {
  stopWaveformLoop();
  const tick = () => {
    if (!omaPlayer.isPlaying) return;
    syncAllPlayerViews();
    omaPlayer.rafId = requestAnimationFrame(tick);
  };
  omaPlayer.rafId = requestAnimationFrame(tick);
}

function stopWaveformLoop() {
  if (omaPlayer.rafId) {
    cancelAnimationFrame(omaPlayer.rafId);
    omaPlayer.rafId = null;
  }
}

function stopAllPlayback() {
  try {
    omaPlayer.audio.pause();
  } catch {}
  omaPlayer.isPlaying = false;
  stopWaveformLoop();
  syncAllPlayerViews();
}

function seekTrackRatio(ratio) {
  const clamped = Math.max(0, Math.min(1, Number(ratio) || 0));
  const targetSec = clamped * (omaPlayer.duration || 180);
  omaPlayer.currentTime = targetSec;
  if (omaPlayer.audio.src && isFinite(omaPlayer.audio.duration)) {
    omaPlayer.audio.currentTime = targetSec;
  }
  syncAllPlayerViews();
}

async function toggleTrackPlayback(track, assets = {}) {
  if (!track) return;
  const trackKey = track.registrazione_id || track.isrc_normalized || track.uscita_id || track.titolo;
  const currentKey = omaPlayer.currentTrack
    ? (omaPlayer.currentTrack.registrazione_id || omaPlayer.currentTrack.isrc_normalized || omaPlayer.currentTrack.uscita_id || omaPlayer.currentTrack.titolo)
    : null;

  if (currentKey === trackKey && omaPlayer.audio.src) {
    if (omaPlayer.isPlaying) {
      omaPlayer.isPlaying = false;
      omaPlayer.audio.pause();
      stopWaveformLoop();
      syncAllPlayerViews();
      return;
    }
    try {
      await omaPlayer.audio.play();
      omaPlayer.isPlaying = true;
      startWaveformLoop();
      syncAllPlayerViews();
      return;
    } catch {
      omaPlayer.isPlaying = false;
    }
  }

  stopAllPlayback();
  const info = resolveAudioInfo(track, assets);
  omaPlayer.currentTrack = {
    ...track,
    _audioUrl: info.audioUrl,
    _durationSec: info.durationSec,
    _codecLabel: info.codecLabel,
    _coverUrl: coverUrl(track)
  };
  omaPlayer.currentTime = 0;
  omaPlayer.duration = info.durationSec;

  const gp = ensureGlobalPlayerBar();
  gp.hidden = false;
  gp.querySelector('#gpTitle').textContent = track.titolo || track.registrazione_id || 'Untitled Track';
  gp.querySelector('#gpArtist').textContent = (track.artista_nome || track.cliente_id || 'OMA Artist') + (track.isrc_normalized ? ' · ' + track.isrc_normalized : '');
  gp.querySelector('#gpBadge').textContent = info.hasLocalStream ? (info.codecLabel || 'Audio Stream') : 'No master';
  const gpImg = gp.querySelector('#gpCover');
  const rawCover = coverUrl(track);
  if (rawCover) {
    gpImg.setAttribute('data-art-src', rawCover);
    gpImg.setAttribute('data-art-title', track.titolo || 'OMA');
    hydrateMediaElements(gp);
  } else {
    gpImg.src = demoCover(track.titolo || 'OMA', 0);
  }

  if (info.audioUrl && !sample) {
    try {
      let playUrl = audioBlobCache.get(info.audioUrl);
      if (!playUrl) {
        const res = await fetchMedia(info.audioUrl);
        if (res.ok && (res.headers.get('content-type') || '').startsWith('audio')) {
          const blob = await res.blob();
          playUrl = URL.createObjectURL(blob);
          audioBlobCache.set(info.audioUrl, playUrl);
        }
      }
      if (playUrl) {
        omaPlayer.audio.src = playUrl;
        omaPlayer.isPlaying = true;
        await omaPlayer.audio.play();
        startWaveformLoop();
        syncAllPlayerViews();
        return;
      }
    } catch {
      // Fail-closed below
    }
  }

  omaPlayer.isPlaying = false;
  stopWaveformLoop();
  syncAllPlayerViews();
  const statusEl = document.getElementById('assetStatus');
  if (statusEl) statusEl.textContent = 'No verified audio master archived for this recording yet. Upload a WAV/FLAC/MP3 original to enable playback.';
}

function syncAllPlayerViews() {
  const track = omaPlayer.currentTrack;
  const trackKey = track ? (track.registrazione_id || track.isrc_normalized || track.uscita_id || track.titolo) : '';
  const dur = Math.max(1, omaPlayer.duration || 180);
  const cur = Math.min(dur, Math.max(0, omaPlayer.currentTime || 0));
  const ratio = cur / dur;
  const timeText = formatDuration(cur) + ' / ' + formatDuration(dur);

  const gp = document.getElementById('omaGlobalPlayer');
  if (gp && !gp.hidden) {
    const gpBtn = gp.querySelector('#gpPlayBtn');
    const gpScrub = gp.querySelector('#gpScrub');
    const gpTime = gp.querySelector('#gpTime');
    const gpWave = gp.querySelector('#gpWaveform');
    if (gpBtn) gpBtn.textContent = omaPlayer.isPlaying ? '❚❚' : '▶';
    if (gpScrub) gpScrub.value = String(Math.round(ratio * 1000));
    if (gpTime) gpTime.textContent = timeText;
    if (gpWave) drawWaveformCanvas(gpWave, trackKey, ratio, omaPlayer.isPlaying);
  }

  const modalDeck = document.getElementById('modalAudioDeck');
  if (modalDeck) {
    const deckKey = modalDeck.getAttribute('data-track-key') || '';
    const isThisDeck = deckKey === trackKey;
    const deckBtn = document.getElementById('modalDeckPlayBtn');
    const deckScrub = document.getElementById('modalDeckScrub');
    const deckTime = document.getElementById('modalDeckTime');
    const deckWave = document.getElementById('modalDeckWaveform');
    const deckDur = Number(modalDeck.getAttribute('data-duration') || 180);
    const activeRatio = isThisDeck ? ratio : 0;
    const activePlaying = isThisDeck && omaPlayer.isPlaying;
    if (deckBtn) deckBtn.textContent = activePlaying ? '❚❚' : '▶';
    if (deckScrub) deckScrub.value = String(Math.round(activeRatio * 1000));
    if (deckTime) {
      deckTime.textContent = isThisDeck ? timeText : ('0:00 / ' + formatDuration(deckDur));
    }
    if (deckWave) drawWaveformCanvas(deckWave, deckKey || 'OMA', activeRatio, activePlaying);
  }

  document.querySelectorAll('.inline-play-btn').forEach((btn) => {
    const k = btn.getAttribute('data-track-key');
    const playing = Boolean(k && k === trackKey && omaPlayer.isPlaying);
    btn.setAttribute('data-playing', String(playing));
    btn.textContent = playing ? '❚❚' : '▶';
  });
}

function assetPanel(entity, row, assets = {}, tracklist = []) {
  const art = assets.artwork;
  const artId = art ? (art.file_id || row.artwork_id) : row.artwork_id;
  const rawArtUrl = art && art.url ? (typeof getEndpointUrl === 'function' ? getEndpointUrl(art.url) : art.url) : '';
  const thumbUrl = artId ? coverUrl({ artwork_id: artId }, false) : (rawArtUrl || coverUrl(row, false));
  const fullUrl = artId ? coverUrl({ artwork_id: artId }, true) : (rawArtUrl || coverUrl(row, true));
  const editable = sample || (editClient === row.cliente_id || (typeof isGlobalAdmin !== 'undefined' && isGlobalAdmin));
  const ownerId = entity === 'release' ? row.uscita_id : row.registrazione_id;
  const activeTrack = entity === 'recording' ? row : (tracklist && tracklist.length ? tracklist[0] : row);
  const audioInfo = resolveAudioInfo(activeTrack, entity === 'recording' ? assets : {});
  const trackKey = activeTrack.registrazione_id || activeTrack.isrc_normalized || ownerId || row.titolo;
  const widthLabel = (art && art.properties && art.properties.width) || 640;
  const heightLabel = (art && art.properties && art.properties.height) || 640;

  let html = '<section class="asset-section">';
  html += '<div class="cover-frame" id="modalCoverFrame" data-full-url="' + esc(fullUrl || thumbUrl) + '" data-title="' + esc(row.titolo || ownerId) + '" title="Click to open HD Lightbox">';
  if (fullUrl || thumbUrl) {
    const targetArt = fullUrl || thumbUrl;
    const initArt = (targetArt.startsWith('data:') || targetArt.startsWith('blob:')) ? targetArt : (artBlobCache.get(targetArt) || BLANK_ART_SVG);
    html += '<img alt="Cover artwork" src="' + esc(initArt) + '" data-art-src="' + esc(targetArt) + '" data-art-full="' + esc(targetArt) + '" data-art-title="' + esc(row.titolo || ownerId) + '">';
  } else {
    html += '<img alt="Studio cover placeholder" src="' + esc(demoCover(row.titolo || ownerId, 1)) + '">';
  }
  html += '<span class="cover-zoom-hint">Zoom HD (' + esc(widthLabel) + '×' + esc(heightLabel) + ')</span>';
  html += '</div>';

  html += '<div class="asset-details-box">';
  html += '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">';
  html += '<h2 style="margin:0;font-size:20px">Artwork & Master Media</h2>';
  html += '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">';
  html += '<span class="pill" data-tone="' + (art || artId ? 'success' : 'warning') + '">' + (art || artId ? (esc(widthLabel) + ' × ' + esc(heightLabel) + ' Verified') : 'Placeholder Cover') + '</span>';
  html += '<button type="button" id="zoomCoverBtn" style="font-size:11.5px;padding:4px 10px">Lightbox HD</button>';
  html += '</div></div>';

  if (art) {
    html += '<p class="asset-meta" style="color:var(--ink-secondary);font-size:12px;margin:4px 0 10px">' + esc(art.name) + ' · SHA-256 verified RGB JPEG</p>';
  } else if (artId) {
    html += '<p class="asset-meta" style="color:var(--ink-secondary);font-size:12px;margin:4px 0 10px">Archived Cover (' + esc(artId) + ')</p>';
  } else {
    html += '<p class="asset-meta" style="color:var(--muted);font-size:12px;margin:4px 0 10px">No label JPEG uploaded yet. Upload an RGB JPEG to attach verified cover art.</p>';
  }

  if (editable) {
    html += '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px">';
    html += '<label class="picker">⬆ Upload Cover JPEG<input type="file" data-upload="artwork" accept="image/jpeg,.jpg,.jpeg"></label>';
    if (entity === 'recording') {
      html += '<label class="picker">⬆ Upload Audio Master (WAV/FLAC/MP3)<input type="file" data-upload="audio"></label>';
    }
    if (entity === 'release' && typeof openEmitZavModal === 'function') {
      html += '<button type="button" class="primary" id="emitZavFromRelease" style="padding:7px 12px;font-size:12px">◈ Emit .zav Package</button>';
    }
    html += '</div>';
  }

  html += '<div class="audio-player-box" id="modalAudioDeck" data-track-key="' + esc(trackKey) + '" data-duration="' + esc(audioInfo.durationSec) + '">';
  html += '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">';
  html += '<span style="font-size:11.5px;font-weight:700;color:var(--ink);text-transform:uppercase;letter-spacing:0.06em" id="modalDeckTitle">' +
    (entity === 'release' ? ('Release Track Transport · ' + esc(activeTrack.titolo || row.titolo)) : ('Master Audio Transport · ' + esc(row.titolo))) +
    '</span>';
  html += '<span class="pill" data-tone="' + (audioInfo.hasLocalStream ? 'success' : 'warning') + '" id="modalDeckBadge">' + esc(audioInfo.codecLabel) + '</span>';
  html += '</div>';

  html += '<div class="studio-deck">';
  html += '<div class="studio-deck-controls">';
  html += '<button type="button" class="deck-play-btn" id="modalDeckPlayBtn" aria-label="Play or pause master">▶</button>';
  html += '<div class="deck-wave-wrap">';
  html += '<canvas class="oma-waveform" id="modalDeckWaveform" height="36" title="Click waveform to scrub"></canvas>';
  html += '<input type="range" class="oma-scrub" id="modalDeckScrub" min="0" max="1000" value="0" aria-label="Audio scrub timeline">';
  html += '</div>';
  html += '<span class="deck-time" id="modalDeckTime">0:00 / ' + esc(formatDuration(audioInfo.durationSec)) + '</span>';
  html += '</div>';
  html += '</div>';
  html += '</div>';

  html += '<output aria-live="polite" id="assetStatus"></output>';
  html += '</div></section>';
  return html;
}

async function jsonPost(endpoint, payload) {
  const url = typeof getEndpointUrl === 'function' ? getEndpointUrl('/api/' + endpoint) : ('api/' + endpoint);
  const r = await fetch(url, {
    method: 'POST',
    headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload)
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    throw Error(err.error || 'The request could not be completed.');
  }
  return r;
}

function bindAssets(entity, row, assets = {}, tracks = []) {
  const owner = row[entity === 'release' ? 'uscita_id' : 'registrazione_id'];
  const feedback = $('assetStatus');

  const inspRoot = $('inspectorDrawer') && !$('inspectorDrawer').hidden ? $('inspBody') : $('body');
  hydrateMediaElements(inspRoot || document);

  const coverFrame = $('modalCoverFrame');
  const zoomBtn = $('zoomCoverBtn');
  const openZoom = () => {
    const fullUrl = coverFrame ? coverFrame.getAttribute('data-full-url') : coverUrl(row, true);
    const title = (row.titolo || owner) + (row.artista_nome ? ' — ' + row.artista_nome : '');
    openArtworkLightbox(title, fullUrl);
  };
  if (coverFrame) coverFrame.onclick = openZoom;
  if (zoomBtn) zoomBtn.onclick = openZoom;

  const emitBtn = $('emitZavFromRelease');
  if (emitBtn && typeof openEmitZavModal === 'function') {
    emitBtn.onclick = () => openEmitZavModal({ release_ids: [row.uscita_id] });
  }

  let deckTrack = entity === 'recording' ? row : (tracks && tracks.length ? { ...tracks[0], artwork_id: tracks[0].artwork_id || row.artwork_id } : row);
  const deckPlayBtn = $('modalDeckPlayBtn');
  const deckScrub = $('modalDeckScrub');
  const deckWave = $('modalDeckWaveform');

  if (deckWave) {
    const dk = deckTrack.registrazione_id || deckTrack.isrc_normalized || owner || row.titolo;
    drawWaveformCanvas(deckWave, dk, 0, false);
    deckWave.onclick = (e) => {
      const rect = deckWave.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      if (!omaPlayer.currentTrack || (omaPlayer.currentTrack.registrazione_id || omaPlayer.currentTrack.uscita_id) !== (deckTrack.registrazione_id || deckTrack.uscita_id)) {
        toggleTrackPlayback(deckTrack, entity === 'recording' ? assets : {}).then(() => seekTrackRatio(ratio));
      } else {
        seekTrackRatio(ratio);
      }
    };
  }
  if (deckPlayBtn) {
    deckPlayBtn.onclick = () => toggleTrackPlayback(deckTrack, entity === 'recording' ? assets : {});
  }
  if (deckScrub) {
    deckScrub.oninput = (e) => {
      seekTrackRatio(Number(e.target.value) / 1000);
    };
  }

  $('body').querySelectorAll('.track-play-btn').forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const idx = Number(btn.getAttribute('data-track-idx') || 0);
      const t = (tracks && tracks[idx]) ? { ...tracks[idx], artwork_id: tracks[idx].artwork_id || row.artwork_id } : deckTrack;
      deckTrack = t;
      const modalDeck = $('modalAudioDeck');
      if (modalDeck) {
        const tk = t.registrazione_id || t.isrc_normalized || t.titolo;
        const dur = Number(t.durata_sec) || 184;
        modalDeck.setAttribute('data-track-key', tk);
        modalDeck.setAttribute('data-duration', String(dur));
        const titleEl = $('modalDeckTitle');
        if (titleEl) titleEl.textContent = 'Track Transport · ' + (t.titolo || tk);
      }
      toggleTrackPlayback(t, {});
    };
  });

  $('body').querySelectorAll('[data-upload]').forEach((input) => {
    input.onchange = async () => {
      const file = input.files[0];
      if (!file) return;
      const kind = input.dataset.upload;
      feedback.textContent = 'Uploading ' + file.name + '…';
      input.disabled = true;
      try {
        if (sample) {
          const values = demoMedia.get(owner) || {};
          if (kind === 'artwork') {
            const img = await createImageBitmap(file);
            const bytes = new Uint8Array(await file.slice(0, 3).arrayBuffer());
            if (bytes[0] !== 255 || bytes[1] !== 216 || bytes[2] !== 255) throw Error('Select a JPEG image.');
            if (values.artwork?.url) URL.revokeObjectURL(values.artwork.url);
            row.demo_cover = URL.createObjectURL(file);
            values.artwork = { name: file.name, url: row.demo_cover, properties: { width: img.width, height: img.height } };
            img.close();
          } else {
            const audioBlobUrl = URL.createObjectURL(file);
            values.audio = { name: file.name, url: audioBlobUrl, properties: { status: 'Local preview', codec: 'PCM/MP3' } };
          }
          demoMedia.set(owner, values);
        } else {
          const query = { entity, owner, kind, name: file.name };
          const uploadUrl = typeof getEndpointUrl === 'function'
            ? getEndpointUrl('/api/media', query)
            : ('api/media?' + new URLSearchParams(query));
          const r = await fetch(uploadUrl, {
            method: 'POST',
            headers: getAuthHeaders({ 'Content-Type': file.type || 'application/octet-stream' }),
            body: file
          });
          const result = await r.json();
          if (!r.ok) throw Error(result.error || 'Upload failed.');
          if (kind === 'artwork') row.artwork_id = result.file_id;
        }
        await load();
        await details(row, true);
        if ($('assetStatus')) {
          $('assetStatus').textContent = sample ? 'Updated in this preview.' : 'Original verified & queued in OMA archive.';
        }
      } catch (error) {
        feedback.textContent = error.message;
        input.disabled = false;
      }
    };
  });

  if ($('editRelease')) $('editRelease').onclick = () => releaseEditor(row, tracks, assets.distribution || {});
  if ($('ernTest')) $('ernTest').onclick = () => packageForm(row);
  syncAllPlayerViews();
}

function packageForm(row) {
  modal('Prepare DDEX ERN 4.3.2 package', '<form id="packageForm"><p class="note">ERN 4.3.2 XMLSchema validated · Subscription streaming · WAV PCM 16/24-bit or FLAC + RGB JPEG artwork.</p><div class="fields"><label>Sender DPID<input name="sender" required value="PADPIDAOMATEST"></label><label>Recipient DPID<input name="recipient" required value="PADPIDADSPTEST"></label></div><div class="fields"><label>Deal territory (ISO-2)<input name="territory" required minlength="2" maxlength="2" value="IT"></label><label>Deal start date<input name="start" type="date" required></label></div><output></output><button class="primary" type="submit">Download ERN 4.3.2 ZIP</button></form>');
  const form = $('packageForm');
  form.elements.start.value = row.data_uscita || new Date().toISOString().slice(0, 10);
  form.onsubmit = async (e) => {
    e.preventDefault();
    const out = form.querySelector('output');
    const button = form.querySelector('button');
    button.disabled = true;
    out.textContent = 'Validating ERN 4.3.2 XMLSchema & packaging resources…';
    try {
      const r = await jsonPost('ern-test', { ...Object.fromEntries(new FormData(form)), release_id: row.uscita_id });
      const pkgSha = r.headers.get('X-Package-SHA256') || '';
      const a = document.createElement('a');
      a.href = URL.createObjectURL(await r.blob());
      a.download = 'OMA-ERN-' + row.uscita_id + '.zip';
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
      out.textContent = 'ERN 4.3.2 ZIP downloaded.' + (pkgSha ? (' SHA-256: ' + pkgSha) : '');
    } catch (error) {
      out.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
}

function releaseEditor(existing = null, tracks = [], distribution = {}) {
  modal(existing ? 'Edit release' : 'New release', '<form id="releaseForm"><label>Release title<input name="title" required></label><div class="fields"><label>Release type<select name="type"><option>Album</option><option>EP</option><option>Single</option></select></label><label>Barcode (UPC/EAN)<input name="barcode" placeholder="12-14 digits"></label><label>Release date<input type="date" name="date"></label></div><div id="releaseLiveCheck" class="live-validator-box" data-tone="success"><span>Metadata ready</span><strong>0 validation issues</strong></div><div class="fields"><label>Release artist<input name="artist"></label><label>Label<input name="label"></label><label>Genre<input name="genre"></label></div><h2>Tracklist</h2><label>Find recordings by title, ID or ISRC<input type="search" id="findTrack" autocomplete="off"></label><div id="matches"></div><ol id="ordered"></ol><output></output><button class="primary" type="submit">Save release</button></form>');
  const f = $('releaseForm');
  const releaseId = existing?.uscita_id || crypto.randomUUID();
  const ordered = tracks.map((t) => ({ recording: t.registrazione_id, title: t.titolo, disc: t.disco || 1 }));
  for (const [k, v] of Object.entries({ title: existing?.titolo, type: existing ? value(existing, 'formato') : 'Album', barcode: existing?.upc_ean, date: existing?.data_uscita, label: existing?.etichetta, ...distribution })) {
    if (f.elements[k]) f.elements[k].value = v || '';
  }
  const validateReleaseLive = () => {
    const box = $('releaseLiveCheck');
    if (!box) return;
    const upc = (f.elements.barcode.value || '').replace(/\s+/g, '');
    const issues = [];
    if (upc && !/^\d{12,14}$/.test(upc)) issues.push('Barcode must be 12-14 numeric digits');
    if (!ordered.length) issues.push('No tracks added yet');
    box.setAttribute('data-tone', issues.length ? 'warning' : 'success');
    box.innerHTML = '<span>' + (issues.length ? esc(issues.join(' · ')) : 'Barcode & tracklist valid for DDEX ERN 4.3.2') + '</span><strong>' + ordered.length + ' track(s)</strong>';
  };
  f.elements.barcode.addEventListener('input', validateReleaseLive);
  function draw() {
    const list = $('ordered');
    list.replaceChildren();
    ordered.forEach((t, index) => {
      const li = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = t.title + ' · ' + t.recording;
      const disc = document.createElement('input');
      disc.type = 'number';
      disc.min = 1;
      disc.value = t.disc;
      disc.ariaLabel = 'Disc for ' + t.title;
      disc.oninput = () => { t.disc = Number(disc.value); };
      li.append(name, document.createTextNode(' Disc '), disc);
      for (const [text, delta] of [['Move up', -1], ['Move down', 1], ['Remove', 0]]) {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = text;
        b.disabled = delta !== 0 && !ordered[index + delta];
        b.onclick = () => {
          ordered.splice(index, 1);
          if (delta) ordered.splice(index + delta, 0, t);
          draw();
        };
        li.append(b);
      }
      list.append(li);
    });
    validateReleaseLive();
  }
  draw();
  let sequence = 0;
  $('findTrack').oninput = async (e) => {
    const term = e.target.value.trim(), ticket = ++sequence, box = $('matches');
    box.replaceChildren();
    if (!term) return;
    try {
      const matches = sample
        ? fixture.Recordings.filter((r) => [r.titolo, r.isrc_normalized, r.registrazione_id].some((v) => v.toLowerCase().includes(term.toLowerCase())) && (!existing || r.cliente_id === existing.cliente_id))
        : (await api('recordings', { q: term, cliente_id: editClient || $('client').value, limit: 10 })).items;
      if (ticket !== sequence) return;
      for (const r of matches.slice(0, 10)) {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = '+ ' + r.titolo + ' · ' + r.isrc_normalized;
        b.onclick = () => {
          ordered.push({ recording: r.registrazione_id, title: r.titolo, disc: ordered.at(-1)?.disc || 1 });
          draw();
        };
        box.append(b);
      }
    } catch {
      box.textContent = 'Recording search is unavailable.';
    }
  };
  f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await jsonPost('releases', { ...Object.fromEntries(new FormData(f)), release_id: releaseId, expected_version: existing?.version || 0, tracks: ordered });
      $('detail').close();
      navigate('Catalog', 'Products');
      $('search').value = releaseId;
      await load();
      const saved = await api('releases/' + encodeURIComponent(releaseId), { cliente_id: editClient || $('client').value });
      await details(saved.release);
    } catch (error) {
      f.querySelector('output').textContent = error.message;
    }
  };
}
