'use strict';

// Self-heal stale edge-cached HTML shells (e.g. aruba-proxy serving legacy pre-brand index.html)
if (location.protocol !== 'file:' && (!document.getElementById('omaBrandLanding') || !document.getElementById('inspectorDrawer'))) {
  try {
    const _u = new URL(location.href);
    if (!_u.pathname.endsWith('/index.php')) {
      _u.pathname = _u.pathname.replace(/\/(?:index\.html)?$/, '/') + 'index.php';
      location.replace(_u.toString());
    }
  } catch {}
}

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const sample = location.protocol === 'file:';

// Bidirectional Modal Navigation Stack
let modalHistory = [];
let currentDetail = null;
let cachedAgreementForms = null;
let lastRoyaltiesData = null;

function resetModalHistory() {
  modalHistory = [];
  currentDetail = null;
}

function entityTypeLabel(tabName) {
  const map = {
    Products: 'Release',
    Recordings: 'Recording',
    Subjects: 'Subject',
    Works: 'Work',
    'Issued revisions': 'ZAV Package',
    'Contracts (7 forms)': 'Agreement',
    'Territorial grants': 'Right Grant',
    'NFT attestations': 'ERC-5192 Token',
    'Neutral rooms': 'Dispute Room',
    'Ledger adjustments': 'Ledger Adjustment',
    Approvals: 'Admin Approval'
  };
  return map[tabName] || tabName || 'Record';
}

async function popModalHistory() {
  if (!modalHistory.length) return;
  const prev = modalHistory.pop();
  area = prev.area || 'Catalog';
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
let activeSubject = localStorage.getItem('oma_subject') || '';
let userRepresentations = [];

async function refreshRepresentations(preferredClient) {
  const wrap = $('subjectSelectorWrap');
  const sel = $('actingSubject');
  if (!activeToken || sample) {
    userRepresentations = [];
    activeSubject = '';
    if (sel) sel.replaceChildren();
    if (wrap) wrap.hidden = true;
    return [];
  }
  try {
    const clientParam = preferredClient && preferredClient !== 'ALL' ? { cliente_id: preferredClient } : {};
    const data = await api('zav/identity/representations', clientParam);
    userRepresentations = data.representations || [];
    if (sel) {
      sel.replaceChildren();
      if (!userRepresentations.length) {
        activeSubject = '';
        localStorage.removeItem('oma_subject');
        if (wrap) wrap.hidden = true;
      } else {
        for (const rep of userRepresentations) {
          const label = rep.soggetto_id + ' · ' + (rep.subject_name || rep.soggetto_id) + ' (' + rep.access_scope + (rep.premium ? ' · Premium' : '') + ')';
          sel.add(new Option(label, rep.soggetto_id));
        }
        if (activeSubject && userRepresentations.some((r) => r.soggetto_id === activeSubject)) {
          sel.value = activeSubject;
        } else {
          activeSubject = userRepresentations[0].soggetto_id;
          sel.value = activeSubject;
        }
        localStorage.setItem('oma_subject', activeSubject);
        if (wrap) wrap.hidden = false;
      }
    }
    return userRepresentations;
  } catch {
    if (wrap) wrap.hidden = true;
    return [];
  }
}

function syncSessionCookie() {
  if (activeToken) {
    document.cookie = 'oma_session=' + encodeURIComponent(activeToken) + '; path=/; max-age=86400; SameSite=Lax';
  }
}

function updateSessionTelemetryUI() {
  const pill = $('sessionStatePill');
  const uVal = $('sessionUserVal');
  const tVal = $('sessionTenantVal');
  const rVal = $('sessionRepsVal');
  const tenantPill = $('activeTenantPill');
  const clientSel = $('client');
  const selectedLabel = (clientSel && clientSel.selectedOptions && clientSel.selectedOptions[0])
    ? clientSel.selectedOptions[0].textContent
    : (editClient || '—');

  if (uVal) uVal.textContent = currentUser || 'Guest';
  if (tVal) tVal.textContent = activeToken ? selectedLabel : '—';
  if (rVal) rVal.textContent = String(userRepresentations.length || 0);
  if (pill) {
    if (activeToken && currentUser !== 'Guest') {
      pill.textContent = isGlobalAdmin ? 'Global Admin · Active' : 'Active Session';
      pill.setAttribute('data-tone', 'success');
    } else {
      pill.textContent = 'Guest · Signed Out';
      pill.setAttribute('data-tone', 'warning');
    }
  }
  if (tenantPill) {
    if (activeToken && selectedLabel && selectedLabel !== 'All clients' && selectedLabel !== '—') {
      tenantPill.textContent = selectedLabel;
      tenantPill.hidden = false;
    } else {
      tenantPill.hidden = true;
    }
  }
}

function applyTheme(theme) {
  const mode = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', mode);
  try { localStorage.setItem('oma_brand_theme', mode); } catch {}
  const bLight = $('themeLightBtn');
  const bDark = $('themeDarkBtn');
  if (bLight) bLight.classList.toggle('active', mode === 'light');
  if (bDark) bDark.classList.toggle('active', mode === 'dark');
  const sbLogo = $('sidebarBrandLogo');
  if (sbLogo) sbLogo.src = mode === 'dark' ? 'assets/brand/OMA_Mono_White.svg' : 'assets/brand/OMA_Primary.svg';
}

function initThemeSwitcher() {
  const cur = document.documentElement.getAttribute('data-theme') || 'light';
  applyTheme(cur);
  const bLight = $('themeLightBtn');
  const bDark = $('themeDarkBtn');
  if (bLight) bLight.onclick = () => applyTheme('light');
  if (bDark) bDark.onclick = () => applyTheme('dark');
  const mBtn = $('landingMotionToggle');
  const mVid = $('landingMotionVideo');
  const mImg = $('landingStaticLogo');
  if (mBtn && mVid && mImg) {
    mBtn.onclick = () => {
      if (mVid.hidden) {
        mImg.hidden = true;
        mVid.hidden = false;
        mVid.currentTime = 0;
        mVid.play().catch(() => {});
      } else {
        mVid.pause();
        mVid.hidden = true;
        mImg.hidden = false;
      }
    };
    mVid.onended = () => {
      mVid.hidden = true;
      mImg.hidden = false;
    };
  }
}

function syncBrandLandingVisibility() {
  const landing = $('omaBrandLanding');
  const shell = $('omaAppShell');
  const backBtn = $('backToLandingBtn');
  const isGuest = !activeToken && !sample;
  const showLanding = isGuest && area === 'Overview';
  if (landing) landing.hidden = !showLanding;
  if (shell) shell.hidden = showLanding;
  if (backBtn) backBtn.hidden = !(isGuest && !showLanding);
}

let pendingLandingTarget = null;

function openLoginForTarget(targetArea, targetTab) {
  pendingLandingTarget = { area: targetArea || 'Overview', tab: targetTab || null };
  openLoginModal();
}
window.openLoginForTarget = openLoginForTarget;

function openGuestDecoderFromLanding() {
  navigate('ZAV Packages', 'Workstation decoder');
}
window.openGuestDecoderFromLanding = openGuestDecoderFromLanding;

let sessionExpiredPrompted = false;
let lastKnownEmail = localStorage.getItem('oma_last_email') || localStorage.getItem('oma_user') || '';

function handleSessionExpired(notice) {
  const hadToken = Boolean(activeToken);
  if (currentUser && currentUser !== 'Guest') {
    lastKnownEmail = currentUser;
    try { localStorage.setItem('oma_last_email', lastKnownEmail); } catch {}
  }
  activeToken = '';
  currentUser = 'Guest';
  isGlobalAdmin = false;
  activeSubject = '';
  userRepresentations = [];
  editClient = null;
  window.OMA_ACTIVE_TOKEN = '';
  localStorage.removeItem('oma_token');
  localStorage.removeItem('oma_user');
  localStorage.removeItem('oma_is_admin');
  localStorage.removeItem('oma_subject');
  document.cookie = 'oma_session=; path=/; max-age=0; SameSite=Lax';
  const subjWrap = $('subjectSelectorWrap');
  if (subjWrap) subjWrap.hidden = true;
  const subjSel = $('actingSubject');
  if (subjSel) subjSel.replaceChildren();
  const modeEl = $('mode');
  if (modeEl) modeEl.textContent = 'Sign in required';
  updateAuthUI();
  if (hadToken && !sessionExpiredPrompted) {
    sessionExpiredPrompted = true;
    if (area && area !== 'Overview') {
      pendingLandingTarget = { area, tab };
    }
    openLoginModal(notice || 'Your session expired. Please sign in again.');
  }
}

function updateAuthUI() {
  syncSessionCookie();
  const isSignedIn = Boolean(activeToken && currentUser !== 'Guest');
  const label = $('userBadgeLabel');
  const role = $('userRoleBadge');
  const menuBtn = $('userMenu');
  if (menuBtn) menuBtn.setAttribute('data-auth', isSignedIn ? 'ok' : 'guest');
  if (label && role) {
    label.textContent = isSignedIn ? currentUser : 'Sign In';
    role.textContent = isSignedIn ? (isGlobalAdmin ? 'Admin' : 'Operator') : 'Guest';
    role.setAttribute('data-tone', isSignedIn ? 'accent' : 'neutral');
  }
  updateSessionTelemetryUI();
  syncBrandLandingVisibility();
}

function openLoginModal(notice) {
  const dlg = $('loginDialog');
  if (dlg) {
    const isSignedIn = Boolean(activeToken && currentUser !== 'Guest');
    $('loginUserId').value = isSignedIn ? currentUser : (lastKnownEmail && lastKnownEmail !== 'Guest' ? lastKnownEmail : '');
    $('loginPassword').value = '';
    $('loginOutput').textContent = typeof notice === 'string' ? notice : '';
    const signOutBtn = $('signOutBtn');
    if (signOutBtn) {
      signOutBtn.hidden = !isSignedIn;
    }
    const submitBtn = $('loginSubmitBtn');
    if (submitBtn) {
      submitBtn.textContent = isSignedIn ? 'Switch Account' : 'Sign In';
      submitBtn.className = isSignedIn ? '' : 'primary';
    }
    updateSessionTelemetryUI();
    if (!dlg.open) dlg.showModal();
  }
}

function performLogout() {
  activeToken = '';
  currentUser = 'Guest';
  isGlobalAdmin = false;
  activeSubject = '';
  userRepresentations = [];
  editClient = null;
  window.OMA_ACTIVE_TOKEN = '';
  localStorage.removeItem('oma_token');
  localStorage.removeItem('oma_user');
  localStorage.removeItem('oma_is_admin');
  localStorage.removeItem('oma_subject');
  const subjWrap = $('subjectSelectorWrap');
  if (subjWrap) subjWrap.hidden = true;
  const subjSel = $('actingSubject');
  if (subjSel) subjSel.replaceChildren();
  document.cookie = 'oma_session=; path=/; max-age=0; SameSite=Lax';
  clearSessionMedia();
  updateAuthUI();
  const signOutBtn = $('signOutBtn');
  if (signOutBtn) signOutBtn.hidden = true;
  const dlg = $('loginDialog');
  if (dlg && dlg.open) dlg.close();
  const clientSel = $('client');
  if (clientSel) {
    clientSel.replaceChildren(new Option('All clients', 'ALL'));
  }
  $('mode').textContent = 'Sign in required';
  navigate('Overview', null);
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
    sessionExpiredPrompted = false;
    lastKnownEmail = currentUser;
    window.OMA_ACTIVE_TOKEN = activeToken;
    localStorage.setItem('oma_token', activeToken);
    localStorage.setItem('oma_user', currentUser);
    localStorage.setItem('oma_last_email', currentUser);
    localStorage.setItem('oma_is_admin', String(isGlobalAdmin));
    clearSessionMedia();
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

    // Load verified subject representations (also discovers tenant for external partners without general client_access!)
    const allReps = await refreshRepresentations(null);
    if (!editClient && allReps.length) {
      const repClients = [...new Set(allReps.map((r) => r.cliente_id))];
      for (const rc of repClients) {
        if (![...clientSel.options].some((o) => o.value === rc)) {
          clientSel.add(new Option(rc + ' · Scoped Partner', rc));
        }
      }
      editClient = repClients[0];
      clientSel.value = editClient;
      await refreshRepresentations(editClient);
    } else if (editClient) {
      await refreshRepresentations(editClient);
    }
    $('mode').textContent = isGlobalAdmin ? 'Global Admin' : (editClient ? ('Tenant · ' + editClient) : 'Client workspace');

    try {
      const ov = await api('overview', { cliente_id: $('client').value });
      clientSel.replaceChildren();
      const ovClients = ov.clients || [];
      if (isGlobalAdmin && ovClients.length > 1) clientSel.add(new Option('All clients', 'ALL'));
      for (const c of ovClients) {
        if (isGlobalAdmin || (data.accessible_clients || []).includes(c.cliente_id)) {
          clientSel.add(new Option(c.nome ? (c.cliente_id + ' · ' + c.nome) : c.cliente_id, c.cliente_id));
        }
      }
      if (!editClient && ovClients.length === 1) {
        editClient = ovClients[0].cliente_id;
      }
      if (editClient && [...clientSel.options].some((o) => o.value === editClient)) {
        clientSel.value = editClient;
      }
    } catch {}
    updateSessionTelemetryUI();
    syncBrandLandingVisibility();

    if (pendingLandingTarget) {
      const target = pendingLandingTarget;
      pendingLandingTarget = null;
      navigate(target.area, target.tab);
    } else if (area === 'Overview') {
      showOverview();
    } else {
      await load();
    }
  } catch {
    out.textContent = 'Sign in network failure.';
  }
}

/* ==========================================================================
   Canonical 8-Section Structure Aligned 1:1 with Backend & ZAV Architecture
   ========================================================================== */
const sections = {
  Overview: [],
  Catalog: ['Recordings', 'Products', 'Playlists', 'Subjects', 'Reconciliation'],
  Publishing: ['Works'],
  'ZAV Packages': ['Issued revisions', 'Workstation decoder'],
  Agreements: ['Contracts (7 forms)', 'Territorial grants', 'Territorial map', 'NFT attestations'],
  Disputes: ['Neutral rooms', 'Ledger adjustments'],
  Royalties: ['Statements', 'Allocations', 'Beneficiaries', 'Split rules'],
  Operations: ['Approvals', 'Legacy contracts', 'Live calendar', 'Agent jobs', 'YouTube']
};

const config = {
  Recordings: ['recordings', 'registrazione_id', [['Recording', 'titolo'], ['Artist', 'artista_nome'], ['ISRC', 'isrc_normalized'], ['Duration', 'durata_sec'], ['Label', 'etichetta'], ['Year', 'anno'], ['Products', 'num_uscite']]],
  Products: ['releases', 'uscita_id', [['Product', 'titolo'], ['Product ID', 'uscita_id'], ['Type', 'formato'], ['Barcode', 'upc_ean'], ['Release date', 'data_uscita'], ['Tracks', 'num_tracce'], ['Client', 'cliente_id'], ['Delivery status', 'stato_ddex']]],
  Playlists: ['zav/playlists', 'playlist_id', [['Playlist', 'title'], ['Purpose', 'purpose'], ['Tracks', 'track_count'], ['Duration', 'total_duration_sec']]],
  Subjects: ['subjects', 'soggetto_id', [['Subject / Party', 'nome_fittizio'], ['Subject ID', 'soggetto_id'], ['IPI Code', 'ipi_code'], ['Enabled roles', 'ruoli_abilitati'], ['Client', 'cliente_id']]],
  Reconciliation: ['zav/reviews', 'review_id', [['Review ID', 'review_id'], ['Category', 'category'], ['Artist', 'artist'], ['Decision', 'decision']]],
  Works: ['works', 'opera_id', [['Work', 'titolo'], ['ISWC', 'iswc_test'], ['CWR Splits (%)', 'cwr_splits_pct'], ['Society code', 'codice_collecting_test'], ['Recordings', 'num_incisioni']]],
  'Issued revisions': ['zav/packages', 'package_id', [['Package ID', 'package_id'], ['Rev', 'revision'], ['Profile', 'profile'], ['Recipient', 'recipient'], ['State', 'state'], ['Size (bytes)', 'byte_size'], ['Package SHA-256', 'package_sha256'], ['Client', 'cliente_id'], ['Issued at', 'created_at']]],
  'Workstation decoder': ['', '', [['Field', 'field'], ['Value', 'val']]],
  'Contracts (7 forms)': ['zav/agreements', 'agreement_id', [['Agreement ID', 'agreement_id'], ['Ver', 'version'], ['Form', 'agreement_type'], ['Initiator', 'initiator_name'], ['Partner', 'partner_name'], ['Status', 'status'], ['Effective from', 'effective_from'], ['Effective to', 'effective_to'], ['Client', 'cliente_id']]],
  'Territorial grants': ['zav/agreements', 'grant_id', [['Grant ID', 'grant_id'], ['Agreement', 'agreement_id'], ['Object', 'object_id'], ['Right type', 'right_type'], ['Grantee', 'grantee_name'], ['Territories', 'territories_included'], ['Share (%)', 'share_percent'], ['Status', 'right_status'], ['Valid from', 'valid_from']]],
  'Territorial map': ['zav/territories', 'territory', [['Territory', 'territory'], ['Status', 'status_label'], ['Grantee', 'grantee_name'], ['Agreement', 'agreement_id'], ['Object', 'object_id'], ['Share (%)', 'share_percent'], ['Valid window', 'window']]],
  'NFT attestations': ['zav/agreements', 'attestation_id', [['Attestation ID', 'attestation_id'], ['Agreement', 'agreement_id'], ['Ver', 'agreement_version'], ['Token ID', 'token_id'], ['Chain', 'chain_id'], ['Owner wallet', 'owner_wallet'], ['Commitment SHA-256', 'commitment_hash'], ['Status', 'status']]],
  'Neutral rooms': ['zav/disputes', 'case_id', [['Case ID', 'case_id'], ['Object', 'object_id'], ['Right', 'right_type'], ['Contested (%)', 'disputed_share'], ['Catalog active (%)', 'unfrozen_catalog_share'], ['Proposal ver', 'current_proposal_version'], ['Status', 'status'], ['Client', 'cliente_id']]],
  'Ledger adjustments': ['zav/disputes', 'instruction_id', [['Instruction ID', 'instruction_id'], ['Case ID', 'case_id'], ['Object', 'object_id'], ['Territory', 'territory'], ['Retroactive from', 'retroactive_from'], ['Status', 'status'], ['Client', 'cliente_id']]],
  Statements: ['royalties', 'import_id', [['Statement batch', 'import_id'], ['Provider', 'fornitore'], ['Period', 'periodo'], ['Status', 'stato'], ['File SHA-256', 'file_hash'], ['Imported', 'created_at']]],
  Allocations: ['royalties', 'riga_id', [['Source line', 'riga_id'], ['Beneficiary', 'beneficiario'], ['Recording', 'registrazione_id'], ['ISRC', 'isrc_test'], ['Rule', 'tipo_regola'], ['Share (%)', 'quota_percento'], ['Amount (EUR)', 'importo_spettante']]],
  Beneficiaries: ['royalties', 'beneficiario', [['Beneficiary', 'beneficiario'], ['Total accrued (EUR)', 'totale_eur'], ['Currency', 'valuta'], ['Allocated lines', 'lines_count']]],
  'Split rules': ['royalties', 'regola_id', [['Rule', 'regola_id'], ['Catalog', 'catalogo_id'], ['Recording override', 'registrazione_id'], ['Beneficiary', 'beneficiario_test'], ['Share (%)', 'quota_percento']]],
  Approvals: ['governance', 'approval_id', [['Approval ID', 'approval_id'], ['Module', 'modulo'], ['Object', 'oggetto_id'], ['Client', 'cliente_id'], ['Status', 'stato'], ['Approved by', 'approvato_da'], ['Updated', 'updated_at']]],
  'Legacy contracts': ['governance', 'contratto_id', [['Contract', 'contratto_id'], ['Client', 'cliente_id'], ['Signature status', 'stato_firma'], ['Version', 'versione'], ['Expiry', 'scadenza']]],
  'Live calendar': ['governance', 'evento_id', [['Event', 'evento_id'], ['Artist', 'artista_nome'], ['Venue', 'luogo_venue'], ['Event date', 'data_evento'], ['Fee (EUR)', 'cachet_eur'], ['INPS clearance', 'stato_agibilita_inps']]],
  'Agent jobs': ['governance', 'task_id', [['Job', 'task_id'], ['Worker', 'subagent_id'], ['Reported status', 'stato'], ['Updated', 'updated_at']]],
  YouTube: ['youtube', 'channel_id', [['Channel ID', 'channel_id'], ['Account Ref', 'account_ref'], ['Client', 'cliente_id']]]
};

const dataKeys = {
  'Issued revisions': 'items',
  'Contracts (7 forms)': 'agreements',
  'Territorial grants': 'right_grants',
  'NFT attestations': 'attestations',
  'Neutral rooms': 'cases',
  'Ledger adjustments': 'adjustments',
  Statements: 'imports',
  Allocations: 'allocations',
  Beneficiaries: 'beneficiary_statements',
  'Split rules': 'split_rules',
  Approvals: 'approvals',
  'Legacy contracts': 'contracts',
  'Live calendar': 'booking_events',
  'Agent jobs': 'subagent_tasks',
  YouTube: 'channels'
};

const fixture = { Products: [], Recordings: [], Works: [], Subjects: [] };
['After the Tide', 'Glass Harbour', 'Second Sun', 'Night Index', 'The Signal Room', 'Parallel Lines', 'Northbound', 'Between Stations'].forEach((title, i) => {
  const n = String(i + 1).padStart(3, '0'), client = 'C-00' + (i % 2 + 1);
  fixture.Products.push({ uscita_id: 'REL-' + n, titolo: title, formato: i % 3 ? 'Single' : 'Album', upc_ean: '0084135000' + n, data_uscita: '2026-12-' + String(i + 10), num_tracce: i % 3 ? 1 : 9, cliente_id: client, stato_ddex: i % 2 ? 'Draft' : 'Delivered' });
  fixture.Recordings.push({ registrazione_id: 'REC-' + n, titolo: title, isrc_normalized: 'ZZTST2600' + n, artista_nome: i % 2 ? 'North Window' : 'Field Notes', durata_sec: 175 + i * 19, versione: 'Studio', cliente_id: client, num_uscite: 1 });
  fixture.Works.push({ opera_id: 'WRK-' + n, titolo: title, iswc_test: 'T93058058' + String(i + 10), codice_collecting_test: '19359038' + n, num_incisioni: 1, cliente_id: client });
  fixture.Subjects.push({ soggetto_id: 'SUB-' + n, nome_fittizio: i % 2 ? 'North Window' : 'Field Notes', ipi_code: '00123456' + n, ruoli_abilitati: 'Author,Performer', cliente_id: client });
});

const tr = {
  'Singolo': 'Single',
  'Consegnata (ERN 4.3)': 'Delivered (ERN 4.3)',
  'Compositore': 'Composer',
  'Beneficiario A': 'Beneficiary A',
  'Beneficiario B': 'Beneficiary B'
};

function value(row, key) {
  let x = row ? row[key] : null;
  if (key === 'initiator_name' && !x) x = row?.initiator_id;
  if (key === 'partner_name' && !x) x = row?.partner_id;
  if (key === 'grantee_name' && !x) x = row?.grantee_id;
  if (key === 'lines_count' && row?.righe) x = row.righe.length;
  if (x == null || x === '') return '—';
  if (key === 'durata_sec') return typeof formatDuration === 'function' ? formatDuration(x) : (x + 's');
  if (['package_sha256', 'file_hash', 'commitment_hash'].includes(key) && String(x).length > 18) {
    return String(x).slice(0, 14) + '…';
  }
  if (['importo_spettante', 'totale_eur', 'cachet_eur'].includes(key) && !isNaN(Number(x))) {
    return Number(x).toFixed(2);
  }
  if (tr[x]) return tr[x];
  if (['stato', 'stato_agibilita_inps', 'stato_firma'].includes(key)) {
    if (/respint/i.test(x)) return 'Rejected';
    if (/attesa|pronta per approv/i.test(x)) return 'Awaiting approval';
    if (/complet|approvat|regolar|chius/i.test(x)) return 'Approved';
    if (/apert/i.test(x) && tab === 'Statements') return 'Open';
    if (/attivo/i.test(x)) return 'Reported active';
    if (/firma/i.test(x)) return 'Awaiting signature';
    if (/apert|lavoraz|verifica/i.test(x)) return 'In progress';
    return String(x);
  }
  if (key === 'stato_ddex') {
    if (/bozza/i.test(x)) return 'Draft';
    if (/approv|pronta/i.test(x)) return 'Awaiting approval';
    if (/consegn/i.test(x)) return 'Delivered';
  }
  return String(x);
}

function statusTone(val) {
  const s = String(val || '').toLowerCase();
  if (/revoked|rejected|respint|disputed|conflict|quarantined|invalid/.test(s)) return 'danger';
  if (/delivered|completed|approved|accepted|confirmed|released|settled|applied|minted|active|synced|verified|disponibile|current/.test(s)) return 'success';
  if (/draft|awaiting|pending|proposed|open|in_negotiation|progress|review/.test(s)) return 'warning';
  return 'accent';
}

let area = 'Overview', tab = null, offset = 0, total = 0, items = [], seq = 0, editClient = null, columns = {}, timer;
let territoryFilter = { object_id: '', right_type: 'publishing_admin', date: new Date().toISOString().slice(0, 10) };
const size = 25;

function buttons(el, list, active, handler) {
  el.replaceChildren();
  for (const name of list) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = name;
    b.setAttribute('aria-current', String(name === active));
    b.onclick = () => handler(name);
    el.append(b);
  }
}

function renderContextActions(a, t) {
  const box = $('contextActions');
  if (!box) return;
  box.replaceChildren();
  const addBtn = (label, handler, cls = '') => {
    const b = document.createElement('button');
    b.type = 'button';
    if (cls) b.className = cls;
    b.textContent = label;
    b.onclick = handler;
    box.append(b);
  };

  if (a === 'Overview') {
    const pill = document.createElement('div');
    pill.className = 'ov-date-pill';
    pill.innerHTML =
      '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>' +
      '<span>Last 12 months</span>' +
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
    box.append(pill);
  } else if (a === 'Catalog') {
    if (t === 'Playlists') {
      addBtn('Browse recordings', () => navigate('Catalog', 'Recordings'));
      addBtn('+ New playlist', () => openCreatePlaylistModal(), 'primary');
    } else {
      if (['Recordings', 'Products', 'Subjects'].includes(t)) {
        const csvScope = t === 'Products' ? 'releases' : t.toLowerCase();
        addBtn('Export CSV', () => exportCatalogCsv(csvScope, { useActiveFilters: true }));
      }
      addBtn('New release', () => { resetModalHistory(); releaseEditor(); });
      addBtn('Emit .zav', () => openEmitZavModal());
      addBtn('+ New recording', () => openNewRecordingModal(), 'primary');
    }
  } else if (a === 'Publishing') {
    addBtn('Export CSV', () => exportCatalogCsv('works', { useActiveFilters: true }));
    addBtn('Export CWR .V22', () => openCwrExportModal());
    addBtn('Process CWR ACK', () => openCwrAckModal());
    addBtn('+ New work', () => { resetModalHistory(); createWork(); }, 'primary');
  } else if (a === 'ZAV Packages') {
    addBtn('Decode Local .zav', () => navigate('ZAV Packages', 'Workstation decoder'));
    addBtn('Private Gateway', () => openPrivateGatewayModal('package_private'));
    addBtn('Emit .zav Package', () => openEmitZavModal(), 'primary');
  } else if (a === 'Agreements') {
    addBtn('Register Historical', () => openHistoricalAgreementModal());
    addBtn('Territorial Grant', () => openGrantRightModal());
    addBtn('Read Original', () => openPrivateGatewayModal('agreement_document'));
    addBtn('Propose Agreement', () => openProposeAgreementModal(), 'primary');
  } else if (a === 'Disputes') {
    addBtn('Reachability Consent', () => registerReachabilityConsentPrompt());
    addBtn('Open Dispute Room', () => openNewDisputeModal(), 'primary');
  } else if (a === 'Royalties') {
    addBtn('My Private Statement', () => openPrivateStatementExtract());
    addBtn('Reconciliation Simulator', () => openRoyaltySimulatorModal());
    addBtn('Import Statement CSV', () => openImportRoyaltyCsvModal(), 'primary');
  } else if (a === 'Operations') {
    if (isGlobalAdmin) {
      addBtn('Admin Approval Decision', () => openQuickAdminApproveModal(), 'primary');
    }
  }
}

function syncNavigationUI(a, t) {
  $('overview').hidden = a !== 'Overview';
  $('catalogPanel').hidden = a === 'Overview';
  $('crumb').textContent = a.toUpperCase() + (t ? ' / ' + t.toUpperCase() : '');
  const descEl = $('description');
  if (descEl) {
    descEl.hidden = true;
  }
  document.querySelectorAll('.productFilter').forEach((el) => { el.hidden = t !== 'Products'; });
  $('heading').textContent = a === 'Overview' ? 'Dashboard' : a;
  const NAV_ICON_SVGS = {
    Overview: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 10 9-7 9 7v11h-6v-7H9v7H3Z"/></svg>',
    Catalog: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/></svg>',
    Publishing: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M15 9a4 4 0 1 0 0 6"/></svg>',
    'ZAV Packages': '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2 3 7v10l9 5 9-5V7l-9-5Z"/><path d="M3 7l9 5 9-5M12 12v10"/></svg>',
    Agreements: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></svg>',
    Disputes: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v18M5 7h14M7 7l-3 7h6L7 7Zm10 0-3 7h6l-3-7Z"/></svg>',
    Royalties: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 19v-6M12 19V5M19 19v-9"/></svg>',
    Operations: '<svg class="nav-icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 17 6-6 4 4 8-8"/><path d="M15 7h6v6"/></svg>'
  };
  const navBox = $('nav');
  navBox.replaceChildren();
  for (const name of Object.keys(sections)) {
    const b = document.createElement('button');
    b.type = 'button';
    b.innerHTML = (NAV_ICON_SVGS[name] || '') + '<span>' + esc(name === 'Overview' ? 'Dashboard' : name) + '</span>';
    if (name === a) b.setAttribute('aria-current', 'true');
    b.onclick = () => navigate(name, sections[name][0] || null);
    navBox.append(b);
  }
  syncBrandLandingVisibility();
  if (a !== 'Overview') {
    const subTabs = sections[a] || [];
    $('tabs').hidden = subTabs.length <= 1;
    if (subTabs.length > 1) {
      buttons($('tabs'), subTabs, t, (n) => navigate(a, n));
    } else {
      $('tabs').replaceChildren();
    }
  }
  renderContextActions(a, t);
}

function navigate(a, t) {
  area = a;
  tab = t;
  offset = 0;
  $('from').value = $('delivery').value = '';
  $('contextSummary').hidden = true;
  $('contextSummary').innerHTML = '';
  $('gridSection').hidden = false;
  if (typeof window.oma2ClearBulk === 'function') window.oma2ClearBulk(true);
  if (typeof window.oma2CloseInspector === 'function') window.oma2CloseInspector();
  syncNavigationUI(a, t);
  if (typeof window.oma2SyncUrl === 'function') window.oma2SyncUrl({ clearId: true });

  if (a === 'Overview') {
    showOverview();
    return;
  }
  if (t === 'Workstation decoder') {
    renderWorkstationDecoderPanel();
    return;
  }
  if (t === 'Playlists') {
    renderPlaylistsPanel();
    return;
  }
  if (t === 'Reconciliation') {
    renderReconciliationPanel();
    return;
  }

  $('search').value = '';
  const options = t === 'Works'
    ? [
        ['', 'All works'],
        ['cwr_warnings', 'CWR review (Pub >50% / Missing IPI)'],
        ['irregular', 'Irregular (SIAE)'],
        ['non_iscritti', 'Unadministered / Missing IPI'],
        ['pub_50', 'Publisher share 50%'],
        ['pub_25', 'Publisher share 25%'],
        ['pub_833', 'Publisher share 8.33%'],
        ['missing_iswc', 'Awaiting ISWC']
      ]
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
  const r = await fetch(url, { headers: getAuthHeaders() });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    if (r.status === 401) {
      handleSessionExpired('Your session expired. Please sign in to load your catalog.');
    }
    const e = Error(err.error || 'Request failed (' + r.status + ')');
    e.status = r.status;
    throw e;
  }
  return r.json();
}

async function apiPostJson(path, payload) {
  const url = getEndpointUrl('/api/' + path);
  const r = await fetch(url, {
    method: 'POST',
    headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload)
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 401) {
      handleSessionExpired('Your session expired. Please sign in again.');
    }
    const e = Error(data.error || ('Operation failed (' + r.status + ')'));
    e.status = r.status;
    throw e;
  }
  return data;
}

function visible() {
  if (!tab || !config[tab]) return [];
  return config[tab][2].filter(([, k]) => !(columns[tab] || []).includes(k));
}

function renderRoyaltySummaryBanner(royData) {
  if (!royData || !royData.quadratura) return;
  const q = royData.quadratura;
  const box = $('contextSummary');
  const fmtEur = (n) => '€' + Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const kpiCards = [
    ['Total imported', fmtEur(q.totale_importato_eur), '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6M12 17v-6m-2.5 2.5L12 11l2.5 2.5"/></svg>'],
    ['Total allocated', fmtEur(q.totale_attribuito_eur), '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 19v-6M12 19V5M19 19v-9"/></svg>'],
    ['Contested escrow', fmtEur(q.totale_sospeso_eur), '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v4m0 4h.01"/></svg>'],
    ['Reconciliation variance', fmtEur(q.differenza_eur), '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 17 6-6 4 4 8-8"/><path d="M15 7h6v6"/></svg>']
  ];
  box.hidden = false;
  box.innerHTML =
    '<div class="royalties-kpi-grid">' +
      kpiCards.map(([lbl, val, svg]) =>
        '<div class="royalties-kpi-card">' +
          '<div class="royalties-kpi-header"><span class="royalties-kpi-label">' + esc(lbl) + '</span>' + svg + '</div>' +
          '<div class="royalties-kpi-value">' + esc(val) + '</div>' +
        '</div>'
      ).join('') +
    '</div>';
}

function renderTerritorialMapSummary(tData) {
  const box = $('contextSummary');
  box.hidden = false;
  const terrs = tData.territories || {};
  const cards = Object.entries(terrs).map(([iso, info]) => {
    const active = Boolean(info && info.right_status !== 'disputed');
    const disputed = Boolean(info && info.right_status === 'disputed');
    return '<div class="territory-card" data-active="' + active + '" data-disputed="' + disputed + '">' +
      '<div style="display:flex;justify-content:space-between;align-items:center">' +
        '<strong style="font-size:16px;color:var(--ink)">' + esc(iso) + '</strong>' +
        '<span class="pill" data-tone="' + (info ? statusTone(info.right_status) : '') + '">' + esc(info ? info.right_status : 'Unassigned') + '</span>' +
      '</div>' +
      (info
        ? ('<div style="font-size:12.5px;color:var(--ink)"><strong>' + esc(info.grantee_name) + '</strong> (' + esc(info.share_percent) + '%)</div>' +
           '<div style="font-size:11px;color:var(--muted)">' + esc(info.agreement_id) + ' · ' + esc(info.object_id) + '</div>')
        : '<div style="font-size:12px;color:var(--muted)">Retained / Direct administration</div>') +
    '</div>';
  }).join('');

  box.innerHTML =
    '<div class="panel" style="padding:16px 18px">' +
      '<form id="territoryFilterForm" class="fields">' +
        '<label>Object ID (Work / Recording, optional)<input name="object_id" placeholder="e.g. O-00001 or R-00001" value="' + esc(territoryFilter.object_id) + '"></label>' +
        '<label>Right Domain<select name="right_type">' +
          ['publishing_admin', 'master_license', 'synchronization', 'neighboring_rights', 'mechanical'].map((rt) =>
            '<option value="' + rt + '"' + (territoryFilter.right_type === rt ? ' selected' : '') + '>' + rt + '</option>'
          ).join('') +
        '</select></label>' +
        '<label>Effective Date<input type="date" name="date" value="' + esc(territoryFilter.date) + '"></label>' +
        '<button type="submit" class="primary" style="height:36px">Evaluate Map</button>' +
      '</form>' +
      '<div class="territory-grid">' + cards + '</div>' +
    '</div>';

  const tf = $('territoryFilterForm');
  if (tf) {
    tf.onsubmit = (e) => {
      e.preventDefault();
      territoryFilter = {
        object_id: tf.elements.object_id.value.trim(),
        right_type: tf.elements.right_type.value,
        date: tf.elements.date.value || new Date().toISOString().slice(0, 10)
      };
      load();
    };
  }
}

async function load() {
  if (area === 'Overview') {
    showOverview();
    return;
  }
  if (tab === 'Workstation decoder') {
    renderWorkstationDecoderPanel();
    return;
  }
  if (tab === 'Playlists') {
    renderPlaylistsPanel();
    return;
  }
  if (tab === 'Reconciliation') {
    renderReconciliationPanel();
    return;
  }
  if (!tab || !config[tab]) tab = 'Products';
  const ticket = ++seq, p = config[tab], needle = $('search').value.trim(), client = $('client').value, filter = $('filter').value;
  items = [];
  total = 0;
  const colsLoading = visible();
  const bulkOn = typeof window.oma2IsBulkTab === 'function' && window.oma2IsBulkTab(tab);
  $('head').innerHTML = '<tr>' + (bulkOn ? '<th scope="col" class="col-chk"><input type="checkbox" id="bulkSelectAll" class="row-chk" aria-label="Select all visible rows"></th>' : '') + colsLoading.map(([l], ci) => '<th scope="col"' + (ci === 0 ? (' class="col-primary' + (bulkOn ? '' : ' no-chk') + '"') : '') + '>' + l + '</th>').join('') + '</tr>';
  const skelCols = colsLoading.length + (bulkOn ? 1 : 0);
  $('rows').innerHTML = Array.from({ length: 8 }, () =>
    '<tr class="skel-row" aria-hidden="true">' + Array.from({ length: skelCols }, (_, k) => '<td><div class="skel-bar" style="width:' + (k === 0 && bulkOn ? '16px' : (k === (bulkOn ? 1 : 0) ? '78%' : '56%')) + '"></div></td>').join('') + '</tr>'
  ).join('');
  $('status').textContent = 'Loading…';

  try {
    let list = [], count = 0;
    if (tab === 'Territorial map') {
      const tData = sample
        ? { territories: { IT: null, FR: null, BE: null, LU: null } }
        : await api('zav/territories', {
            cliente_id: client,
            object_id: territoryFilter.object_id,
            right_type: territoryFilter.right_type,
            date: territoryFilter.date
          });
      if (ticket !== seq) return;
      renderTerritorialMapSummary(tData);
      const rowsFromMap = Object.entries(tData.territories || {}).map(([iso, info]) => ({
        territory: iso,
        status_label: info ? info.right_status : 'unassigned',
        grantee_name: info ? info.grantee_name : '—',
        agreement_id: info ? info.agreement_id : '—',
        object_id: info ? info.object_id : (territoryFilter.object_id || 'All'),
        share_percent: info ? info.share_percent : '—',
        window: info ? (info.valid_from + ' → ' + (info.valid_to || 'open')) : '—',
        _raw: info
      })).filter((x) => !needle || Object.values(x).some((v) => String(v).toLowerCase().includes(needle.toLowerCase())));
      count = rowsFromMap.length;
      list = rowsFromMap.slice(offset, offset + size);
    } else if (sample || dataKeys[tab]) {
      let rawResp = null;
      let source = [];
      if (sample) {
        source = fixture[tab] || [];
      } else {
        rawResp = await api(p[0], { cliente_id: client });
        source = rawResp[dataKeys[tab]] || [];
        if (area === 'Royalties') {
          lastRoyaltiesData = rawResp;
          renderRoyaltySummaryBanner(rawResp);
        }
      }
      source = source.filter((x) => (client === 'ALL' || !x.cliente_id || x.cliente_id === client) && (!needle || Object.values(x).some((v) => String(v ?? '').toLowerCase().includes(needle.toLowerCase()))));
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
  } catch (err) {
    if (ticket === seq) {
      const needsAuth = err.status === 401 || (!activeToken && !sample);
      const msg = needsAuth
        ? 'Your session has expired or sign-in is required to view ' + tab + '.'
        : ('Could not load ' + tab + ': ' + (err.message || 'Please try again.'));
      $('rows').innerHTML =
        '<tr class="table-state-row"><td colspan="' + Math.max(1, skelCols) + '">' +
          '<div class="table-state-box">' +
            '<strong>' + (needsAuth ? 'Sign in required' : 'Unable to load ' + esc(tab)) + '</strong>' +
            '<p>' + esc(msg) + '</p>' +
            (needsAuth
              ? '<button type="button" class="primary" onclick="openLoginModal()">Sign In to Workspace →</button>'
              : '<button type="button" class="primary" onclick="load()">Retry</button>') +
          '</div>' +
        '</td></tr>';
      $('status').textContent = msg;
      $('prev').disabled = $('next').disabled = true;
    }
  }
}

function paint() {
  const cols = visible();
  const bulkOn = typeof window.oma2IsBulkTab === 'function' && window.oma2IsBulkTab(tab);
  const keyField = (config[tab] && config[tab][1]) ? config[tab][1] : '';
  $('head').innerHTML = '<tr>' +
    (bulkOn ? '<th scope="col" class="col-chk"><input type="checkbox" id="bulkSelectAll" class="row-chk" aria-label="Select all visible rows"></th>' : '') +
    cols.map(([l], ci) => '<th scope="col"' + (ci === 0 ? (' class="col-primary' + (bulkOn ? '' : ' no-chk') + '"') : '') + '>' + l + '</th>').join('') +
  '</tr>';
  if (!items.length) {
    const emptyMap = {
      Statements: ['No royalty statements imported yet', 'Upload a DSP or collecting society CSV statement to run cent-exact multi-domain allocations.', 'Import Statement CSV →', 'openImportRoyaltyCsvModal()'],
      Allocations: ['No royalty allocations yet', 'Import a statement batch first to view per-recording and per-beneficiary penny-exact allocations.', 'Import Statement CSV →', 'openImportRoyaltyCsvModal()'],
      'Issued revisions': ['No signed delivery packages emitted yet', 'Emit a verified .zav, .zavlight or .zavdelta package directly from your catalog.', 'Emit .zav Package →', 'openEmitZavModal()'],
      'Contracts (7 forms)': ['No agreements registered yet', 'Propose a new publishing, master or licensing agreement or register a historical contract.', 'Propose Agreement →', 'openProposeAgreementModal()'],
      'Neutral rooms': ['No open dispute rooms', 'Multi-party split negotiations and share escrow rooms will appear here when opened.', 'Open Dispute Room →', 'openNewDisputeModal()']
    };
    const em = emptyMap[tab];
    const colSpan = Math.max(1, cols.length + (bulkOn ? 1 : 0));
    $('rows').innerHTML =
      '<tr class="table-state-row"><td colspan="' + colSpan + '">' +
        '<div class="oma-empty-state">' +
          '<div class="oma-empty-icon-circle" aria-hidden="true">' +
            '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/></svg>' +
          '</div>' +
          '<div class="oma-empty-signal-line" aria-hidden="true"></div>' +
          '<h3 class="oma-empty-title">' + esc(em ? em[0] : ('No ' + tab.toLowerCase() + ' found')) + '</h3>' +
          '<p class="oma-empty-subtitle">' + esc(em ? em[1] : 'Adjust your search query or filters to inspect matching records.') + '</p>' +
          (em ? ('<button type="button" class="primary" onclick="' + em[3] + '">' + esc(em[2]) + '</button>') : '') +
        '</div>' +
      '</td></tr>';
  } else {
  $('rows').innerHTML = items.map((r, i) => {
    const trackKey = r.registrazione_id || r.isrc_normalized || r.uscita_id || r.titolo;
    const rowId = keyField ? String(r[keyField] || '') : '';
    const isSel = bulkOn && typeof window.oma2IsSelected === 'function' && window.oma2IsSelected(rowId);
    const chkTd = bulkOn
      ? '<td class="col-chk"><input type="checkbox" class="row-chk" data-chk-idx="' + i + '" aria-label="Select ' + esc(value(r, cols[0]?.[1])) + '"' + (isSel ? ' checked' : '') + '></td>'
      : '';
    return '<tr data-row-idx="' + i + '"' + (isSel ? ' class="is-selected"' : '') + '>' + chkTd + cols.map(([, key], j) => {
      if (j === 0) {
        const coverHtml = ['Products', 'Recordings'].includes(tab) ? catalogCover(r) : '';
        const mediaLead = tab === 'Recordings'
          ? '<div class="track-thumb-wrap">' + coverHtml + '<button type="button" class="inline-play-overlay" data-play-row="' + i + '" data-track-key="' + esc(trackKey) + '" title="Play master audio" aria-label="Play ' + esc(value(r, key)) + '"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m8 5 12 7-12 7Z"/></svg></button></div>'
          : coverHtml;
        const altHtml = (tab === 'Works' && Array.isArray(r.alt_titles) && r.alt_titles.length)
          ? '<div class="muted" style="font-size:11.5px;margin-top:2px;max-width:260px;overflow:hidden;text-overflow:ellipsis">Alt: ' + esc(r.alt_titles.join(' · ')) + '</div>'
          : (tab === 'Recordings' && r.artista_nome ? '<div class="row-sub-artist">' + esc(r.artista_nome) + '</div>' : '');
        return '<td class="col-primary' + (bulkOn ? '' : ' no-chk') + '"><div class="row-entity-cell">' + mediaLead + '<div class="row-title-stack"><button type="button" class="link" data-i="' + i + '">' + esc(value(r, key)) + '</button>' + altHtml + '</div></div></td>';
      }
      if (['stato_ddex', 'stato', 'stato_firma', 'stato_agibilita_inps', 'state', 'status', 'right_status', 'status_label'].includes(key)) {
        const v = value(r, key);
        return '<td><span class="pill" data-tone="' + statusTone(v) + '">' + esc(v) + '</span></td>';
      }
      if (key === 'cwr_splits_pct') {
        const prSum = Number(r.pr_totale_bps || 0);
        const mrSum = Number(r.mr_totale_bps || 0);
        const pubPr = Number(r.pub_pr_bps || 0);
        const wriPr = Math.max(0, prSum - pubPr);
        const partiesCount = Number(r.num_aventi_diritto || 0);
        if (!partiesCount) return '<td><span class="society-pill">No splits</span></td>';
        const label = 'PR ' + Math.round(prSum / 100) + '% · MR ' + Math.round(mrSum / 100) + '%';
        const pubPct = Math.min(100, (pubPr / 100));
        const wriPct = Math.min(100 - pubPct, (wriPr / 100));
        const summaryLine = (r.cwr_parties_summary || (partiesCount + ' rightsholders')).replace(/\s*\(NON AMMINISTRATO\)/gi, '');
        return '<td><div class="cwr-splits-cell">' +
          '<div class="cwr-splits-top">' +
            '<span class="cwr-validation-pill">' + esc(label) + '</span>' +
            '<div class="cwr-split-bar" title="Publisher ' + pubPct.toFixed(1) + '% · Writers ' + wriPct.toFixed(1) + '%"><span class="cwr-split-bar-primary" style="width:' + Math.max(4, pubPct).toFixed(1) + '%"></span></div>' +
          '</div>' +
          '<div class="cwr-splits-bottom" title="' + esc(r.cwr_parties_summary || '') + '">' + esc(summaryLine) + '</div>' +
        '</div></td>';
      }
      if (['isrc_normalized', 'isrc_test', 'iswc_test', 'upc_ean', 'codice_collecting_test', 'ipi_code', 'package_sha256', 'file_hash', 'commitment_hash', 'profile', 'agreement_type'].includes(key)) {
        const v = value(r, key);
        return '<td>' + (v !== '—' ? '<span class="pill-code" title="Click to copy">' + esc(v) + '</span>' : '—') + '</td>';
      }
      return '<td>' + esc(value(r, key)) + '</td>';
    }).join('') + '</tr>';
  }).join('');
  }

  if (bulkOn) {
    const headCb = $('bulkSelectAll');
    if (headCb) {
      headCb.onchange = () => window.oma2ToggleBulkAll(headCb.checked);
    }
    $('rows').querySelectorAll('input.row-chk').forEach((cb) => {
      cb.onclick = (e) => {
        e.stopPropagation();
        window.oma2ToggleBulkRow(Number(cb.getAttribute('data-chk-idx')), e.shiftKey);
      };
    });
  }

  $('rows').querySelectorAll('button[data-i]').forEach((b) => {
    b.onclick = () => {
      resetModalHistory();
      const idx = Number(b.dataset.i);
      details(items[idx], false, idx);
    };
  });

  if (typeof window.oma2HighlightRows === 'function') window.oma2HighlightRows();
  if (typeof window.oma2UpdateBulkBar === 'function') window.oma2UpdateBulkBar();

  $('rows').querySelectorAll('button[data-play-row]').forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      const row = items[Number(b.getAttribute('data-play-row'))];
      if (row && typeof toggleTrackPlayback === 'function') {
        toggleTrackPlayback(row, {});
      }
    };
  });

  $('rows').querySelectorAll('img.catalog-cover').forEach((img) => {
    img.onclick = (e) => {
      e.stopPropagation();
      const fullUrl = img.getAttribute('data-art-full') || img.getAttribute('data-art-src');
      const title = img.getAttribute('data-art-title') || 'Artwork HD';
      if (typeof openArtworkLightbox === 'function') {
        openArtworkLightbox(title, fullUrl);
      }
    };
  });

  if (typeof hydrateMediaElements === 'function') hydrateMediaElements($('rows'));
  if (typeof syncAllPlayerViews === 'function') syncAllPlayerViews();

  $('status').textContent = total
    ? (offset + 1) + '–' + Math.min(offset + size, total) + ' of ' + total.toLocaleString('en-US') + ' records'
    : tab === 'YouTube'
      ? 'Zero connected YouTube channels in SQLite for this tenant.'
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
  if (backBtn) backBtn.onclick = () => popModalHistory();
  if (!$('detail').open) $('detail').showModal();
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
  return v == null ? '—' : (v / 100).toFixed(2) + '% · ' + String(v).padStart(5, '0');
}

async function downloadAuthenticatedBinary(endpoint, fallbackFilename) {
  const url = getEndpointUrl(endpoint);
  const res = await fetch(url, { headers: getAuthHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw Error(err.error || ('Download failed (' + res.status + ')'));
  }
  const blob = await res.blob();
  const expected = res.headers.get('X-Package-SHA256') || res.headers.get('X-Payload-SHA256');
  if (expected || endpoint.includes('/zav/packages/')) {
    const bytes = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
    const digest = Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, '0')).join('');
    if (digest !== expected) throw new Error('Download failed integrity verification.');
  }
  const disp = res.headers.get('Content-Disposition') || '';
  const match = disp.match(/filename="([^"]+)"/);
  const filename = match ? match[1] : fallbackFilename;
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  return { filename, sha256: res.headers.get('X-Package-SHA256') || res.headers.get('X-Payload-SHA256') || '' };
}

async function exportCatalogCsv(scope, opts = {}) {
  const qs = new URLSearchParams();
  qs.set('scope', scope);
  qs.set('cliente_id', $('client') ? $('client').value : 'ALL');
  if (opts.id) qs.set('id', opts.id);
  if (Array.isArray(opts.ids) && opts.ids.length) qs.set('ids', opts.ids.join(','));
  if (opts.useActiveFilters) {
    const qVal = $('search') ? $('search').value.trim() : '';
    const fVal = $('filter') ? $('filter').value : '';
    const dVal = $('delivery') ? $('delivery').value : '';
    const frVal = $('from') ? $('from').value : '';
    if (qVal) qs.set('q', qVal);
    if (fVal) qs.set('filter', fVal);
    if (dVal) qs.set('delivery', dVal);
    if (frVal) qs.set('from', frVal);
  }
  const fallback = 'oma_' + scope + (opts.id ? ('_' + opts.id) : '') + '.csv';
  try {
    if (typeof window.showToast === 'function') window.showToast('Preparing CSV export…', { duration: 1800 });
    const res = await downloadAuthenticatedBinary('/api/export/csv?' + qs.toString(), fallback);
    if (typeof window.showToast === 'function') window.showToast('Downloaded ' + res.filename, { tone: 'success' });
  } catch (err) {
    if (typeof window.showToast === 'function') window.showToast(err.message || 'CSV export failed', { tone: 'danger' });
  }
}
window.exportCatalogCsv = exportCatalogCsv;

function renderMetaGrid(pairs) {
  return '<div class="meta-grid">' +
    pairs.map(([k, v, opts = {}]) => {
      const valStr = (v === null || v === undefined || v === '') ? '—' : String(v);
      const rendered = opts.code && valStr !== '—'
        ? '<span class="pill-code" title="Click to copy">' + esc(valStr) + '</span>'
        : (opts.pill ? '<span class="pill" data-tone="' + esc(opts.tone || 'accent') + '">' + esc(valStr) + '</span>' : '<strong>' + esc(valStr) + '</strong>');
      return '<div class="meta-cell' + (opts.wide ? ' is-wide' : '') + '"><span class="meta-k">' + esc(k) + '</span><div class="meta-v">' + rendered + '</div></div>';
    }).join('') +
  '</div>';
}

function renderSpotifyActionBar(label, kind, spotifyId, url, title) {
  return '<div class="dsp-bar">' +
    '<span class="pill" data-tone="success">' + esc(label) + '</span>' +
    (spotifyId
      ? '<button type="button" data-spotify-kind="' + esc(kind) + '" data-spotify-id="' + esc(spotifyId) + '" data-spotify-title="' + esc(title || '') + '">▶ Spotify Preview</button>'
      : '') +
    (url ? '<a class="dsp-link-btn" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">Open on Spotify ↗</a>' : '') +
  '</div>';
}

/* ==========================================================================
   Entity Detail Modals (Catalog, Publishing, ZAV, Agreements, Disputes, Ops)
   ========================================================================== */
async function details(r, skipHistoryPush = false, rowIndex = -1) {
  if (!r) return;
  const inspOpen = typeof window.oma2IsInspectorOpen === 'function' && window.oma2IsInspectorOpen();
  if (!skipHistoryPush && currentDetail && currentDetail.row && (inspOpen || $('detail').open)) {
    modalHistory.push({ area: currentDetail.area, tab: currentDetail.tab, row: currentDetail.row });
  }
  const selected = tab;
  currentDetail = { area, tab: selected, row: r };
  const [endpoint, key, cols] = config[selected] || ['', '', []];
  const resolvedRowIdx = rowIndex >= 0 ? rowIndex : items.findIndex((it) => key && it && it[key] === r[key]);
  let media, tracklist = [], linkedRecordings = [], workShares = [];
  const summary = () => '<p style="color:var(--ink-secondary);margin:10px 0">' + cols.slice(1).map(([l, k]) => esc(l) + ' <strong style="color:var(--ink)">' + esc(value(r, k)) + '</strong>').join(' &nbsp;·&nbsp; ') + '</p>';
  let html = summary();

  try {
    // 1. Catalog & Publishing — 3-Level Progressive Metadata Inspector
    if (['Products', 'Recordings', 'Works'].includes(selected)) {
      const d = sample ? {} : await api(endpoint + '/' + encodeURIComponent(r[key]), { cliente_id: $('client').value });

      if (selected === 'Products') {
        const rel = d.release || r;
        media = sample ? (demoMedia.get(r[key]) || {}) : (d.assets || {});
        tracklist = sample ? (r.sampleTracks || []) : (d.tracklist || []);
        r.num_tracce = tracklist.length;
        const totalDurSec = tracklist.reduce((acc, x) => acc + Number(x.durata_sec || 0), 0);
        const relArtists = [...new Set(tracklist.map((t) => t.artista_nome).filter(Boolean))].slice(0, 3).join(', ') || '—';
        const relSpotify = (d.dsp_links || []).find((dl) => String(dl.dsp_name || '').toLowerCase() === 'spotify');

        html = assetPanel('release', rel, media, tracklist);
        // Level 1: Core Release Metadata
        html += '<section class="meta-level"><div class="meta-level-head"><span class="meta-level-tag">Level 1 · Core Release Metadata</span></div>' +
          renderMetaGrid([
            ['Release Title', rel.titolo || '—', { wide: true }],
            ['Primary Artist(s)', relArtists, { wide: true }],
            ['UPC / EAN', rel.upc_ean || '—', { code: true }],
            ['Format', value(rel, 'formato')],
            ['Release Date', rel.data_uscita || '—'],
            ['Tracks / Total Length', tracklist.length + ' tracks · ' + formatDuration(totalDurSec)],
            ['Label', rel.etichetta || '—'],
            ['Delivery Status', value(rel, 'stato_ddex'), { pill: true, tone: statusTone(rel.stato_ddex) }]
          ]) +
          '<div class="insp-action-row">' +
            ((sample || editClient === rel.cliente_id || isGlobalAdmin) ? '<button type="button" id="editRelease">Edit release</button>' : '') +
            '<button type="button" id="exportReleaseCsv">Export Tracklist CSV</button>' +
            ((sample || editClient === rel.cliente_id || isGlobalAdmin) ? '<button type="button" id="ernTest">Prepare DDEX ERN 4.3.2 ZIP</button>' : '') +
          '</div>' +
          (relSpotify ? renderSpotifyActionBar('Spotify Album Linked', 'album', relSpotify.external_id, relSpotify.url, rel.titolo || 'Album') : '') +
        '</section>';

        // Level 2: Tracklist & Linked Recordings
        html += '<section class="meta-level"><div class="meta-level-head"><span class="meta-level-tag">Level 2 · Tracklist &amp; Linked Masters</span></div>' +
          listing('Tracklist (' + tracklist.length + ')', tracklist, (x, idx) => {
            const tk = x.registrazione_id || x.isrc_normalized || x.titolo;
            const dur = x.durata_sec ? formatDuration(x.durata_sec) : '—';
            return '<div class="track-row-left">' +
              '<button type="button" class="inline-play-btn track-play-btn" data-track-idx="' + idx + '" data-track-key="' + esc(tk) + '" title="Play track master">▶</button>' +
              '<span class="track-pos">D' + esc(x.disco || 1) + '·' + esc(String(x.posizione || (idx + 1)).padStart(2, '0')) + '</span>' +
              related('Recordings', x, 'registrazione_id', 'titolo') +
            '</div>' +
            '<div class="track-row-right">' +
              (x.isrc_normalized ? '<span class="pill-code" title="Click to copy">' + esc(x.isrc_normalized) + '</span>' : '') +
              '<span class="deck-time">' + esc(dur) + '</span>' +
            '</div>';
          }) +
        '</section>';

        // Level 3: Technical & Compliance (Expandable)
        html += '<details class="tech-details"><summary>Level 3 · Technical &amp; Compliance Metadata</summary>' +
          renderMetaGrid([
            ['Release ID', rel.uscita_id, { code: true }],
            ['Client Tenant', rel.cliente_id, { code: true }],
            ['Record Revision', 'v' + (rel.version || 1)],
            ['Artwork Asset ID', media?.artwork?.file_id || '—', { code: true }],
            ['Artwork SHA-256', media?.artwork?.sha256 ? String(media.artwork.sha256).slice(0, 24) + '…' : '—', { code: true, wide: true }]
          ]) +
        '</details>';
      }

      if (selected === 'Recordings') {
        const rec = d.recording || r;
        media = sample ? (demoMedia.get(r[key]) || {}) : (d.assets || {});
        const linkedWorks = sample ? fixture.Works.filter((x) => x.titolo === rec.titolo) : (d.opere_interpretate || []);
        const linkedProducts = sample ? fixture.Products : (d.presente_nelle_uscite || []);
        const recSpotify = (d.dsp_links || []).find((dl) => String(dl.dsp_name || '').toLowerCase() === 'spotify');
        const credits = d.credits || [];
        const durFormatted = rec.durata_sec ? formatDuration(rec.durata_sec) : '—';

        html = assetPanel('recording', rec, media, []);

        // Level 1: Core Track Metadata
        html += '<section class="meta-level"><div class="meta-level-head"><span class="meta-level-tag">Level 1 · Core Track Metadata</span></div>' +
          renderMetaGrid([
            ['Track Title', rec.titolo || '—', { wide: true }],
            ['Artist', rec.artista_nome || '—', { wide: true }],
            ['Duration', durFormatted + (rec.durata_sec ? (' (' + rec.durata_sec + 's)') : '')],
            ['ISRC', rec.isrc_normalized || rec.isrc_original || '—', { code: true }],
            ['Version', rec.versione || 'Original'],
            ['Label', rec.etichetta || '—'],
            ['Release Year', rec.anno || '—'],
            ['Language', rec.lingua || '—'],
            ['P-Line', rec.p_line || '—', { wide: true }],
            ['Master File Status', rec.stato_file || '—', { pill: true, tone: media?.audio ? 'success' : 'warning' }],
            ['Publishing Link', linkedWorks.length ? (linkedWorks.length + ' linked work(s)') : 'Master only (no linked work)', { pill: true, tone: linkedWorks.length ? 'success' : 'warning' }]
          ]) +
          '<div class="insp-action-row">' +
            '<button type="button" class="primary" id="addRecToPlaylistBtn">+ Add to Playlist</button>' +
            '<button type="button" id="exportRecCsv">Export Track CSV</button>' +
            (linkedProducts.length ? '<button type="button" id="emitZavFromRec">Emit .zav Package</button>' : '') +
          '</div>' +
          (recSpotify ? renderSpotifyActionBar('Spotify Track Linked', 'track', recSpotify.external_id, recSpotify.url, (rec.artista_nome ? rec.artista_nome + ' — ' : '') + (rec.titolo || 'Track')) : '') +
        '</section>';

        // Level 2: Rights, Credits & Releases
        html += '<section class="meta-level"><div class="meta-level-head"><span class="meta-level-tag">Level 2 · Publishing, Credits &amp; Releases</span></div>';
        html += listing('Linked Musical Works (' + linkedWorks.length + ')', linkedWorks, (x) => {
          const sh = x.quote_editoriali || [];
          const own = sh.filter((s) => s.basis === 'ownership');
          const prTot = (own.length ? own : sh).reduce((a, s) => a + Number(s.pr || 0), 0);
          return '<div class="track-row-left">' +
            related('Works', x, 'opera_id', 'titolo') +
            '<span class="pill-code" title="Click to copy">' + esc(x.opera_id) + '</span>' +
          '</div>' +
          '<div class="track-row-right">' +
            (x.stato === 'REVIEW_PENDING' ? '<span class="pill" data-tone="warning">Pending review</span>' : '<span class="pill" data-tone="success">' + esc(x.stato || 'APPROVED') + '</span>') +
            (x.iswc_test ? '<span class="pill-code" title="Click to copy">' + esc(x.iswc_test) + '</span>' : '<span class="pill" data-tone="warning">Awaiting ISWC</span>') +
            (sh.length ? '<span class="pill" data-tone="' + (prTot === 10000 ? 'success' : 'warning') + '">PR ' + (prTot / 100).toFixed(2) + '%</span>' : '') +
          '</div>';
        });
        if (credits.length) {
          html += listing('Recording Credits (' + credits.length + ')', credits, (c) =>
            '<span><strong>' + esc(c.contributor_name) + '</strong>' + (c.ipi_code ? (' <span class="pill-code">' + esc(c.ipi_code) + '</span>') : '') + '</span>' +
            '<span class="pill">' + esc(c.role) + '</span>'
          );
        }
        html += listing('Appears on Releases (' + linkedProducts.length + ')', linkedProducts, (x) =>
          '<div class="track-row-left">' +
            related('Products', x, 'uscita_id', 'titolo') +
            (x.upc_ean ? '<span class="pill-code" title="Click to copy">' + esc(x.upc_ean) + '</span>' : '<span class="pill-code">' + esc(x.uscita_id) + '</span>') +
          '</div>' +
          '<div class="track-row-right">' +
            '<span class="pill">D' + esc(x.disco || 1) + '·T' + esc(x.posizione || 1) + '</span>' +
            (x.data_uscita ? '<span class="deck-time">' + esc(x.data_uscita) + '</span>' : '') +
          '</div>'
        );
        html += listing('Neighbouring Rights (SCF / Nuovo IMAIE)', d.diritti_connessi || [], (x) =>
          '<span>' + esc(x.rapporto_id) + ' · <strong>' + esc(x.soggetto_nome) + '</strong></span>' +
          '<span class="pill">' + esc(x.ruolo || x.vista || 'Rightsholder') + '</span>'
        );
        html += '</section>';

        // Level 3: Technical & Compliance (Expandable)
        const activeSplit = d.split?.regola_attiva || [];
        html += '<details class="tech-details"><summary>Level 3 · Technical, Media &amp; Royalty Ledger Details</summary>' +
          renderMetaGrid([
            ['Recording ID', rec.registrazione_id, { code: true }],
            ['Catalog ID', rec.catalogo_id || '—', { code: true }],
            ['Artist Subject ID', rec.artista_id || '—', { code: true }],
            ['Record Revision', 'v' + (rec.version || 1)],
            ['Audio Asset ID', media?.audio?.file_id || '—', { code: true }],
            ['Audio File Name', media?.audio?.original_name || '—', { wide: true }],
            ['Audio SHA-256', media?.audio?.sha256 ? String(media.audio.sha256).slice(0, 32) + '…' : '—', { code: true, wide: true }],
            ['Artwork Asset ID', media?.artwork?.file_id || '—', { code: true }],
            ['Active Royalty Split Rules', activeSplit.length ? (activeSplit.length + ' rule(s)') : 'Default catalog split']
          ]) +
        '</details>';
      }

      if (selected === 'Works') {
        const wrk = d.work || r;
        workShares = sample ? [{ party_name: 'Field Notes', role: 'C', basis: 'ownership', pr: 5000, mr: 1667, sr: null }] : (d.quote_editoriali || []);
        linkedRecordings = sample ? fixture.Recordings : (d.incisioni_collegate || []);
        const altTitles = d.alt_titles || [];
        const workSpotify = (d.dsp_links || []).find((dl) => String(dl.dsp_name || '').toLowerCase() === 'spotify');
        const ownShares = workShares.filter((x) => x.basis === 'ownership');
        const sumPool = ownShares.length ? ownShares : workShares;
        const totPr = sumPool.reduce((acc, x) => acc + (x.pr != null ? Number(x.pr) : 0), 0);
        const totMr = sumPool.reduce((acc, x) => acc + (x.mr != null ? Number(x.mr) : 0), 0);
        const pubRoles = new Set(['E', 'SE', 'AM', 'ES', 'PA', 'AQ']);
        const pubPr = sumPool.reduce((acc, x) => acc + (pubRoles.has(x.role) && x.pr != null ? Number(x.pr) : 0), 0);
        const noIpi = sumPool.filter((x) => !/^\d{11}$/.test(String(x.ipi || '').trim())).length;
        const modalWarns = [];
        if (String(wrk.stato_deposito || '').startsWith('Irregolare')) modalWarns.push('SIAE: ' + wrk.stato_deposito);
        if (pubPr > 5000) modalWarns.push('CISAC review: Publisher PR ' + (pubPr / 100).toFixed(2) + '% > 50.00% cap');
        if (noIpi > 0) modalWarns.push('CISAC review: ' + noIpi + ' rightsholder(s) missing IPI');
        const splitTone = (workShares.length && totPr === 10000 && totMr === 10000 && modalWarns.length === 0) ? 'success' : (totPr > 0 || totMr > 0 ? 'warning' : 'danger');

        // Level 1: Core Work Metadata
        html = '<section class="meta-level"><div class="meta-level-head"><span class="meta-level-tag">Level 1 · Core Musical Work Metadata</span></div>' +
          renderMetaGrid([
            ['Work Title', wrk.titolo || '—', { wide: true }],
            ['Alternative Titles (SIAE)', altTitles.length ? altTitles.join(' · ') : '—', { wide: true }],
            ['ISWC', wrk.iswc_test || 'Awaiting ISWC', { code: Boolean(wrk.iswc_test) }],
            ['Society Work Code', wrk.codice_collecting_test || '—', { code: true }],
            ['CWR Ownership Total', 'PR ' + (totPr / 100).toFixed(2) + '% · MR ' + (totMr / 100).toFixed(2) + '%', { pill: true, tone: splitTone }],
            ['Publisher / Writer Split', 'Pub ' + (pubPr / 100).toFixed(2) + '% / Wri ' + (Math.max(0, totPr - pubPr) / 100).toFixed(2) + '%'],
            ['Deposit Status', wrk.stato_deposito || '—', { wide: true }],
            ['Linked Recordings', linkedRecordings.length + ' recording(s)']
          ]) +
          (modalWarns.length ? '<div style="display:flex;gap:6px;flex-wrap:wrap;margin:8px 0">' + modalWarns.map((w) => '<span class="pill" data-tone="warning">' + esc(w) + '</span>').join('') + '</div>' : '') +
          '<div class="insp-action-row">' +
            ((editClient === wrk.cliente_id || isGlobalAdmin) ? '<button type="button" id="editwork">Edit work &amp; splits</button>' : '') +
            '<button type="button" id="exportWorkCsv">Export Work CSV</button>' +
            '<button type="button" class="primary" id="exportSingleCwr">Export CWR .V22</button>' +
            '<button type="button" id="emitZavFromWork">Emit .zav Package</button>' +
          '</div>' +
          (workSpotify ? renderSpotifyActionBar('Spotify Linked', 'track', workSpotify.external_id, workSpotify.url, wrk.titolo || 'Work') : '') +
        '</section>';

        // Level 2: Publishing Interests & Linked Recordings
        html += '<section class="meta-level"><div class="meta-level-head"><span class="meta-level-tag">Level 2 · Publishing Shares &amp; Linked Recordings</span></div>';
        html += '<section class="section"><h2>Publishing Interests (' + workShares.length + ')</h2>' +
          (workShares.length
            ? '<div class="shares-table-wrap"><table class="shares-table"><thead><tr><th>Rightsholder &amp; IPI</th><th>Role</th><th class="num">PR %</th><th class="num">MR %</th></tr></thead><tbody>' +
              workShares.map((x) =>
                '<tr>' +
                  '<td class="party-col"><strong>' + esc(x.party_name || x.party_id) + '</strong>' +
                    '<div class="party-sub">' +
                      (x.ipi ? '<span class="pill-code" title="Click to copy IPI">' + esc(x.ipi) + '</span>' : '<span class="pill" data-tone="warning">Missing IPI</span>') +
                      '<span class="muted">' + esc(x.basis) + (x.territory ? (' · ' + esc(x.territory)) : '') + '</span>' +
                    '</div>' +
                  '</td>' +
                  '<td><span class="pill">' + esc(x.role) + '</span></td>' +
                  '<td class="num">' + (x.pr == null ? '—' : (Number(x.pr) / 100).toFixed(2) + '%') + '</td>' +
                  '<td class="num">' + (x.mr == null ? '—' : (Number(x.mr) / 100).toFixed(2) + '%') + '</td>' +
                '</tr>'
              ).join('') +
              '</tbody><tfoot><tr><td colspan="2">Total Ownership (' + sumPool.length + ' interests)</td><td class="num">' + (totPr / 100).toFixed(2) + '%</td><td class="num">' + (totMr / 100).toFixed(2) + '%</td></tr></tfoot></table></div>'
            : '<p class="note">No publishing interests recorded.</p>') +
          '</section>';
        html += listing('Linked Recordings (' + linkedRecordings.length + ')', linkedRecordings, (x, idx) => {
          const tk = x.registrazione_id || x.isrc_normalized || x.titolo;
          const dur = x.durata_sec ? formatDuration(x.durata_sec) : '—';
          return '<div class="track-row-left">' +
            '<button type="button" class="inline-play-btn work-rec-play-btn" data-rec-idx="' + idx + '" data-track-key="' + esc(tk) + '" title="Play recording master">▶</button>' +
            related('Recordings', x, 'registrazione_id', 'titolo') +
            (x.artista_nome ? '<span style="color:var(--muted);font-size:12px">by ' + esc(x.artista_nome) + '</span>' : '') +
          '</div>' +
          '<div class="track-row-right">' +
            (x.isrc_normalized ? '<span class="pill-code" title="Click to copy">' + esc(x.isrc_normalized) + '</span>' : '') +
            '<span class="deck-time">' + esc(dur) + '</span>' +
          '</div>';
        });
        html += '</section>';

        // Level 3: Technical & Compliance (Expandable)
        const codesList = d.codici_opera || [];
        html += '<details class="tech-details"><summary>Level 3 · Technical, Society Codes &amp; Sync Registers</summary>' +
          renderMetaGrid([
            ['Work ID', wrk.opera_id, { code: true }],
            ['Client Tenant', wrk.cliente_id, { code: true }],
            ['Language', wrk.lingua || 'IT'],
            ['Record Revision', 'v' + (wrk.version || 1)],
            ['Client Register', d.replicas?.client || 'Unconnected', { pill: true, tone: statusTone(d.replicas?.client) }],
            ['Master Register', d.replicas?.master || 'Unconnected', { pill: true, tone: statusTone(d.replicas?.master) }]
          ]) +
          (codesList.length ? listing('Registered Society Codes (' + codesList.length + ')', codesList, (c) =>
            '<span><strong>' + esc(c.ente) + '</strong> · ' + esc(c.tipo) + '</span><span class="pill-code" title="Click to copy">' + esc(c.codice) + '</span>'
          ) : '') +
        '</details>';
      }
    }

    // 2. ZAV Package Snapshot Detail
    if (selected === 'Issued revisions') {
      const receipts = r.receipts || [];
      html += '<div class="receipt-box">' +
        '<div><strong>Manifest SHA-256:</strong> <span class="pill-code">' + esc(r.manifest_sha256 || '—') + '</span></div>' +
        '<div style="margin-top:6px"><strong>Package SHA-256:</strong> <span class="pill-code">' + esc(r.package_sha256 || '—') + '</span></div>' +
        '<div style="margin-top:6px"><strong>Signing Key ID (Ed25519):</strong> <span class="pill-code">' + esc(r.key_identifier || '—') + '</span></div>' +
        (r.revocation_reason ? '<div style="margin-top:6px;color:#ff8e88"><strong>Revoked:</strong> ' + esc(r.revocation_reason) + ' (' + esc(r.revoked_at || '') + ')</div>' : '') +
      '</div>';
      html += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0">' +
        '<button type="button" class="primary" id="dlZavBtn">Download ' + esc(r.profile || '.zav') + '</button>' +
        '<button type="button" id="inspectZavBtn">Verify Signature &amp; Online Status</button>' +
        '<button type="button" id="emitNextRevBtn">+ Emit Next Revision / Delta</button>' +
        (isGlobalAdmin && r.state !== 'revoked' ? '<button type="button" class="danger" id="revokeZavBtn">Revoke Revision</button>' : '') +
      '</div><output id="zavDetailOut"></output>';
      html += listing('Double-Check Gate Receipts (' + receipts.length + ')', receipts, (rc) =>
        '<div><strong>' + esc(rc.message_id) + '</strong> · <span class="pill-code">' + esc(rc.profile) + '</span> · ' + esc(rc.diagnostics) + '</div>' +
        '<span class="pill" data-tone="' + (rc.is_valid ? 'success' : 'danger') + '">' + (rc.is_valid ? 'VALID' : 'FAILED') + '</span>'
      );
      if (r.public_manifest) {
        html += '<section class="section"><h2>Public Manifest Sheet</h2><pre class="receipt-box" style="overflow:auto;max-height:220px">' + esc(JSON.stringify(r.public_manifest, null, 2)) + '</pre></section>';
      }
    }

    // 3. ZAV Agreement Detail (7 Forms + Version Lifecycle + NFT Mint)
    if (selected === 'Contracts (7 forms)') {
      html += '<div class="receipt-box">' +
        '<div><strong>Document SHA-256:</strong> <span class="pill-code">' + esc(r.document_sha256) + '</span></div>' +
        '<div style="margin-top:6px"><strong>Initiator:</strong> ' + esc(r.initiator_name || r.initiator_id) + ' (' + esc(r.initiator_id) + ') &nbsp;→&nbsp; <strong>Partner:</strong> ' + esc(r.partner_name || r.partner_id) + ' (' + esc(r.partner_id) + ')</div>' +
      '</div>';
      html += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0">' +
        (r.status === 'proposed' ? '<button type="button" class="primary" id="acceptAgrBtn">✓ Accept v' + esc(r.version) + ' as Partner (' + esc(r.partner_id) + ')</button>' : '') +
        '<button type="button" id="amendAgrBtn">✎ Amend Terms (Creates v' + esc(Number(r.version) + 1) + ')</button>' +
        '<button type="button" id="grantFromAgrBtn">Issue Territorial Right Grant</button>' +
        (r.status === 'accepted' ? '<button type="button" id="mintNftBtn">⛓ Mint ERC-5192 Soulbound Attestation</button>' : '') +
      '</div><output id="agrDetailOut"></output>';
      html += '<section class="section"><h2>Versioned Terms Payload</h2><pre class="receipt-box" style="overflow:auto;max-height:220px">' + esc(JSON.stringify(r.terms || {}, null, 2)) + '</pre></section>';
    }

    // 4. Neutral Dispute Room Detail
    if (selected === 'Neutral rooms') {
      const props = r.proposals || [];
      const msgs = r.messages || [];
      html += '<div class="receipt-box">' +
        '<div><strong>Surgical Isolation:</strong> Only <strong>' + esc(r.disputed_share) + '%</strong> suspended in <span class="pill-code">' + esc((r.territories || []).join(', ')) + '</span> · <strong>' + esc(r.unfrozen_catalog_share) + '%</strong> of catalog remains active & payable.</div>' +
        '<div style="margin-top:6px"><strong>Interested Claimants (Unanimous Consent Required):</strong> ' + (r.participants || []).map((p) => '<span class="pill-code">' + esc(p) + '</span>').join(' ') + '</div>' +
        '<div style="margin-top:6px"><strong>Evidence SHA-256:</strong> <span class="pill-code">' + esc(r.evidence_sha256) + '</span></div>' +
      '</div>';
      html += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0">' +
        (r.status !== 'settled' ? '<button type="button" class="primary" id="newDisputePropBtn">+ Submit Settlement Proposal / Counterproposal</button>' : '') +
      '</div><output id="disputeOut"></output>';

      html += listing('Versioned Settlement Proposals (' + props.length + ')', props, (pr) =>
        '<div>' +
          '<strong>v' + esc(pr.version) + '</strong> (' + esc(pr.effective_mode) + ' from ' + esc(pr.effective_date) + ') · Splits: <span class="pill-code">' + esc(JSON.stringify(pr.shares_breakdown)) + '</span>' +
          '<div style="font-size:11.5px;color:var(--muted);margin-top:3px">Approved by: ' + esc((pr.approvals || []).join(', ') || 'none') +
          (pr.pending_parties && pr.pending_parties.length ? (' · Pending: ' + esc(pr.pending_parties.join(', '))) : '') + '</div>' +
        '</div>' +
        '<div class="track-row-right">' +
          '<span class="pill" data-tone="' + statusTone(pr.status) + '">' + esc(pr.status) + '</span>' +
          (pr.status === 'pending' && pr.pending_parties && pr.pending_parties.length
            ? pr.pending_parties.map((pt) => '<button type="button" data-approve-ver="' + pr.version + '" data-approve-party="' + esc(pt) + '" class="primary" style="padding:5px 9px;font-size:11.5px">✓ Approve (' + esc(pt) + ')</button>').join(' ') +
              ' <button type="button" data-reject-ver="' + pr.version + '" data-reject-party="' + esc(pr.pending_parties[0]) + '" class="danger" style="padding:5px 9px;font-size:11.5px">✕ Reject</button>'
            : '') +
        '</div>'
      );

      html += '<section class="section"><h2>Neutral Audit Chat (Informative Only — Does Not Transfer Rights)</h2>' +
        '<div class="chat-thread">' +
          (msgs.length ? msgs.map((m) => '<div class="chat-msg"><strong>' + esc(m.sender_id) + '</strong> <span style="color:var(--muted);font-size:11px">' + esc(m.created_at) + '</span><div>' + esc(m.message_text) + '</div></div>').join('') : '<p class="note" style="margin:4px">No messages recorded yet.</p>') +
        '</div>' +
        '<form id="disputeMsgForm" class="fields" style="margin-top:10px">' +
          '<label style="max-width:170px">Participant<select name="sender_id">' + (r.participants || []).map((pt) => '<option value="' + esc(pt) + '">' + esc(pt) + '</option>').join('') + '</select></label>' +
          '<label class="wide">Audit note / message<input name="text" required placeholder="Record negotiation note…"></label>' +
          '<button type="submit" style="height:36px">Send Note</button>' +
        '</form>' +
      '</section>';
    }

    // 5. Durable Ledger Adjustment Detail
    if (selected === 'Ledger adjustments') {
      html += '<div class="receipt-box">' +
        '<div><strong>Origin Idempotency Key:</strong> <span class="pill-code">' + esc(r.origin_key) + '</span></div>' +
        '<div style="margin-top:6px"><strong>Settled Retroactive Shares:</strong> <span class="pill-code">' + esc(JSON.stringify(r.settled_shares || {})) + '</span></div>' +
      '</div>';
      if (r.status === 'pending') {
        html += '<form id="applyAdjForm" class="fields" style="margin-top:12px">' +
          '<label class="wide">Target Suspended Royalty Line ID (riga_id)<input name="riga_id" required placeholder="e.g. L-00001"></label>' +
          '<button type="submit" class="primary" style="height:36px">Apply Rectification to Ledger</button>' +
        '</form><output id="adjOut"></output>';
      }
    }

    // 6. Beneficiary Statement Extract Detail
    if (selected === 'Beneficiaries') {
      html += listing('Allocated Royalty Lines (' + (r.righe || []).length + ')', r.righe || [], (al) =>
        '<div><strong>' + esc(al.riga_id) + '</strong> · ' + esc(al.registrazione_titolo || al.registrazione_id) + ' <span class="pill-code">' + esc(al.isrc_test) + '</span></div>' +
        '<div class="track-row-right"><span class="pill">' + esc(al.quota_percento) + '%</span> <strong>€ ' + esc(Number(al.importo_spettante).toFixed(2)) + '</strong></div>'
      );
    }

    // 7. Global Admin Approval Gate Detail
    if (selected === 'Approvals') {
      if (isGlobalAdmin) {
        html += '<section class="section"><h2>Global Admin Approval Gate</h2>' +
          '<form id="adminApproveForm" style="display:grid;gap:10px">' +
            '<div class="fields">' +
              '<label>Module Action<select name="module_action"><option value="ern_delivery">ern_delivery (DDEX ERN)</option><option value="cwr_deposit">cwr_deposit (CISAC CWR)</option><option value="royalty_close">royalty_close</option><option value="inps_clearance">inps_clearance</option></select></label>' +
              '<label>Recipient Society / DPID<input name="recipient" value="PADPIDADSPTEST"></label>' +
            '</div>' +
            '<label>Exact Payload SHA-256 (64 hex chars)<input name="payload_sha256" minlength="64" maxlength="64" placeholder="Optional 64-char SHA-256 digest from ERN/CWR export"></label>' +
            '<div style="display:flex;gap:8px;margin-top:4px">' +
              '<button type="submit" data-decision="approve" class="primary">Approve Submission</button>' +
              '<button type="submit" data-decision="reject" class="danger">Reject Submission</button>' +
            '</div>' +
            '<output id="approveOut"></output>' +
          '</form></section>';
      } else {
        html += '<p class="note">External dispatch and final accounting approvals are reserved for Global Admin.</p>';
      }
    }

    const inspTitleText = value(r, cols[0]?.[1]) !== '—' ? value(r, cols[0]?.[1]) : entityTypeLabel(selected);
    let inspHeaderHtml = '';
    if (modalHistory.length > 0) {
      const prev = modalHistory[modalHistory.length - 1];
      inspHeaderHtml += '<button type="button" id="inspBackBtn">← ' + esc(entityTypeLabel(prev.tab)) + '</button>';
    }
    inspHeaderHtml += '<span class="modal-crumb-badge">' + esc(entityTypeLabel(selected)) + '</span><span>' + esc(inspTitleText) + '</span>';

    if (typeof window.oma2OpenInspector === 'function') {
      window.oma2OpenInspector(inspHeaderHtml, html, { rowIndex: resolvedRowIdx, entityId: key ? r[key] : '' });
      if ($('inspBackBtn')) $('inspBackBtn').onclick = () => popModalHistory();
    } else {
      modal(inspTitleText, html);
    }
    const detailRoot = $('inspBody') || $('body');

    // Bindings after inspector render
    if (selected === 'Products') {
      if ($('exportReleaseCsv')) $('exportReleaseCsv').onclick = () => exportCatalogCsv('releases', { id: r.uscita_id });
    }
    if (selected === 'Recordings') {
      if ($('exportRecCsv')) $('exportRecCsv').onclick = () => exportCatalogCsv('recordings', { id: r.registrazione_id });
      if ($('addRecToPlaylistBtn')) $('addRecToPlaylistBtn').onclick = () => openAddToPlaylistModal([r.registrazione_id]);
      if ($('emitZavFromRec')) $('emitZavFromRec').onclick = () => {
        const firstRel = (r.presente_nelle_uscite && r.presente_nelle_uscite[0]?.uscita_id) || '';
        openEmitZavModal(firstRel ? { release_ids: [firstRel] } : {});
      };
    }
    if (selected === 'Works') {
      if ($('editwork')) $('editwork').onclick = () => createWork(r, workShares);
      if ($('exportWorkCsv')) $('exportWorkCsv').onclick = () => exportCatalogCsv('works', { id: r.opera_id });
      if ($('exportSingleCwr')) $('exportSingleCwr').onclick = () => openCwrExportModal([r.opera_id]);
      if ($('emitZavFromWork')) $('emitZavFromWork').onclick = () => openEmitZavModal({ work_ids: [r.opera_id] });
      detailRoot.querySelectorAll('.work-rec-play-btn').forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          const rec = linkedRecordings[Number(btn.getAttribute('data-rec-idx') || 0)];
          if (rec && typeof toggleTrackPlayback === 'function') toggleTrackPlayback(rec, {});
        };
      });
      if (typeof syncAllPlayerViews === 'function') syncAllPlayerViews();
    }

    if (selected === 'Issued revisions') {
      const out = $('zavDetailOut');
      if ($('dlZavBtn')) {
        $('dlZavBtn').onclick = async () => {
          out.textContent = 'Downloading authenticated ZAV container…';
          try {
            const dl = await downloadAuthenticatedBinary('/api/zav/packages/' + encodeURIComponent(r.package_id) + '/' + r.revision + '/download', r.package_id + '_rev' + r.revision + '.zav');
            out.textContent = '✓ Downloaded ' + dl.filename + ' · SHA-256: ' + dl.sha256;
          } catch (e) {
            out.textContent = e.message;
          }
        };
      }
      if ($('inspectZavBtn')) {
        $('inspectZavBtn').onclick = async () => {
          out.textContent = 'Verifying Ed25519 signature & live revocation status…';
          try {
            const ins = await apiPostJson('zav/packages/inspect', { package_id: r.package_id, revision: r.revision });
            out.textContent = (ins.is_signature_valid ? '✓ VALID: ' : '✕ INVALID: ') + ins.diagnostics + ' · Latest rev: ' + ins.latest_revision + (ins.has_update ? ' (Update available)' : ' (Current)');
          } catch (e) {
            out.textContent = e.message;
          }
        };
      }
      if ($('emitNextRevBtn')) {
        $('emitNextRevBtn').onclick = () => openEmitZavModal({
          package_id: r.package_id,
          package_type: 'delta',
          release_ids: r.release_ids || [],
          work_ids: r.work_ids || [],
          recipient: r.recipient || 'PARTNER-DEFAULT'
        });
      }
      if ($('revokeZavBtn')) {
        $('revokeZavBtn').onclick = async () => {
          const reason = prompt('Enter administrative revocation reason for ' + r.package_id + ' rev ' + r.revision + ':', 'Superseded / administrative revocation');
          if (!reason) return;
          try {
            await apiPostJson('zav/packages/revoke', { package_id: r.package_id, revision: r.revision, reason });
            $('detail').close();
            await load();
          } catch (e) {
            out.textContent = e.message;
          }
        };
      }
    }

    if (selected === 'Contracts (7 forms)') {
      const out = $('agrDetailOut');
      if ($('acceptAgrBtn')) {
        $('acceptAgrBtn').onclick = async () => {
          try {
            await apiPostJson('zav/agreements', { action: 'accept', agreement_id: r.agreement_id, version: r.version, partner_id: r.partner_id });
            $('detail').close();
            await load();
          } catch (e) {
            out.textContent = e.message;
          }
        };
      }
      if ($('amendAgrBtn')) {
        $('amendAgrBtn').onclick = () => openAmendAgreementModal(r);
      }
      if ($('grantFromAgrBtn')) {
        $('grantFromAgrBtn').onclick = () => openGrantRightModal(r);
      }
      if ($('mintNftBtn')) {
        $('mintNftBtn').onclick = () => openMintNftModal(r);
      }
    }

    if (selected === 'Neutral rooms') {
      const out = $('disputeOut');
      if ($('newDisputePropBtn')) {
        $('newDisputePropBtn').onclick = () => openDisputeProposalModal(r);
      }
      $('body').querySelectorAll('[data-approve-ver]').forEach((btn) => {
        btn.onclick = async () => {
          try {
            const ver = Number(btn.getAttribute('data-approve-ver'));
            const party = btn.getAttribute('data-approve-party');
            const res = await apiPostJson('zav/disputes', { action: 'approve', case_id: r.case_id, version: ver, party_id: party });
            out.textContent = res.status === 'settled'
              ? ('✓ Unanimous consent reached! Dispute settled.' + (res.durable_instruction ? (' Queued ledger instruction ' + res.durable_instruction.instruction_id) : ''))
              : ('Recorded approval from ' + party + '. Pending: ' + (res.pending_parties || []).join(', '));
            await load();
            const refreshed = items.find((x) => x.case_id === r.case_id);
            if (refreshed) setTimeout(() => details(refreshed, true), 500);
          } catch (e) {
            out.textContent = e.message;
          }
        };
      });
      $('body').querySelectorAll('[data-reject-ver]').forEach((btn) => {
        btn.onclick = async () => {
          const reason = prompt('Formal rejection reason:', 'Proposed split does not reflect signed schedule');
          if (!reason) return;
          try {
            await apiPostJson('zav/disputes', {
              action: 'reject',
              case_id: r.case_id,
              version: Number(btn.getAttribute('data-reject-ver')),
              party_id: btn.getAttribute('data-reject-party'),
              reason
            });
            await load();
            const refreshed = items.find((x) => x.case_id === r.case_id);
            if (refreshed) details(refreshed, true);
          } catch (e) {
            out.textContent = e.message;
          }
        };
      });
      const msgForm = $('disputeMsgForm');
      if (msgForm) {
        msgForm.onsubmit = async (e) => {
          e.preventDefault();
          try {
            await apiPostJson('zav/disputes', {
              action: 'message',
              case_id: r.case_id,
              sender_id: msgForm.elements.sender_id.value,
              text: msgForm.elements.text.value.trim()
            });
            await load();
            const refreshed = items.find((x) => x.case_id === r.case_id);
            if (refreshed) details(refreshed, true);
          } catch (err) {
            out.textContent = err.message;
          }
        };
      }
    }

    if (selected === 'Ledger adjustments' && $('applyAdjForm')) {
      $('applyAdjForm').onsubmit = async (e) => {
        e.preventDefault();
        const out = $('adjOut');
        try {
          const rigaId = e.currentTarget.elements.riga_id.value.trim();
          const res = await apiPostJson('zav/disputes', { action: 'apply_adjustment', instruction_id: r.instruction_id, riga_id: rigaId });
          out.textContent = '✓ Ledger rectification ' + res.status + ' on ' + res.riga_id;
          await load();
        } catch (err) {
          out.textContent = err.message;
        }
      };
    }

    if (selected === 'Approvals' && $('adminApproveForm')) {
      let chosenDecision = 'approve';
      $('adminApproveForm').querySelectorAll('button[data-decision]').forEach((b) => {
        b.onclick = () => { chosenDecision = b.getAttribute('data-decision'); };
      });
      $('adminApproveForm').onsubmit = async (e) => {
        e.preventDefault();
        const f = e.currentTarget;
        const out = $('approveOut');
        try {
          await apiPostJson('approve', {
            approval_id: r.approval_id,
            action: chosenDecision,
            module_action: f.elements.module_action.value,
            recipient: f.elements.recipient.value.trim(),
            payload_sha256: f.elements.payload_sha256.value.trim()
          });
          $('detail').close();
          await load();
        } catch (err) {
          out.textContent = err.message;
        }
      };
    }

    if (media) {
      bindAssets(selected === 'Products' ? 'release' : 'recording', r, media, tracklist);
    }
  } catch (err) {
    modal('Record unavailable', '<p>' + esc(err.message || 'Close this window and try again.') + '</p>');
  }
}

/* ==========================================================================
   Action Workflows: Publishing CWR, ZAV Packager/Decoder, Agreements, Disputes, Royalties
   ========================================================================== */
function openNewRecordingModal() {
  resetModalHistory();
  modal('New recording', '<form id="recordForm"><label>Recording title<input name="title" required></label><div class="fields"><label>ISRC<input name="isrc" required placeholder="IT... or ZZTST..."></label><label>Duration (seconds)<input name="duration" type="number" step="1" min="1" required value="180"></label></div><div class="fields"><label>Catalog ID<input name="catalog_id" required placeholder="CAT-00001"></label><label>Artist Subject ID<input name="artist_id" required placeholder="S-00001"></label></div><label>Publishing work<select name="choice"><option value="existing">Link existing work(s)</option><option value="new">Create a new draft work</option></select></label><label id="workIds">Work IDs in performance order, separated by commas<input name="ids" required placeholder="O-00001"></label><output></output><button class="primary" type="submit">Save recording</button></form>');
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
      await apiPostJson('recordings', p);
      $('detail').close();
      navigate('Catalog', 'Recordings');
      $('search').value = p.isrc.replaceAll('-', '');
      await load();
    } catch (err) {
      f.querySelector('output').textContent = err.message || 'Check the ISRC, catalog, artist and work IDs.';
    }
  };
}

function createWork(existing = null, prior = []) {
  modal(existing ? 'Edit work' : 'New work', '<form id="workForm"><label>Work title<input name="title" required maxlength="250"></label><label>ISWC (when assigned)<input name="iswc" placeholder="T1234567890"></label><div id="workSplitValidator" class="live-validator-box" data-tone="warning"><span>Add publishing interests summing to 100.00% PR / MR</span><strong>PR 0.00% · MR 0.00%</strong></div><div id="interests"></div><button type="button" id="add">+ Add publishing interest</button><p class="note">Shares are stored in 5-character CISAC CWR cent-points (e.g. 50.00% → 05000, 16.67% → 01667).</p><output></output><button class="primary" type="submit">Save work</button></form>');
  const f = $('workForm'), id = existing?.opera_id || crypto.randomUUID();
  f.elements.title.value = existing?.titolo || '';
  f.elements.iswc.value = existing?.iswc_test || '';
  const updateLiveSplitValidator = () => {
    const box = $('workSplitValidator');
    if (!box) return;
    let pr = 0, mr = 0, pubPr = 0, count = 0;
    const pubRoles = new Set(['E', 'SE', 'AM', 'ES', 'PA', 'AQ']);
    f.querySelectorAll('fieldset').forEach((fs) => {
      const basis = fs.querySelector('[name="basis"]')?.value || 'ownership';
      if (basis !== 'ownership') return;
      count++;
      const role = fs.querySelector('[name="role"]')?.value || '';
      const pVal = Math.round(Number(fs.querySelector('[name="PR"]')?.value || 0) * 100);
      const mVal = Math.round(Number(fs.querySelector('[name="MR"]')?.value || 0) * 100);
      if (!Number.isNaN(pVal)) {
        pr += pVal;
        if (pubRoles.has(role)) pubPr += pVal;
      }
      if (!Number.isNaN(mVal)) mr += mVal;
    });
    const issues = [];
    if (count === 0) issues.push('No ownership interests');
    else {
      if (pr !== 10000) issues.push('PR must equal 100.00%');
      if (mr !== 10000) issues.push('MR must equal 100.00%');
      if (pubPr > 5000) issues.push('Publisher PR ' + (pubPr / 100).toFixed(2) + '% exceeds 50.00% CISAC cap');
    }
    const tone = issues.length === 0 ? 'success' : (pr === 10000 && mr === 10000 ? 'warning' : 'danger');
    box.setAttribute('data-tone', tone);
    box.innerHTML = '<span>' + (issues.length ? esc(issues.join(' · ')) : 'CISAC CWR v2.2 ownership shares balanced') + '</span><strong>PR ' + (pr / 100).toFixed(2) + '% · MR ' + (mr / 100).toFixed(2) + '% · Pub ' + (pubPr / 100).toFixed(2) + '%</strong>';
  };
  $('add').onclick = () => {
    const el = document.createElement('fieldset');
    el.className = 'section';
    el.innerHTML = '<legend>Publishing interest</legend><div class="fields"><label>Party Subject ID<input name="party" required placeholder="S-00001"></label><label>Role<select name="role"><option>C</option><option>A</option><option>CA</option><option>E</option><option>SE</option><option>AM</option></select></label><label>Share type<select name="basis"><option>ownership</option><option>collection</option></select></label><label>Territory (ISO/TIS)<input name="territory" placeholder="IT or 0836"></label></div><div class="fields">' + ['PR', 'MR', 'SR'].map((k) => '<label>' + k + ' share (%)<input type="number" step=".01" min="0" max="100" name="' + k + '"></label>').join('') + '</div><button type="button">Remove</button>';
    el.querySelector('button').onclick = () => { el.remove(); updateLiveSplitValidator(); };
    el.addEventListener('input', updateLiveSplitValidator);
    el.addEventListener('change', updateLiveSplitValidator);
    $('interests').append(el);
    updateLiveSplitValidator();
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
  updateLiveSplitValidator();
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    const interests = [...f.querySelectorAll('fieldset')].map((e) => {
      const val = (n) => e.querySelector('[name="' + n + '"]').value;
      const cents = (n) => val(n) === '' ? null : Math.round(Number(val(n)) * 100);
      return { party_id: val('party').trim(), role: val('role'), basis: val('basis'), territory: val('territory').trim(), pr: cents('PR'), mr: cents('MR'), sr: cents('SR') };
    });
    try {
      await apiPostJson('works', { work_id: id, title: f.elements.title.value, iswc: f.elements.iswc.value, expected_version: existing?.version || 0, interests });
      $('detail').close();
      navigate('Publishing', 'Works');
      $('search').value = id;
      await load();
    } catch (err) {
      f.querySelector('output').textContent = err.message || 'Could not save. Check party IDs, rights and territory.';
    }
  };
}

function openCwrExportModal(prefillWorks = []) {
  resetModalHistory();
  modal('Export CISAC CWR v2.2 (.V22)', '<form id="cwrGenForm"><p class="note">Generates fixed-width CISAC CWR v2.2 records (HDR/GRH/NWR/SPU/SPT/SWR/SWT/GRT/TRL). Non-test dispatch requires Global Admin SHA-256 snapshot approval.</p><label>Work IDs (comma-separated, leave blank for first tenant works)<input name="work_ids" value="' + esc(prefillWorks.join(', ')) + '" placeholder="O-00001, O-00005"></label><div class="fields"><label>Receiving Society<select name="recipient"><option>SIAE</option><option>SACEM</option><option>GEMA</option><option>PRS</option><option>ASCAP</option></select></label><label>Sender IPI<input name="sender_ipi" required value="00123456789"></label></div><div class="fields"><label>Sender Publisher Name<input name="sender_name" required value="OMA EDIZIONI MUSICALI SRL"></label><label>Dispatch Mode<select name="mode"><option value="test">Test / Staging Filing (.V22)</option><option value="live">Official External Deposit (Requires Admin SHA-256 Gate)</option></select></label></div><output id="cwrOut"></output><button type="submit" class="primary">Generate & Download .V22</button></form>');
  $('cwrGenForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('cwrOut');
    const workIds = f.elements.work_ids.value.split(',').map((s) => s.trim()).filter(Boolean);
    out.textContent = 'Building CISAC CWR v2.2 fixed-width file…';
    try {
      const res = await fetch(getEndpointUrl('/api/cwr/generate'), {
        method: 'POST',
        headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          work_ids: workIds,
          recipient: f.elements.recipient.value,
          sender_ipi: f.elements.sender_ipi.value.trim(),
          sender_name: f.elements.sender_name.value.trim(),
          test_mode: f.elements.mode.value === 'test'
        })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw Error((err.error || 'CWR generation failed') + (err.detail ? (' — ' + err.detail) : ''));
      }
      const sha = res.headers.get('X-Payload-SHA256') || '';
      const disp = res.headers.get('Content-Disposition') || '';
      const fname = (disp.match(/filename="([^"]+)"/) || [])[1] || 'OMA_EXPORT.V22';
      const blob = await res.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
      out.textContent = '✓ Downloaded ' + fname + (sha ? (' · Payload SHA-256: ' + sha) : '');
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openCwrAckModal() {
  resetModalHistory();
  modal('Process Society CWR ACK File', '<form id="cwrAckForm"><p class="note">Upload or paste a CISAC CWR acknowledgement (.ACK / .V22). Malformed headers/trailers or cross-tenant works are quarantined with zero DB mutations.</p><label class="picker" style="margin-bottom:8px">Load .ACK file from disk<input type="file" id="ackFilePicker" accept=".ack,.v22,.txt"></label><label>Raw CWR ACK Records<textarea name="ack_text" rows="7" required placeholder="HDR...&#10;GRH...&#10;ACK...&#10;GRT...&#10;TRL..."></textarea></label><output id="ackOut"></output><button type="submit" class="primary">Validate &amp; Apply ACK</button></form><div id="ackResultBox"></div>');
  const f = $('cwrAckForm');
  $('ackFilePicker').onchange = async (e) => {
    const file = e.target.files[0];
    if (file) f.elements.ack_text.value = await file.text();
  };
  f.onsubmit = async (e) => {
    e.preventDefault();
    const out = $('ackOut'), box = $('ackResultBox');
    out.textContent = 'Parsing & verifying batch correlation…';
    try {
      const res = await apiPostJson('cwr/ack', { ack_text: f.elements.ack_text.value });
      out.textContent = res.updates?.applied ? '✓ ACK applied cleanly.' : ('⚠ Quarantined: ' + (res.updates?.error || 'No mutations applied.'));
      box.innerHTML = '<pre class="receipt-box" style="overflow:auto;max-height:220px">' + esc(JSON.stringify(res, null, 2)) + '</pre>';
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openEmitZavModal(prefill = {}) {
  resetModalHistory();
  modal('Emit ZAV Package (.zav / .zavlight / .zavdelta)', '<form id="emitZavForm"><p class="note">Every revision must pass both <strong>DDEX ERN 4.3.2 XMLSchema</strong> and <strong>CISAC CWR v2.2</strong> validation before Ed25519 signing and AES-256-GCM encryption.</p><div class="fields"><label>Package ID (leave blank for new, or specify to increment revision)<input name="package_id" value="' + esc(prefill.package_id || '') + '" placeholder="Auto-generated e.g. ZAV-C-00007-..."></label><label>Container Profile<select name="package_type"><option value="full"' + (prefill.package_type === 'full' ? ' selected' : '') + '>Full (.zav · Encrypted payload and encrypted WAV/FLAC masters)</option><option value="light"' + (!prefill.package_type || prefill.package_type === 'light' ? ' selected' : '') + '>Light (.zavlight · SHA-256 master references)</option><option value="delta"' + (prefill.package_type === 'delta' ? ' selected' : '') + '>Mandate Delta (.zavdelta · 0 audio bytes)</option></select></label></div><div class="fields"><label>Release IDs (comma-separated)<input name="release_ids" value="' + esc((prefill.release_ids || []).join(', ')) + '" placeholder="e.g. U-DS-..."></label><label>Work IDs (optional, auto-resolved from tracklist if blank)<input name="work_ids" value="' + esc((prefill.work_ids || []).join(', ')) + '" placeholder="e.g. O-DS-..."></label></div><div class="fields"><label>Partner / Recipient ID<input name="recipient" required value="' + esc(prefill.recipient || 'PARTNER-SUBPUB-EU') + '"></label><label>Deal Territory (ISO-2)<input name="territory" required minlength="2" maxlength="2" value="FR"></label><label>CWR Society Profile<select name="recipient_society"><option>SIAE</option><option>SACEM</option><option>GEMA</option></select></label></div><output id="emitZavOut"></output><button type="submit" class="primary">Validate &amp; Emit Signed Package</button></form><div id="emitZavReceipts"></div>');
  $('emitZavForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('emitZavOut'), rbox = $('emitZavReceipts');
    const rels = f.elements.release_ids.value.split(',').map((s) => s.trim()).filter(Boolean);
    const wrks = f.elements.work_ids.value.split(',').map((s) => s.trim()).filter(Boolean);
    out.textContent = 'Executing ERN 4.3.2 XSD + CWR v2.2 validation & Ed25519 signing…';
    rbox.innerHTML = '';
    try {
      const res = await apiPostJson('zav/packages/emit', {
        package_id: f.elements.package_id.value.trim() || undefined,
        package_type: f.elements.package_type.value,
        release_ids: rels,
        work_ids: wrks,
        recipient: f.elements.recipient.value.trim(),
        territory: f.elements.territory.value.trim(),
        recipient_society: f.elements.recipient_society.value
      });
      out.textContent = '✓ Emitted ' + res.package_id + ' rev ' + res.revision + ' (' + res.byte_size.toLocaleString('en-US') + ' bytes) · Key: ' + res.key_id;
      rbox.innerHTML =
        '<div class="receipt-box">' +
          '<div><strong>Package SHA-256:</strong> <span class="pill-code">' + esc(res.package_sha256) + '</span></div>' +
          '<div style="margin-top:8px"><button type="button" class="primary" id="dlJustEmittedBtn">⬇ Download ' + esc(res.package_id) + ' (rev ' + esc(res.revision) + ')</button></div>' +
        '</div>' +
        listing('Validation Receipts', res.receipts || [], (rc) =>
          '<div><strong>' + esc(rc.message_id) + '</strong> · ' + esc(rc.diagnostics) + '</div><span class="pill" data-tone="success">PASS</span>'
        );
      $('dlJustEmittedBtn').onclick = () => downloadAuthenticatedBinary(res.download_endpoint, res.package_id + '_rev' + res.revision + '.zav');
      if (area === 'ZAV Packages' && tab === 'Issued revisions') load();
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function renderWorkstationDecoderPanel() {
  $('gridSection').hidden = true;
  const box = $('contextSummary');
  box.hidden = false;
  box.innerHTML =
    '<section class="panel" style="padding:22px 24px" data-testid="workstation-decoder-panel">' +
      '<h2 style="margin:0 0 6px;font-family:var(--font-display);font-size:24px;font-weight:700;letter-spacing:-0.02em">ZAV Workstation Decoder &amp; Recipient Verifier</h2>' +
      '<p class="note" style="margin:0 0 16px">Inspect any local <code>.zav</code>, <code>.zavlight</code> or <code>.zavdelta</code> file (or check an issued package ID &amp; revision) against OMA live Ed25519 keys, master-base compatibility, and package/artwork revocation state.</p>' +
      '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:18px">' +
        '<form id="decodeFileForm" class="receipt-box" style="margin:0">' +
          '<strong style="display:block;margin-bottom:8px">1. Decode Local Container File (Public SHA-256 Verify)</strong>' +
          '<label class="picker">Select .zav / .zavlight / .zavdelta<input type="file" id="zavFileInput" accept=".zav,.zavlight,.zavdelta,.zip"></label>' +
          '<p class="note" id="selectedZavFileName" style="margin:8px 0">No file selected.</p>' +
          '<button type="submit" class="primary" id="decodeFileSubmitBtn">Verify &amp; Open Container</button>' +
        '</form>' +
        '<form id="decodeIdForm" class="receipt-box" style="margin:0">' +
          '<strong style="display:block;margin-bottom:8px">2. Check Issued Package Status / Decode by ID</strong>' +
          '<div class="fields">' +
            '<label>Package ID<input name="package_id" id="decodePkgIdInput" required placeholder="ZAV-C-00001-..."></label>' +
            '<label style="max-width:95px">Revision<input name="revision" id="decodePkgRevInput" type="number" min="1" value="1" required></label>' +
          '</div>' +
          '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">' +
            '<button type="submit" id="decodeIdSubmitBtn" class="primary">Check Live Status &amp; Decode</button>' +
            '<button type="button" id="decodePublicStatusBtn">Public Status Only (Guest)</button>' +
          '</div>' +
        '</form>' +
      '</div>' +
      '<output id="decoderOut" data-testid="decoder-out" style="margin-top:14px"></output>' +
      '<div id="decoderResult" data-testid="decoder-result"></div>' +
    '</section>';

  let pickedFile = null;
  $('zavFileInput').onchange = (e) => {
    pickedFile = e.target.files[0] || null;
    if (pickedFile) $('decodeFileForm').requestSubmit();
    $('selectedZavFileName').textContent = pickedFile ? (pickedFile.name + ' (' + pickedFile.size.toLocaleString('en-US') + ' bytes)') : 'No file selected.';
  };

  const renderDecoded = (ins) => {
    const pm = ins.public_manifest || {};
    const revLocal = ins.revision ?? ins.client_revision ?? '?';
    const revLatest = ins.latest_revision ?? revLocal;
    const isPkgRevoked = Boolean(ins.is_revoked || ins.package_revoked);
    const isArtRevoked = Boolean(ins.artwork_revoked || ins.latest_artwork_revoked);
    const reqFullRev = ins.required_base_full_revision;
    const reqFullArtRev = Boolean(ins.required_base_full_artwork_revoked);
    const mbStatus = ins.master_base_status || (ins.master_base_compatible ? 'compatible' : (reqFullArtRev ? 'base_artwork_revoked' : (reqFullRev ? 'auth_required' : 'light_metadata_only')));
    const banners = [];

    if (ins.status === 'unknown_package') {
      banners.push('<div class="receipt-box" data-testid="wd-banner-unknown" style="border-color:var(--danger);color:#ffd4d1"><strong>Unrecognized Package / Revision</strong> · Package not found in OMA authoritative registry (never treated as verified).</div>');
    }
    if (isPkgRevoked) {
      banners.push('<div class="receipt-box" data-testid="wd-banner-package-revoked" style="border-color:var(--danger);background:rgba(229,83,75,.14);color:#ffd4d1"><strong>PACKAGE REVOKED / WITHDRAWN</strong> · ' + esc(ins.revocation_reason || 'Administrative revocation') + '</div>');
    }
    if (isArtRevoked) {
      banners.push('<div class="receipt-box" data-testid="wd-banner-artwork-revoked" style="border-color:var(--amber);background:rgba(233,169,99,.14);color:#ffe6c4"><strong>ARTWORK REVOKED · Distribution Halted (Package Metadata Remains Valid)</strong> · Ordinary public and authenticated downloads of revisions embedding revoked cover art are halted (<code>403 ARTWORK_REVOKED_DISTRIBUTION_HALTED</code>). Revoked cover rendering is suppressed.</div>');
    }
    if (mbStatus === 'base_artwork_revoked' || reqFullArtRev) {
      banners.push('<div class="receipt-box" data-testid="wd-banner-base-artwork-revoked" style="border-color:var(--danger);background:rgba(229,83,75,.12);color:#ffd4d1"><strong>Required Full Base (r' + esc(reqFullRev) + ') Has Revoked Artwork</strong> · Existing holders of that Full base can continue using it; new authorized recipients without the base require a distributable replacement Full revision.</div>');
    } else if (mbStatus === 'auth_required') {
      banners.push('<div class="receipt-box" data-testid="wd-banner-auth-required" style="border-color:var(--amber);background:rgba(233,169,99,.12);color:#ffe6c4"><strong>Master Base Authentication Required (Full r' + esc(reqFullRev || revLatest) + ')</strong> · Public metadata is visible; sign in as an authorized rightsholder to retrieve the required Full master container.' + (!activeToken ? ' <button type="button" class="primary" id="wdSignInCta" style="margin-left:10px;padding:4px 10px;font-size:12px">Sign In</button>' : '') + '</div>');
    }

    const actions = [];
    if (ins.public_update_url && ins.has_update && !isPkgRevoked) {
      actions.push('<button type="button" id="wdPublicUpdateBtn" data-testid="wd-public-update-btn">Download Public Update (r' + esc(revLatest) + ')</button>');
    }
    const authDlUrl = ins.target_authenticated_download_url || ins.authenticated_download_url || ('/api/zav/packages/' + encodeURIComponent(ins.package_id || '') + '/' + encodeURIComponent(revLocal) + '/download');
    if (ins.package_id && !isPkgRevoked) {
      actions.push('<button type="button" class="primary" id="wdAuthDownloadBtn" data-testid="wd-auth-download-btn">Download Authenticated Copy (r' + esc(revLocal) + ')</button>');
    }
    const archDlUrl = ins.target_historical_archive_download_url || ins.historical_archive_download_url;
    if (archDlUrl && ins.package_id) {
      actions.push('<button type="button" id="wdArchiveDownloadBtn" data-testid="wd-archive-download-btn">Operator Historical Archive (?archive_access=1)</button>');
    }
    if (ins.package_id) {
      actions.push('<button type="button" id="wdPrivateReadBtn" data-testid="wd-private-read-btn">Open Private Gateway</button>');
    }

    const coversList = pm.authorized_covers || pm.covers || [];
    const revCovIds = new Set(ins.revoked_artwork_file_ids || []);
    const revCovShas = new Set(ins.revoked_artwork_sha256s || []);
    const coversHtml = coversList.length
      ? listing('Public Sheet · Covers (' + coversList.length + ')', coversList, (c) => {
          const cRev = isArtRevoked || revCovIds.has(c.file_id) || revCovShas.has(c.sha256);
          return '<div><strong>' + esc(c.entity_id || c.release_id || 'Release') + '</strong> · ' + esc(c.file_id || '') + ' · SHA <span class="pill-code">' + esc(String(c.sha256 || '').slice(0, 16)) + '</span></div>' +
            '<span class="pill" data-tone="' + (cRev ? 'danger' : 'success') + '" data-testid="wd-cover-pill">' + (cRev ? 'Revoked · Suppressed' : 'Authorized') + '</span>';
        })
      : '';

    $('decoderResult').innerHTML =
      banners.join('') +
      '<div class="summary-cards" style="margin:14px 0">' +
        '<div class="summary-card" data-testid="wd-card-signature"><span>Cryptographic Signature</span><strong>' + (ins.status === 'unknown_package' ? '✕ Unknown' : (ins.is_signature_valid === false || isPkgRevoked ? '✕ Invalid / Revoked' : '✓ Authentic')) + '</strong></div>' +
        '<div class="summary-card" data-testid="wd-card-revision"><span>Revision (Local / Available)</span><strong>r' + esc(revLocal) + ' / r' + esc(revLatest) + '</strong></div>' +
        '<div class="summary-card" data-testid="wd-card-master-base"><span>Master Base Compatibility</span><strong>' + (ins.master_base_compatible ? '✓ Compatible' : esc(mbStatus)) + (reqFullRev ? (' (Full r' + esc(reqFullRev) + ')') : '') + '</strong></div>' +
        '<div class="summary-card" data-testid="wd-card-state"><span>Distribution &amp; Artwork</span><strong>' + (isPkgRevoked ? 'PACKAGE REVOKED' : (isArtRevoked ? 'ARTWORK REVOKED' : (ins.has_update ? ('Update → r' + esc(revLatest)) : 'Current'))) + '</strong></div>' +
      '</div>' +
      '<div class="receipt-box" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">' +
        actions.join('') +
        '<output id="wdActionStatus" data-testid="wd-action-status" style="margin:0 0 0 8px;font-size:12.5px"></output>' +
      '</div>' +
      '<div class="receipt-box"><strong>Diagnostics:</strong> ' + esc(ins.diagnostics || ins.status || 'Verified') +
        (ins.key_id ? (' · <strong>Key ID:</strong> <span class="pill-code">' + esc(ins.key_id) + '</span>') : '') +
        (ins.required_base_full_sha256 ? (' · <strong>Required Full SHA:</strong> <span class="pill-code">' + esc(String(ins.required_base_full_sha256).slice(0, 16)) + '…</span>') : '') +
      '</div>' +
      coversHtml +
      listing('Public Sheet · Releases (' + (pm.releases || []).length + ')', pm.releases || [], (rel) =>
        '<div><strong>' + esc(rel.titolo) + '</strong> · <span class="pill-code">' + esc(rel.uscita_id) + '</span> · UPC ' + esc(rel.upc_ean || '—') + '</div>' +
        '<span class="pill">' + esc(rel.formato || 'Release') + ' · ' + esc(rel.data_uscita || '') + '</span>'
      ) +
      listing('Public Sheet · Recordings (' + (pm.recordings || []).length + ')', pm.recordings || [], (rec) =>
        '<div>Disc ' + esc(rec.disco) + '.' + esc(rec.posizione) + ' · <strong>' + esc(rec.titolo) + '</strong> — ' + esc(rec.artista || '') + '</div>' +
        '<span class="pill-code">' + esc(rec.isrc || rec.registrazione_id) + '</span>'
      ) +
      listing('Public Sheet · Works (' + (pm.works || []).length + ')', pm.works || [], (w) =>
        '<div><strong>' + esc(w.titolo) + '</strong> · <span class="pill-code">' + esc(w.opera_id) + '</span></div>' +
        '<span class="pill">' + (w.iswc ? ('ISWC ' + esc(w.iswc)) : 'Awaiting ISWC') + '</span>'
      ) +
      ((pm.credits || []).length ? listing('Public Sheet · Credits (' + pm.credits.length + ')', pm.credits, (cr) =>
        '<div><strong>' + esc(cr.role || 'Credit') + '</strong> · ' + esc(cr.name || cr.soggetto_id || '') + '</div><span class="pill-code">' + esc(cr.entity_id || '') + '</span>'
      ) : '') +
      ((pm.dsp_links || []).length ? listing('Public Sheet · DSP Links (' + pm.dsp_links.length + ')', pm.dsp_links, (dl) =>
        '<div><strong>' + esc(dl.platform || 'DSP') + '</strong> · ' + esc(dl.url || '') + '</div><span class="pill-code">' + esc(dl.release_id || '') + '</span>'
      ) : '');

    if ($('wdSignInCta')) {
      $('wdSignInCta').onclick = () => openLoginModal();
    }
    const runCheckedDownload = async (endpoint, fallbackName, label) => {
      const stOut = $('wdActionStatus');
      stOut.textContent = 'Requesting ' + label + '…';
      try {
        const res = await fetch(getEndpointUrl(endpoint), { headers: getAuthHeaders() });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ error: 'HTTP ' + res.status }));
          stOut.textContent = 'Blocked (' + res.status + ' · ' + (err.code || 'DENIED') + '): ' + (err.error || 'Access denied');
          return;
        }
        const blob = await res.blob();
        const expected = res.headers.get('X-Package-SHA256') || res.headers.get('X-Payload-SHA256') || '';
        const digestBytes = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
        const digest = Array.from(new Uint8Array(digestBytes), (x) => x.toString(16).padStart(2, '0')).join('');
        if (expected && digest !== expected) {
          stOut.textContent = 'Integrity error: SHA-256 mismatch.';
          return;
        }
        const isHist = res.headers.get('X-OMA-Historical-Archive') === 'true';
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = fallbackName;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        stOut.textContent = '✓ ' + label + ' verified (' + blob.size + ' bytes, SHA-256 ' + digest.slice(0, 12) + '…' + (isHist ? ', Historical Archive' : '') + ')';
      } catch (err) {
        stOut.textContent = 'Error: ' + err.message;
      }
    };
    if ($('wdPublicUpdateBtn')) {
      $('wdPublicUpdateBtn').onclick = () => runCheckedDownload(ins.public_update_url, (ins.package_id || 'pkg') + '_r' + revLatest + '.zavdelta', 'Public Update');
    }
    if ($('wdAuthDownloadBtn')) {
      $('wdAuthDownloadBtn').onclick = () => runCheckedDownload(authDlUrl, (ins.package_id || 'pkg') + '_r' + revLocal + '.zav', 'Authenticated Download');
    }
    if ($('wdArchiveDownloadBtn')) {
      $('wdArchiveDownloadBtn').onclick = () => runCheckedDownload(archDlUrl, (ins.package_id || 'pkg') + '_r' + revLocal + '_archive.zav', 'Historical Archive');
    }
    if ($('wdPrivateReadBtn')) {
      $('wdPrivateReadBtn').onclick = () => openPrivateGatewayModal('package_private');
    }
  };

  $('decodeFileForm').onsubmit = async (e) => {
    e.preventDefault();
    const out = $('decoderOut');
    if (!pickedFile) {
      out.textContent = 'Select a .zav, .zavlight or .zavdelta file first.';
      return;
    }
    out.textContent = 'Reading container & verifying Ed25519 signature online…';
    try {
      const buf = new Uint8Array(await pickedFile.arrayBuffer());
      const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', buf));
      const digest = Array.from(hash, (x) => x.toString(16).padStart(2, '0')).join('');
      const res = await api('zav/public/verify', { sha256: digest });
      out.textContent = '';
      renderDecoded(res);
    } catch (err) {
      out.textContent = err.message;
    }
  };

  $('decodePublicStatusBtn').onclick = async () => {
    const f = $('decodeIdForm'), out = $('decoderOut');
    const pkgId = f.elements.package_id.value.trim();
    const rev = Number(f.elements.revision.value || 1);
    if (!pkgId) {
      out.textContent = 'Enter a Package ID first.';
      return;
    }
    out.textContent = 'Checking public revision, master-base & revocation status…';
    try {
      const res = await api('zav/public/status', { package_id: pkgId, client_revision: rev });
      out.textContent = '';
      renderDecoded(res);
    } catch (err) {
      out.textContent = err.message;
    }
  };

  $('decodeIdForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('decoderOut');
    const pkgId = f.elements.package_id.value.trim();
    const rev = Number(f.elements.revision.value || 1);
    if (!activeToken) {
      $('decodePublicStatusBtn').click();
      return;
    }
    out.textContent = 'Checking package snapshot on OMA server…';
    try {
      const res = await apiPostJson('zav/packages/inspect', {
        package_id: pkgId,
        revision: rev
      });
      out.textContent = '';
      renderDecoded(res);
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

async function ensureAgreementForms() {
  if (!cachedAgreementForms && !sample) {
    cachedAgreementForms = await api('zav/forms');
  }
  return cachedAgreementForms || {
    forms: [
      { id: 'SUB', title: 'Territorial Sub-Publishing Agreement', clause: 'Sub-publishing mandate.', fields: ['Original publisher', 'Sub-publisher', 'Territories'] },
      { id: 'ROY', title: 'Royalty Split Agreement', clause: 'Royalty accounting schedule.', fields: ['Reporting party', 'Payee', 'Rate (%)'] },
      { id: 'DST', title: 'Digital Distribution Agreement', clause: 'DSP delivery mandate.', fields: ['Rightsholder', 'Distributor', 'DSPs'] },
      { id: 'LIC', title: 'Master Licence Agreement', clause: 'Master licensing grant.', fields: ['Licensor', 'Licensee', 'Territories'] },
      { id: 'OWN', title: 'Master Ownership Transfer Agreement', clause: 'Master title assignment.', fields: ['Transferor', 'Transferee', 'Amount (%)'] },
      { id: 'PUB', title: 'Publishing Split and Assignment Agreement', clause: 'Writer/publisher split.', fields: ['Writers', 'Publishers', 'Work ID'] },
      { id: 'NR', title: 'Neighbouring Rights Collection Mandate', clause: 'SCF / Nuovo IMAIE mandate.', fields: ['Mandating party', 'Representative', 'Capacity'] }
    ]
  };
}

async function openProposeAgreementModal() {
  resetModalHistory();
  const formsCatalog = await ensureAgreementForms();
  const forms = formsCatalog.forms || [];
  let subjOptions = '';
  if (!sample) {
    try {
      const sData = await api('subjects', { cliente_id: $('client').value, limit: 100 });
      subjOptions = (sData.items || []).map((s) => '<option value="' + esc(s.soggetto_id) + '">' + esc(s.soggetto_id + ' · ' + s.nome_fittizio) + '</option>').join('');
    } catch {}
  }
  const partyInput = (name) => subjOptions
    ? '<select name="' + name + '" required>' + subjOptions + '</select>'
    : '<input name="' + name + '" required placeholder="S-00001">';

  modal('Propose ZAV Agreement (7 Official Forms)', '<form id="proposeAgrForm">' +
    '<label>Agreement Form<select name="form_type" id="agrFormSelect">' +
      forms.map((f) => '<option value="' + esc(f.id) + '">' + esc(f.id + ' — ' + f.title) + '</option>').join('') +
    '</select></label>' +
    '<div id="agrClauseBox" class="receipt-box"></div>' +
    '<div class="fields"><label>Initiator Subject (Billed Once)' + partyInput('initiator_id') + '</label><label>Counterparty Subject (Free Access)' + partyInput('partner_id') + '</label></div>' +
    '<div class="fields"><label>Effective From<input type="date" name="effective_from" required value="' + new Date().toISOString().slice(0, 10) + '"></label><label>Effective To (optional)<input type="date" name="effective_to"></label></div>' +
    '<div class="fields"><label>Scheduled Object IDs (Works/Recordings)<input name="scheduled_objects" placeholder="O-00001, R-00001"></label><label>Territories (ISO comma-separated)<input name="territories" value="FR,BE,LU"></label><label>Share / Rate (%)<input name="rate_pct" type="number" step="0.01" min="0" max="100" value="50"></label></div>' +
    '<label>Additional Schedule Notes / Clause Parameters<textarea name="notes" rows="3" placeholder="Post-term collection 12 months, sub-quota rules…"></textarea></label>' +
    '<output id="propAgrOut"></output>' +
    '<button type="submit" class="primary">Propose Version 1 & Issue Initiator Receipt</button>' +
  '</form>');

  const sel = $('agrFormSelect'), cbox = $('agrClauseBox');
  const updateClause = () => {
    const fObj = forms.find((x) => x.id === sel.value) || forms[0];
    if (fObj) {
      cbox.innerHTML = '<div><strong>Clause:</strong> ' + esc(fObj.clause) + '</div>' +
        '<div style="margin-top:5px;color:var(--muted);font-size:11.5px"><strong>Standard fields:</strong> ' + esc((fObj.fields || []).join(' · ')) + '</div>';
    }
  };
  sel.onchange = updateClause;
  updateClause();

  const pSel = $('proposeAgrForm').elements.partner_id;
  if (pSel && pSel.options && pSel.options.length > 1) pSel.selectedIndex = 1;

  $('proposeAgrForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('propAgrOut');
    try {
      await apiPostJson('zav/agreements', {
        action: 'propose',
        form_type: f.elements.form_type.value,
        initiator_id: f.elements.initiator_id.value.trim(),
        partner_id: f.elements.partner_id.value.trim(),
        effective_from: f.elements.effective_from.value,
        effective_to: f.elements.effective_to.value || null,
        terms: {
          scheduled_objects: f.elements.scheduled_objects.value.trim(),
          territories: f.elements.territories.value.trim(),
          rate_pct: Number(f.elements.rate_pct.value),
          notes: f.elements.notes.value.trim()
        }
      });
      $('detail').close();
      navigate('Agreements', 'Contracts (7 forms)');
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

async function openHistoricalAgreementModal() {
  resetModalHistory();
  const formsCatalog = await ensureAgreementForms();
  const forms = formsCatalog.forms || [];
  modal('Register Signed Historical Agreement', '<form id="histAgrForm"><p class="note">Workflow 2 (<code>register_signed_agreement</code>): Computes immutable SHA-256 of the original signed PDF/document and records its structured transcript.</p>' +
    '<label>Agreement Form<select name="form_type">' + forms.map((f) => '<option value="' + esc(f.id) + '">' + esc(f.id + ' — ' + f.title) + '</option>').join('') + '</select></label>' +
    '<div class="fields"><label>Party A (Subject ID)<input name="initiator_id" required placeholder="S-00001"></label><label>Party B (Subject ID)<input name="partner_id" required placeholder="S-00007"></label></div>' +
    '<div class="fields"><label>Effective From<input type="date" name="effective_from" required value="2024-01-01"></label><label>Effective To<input type="date" name="effective_to"></label></div>' +
    '<label class="picker">Attach Signed Original PDF / Document (computed locally + hashed)<input type="file" id="histDocFile" required></label>' +
    '<label>Structured Transcript (JSON or summary)<textarea name="transcript" rows="3" required placeholder=\'{"territories":"IT","share_pct":50}\'></textarea></label>' +
    '<output id="histOut"></output><button type="submit" class="primary">Register Signed Historical Agreement</button></form>');

  let docB64 = '';
  $('histDocFile').onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const buf = new Uint8Array(await file.arrayBuffer());
    let bin = '';
    for (let i = 0; i < buf.length; i += 8192) bin += String.fromCharCode(...buf.subarray(i, i + 8192));
    docB64 = btoa(bin);
    $('histOut').textContent = 'Attached ' + file.name + ' (' + file.size + ' bytes)';
  };
  $('histAgrForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('histOut');
    let terms = {};
    try {
      terms = JSON.parse(f.elements.transcript.value);
    } catch {
      terms = { transcript_summary: f.elements.transcript.value.trim() };
    }
    try {
      await apiPostJson('zav/agreements', {
        action: 'register_historical',
        form_type: f.elements.form_type.value,
        initiator_id: f.elements.initiator_id.value.trim(),
        partner_id: f.elements.partner_id.value.trim(),
        effective_from: f.elements.effective_from.value,
        effective_to: f.elements.effective_to.value || null,
        document_b64: docB64 || undefined,
        terms
      });
      $('detail').close();
      navigate('Agreements', 'Contracts (7 forms)');
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openAmendAgreementModal(agr) {
  modal('Amend Agreement ' + agr.agreement_id + ' (→ v' + (Number(agr.version) + 1) + ')', '<form id="amendForm"><p class="note">Amending terms creates a new immutable version and automatically invalidates prior partner signatures.</p><label>Updated Terms JSON<textarea name="terms_json" rows="7" required>' + esc(JSON.stringify(agr.terms || {}, null, 2)) + '</textarea></label><output id="amendOut"></output><button type="submit" class="primary">Publish Amended Version</button></form>');
  $('amendForm').onsubmit = async (e) => {
    e.preventDefault();
    const out = $('amendOut');
    try {
      const parsed = JSON.parse(e.currentTarget.elements.terms_json.value);
      await apiPostJson('zav/agreements', { action: 'update_terms', agreement_id: agr.agreement_id, terms: parsed });
      $('detail').close();
      await load();
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openGrantRightModal(prefillAgr = null) {
  resetModalHistory();
  modal('Issue Territorial Right Grant', '<form id="grantForm"><p class="note">Links an object (Work or Recording) to an agreement with automatic competing-exclusive conflict detection.</p>' +
    '<div class="fields"><label>Agreement ID<input name="agreement_id" required value="' + esc(prefillAgr?.agreement_id || '') + '" placeholder="AGR-..."></label><label style="max-width:110px">Agreement Ver<input name="agreement_version" type="number" min="1" required value="' + esc(prefillAgr?.version || 1) + '"></label></div>' +
    '<div class="fields"><label>Object Type<select name="object_type"><option value="work">work</option><option value="recording">recording</option></select></label><label>Object ID<input name="object_id" required placeholder="O-00001 or R-00001"></label><label>Right Type<select name="right_type"><option>publishing_admin</option><option>master_license</option><option>synchronization</option><option>neighboring_rights</option><option>mechanical</option></select></label></div>' +
    '<div class="fields"><label>Grantor Subject ID<input name="grantor_id" required value="' + esc(prefillAgr?.initiator_id || '') + '" placeholder="S-00001"></label><label>Grantee Subject ID<input name="grantee_id" required value="' + esc(prefillAgr?.partner_id || '') + '" placeholder="S-00007"></label></div>' +
    '<div class="fields"><label>Scope<select name="territory_scope"><option value="REGIONAL">REGIONAL</option><option value="WORLDWIDE">WORLDWIDE</option></select></label><label>Included Territories (ISO)<input name="territories_included" required value="FR,BE,LU"></label><label>Excluded Territories<input name="territories_excluded" placeholder="IT"></label></div>' +
    '<div class="fields"><label>Share (%)<input name="share_percent" type="number" step="0.01" min="0.01" max="100" required value="50"></label><label>Exclusivity<select name="exclusive"><option value="1">Exclusive</option><option value="0">Non-exclusive</option></select></label><label>Valid From<input type="date" name="valid_from" required value="' + esc(prefillAgr?.effective_from || new Date().toISOString().slice(0, 10)) + '"></label><label>Valid To<input type="date" name="valid_to" value="' + esc(prefillAgr?.effective_to || '') + '"></label></div>' +
    '<output id="grantOut"></output><button type="submit" class="primary">Confirm Territorial Grant</button></form>');

  $('grantForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('grantOut');
    try {
      await apiPostJson('zav/agreements', {
        action: 'grant_right',
        agreement_id: f.elements.agreement_id.value.trim(),
        agreement_version: Number(f.elements.agreement_version.value),
        object_type: f.elements.object_type.value,
        object_id: f.elements.object_id.value.trim(),
        right_type: f.elements.right_type.value,
        grantor_id: f.elements.grantor_id.value.trim(),
        grantee_id: f.elements.grantee_id.value.trim(),
        territory_scope: f.elements.territory_scope.value,
        territories_included: f.elements.territories_included.value.trim(),
        territories_excluded: f.elements.territories_excluded.value.trim(),
        share_percent: Number(f.elements.share_percent.value),
        exclusive: f.elements.exclusive.value === '1',
        valid_from: f.elements.valid_from.value,
        valid_to: f.elements.valid_to.value || null
      });
      $('detail').close();
      navigate('Agreements', 'Territorial grants');
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openMintNftModal(agr) {
  modal('Simulate ERC-5192 Mandate Attestation', '<form id="mintForm"><p class="note">Runs the OMA local simulator and records a non-transferable (<code>locked=true</code>) ERC-5192 token containing only <code>SHA256(version || doc_sha256 || terms_sha256 || private_salt)</code>. Zero private metadata on-chain; token possession grants zero master/contract access.</p><label>Beneficiary Wallet Address<input name="owner_wallet" required placeholder="0x…"></label><output id="mintOut"></output><button type="submit" class="primary">Simulate Locked ERC-5192 Token</button></form><div id="mintReceipt"></div>');
  $('mintForm').onsubmit = async (e) => {
    e.preventDefault();
    const out = $('mintOut'), box = $('mintReceipt');
    try {
      const res = await apiPostJson('zav/agreements', {
        action: 'mint_nft',
        agreement_id: agr.agreement_id,
        version: agr.version,
        owner_wallet: e.currentTarget.elements.owner_wallet.value.trim()
      });
      out.textContent = '✓ Local simulation · token #' + res.token_id + ' · Save your private salt for independent verification!';
      box.innerHTML = '<pre class="receipt-box" style="overflow:auto">' + esc(JSON.stringify(res, null, 2)) + '</pre>';
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openVerifyNftModal() {
  resetModalHistory();
  modal('Independent On-Chain ERC-5192 Commitment Verifier', '<form id="verNftForm"><p class="note">Verifies token lock state and canonical commitment hash directly against the EVM contract state.</p><div class="fields"><label>Chain ID<input name="chain_id" type="number" value="1337" required></label><label>Contract Address<input name="contract_address" value="0x1234567890123456789012345678901234567890" required></label><label style="max-width:100px">Token ID<input name="token_id" type="number" min="1" value="1" required></label></div><div class="fields"><label style="max-width:120px">Agreement Ver<input name="agreement_version" type="number" min="1" value="1" required></label><label>Document SHA-256<input name="document_sha256" required></label></div><label>Private Salt (from ZAV package / mint receipt)<input name="private_salt" required></label><label>Terms JSON<textarea name="terms_json" rows="3" required>{}</textarea></label><output id="verNftOut"></output><button type="submit" class="primary">Verify On-Chain Commitment</button></form>');
  $('verNftForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('verNftOut');
    try {
      const res = await apiPostJson('zav/agreements', {
        action: 'verify_nft',
        chain_id: Number(f.elements.chain_id.value),
        contract_address: f.elements.contract_address.value.trim(),
        token_id: Number(f.elements.token_id.value),
        agreement_version: Number(f.elements.agreement_version.value),
        document_sha256: f.elements.document_sha256.value.trim(),
        private_salt: f.elements.private_salt.value.trim(),
        terms: JSON.parse(f.elements.terms_json.value)
      });
      out.textContent = (res.verified ? '✓ VERIFIED: ' : '✕ MISMATCH: ') + res.diagnostics;
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

async function registerReachabilityConsentPrompt() {
  if (!confirm('Record premium dispute reachability consent for the verified subject linked to your account?')) return;
  try {
    const res = await apiPostJson('zav/disputes', { action: 'consent', consent_version: 'v2026.1' });
    modal('Reachability Consent Recorded', '<p>Registered subject: ' + esc(res.party_id) + '</p>');
  } catch (err) {
    modal('Consent Error', '<p>' + esc(err.message) + '</p>');
  }
}

function openNewDisputeModal() {
  resetModalHistory();
  modal('Open Neutral Dispute Room', '<form id="openDispForm"><p class="note">Suspends <strong>only</strong> the contested share slice in the specified territories. All remaining catalog points continue normal accounting. Unilateral closure is strictly prohibited.</p>' +
    '<div class="fields"><label>Initiator Party ID<input name="initiator_id" required placeholder="S-00001"></label><label>All Interested Claimants (comma-separated)<input name="participants" required placeholder="S-00001, S-00007"></label></div>' +
    '<div class="fields"><label>Object Type<select name="object_type"><option value="work">work</option><option value="recording">recording</option></select></label><label>Object ID<input name="object_id" required placeholder="O-00001"></label><label>Right Domain<select name="right_type"><option>publishing_admin</option><option>master_license</option><option>neighboring_rights</option></select></label></div>' +
    '<div class="fields"><label>Contested Share (%)<input name="disputed_share" type="number" step="0.01" min="0.01" max="100" required value="10"></label><label>Territories (ISO)<input name="territories" required value="BE"></label><label>Period From<input type="date" name="period_from" required value="2026-01-01"></label></div>' +
    '<label>Supporting Evidence Summary (SHA-256 anchored)<textarea name="evidence_note" rows="3" required placeholder="Overlapping sub-publishing claim on 10% collection slice…"></textarea></label>' +
    '<output id="openDispOut"></output><button type="submit" class="primary">Open Neutral Room & Isolate Slice</button></form>');

  $('openDispForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('openDispOut');
    try {
      await apiPostJson('zav/disputes', {
        action: 'open',
        initiator_id: f.elements.initiator_id.value.trim(),
        participants: f.elements.participants.value,
        object_type: f.elements.object_type.value,
        object_id: f.elements.object_id.value.trim(),
        right_type: f.elements.right_type.value,
        disputed_share: Number(f.elements.disputed_share.value),
        territories: f.elements.territories.value,
        period_from: f.elements.period_from.value,
        evidence_note: f.elements.evidence_note.value.trim()
      });
      $('detail').close();
      navigate('Disputes', 'Neutral rooms');
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openDisputeProposalModal(disputeCase) {
  const defaultBreakdown = {};
  const pts = disputeCase.participants || [];
  pts.forEach((p, idx) => {
    defaultBreakdown[p] = idx === 0 ? Number((disputeCase.disputed_share * 0.6).toFixed(2)) : Number((disputeCase.disputed_share * 0.4 / Math.max(1, pts.length - 1)).toFixed(2));
  });
  modal('Submit Settlement Proposal · ' + disputeCase.case_id, '<form id="dispPropForm"><p class="note">Submitting a new proposal increments the version and invalidates prior approvals. Sum of shares must match the contested slice (<strong>' + esc(disputeCase.disputed_share) + '%</strong>) or 100%.</p>' +
    '<div class="fields"><label>Proposer Party<select name="proposer_id">' + pts.map((p) => '<option value="' + esc(p) + '">' + esc(p) + '</option>').join('') + '</select></label>' +
    '<label>Accounting Mode<select name="effective_mode"><option value="retroactive">retroactive (Generates Ledger Adjustment Instruction)</option><option value="future">future (Prospective only; historical stays suspended)</option></select></label>' +
    '<label>Effective Date<input type="date" name="effective_date" required value="' + esc(disputeCase.period_from) + '"></label></div>' +
    '<label>Shares Breakdown JSON (Beneficiary → %)<textarea name="shares_json" rows="4" required>' + esc(JSON.stringify(defaultBreakdown, null, 2)) + '</textarea></label>' +
    '<output id="dispPropOut"></output><button type="submit" class="primary">Publish Versioned Proposal</button></form>');

  $('dispPropForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('dispPropOut');
    try {
      const shares = JSON.parse(f.elements.shares_json.value);
      await apiPostJson('zav/disputes', {
        action: 'propose',
        case_id: disputeCase.case_id,
        proposer_id: f.elements.proposer_id.value,
        effective_mode: f.elements.effective_mode.value,
        effective_date: f.elements.effective_date.value,
        shares_breakdown: shares
      });
      $('detail').close();
      await load();
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

async function openImportRoyaltyCsvModal() {
  resetModalHistory();
  let catOptions = '';
  if (!sample) {
    try {
      const cats = await api('catalogs', { cliente_id: $('client').value });
      catOptions = (cats.items || []).map((c) => '<option value="' + esc(c.catalogo_id) + '">' + esc(c.catalogo_id + ' · ' + (c.nome_catalogo || c.cliente_id)) + '</option>').join('');
    } catch {}
  }
  modal('Import Normalized Monthly Royalty CSV', '<form id="impCsvForm"><p class="note">Normalized EUR header required: <code>isrc,netto_eur</code>. Re-importing the same SHA-256 payload for the same period is strictly idempotent (zero duplicate credits).</p>' +
    '<div class="fields"><label>Catalog' + (catOptions ? '<select name="catalogo_id">' + catOptions + '</select>' : '<input name="catalogo_id" required value="CAT-00001">') + '</label>' +
    '<label>DSP / Provider<input name="provider" required value="Spotify"></label>' +
    '<label>Account Ref<input name="account" required value="oma-main"></label>' +
    '<label>Competence (YYYY-MM)<input name="period" required value="2026-07" pattern="\\d{4}-\\d{2}"></label></div>' +
    '<label class="picker" style="margin:6px 0">Load .CSV from disk<input type="file" id="csvFileInput" accept=".csv,text/csv"></label>' +
    '<label>CSV Content (<code>isrc,netto_eur</code>)<textarea name="csv_text" rows="6" required>isrc,netto_eur\nZZTST2600001,100.00\nZZTST2600007,100.00</textarea></label>' +
    '<output id="impCsvOut"></output><button type="submit" class="primary">Ingest & Reconcile Statement</button></form>');

  let fname = 'statement.csv';
  $('csvFileInput').onchange = async (e) => {
    const file = e.target.files[0];
    if (file) {
      fname = file.name;
      $('impCsvForm').elements.csv_text.value = await file.text();
    }
  };
  $('impCsvForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('impCsvOut');
    try {
      const res = await apiPostJson('royalties/import', {
        file_name: fname,
        catalogo_id: f.elements.catalogo_id.value.trim(),
        provider: f.elements.provider.value.trim(),
        account: f.elements.account.value.trim(),
        period: f.elements.period.value.trim(),
        csv_text: f.elements.csv_text.value.trim()
      });
      out.textContent = res.idempotent_replay
        ? ('✓ Idempotent replay detected: batch ' + res.import_id + ' already registered (zero duplicate postings).')
        : ('✓ Imported batch ' + res.import_id + ' (' + res.rows_imported + ' lines allocated).');
      if (area === 'Royalties') load();
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

function openRoyaltySimulatorModal() {
  resetModalHistory();
  modal('Deterministic Royalty & Suspension Simulator', '<div style="display:grid;gap:12px">' +
    '<p class="note">Run formal verification probes against the active ledger without mutating published beneficiary statements.</p>' +
    '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
      '<button type="button" class="primary" id="simIdemBtn">1. Verify SHA-256 Re-Import Idempotency (145€ / 55€)</button>' +
      '<button type="button" id="simUnkBtn">2. Verify Unknown ISRC Suspension Quarantine</button>' +
    '</div>' +
    '<div id="simResultBox"></div></div>');
  const runSim = async (mode) => {
    const box = $('simResultBox');
    box.innerHTML = '<p class="note">Running deterministic check…</p>';
    try {
      const res = await apiPostJson('royalties/simulate', { mode });
      box.innerHTML = '<div class="receipt-box"><strong>' + esc(res.message) + '</strong></div><pre class="receipt-box" style="overflow:auto">' + esc(JSON.stringify(res, null, 2)) + '</pre>';
    } catch (err) {
      box.innerHTML = '<p class="note">' + esc(err.message) + '</p>';
    }
  };
  $('simIdemBtn').onclick = () => runSim('reimport_idempotent');
  $('simUnkBtn').onclick = () => runSim('unknown_isrc_test');
}

function openQuickAdminApproveModal() {
  resetModalHistory();
  modal('Global Admin Cryptographic Snapshot Approval', '<form id="quickAdminForm"><p class="note">Bind Giacomo Zavattoni’s Global Admin authorization to an exact recipient and 64-char payload SHA-256 digest (for DDEX ERN delivery or CISAC CWR deposit).</p>' +
    '<div class="fields"><label>Approval Record ID (optional)<input name="approval_id" placeholder="APP-00001"></label><label>Module Action<select name="module_action"><option value="ern_delivery">ern_delivery</option><option value="cwr_deposit">cwr_deposit</option></select></label><label>Recipient DPID / Society<input name="recipient" required value="SIAE"></label></div>' +
    '<label>Exact Payload SHA-256 (64 hex chars)<input name="payload_sha256" required minlength="64" maxlength="64" placeholder="Paste X-Payload-SHA256 or X-Package-SHA256"></label>' +
    '<output id="quickAdmOut"></output><button type="submit" class="primary">Record Cryptographic Approval Snapshot</button></form>');
  $('quickAdminForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('quickAdmOut');
    try {
      const res = await apiPostJson('approve', {
        approval_id: f.elements.approval_id.value.trim(),
        action: 'approve',
        module_action: f.elements.module_action.value,
        recipient: f.elements.recipient.value.trim(),
        payload_sha256: f.elements.payload_sha256.value.trim()
      });
      out.textContent = '✓ Recorded decision ' + res.decision_id + ' by ' + res.actor;
      if (area === 'Operations' && tab === 'Approvals') load();
    } catch (err) {
      out.textContent = err.message;
    }
  };
}

// Bidirectional Relational Navigation Handler inside Modal (#body) and Slide-Over Inspector (#inspBody)
async function handleRelatedLinkClick(e) {
  const b = e.target.closest('button[data-target]');
  if (!b) return;
  const targetTab = b.dataset.target;
  const targetId = b.dataset.id;
  const targetArea = targetTab === 'Works' ? 'Publishing' : 'Catalog';

  try {
    const inspOpen = typeof window.oma2IsInspectorOpen === 'function' && window.oma2IsInspectorOpen();
    if (currentDetail && currentDetail.row && (inspOpen || $('detail').open)) {
      modalHistory.push({ area: currentDetail.area, tab: currentDetail.tab, row: currentDetail.row });
    }
    const d = sample ? null : await api(config[targetTab][0] + '/' + encodeURIComponent(targetId), { cliente_id: $('client').value });
    const row = sample
      ? fixture[targetTab].find((x) => x[config[targetTab][1]] === targetId)
      : d[{ Products: 'release', Works: 'work', Recordings: 'recording' }[targetTab]];
    if (!row) throw Error('Target record not found');
    area = targetArea;
    tab = targetTab;
    syncNavigationUI(area, tab);
    await details(row, true);
  } catch {
    if (typeof window.showToast === 'function') window.showToast('Unable to open linked record', { tone: 'danger' });
    else modal('Record unavailable', '<p>Close this window and try again.</p>');
  }
}
$('body').addEventListener('click', handleRelatedLinkClick);
if ($('inspBody')) $('inspBody').addEventListener('click', handleRelatedLinkClick);

$('close').onclick = () => { resetModalHistory(); $('detail').close(); };
$('detail').addEventListener('close', () => resetModalHistory());

$('colbtn').onclick = () => {
  if (!tab || !config[tab]) return;
  resetModalHistory();
  modal('Visible columns · ' + tab, '<div id="columns">' + config[tab][2].map(([l, k], i) => '<label><input type="checkbox" data-k="' + k + '" ' + (visible().some((x) => x[1] === k) ? 'checked ' : '') + (!i ? 'disabled' : '') + '>' + esc(l) + '</label>').join('') + '</div>');
  $('columns').onchange = () => {
    columns[tab] = [...$('columns').querySelectorAll('input:not(:checked)')].map((n) => n.dataset.k);
    paint();
  };
};

$('search').oninput = () => {
  clearTimeout(timer);
  timer = setTimeout(() => { offset = 0; load(); }, 180);
};
$('delivery').onchange = $('from').onchange = $('filter').onchange = $('client').onchange = () => {
  offset = 0;
  updateSessionTelemetryUI();
  if (area === 'Overview') showOverview();
  else load();
};
$('prev').onclick = () => { offset -= size; load(); };
$('next').onclick = () => { offset += size; load(); };
$('viewCatalog').onclick = () => navigate('Catalog', 'Products');

async function showOverview() {
  const box = $('metrics'), heroSplit = $('overviewHeroSplit'), sec = $('overviewSecondary'), latest = $('latest');
  box.innerHTML = '<p class="note">Loading workspace telemetry…</p>';
  if (heroSplit) heroSplit.innerHTML = '';
  sec.innerHTML = '';
  latest.innerHTML = '';
  try {
    const clientVal = $('client').value;
    const [overview, data, topTracks] = sample
      ? [
          {
            metrics: {
              total_recordings: fixture.Recordings.length,
              total_works: fixture.Works.length,
              total_releases: fixture.Products.length,
              pending_approvals: 0,
              total_zav_packages: 0,
              total_agreements: 0,
              open_disputes: 0,
              minted_attestations: 0
            },
            royalty_summary: []
          },
          { items: fixture.Products.slice(0, 4) },
          { items: fixture.Recordings.slice(0, 4) }
        ]
      : await Promise.all([
          api('overview', { cliente_id: clientVal }),
          api('releases', { cliente_id: clientVal, limit: 4 }),
          api('recordings', { cliente_id: clientVal, limit: 4 }).catch(() => ({ items: [] }))
        ]);
    if (area !== 'Overview') return;

    const caMeta = overview.metrics?.catalog_analytics;
    const dspLinksTotal = caMeta ? (Number(caMeta.spotify_tracks || 0) + Number(caMeta.spotify_albums || 0)) : 0;
    const primaryMetrics = [
      ['Tracks', Number(overview.metrics.total_recordings || 0), '<svg class="kpi-svg-icon" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/></svg>', () => navigate('Catalog', 'Recordings')],
      ['Musical works', Number(overview.metrics.total_works || 0), '<svg class="kpi-svg-icon" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M15 9a4 4 0 1 0 0 6"/></svg>', () => navigate('Publishing', 'Works')],
      ['Releases', Number(overview.metrics.total_releases || 0), '<svg class="kpi-svg-icon" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 19v-6M12 19V5M19 19v-9"/></svg>', () => navigate('Catalog', 'Products')],
      ['DSP links', dspLinksTotal || Number(overview.metrics.pending_reviews || 0), '<svg class="kpi-svg-icon" viewBox="0 0 24 24" fill="none" stroke="#235CFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m8 5 12 7-12 7Z"/></svg>', () => navigate('Catalog', 'Recordings')]
    ];
    box.replaceChildren();
    for (const [label, valNum, iconSvg, onClick] of primaryMetrics) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'metric';
      card.innerHTML =
        '<div class="metric-head-row"><span>' + esc(label) + '</span>' + iconSvg + '</div>' +
        '<strong>' + esc(valNum.toLocaleString('en-US')) + '</strong>';
      card.onclick = onClick;
      box.append(card);
    }

    // Designer signature 2-column Hero Split: Royalties Spline Area Chart + Top Catalogue list
    if (heroSplit) {
      const royaltyTotalEur = (overview.royalty_summary || []).reduce((acc, r) => acc + Number(r.totale || 0), 0);
      const topItems = (topTracks.items || []).slice(0, 4);
      const recCountStr = Number(overview.metrics.total_recordings || 0).toLocaleString('en-US');
      const wrkCountStr = Number(overview.metrics.total_works || 0).toLocaleString('en-US');
      heroSplit.innerHTML =
        '<div class="ov-card ov-chart-card">' +
          '<div class="ov-card-head">' +
            '<div><h3>Royalties &amp; Catalogue Activity</h3><p class="ov-card-sub">' + esc(royaltyTotalEur > 0 ? 'Settled ledger allocations across catalog' : ('Catalogue coverage · ' + recCountStr + ' masters & ' + wrkCountStr + ' CWR works')) + '</p></div>' +
            '<div class="ov-chart-total">' + esc(royaltyTotalEur > 0 ? ('€' + royaltyTotalEur.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })) : (Number(overview.metrics.total_recordings || 0).toLocaleString('en-US') + ' tracks')) + '</div>' +
          '</div>' +
          '<svg class="ov-spline-svg" viewBox="0 0 600 205" preserveAspectRatio="none" aria-hidden="true">' +
            '<defs><linearGradient id="ovBlueFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#235CFF" stop-opacity="0.18"/><stop offset="100%" stop-color="#235CFF" stop-opacity="0"/></linearGradient></defs>' +
            '<line x1="0" y1="45" x2="600" y2="45" stroke="var(--line)" stroke-width="1" stroke-dasharray="3 4"/>' +
            '<line x1="0" y1="100" x2="600" y2="100" stroke="var(--line)" stroke-width="1" stroke-dasharray="3 4"/>' +
            '<line x1="0" y1="155" x2="600" y2="155" stroke="var(--line)" stroke-width="1" stroke-dasharray="3 4"/>' +
            '<path d="M0 176 C 55 170, 92 128, 148 134 C 206 140, 244 82, 306 94 C 368 106, 412 52, 476 54 C 526 56, 560 30, 586 22 L 586 205 L 0 205 Z" fill="url(#ovBlueFill)"/>' +
            '<path d="M0 176 C 55 170, 92 128, 148 134 C 206 140, 244 82, 306 94 C 368 106, 412 52, 476 54 C 526 56, 560 30, 586 22" fill="none" stroke="#235CFF" stroke-width="2.5" stroke-linecap="round"/>' +
            '<circle cx="586" cy="22" r="5" fill="#FFD600" stroke="#235CFF" stroke-width="2.2"/>' +
          '</svg>' +
        '</div>' +
        '<div class="ov-card ov-top-card">' +
          '<div class="ov-card-head">' +
            '<h3>Top catalogue</h3>' +
            '<button type="button" class="ov-view-all" id="ovTopViewAll">View all →</button>' +
          '</div>' +
          '<div class="ov-top-list" id="ovTopList">' +
            (topItems.length
              ? topItems.map((tr, idx) =>
                  '<button type="button" class="ov-top-row" data-top-idx="' + idx + '">' +
                    catalogCover(tr) +
                    '<div class="ov-top-info"><strong>' + esc(tr.titolo || tr.registrazione_id) + '</strong><span>' + esc((tr.artista_nome || 'Dischi Sotterranei') + (tr.isrc_normalized ? (' · ' + tr.isrc_normalized) : '')) + '</span></div>' +
                    '<span class="ov-top-dur">' + esc(value(tr, 'durata_sec')) + '</span>' +
                  '</button>'
                ).join('')
              : '<p class="note">No tracks available.</p>') +
          '</div>' +
        '</div>';
      const vaBtn = $('ovTopViewAll');
      if (vaBtn) vaBtn.onclick = () => navigate('Catalog', 'Recordings');
      heroSplit.querySelectorAll('.ov-top-row').forEach((btn) => {
        btn.onclick = () => {
          const item = topItems[Number(btn.getAttribute('data-top-idx'))];
          if (item) {
            tab = 'Recordings';
            resetModalHistory();
            details(item);
          }
        };
      });
      if (typeof hydrateMediaElements === 'function') hydrateMediaElements(heroSplit);
    }

    const opsStrip = $('opsStrip');
    if (opsStrip) {
      const secondaryOps = [
        ['Pending Approvals', 'pending_approvals', () => navigate('Operations', 'Approvals')],
        ['ZAV Revisions', 'total_zav_packages', () => navigate('ZAV Packages', 'Issued revisions')],
        ['Agreements', 'total_agreements', () => navigate('Agreements', 'Contracts (7 forms)')],
        ['Open Disputes', 'open_disputes', () => navigate('Disputes', 'Neutral rooms')],
        ['ERC-5192 Attestations', 'minted_attestations', () => navigate('Agreements', 'NFT attestations')]
      ];
      const activeOps = secondaryOps.filter(([, key]) => Number(overview.metrics[key] || 0) > 0);
      if (activeOps.length) {
        opsStrip.hidden = false;
        opsStrip.innerHTML = '<span class="ops-strip-label">Active Operations</span>';
        for (const [label, key, onClick] of activeOps) {
          const chip = document.createElement('button');
          chip.type = 'button';
          chip.className = 'ops-chip';
          chip.innerHTML = '<span>' + esc(label) + '</span><strong>' + esc(Number(overview.metrics[key] || 0).toLocaleString('en-US')) + '</strong>';
          chip.onclick = onClick;
          opsStrip.append(chip);
        }
      } else {
        opsStrip.hidden = true;
      }
    }

    let secHtml = '';
    const ca = overview.metrics?.catalog_analytics;
    if (ca && ca.total_works > 0) {
      const renderBarsHtml = (rows, denom) => {
        const d = Math.max(1, Number(denom || 1));
        return rows.map((it) => {
          const pct = Math.min(100, (Number(it.val || 0) / d) * 100);
          return '<div class="bar-row">' +
            '<div class="bar-label"><span>' + esc(it.label) + '</span><strong>' + esc(Number(it.val || 0).toLocaleString('en-US')) + ' (' + pct.toFixed(1) + '%)</strong></div>' +
            '<div class="bar-track"><div class="bar-fill" style="width:' + pct.toFixed(1) + '%;background:' + esc(it.color || '#235CFF') + '"></div></div>' +
          '</div>';
        }).join('');
      };
      const rv = ca.reviews_summary || { total: 0, decided: 0, pending: 0 };
      const brandRamp = ['#235CFF', '#1746D1', '#5B84FF', '#93B4FF', '#64748B', '#94A3B8'];
      secHtml +=
        '<div class="overview-heading" style="margin-top:24px">' +
          '<h2>Catalog Intelligence (' + esc(ca.dominant_publisher || 'Catalog') + ')</h2>' +
          (rv.total > 0 ? '<button type="button" id="ovGoReconciliation">Reconciliation queue (' + esc(rv.decided) + '/' + esc(rv.total) + ') →</button>' : '') +
        '</div>' +
        '<div class="analytics-grid">' +
          '<div class="analytics-card"><div class="analytics-card-head"><h3>Publisher Share Distribution</h3><span class="analytics-denom">' + esc(Number(ca.total_works || 0).toLocaleString('en-US')) + ' works</span></div>' + renderBarsHtml((ca.share_distribution || []).map((x, idx) => ({ ...x, color: brandRamp[idx % brandRamp.length] })), ca.total_works) + '</div>' +
          '<div class="analytics-card"><div class="analytics-card-head"><h3>Masters &amp; Musical Works Matching</h3><span class="analytics-denom">' + esc(Number(ca.total_recordings || 0).toLocaleString('en-US')) + ' masters</span></div>' + renderBarsHtml((ca.matching_breakdown || []).map((x, idx) => ({ ...x, color: brandRamp[idx % 3] })), ca.total_recordings) + '</div>' +
        '</div>';
    }
    sec.innerHTML = secHtml;
    const btnRev = $('ovGoReconciliation');
    if (btnRev) btnRev.onclick = () => navigate('Catalog', 'Reconciliation');

    for (const release of data.items) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'release-card-h';
      const url = coverUrl(release, true);
      const title = value(release, 'titolo');
      const initSrc = url ? ((url.startsWith('data:') || url.startsWith('blob:')) ? url : (typeof BLANK_ART_SVG !== 'undefined' ? BLANK_ART_SVG : '')) : '';
      card.innerHTML =
        (url
          ? '<img alt="" src="' + esc(initSrc) + '" data-art-src="' + esc(url) + '" data-art-title="' + esc(title) + '">'
          : '<span class="release-placeholder-sm">♫</span>') +
        '<div class="release-card-h-meta">' +
          '<strong>' + esc(title) + '</strong>' +
          '<span>' + esc(value(release, 'formato')) + ' · ' + esc(value(release, 'data_uscita')) + '</span>' +
          '<span class="rc-upc">' + esc(release.upc_ean || release.uscita_id || '—') + '</span>' +
        '</div>';
      card.onclick = () => {
        resetModalHistory();
        navigate('Catalog', 'Products');
        details(release, false);
      };
      latest.append(card);
    }
    if (typeof hydrateMediaElements === 'function') hydrateMediaElements(latest);
    if (!data.items.length) latest.textContent = 'No releases found.';
  } catch {
    syncBrandLandingVisibility();
    box.innerHTML =
      '<div class="guest-hero-card">' +
      '<div><h2>oma. · Sign In Required</h2>' +
      '<p>Sign in with your operator or administrator credentials to manage catalog releases, musical works, CWR splits, ZAV packages, agreements and royalties. Guest mode allows verifying any ZAV container via the Decoder.</p></div>' +
      '<div class="guest-hero-actions">' +
      '<button type="button" class="primary" onclick="openLoginModal()">Sign In / Account</button>' +
      '<button type="button" onclick="navigate(\'ZAV Packages\', \'Workstation decoder\')">Open ZAV Decoder (Guest)</button>' +
      '</div></div>';
    latest.textContent = '';
  }
}

(async () => {
  initThemeSwitcher();
  try {
    updateAuthUI();
    const overview = sample ? { clients: [{ cliente_id: 'C-001' }, { cliente_id: 'C-002' }] } : await api('overview');
    const clientSel = $('client');
    clientSel.replaceChildren();
    const ovClients = overview.clients || [];
    if ((isGlobalAdmin && ovClients.length > 1) || sample) clientSel.add(new Option('All clients', 'ALL'));
    for (const c of ovClients) {
      clientSel.add(new Option(c.nome ? (c.cliente_id + ' · ' + c.nome) : c.cliente_id, c.cliente_id));
    }
    editClient = overview.edit_client || (ovClients.length === 1 ? ovClients[0].cliente_id : null);
    if (editClient && [...clientSel.options].some((o) => o.value === editClient)) {
      clientSel.value = editClient;
    }
    $('mode').textContent = sample ? 'Design preview' : (isGlobalAdmin ? 'Global Admin' : (editClient ? ('Tenant · ' + editClient) : 'Authenticated workspace'));
    updateSessionTelemetryUI();
  } catch {
    $('mode').textContent = 'Sign in required';
    updateSessionTelemetryUI();
  }
  const qs = new URLSearchParams(location.search);
  const initArea = qs.get('area');
  const initTab = qs.get('tab');
  const initId = qs.get('id') || qs.get('release');
  if (initArea && Object.prototype.hasOwnProperty.call(sections, initArea)) {
    const validTab = initTab && sections[initArea].includes(initTab) ? initTab : (sections[initArea][0] || null);
    navigate(initArea, validTab);
    if (initId && validTab && config[validTab] && config[validTab][0] && !sample && activeToken) {
      try {
        const d = await api(config[validTab][0] + '/' + encodeURIComponent(initId), { cliente_id: $('client').value || editClient || 'ALL' });
        const row = d[{ Products: 'release', Works: 'work', Recordings: 'recording' }[validTab]];
        if (row) await details(row, true);
      } catch {}
    }
  } else {
    navigate('Overview', null);
    if (initId && !sample && activeToken) {
      try {
        const d = await api('releases/' + encodeURIComponent(initId), { cliente_id: editClient || 'ALL' });
        navigate('Catalog', 'Products');
        await details(d.release, true);
      } catch {}
    }
  }
})();

async function openPrivateStatementExtract() {
  resetModalHistory();
  modal('Isolated Private Statement Extract', '<p class="note">Querying unified private online read gateway with active representation <strong>' + esc(activeSubject || 'default') + '</strong>…</p><pre id="privStmtOut" style="white-space:pre-wrap;font-size:12px"></pre>');
  try {
    const data = await api('zav/private/read', {
      resource_type: 'statement_extract',
      resource_id: activeSubject || 'self',
      cliente_id: $('client').value
    });
    const out = $('privStmtOut');
    if (out) out.textContent = JSON.stringify(data, null, 2);
  } catch (err) {
    const out = $('privStmtOut');
    if (out) out.textContent = 'Access denied / error: ' + err.message;
  }
}

function openPrivateGatewayModal(defaultType) {
  resetModalHistory();
  modal('Unified Private Online Read Gateway', '<form id="privGwForm">' +
    '<p class="note">Every private document, package section, statement extract and master original is authorized via <code>GET /api/zav/private/read</code> using your selected verified subject (<code>X-OMA-Subject: ' + esc(activeSubject || 'auto') + '</code>).</p>' +
    '<div class="fields">' +
    '<label>Resource Type<select name="resource_type">' +
    '<option value="agreement_document"' + (defaultType === 'agreement_document' ? ' selected' : '') + '>agreement_document (Encrypted Contract Original)</option>' +
    '<option value="package_private"' + (defaultType === 'package_private' ? ' selected' : '') + '>package_private (ZAV Private Section & Attachments)</option>' +
    '<option value="statement_extract"' + (defaultType === 'statement_extract' ? ' selected' : '') + '>statement_extract (Isolated Multi-Domain Extract)</option>' +
    '<option value="master_original"' + (defaultType === 'master_original' ? ' selected' : '') + '>master_original (Authorized Lossless Master)</option>' +
    '</select></label>' +
    '<label>Resource ID<input name="resource_id" required placeholder="AGR-... / ZAV-... / R-... / self" value="' + (defaultType === 'statement_extract' ? 'self' : '') + '"></label>' +
    '<label>Version / Rev<input name="version" type="number" min="1" value="1"></label>' +
    '</div>' +
    '<output id="privGwOut"></output>' +
    '<button type="submit" class="primary">Authorize &amp; Read Online</button>' +
    '<pre id="privGwPre" style="white-space:pre-wrap;font-size:12px;margin-top:12px"></pre></form>');

  $('privGwForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('privGwOut'), pre = $('privGwPre');
    out.textContent = 'Authorizing via private online gateway…';
    pre.textContent = '';
    try {
      const url = getEndpointUrl('/api/zav/private/read', {
        resource_type: f.elements.resource_type.value,
        resource_id: f.elements.resource_id.value.trim(),
        version: f.elements.version.value || '1',
        cliente_id: $('client').value
      });
      const res = await fetch(url, { headers: getAuthHeaders() });
      const ctype = (res.headers.get('Content-Type') || '').toLowerCase();
      if (!res.ok) {
        const err = await res.json().catch(() => ({ error: 'HTTP ' + res.status }));
        out.textContent = 'Denied (' + res.status + ' · ' + (err.code || 'ACCESS_DENIED') + '): ' + (err.error || 'Access denied');
        return;
      }
      if (ctype.includes('text/html') || ctype.includes('application/xhtml+xml')) {
        out.textContent = 'Blocked (UNEXPECTED_HTML_RESPONSE): gateway returned an HTML page instead of an OMA private payload.';
        return;
      }
      const rtype = f.elements.resource_type.value;
      const isJsonResource = (rtype === 'package_private' || rtype === 'statement_extract');
      if (isJsonResource) {
        if (!ctype.includes('application/json')) {
          out.textContent = 'Blocked (UNEXPECTED_CONTENT_TYPE): expected JSON payload, got ' + (ctype || 'unknown');
          return;
        }
        const data = await res.json();
        out.textContent = 'Authorized (' + res.status + ') · SHA-256: ' + (res.headers.get('X-Payload-SHA256') || 'verified');
        pre.textContent = JSON.stringify(data, null, 2);
      } else {
        if (ctype.includes('application/json')) {
          out.textContent = 'Blocked (UNEXPECTED_JSON_FOR_BINARY): expected binary document/master, got JSON.';
          return;
        }
        const sha = (res.headers.get('X-Payload-SHA256') || '').trim().toLowerCase();
        if (!/^[a-f0-9]{64}$/.test(sha)) {
          out.textContent = 'Blocked (MISSING_OR_INVALID_DIGEST_HEADER): missing valid 64-hex X-Payload-SHA256.';
          return;
        }
        const buf = await res.arrayBuffer();
        if (!buf.byteLength) {
          out.textContent = 'Blocked (EMPTY_PAYLOAD): gateway returned 0 bytes.';
          return;
        }
        const computedBytes = await crypto.subtle.digest('SHA-256', buf);
        const computedSha = Array.from(new Uint8Array(computedBytes), (x) => x.toString(16).padStart(2, '0')).join('');
        if (computedSha !== sha) {
          out.textContent = 'Blocked (INTEGRITY_MISMATCH): downloaded digest does not match X-Payload-SHA256.';
          return;
        }
        const blob = new Blob([buf], { type: ctype || 'application/octet-stream' });
        const dlUrl = URL.createObjectURL(blob);
        out.innerHTML = 'Authorized (' + buf.byteLength + ' bytes) · SHA-256: <code>' + esc(sha) + '</code> · <a href="' + dlUrl + '" download="private_resource.bin">Save verified copy</a>';
      }
    } catch (err) {
      out.textContent = 'Gateway error: ' + err.message;
    }
  };
}

/* ==========================================================================
   Spotify Embed Drawer & Master Catalog Reconciliation Queue
   ========================================================================== */
function openSpotifyDrawer(kind, spotifyId, title) {
  if (!spotifyId) return;
  const safeKind = kind === 'album' ? 'album' : 'track';
  const safeId = String(spotifyId).replace(/[^A-Za-z0-9]/g, '');
  if (!safeId) return;
  let drawer = $('omaSpotifyDrawer');
  if (!drawer) {
    drawer = document.createElement('aside');
    drawer.id = 'omaSpotifyDrawer';
    drawer.className = 'spotify-drawer';
    drawer.innerHTML =
      '<div class="spotify-drawer-head">' +
        '<strong id="omaSpotifyTitle">Spotify Preview</strong>' +
        '<button type="button" id="omaSpotifyClose" aria-label="Close Spotify player">Close</button>' +
      '</div>' +
      '<iframe id="omaSpotifyFrame" width="100%" height="152" frameborder="0" allow="autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture" loading="lazy"></iframe>';
    document.body.appendChild(drawer);
    $('omaSpotifyClose').onclick = () => {
      drawer.hidden = true;
      $('omaSpotifyFrame').src = 'about:blank';
    };
  }
  $('omaSpotifyTitle').textContent = title ? ('Spotify · ' + title) : 'Spotify Preview';
  const themeParam = document.documentElement.getAttribute('data-theme') === 'dark' ? '0' : '1';
  $('omaSpotifyFrame').src = 'https://open.spotify.com/embed/' + safeKind + '/' + safeId + '?utm_source=generator&theme=' + themeParam;
  drawer.hidden = false;
}
window.openSpotifyDrawer = openSpotifyDrawer;

let reconState = { q: '', category: 'ALL', status: 'pending', offset: 0, limit: 25 };

async function renderReconciliationPanel() {
  $('gridSection').hidden = true;
  const box = $('contextSummary');
  box.hidden = false;
  box.innerHTML = '<section class="panel" style="padding:20px 24px"><p class="note">Loading catalog reconciliation queue…</p></section>';
  const client = $('client').value;
  try {
    const data = await api('zav/reviews', {
      cliente_id: client,
      q: reconState.q,
      category: reconState.category,
      status: reconState.status,
      limit: reconState.limit,
      offset: reconState.offset
    });
    const sum = data.summary || { total: 0, decided: 0, pending: 0, categories: [] };
    const cats = sum.categories || [];
    const list = data.items || [];
    const pct = sum.total ? ((sum.decided / sum.total) * 100).toFixed(1) : '0.0';

    box.innerHTML =
      '<section class="panel recon-panel" data-testid="reconciliation-panel">' +
        '<div class="recon-head">' +
          '<div>' +
            '<h2 style="margin:0 0 4px">Catalog Reconciliation Queue</h2>' +
            '<p class="note" style="margin:0">Every decision is persisted directly to the server database with actor and timestamp. Click Option 1 or Option 2 to select (click again to clear).</p>' +
          '</div>' +
          '<div class="recon-kpis">' +
            '<span class="pill" data-tone="' + (sum.decided > 0 ? 'success' : 'warning') + '">Decided: ' + esc(sum.decided) + ' / ' + esc(sum.total) + ' (' + pct + '%)</span>' +
            '<span class="pill">Pending: ' + esc(sum.pending) + '</span>' +
            '<button type="button" id="reconExportCsv">Export Decided CSV</button>' +
          '</div>' +
        '</div>' +
        '<div class="recon-toolbar">' +
          '<input type="search" id="reconSearch" placeholder="Search review ID, artist, ISRC, work code or title…" value="' + esc(reconState.q) + '">' +
          '<select id="reconCat">' +
            '<option value="ALL">All categories (' + esc(sum.total) + ')</option>' +
            cats.map((c) => '<option value="' + esc(c.category) + '"' + (reconState.category === c.category ? ' selected' : '') + '>' + esc(c.category) + ' (' + esc(c.decided) + '/' + esc(c.total) + ')</option>').join('') +
          '</select>' +
          '<select id="reconStatus">' +
            '<option value="pending"' + (reconState.status === 'pending' ? ' selected' : '') + '>Pending only (' + esc(sum.pending) + ')</option>' +
            '<option value="decided"' + (reconState.status === 'decided' ? ' selected' : '') + '>Decided only (' + esc(sum.decided) + ')</option>' +
            '<option value="all"' + (reconState.status === 'all' ? ' selected' : '') + '>All items (' + esc(sum.total) + ')</option>' +
          '</select>' +
        '</div>' +
        '<div class="recon-list">' +
          (list.length
            ? list.map((d) => {
                const dec = d.decision || '';
                const spHtml = d.spotify_track_id
                  ? '<button type="button" data-spotify-kind="track" data-spotify-id="' + esc(d.spotify_track_id) + '" data-spotify-title="' + esc(d.artist || d.review_id) + '">▶ Spotify</button>' +
                    (d.spotify_url ? ' <a class="dsp-link-btn" href="' + esc(d.spotify_url) + '" target="_blank" rel="noopener noreferrer">↗</a>' : '')
                  : (d.spotify_url ? '<a class="dsp-link-btn" href="' + esc(d.spotify_url) + '" target="_blank" rel="noopener noreferrer">Spotify ↗</a>' : '');
                return '<article class="recon-card" data-review-id="' + esc(d.review_id) + '">' +
                  '<div class="recon-card-top">' +
                    '<div class="recon-meta">' +
                      '<span class="pill-code">' + esc(d.review_id) + '</span>' +
                      '<span class="pill">' + esc(d.category) + '</span>' +
                      '<strong>' + esc(d.artist || '—') + '</strong>' +
                      '<span class="pill-code">' + esc(d.identifier) + '</span>' +
                    '</div>' +
                    '<div class="recon-actions">' + spHtml + '</div>' +
                  '</div>' +
                  '<p class="recon-question">' + esc(d.question) + '</p>' +
                  '<div class="recon-opts">' +
                    '<button type="button" class="recon-opt' + (dec === 'option_1' ? ' is-selected' : '') + '" data-rid="' + esc(d.review_id) + '" data-opt="option_1">' +
                      '<span class="recon-opt-tag">' + (dec === 'option_1' ? '✓ OPTION 1 SELECTED' : 'OPTION 1 (SIAE / Action A)') + '</span>' +
                      '<span>' + esc(d.option_1) + '</span>' +
                    '</button>' +
                    '<button type="button" class="recon-opt' + (dec === 'option_2' ? ' is-selected' : '') + '" data-rid="' + esc(d.review_id) + '" data-opt="option_2">' +
                      '<span class="recon-opt-tag">' + (dec === 'option_2' ? '✓ OPTION 2 SELECTED' : 'OPTION 2 (Distributor / Spotify / Action B)') + '</span>' +
                      '<span>' + esc(d.option_2) + '</span>' +
                    '</button>' +
                  '</div>' +
                  (d.decided_by ? '<div class="recon-audit">Saved by <strong>' + esc(d.decided_by) + '</strong> · ' + esc(d.decided_at || '') + '</div>' : '') +
                '</article>';
              }).join('')
            : '<p class="note" style="padding:18px 0">No reconciliation items match the current filters.</p>') +
        '</div>' +
        '<div class="recon-pager">' +
          '<span class="muted">' + (data.total ? ((reconState.offset + 1) + '–' + Math.min(reconState.offset + reconState.limit, data.total) + ' of ' + data.total + ' items') : '0 items') + '</span>' +
          '<div style="display:flex;gap:8px">' +
            '<button type="button" id="reconPrev"' + (reconState.offset <= 0 ? ' disabled' : '') + '>Previous</button>' +
            '<button type="button" id="reconNext"' + (reconState.offset + reconState.limit >= data.total ? ' disabled' : '') + '>Next</button>' +
          '</div>' +
        '</div>' +
      '</section>';

    let stTimer;
    $('reconSearch').oninput = (e) => {
      clearTimeout(stTimer);
      stTimer = setTimeout(() => { reconState.q = e.target.value.trim(); reconState.offset = 0; renderReconciliationPanel(); }, 220);
    };
    $('reconCat').onchange = (e) => { reconState.category = e.target.value; reconState.offset = 0; renderReconciliationPanel(); };
    $('reconStatus').onchange = (e) => { reconState.status = e.target.value; reconState.offset = 0; renderReconciliationPanel(); };
    $('reconPrev').onclick = () => { reconState.offset = Math.max(0, reconState.offset - reconState.limit); renderReconciliationPanel(); };
    $('reconNext').onclick = () => { reconState.offset += reconState.limit; renderReconciliationPanel(); };

    box.querySelectorAll('.recon-opt').forEach((btn) => {
      btn.onclick = async () => {
        const rid = btn.getAttribute('data-rid');
        const opt = btn.getAttribute('data-opt');
        const card = btn.closest('.recon-card');
        const prevBtn = card ? card.querySelector('.recon-opt.is-selected') : null;
        const prevDecision = prevBtn ? prevBtn.getAttribute('data-opt') : '';
        const nextDecision = btn.classList.contains('is-selected') ? '' : opt;
        btn.disabled = true;
        try {
          await apiPostJson('zav/reviews/decide', { review_id: rid, decision: nextDecision, cliente_id: client });
          await renderReconciliationPanel();
          if (typeof window.showToast === 'function') {
            window.showToast(
              nextDecision ? (rid + ' saved (' + (nextDecision === 'option_1' ? 'Option 1' : 'Option 2') + ')') : (rid + ' decision cleared'),
              {
                tone: 'success',
                onUndo: async () => {
                  await apiPostJson('zav/reviews/decide', { review_id: rid, decision: prevDecision, cliente_id: client });
                  await renderReconciliationPanel();
                  window.showToast('Reverted ' + rid, { duration: 2000 });
                }
              }
            );
          }
        } catch (err) {
          btn.disabled = false;
          if (typeof window.showToast === 'function') window.showToast(err.message || 'Failed to save decision', { tone: 'danger' });
        }
      };
    });

    $('reconExportCsv').onclick = async () => {
      try {
        const allDec = await api('zav/reviews', { cliente_id: client, status: 'decided', limit: 500, offset: 0 });
        const rows = [['Review_ID', 'Category', 'Identifier', 'Artist', 'Decision', 'Chosen_Text', 'Decided_By', 'Decided_At']];
        (allDec.items || []).forEach((it) => {
          rows.push([
            it.review_id, it.category, it.identifier, it.artist, it.decision || '',
            it.decision === 'option_1' ? it.option_1 : (it.decision === 'option_2' ? it.option_2 : ''),
            it.decided_by || '', it.decided_at || ''
          ]);
        });
        const csv = rows.map((r) => r.map((v) => '"' + String(v ?? '').replace(/"/g, '""') + '"').join(',')).join('\n');
        const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'oma_reconciliation_decisions_' + client + '.csv';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        if (typeof window.showToast === 'function') window.showToast('Exported ' + (allDec.items || []).length + ' decided items to CSV', { tone: 'success' });
      } catch (err) {
        if (typeof window.showToast === 'function') window.showToast(err.message || 'CSV export failed', { tone: 'danger' });
      }
    };
  } catch (err) {
    box.innerHTML = '<section class="panel" style="padding:20px 24px"><p class="note">Unable to load reconciliation queue: ' + esc(err.message || 'Sign in as a catalog operator or Global Admin.') + '</p></section>';
  }
}

/* ==========================================================================
   Catalog Playlists Manager (Create, Reorder, Add from Recordings, CSV & .zav)
   ========================================================================== */
let activePlaylistId = null;

function openCreatePlaylistModal(prefillRecordingIds = []) {
  resetModalHistory();
  modal('New Playlist', '<form id="createPlForm">' +
    '<label>Playlist Title<input name="title" required maxlength="160" placeholder="e.g. Sync Pitch · Indie Italy 2026"></label>' +
    '<div class="fields">' +
      '<label>Purpose<select name="purpose"><option>Pitching / Sync</option><option>Partner Delivery</option><option>Editorial</option><option>Press / Promo</option><option>Internal Selection</option></select></label>' +
    '</div>' +
    '<label>Description / Brief<textarea name="description" rows="3" placeholder="Optional context, mood, target partner or campaign notes"></textarea></label>' +
    (prefillRecordingIds.length ? '<p class="note">Includes <strong>' + prefillRecordingIds.length + ' selected recording(s)</strong>.</p>' : '') +
    '<output id="createPlOut"></output>' +
    '<button type="submit" class="primary">Create Playlist</button>' +
  '</form>');
  $('createPlForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('createPlOut');
    out.textContent = 'Creating playlist…';
    try {
      const res = await apiPostJson('zav/playlists', {
        action: 'create',
        cliente_id: $('client').value,
        title: f.elements.title.value.trim(),
        purpose: f.elements.purpose.value,
        description: f.elements.description.value.trim(),
        recording_ids: prefillRecordingIds
      });
      $('detail').close();
      activePlaylistId = res.playlist.playlist_id;
      if (typeof window.showToast === 'function') window.showToast('Playlist "' + res.playlist.title + '" created', { tone: 'success' });
      navigate('Catalog', 'Playlists');
    } catch (err) {
      out.textContent = err.message || 'Could not create playlist';
    }
  };
}
window.openCreatePlaylistModal = openCreatePlaylistModal;

async function openAddToPlaylistModal(recordingIds) {
  const ids = (recordingIds || []).filter(Boolean);
  if (!ids.length) return;
  resetModalHistory();
  modal('Add ' + ids.length + ' Recording(s) to Playlist', '<div id="addPlBox"><p class="note">Loading playlists…</p></div>');
  try {
    const data = await api('zav/playlists', { cliente_id: $('client').value });
    const pls = data.items || [];
    $('addPlBox').innerHTML =
      (pls.length
        ? '<form id="pickPlForm">' +
            '<label>Choose existing playlist<select name="playlist_id">' +
              pls.map((p) => '<option value="' + esc(p.playlist_id) + '">' + esc(p.title) + ' (' + esc(p.track_count) + ' tracks · ' + esc(p.purpose) + ')</option>').join('') +
            '</select></label>' +
            '<output id="pickPlOut"></output>' +
            '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">' +
              '<button type="submit" class="primary">Add to Selected Playlist</button>' +
              '<button type="button" id="newPlFromPicker">+ Create New Playlist Instead</button>' +
            '</div>' +
          '</form>'
        : '<p class="note">No playlists exist yet for this catalog.</p><button type="button" class="primary" id="newPlFromPicker">+ Create New Playlist with ' + ids.length + ' Track(s)</button>');
    if ($('newPlFromPicker')) {
      $('newPlFromPicker').onclick = () => openCreatePlaylistModal(ids);
    }
    if ($('pickPlForm')) {
      $('pickPlForm').onsubmit = async (e) => {
        e.preventDefault();
        const pid = e.currentTarget.elements.playlist_id.value;
        try {
          const res = await apiPostJson('zav/playlists', { action: 'add_tracks', playlist_id: pid, recording_ids: ids, cliente_id: $('client').value });
          $('detail').close();
          if (typeof window.showToast === 'function') window.showToast('Added ' + res.added + ' track(s) to playlist (' + res.track_count + ' total)', { tone: 'success' });
          if (typeof window.oma2ClearBulk === 'function') window.oma2ClearBulk(true);
        } catch (err) {
          $('pickPlOut').textContent = err.message || 'Failed to add tracks';
        }
      };
    }
  } catch (err) {
    $('addPlBox').innerHTML = '<p class="note">' + esc(err.message || 'Unable to load playlists') + '</p>';
  }
}
window.openAddToPlaylistModal = openAddToPlaylistModal;

function openExportPlaylistZavModal(pl) {
  resetModalHistory();
  modal('Export Playlist as ZAV Package', '<form id="plZavForm">' +
    '<p class="note">Generates an Ed25519-signed ZAV container for <strong>' + esc(pl.title) + '</strong> (' + esc(pl.track_count) + ' tracks), preserving track order, ISRCs, CWR splits, credits, Spotify links and authorized covers.</p>' +
    '<div class="fields">' +
      '<label>Container Profile<select name="package_type"><option value="light" selected>Light (.zavlight · Metadata, CWR splits, DSP links &amp; covers — works for all tracks)</option><option value="full">Full (.zav · Includes AES-256-GCM encrypted audio masters where uploaded)</option></select></label>' +
    '</div>' +
    '<div class="fields">' +
      '<label>Recipient / Partner<input name="recipient" required value="PARTNER-SYNC-PITCH"></label>' +
      '<label>Territory<input name="territory" required value="WW" maxlength="5"></label>' +
    '</div>' +
    '<output id="plZavOut"></output>' +
    '<button type="submit" class="primary">Sign &amp; Download Playlist ZAV</button>' +
  '</form>');
  $('plZavForm').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.currentTarget, out = $('plZavOut');
    out.textContent = 'Signing playlist ZAV container…';
    try {
      const res = await apiPostJson('zav/playlists/export-zav', {
        playlist_id: pl.playlist_id,
        package_type: f.elements.package_type.value,
        recipient: f.elements.recipient.value.trim(),
        territory: f.elements.territory.value.trim().toUpperCase(),
        cliente_id: $('client').value
      });
      const ext = res.package_type === 'full' ? '.zav' : '.zavlight';
      const dl = await downloadAuthenticatedBinary(res.download_endpoint, res.package_id + '_rev' + res.revision + ext);
      out.innerHTML = '✓ Exported <strong>' + esc(dl.filename) + '</strong> (' + Number(res.byte_size).toLocaleString('en-US') + ' bytes) · SHA-256: <code>' + esc(String(res.package_sha256).slice(0, 20)) + '…</code>';
      if (typeof window.showToast === 'function') window.showToast('Downloaded ' + dl.filename, { tone: 'success' });
    } catch (err) {
      out.textContent = err.message || 'Playlist ZAV export failed';
    }
  };
}

async function renderPlaylistsPanel() {
  $('gridSection').hidden = true;
  const box = $('contextSummary');
  box.hidden = false;
  box.innerHTML = '<section class="panel" style="padding:20px 24px"><p class="note">Loading playlists…</p></section>';
  const client = $('client').value;
  try {
    const data = await api('zav/playlists', { cliente_id: client });
    const pls = data.items || [];
    if (!activePlaylistId && pls.length) activePlaylistId = pls[0].playlist_id;
    if (activePlaylistId && !pls.some((p) => p.playlist_id === activePlaylistId)) {
      activePlaylistId = pls.length ? pls[0].playlist_id : null;
    }

    let detail = null;
    if (activePlaylistId) {
      detail = await api('zav/playlists/' + encodeURIComponent(activePlaylistId), { cliente_id: client });
    }

    const listHtml = pls.length
      ? pls.map((p) =>
          '<button type="button" class="pl-list-item' + (p.playlist_id === activePlaylistId ? ' is-active' : '') + '" data-pl-id="' + esc(p.playlist_id) + '">' +
            '<div><strong>' + esc(p.title) + '</strong><div class="pl-list-meta"><span class="pill">' + esc(p.purpose) + '</span><span>' + esc(p.track_count) + ' tracks · ' + esc(formatDuration(p.total_duration_sec || 0)) + '</span></div></div>' +
          '</button>'
        ).join('')
      : '<div class="pl-empty"><p class="note">No playlists created yet.</p><button type="button" class="primary" id="plEmptyCreateBtn">+ Create First Playlist</button></div>';

    let detailHtml = '<div class="pl-empty"><p class="note">Select a playlist on the left or create a new one.</p></div>';
    if (detail && detail.playlist) {
      const pl = detail.playlist;
      const trks = detail.tracks || [];
      detailHtml =
        '<div class="pl-detail-head">' +
          '<div>' +
            '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
              '<h2 style="margin:0">' + esc(pl.title) + '</h2>' +
              '<span class="pill">' + esc(pl.purpose) + '</span>' +
              '<span class="pill-code" title="Click to copy">' + esc(pl.playlist_id) + '</span>' +
            '</div>' +
            (pl.description ? '<p class="note" style="margin:6px 0 0">' + esc(pl.description) + '</p>' : '') +
            '<p class="muted" style="font-size:12px;margin:6px 0 0">' + esc(pl.track_count) + ' tracks · Total duration ' + esc(formatDuration(pl.total_duration_sec || 0)) + '</p>' +
          '</div>' +
          '<div class="insp-action-row">' +
            '<button type="button" id="plExportCsvBtn">Export CSV</button>' +
            '<button type="button" class="primary" id="plExportZavBtn">Export .zav / .zavlight</button>' +
            '<button type="button" class="danger" id="plDeleteBtn">Delete</button>' +
          '</div>' +
        '</div>' +
        '<div class="pl-add-bar">' +
          '<input type="search" id="plTrackSearch" placeholder="Search catalog recordings by title, artist or ISRC to add…" autocomplete="off">' +
          '<div id="plTrackResults" class="pl-search-results"></div>' +
        '</div>' +
        '<div class="pl-tracks-header" aria-hidden="true"><span>#</span><span>Track</span><span>ISRC</span><span>Duration</span><span>Preview</span><span style="text-align:right">Order</span></div>' +
        '<div class="pl-tracks-list">' +
          (trks.length
            ? trks.map((t, idx) =>
                '<div class="pl-track-row" data-rid="' + esc(t.registrazione_id) + '">' +
                  '<span class="track-pos">' + String(idx + 1).padStart(2, '0') + '</span>' +
                  '<div class="pl-track-main">' +
                    '<button type="button" class="inline-play-btn pl-play-btn" data-pl-idx="' + idx + '" title="Play audio">▶</button>' +
                    '<div><strong>' + esc(t.titolo) + '</strong><span class="muted" style="font-size:12px">' + esc(t.artista_nome || '—') + ' · ' + esc(t.etichetta || '—') + '</span></div>' +
                  '</div>' +
                  '<div>' + (t.isrc_normalized ? '<span class="pill-code" title="Click to copy">' + esc(t.isrc_normalized) + '</span>' : '—') + '</div>' +
                  '<span class="deck-time">' + esc(formatDuration(t.durata_sec || 0)) + '</span>' +
                  '<div>' + (t.spotify_id ? '<button type="button" data-spotify-kind="track" data-spotify-id="' + esc(t.spotify_id) + '" data-spotify-title="' + esc((t.artista_nome ? t.artista_nome + ' — ' : '') + t.titolo) + '">▶ Spotify</button>' : '<span class="muted">—</span>') + '</div>' +
                  '<div class="pl-track-ops">' +
                    '<button type="button" class="icon-chip-btn pl-up-btn" data-idx="' + idx + '"' + (idx === 0 ? ' disabled' : '') + ' title="Move up">↑</button>' +
                    '<button type="button" class="icon-chip-btn pl-dn-btn" data-idx="' + idx + '"' + (idx === trks.length - 1 ? ' disabled' : '') + ' title="Move down">↓</button>' +
                    '<button type="button" class="icon-chip-btn pl-rm-btn" data-rid="' + esc(t.registrazione_id) + '" title="Remove from playlist">×</button>' +
                  '</div>' +
                '</div>'
              ).join('')
            : '<p class="note" style="padding:18px 0">This playlist has no tracks yet. Search above or select recordings in the Recordings tab and click "+ Add to Playlist".</p>') +
        '</div>';
    }

    box.innerHTML =
      '<section class="pl-shell" data-testid="playlists-panel">' +
        '<div class="panel pl-sidebar">' +
          '<div class="pl-sidebar-head"><strong>Playlists (' + pls.length + ')</strong><button type="button" class="primary" id="plNewBtn">+ New</button></div>' +
          '<div class="pl-list">' + listHtml + '</div>' +
        '</div>' +
        '<div class="panel pl-detail">' + detailHtml + '</div>' +
      '</section>';

    if ($('plNewBtn')) $('plNewBtn').onclick = () => openCreatePlaylistModal();
    if ($('plEmptyCreateBtn')) $('plEmptyCreateBtn').onclick = () => openCreatePlaylistModal();
    box.querySelectorAll('.pl-list-item').forEach((btn) => {
      btn.onclick = () => {
        activePlaylistId = btn.getAttribute('data-pl-id');
        renderPlaylistsPanel();
      };
    });

    if (detail && detail.playlist) {
      const pl = detail.playlist;
      const trks = detail.tracks || [];
      if ($('plExportCsvBtn')) $('plExportCsvBtn').onclick = () => exportCatalogCsv('playlist', { id: pl.playlist_id });
      if ($('plExportZavBtn')) $('plExportZavBtn').onclick = () => openExportPlaylistZavModal(pl);
      if ($('plDeleteBtn')) $('plDeleteBtn').onclick = async () => {
        if (!confirm('Delete playlist "' + pl.title + '"?')) return;
        await apiPostJson('zav/playlists', { action: 'delete', playlist_id: pl.playlist_id, cliente_id: client });
        activePlaylistId = null;
        if (typeof window.showToast === 'function') window.showToast('Deleted playlist "' + pl.title + '"', { tone: 'success' });
        renderPlaylistsPanel();
      };

      box.querySelectorAll('.pl-play-btn').forEach((btn) => {
        btn.onclick = () => {
          const t = trks[Number(btn.getAttribute('data-pl-idx'))];
          if (t && typeof toggleTrackPlayback === 'function') toggleTrackPlayback(t, {});
        };
      });

      const reorderTracks = async (fromIdx, toIdx) => {
        const orderedIds = trks.map((x) => x.registrazione_id);
        const [moved] = orderedIds.splice(fromIdx, 1);
        orderedIds.splice(toIdx, 0, moved);
        await apiPostJson('zav/playlists', { action: 'reorder', playlist_id: pl.playlist_id, recording_ids: orderedIds, cliente_id: client });
        renderPlaylistsPanel();
      };
      box.querySelectorAll('.pl-up-btn').forEach((b) => {
        b.onclick = () => reorderTracks(Number(b.getAttribute('data-idx')), Number(b.getAttribute('data-idx')) - 1);
      });
      box.querySelectorAll('.pl-dn-btn').forEach((b) => {
        b.onclick = () => reorderTracks(Number(b.getAttribute('data-idx')), Number(b.getAttribute('data-idx')) + 1);
      });
      box.querySelectorAll('.pl-rm-btn').forEach((b) => {
        b.onclick = async () => {
          const rid = b.getAttribute('data-rid');
          await apiPostJson('zav/playlists', { action: 'remove_track', playlist_id: pl.playlist_id, registrazione_id: rid, cliente_id: client });
          if (typeof window.showToast === 'function') window.showToast('Removed track from playlist', { duration: 1800 });
          renderPlaylistsPanel();
        };
      });

      let plTimer;
      const srch = $('plTrackSearch');
      const resBox = $('plTrackResults');
      if (srch && resBox) {
        srch.oninput = () => {
          clearTimeout(plTimer);
          const q = srch.value.trim();
          if (q.length < 2) { resBox.innerHTML = ''; return; }
          plTimer = setTimeout(async () => {
            try {
              const found = await api('recordings', { q, cliente_id: client, limit: 8, offset: 0 });
              const list = found.items || [];
              resBox.innerHTML = list.length
                ? list.map((rec) =>
                    '<button type="button" class="pl-search-hit" data-add-rid="' + esc(rec.registrazione_id) + '">' +
                      '<span><strong>' + esc(rec.titolo) + '</strong> — ' + esc(rec.artista_nome || '') + '</span>' +
                      '<span class="pill-code">' + esc(rec.isrc_normalized || rec.registrazione_id) + ' · + Add</span>' +
                    '</button>'
                  ).join('')
                : '<p class="note" style="padding:8px 10px;margin:0">No matching recordings.</p>';
              resBox.querySelectorAll('.pl-search-hit').forEach((hit) => {
                hit.onclick = async () => {
                  const rid = hit.getAttribute('data-add-rid');
                  await apiPostJson('zav/playlists', { action: 'add_tracks', playlist_id: pl.playlist_id, recording_ids: [rid], cliente_id: client });
                  srch.value = '';
                  resBox.innerHTML = '';
                  if (typeof window.showToast === 'function') window.showToast('Track added to "' + pl.title + '"', { tone: 'success' });
                  renderPlaylistsPanel();
                };
              });
            } catch {}
          }, 180);
        };
      }
    }
  } catch (err) {
    box.innerHTML = '<section class="panel" style="padding:20px 24px"><p class="note">Unable to load playlists: ' + esc(err.message || 'Sign in required') + '</p></section>';
  }
}

window.addEventListener('DOMContentLoaded', () => {
  updateAuthUI();
  const subjSel = $('actingSubject');
  if (subjSel) {
    subjSel.onchange = () => {
      activeSubject = subjSel.value;
      localStorage.setItem('oma_subject', activeSubject);
      if (area !== 'Overview') load();
    };
  }
  const clientSel = $('client');
  if (clientSel) {
    clientSel.addEventListener('change', () => {
      refreshRepresentations(clientSel.value);
    });
  }
  if (activeToken && !sample) {
    refreshRepresentations(clientSel ? clientSel.value : null);
  }
  const form = $('loginForm');
  if (form) {
    form.onsubmit = (e) => {
      e.preventDefault();
      performLogin($('loginUserId').value.trim(), $('loginPassword').value);
    };
  }
});
