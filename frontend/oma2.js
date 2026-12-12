/* ==========================================================================
   OMA 2.0 · UX Controller (Toast/Undo, Click-to-Copy, Slide-Over Inspector,
   Keyboard Navigation, Global Command Palette, Bulk Selection & Deep-Links)
   ========================================================================== */
(function () {
  'use strict';

  const bulkSelectedIds = new Set();
  let lastCheckedIdx = null;
  let focusedRowIdx = -1;
  let inspectedRowIdx = -1;
  let cmdActiveIdx = 0;
  let cmdItems = [];
  let cmdSearchTimer = null;

  /* ── 1. Non-Blocking Toast + Undo Notification System ── */
  function showToast(message, opts = {}) {
    const stack = document.getElementById('toastStack');
    if (!stack) return;
    const item = document.createElement('div');
    item.className = 'toast-item';
    if (opts.tone) item.setAttribute('data-tone', opts.tone);

    const span = document.createElement('span');
    span.textContent = String(message || '');
    item.appendChild(span);

    if (typeof opts.onUndo === 'function') {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'toast-undo';
      btn.textContent = opts.undoLabel || 'Undo';
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await opts.onUndo();
        } finally {
          item.remove();
        }
      };
      item.appendChild(btn);
    }

    stack.appendChild(item);
    const ttl = Number(opts.duration || (opts.onUndo ? 5500 : 2800));
    setTimeout(() => item.remove(), ttl);
  }
  window.showToast = showToast;

  /* ── 2. One-Click Copy for Identifiers (.pill-code) & Safe Delegated Spotify Preview ── */
  document.addEventListener('click', (e) => {
    const spBtn = e.target && e.target.closest ? e.target.closest('[data-spotify-id]') : null;
    if (spBtn) {
      e.preventDefault();
      e.stopPropagation();
      const kind = spBtn.getAttribute('data-spotify-kind') || 'track';
      const sid = spBtn.getAttribute('data-spotify-id') || '';
      const title = spBtn.getAttribute('data-spotify-title') || '';
      if (typeof window.openSpotifyDrawer === 'function') {
        window.openSpotifyDrawer(kind, sid, title);
      }
      return;
    }
    const pill = e.target && e.target.closest ? e.target.closest('.pill-code') : null;
    if (!pill) return;
    const raw = (pill.getAttribute('data-copy') || pill.textContent || '').trim();
    if (!raw || raw === '—') return;
    const cleaned = raw.replace(/^(IPI|ISWC|ISRC|UPC)\s+/i, '').trim();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(cleaned).then(
        () => showToast('Copied ' + cleaned, { tone: 'success', duration: 2000 }),
        () => {}
      );
    }
  });

  /* ── 3. URL Deep-Linking ── */
  function syncUrlState(extra = {}) {
    try {
      const u = new URL(window.location.href);
      if (typeof area !== 'undefined' && area) u.searchParams.set('area', area);
      if (typeof tab !== 'undefined' && tab) u.searchParams.set('tab', tab);
      else u.searchParams.delete('tab');
      if (extra.id) u.searchParams.set('id', extra.id);
      else if (extra.clearId) u.searchParams.delete('id');
      window.history.replaceState(null, '', u.pathname + u.search);
    } catch {}
  }
  window.oma2SyncUrl = syncUrlState;

  /* ── 4. Slide-Over Inspector Drawer Controller ── */
  function openInspector(titleHtml, bodyHtml, meta = {}) {
    const drawer = document.getElementById('inspectorDrawer');
    const titleEl = document.getElementById('inspTitle');
    const bodyEl = document.getElementById('inspBody');
    if (!drawer || !titleEl || !bodyEl) return;
    titleEl.innerHTML = titleHtml;
    bodyEl.innerHTML = bodyHtml;
    drawer.hidden = false;
    document.body.classList.add('drawer-open');

    if (typeof meta.rowIndex === 'number') {
      inspectedRowIdx = meta.rowIndex;
      focusedRowIdx = meta.rowIndex;
      highlightRowStates();
    }
    if (meta.entityId) {
      syncUrlState({ id: meta.entityId });
    }
    const prevBtn = document.getElementById('inspPrevRow');
    const nextBtn = document.getElementById('inspNextRow');
    const hasList = typeof items !== 'undefined' && Array.isArray(items) && items.length > 0 && inspectedRowIdx >= 0;
    if (prevBtn) prevBtn.disabled = !hasList || inspectedRowIdx <= 0;
    if (nextBtn) nextBtn.disabled = !hasList || inspectedRowIdx >= items.length - 1;
  }
  window.oma2OpenInspector = openInspector;

  function closeInspector() {
    const drawer = document.getElementById('inspectorDrawer');
    if (!drawer || drawer.hidden) return;
    drawer.hidden = true;
    document.body.classList.remove('drawer-open');
    inspectedRowIdx = -1;
    highlightRowStates();
    syncUrlState({ clearId: true });
  }
  window.oma2CloseInspector = closeInspector;

  function isInspectorOpen() {
    const drawer = document.getElementById('inspectorDrawer');
    return Boolean(drawer && !drawer.hidden);
  }
  window.oma2IsInspectorOpen = isInspectorOpen;

  /* ── 5. Multi-Select Bulk State & Floating Toolbar ── */
  function isBulkSupportedTab(t) {
    return ['Products', 'Recordings', 'Works'].includes(t);
  }
  window.oma2IsBulkTab = isBulkSupportedTab;

  function clearBulkSelection(silent = false) {
    bulkSelectedIds.clear();
    lastCheckedIdx = null;
    updateBulkBar();
    highlightRowStates();
    if (!silent) showToast('Selection cleared', { duration: 1500 });
  }
  window.oma2ClearBulk = clearBulkSelection;

  function toggleBulkRow(idx, shiftKey = false) {
    if (typeof items === 'undefined' || !items[idx]) return;
    const keyField = (typeof config !== 'undefined' && config[tab]) ? config[tab][1] : null;
    if (!keyField) return;
    const getId = (r) => r && r[keyField] ? String(r[keyField]) : '';
    const targetId = getId(items[idx]);
    if (!targetId) return;

    const shouldAdd = !bulkSelectedIds.has(targetId);
    if (shiftKey && lastCheckedIdx !== null && lastCheckedIdx >= 0 && lastCheckedIdx < items.length) {
      const lo = Math.min(lastCheckedIdx, idx);
      const hi = Math.max(lastCheckedIdx, idx);
      for (let k = lo; k <= hi; k++) {
        const kid = getId(items[k]);
        if (kid) {
          if (shouldAdd) bulkSelectedIds.add(kid);
          else bulkSelectedIds.delete(kid);
        }
      }
    } else {
      if (shouldAdd) bulkSelectedIds.add(targetId);
      else bulkSelectedIds.delete(targetId);
    }
    lastCheckedIdx = idx;
    updateBulkBar();
    highlightRowStates();
  }
  window.oma2ToggleBulkRow = toggleBulkRow;

  function toggleBulkAllVisible(checked) {
    if (typeof items === 'undefined' || !Array.isArray(items)) return;
    const keyField = (typeof config !== 'undefined' && config[tab]) ? config[tab][1] : null;
    if (!keyField) return;
    for (const r of items) {
      const id = r && r[keyField] ? String(r[keyField]) : '';
      if (!id) continue;
      if (checked) bulkSelectedIds.add(id);
      else bulkSelectedIds.delete(id);
    }
    updateBulkBar();
    highlightRowStates();
  }
  window.oma2ToggleBulkAll = toggleBulkAllVisible;

  function isIdSelected(id) {
    return bulkSelectedIds.has(String(id || ''));
  }
  window.oma2IsSelected = isIdSelected;

  function updateBulkBar() {
    const bar = document.getElementById('bulkBar');
    const cnt = document.getElementById('bulkCount');
    const act = document.getElementById('bulkActions');
    if (!bar || !cnt || !act) return;
    const ids = [...bulkSelectedIds];
    if (!ids.length || !isBulkSupportedTab(tab)) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    cnt.textContent = ids.length + ' selected';
    act.replaceChildren();

    const addBulkBtn = (label, handler, primary = false) => {
      const b = document.createElement('button');
      b.type = 'button';
      if (primary) b.className = 'primary';
      b.textContent = label;
      b.onclick = handler;
      act.appendChild(b);
    };

    if (tab === 'Works') {
      addBulkBtn('Export CWR .V22 (' + ids.length + ')', () => {
        if (typeof openCwrExportModal === 'function') openCwrExportModal(ids);
      }, true);
      addBulkBtn('Export CSV (' + ids.length + ')', () => {
        if (typeof window.exportCatalogCsv === 'function') window.exportCatalogCsv('works', { ids });
      });
      addBulkBtn('Emit .zav', () => {
        if (typeof openEmitZavModal === 'function') openEmitZavModal({ work_ids: ids });
      });
    } else if (tab === 'Recordings') {
      addBulkBtn('+ Add to Playlist (' + ids.length + ')', () => {
        if (typeof window.openAddToPlaylistModal === 'function') window.openAddToPlaylistModal(ids);
      }, true);
      addBulkBtn('Export CSV (' + ids.length + ')', () => {
        if (typeof window.exportCatalogCsv === 'function') window.exportCatalogCsv('recordings', { ids });
      });
    } else if (tab === 'Products') {
      addBulkBtn('Export CSV (' + ids.length + ')', () => {
        if (typeof window.exportCatalogCsv === 'function') window.exportCatalogCsv('releases', { ids });
      }, true);
      addBulkBtn('Emit .zav (' + ids.length + ')', () => {
        if (typeof openEmitZavModal === 'function') openEmitZavModal({ release_ids: ids });
      });
    }
    addBulkBtn('Copy IDs', () => {
      if (navigator.clipboard) {
        navigator.clipboard.writeText(ids.join(', ')).then(
          () => showToast('Copied ' + ids.length + ' IDs to clipboard', { tone: 'success' }),
          () => {}
        );
      }
    });
  }
  window.oma2UpdateBulkBar = updateBulkBar;

  /* ── 6. Row Focus / Selection / Inspected Visual Sync ── */
  function highlightRowStates() {
    const tbody = document.getElementById('rows');
    if (!tbody) return;
    const keyField = (typeof config !== 'undefined' && config[tab]) ? config[tab][1] : null;
    const rows = [...tbody.querySelectorAll('tr[data-row-idx]')];
    rows.forEach((tr) => {
      const idx = Number(tr.getAttribute('data-row-idx'));
      const r = typeof items !== 'undefined' ? items[idx] : null;
      const id = (r && keyField) ? String(r[keyField] || '') : '';
      const sel = id && bulkSelectedIds.has(id);
      tr.classList.toggle('is-selected', Boolean(sel));
      tr.classList.toggle('is-inspected', idx === inspectedRowIdx);
      tr.classList.toggle('is-kb-focus', idx === focusedRowIdx);
      const cb = tr.querySelector('input.row-chk');
      if (cb) cb.checked = Boolean(sel);
    });
    const headCb = document.getElementById('bulkSelectAll');
    if (headCb && rows.length) {
      const allSel = rows.every((tr) => tr.classList.contains('is-selected'));
      const someSel = rows.some((tr) => tr.classList.contains('is-selected'));
      headCb.checked = allSel;
      headCb.indeterminate = !allSel && someSel;
    }
  }
  window.oma2HighlightRows = highlightRowStates;

  function stepRow(delta) {
    if (typeof items === 'undefined' || !items.length) return;
    const next = focusedRowIdx < 0
      ? (delta > 0 ? 0 : items.length - 1)
      : Math.max(0, Math.min(items.length - 1, focusedRowIdx + delta));
    if (next === focusedRowIdx && isInspectorOpen()) return;
    focusedRowIdx = next;
    highlightRowStates();
    const tr = document.querySelector('#rows tr[data-row-idx="' + next + '"]');
    if (tr && tr.scrollIntoView) tr.scrollIntoView({ block: 'nearest' });
    if (isInspectorOpen() && typeof details === 'function') {
      inspectedRowIdx = next;
      details(items[next], true, next);
    }
  }

  /* ── 7. Global Command Palette (Cmd/Ctrl + K) ── */
  function getBaseCommands() {
    return [
      { group: 'Navigation', label: 'Overview', sub: 'Dashboard & analytics', run: () => navigate('Overview', null) },
      { group: 'Navigation', label: 'Catalog · Recordings (ISRC)', sub: 'Master recordings & audio', run: () => navigate('Catalog', 'Recordings') },
      { group: 'Navigation', label: 'Catalog · Products (Releases)', sub: 'UPC & DDEX releases', run: () => navigate('Catalog', 'Products') },
      { group: 'Navigation', label: 'Catalog · Playlists', sub: 'Curate & export .zav / CSV playlists', run: () => navigate('Catalog', 'Playlists') },
      { group: 'Navigation', label: 'Catalog · Subjects', sub: 'Writers, artists & publishers', run: () => navigate('Catalog', 'Subjects') },
      { group: 'Navigation', label: 'Catalog · Reconciliation Queue', sub: 'Review catalog conflicts', run: () => navigate('Catalog', 'Reconciliation') },
      { group: 'Navigation', label: 'Publishing · Musical Works (CWR)', sub: 'ISWC & percentage splits', run: () => navigate('Publishing', 'Works') },
      { group: 'Navigation', label: 'ZAV Packages · Issued Revisions', sub: 'Signed ZAV containers', run: () => navigate('ZAV Packages', 'Issued revisions') },
      { group: 'Navigation', label: 'ZAV Packages · Workstation Decoder', sub: 'Verify local .zav file', run: () => navigate('ZAV Packages', 'Workstation decoder') },
      { group: 'Navigation', label: 'Agreements · Contracts & Grants', sub: '7 contract forms & territories', run: () => navigate('Agreements', 'Contracts (7 forms)') },
      { group: 'Navigation', label: 'Disputes · Neutral Rooms', sub: 'Share escrow & adjustments', run: () => navigate('Disputes', 'Neutral rooms') },
      { group: 'Navigation', label: 'Royalties · Statements & Splits', sub: 'Cent-exact allocations', run: () => navigate('Royalties', 'Statements') },
      { group: 'Actions', label: 'New Release', sub: 'Create release & tracklist', run: () => { resetModalHistory(); releaseEditor(); } },
      { group: 'Actions', label: 'New Recording', sub: 'Register ISRC master', run: () => openNewRecordingModal() },
      { group: 'Actions', label: 'New Musical Work', sub: 'Create work & CWR splits', run: () => { resetModalHistory(); createWork(); } },
      { group: 'Actions', label: 'New Playlist', sub: 'Create catalog playlist for CSV / .zav export', run: () => { if (typeof window.openCreatePlaylistModal === 'function') window.openCreatePlaylistModal(); } },
      { group: 'Actions', label: 'Export All Recordings CSV', sub: 'Download full recordings catalog', run: () => { if (typeof window.exportCatalogCsv === 'function') window.exportCatalogCsv('recordings'); } },
      { group: 'Actions', label: 'Export All Publishing Works CSV', sub: 'Download all works & CWR splits', run: () => { if (typeof window.exportCatalogCsv === 'function') window.exportCatalogCsv('works'); } },
      { group: 'Actions', label: 'Export All Releases CSV', sub: 'Download all releases & UPCs', run: () => { if (typeof window.exportCatalogCsv === 'function') window.exportCatalogCsv('releases'); } },
      { group: 'Actions', label: 'Export CWR .V22', sub: 'Generate CISAC CWR batch', run: () => openCwrExportModal() },
      { group: 'Actions', label: 'Emit .zav Package', sub: 'Create signed delivery container', run: () => openEmitZavModal() },
      { group: 'Actions', label: 'Switch Color Theme (Light / Soft Dark)', sub: 'Toggle reading mode', run: () => applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark') },
      { group: 'Actions', label: 'Account & Session', sub: 'Sign in, switch account, sign out', run: () => openLoginModal() },
    ];
  }

  function renderCmdList(list) {
    cmdItems = list;
    cmdActiveIdx = Math.min(cmdActiveIdx, Math.max(0, list.length - 1));
    const box = document.getElementById('cmdResults');
    if (!box) return;
    if (!list.length) {
      box.innerHTML = '<p class="note" style="padding:16px 12px">No matching commands or catalog records.</p>';
      return;
    }
    let html = '';
    let lastGroup = '';
    list.forEach((it, idx) => {
      if (it.group !== lastGroup) {
        html += '<div class="cmd-group-label">' + esc(it.group) + '</div>';
        lastGroup = it.group;
      }
      html += '<button type="button" role="option" class="cmd-item' + (idx === cmdActiveIdx ? ' is-active' : '') + '" data-cmd-idx="' + idx + '">' +
        '<span>' + esc(it.label) + '</span>' +
        '<span class="cmd-item-sub">' + esc(it.sub || '') + '</span>' +
      '</button>';
    });
    box.innerHTML = html;
    box.querySelectorAll('.cmd-item').forEach((btn) => {
      btn.onclick = () => executeCmd(Number(btn.getAttribute('data-cmd-idx')));
    });
  }

  function executeCmd(idx) {
    const item = cmdItems[idx];
    const dlg = document.getElementById('cmdPalette');
    if (dlg && dlg.open) dlg.close();
    if (item && typeof item.run === 'function') item.run();
  }

  async function queryCmdPalette(rawQ) {
    const q = String(rawQ || '').trim();
    const ql = q.toLowerCase();
    const base = getBaseCommands().filter((c) => !ql || c.label.toLowerCase().includes(ql) || c.sub.toLowerCase().includes(ql));
    renderCmdList(base);

    const hasToken = Boolean(window.OMA_ACTIVE_TOKEN || (typeof activeToken !== 'undefined' && activeToken) || localStorage.getItem('oma_token'));
    if (q.length < 2 || typeof api !== 'function' || !hasToken) return;
    const cli = document.getElementById('client') ? document.getElementById('client').value : 'ALL';
    try {
      const [rels, recs, wrks] = await Promise.all([
        api('releases', { q, cliente_id: cli, limit: 4, offset: 0 }).catch(() => ({ items: [] })),
        api('recordings', { q, cliente_id: cli, limit: 4, offset: 0 }).catch(() => ({ items: [] })),
        api('works', { q, cliente_id: cli, limit: 4, offset: 0 }).catch(() => ({ items: [] })),
      ]);
      const inputNow = document.getElementById('cmdInput');
      if (!inputNow || inputNow.value.trim() !== q) return;
      const live = [];
      (rels.items || []).forEach((r) => live.push({
        group: 'Releases',
        label: r.titolo || r.uscita_id,
        sub: r.upc_ean || r.uscita_id,
        run: () => { navigate('Catalog', 'Products'); setTimeout(() => details(r, true), 120); }
      }));
      (recs.items || []).forEach((r) => live.push({
        group: 'Recordings',
        label: (r.titolo || r.registrazione_id) + (r.artista_nome ? (' — ' + r.artista_nome) : ''),
        sub: r.isrc_normalized || r.registrazione_id,
        run: () => { navigate('Catalog', 'Recordings'); setTimeout(() => details(r, true), 120); }
      }));
      (wrks.items || []).forEach((w) => live.push({
        group: 'Musical Works',
        label: w.titolo || w.opera_id,
        sub: w.iswc_test || w.opera_id,
        run: () => { navigate('Publishing', 'Works'); setTimeout(() => details(w, true), 120); }
      }));
      renderCmdList([...live, ...base]);
    } catch {}
  }

  function openCmdPalette() {
    const dlg = document.getElementById('cmdPalette');
    const inp = document.getElementById('cmdInput');
    if (!dlg || !inp) return;
    inp.value = '';
    cmdActiveIdx = 0;
    renderCmdList(getBaseCommands());
    if (!dlg.open) dlg.showModal();
    inp.focus();
  }
  window.oma2OpenCmdPalette = openCmdPalette;

  /* ── 8. Global Keyboard Navigation & Wiring ── */
  window.addEventListener('DOMContentLoaded', () => {
    const cmdBtn = document.getElementById('cmdPaletteBtn');
    if (cmdBtn) cmdBtn.onclick = openCmdPalette;

    const scBtn = document.getElementById('shortcutsBtn');
    if (scBtn) scBtn.onclick = () => {
      const d = document.getElementById('shortcutsDialog');
      if (d) d.open ? d.close() : d.showModal();
    };

    const inspClose = document.getElementById('inspClose');
    if (inspClose) inspClose.onclick = closeInspector;
    const inspPrev = document.getElementById('inspPrevRow');
    if (inspPrev) inspPrev.onclick = () => stepRow(-1);
    const inspNext = document.getElementById('inspNextRow');
    if (inspNext) inspNext.onclick = () => stepRow(1);
    const inspCopy = document.getElementById('inspCopyLink');
    if (inspCopy) inspCopy.onclick = () => {
      if (navigator.clipboard) {
        navigator.clipboard.writeText(window.location.href).then(
          () => showToast('Direct link copied to clipboard', { tone: 'success' }),
          () => {}
        );
      }
    };

    const bulkClear = document.getElementById('bulkClear');
    if (bulkClear) bulkClear.onclick = () => clearBulkSelection(false);

    const cmdInput = document.getElementById('cmdInput');
    if (cmdInput) {
      cmdInput.addEventListener('input', () => {
        clearTimeout(cmdSearchTimer);
        cmdActiveIdx = 0;
        const q = cmdInput.value.trim();
        const ql = q.toLowerCase();
        const baseNow = getBaseCommands().filter((c) => !ql || c.label.toLowerCase().includes(ql) || c.sub.toLowerCase().includes(ql));
        renderCmdList(baseNow);
        cmdSearchTimer = setTimeout(() => queryCmdPalette(q), 120);
      });
      cmdInput.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          cmdActiveIdx = Math.min(cmdItems.length - 1, cmdActiveIdx + 1);
          renderCmdList(cmdItems);
        } else if (e.key === 'ArrowUp') {
          e.preventDefault();
          cmdActiveIdx = Math.max(0, cmdActiveIdx - 1);
          renderCmdList(cmdItems);
        } else if (e.key === 'Enter') {
          e.preventDefault();
          executeCmd(cmdActiveIdx);
        }
      });
    }

    document.addEventListener('keydown', (e) => {
      // Cmd/Ctrl + K always opens Command Palette
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openCmdPalette();
        return;
      }

      const active = document.activeElement;
      const inField = active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.tagName === 'SELECT' || active.isContentEditable);
      const anyModalOpen = Boolean(document.querySelector('dialog[open]'));

      if (e.key === 'Escape' && !anyModalOpen) {
        if (isInspectorOpen()) {
          closeInspector();
          return;
        }
        if (bulkSelectedIds.size > 0) {
          clearBulkSelection(true);
          return;
        }
      }

      if (inField || anyModalOpen) return;

      if (e.key === '/') {
        const srch = document.getElementById('search') || document.getElementById('reconSearch');
        if (srch && !srch.closest('[hidden]')) {
          e.preventDefault();
          srch.focus();
          srch.select();
        }
        return;
      }

      if (e.key === '?') {
        e.preventDefault();
        const d = document.getElementById('shortcutsDialog');
        if (d) d.open ? d.close() : d.showModal();
        return;
      }

      if (typeof area !== 'undefined' && area !== 'Overview' && typeof items !== 'undefined' && items.length) {
        if (e.key === 'j' || e.key === 'ArrowDown') {
          e.preventDefault();
          stepRow(1);
        } else if (e.key === 'k' || e.key === 'ArrowUp') {
          e.preventDefault();
          stepRow(-1);
        } else if (e.key === 'Enter' && focusedRowIdx >= 0 && items[focusedRowIdx]) {
          e.preventDefault();
          inspectedRowIdx = focusedRowIdx;
          details(items[focusedRowIdx], false, focusedRowIdx);
        } else if (e.key === ' ' && focusedRowIdx >= 0 && isBulkSupportedTab(tab)) {
          e.preventDefault();
          toggleBulkRow(focusedRowIdx, e.shiftKey);
        }
      }
    });
  });
})();
