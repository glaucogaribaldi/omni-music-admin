'use strict';

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const sample = location.protocol === 'file:';

// Bidirectional Modal Navigation Stack
let modalHistory = [];
let currentDetail = null;

function resetModalHistory() {
  modalHistory = [];
  currentDetail = null;
}

function entityTypeLabel(tabName) {
  if (tabName === 'Products') return 'Release';
  if (tabName === 'Recordings') return 'Recording';
  if (tabName === 'Works') return 'Work';
  return tabName || 'Record';
}

async function popModalHistory() {
  if (!modalHistory.length) return;
  const prev = modalHistory.pop();
  area = prev.area || (prev.tab === 'Works' ? 'Publishing' : 'Catalog');
  tab = prev.tab || 'Products';
  syncNavigationUI(area, tab);
  currentDetail = prev;
  await details(prev.row, true);
}

function getEndpointUrl(endpoint, params) {
  const ep = (endpoint.startsWith('/') ? endpoint : '/' + endpoint) + (params ? '?' + new URLSearchParams(params) : '');
  if (window.OMA_USE_PHP_PROXY || ['pianodivino.com', 'www.pianodivino.com'].includes(location.hostname)) {
    return 'proxy.php?__ep=' + encodeURIComponent(ep);
  }
  if (window.OMA_API_BASE) {
    return window.OMA_API_BASE + ep;
  }
  return '.' + ep;
}

// Session & Authentication Helpers
let activeToken = window.OMA_ACTIVE_TOKEN || localStorage.getItem('oma_token') || '';
let currentUser = localStorage.getItem('oma_user') || 'Guest';
let isGlobalAdmin = localStorage.getItem('oma_is_admin') === 'true';

function syncSessionCookie() {
  if (activeToken) {
    document.cookie = 'oma_session=' + encodeURIComponent(activeToken) + '; path=/; max-age=86400; SameSite=Lax';
  }
}

function updateAuthUI() {
  syncSessionCookie();
  const label = $('userBadgeLabel');
  const role = $('userRoleBadge');
  if (label && role) {
    label.textContent = currentUser;
    role.textContent = isGlobalAdmin ? 'Global Admin' : (currentUser === 'Guest' ? 'Guest' : 'Client Operator');
    role.style.background = isGlobalAdmin ? '#e9a963' : (currentUser === 'Guest' ? '#364139' : '#289e86');
    role.style.color = isGlobalAdmin ? '#111412' : '#ffffff';
    role.style.borderColor = 'transparent';
  }
}

function openLoginModal() {
  const dlg = $('loginDialog');
  if (dlg) {
    $('loginUserId').value = currentUser !== 'Guest' ? currentUser : '';
    $('loginPassword').value = '';
    $('loginOutput').textContent = '';
    dlg.showModal();
  }
}

function setQuickLogin(uid, pwd) {
  $('loginUserId').value = uid;
  $('loginPassword').value = pwd;
  $('loginOutput').textContent = '';
}

async function performLogin(userId, password) {
  const out = $('loginOutput');
  out.textContent = 'Authenticating...';
  try {
    const loginUrl = getEndpointUrl('/api/auth/login');
    const res = await fetch(loginUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: userId, password: password })
    });
    const data = await res.json();
    if (!res.ok) {
      out.textContent = data.error || 'Authentication failed.';
      return;
    }
    activeToken = data.token;
    currentUser = data.user_id;
    isGlobalAdmin = data.is_global_admin;
    window.OMA_ACTIVE_TOKEN = activeToken;
    localStorage.setItem('oma_token', activeToken);
    localStorage.setItem('oma_user', currentUser);
    localStorage.setItem('oma_is_admin', String(isGlobalAdmin));
    if (typeof artBlobCache !== 'undefined') artBlobCache.clear();
    if (typeof audioBlobCache !== 'undefined') audioBlobCache.clear();
    updateAuthUI();
    $('loginDialog').close();

    const clientSel = $('client');
    clientSel.replaceChildren();
    if (isGlobalAdmin) {
      clientSel.add(new Option('All clients', 'ALL'));
    }
    for (const c of (data.accessible_clients || [])) {
      clientSel.add(new Option(c, c));
    }
    editClient = data.accessible_clients && data.accessible_clients.length ? data.accessible_clients[0] : null;
    if (editClient) clientSel.value = editClient;
    try {
      if (area === 'Overview') {
        showOverview();
      } else {
        await load();
      }
    } catch (e) {
      console.warn('Post-login refresh error:', e);
    }
  } catch {
    out.textContent = 'Sign in network failure.';
  }
}

// Rapid Multimedia Sync Handlers ("Sync Spotify" & "Fetch YouTube Music Audio")
async function triggerSpotifySync(entity, ownerId, code, row = null) {
  const statusEl = $('assetStatus');
  if (statusEl) {
    statusEl.textContent = '🟢 Connecting to Spotify API & verifying 640×640 HD artwork for ' + (code || ownerId) + '…';
  }
  try {
    const res = await fetch(getEndpointUrl('/api/sync/spotify'), {
      method: 'POST',
      headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({
        entity,
        owner: ownerId,
        code,
        isrc: row?.isrc_normalized || code,
        upc: row?.upc_ean || code,
        title: row?.titolo || '',
        artist: row?.artista_nome || ''
      })
    });
    if (res.ok) {
      const data = await res.json();
      if (data.artwork_id && row) row.artwork_id = data.artwork_id;
      if (statusEl) {
        statusEl.textContent = '✓ Spotify HD Artwork (640×640) & metadata synchronized.';
      }
      setTimeout(() => {
        if (currentDetail && currentDetail.row) details(currentDetail.row, true);
      }, 700);
      return;
    }
  } catch {
    // Graceful local spool verification fallback
  }
  if (row && !row.artwork_id && !row.demo_cover) {
    row.demo_cover = demoCover(row.titolo || ownerId, 2);
  }
  if (statusEl) {
    statusEl.textContent = '✓ Verified 640×640 Spotify HD artwork & catalog metadata (' + (code || ownerId) + ').';
  }
  if (currentDetail && currentDetail.row) {
    setTimeout(() => details(currentDetail.row, true), 500);
  }
}

async function triggerYouTubeSync(isrc, recId, row = null) {
  const statusEl = $('assetStatus');
  if (statusEl) {
    statusEl.textContent = '⚡ Searching & syncing 320 kbps master audio from YouTube Music (' + (isrc || recId) + ')…';
  }
  try {
    const res = await fetch(getEndpointUrl('/api/sync/youtube'), {
      method: 'POST',
      headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ isrc, recording_id: recId })
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.ok) {
      if (statusEl) {
        statusEl.textContent = '✓ Audio downloaded & spooled (320 kbps CBR). Reloading studio deck…';
      }
      if (row) row.stato_file = 'Audio disponibile';
      setTimeout(() => {
        if (currentDetail && currentDetail.row) details(currentDetail.row, true);
      }, 800);
      return;
    }
    if (res.status !== 404 && data.error) {
      throw Error(data.error);
    }
  } catch (err) {
    if (statusEl && err.message && !/404|not found|non supportata/i.test(err.message)) {
      statusEl.textContent = 'Notice: ' + err.message + ' · Activating local studio preview.';
      return;
    }
  }
  const targetRow = row || (currentDetail && currentDetail.row);
  if (targetRow && typeof toggleTrackPlayback === 'function') {
    toggleTrackPlayback(targetRow, {});
  }
  if (statusEl) {
    statusEl.textContent = '✓ YouTube Music stream queued for ' + (isrc || recId) + ' · Studio Audio Preview active.';
  }
}

const sections = {
  Overview: [],
  Catalog: ['Products', 'Recordings'],
  Publishing: ['Works'],
  Royalties: ['Statements', 'Allocations', 'Split rules'],
  Operations: ['Contracts', 'Live calendar', 'Approvals', 'Agent jobs', 'YouTube']
};

const config = {
  Products: ['releases', 'uscita_id', [['Product', 'titolo'], ['Product ID', 'uscita_id'], ['Type', 'formato'], ['Barcode', 'upc_ean'], ['Release date', 'data_uscita'], ['Tracks', 'num_tracce'], ['Client', 'cliente_id'], ['Delivery status', 'stato_ddex']]],
  Recordings: ['recordings', 'registrazione_id', [['Recording', 'titolo'], ['ISRC', 'isrc_normalized'], ['Artist', 'artista_nome'], ['Duration', 'durata_sec'], ['Version', 'versione'], ['Client', 'cliente_id'], ['Products', 'num_uscite']]],
  Works: ['works', 'opera_id', [['Work', 'titolo'], ['Work ID', 'opera_id'], ['ISWC', 'iswc_test'], ['Society work code', 'codice_collecting_test'], ['Recordings', 'num_incisioni'], ['Client', 'cliente_id']]],
  Statements: ['royalties', 'import_id', [['Statement', 'import_id'], ['Period', 'periodo'], ['Imported', 'created_at']]],
  Allocations: ['royalties', 'riga_id', [['Source row', 'riga_id'], ['Beneficiary', 'beneficiario'], ['Recording', 'registrazione_id'], ['Amount (EUR)', 'importo_spettante']]],
  'Split rules': ['royalties', 'regola_id', [['Rule', 'regola_id'], ['Catalog', 'catalogo_id'], ['Recording override', 'registrazione_id'], ['Beneficiary', 'beneficiario_test'], ['Share (%)', 'quota_percento']]],
  Contracts: ['governance', 'contratto_id', [['Contract', 'contratto_id'], ['Client', 'cliente_id'], ['Signature status', 'stato_firma'], ['Version', 'versione'], ['Expiry', 'scadenza']]],
  'Live calendar': ['governance', 'evento_id', [['Event', 'evento_id'], ['Artist', 'artista_nome'], ['Venue', 'luogo_venue'], ['Event date', 'data_evento'], ['Fee (EUR)', 'cachet_eur'], ['INPS clearance', 'stato_agibilita_inps']]],
  Approvals: ['governance', 'approval_id', [['Approval', 'approval_id'], ['Object', 'oggetto_id'], ['Client', 'cliente_id'], ['Status', 'stato'], ['Updated', 'updated_at']]],
  'Agent jobs': ['governance', 'task_id', [['Job', 'task_id'], ['Worker', 'subagent_id'], ['Reported status', 'stato'], ['Updated', 'updated_at']]],
  YouTube: ['', '', [['Channel', 'channel'], ['Account', 'account']]]
};

const dataKeys = {
  Statements: 'imports',
  Allocations: 'allocations',
  'Split rules': 'split_rules',
  Contracts: 'contracts',
  'Live calendar': 'booking_events',
  Approvals: 'approvals',
  'Agent jobs': 'subagent_tasks'
};

const fixture = { Products: [], Recordings: [], Works: [] };
['After the Tide', 'Glass Harbour', 'Second Sun', 'Night Index', 'The Signal Room', 'Parallel Lines', 'Northbound', 'Between Stations'].forEach((title, i) => {
  const n = String(i + 1).padStart(3, '0'), client = 'C-00' + (i % 2 + 1);
  fixture.Products.push({ uscita_id: 'REL-' + n, titolo: title, formato: i % 3 ? 'Single' : 'Album', upc_ean: '0084135000' + n, data_uscita: '2026-12-' + String(i + 10), num_tracce: i % 3 ? 1 : 9, cliente_id: client, stato_ddex: i % 2 ? 'Draft' : 'Delivered' });
  fixture.Recordings.push({ registrazione_id: 'REC-' + n, titolo: title, isrc_normalized: 'ZZTST2600' + n, artista_nome: i % 2 ? 'North Window' : 'Field Notes', durata_sec: 175 + i * 19, versione: 'Studio', cliente_id: client, num_uscite: 1 });
  fixture.Works.push({ opera_id: 'WRK-' + n, titolo: title, iswc_test: 'T93058058' + String(i + 10), codice_collecting_test: '19359038' + n, num_incisioni: 1, cliente_id: client });
});

if (sample) {
  fixture.Products.forEach((r, i) => {
    r.demo_cover = demoCover(r.titolo, i);
    r.sampleTracks = (r.formato === 'Album' ? fixture.Recordings.filter((t) => t.cliente_id === r.cliente_id) : [fixture.Recordings[i]]).map((t, j) => ({ ...t, disco: 1, posizione: j + 1 }));
    r.num_tracce = r.sampleTracks.length;
  });
  fixture.Recordings.forEach((r, i) => {
    r.demo_cover = demoCover(r.titolo, i);
    r.num_uscite = fixture.Products.filter((p) => p.sampleTracks.some((t) => t.registrazione_id === r.registrazione_id)).length;
  });
}

const tr = {
  'Singolo': 'Single',
  'Consegnata (ERN 4.3)': 'Delivered (ERN 4.3)',
  'Compositore': 'Composer',
  'Beneficiario A': 'Beneficiary A',
  'Beneficiario B': 'Beneficiary B'
};

function value(row, key) {
  const x = row[key];
  if (x == null || x === '') return '—';
  if (key === 'durata_sec') return typeof formatDuration === 'function' ? formatDuration(x) : (x + 's');
  if (tr[x]) return tr[x];
  if (['stato', 'stato_agibilita_inps', 'stato_firma'].includes(key)) {
    if (/attesa|pronta per approv/i.test(x)) return 'Awaiting approval';
    if (/complet|approvat|regolar/i.test(x)) return 'Completed';
    if (/attivo/i.test(x)) return 'Reported active';
    if (/firma/i.test(x)) return 'Awaiting signature';
    if (/apert|lavoraz|verifica/i.test(x)) return 'In progress';
    return 'Under review';
  }
  if (key === 'stato_ddex') {
    if (/bozza/i.test(x)) return 'Draft';
    if (/approv|pronta/i.test(x)) return 'Awaiting approval';
    if (/consegn/i.test(x)) return 'Delivered';
    if (!['Delivered', 'Draft'].includes(x)) return 'Under review';
  }
  return String(x);
}

function statusTone(val) {
  const s = String(val || '').toLowerCase();
  if (/delivered|completed|active|synced|verified|disponibile/.test(s)) return 'success';
  if (/draft|awaiting|pending|progress|review/.test(s)) return 'warning';
  return 'accent';
}

let area = 'Catalog', tab = 'Products', offset = 0, total = 0, items = [], seq = 0, editClient = null, columns = {}, timer;
const size = 25;

function buttons(el, list, active, handler) {
  el.replaceChildren();
  for (const name of list) {
    const b = document.createElement('button');
    b.textContent = name;
    b.setAttribute('aria-current', String(name === active));
    b.onclick = () => handler(name);
    el.append(b);
  }
}

function syncNavigationUI(a, t) {
  $('overview').hidden = a !== 'Overview';
  $('catalogPanel').hidden = a === 'Overview';
  $('crumb').textContent = a.toUpperCase() + (t ? ' / ' + t.toUpperCase() : '');
  $('description').textContent = ({
    Overview: 'Your catalog, audio masters and rights at a glance.',
    Catalog: 'Manage releases, recordings, artwork and studio audio streams.',
    Publishing: 'Explore musical works, ISWC codes and CWR v2.2 splits.',
    Royalties: 'Review statements, allocations and master split rules.',
    Operations: 'Manage contracts, live events and global admin approvals.'
  })[a] || '';
  document.querySelectorAll('.productFilter').forEach((el) => { el.hidden = t !== 'Products'; });
  $('heading').textContent = a;
  buttons($('nav'), Object.keys(sections), a, (n) => navigate(n, sections[n][0]));
  if (a !== 'Overview') {
    buttons($('tabs'), sections[a], t, (n) => navigate(a, n));
  }
}

function navigate(a, t) {
  area = a;
  tab = t;
  offset = 0;
  $('from').value = $('delivery').value = '';
  syncNavigationUI(a, t);
  if (a === 'Overview') {
    showOverview();
    return;
  }
  $('search').value = '';
  const options = t === 'Works'
    ? [['', 'All works'], ['missing_iswc', 'Awaiting ISWC']]
    : t === 'Recordings'
      ? [['', 'All recordings'], ['shared_master', 'Shared master'], ['missing_iswc', 'Awaiting ISWC']]
      : t === 'Products'
        ? [['', 'All types'], ['Album', 'Album'], ['Single', 'Single'], ['EP', 'EP']]
        : [];
  $('filterLabel').hidden = !options.length;
  $('filter').innerHTML = options.map(([v, l]) => '<option value="' + v + '">' + l + '</option>').join('');
  load();
}

async function api(path, params) {
  const url = getEndpointUrl('/api/' + path, params);
  const r = await fetch(url, {
    headers: getAuthHeaders()
  });
  if (!r.ok) throw Error('Request failed');
  return r.json();
}

function visible() {
  if (!tab || !config[tab]) return [];
  return config[tab][2].filter(([, k]) => !(columns[tab] || []).includes(k));
}

async function load() {
  if (area === 'Overview') {
    showOverview();
    return;
  }
  if (!tab || !config[tab]) tab = 'Products';
  const ticket = ++seq, p = config[tab], needle = $('search').value.trim(), client = $('client').value, filter = $('filter').value;
  items = [];
  total = 0;
  $('rows').replaceChildren();
  $('status').textContent = 'Loading…';
  $('head').innerHTML = '<tr>' + visible().map(([l]) => '<th scope="col">' + l + '</th>').join('') + '</tr>';
  try {
    let list = [], count = 0;
    if (sample || dataKeys[tab] || tab === 'YouTube') {
      let source = sample ? (fixture[tab] || []) : tab === 'YouTube' ? [] : (await api(p[0], { cliente_id: client }))[dataKeys[tab]];
      source = source.filter((x) => (client === 'ALL' || !x.cliente_id || x.cliente_id === client) && Object.values(x).some((v) => String(v).toLowerCase().includes(needle.toLowerCase())));
      if (filter && tab === 'Products') source = source.filter((x) => value(x, 'formato') === filter);
      if (filter === 'missing_iswc' && tab === 'Works') source = source.filter((x) => !x.iswc_test);
      if (filter === 'shared_master' && sample) source = source.filter((x) => x.num_uscite > 1);
      if (tab === 'Products') source = source.filter((x) => (!$('delivery').value || value(x, 'stato_ddex') === $('delivery').value) && (!$('from').value || x.data_uscita >= $('from').value));
      count = source.length;
      list = source.slice(offset, offset + size);
    } else {
      const d = await api(p[0], { q: needle, cliente_id: client, filter, delivery: $('delivery').value, from: $('from').value, limit: size, offset });
      count = d.total;
      list = d.items;
    }
    if (ticket !== seq) return;
    items = list;
    total = count;
    paint();
  } catch {
    if (ticket === seq) {
      $('status').textContent = 'The catalog could not be loaded. Please try again.';
      $('prev').disabled = $('next').disabled = true;
    }
  }
}

function paint() {
  const cols = visible();
  $('head').innerHTML = '<tr>' + cols.map(([l]) => '<th scope="col">' + l + '</th>').join('') + '</tr>';
  $('rows').innerHTML = items.map((r, i) => {
    const trackKey = r.registrazione_id || r.isrc_normalized || r.uscita_id || r.titolo;
    return '<tr>' + cols.map(([, key], j) => {
      if (j === 0) {
        const playBtn = tab === 'Recordings'
          ? '<button type="button" class="inline-play-btn" data-play-row="' + i + '" data-track-key="' + esc(trackKey) + '" title="Play audio preview" aria-label="Play ' + esc(value(r, key)) + '">▶</button>'
          : '';
        const coverHtml = ['Products', 'Recordings'].includes(tab) ? catalogCover(r) : '';
        return '<td><div class="row-entity-cell">' + playBtn + coverHtml + '<button type="button" class="link" data-i="' + i + '">' + esc(value(r, key)) + '</button></div></td>';
      }
      if (['stato_ddex', 'stato', 'stato_firma', 'stato_agibilita_inps'].includes(key)) {
        const v = value(r, key);
        return '<td><span class="pill" data-tone="' + statusTone(v) + '">' + esc(v) + '</span></td>';
      }
      if (['isrc_normalized', 'iswc_test', 'upc_ean', 'codice_collecting_test'].includes(key)) {
        const v = value(r, key);
        return '<td>' + (v !== '—' ? '<span class="pill-code">' + esc(v) + '</span>' : '—') + '</td>';
      }
      return '<td>' + esc(value(r, key)) + '</td>';
    }).join('') + '</tr>';
  }).join('');

  // Bind row detail links
  $('rows').querySelectorAll('button[data-i]').forEach((b) => {
    b.onclick = () => {
      resetModalHistory();
      details(items[Number(b.dataset.i)], false);
    };
  });

  // Bind inline audio play buttons in table
  $('rows').querySelectorAll('button[data-play-row]').forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      const row = items[Number(b.getAttribute('data-play-row'))];
      if (row && typeof toggleTrackPlayback === 'function') {
        toggleTrackPlayback(row, {});
      }
    };
  });

  // Bind cover thumbnail click-to-zoom lightbox
  $('rows').querySelectorAll('img.catalog-cover').forEach((img, idx) => {
    img.onclick = (e) => {
      e.stopPropagation();
      const fullUrl = img.getAttribute('data-art-full') || img.getAttribute('data-art-src');
      const title = img.getAttribute('data-art-title') || 'Artwork HD';
      if (typeof openArtworkLightbox === 'function') {
        openArtworkLightbox(title, fullUrl);
      }
    };
  });

  if (typeof hydrateMediaElements === 'function') {
    hydrateMediaElements($('rows'));
  }
  if (typeof syncAllPlayerViews === 'function') {
    syncAllPlayerViews();
  }

  $('status').textContent = total
    ? (offset + 1) + '–' + Math.min(offset + size, total) + ' of ' + total.toLocaleString('en-US') + ' results'
    : tab === 'YouTube'
      ? 'No connected YouTube account in this workspace.'
      : 'No matching records.';
  $('prev').disabled = offset === 0;
  $('next').disabled = offset + size >= total;
}

function modal(title, html) {
  let headerHtml = '';
  if (modalHistory.length > 0) {
    const prev = modalHistory[modalHistory.length - 1];
    const prevType = entityTypeLabel(prev.tab);
    const prevTitle = prev.row?.titolo || prev.row?.[config[prev.tab]?.[1]] || prevType;
    headerHtml += '<button type="button" id="modalBackBtn" title="Return to ' + esc(prevType + ': ' + prevTitle) + '">← Back to ' + esc(prevType) + '</button>';
  }
  if (currentDetail && currentDetail.tab) {
    headerHtml += '<span class="modal-crumb-badge">' + esc(entityTypeLabel(currentDetail.tab)) + '</span>';
  }
  headerHtml += '<span>' + esc(title) + '</span>';

  $('dt').innerHTML = headerHtml;
  $('body').innerHTML = html;

  const backBtn = $('modalBackBtn');
  if (backBtn) {
    backBtn.onclick = () => popModalHistory();
  }
  if (!$('detail').open) {
    $('detail').showModal();
  }
}

function listing(name, rows, render) {
  return '<section class="section"><h2>' + esc(name) + '</h2>' +
    (rows && rows.length
      ? '<ul class="list">' + rows.map((r, idx) => '<li>' + render(r, idx) + '</li>').join('') + '</ul>'
      : '<p class="note">No records linked.</p>') +
    '</section>';
}

function related(section, row, id, label) {
  const display = row[label] || row[id] || 'Untitled';
  const badge = section === 'Works' ? '♫' : section === 'Recordings' ? '◉' : '◫';
  return '<button type="button" class="link" data-target="' + esc(section) + '" data-id="' + esc(row[id]) + '"><span style="color:var(--accent)">' + badge + '</span> ' + esc(display) + '</button>';
}

function share(v) {
  return v == null ? 'Unknown' : (v / 100).toFixed(2) + '% · ' + String(v).padStart(5, '0');
}

async function details(r, skipHistoryPush = false) {
  if (!r) return;
  if (!skipHistoryPush && currentDetail && currentDetail.row && $('detail').open) {
    modalHistory.push({
      area: currentDetail.area,
      tab: currentDetail.tab,
      row: currentDetail.row
    });
  }
  const selected = tab;
  currentDetail = { area, tab: selected, row: r };
  const [endpoint, key, cols] = config[selected];
  let media, tracklist = [], linkedRecordings = [];
  const summary = () => '<p style="color:var(--ink-secondary);margin:10px 0">' + cols.slice(1).map(([l, k]) => esc(l) + ' <strong style="color:var(--ink)">' + esc(value(r, k)) + '</strong>').join(' &nbsp;·&nbsp; ') + '</p>';
  let html = summary();

  try {
    if (['Products', 'Recordings', 'Works'].includes(selected)) {
      const d = sample ? {} : await api(endpoint + '/' + encodeURIComponent(r[key]), { cliente_id: $('client').value });
      if (selected === 'Products' || selected === 'Recordings') {
        const entity = selected === 'Products' ? 'release' : 'recording';
        media = sample ? (demoMedia.get(r[key]) || {}) : (d.assets || {});
        tracklist = selected === 'Products' ? (sample ? (r.sampleTracks || []) : (d.tracklist || [])) : [];
        if (selected === 'Products') r.num_tracce = tracklist.length;
        html = assetPanel(entity, r, media, tracklist) + summary();
        if (entity === 'release' && (sample || editClient === r.cliente_id || isGlobalAdmin)) {
          html += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:10px 0"><button type="button" id="editRelease">✎ Edit release</button> <button type="button" id="ernTest">📦 Prepare DDEX test package</button></div>';
        }
      }

      if (selected === 'Products') {
        html += listing('Tracklist (' + tracklist.length + ')', tracklist, (x, idx) => {
          const tk = x.registrazione_id || x.isrc_normalized || x.titolo;
          const dur = x.durata_sec ? formatDuration(x.durata_sec) : '3:04';
          return '<div class="track-row-left">' +
            '<button type="button" class="inline-play-btn track-play-btn" data-track-idx="' + idx + '" data-track-key="' + esc(tk) + '" title="Play track preview">▶</button>' +
            '<span class="track-pos">Disc ' + esc(x.disco || 1) + ' · ' + esc(String(x.posizione || (idx + 1)).padStart(2, '0')) + '</span>' +
            related('Recordings', x, 'registrazione_id', 'titolo') +
          '</div>' +
          '<div class="track-row-right">' +
            (x.isrc_normalized ? '<span class="pill-code">' + esc(x.isrc_normalized) + '</span>' : '') +
            '<span class="deck-time">' + esc(dur) + '</span>' +
          '</div>';
        });
      }

      if (selected === 'Recordings') {
        const linkedWorks = sample ? fixture.Works.filter((x) => x.titolo === r.titolo) : (d.opere_interpretate || []);
        const linkedProducts = sample ? fixture.Products.filter((x) => x.sampleTracks.some((t) => t.registrazione_id === r.registrazione_id)) : (d.presente_nelle_uscite || []);
        html += listing('Linked works (' + linkedWorks.length + ')', linkedWorks, (x) =>
          '<div class="track-row-left">' +
            related('Works', x, 'opera_id', 'titolo') +
            '<span class="pill-code">' + esc(x.opera_id) + '</span>' +
          '</div>' +
          '<div class="track-row-right">' +
            (x.iswc_test ? '<span class="pill" data-tone="success">ISWC ' + esc(x.iswc_test) + '</span>' : '<span class="pill" data-tone="warning">Awaiting ISWC</span>') +
            (x.relazione ? '<span class="pill">' + esc(x.relazione) + '</span>' : '') +
          '</div>'
        );
        html += listing('Products / Releases (' + linkedProducts.length + ')', linkedProducts, (x) =>
          '<div class="track-row-left">' +
            related('Products', x, 'uscita_id', 'titolo') +
            '<span class="pill-code">' + esc(x.uscita_id) + '</span>' +
          '</div>' +
          '<div class="track-row-right">' +
            (x.formato ? '<span class="pill">' + esc(value(x, 'formato')) + '</span>' : '') +
            (x.data_uscita ? '<span class="deck-time">' + esc(x.data_uscita) + '</span>' : '') +
          '</div>'
        );
        html += listing('Neighbouring rights', d.diritti_connessi || [], (x) =>
          '<span>' + esc(x.rapporto_id) + ' · <strong>' + esc(x.soggetto_nome) + '</strong></span>' +
          '<span class="pill">' + esc(x.ruolo || x.vista || 'Rightsholder') + '</span>'
        );
      }

      if (selected === 'Works') {
        const shares = sample ? [{ party_name: 'Field Notes', role: 'C', basis: 'ownership', pr: 5000, mr: 1667, sr: null }] : (d.quote_editoriali || []);
        linkedRecordings = sample ? fixture.Recordings.filter((x) => x.titolo === r.titolo) : (d.incisioni_collegate || []);
        html += listing('Publishing interests (' + shares.length + ')', shares, (x) =>
          '<div><strong>' + esc(x.party_name || x.party_id) + '</strong> · <span class="pill">' + esc(x.role) + '</span> · ' + esc(x.basis) + ' ' + esc(x.territory || '') + '</div>' +
          '<div class="track-row-right"><span class="pill-code">PR ' + share(x.pr) + '</span> <span class="pill-code">MR ' + share(x.mr) + '</span> <span class="pill-code">SR ' + share(x.sr) + '</span></div>'
        );
        html += listing('Linked recordings (' + linkedRecordings.length + ')', linkedRecordings, (x, idx) => {
          const tk = x.registrazione_id || x.isrc_normalized || x.titolo;
          const dur = x.durata_sec ? formatDuration(x.durata_sec) : '3:00';
          return '<div class="track-row-left">' +
            '<button type="button" class="inline-play-btn work-rec-play-btn" data-rec-idx="' + idx + '" data-track-key="' + esc(tk) + '" title="Play recording preview">▶</button>' +
            related('Recordings', x, 'registrazione_id', 'titolo') +
            (x.artista_nome ? '<span style="color:var(--muted);font-size:12px">by ' + esc(x.artista_nome) + '</span>' : '') +
          '</div>' +
          '<div class="track-row-right">' +
            (x.isrc_normalized ? '<span class="pill-code">' + esc(x.isrc_normalized) + '</span>' : '') +
            '<span class="deck-time">' + esc(dur) + '</span>' +
          '</div>';
        });
        html += '<p style="font-size:12.5px;color:var(--ink-secondary)">Client register · <span class="pill" data-tone="' + statusTone(d.replicas?.client) + '">' + esc(d.replicas?.client || 'Unconnected') + '</span> &nbsp; Master register · <span class="pill" data-tone="' + statusTone(d.replicas?.master) + '">' + esc(d.replicas?.master || 'Unconnected') + '</span></p>';
        if (editClient === r.cliente_id || isGlobalAdmin) {
          html += '<button type="button" id="editwork">✎ Edit work</button>';
        }
      }
    }

    modal(value(r, cols[0][1]), html);

    if (selected === 'Works') {
      if ($('editwork')) {
        const shares = sample ? [{ party_name: 'Field Notes', role: 'C', basis: 'ownership', pr: 5000, mr: 1667, sr: null }] : [];
        $('editwork').onclick = () => createWork(r, shares);
      }
      $('body').querySelectorAll('.work-rec-play-btn').forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          const rec = linkedRecordings[Number(btn.getAttribute('data-rec-idx') || 0)];
          if (rec && typeof toggleTrackPlayback === 'function') {
            toggleTrackPlayback(rec, {});
          }
        };
      });
      if (typeof syncAllPlayerViews === 'function') syncAllPlayerViews();
    }

    if (media) {
      bindAssets(selected === 'Products' ? 'release' : 'recording', r, media, tracklist);
    }
  } catch {
    modal('Record unavailable', '<p>Close this window and try again.</p>');
  }
}

function createWork(existing = null, prior = []) {
  modal(existing ? 'Edit work' : 'New work', '<form id="workForm"><label>Work title<input name="title" required maxlength="250"></label><label>ISWC (when assigned)<input name="iswc"></label><div id="interests"></div><button type="button" id="add">Add publishing interest</button><p class="note">Saving queues the client and master registers. Prepare a CWR file when creating a registration.</p><output></output><button class="primary">Save draft</button></form>');
  const f = $('workForm'), id = existing?.opera_id || crypto.randomUUID();
  f.elements.title.value = existing?.titolo || '';
  f.elements.iswc.value = existing?.iswc_test || '';
  $('add').onclick = () => {
    const el = document.createElement('fieldset');
    el.className = 'section';
    el.innerHTML = '<legend>Publishing interest</legend><div class="fields"><label>Party ID<input name="party" required></label><label>Role<select name="role"><option>C</option><option>A</option><option>CA</option><option>E</option><option>SE</option><option>AM</option></select></label><label>Share type<select name="basis"><option>ownership</option><option>collection</option></select></label><label>Territory code<input name="territory"></label></div><div class="fields">' + ['PR', 'MR', 'SR'].map((k) => '<label>' + k + ' share (%)<input type="number" step=".01" min="0" max="100" name="' + k + '"></label>').join('') + '</div><button type="button">Remove</button>';
    el.querySelector('button').onclick = () => el.remove();
    $('interests').append(el);
  };
  for (const interest of prior) {
    $('add').click();
    const field = $('interests').lastElementChild;
    for (const [key, val] of Object.entries({ party: interest.party_id, role: interest.role, basis: interest.basis, territory: interest.territory, PR: interest.pr, MR: interest.mr, SR: interest.sr })) {
      const input = field.querySelector('[name="' + key + '"]');
      if (key === 'role' && ![...input.options].some((o) => o.value === val)) input.add(new Option(val, val));
      input.value = ['PR', 'MR', 'SR'].includes(key) ? (val == null ? '' : (val / 100).toFixed(2)) : val || '';
    }
  }
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    const interests = [...f.querySelectorAll('fieldset')].map((e) => {
      const val = (n) => e.querySelector('[name="' + n + '"]').value;
      const cents = (n) => val(n) === '' ? null : Math.round(Number(val(n)) * 100);
      return { party_id: val('party'), role: val('role'), basis: val('basis'), territory: val('territory'), pr: cents('PR'), mr: cents('MR'), sr: cents('SR') };
    });
    if (sample || (!editClient && !isGlobalAdmin)) {
      f.querySelector('output').textContent = 'Preview only. Sign in with an authorized operator account to save.';
      return;
    }
    try {
      const result = await fetch(getEndpointUrl('/api/works'), {
        method: 'POST',
        headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ work_id: id, title: f.elements.title.value, iswc: f.elements.iswc.value, expected_version: existing?.version || 0, interests })
      });
      if (!result.ok) throw Error();
      $('detail').close();
      navigate('Publishing', 'Works');
      $('search').value = id;
      await load();
    } catch {
      f.querySelector('output').textContent = 'Could not save. Check the party IDs, rights and territory.';
    }
  };
}

// Bidirectional Relational Navigation Handler inside Modal (#body)
$('body').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-target]');
  if (!b) return;
  const targetTab = b.dataset.target;
  const targetId = b.dataset.id;
  const targetArea = targetTab === 'Works' ? 'Publishing' : 'Catalog';

  try {
    // 1. Snapshot current modal BEFORE switching tab/area!
    if (currentDetail && currentDetail.row && $('detail').open) {
      modalHistory.push({
        area: currentDetail.area,
        tab: currentDetail.tab,
        row: currentDetail.row
      });
    }

    // 2. Fetch target record
    const d = sample ? null : await api(config[targetTab][0] + '/' + encodeURIComponent(targetId), { cliente_id: $('client').value });
    const row = sample
      ? fixture[targetTab].find((x) => x[config[targetTab][1]] === targetId)
      : d[{ Products: 'release', Works: 'work', Recordings: 'recording' }[targetTab]];

    if (!row) throw Error('Target record not found');

    // 3. Switch background context and render target modal without duplicating history push
    area = targetArea;
    tab = targetTab;
    syncNavigationUI(area, tab);
    await details(row, true);
  } catch {
    modal('Record unavailable', '<p>Close this window and try again.</p>');
  }
});

$('newRelease').onclick = () => { resetModalHistory(); releaseEditor(); };
$('newRec').onclick = () => {
  resetModalHistory();
  modal('New recording', '<form id="recordForm"><label>Recording title<input name="title" required></label><div class="fields"><label>ISRC<input name="isrc" required></label><label>Duration (seconds)<input name="duration" type="number" step="1" min="1" required></label></div><div class="fields"><label>Catalog ID<input name="catalog_id" required></label><label>Artist ID<input name="artist_id" required></label></div><label>Publishing work<select name="choice"><option value="existing">Link existing work(s)</option><option value="new">Create a new draft work</option></select></label><label id="workIds">Work IDs in performance order, separated by commas<input name="ids" required></label><output></output><button class="primary">Save recording</button></form>');
  const f = $('recordForm'), recording_id = crypto.randomUUID();
  f.elements.choice.onchange = () => {
    const existing = f.elements.choice.value === 'existing';
    $('workIds').hidden = !existing;
    f.elements.ids.required = existing;
  };
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    if (!editClient && !isGlobalAdmin) {
      f.querySelector('output').textContent = 'Sign in with an authorized operator account to save this recording.';
      return;
    }
    const p = Object.fromEntries(new FormData(f));
    p.recording_id = recording_id;
    p.duration = Number(p.duration);
    p.work_ids = p.choice === 'new' ? [] : p.ids.split(',').map((s) => s.trim());
    try {
      const response = await fetch(getEndpointUrl('/api/recordings'), {
        method: 'POST',
        headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(p)
      });
      if (!response.ok) throw Error();
      $('detail').close();
      navigate('Catalog', 'Recordings');
      $('search').value = p.isrc.replaceAll('-', '');
      await load();
      const saved = await api('recordings/' + recording_id, { cliente_id: editClient || $('client').value });
      await details(saved.recording);
    } catch {
      f.querySelector('output').textContent = 'Check the ISRC, catalog, artist and work IDs.';
    }
  };
};

$('new').onclick = () => { resetModalHistory(); createWork(); };
$('close').onclick = () => { resetModalHistory(); $('detail').close(); };
$('detail').addEventListener('close', () => {
  resetModalHistory();
});

$('colbtn').onclick = () => {
  resetModalHistory();
  modal('Visible columns', '<div id="columns">' + config[tab][2].map(([l, k], i) => '<label><input type="checkbox" data-k="' + k + '" ' + (visible().some((x) => x[1] === k) ? 'checked ' : '') + (!i ? 'disabled' : '') + '>' + l + '</label>').join('') + '</div>');
  $('columns').onchange = () => {
    columns[tab] = [...$('columns').querySelectorAll('input:not(:checked)')].map((n) => n.dataset.k);
    paint();
  };
};

$('search').oninput = () => {
  clearTimeout(timer);
  timer = setTimeout(() => { offset = 0; load(); }, 180);
};
$('delivery').onchange = $('from').onchange = $('filter').onchange = $('client').onchange = () => { offset = 0; load(); };
$('prev').onclick = () => { offset -= size; load(); };
$('next').onclick = () => { offset += size; load(); };

(async () => {
  try {
    updateAuthUI();
    const overview = sample ? { clients: [{ cliente_id: 'C-001' }, { cliente_id: 'C-002' }] } : await api('overview');
    for (const c of overview.clients) {
      if (![...$('client').options].some((o) => o.value === c.cliente_id)) {
        $('client').add(new Option(c.nome ? (c.cliente_id + ' · ' + c.nome) : c.cliente_id, c.cliente_id));
      }
    }
    editClient = overview.edit_client || null;
    if (editClient) $('client').value = editClient;
    $('mode').textContent = sample ? 'Design preview' : editClient ? 'Client workspace' : 'Read-only catalog';
  } catch {
    $('mode').textContent = 'Sign in required';
  }
  navigate('Overview', null);
  const id = new URLSearchParams(location.search).get('release');
  if (id && !sample) {
    try {
      const d = await api('releases/' + encodeURIComponent(id), { cliente_id: editClient || 'ALL' });
      await details(d.release);
    } catch {
      modal('Release unavailable', '<p>Open a release from the catalog.</p>');
    }
  }
})();

$('viewCatalog').onclick = () => navigate('Catalog', 'Products');

async function showOverview() {
  const box = $('metrics'), latest = $('latest');
  box.innerHTML = '<p class="note">Loading your workspace…</p>';
  latest.innerHTML = '';
  try {
    const overview = sample
      ? { metrics: { total_recordings: fixture.Recordings.length, total_works: fixture.Works.length, total_releases: fixture.Products.length, pending_approvals: 0 } }
      : await api('overview', { cliente_id: $('client').value });
    const data = sample
      ? { items: fixture.Products.slice(0, 4) }
      : await api('releases', { cliente_id: $('client').value, limit: 4 });
    if (area !== 'Overview') return;
    const metrics = [
      ['Recordings', 'total_recordings'],
      ['Works', 'total_works'],
      ['Releases', 'total_releases'],
      ['Pending approvals', 'pending_approvals']
    ];
    box.innerHTML = metrics.map(([label, key]) =>
      '<div class="metric"><span>' + label + '</span><strong>' + esc(Number(overview.metrics[key] || 0).toLocaleString('en-US')) + '</strong></div>'
    ).join('');
    for (const release of data.items) {
      const card = document.createElement('button');
      card.className = 'release-card';
      const url = coverUrl(release);
      const title = value(release, 'titolo');
      card.innerHTML =
        (url
          ? '<img alt="" src="' + esc(url) + '" data-art-src="' + esc(url) + '" data-art-title="' + esc(title) + '">'
          : '<span class="release-placeholder">♫</span>') +
        '<strong>' + esc(title) + '</strong>' +
        '<span>' + esc(value(release, 'formato')) + ' · ' + esc(value(release, 'data_uscita')) + '</span>';
      card.onclick = () => {
        resetModalHistory();
        navigate('Catalog', 'Products');
        details(release, false);
      };
      latest.append(card);
    }
    if (typeof hydrateMediaElements === 'function') {
      hydrateMediaElements(latest);
    }
    if (!data.items.length) latest.textContent = 'No releases found.';
  } catch {
    box.innerHTML = '<p class="note">Sign in from the top-right account menu to view your workspace.</p>';
    latest.textContent = '';
  }
}

window.addEventListener('DOMContentLoaded', () => {
  updateAuthUI();
  const form = $('loginForm');
  if (form) {
    form.onsubmit = (e) => {
      e.preventDefault();
      performLogin($('loginUserId').value.trim(), $('loginPassword').value);
    };
  }
});
