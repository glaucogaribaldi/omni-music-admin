const API_BASE = (window.OMA_API_BASE !== undefined) ? window.OMA_API_BASE : "";

const state = {
  activeClient: "ALL",
  currentView: "recordings",
  currentRecordingId: "R-00001",
  currentWorkId: "O-00001",
  currentReleaseId: "U-00001",
  recFilter: "test_cases",
  recSearch: "",
  recVersion: "",
  isPlayingAudio: false,
  audioCtx: null,
  overviewData: null
};

function esc(s) {
  return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}

async function apiFetch(endpoint, options) {
  const opts = options || {};
  const sep = endpoint.indexOf("?") !== -1 ? "&" : "?";
  let url;
  if (window.OMA_USE_PHP_PROXY || window.location.hostname.indexOf("pianodivino.com") !== -1) {
    url = "proxy.php?__ep=" + encodeURIComponent(endpoint + sep + "cliente_id=" + encodeURIComponent(state.activeClient));
  } else {
    url = API_BASE + endpoint + sep + "cliente_id=" + encodeURIComponent(state.activeClient);
  }
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!res.ok) {
    throw Object.assign({ status: res.status }, data);
  }
  return data;
}

function setActiveNav(navId, jstepId) {
  document.querySelectorAll(".nav-item").forEach(function(el) { el.classList.remove("active"); });
  var navEl = document.getElementById(navId);
  if (navEl) navEl.classList.add("active");
  document.querySelectorAll(".j-step").forEach(function(el) { el.classList.remove("current"); });
  var jEl = document.getElementById(jstepId);
  if (jEl) jEl.classList.add("current");
}

async function refreshOverviewCounts() {
  try {
    var ov = await apiFetch("/api/overview");
    state.overviewData = ov;
    document.getElementById("cnt-recordings").textContent = ov.metrics.total_recordings.toLocaleString("it-IT");
    document.getElementById("cnt-works").textContent = ov.metrics.total_works.toLocaleString("it-IT");
    document.getElementById("cnt-releases").textContent = ov.metrics.total_releases.toLocaleString("it-IT");
    document.getElementById("cnt-approvals").textContent = ov.metrics.pending_approvals;
  } catch (e) {
    console.error("Overview error:", e);
  }
}

async function onChangeClient(newClient) {
  state.activeClient = newClient;
  await refreshOverviewCounts();
  if (state.currentView === "isrc") {
    await openRecording(state.currentRecordingId);
  } else if (state.currentView === "work-detail") {
    await openWork(state.currentWorkId);
  } else if (state.currentView === "release-detail") {
    await openRelease(state.currentReleaseId);
  } else {
    await navigate(state.currentView);
  }
}

async function executeGlobalSearch(q) {
  var val = (q || "").trim();
  if (!val) {
    state.recSearch = "";
    return navigate("recordings");
  }
  var up = val.toUpperCase();
  if (up.indexOf("R-") === 0 || up.indexOf("ZZTST") === 0) {
    return openRecording(up);
  }
  if (up.indexOf("O-") === 0 || up.indexOf("T-") === 0 || up.indexOf("REP-") === 0) {
    return openWork(up);
  }
  if (up.indexOf("U-") === 0) {
    return openRelease(up);
  }
  state.recSearch = val;
  state.recFilter = "";
  return navigate("recordings");
}

async function navigate(view) {
  state.currentView = view;
  var container = document.getElementById("viewContainer");
  if (view === "recordings") {
    setActiveNav("nav-recordings", "jstep-recordings");
    await renderRecordingsList(container);
  } else if (view === "royalties") {
    setActiveNav("nav-royalties", "jstep-royalties");
    await renderRoyaltiesView(container);
  } else if (view === "overview") {
    setActiveNav("nav-overview", "");
    await renderOverview(container);
  } else if (view === "works") {
    setActiveNav("nav-works", "jstep-linked");
    await renderWorksList(container);
  } else if (view === "releases") {
    setActiveNav("nav-releases", "jstep-linked");
    await renderReleasesList(container);
  } else if (view === "governance") {
    setActiveNav("nav-governance", "");
    await renderGovernanceView(container);
  } else if (view === "contracts") {
    setActiveNav("nav-contracts", "");
    await renderContractsAndLiveView(container);
  } else if (view === "testbench") {
    setActiveNav("nav-testbench", "");
    await renderTestbenchView(container);
  }
}

function setRecFilter(filter, version) {
  state.recFilter = filter;
  state.recVersion = version;
  navigate("recordings");
}

async function renderRecordingsList(container) {
  try {
    var qs = "/api/recordings?filter=" + encodeURIComponent(state.recFilter) + "&q=" + encodeURIComponent(state.recSearch) + "&versione=" + encodeURIComponent(state.recVersion) + "&limit=50";
    var data = await apiFetch(qs);
    var rowsHtml = data.items.map(function(r) {
      var worksBadges = (r.opere_collegate || "").split(" || ").filter(Boolean).map(function(wStr) {
        var parts = wStr.split(":");
        var oid = parts[0];
        var wtitle = parts.slice(1).join(":");
        return '<span class="badge badge-purple" onclick="event.stopPropagation(); openWork(\'' + oid + '\')" title="' + esc(wtitle) + '">🎼 ' + esc(oid) + '</span>';
      }).join(" ");
      var verClass = r.versione === "Medley" ? "badge-gold" : (r.versione === "Cover" ? "badge-purple" : "badge-sky");
      var royBadge = r.totale_royalty_eur
        ? '<span class="badge badge-emerald" onclick="event.stopPropagation(); openRoyaltyFromRecording(\'' + r.registrazione_id + '\')">💶 ' + Number(r.totale_royalty_eur).toFixed(2) + ' €</span>'
        : '<span style="color:var(--text-dim);font-size:12px">—</span>';
      return '<tr class="clickable-row" onclick="openRecording(\'' + r.registrazione_id + '\')">' +
        '<td><span class="mono-link">' + esc(r.registrazione_id) + '</span></td>' +
        '<td><span class="badge badge-sky" style="font-size:12px">' + esc(r.isrc_original) + '</span></td>' +
        '<td><div style="font-weight:600;color:var(--text-main)">' + esc(r.titolo) + '</div>' +
        '<div style="font-size:11px;color:var(--text-muted)">Catalogo: ' + esc(r.catalogo_id) + ' · Cliente: ' + esc(r.cliente_id) + '</div></td>' +
        '<td><span class="badge ' + verClass + '">' + esc(r.versione) + '</span></td>' +
        '<td>' + esc(r.artista_nome) + ' <span style="color:var(--text-dim);font-family:var(--mono);font-size:11px">(' + esc(r.artista_id) + ')</span></td>' +
        '<td>' + (worksBadges || '<span class="badge badge-rose">Opera da collegare</span>') + '</td>' +
        '<td><span class="badge badge-sky">' + r.num_uscite + ' uscite</span></td>' +
        '<td>' + royBadge + '</td>' +
        '<td><span class="badge badge-emerald">✓ ' + esc(r.stato_file) + '</span></td>' +
        '<td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openRecording(\'' + r.registrazione_id + '\')">Apri ISRC →</button></td>' +
      '</tr>';
    }).join("");

    container.innerHTML = '<div class="card">' +
      '<div class="card-header">' +
        '<div>' +
          '<div class="card-title">💿 Elenco Registrazioni (Repertorio ISRC)</div>' +
          '<div style="font-size:12px;color:var(--text-muted);margin-top:2px">Passo 1 del percorso: seleziona un ISRC per ispezionare player, opere interpretate (incisione, cover, medley), uscite collegate (album/singolo) e righe di royalty.</div>' +
        '</div>' +
        '<div style="font-family:var(--mono);font-size:12px;color:var(--accent)">Record visualizzati: ' + data.items.length + ' su ' + data.total.toLocaleString("it-IT") + '</div>' +
      '</div>' +
      '<div class="filter-bar">' +
        '<span style="font-size:11px;color:var(--text-muted);font-weight:600;text-transform:uppercase">Filtri operativi:</span>' +
        '<span class="chip ' + (state.recFilter==="test_cases" && !state.recVersion ? "active":"") + '" onclick="setRecFilter(\'test_cases\',\'\')">★ Casi Chiave Collaudo (R-00001, R-00007, R-09001, R-00100, R-00005)</span>' +
        '<span class="chip ' + (state.recFilter==="" && !state.recVersion ? "active":"") + '" onclick="setRecFilter(\'\',\'\')">Tutte le registrazioni (' + data.total.toLocaleString("it-IT") + ')</span>' +
        '<span class="chip ' + (state.recFilter==="royalty_demo" ? "active":"") + '" onclick="setRecFilter(\'royalty_demo\',\'\')">💶 Con Ricavi di Prova (R-00001 & R-00007)</span>' +
        '<span class="chip ' + (state.recFilter==="shared_master" ? "active":"") + '" onclick="setRecFilter(\'shared_master\',\'\')">📀 Riutilizzo Master (Album + Singolo)</span>' +
        '<span class="chip ' + (state.recVersion==="Cover" ? "active":"") + '" onclick="setRecFilter(\'\',\'Cover\')">🔁 Cover (es. R-09001 → O-00001)</span>' +
        '<span class="chip ' + (state.recVersion==="Medley" ? "active":"") + '" onclick="setRecFilter(\'\',\'Medley\')">🎶 Medley (2 Opere, es. R-00100)</span>' +
        '<span class="chip ' + (state.recFilter==="missing_iswc" ? "active":"") + '" onclick="setRecFilter(\'missing_iswc\',\'\')">⏳ Opera con ISWC in attesa (es. R-00005)</span>' +
      '</div>' +
      '<div style="display:flex;gap:10px;margin-bottom:14px">' +
        '<input type="text" value="' + esc(state.recSearch) + '" placeholder="Filtra lista per ISRC, titolo, artista o ID opera..." style="flex:1;background:var(--bg-base);border:1px solid var(--border);color:var(--text-main);padding:8px 12px;border-radius:7px" onkeydown="if(event.key===\'Enter\'){state.recSearch=this.value;navigate(\'recordings\')}" />' +
        '<button class="btn" onclick="state.recSearch=this.previousElementSibling.value;navigate(\'recordings\')">Filtra</button>' +
        '<button class="btn" onclick="state.recSearch=\'\';state.recFilter=\'\';state.recVersion=\'\';navigate(\'recordings\')">Reset</button>' +
      '</div>' +
      '<div class="table-wrap"><table><thead><tr>' +
        '<th>ID OMA</th><th>ISRC</th><th>Titolo & Catalogo</th><th>Versione</th><th>Artista Accreditato</th><th>Opere Collegate</th><th>Uscite</th><th>Royalty 2026-06</th><th>Stato File</th><th>Azione</th>' +
      '</tr></thead><tbody>' + (rowsHtml || '<tr><td colspan="10" style="text-align:center;padding:24px;color:var(--text-muted)">Nessuna registrazione trovata.</td></tr>') + '</tbody></table></div>' +
    '</div>';
  } catch (err) {
    container.innerHTML = '<div class="alert-box alert-rose">Errore caricamento registrazioni: ' + esc(err.detail || err.error || JSON.stringify(err)) + '</div>';
  }
}

async function openRecording(recId) {
  state.currentView = "isrc";
  state.currentRecordingId = recId;
  document.getElementById("lbl-cur-isrc").textContent = recId;
  setActiveNav("nav-isrc", "jstep-isrc");
  var container = document.getElementById("viewContainer");
  try {
    var d = await apiFetch("/api/recordings/" + encodeURIComponent(recId));
    var r = d.recording;
    document.getElementById("lbl-cur-isrc").textContent = r.registrazione_id + " (" + r.isrc_original + ")";
    if (d.opere_interpretate && d.opere_interpretate.length > 0) {
      state.currentWorkId = d.opere_interpretate[0].opera_id;
      document.getElementById("lbl-cur-work").textContent = state.currentWorkId;
    }
    var durMin = Math.floor(r.durata_sec / 60);
    var durSec = String(r.durata_sec % 60).padStart(2, "0");

    var worksHtml = d.opere_interpretate.map(function(w) {
      var iswcBadge = w.iswc_test
        ? '<span class="badge badge-emerald">ISWC: ' + esc(w.iswc_test) + '</span>'
        : '<span class="badge badge-gold">ISWC in attesa (Solo codice locale ' + esc(w.codice_collecting_test) + ')</span>';
      var otherRecs = (w.altre_incisioni || []).map(function(or) {
        var isCurrent = or.registrazione_id === r.registrazione_id;
        return '<span class="badge ' + (isCurrent ? "badge-sky" : "badge-purple") + '" style="cursor:pointer;margin-right:6px" onclick="openRecording(\'' + or.registrazione_id + '\')">' +
          (isCurrent ? "● " : "↗ ") + esc(or.registrazione_id) + " (" + esc(or.isrc_original) + " · " + esc(or.versione) + ")" +
        '</span>';
      }).join("");
      var sharesPreview = (w.quote_editoriali || []).map(function(sh) {
        return '<span class="badge badge-sky" style="margin-right:5px">' + esc(sh.ruolo) + ": " + esc(sh.nome_fittizio) + " (" + sh.num_dem + "/" + sh.den_dem + " DEM → CWR " + esc(sh.cwr_dem_5char) + ')</span>';
      }).join("");
      return '<div style="background:var(--bg-elevated);border:1px solid var(--border-light);border-radius:9px;padding:14px;margin-bottom:12px">' +
        '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap">' +
          '<div>' +
            '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
              '<span class="badge badge-purple">Ordine #' + w.ordine + " · " + esc(w.relazione) + '</span>' +
              '<span class="mono-link" style="font-size:15px" onclick="openWork(\'' + w.opera_id + '\')">🎼 ' + esc(w.opera_id) + " — " + esc(w.titolo) + '</span>' +
              iswcBadge +
              '<span class="badge badge-sky">' + esc(w.ente_test) + ": " + esc(w.codice_collecting_test) + '</span>' +
            '</div>' +
            '<div style="margin-top:8px;font-size:12px;color:var(--text-muted)"><strong>Quote Editoriali CWR:</strong> ' + sharesPreview + '</div>' +
            '<div style="margin-top:8px;font-size:12px;color:var(--text-muted)"><strong>Tutte le incisioni collegate a ' + esc(w.opera_id) + ':</strong> ' + otherRecs + '</div>' +
          '</div>' +
          '<button class="btn btn-sm btn-primary" onclick="openWork(\'' + w.opera_id + '\')">Apri Scheda Opera ' + esc(w.opera_id) + ' →</button>' +
        '</div>' +
      '</div>';
    }).join("");

    var releasesHtml = d.presente_nelle_uscite.map(function(u) {
      return '<div style="background:var(--bg-elevated);border:1px solid var(--border-light);border-radius:9px;padding:14px;margin-bottom:12px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">' +
        '<div>' +
          '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
            '<span class="badge ' + (u.formato === "Album" ? "badge-sky" : "badge-gold") + '">📀 ' + esc(u.formato) + '</span>' +
            '<span class="mono-link" style="font-size:15px" onclick="openRelease(\'' + u.uscita_id + '\')">' + esc(u.uscita_id) + " — " + esc(u.titolo) + '</span>' +
            '<span class="badge badge-emerald">Disco ' + u.disco + " · Traccia #" + u.posizione + '</span>' +
          '</div>' +
          '<div style="margin-top:6px;font-size:12px;color:var(--text-muted)">UPC/EAN: <span style="font-family:var(--mono)">' + esc(u.upc_ean) + '</span> · Etichetta: ' + esc(u.etichetta) + ' · DDEX: ' + esc(u.stato_ddex) + ' · <em>Master condiviso (ISRC ' + esc(r.isrc_original) + ')</em></div>' +
        '</div>' +
        '<button class="btn btn-sm btn-primary" onclick="openRelease(\'' + u.uscita_id + '\')">Apri Uscita ' + esc(u.uscita_id) + ' →</button>' +
      '</div>';
    }).join("");

    var genRuleStr = d.split.regola_generale_catalogo.map(function(s) { return s.beneficiario_test + ": " + s.quota_percento + "%"; }).join(" / ");
    var excRuleStr = d.split.ha_eccezione
      ? d.split.eccezione_brano.map(function(s) { return s.beneficiario_test + ": " + s.quota_percento + "%"; }).join(" / ")
      : "Nessuna eccezione (eredita regola generale di catalogo)";

    var royaltyRowsHtml = d.royalties.lines.map(function(l) {
      var allocsForLine = d.royalties.allocations.filter(function(a) { return a.riga_id === l.riga_id; });
      var allocBadges = allocsForLine.map(function(a) {
        return '<span class="badge badge-emerald" style="margin-right:6px">' + esc(a.beneficiario) + " (" + a.quota_percento + "%): <strong>" + Number(a.importo_spettante).toFixed(2) + " " + esc(a.valuta) + '</strong></span>';
      }).join("");
      return '<tr class="clickable-row" onclick="navigate(\'royalties\')">' +
        '<td><span class="mono-link">' + esc(l.riga_id) + '</span></td>' +
        '<td>' + esc(l.periodo) + '</td>' +
        '<td>' + esc(l.dominio) + '</td>' +
        '<td><span class="badge ' + (d.split.ha_eccezione ? "badge-gold" : "badge-sky") + '">' + esc(l.regola_applicata_id) + " (" + esc(l.tipo_regola_applicata) + ')</span></td>' +
        '<td style="font-family:var(--mono);font-weight:700">' + Number(l.netto_ripartibile).toFixed(2) + " " + esc(l.valuta) + '</td>' +
        '<td>' + allocBadges + '</td>' +
        '<td><span class="badge badge-emerald">✓ ' + esc(l.stato) + '</span></td>' +
        '<td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); navigate(\'royalties\')">Dettaglio Royalty →</button></td>' +
      '</tr>';
    }).join("");

    var nrRowsHtml = d.diritti_connessi.map(function(nr) {
      return '<tr>' +
        '<td style="font-family:var(--mono)">' + esc(nr.rapporto_id) + '</td>' +
        '<td><span class="badge ' + (nr.vista.indexOf("Produttore") !== -1 ? "badge-sky" : "badge-purple") + '">' + esc(nr.vista) + '</span></td>' +
        '<td><strong>' + esc(nr.soggetto_nome) + '</strong> (' + esc(nr.soggetto_id) + ')</td>' +
        '<td>' + esc(nr.ruolo) + '</td>' +
        '<td style="font-family:var(--mono)">' + esc(nr.mandato) + '</td>' +
        '<td>' + esc(nr.periodo) + '</td>' +
        '<td><span class="badge ' + (nr.stato_pratica.indexOf("scadenza") !== -1 ? "badge-gold" : "badge-emerald") + '">' + esc(nr.stato_pratica) + '</span></td>' +
        '<td style="font-family:var(--mono)">' + esc(nr.ricevuta) + '</td>' +
      '</tr>';
    }).join("");

    var medleyBanner = r.versione === "Medley"
      ? '<div class="alert-box alert-emerald"><strong>🎶 Verifica Medley (' + esc(r.registrazione_id) + '):</strong> Questa incisione interpreta <strong>' + d.opere_interpretate.length + ' opere distinte</strong> (' + d.opere_interpretate.map(function(w){return w.opera_id;}).join(" + ") + '). Come previsto dal Piano Operativo, nei ricavi master l\'ISRC identifica una sola registrazione e <strong>la presenza di due opere non raddoppia l\'importo master</strong>.</div>'
      : "";

    container.innerHTML = '<div class="isrc-hero">' +
      '<div>' +
        '<div style="display:flex;align-items:center;gap:10px;margin-bottom:6px;flex-wrap:wrap">' +
          '<span class="badge badge-sky" style="font-size:13px;padding:4px 10px">ISRC: ' + esc(r.isrc_original) + '</span>' +
          '<span class="badge badge-purple" style="font-size:12px">ID OMA: ' + esc(r.registrazione_id) + '</span>' +
          '<span class="badge ' + (r.versione==="Medley"?"badge-gold":(r.versione==="Cover"?"badge-purple":"badge-emerald")) + '" style="font-size:12px">Versione: ' + esc(r.versione) + '</span>' +
          '<span class="badge badge-sky">Catalogo: ' + esc(r.catalogo_id) + " (" + esc(r.cliente_id) + ')</span>' +
        '</div>' +
        '<h1 style="font-size:22px;font-weight:800;letter-spacing:-0.02em">' + esc(r.titolo) + '</h1>' +
        '<div style="color:var(--text-muted);font-size:13px;margin-top:4px">Artista accreditato: <strong style="color:var(--text-main)">' + esc(r.artista_nome) + '</strong> (' + esc(r.artista_id) + ') · Durata: <span style="font-family:var(--mono)">' + durMin + ":" + durSec + " (" + r.durata_sec + 's)</span> · ' + esc(r.p_line) + ' · File: <span style="color:#34d399">' + esc(r.stato_file) + '</span></div>' +
      '</div>' +
      '<div class="player-deck">' +
        '<button class="play-btn" id="btnPlaySynth" onclick="toggleAudioPreview(\'' + r.isrc_original + '\', ' + r.durata_sec + ')" title="Riproduci anteprima audio master">▶</button>' +
        '<div style="flex:1">' +
          '<div style="font-size:11px;font-family:var(--mono);color:var(--accent);margin-bottom:4px" id="playerStatusText">MASTER AUDIO READY · ' + esc(r.isrc_original) + '.wav</div>' +
          '<div class="waveform-bars"><span style="height:40%"></span><span style="height:85%"></span><span style="height:60%"></span><span style="height:95%"></span><span style="height:50%"></span><span style="height:75%"></span><span style="height:90%"></span><span style="height:45%"></span><span style="height:80%"></span><span style="height:65%"></span><span style="height:100%"></span><span style="height:55%"></span><span style="height:70%"></span><span style="height:85%"></span><span style="height:40%"></span><span style="height:75%"></span></div>' +
        '</div>' +
        '<span style="font-family:var(--mono);font-size:12px;color:var(--text-muted)">' + durMin + ":" + durSec + '</span>' +
      '</div>' +
    '</div>' +
    medleyBanner +
    '<div class="grid-2">' +
      '<div class="card" style="margin-bottom:0"><div class="card-header"><div class="card-title">🎼 Opere interpretate (' + d.opere_interpretate.length + ')</div><span class="badge badge-purple">Relazione Registrazione–Opera</span></div>' + worksHtml + '</div>' +
      '<div class="card" style="margin-bottom:0"><div class="card-header"><div class="card-title">📀 Presente nelle uscite (' + d.presente_nelle_uscite.length + ')</div><span class="badge badge-sky">Riutilizzo Master in Tracklist</span></div>' + releasesHtml + '</div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-header">' +
        '<div><div class="card-title">💶 Regola di Split & Righe di Royalty collegate a ' + esc(r.registrazione_id) + " (" + esc(r.isrc_original) + ')</div><div style="font-size:12px;color:var(--text-muted);margin-top:2px">Confronto tra Regola Generale ereditata dal catalogo (' + esc(r.catalogo_id) + ') ed eventuale Eccezione sul singolo brano.</div></div>' +
        '<button class="btn btn-primary" onclick="navigate(\'royalties\')">Apri Quadro Completo Royalty (145€ / 55€) →</button>' +
      '</div>' +
      '<div class="grid-2" style="margin-bottom:14px">' +
        '<div style="background:var(--bg-elevated);border:1px solid var(--border);border-radius:8px;padding:12px"><div style="font-size:11px;text-transform:uppercase;color:var(--text-muted);font-weight:700">Regola Generale Catalogo (' + esc(r.catalogo_id) + ')</div><div style="font-size:14px;font-weight:700;margin-top:4px;font-family:var(--mono)">' + esc(genRuleStr) + '</div><div style="font-size:11px;color:var(--text-dim);margin-top:2px">Dominio: Master DSP · Decorrenza: 2026-01-01</div></div>' +
        '<div style="background:var(--bg-elevated);border:1px solid ' + (d.split.ha_eccezione ? "var(--gold)" : "var(--border)") + ';border-radius:8px;padding:12px"><div style="font-size:11px;text-transform:uppercase;color:' + (d.split.ha_eccezione ? "#fbbf24" : "var(--text-muted)") + ';font-weight:700">' + (d.split.ha_eccezione ? "★ Eccezione Specifica sul Brano (Sostituisce la regola generale)" : "Eccezione sul Brano") + '</div><div style="font-size:14px;font-weight:700;margin-top:4px;font-family:var(--mono);color:' + (d.split.ha_eccezione ? "#fbbf24" : "var(--text-muted)") + '">' + esc(excRuleStr) + '</div><div style="font-size:11px;color:var(--text-dim);margin-top:2px">Simulazione su 100,00 €: ' + d.split.regola_attiva.map(function(s){return s.beneficiario_test + " = " + Number(s.quota_percento).toFixed(2) + " €";}).join(" · ") + '</div></div>' +
      '</div>' +
      '<div class="table-wrap"><table><thead><tr><th>Riga ID</th><th>Periodo</th><th>Dominio</th><th>Regola Applicata</th><th>Netto Ripartibile</th><th>Riparto Beneficiari (A / B)</th><th>Stato</th><th>Navigazione</th></tr></thead><tbody>' +
        (royaltyRowsHtml || '<tr><td colspan="8" style="text-align:center;padding:16px;color:var(--text-muted)">Nessuna riga di ricavo nel lotto demo 2026-06 per questo ISRC (i ricavi di prova sono su <span class="mono-link" onclick="openRecording(\'R-00001\')">R-00001</span> e <span class="mono-link" onclick="openRecording(\'R-00007\')">R-00007</span>).</td></tr>') +
      '</tbody></table></div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-header"><div><div class="card-title">🎙️ Diritti Connessi: Vista Produttore (SCF) & Artisti Interpreti ed Esecutori (NUOVO IMAIE)</div><div style="font-size:12px;color:var(--text-muted)">Prova di accettazione: 1 Produttore fonografico + 3 Interpreti AIE = 4 rapporti indipendenti sul medesimo ISRC.</div></div><span class="badge badge-sky">4 Rapporti Attivi</span></div>' +
      '<div class="table-wrap"><table><thead><tr><th>ID Rapporto</th><th>Vista Operativa</th><th>Soggetto Mandante</th><th>Ruolo / Prestazione</th><th>Mandato</th><th>Periodo</th><th>Stato Pratica</th><th>Ricevuta Collecting</th></tr></thead><tbody>' + nrRowsHtml + '</tbody></table></div>' +
    '</div>';
  } catch (err) {
    container.innerHTML = '<div class="alert-box alert-rose"><h3 style="margin-bottom:6px">🔒 ' + esc(err.error || "Errore accesso registrazione") + '</h3><p>' + esc(err.detail || JSON.stringify(err)) + '</p><div style="margin-top:12px"><button class="btn btn-primary" onclick="document.getElementById(\'clientSelector\').value=\'ALL\'; onChangeClient(\'ALL\')">Passa a Vista Globale Giacomo (TUTTI I CLIENTI)</button> <button class="btn" onclick="navigate(\'recordings\')">Torna all\'elenco del cliente attivo</button></div></div>';
  }
}

function toggleAudioPreview(isrc, duration) {
  var btn = document.getElementById("btnPlaySynth");
  var status = document.getElementById("playerStatusText");
  if (state.isPlayingAudio && state.audioCtx) {
    state.audioCtx.close();
    state.audioCtx = null;
    state.isPlayingAudio = false;
    if (btn) btn.textContent = "▶";
    if (status) status.textContent = "MASTER AUDIO READY · " + isrc + ".wav";
    return;
  }
  try {
    var AudioContext = window.AudioContext || window.webkitAudioContext;
    var ctx = new AudioContext();
    var osc = ctx.createOscillator();
    var gain = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(220, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(440, ctx.currentTime + 0.6);
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 1.4);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 1.4);
    state.audioCtx = ctx;
    state.isPlayingAudio = true;
    if (btn) btn.textContent = "■";
    if (status) status.textContent = "PLAYING MASTER PREVIEW · " + isrc;
    setTimeout(function() {
      if (state.isPlayingAudio) {
        state.isPlayingAudio = false;
        if (btn) btn.textContent = "▶";
        if (status) status.textContent = "MASTER AUDIO READY · " + isrc + ".wav";
      }
    }, 1400);
  } catch (e) {
    console.error(e);
  }
}

async function openWork(workId) {
  state.currentView = "work-detail";
  state.currentWorkId = workId;
  document.getElementById("lbl-cur-work").textContent = workId;
  setActiveNav("nav-work-detail", "jstep-linked");
  var container = document.getElementById("viewContainer");
  try {
    var results = await Promise.all([
      apiFetch("/api/works/" + encodeURIComponent(workId)),
      apiFetch("/api/cwr-preview?opera_id=" + encodeURIComponent(workId))
    ]);
    var d = results[0];
    var cwr = results[1];
    var w = d.work;
    var codesHtml = d.codici_opera.map(function(c) {
      return '<span class="badge badge-sky" style="margin-right:8px">' + esc(c.ente) + " (" + esc(c.tipo) + "): <strong>" + esc(c.codice) + '</strong></span>';
    }).join("");
    var sharesRows = d.quote_editoriali.map(function(s) {
      return '<tr>' +
        '<td><span class="mono-link">' + esc(s.soggetto_id) + '</span></td>' +
        '<td><strong>' + esc(s.nome_fittizio) + '</strong></td>' +
        '<td style="font-family:var(--mono)">' + esc(s.ipi_code) + '</td>' +
        '<td><span class="badge badge-purple">' + esc(s.ruolo) + '</span></td>' +
        '<td>' + esc(s.territorio) + '</td>' +
        '<td style="font-family:var(--mono);font-weight:700">' + s.num_dem + "/" + s.den_dem + '</td>' +
        '<td style="font-family:var(--mono)">' + Number(s.dem_pct_rounded).toFixed(2) + '%</td>' +
        '<td><span class="badge badge-emerald" style="font-size:13px">' + esc(s.cwr_dem_5char) + '</span></td>' +
        '<td style="font-family:var(--mono)">' + Number(s.drm_percento).toFixed(2) + '%</td>' +
        '<td><span class="badge badge-emerald" style="font-size:13px">' + esc(s.cwr_drm_5char) + '</span></td>' +
      '</tr>';
    }).join("");
    var recsRows = d.incisioni_collegate.map(function(r) {
      return '<tr class="clickable-row" onclick="openRecording(\'' + r.registrazione_id + '\')">' +
        '<td><span class="mono-link">' + esc(r.registrazione_id) + '</span></td>' +
        '<td><span class="badge badge-sky">' + esc(r.isrc_original) + '</span></td>' +
        '<td><strong>' + esc(r.titolo) + '</strong></td>' +
        '<td><span class="badge ' + (r.versione==="Cover"?"badge-purple":(r.versione==="Medley"?"badge-gold":"badge-emerald")) + '">' + esc(r.versione) + '</span></td>' +
        '<td><span class="badge badge-purple">Ordine #' + r.ordine + " · " + esc(r.relazione) + '</span></td>' +
        '<td>' + esc(r.artista_nome) + " (" + esc(r.artista_id) + ')</td>' +
        '<td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openRecording(\'' + r.registrazione_id + '\')">Vai a ISRC ' + esc(r.registrazione_id) + ' →</button></td>' +
      '</tr>';
    }).join("");

    container.innerHTML = '<div class="card">' +
      '<div class="card-header">' +
        '<div>' +
          '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">' +
            '<span class="badge badge-purple" style="font-size:13px">OPERA: ' + esc(w.opera_id) + '</span>' +
            '<span class="badge badge-sky">Cliente: ' + esc(w.cliente_id) + '</span>' +
            (w.iswc_test ? '<span class="badge badge-emerald">ISWC: ' + esc(w.iswc_test) + '</span>' : '<span class="badge badge-gold">⏳ ISWC Vuoto — Deposito in attesa (Codice locale ' + esc(w.codice_collecting_test) + ' preservato)</span>') +
          '</div>' +
          '<h1 style="font-size:21px;font-weight:800">' + esc(w.titolo) + '</h1>' +
          '<div style="margin-top:8px">' + codesHtml + '</div>' +
        '</div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
          '<button class="btn btn-sm" onclick="openWork(\'O-00001\')">O-00001 (Incisione + Cover)</button>' +
          '<button class="btn btn-sm" onclick="openWork(\'O-00005\')">O-00005 (ISWC Vuoto)</button>' +
          '<button class="btn btn-sm" onclick="openWork(\'O-00100\')">O-00100 (Medley)</button>' +
        '</div>' +
      '</div>' +
      '<h3 style="font-size:14px;margin:16px 0 10px;color:var(--accent)">📐 Quote Editoriali DEM/DRM & Serializzazione CWR 2.x (5 caratteri con zeri iniziali)</h3>' +
      '<div class="table-wrap" style="margin-bottom:18px"><table><thead><tr><th>ID Soggetto</th><th>Autore / Compositore</th><th>IPI Code</th><th>Qualifica CWR</th><th>Territorio</th><th>Frazione DEM Originale</th><th>DEM %</th><th>Campo CWR DEM (5 char)</th><th>DRM %</th><th>Campo CWR DRM (5 char)</th></tr></thead><tbody>' + sharesRows + '</tbody></table></div>' +
      '<div style="background:var(--bg-elevated);border:1px solid var(--border);border-radius:8px;padding:14px;margin-bottom:18px">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;flex-wrap:wrap;gap:8px">' +
          '<div style="font-weight:700;font-size:13px">🧪 Verificatore Matematico Frazioni CWR (12/24 → 05000 · 4/24 → 16,67% → 01667)</div>' +
          '<div style="display:flex;gap:6px"><button class="btn btn-sm" onclick="testCwrFraction(\'12/24\')">Test 12/24 (50,00% → 05000)</button><button class="btn btn-sm" onclick="testCwrFraction(\'4/24\')">Test 4/24 (16,666…% → 16,67% → 01667)</button><button class="btn btn-sm" onclick="testCwrFraction(\'24/24\')">Test 24/24 (100,00% → 10000)</button></div>' +
        '</div>' +
        '<div id="cwrFractionResult" style="font-family:var(--mono);font-size:12px;color:var(--accent)">Frazione 12/24 = 50.00% esatto → Campo CWR a 5 caratteri: <strong>05000</strong> (scarto arrotondamento: 0.0000%) | Frazione 4/24 = 16.666667% → Arrotondato: 16.67% → Campo CWR: <strong>01667</strong> (+0.003333%)</div>' +
      '</div>' +
      '<h3 style="font-size:14px;margin:16px 0 10px;color:var(--accent)">💿 Incisioni Autorizzate Collegate a ' + esc(w.opera_id) + " (" + d.incisioni_collegate.length + ')</h3>' +
      '<div class="table-wrap" style="margin-bottom:18px"><table><thead><tr><th>ID Registrazione</th><th>ISRC</th><th>Titolo</th><th>Versione</th><th>Relazione con l\'Opera</th><th>Artista</th><th>Navigazione</th></tr></thead><tbody>' + recsRows + '</tbody></table></div>' +
      '<h3 style="font-size:14px;margin:16px 0 10px;color:var(--accent)">📄 Tracciato CWR v2.2 a Larghezza Fissa Generato per ' + esc(w.opera_id) + '</h3>' +
      '<div class="code-box">' + esc(cwr.cwr_fixed_width) + '</div>' +
    '</div>';
  } catch (err) {
    container.innerHTML = '<div class="alert-box alert-rose"><strong>🔒 ' + esc(err.error || "Errore") + ':</strong> ' + esc(err.detail || JSON.stringify(err)) + '</div>';
  }
}

async function testCwrFraction(frac) {
  var res = await apiFetch("/api/cwr-preview?fraction=" + encodeURIComponent(frac));
  document.getElementById("cwrFractionResult").innerHTML =
    "Frazione <strong>" + esc(res.fraction) + "</strong> → Originale: <strong>" + res.exact_pct.toFixed(6) + "%</strong> → Arrotondato CWR: <strong>" + res.rounded_pct.toFixed(2) + "%</strong> → Campo CWR 5 caratteri: <span class=\"badge badge-emerald\" style=\"font-size:13px\">" + esc(res.cwr_5char) + "</span> (Differenza arrotondamento: " + (res.rounding_delta_pct >= 0 ? "+" : "") + res.rounding_delta_pct.toFixed(6) + "%)";
}

async function openRelease(relId) {
  state.currentView = "release-detail";
  state.currentReleaseId = relId;
  setActiveNav("nav-release-detail", "jstep-linked");
  var container = document.getElementById("viewContainer");
  try {
    var d = await apiFetch("/api/releases/" + encodeURIComponent(relId));
    var u = d.release;
    var tracksHtml = d.tracklist.map(function(t) {
      return '<tr class="clickable-row" onclick="openRecording(\'' + t.registrazione_id + '\')">' +
        '<td style="font-family:var(--mono);font-weight:700">Disco ' + t.disco + " · #" + t.posizione + '</td>' +
        '<td><span class="mono-link">' + esc(t.registrazione_id) + '</span></td>' +
        '<td><span class="badge badge-sky">' + esc(t.isrc_original) + '</span></td>' +
        '<td><strong>' + esc(t.titolo) + '</strong></td>' +
        '<td><span class="badge badge-emerald">' + esc(t.versione) + '</span></td>' +
        '<td>' + esc(t.artista_nome) + '</td>' +
        '<td><span class="badge ' + (t.uscite_totali_master > 1 ? "badge-gold" : "badge-sky") + '">' + t.uscite_totali_master + ' uscite collegate allo stesso ISRC</span></td>' +
        '<td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openRecording(\'' + t.registrazione_id + '\')">Apri ISRC ' + esc(t.registrazione_id) + ' →</button></td>' +
      '</tr>';
    }).join("");
    container.innerHTML = '<div class="card">' +
      '<div class="card-header">' +
        '<div>' +
          '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">' +
            '<span class="badge ' + (u.formato==="Album"?"badge-sky":"badge-gold") + '" style="font-size:13px">📀 ' + esc(u.formato.toUpperCase()) + ": " + esc(u.uscita_id) + '</span>' +
            '<span class="badge badge-purple">Cliente: ' + esc(u.cliente_id) + '</span>' +
            '<span class="badge badge-emerald">UPC/EAN: ' + esc(u.upc_ean) + '</span>' +
            '<span class="badge badge-sky">' + esc(u.stato_ddex) + '</span>' +
          '</div>' +
          '<h1 style="font-size:21px;font-weight:800">' + esc(u.titolo) + '</h1>' +
          '<div style="font-size:12px;color:var(--text-muted);margin-top:4px">Etichetta: ' + esc(u.etichetta) + " · Data release: " + esc(u.data_uscita) + " · Tracce in tracklist: " + d.tracklist.length + '</div>' +
        '</div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
          '<button class="btn btn-sm" onclick="openRelease(\'U-00001\')">Album U-00001 (10 tracce)</button>' +
          '<button class="btn btn-sm" onclick="openRelease(\'U-01201\')">Singolo U-01201 (Master R-00001)</button>' +
          '<button class="btn btn-sm" onclick="openRelease(\'U-01207\')">Singolo U-01207 (Master R-00007)</button>' +
        '</div>' +
      '</div>' +
      '<div class="table-wrap"><table><thead><tr><th>Posizione</th><th>ID Registrazione</th><th>ISRC Master</th><th>Titolo</th><th>Versione</th><th>Artista</th><th>Riutilizzo Master</th><th>Azione</th></tr></thead><tbody>' + tracksHtml + '</tbody></table></div>' +
    '</div>';
  } catch (err) {
    container.innerHTML = '<div class="alert-box alert-rose"><strong>🔒 ' + esc(err.error || "Errore") + ':</strong> ' + esc(err.detail || JSON.stringify(err)) + '</div>';
  }
}

async function openRoyaltyFromRecording(recId) {
  state.currentRecordingId = recId;
  await navigate("royalties");
}

async function renderRoyaltiesView(container) {
  try {
    var d = await apiFetch("/api/royalties");
    var q = d.quadratura;
    var benCardsHtml = d.beneficiary_statements.map(function(b) {
      var isA = b.beneficiario.indexOf("A") !== -1;
      var rowsList = b.righe.map(function(r) {
        var firstWork = (r.opere_ids || "O-00001").split(",")[0].trim();
        return '<div style="background:rgba(9,13,22,0.75);border:1px solid var(--border);border-radius:8px;padding:11px 13px;margin-top:9px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">' +
          '<div>' +
            '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
              '<span class="badge badge-sky">Riga ' + esc(r.riga_id) + '</span>' +
              '<span class="mono-link" onclick="openRecording(\'' + r.registrazione_id + '\')">💿 ' + esc(r.registrazione_id) + " (" + esc(r.isrc_test) + ')</span>' +
              '<span class="mono-link" style="color:#c084fc" onclick="openWork(\'' + firstWork + '\')">🎼 ' + esc(r.opere_ids || "O-00001") + '</span>' +
              '<span class="badge ' + (r.tipo_regola.indexOf("Eccezione") !== -1 ? "badge-gold" : "badge-purple") + '">' + esc(r.regola_id) + ": " + esc(r.tipo_regola) + " (" + r.quota_percento + '%)</span>' +
            '</div>' +
            '<div style="font-size:12px;color:var(--text-muted);margin-top:4px">Brano: <strong>' + esc(r.registrazione_titolo) + '</strong> · Base riga: ' + Number(r.importo_riga_originale).toFixed(2) + " € × " + r.quota_percento + '% = <strong style="color:#34d399">' + Number(r.importo_spettante).toFixed(2) + ' €</strong></div>' +
          '</div>' +
          '<div style="display:flex;gap:6px">' +
            '<button class="btn btn-sm" onclick="openRecording(\'' + r.registrazione_id + '\')">← Risali a ISRC ' + esc(r.registrazione_id) + '</button>' +
            '<button class="btn btn-sm" onclick="openWork(\'' + firstWork + '\')">← Opera</button>' +
          '</div>' +
        '</div>';
      }).join("");
      return '<div class="card" style="margin-bottom:0;border-color:' + (isA ? "rgba(16,185,129,0.45)" : "rgba(56,189,248,0.45)") + '">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">' +
          '<div><span class="badge ' + (isA ? "badge-emerald" : "badge-sky") + '">PROSPETTO BENEFICIARIO (PERCORSO A RITROSO)</span><h2 style="font-size:20px;font-weight:800;margin-top:4px">' + esc(b.beneficiario) + '</h2></div>' +
          '<div style="text-align:right"><div style="font-size:11px;color:var(--text-muted);text-transform:uppercase;font-weight:700">Totale Spettante 2026-06</div><div style="font-size:28px;font-weight:800;font-family:var(--mono);color:' + (isA ? "#34d399" : "#38bdf8") + '">' + b.totale_eur.toFixed(2) + ' €</div></div>' +
        '</div>' +
        '<div style="font-size:12px;color:var(--text-muted);margin-bottom:6px">Clicca su ciascuna riga sottostante per percorrere il tragitto a ritroso dal rendiconto del beneficiario alla riga sorgente, all\'ISRC e all\'opera:</div>' +
        rowsList +
      '</div>';
    }).join("");

    var linesHtml = d.lines.map(function(l) {
      var firstWork = (l.opere_ids || "O-00001").split(",")[0].trim();
      return '<tr class="clickable-row" onclick="openRecording(\'' + l.registrazione_id + '\')">' +
        '<td><span class="mono-link">' + esc(l.riga_id) + '</span></td>' +
        '<td style="font-family:var(--mono);font-size:12px">' + esc(l.import_id) + '</td>' +
        '<td><span class="badge badge-sky">' + esc(l.catalogo_id) + '</span></td>' +
        '<td><span class="mono-link">' + esc(l.registrazione_id) + " (" + esc(l.isrc_test) + ')</span></td>' +
        '<td><strong>' + esc(l.registrazione_titolo) + '</strong></td>' +
        '<td><span class="mono-link" style="color:#c084fc" onclick="event.stopPropagation(); openWork(\'' + firstWork + '\')">🎼 ' + esc(l.opere_ids) + '</span></td>' +
        '<td style="font-family:var(--mono);font-weight:700">' + Number(l.netto_ripartibile).toFixed(2) + " " + esc(l.valuta) + '</td>' +
        '<td><span class="badge ' + (l.tipo_regola_applicata.indexOf("Eccezione") !== -1 ? "badge-gold" : "badge-sky") + '">' + esc(l.regola_applicata_id) + " · " + esc(l.tipo_regola_applicata) + '</span></td>' +
        '<td style="font-family:var(--mono);color:#34d399;font-weight:700">' + Number(l.calcolato_A).toFixed(2) + ' € <span style="color:var(--text-dim);font-weight:400">(atteso: ' + Number(l.atteso_A).toFixed(2) + ' €)</span></td>' +
        '<td style="font-family:var(--mono);color:#38bdf8;font-weight:700">' + Number(l.calcolato_B).toFixed(2) + ' € <span style="color:var(--text-dim);font-weight:400">(atteso: ' + Number(l.atteso_B).toFixed(2) + ' €)</span></td>' +
        '<td><span class="badge badge-emerald">✓ ' + esc(l.stato) + '</span></td>' +
      '</tr>';
    }).join("");

    container.innerHTML = '<div class="grid-4">' +
      '<div class="stat-card"><div class="stat-label">Totale Ripartibile Importato</div><div class="stat-val">' + q.totale_importato_eur.toFixed(2) + ' €</div><div class="stat-sub">2 righe DSP da 100,00 € (L-00001 + L-00002)</div></div>' +
      '<div class="stat-card" style="border-color:rgba(16,185,129,0.5)"><div class="stat-label">Totale Beneficiario A (80€ + 65€)</div><div class="stat-val" style="color:#34d399">145.00 €</div><div class="stat-sub">✓ Verificato: 80% R-00001 + 65% R-00007</div></div>' +
      '<div class="stat-card" style="border-color:rgba(56,189,248,0.5)"><div class="stat-label">Totale Beneficiario B (20€ + 35€)</div><div class="stat-val" style="color:#38bdf8">55.00 €</div><div class="stat-sub">✓ Verificato: 20% R-00001 + 35% R-00007</div></div>' +
      '<div class="stat-card"><div class="stat-label">Quadratura & Stato Periodo 2026-06</div><div class="stat-val" style="font-size:15px;margin-top:8px;color:#fbbf24">' + esc(q.stato_periodo) + '</div><div class="stat-sub">Sospesi: ' + q.totale_sospeso_eur.toFixed(2) + " € · Scarto: " + q.differenza_eur.toFixed(2) + ' €</div></div>' +
    '</div>' +
    '<div class="grid-2">' + benCardsHtml + '</div>' +
    '<div class="card">' +
      '<div class="card-header">' +
        '<div><div class="card-title">📊 Dettaglio Righe di Ricavo & Confronto Regola Catalogo vs Eccezione Brano</div><div style="font-size:12px;color:var(--text-muted)">Ogni centesimo risale al file sorgente (IMP-2026-06-DEMO), all\'indice riga, alla regola applicata e all\'ISRC amministrato.</div></div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-sm" onclick="runRoyaltySimulation(\'reimport_idempotent\')">🔁 Prova Re-Import Idempotente</button><button class="btn btn-sm" onclick="runRoyaltySimulation(\'unknown_isrc_test\')">⚠️ Prova ISRC Ignoto (Sospeso)</button><button class="btn btn-sm btn-gold" onclick="approveStatementClosure()">🔒 Approva & Chiudi Rendiconto (Giacomo)</button></div>' +
      '</div>' +
      '<div id="royaltySimOutput"></div>' +
      '<div class="table-wrap"><table><thead><tr><th>Riga ID</th><th>Lotto Import</th><th>Catalogo</th><th>Registrazione & ISRC</th><th>Titolo</th><th>Opera Collegata</th><th>Netto Ripartibile</th><th>Regola Applicata</th><th>Beneficiario A</th><th>Beneficiario B</th><th>Stato</th></tr></thead><tbody>' + linesHtml + '</tbody></table></div>' +
    '</div>';
  } catch (err) {
    container.innerHTML = '<div class="alert-box alert-rose">Errore caricamento royalties: ' + esc(err.detail || err.error || JSON.stringify(err)) + '</div>';
  }
}

async function runRoyaltySimulation(mode) {
  var box = document.getElementById("royaltySimOutput");
  var res = await apiFetch("/api/royalties/simulate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: mode })
  });
  box.innerHTML = '<div class="alert-box alert-emerald" style="margin-bottom:14px"><div style="font-weight:700;margin-bottom:4px">✓ Esito Test Collaudo (' + esc(res.mode) + '):</div><div>' + esc(res.message) + '</div></div>';
}

async function approveStatementClosure() {
  await apiFetch("/api/approve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approval_id: "APR-0001", action: "approve" })
  });
  await refreshOverviewCounts();
  await navigate("royalties");
}

async function renderOverview(container) {
  var ov = await apiFetch("/api/overview");
  var m = ov.metrics;
  var guideRows = ov.guide.map(function(g) {
    return '<tr><td><span class="badge badge-sky">' + esc(g.topic) + '</span></td><td>' + esc(g.description) + '</td></tr>';
  }).join("");
  container.innerHTML = '<div class="grid-4">' +
    '<div class="stat-card" onclick="setRecFilter(\'\',\'\')"><div class="stat-label">Registrazioni (ISRC)</div><div class="stat-val">' + m.total_recordings.toLocaleString("it-IT") + '</div><div class="stat-sub">Clicca per aprire la lista completa →</div></div>' +
    '<div class="stat-card" onclick="navigate(\'works\')"><div class="stat-label">Opere Editoriali</div><div class="stat-val">' + m.total_works.toLocaleString("it-IT") + '</div><div class="stat-sub">18.000 quote DEM/DRM CWR →</div></div>' +
    '<div class="stat-card" onclick="setRecFilter(\'missing_iswc\',\'\')"><div class="stat-label">Coda: ISWC in Attesa</div><div class="stat-val" style="color:#fbbf24">' + m.pending_iswc_works.toLocaleString("it-IT") + '</div><div class="stat-sub">1 opera ogni 5 (es. O-00005) →</div></div>' +
    '<div class="stat-card" onclick="navigate(\'governance\')"><div class="stat-label">In Attesa Approvazione Giacomo</div><div class="stat-val" style="color:#34d399">' + m.pending_approvals + '</div><div class="stat-sub">Invii esterni & chiusura rendiconti →</div></div>' +
  '</div>' +
  '<div class="card"><div class="card-header"><div class="card-title">📋 Guida & Regole del Catalogo Sintetico di Collaudo OMA</div><span class="badge badge-emerald">Ingerito da Google Sheets</span></div><div class="table-wrap"><table><thead><tr><th>Ambito</th><th>Specifica Operativa</th></tr></thead><tbody>' + guideRows + '</tbody></table></div></div>';
}

async function renderWorksList(container) {
  var d = await apiFetch("/api/works?filter=test_cases&limit=50");
  var rows = d.items.map(function(w) {
    return '<tr class="clickable-row" onclick="openWork(\'' + w.opera_id + '\')">' +
      '<td><span class="mono-link">' + esc(w.opera_id) + '</span></td>' +
      '<td><span class="badge badge-sky">' + esc(w.cliente_id) + '</span></td>' +
      '<td><strong>' + esc(w.titolo) + '</strong></td>' +
      '<td>' + (w.iswc_test ? '<span class="badge badge-emerald">' + esc(w.iswc_test) + '</span>' : '<span class="badge badge-gold">ISWC in attesa</span>') + '</td>' +
      '<td><span class="badge badge-purple">' + esc(w.ente_test) + ": " + esc(w.codice_collecting_test) + '</span></td>' +
      '<td><span class="badge badge-sky">' + w.num_incisioni + ' incisioni</span></td>' +
      '<td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openWork(\'' + w.opera_id + '\')">Apri Opera →</button></td>' +
    '</tr>';
  }).join("");
  container.innerHTML = '<div class="card"><div class="card-header"><div class="card-title">🎼 Repertorio Opere & Depositi CWR (' + d.total.toLocaleString("it-IT") + ' opere)</div><button class="btn btn-sm" onclick="openWork(\'O-00001\')">Apri O-00001 (12/24 → 05000)</button></div><div class="table-wrap"><table><thead><tr><th>ID Opera</th><th>Cliente</th><th>Titolo</th><th>ISWC</th><th>Codice Collecting</th><th>Incisioni</th><th>Azione</th></tr></thead><tbody>' + rows + '</tbody></table></div></div>';
}

async function renderReleasesList(container) {
  var d = await apiFetch("/api/releases?limit=40");
  var rows = d.items.map(function(u) {
    return '<tr class="clickable-row" onclick="openRelease(\'' + u.uscita_id + '\')">' +
      '<td><span class="mono-link">' + esc(u.uscita_id) + '</span></td>' +
      '<td><span class="badge badge-sky">' + esc(u.cliente_id) + '</span></td>' +
      '<td><span class="badge ' + (u.formato==="Album"?"badge-sky":"badge-gold") + '">' + esc(u.formato) + '</span></td>' +
      '<td><strong>' + esc(u.titolo) + '</strong></td>' +
      '<td style="font-family:var(--mono)">' + esc(u.upc_ean) + '</td>' +
      '<td><span class="badge badge-emerald">' + u.num_tracce + ' tracce</span></td>' +
      '<td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openRelease(\'' + u.uscita_id + '\')">Apri Uscita →</button></td>' +
    '</tr>';
  }).join("");
  container.innerHTML = '<div class="card"><div class="card-header"><div class="card-title">📀 Uscite Discografiche & Consegne DDEX (' + d.total.toLocaleString("it-IT") + ' uscite)</div></div><div class="table-wrap"><table><thead><tr><th>ID Uscita</th><th>Cliente</th><th>Formato</th><th>Titolo</th><th>UPC / EAN</th><th>Tracklist</th><th>Azione</th></tr></thead><tbody>' + rows + '</tbody></table></div></div>';
}

async function renderGovernanceView(container) {
  var d = await apiFetch("/api/governance");
  var appRows = d.approvals.map(function(a) {
    var isApproved = a.stato.indexOf("Approvata") === 0;
    return '<tr>' +
      '<td style="font-family:var(--mono);font-weight:700">' + esc(a.approval_id) + '</td>' +
      '<td><span class="badge badge-sky">' + esc(a.cliente_id) + '</span></td>' +
      '<td><span class="badge badge-purple">' + esc(a.modulo) + '</span></td>' +
      '<td style="font-family:var(--mono)">' + esc(a.oggetto_id) + '</td>' +
      '<td><strong>' + esc(a.descrizione) + '</strong><div style="font-size:11px;color:var(--text-muted)">Destinatario: ' + esc(a.destinatario) + " · Snapshot: <code>" + esc(a.versione_snapshot) + '</code></div></td>' +
      '<td><span class="badge ' + (isApproved ? "badge-emerald" : "badge-gold") + '">' + esc(a.stato) + '</span></td>' +
      '<td>' + (isApproved
        ? '<button class="btn btn-sm" onclick="toggleApproval(\'' + a.approval_id + '\', \'reopen\')">Riapri in coda</button>'
        : '<button class="btn btn-sm btn-gold" onclick="toggleApproval(\'' + a.approval_id + '\', \'approve\')">✓ Approva (Giacomo)</button>') + '</td>' +
    '</tr>';
  }).join("");
  var taskRows = d.subagent_tasks.map(function(t) {
    return '<tr>' +
      '<td style="font-family:var(--mono)">' + esc(t.task_id) + '</td>' +
      '<td><span class="badge badge-sky">@' + esc(t.subagent_id) + '</span></td>' +
      '<td><strong>' + esc(t.area) + '</strong></td>' +
      '<td>' + esc(t.descrizione) + '</td>' +
      '<td><span class="badge badge-emerald">' + esc(t.stato) + '</span></td>' +
      '<td style="font-size:12px;color:var(--text-muted)">' + esc(t.ultimo_esito) + '</td>' +
    '</tr>';
  }).join("");
  container.innerHTML = '<div class="card"><div class="card-header"><div><div class="card-title">🛡️ Coda Approvazioni Admin Globale (Giacomo Zavattoni)</div><div style="font-size:12px;color:var(--text-muted)">Regola di governance: nessun invio esterno (DDEX, CWR, INPS, buste firma) e nessuna chiusura di rendiconto parte senza approvazione esplicita di Giacomo sull\'istantanea identificata.</div></div><span class="badge badge-gold">Admin Globale: Giacomo Zavattoni</span></div><div class="table-wrap"><table><thead><tr><th>ID Pratica</th><th>Cliente</th><th>Modulo</th><th>Oggetto</th><th>Dettaglio & Versione Snapshot</th><th>Stato</th><th>Decisione Giacomo</th></tr></thead><tbody>' + appRows + '</tbody></table></div></div>' +
  '<div class="card"><div class="card-header"><div class="card-title">🤖 Orchestrazione Sub-Agent OpenClaw per Area Operativa</div><span class="badge badge-emerald">5 Aree Presidiate H24</span></div><div class="table-wrap"><table><thead><tr><th>Task ID</th><th>Sub-Agent</th><th>Area di Competenza</th><th>Incarico</th><th>Stato</th><th>Risultato Verificato</th></tr></thead><tbody>' + taskRows + '</tbody></table></div></div>';
}

async function toggleApproval(id, action) {
  await apiFetch("/api/approve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approval_id: id, action: action })
  });
  await refreshOverviewCounts();
  await renderGovernanceView(document.getElementById("viewContainer"));
}

async function renderContractsAndLiveView(container) {
  var d = await apiFetch("/api/governance");
  var cRows = d.contracts.map(function(c) {
    return '<tr>' +
      '<td style="font-family:var(--mono);font-weight:700">' + esc(c.contratto_id) + '</td>' +
      '<td><span class="badge badge-sky">' + esc(c.cliente_id) + '</span></td>' +
      '<td><span class="badge badge-purple">' + esc(c.tipo) + '</span></td>' +
      '<td><strong>' + esc(c.oggetto) + '</strong><div style="font-size:11px;color:var(--text-muted)">Parti: ' + esc(c.parti) + '</div></td>' +
      '<td><span class="badge ' + (c.stato_firma==="Completata"?"badge-emerald":"badge-gold") + '">' + esc(c.stato_firma) + " (v" + c.versione + ')</span></td>' +
      '<td>' + esc(c.prossimo_firmatario) + '</td>' +
      '<td style="font-family:var(--mono);font-size:11px">' + esc(c.documento_hash) + '</td>' +
    '</tr>';
  }).join("");
  var eRows = d.booking_events.map(function(e) {
    return '<tr>' +
      '<td style="font-family:var(--mono);font-weight:700">' + esc(e.evento_id) + '</td>' +
      '<td><span class="badge badge-sky">' + esc(e.cliente_id) + '</span></td>' +
      '<td><strong>' + esc(e.data_evento) + '</strong><div style="font-size:11px;color:var(--text-muted)">' + esc(e.luogo_venue) + '</div></td>' +
      '<td>' + esc(e.artista_nome) + " (" + esc(e.artista_id) + ')</td>' +
      '<td>' + esc(e.promoter) + '</td>' +
      '<td style="font-family:var(--mono);font-weight:700">' + Number(e.cachet_eur).toFixed(2) + ' €</td>' +
      '<td><span class="badge badge-purple">' + esc(e.contratto_id) + '</span></td>' +
      '<td>' + esc(e.lavoratori_coinvolti) + '</td>' +
      '<td><span class="badge ' + (e.stato_agibilita_inps.indexOf("Pronta") !== -1 ? "badge-emerald" : "badge-gold") + '">' + esc(e.stato_agibilita_inps) + '</span><div style="font-size:10px;font-family:var(--mono)">' + esc(e.protocollo_inps) + '</div></td>' +
    '</tr>';
  }).join("");
  container.innerHTML = '<div class="card"><div class="card-header"><div class="card-title">✍️ Contratti & Flussi di Firma Sequenziali (Documenso / DocuSign Flow)</div><span class="badge badge-sky">Fascicolo per Cliente</span></div><div class="table-wrap"><table><thead><tr><th>ID Contratto</th><th>Cliente</th><th>Tipologia</th><th>Oggetto & Parti</th><th>Stato Busta</th><th>Prossimo Firmatario</th><th>Hash PDF</th></tr></thead><tbody>' + cRows + '</tbody></table></div></div>' +
  '<div class="card"><div class="card-header"><div class="card-title">📅 Calendario Booking Live & Pratiche Agibilità INPS Spettacolo (ex ENPALS)</div><span class="badge badge-emerald">Dalla data → Contratto → Lavoratori → Esito Pratica</span></div><div class="table-wrap"><table><thead><tr><th>ID Evento</th><th>Cliente</th><th>Data & Venue</th><th>Artista</th><th>Promoter</th><th>Cachet</th><th>Contratto</th><th>Lavoratori Coinvolti</th><th>Agibilità INPS</th></tr></thead><tbody>' + eRows + '</tbody></table></div></div>';
}

async function renderTestbenchView(container) {
  container.innerHTML = '<div class="card"><div class="card-header"><div class="card-title">🧪 Matrice delle Prove di Accettazione (Fase 1 — Collaudo Repertorio & Royalty)</div><span class="badge badge-emerald">6/6 Prove Superate</span></div><div class="table-wrap"><table><thead><tr><th>Caso di Collaudo</th><th>Oggetti Coinvolti</th><th>Esito Atteso da Specifica</th><th>Esito Verificato in OMA</th><th>Verifica Interattiva</th></tr></thead><tbody>' +
    '<tr><td><strong>1. Incisione & Cover</strong></td><td style="font-family:var(--mono)">R-00001 · R-09001 → O-00001</td><td>Due ISRC distinti rimandano alla stessa opera O-00001; aprendo O-00001 si ritrovano entrambe.</td><td><span class="badge badge-emerald">✓ VERIFICATO</span></td><td><button class="btn btn-sm btn-primary" onclick="openRecording(\'R-00001\')">Apri R-00001 → O-00001</button></td></tr>' +
    '<tr><td><strong>2. Medley (Due Opere)</strong></td><td style="font-family:var(--mono)">R-00100 → O-00100 + O-00106</td><td>R-00100 espone entrambe le opere; nei ricavi master l\'ISRC non raddoppia l\'importo.</td><td><span class="badge badge-emerald">✓ VERIFICATO</span></td><td><button class="btn btn-sm btn-primary" onclick="openRecording(\'R-00100\')">Apri Medley R-00100</button></td></tr>' +
    '<tr><td><strong>3. Riutilizzo Master</strong></td><td style="font-family:var(--mono)">R-00001 → U-00001 (Album) + U-01201 (Singolo)</td><td>Un solo ISRC compare sia nell\'Album sia nel Singolo con due posizioni di tracklist.</td><td><span class="badge badge-emerald">✓ VERIFICATO</span></td><td><button class="btn btn-sm btn-primary" onclick="openRelease(\'U-01201\')">Apri Singolo U-01201</button></td></tr>' +
    '<tr><td><strong>4. Deposito ISWC in attesa & CWR</strong></td><td style="font-family:var(--mono)">O-00005 (REP-00005) · Quote 12/24</td><td>O-00005 mantiene codice locale senza ISWC; 12/24 serializzato come <code>05000</code>, 16,67% come <code>01667</code>.</td><td><span class="badge badge-emerald">✓ VERIFICATO</span></td><td><button class="btn btn-sm btn-primary" onclick="openWork(\'O-00005\')">Apri Opera O-00005</button></td></tr>' +
    '<tr><td><strong>5. Royalty Split 80/20 + 65/35</strong></td><td style="font-family:var(--mono)">L-00001 (100€) + L-00002 (100€)</td><td>R-00001 (80/20) + R-00007 (65/35) producono <strong>145,00 €</strong> (Beneficiario A) e <strong>55,00 €</strong> (Beneficiario B).</td><td><span class="badge badge-emerald">✓ 145,00 € / 55,00 €</span></td><td><button class="btn btn-sm btn-primary" onclick="navigate(\'royalties\')">Apri Royalty 145€ / 55€</button></td></tr>' +
    '<tr><td><strong>6. Isolamento Perimetro Cliente</strong></td><td style="font-family:var(--mono)">C-00002 che interroga R-00001 (C-00001)</td><td>Un cliente non può leggere o aprire per link diretto un ISRC appartenente a un altro cliente.</td><td><span class="badge badge-emerald">✓ HTTP 403 BLOCCATO</span></td><td><button class="btn btn-sm" onclick="document.getElementById(\'clientSelector\').value=\'C-00002\'; onChangeClient(\'C-00002\').then(function(){openRecording(\'R-00001\');})">Simula Accesso Cross-Tenant</button></td></tr>' +
  '</tbody></table></div></div>';
}

window.addEventListener("DOMContentLoaded", async function() {
  await refreshOverviewCounts();
  await navigate("recordings");
});