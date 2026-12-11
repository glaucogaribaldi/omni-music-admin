#!/usr/bin/env python3
"""
OMA ZAV Free Desktop Player · Local Graphical Interface (Zero Third-Party GUI Dependencies).

Binds strictly to loopback (127.0.0.1), uses an in-memory per-session CSRF token,
keeps OMA session credentials strictly in RAM (never persisted to disk), and directly
invokes the verified zav_player engine functions for:
  - Offline/Online package verification & updates (Full / Light / Delta)
  - Delta <-> Required Full Base compatibility & guest-to-authorized convergence
  - Per-copy isolated rollback (writable and read-only storage)
  - Package revocation vs Artwork revocation (online + locally remembered offline)
  - Unified Private Online Read Gateway (agreement_document, package_private,
    statement_extract, master_original) with atomic file-preservation guarantees
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import zav_player as zp  # noqa: E402


GUI_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>OMA · ZAV Desktop Player</title>
  <style>
    :root {
      --bg-canvas: #0e110f;
      --bg-surface: #151916;
      --bg-elevated: #1c221e;
      --bg-input: #111512;
      --ink: #f2f4f0;
      --ink-secondary: #b9c3bb;
      --muted: #7f8b82;
      --line: #262e28;
      --line-strong: #364139;
      --accent: #f16b42;
      --accent-hover: #ff8159;
      --accent-soft: rgba(241, 107, 66, 0.16);
      --amber: #e9a963;
      --amber-soft: rgba(233, 169, 99, 0.16);
      --teal: #289e86;
      --teal-soft: rgba(40, 158, 134, 0.18);
      --danger: #e5534b;
      --danger-soft: rgba(229, 83, 75, 0.16);
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-lg: 14px;
    }
    * { box-sizing: border-box; }
    [hidden] { display: none !important; }
    body {
      margin: 0;
      background: var(--bg-canvas);
      color: var(--ink);
      font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", "DM Sans", sans-serif;
      -webkit-font-smoothing: antialiased;
    }
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 14px 24px;
      background: #0a0c0b;
      border-bottom: 1px solid var(--line);
      position: sticky;
      top: 0;
      z-index: 20;
    }
    .brand-wrap { display: flex; align-items: baseline; gap: 12px; }
    .brand {
      font-family: Georgia, "Instrument Serif", serif;
      font-size: 28px;
      letter-spacing: -0.5px;
      color: #fff;
    }
    .brand span { color: var(--accent); }
    .brand-sub {
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.14em;
      color: var(--muted);
      text-transform: uppercase;
    }
    .topbar-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      border: 1px solid var(--line-strong);
      background: var(--bg-elevated);
      color: var(--ink-secondary);
    }
    .pill[data-tone="success"] { background: var(--teal-soft); border-color: rgba(40, 158, 134, 0.45); color: #67e0c5; }
    .pill[data-tone="warning"] { background: var(--amber-soft); border-color: rgba(233, 169, 99, 0.45); color: #f6c98e; }
    .pill[data-tone="danger"] { background: var(--danger-soft); border-color: rgba(229, 83, 75, 0.5); color: #ff9a94; }
    .pill[data-tone="accent"] { background: var(--accent-soft); border-color: rgba(241, 107, 66, 0.45); color: #ffab90; }
    .pill-code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      background: var(--bg-input);
      border: 1px solid var(--line);
      padding: 2px 7px;
      border-radius: 5px;
      color: var(--ink-secondary);
      word-break: break-all;
    }
    button, input, select {
      font: inherit;
      border-radius: var(--radius-sm);
    }
    button {
      cursor: pointer;
      border: 1px solid var(--line-strong);
      background: var(--bg-elevated);
      color: var(--ink);
      padding: 8px 14px;
      font-weight: 600;
      font-size: 13px;
      transition: background 0.15s ease, border-color 0.15s ease;
    }
    button:hover:not(:disabled) { background: #262e28; border-color: #4a594e; }
    button.primary { background: var(--accent); border-color: var(--accent); color: #0e110f; }
    button.primary:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); }
    button.danger { background: var(--danger-soft); border-color: rgba(229, 83, 75, 0.5); color: #ff9a94; }
    button:disabled { opacity: 0.48; cursor: not-allowed; }
    input, select {
      background: var(--bg-input);
      border: 1px solid var(--line-strong);
      color: var(--ink);
      padding: 8px 10px;
      width: 100%;
    }
    label { display: grid; gap: 5px; font-size: 12px; color: var(--ink-secondary); font-weight: 600; }
    .layout {
      max-width: 1220px;
      margin: 0 auto;
      padding: 22px 24px 64px;
      display: grid;
      gap: 18px;
    }
    .panel {
      background: var(--bg-surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      padding: 20px 22px;
    }
    .panel h2 {
      margin: 0 0 10px;
      font-family: Georgia, "Instrument Serif", serif;
      font-size: 24px;
      font-weight: 400;
      color: #fff;
    }
    .panel h3 {
      margin: 0 0 8px;
      font-size: 13px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
    }
    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }
    .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
    .row { display: flex; gap: 10px; align-items: end; flex-wrap: wrap; }
    .row > * { flex: 1; min-width: 140px; }
    .row > .shrink { flex: 0 0 auto; min-width: auto; }
    .stat-card {
      background: var(--bg-elevated);
      border: 1px solid var(--line);
      border-radius: var(--radius-md);
      padding: 13px 15px;
    }
    .stat-card .k { font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); }
    .stat-card .v { font-size: 16px; font-weight: 700; margin-top: 4px; color: #fff; }
    .stat-card .sub { font-size: 12px; color: var(--ink-secondary); margin-top: 3px; }
    .banner {
      border-radius: var(--radius-md);
      padding: 13px 16px;
      border: 1px solid var(--line-strong);
      background: var(--bg-elevated);
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 14px;
      flex-wrap: wrap;
    }
    .banner[data-tone="danger"] { background: var(--danger-soft); border-color: rgba(229, 83, 75, 0.55); color: #ffd4d1; }
    .banner[data-tone="warning"] { background: var(--amber-soft); border-color: rgba(233, 169, 99, 0.55); color: #ffe6c4; }
    .banner[data-tone="success"] { background: var(--teal-soft); border-color: rgba(40, 158, 134, 0.55); color: #c7f7eb; }
    .banner strong { display: block; margin-bottom: 2px; }
    .cover-stage {
      display: grid;
      grid-template-columns: 184px 1fr;
      gap: 20px;
      align-items: start;
    }
    @media (max-width: 680px) { .cover-stage { grid-template-columns: 1fr; } }
    .cover-box {
      width: 184px;
      height: 184px;
      border-radius: var(--radius-md);
      border: 1px solid var(--line-strong);
      background: var(--bg-input);
      overflow: hidden;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      padding: 12px;
      color: var(--muted);
    }
    .cover-box img { width: 100%; height: 100%; object-fit: cover; display: block; border-radius: 6px; }
    .list { display: grid; gap: 8px; margin-top: 8px; }
    .list-item {
      background: var(--bg-elevated);
      border: 1px solid var(--line);
      border-radius: var(--radius-sm);
      padding: 10px 12px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    pre {
      margin: 10px 0 0;
      padding: 12px;
      border-radius: var(--radius-sm);
      background: var(--bg-input);
      border: 1px solid var(--line);
      color: var(--ink-secondary);
      font-size: 12px;
      overflow: auto;
      max-height: 280px;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .note { color: var(--muted); font-size: 12.5px; margin: 4px 0; }
    .toggle-inline { display: inline-flex; align-items: center; gap: 7px; font-size: 13px; color: var(--ink-secondary); cursor: pointer; }
    .toggle-inline input { width: auto; }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="brand-wrap">
      <div class="brand">oma<span>.</span></div>
      <div class="brand-sub">ZAV Free Desktop Player · Recipient GUI</div>
    </div>
    <div class="topbar-right">
      <span id="authStatusPill" class="pill" data-testid="auth-status-pill" data-tone="warning">Guest · Public View</span>
      <select id="subjectSelect" data-testid="subject-select" hidden style="width:auto;min-width:170px"></select>
      <button id="toggleAuthPanelBtn" data-testid="toggle-auth-btn" type="button">Sign In to OMA</button>
      <button id="signOutBtn" data-testid="sign-out-btn" type="button" class="danger" hidden>Sign Out</button>
    </div>
  </header>

  <main class="layout">
    <!-- 1. Open Container & Connection Controls -->
    <section class="panel">
      <h2>Open &amp; Verify ZAV Container</h2>
      <p class="note">Open a local <code>.zav</code>, <code>.zavlight</code> or <code>.zavdelta</code> archive. Verification uses trusted OMA Ed25519 public keys offline and checks OMA revision, master-base compatibility, and revocation state when online.</p>
      <form id="openForm" class="row" style="margin-top:12px">
        <label style="flex:2.2">Local Container Path
          <input id="filePathInput" data-testid="file-path-input" placeholder="/path/to/package.zav" autocomplete="off">
        </label>
        <label style="flex:1.6">OMA Server URL
          <input id="serverUrlInput" data-testid="server-url-input" placeholder="http://127.0.0.1:8420" autocomplete="off">
        </label>
        <label class="shrink" style="padding-bottom:6px">
          <span class="toggle-inline"><input id="offlineCheckbox" data-testid="offline-checkbox" type="checkbox"> Offline mode</span>
        </label>
        <div class="shrink" style="display:flex;gap:8px;flex-wrap:wrap">
          <button id="openBtn" data-testid="open-btn" type="submit" class="primary">Open / Check Update</button>
          <button id="rollbackBtn" data-testid="rollback-btn" type="button" disabled>Rollback Revision</button>
        </div>
      </form>
      <div class="row" style="margin-top:10px;align-items:center">
        <label style="max-width:340px">Or Upload Local File to Player Inbox
          <input id="uploadFileInput" data-testid="upload-file-input" type="file" accept=".zav,.zavlight,.zavdelta,.zip">
        </label>
        <div id="actionFeedback" data-testid="action-feedback" class="note" style="flex:2">Ready.</div>
      </div>
    </section>

    <!-- 2. Sign-In Panel (Collapsible, in-memory only) -->
    <section id="authPanel" class="panel" data-testid="auth-panel" hidden>
      <h2>OMA Recipient Authentication (In-Memory Session)</h2>
      <p class="note">Session tokens are held strictly in process memory and never written to disk. Signing out purges all credentials and closes private data immediately.</p>
      <form id="loginForm" class="row" style="margin-top:10px">
        <label>User ID / Email
          <input id="loginUserInput" data-testid="login-user-input" required placeholder="recipient@partner.example" autocomplete="username">
        </label>
        <label>Password
          <input id="loginPassInput" data-testid="login-pass-input" type="password" required autocomplete="current-password">
        </label>
        <label>Tenant / Client ID (optional)
          <input id="loginClientInput" data-testid="login-client-input" placeholder="Auto-detected (e.g. C-00001)">
        </label>
        <div class="shrink">
          <button id="loginSubmitBtn" data-testid="login-submit-btn" type="submit" class="primary">Authenticate</button>
        </div>
      </form>
      <div id="loginFeedback" data-testid="login-feedback" class="note" style="margin-top:8px"></div>
    </section>

    <!-- 3. Engine Verdict & State Banners -->
    <section id="packageSection" class="panel" data-testid="package-section" hidden>
      <div id="bannersBox" data-testid="banners-box" style="display:grid;gap:10px;margin-bottom:16px"></div>

      <div class="grid-4" style="margin-bottom:18px">
        <div class="stat-card" data-testid="card-signature">
          <div class="k">Cryptographic Signature</div>
          <div class="v" id="valSignature">—</div>
          <div class="sub" id="subSignature"></div>
        </div>
        <div class="stat-card" data-testid="card-revision">
          <div class="k">Revision (Local / Available)</div>
          <div class="v" id="valRevision">—</div>
          <div class="sub" id="subRevision"></div>
        </div>
        <div class="stat-card" data-testid="card-master-base">
          <div class="k">Master Base Compatibility</div>
          <div class="v" id="valMasterBase">—</div>
          <div class="sub" id="subMasterBase"></div>
        </div>
        <div class="stat-card" data-testid="card-revocation">
          <div class="k">Distribution &amp; Artwork State</div>
          <div class="v" id="valRevocation">—</div>
          <div class="sub" id="subRevocation"></div>
        </div>
      </div>

      <div class="cover-stage">
        <div>
          <div id="coverBox" class="cover-box" data-testid="cover-box">No cover</div>
          <div id="coverMeta" data-testid="cover-meta" class="note" style="margin-top:6px"></div>
        </div>
        <div>
          <h2 id="pkgHeading" style="margin-bottom:4px">—</h2>
          <div id="pkgMeta" class="note" style="margin-bottom:12px"></div>
          <div class="grid-2">
            <div>
              <h3>Releases</h3>
              <div id="releasesList" data-testid="releases-list" class="list"></div>
            </div>
            <div>
              <h3>Recordings</h3>
              <div id="recordingsList" data-testid="recordings-list" class="list"></div>
            </div>
          </div>
          <div class="grid-2" style="margin-top:14px">
            <div>
              <h3>Works</h3>
              <div id="worksList" data-testid="works-list" class="list"></div>
            </div>
            <div>
              <h3>Credits &amp; DSP Links</h3>
              <div id="extrasList" data-testid="extras-list" class="list"></div>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 4. Unified Private Online Read Gateway -->
    <section class="panel" data-testid="private-gateway-section">
      <h2>Unified Private Online Read Gateway</h2>
      <p class="note">Authorized recipients read encrypted contracts, private package sections, isolated statement extracts and lossless originals via <code>GET /api/zav/private/read</code>. Every binary download verifies HTTP 200, compatible Content-Type and exact <code>X-Payload-SHA256</code> before atomic swap, preserving any pre-existing file on error.</p>
      <form id="privateReadForm" style="margin-top:12px;display:grid;gap:10px">
        <div class="row">
          <label>Resource Type
            <select id="prType" data-testid="pr-type">
              <option value="agreement_document">agreement_document (Encrypted Contract)</option>
              <option value="package_private">package_private (Private Section)</option>
              <option value="statement_extract">statement_extract (Isolated Statement)</option>
              <option value="master_original">master_original (Authorized Master)</option>
            </select>
          </label>
          <label>Resource ID
            <input id="prId" data-testid="pr-id" required placeholder="AGR-001 / ZAV-... / R-... / self">
          </label>
          <label style="max-width:110px">Version
            <input id="prVersion" data-testid="pr-version" type="number" min="1" value="1">
          </label>
          <label style="max-width:140px">Territory
            <input id="prTerritory" data-testid="pr-territory" value="WORLDWIDE">
          </label>
          <label style="max-width:130px">Periodo
            <input id="prPeriodo" data-testid="pr-periodo" placeholder="YYYY-MM">
          </label>
        </div>
        <div class="row">
          <label style="flex:2">Save Verified Copy to Path (optional, atomic swap)
            <input id="prOutput" data-testid="pr-output" placeholder="/path/to/save_contract.pdf">
          </label>
          <label style="flex:1.5">Gateway Server Override (optional)
            <input id="prServerOverride" data-testid="pr-server-override" placeholder="Uses active OMA Server URL">
          </label>
          <div class="shrink">
            <button id="prSubmitBtn" data-testid="pr-submit-btn" type="submit" class="primary">Authorize &amp; Read Online</button>
          </div>
        </div>
      </form>
      <div id="prVerdict" data-testid="pr-verdict" style="margin-top:12px"></div>
      <pre id="prOutputPre" data-testid="pr-output-pre" hidden></pre>
    </section>

    <!-- 5. Raw Engine JSON Diagnostics -->
    <section class="panel">
      <details>
        <summary style="cursor:pointer;font-weight:600;color:var(--ink-secondary)">Engine State JSON (Sanitized Output)</summary>
        <pre id="rawJsonPre" data-testid="raw-json-pre">{}</pre>
      </details>
    </section>
  </main>

  <script>
    const GUI_CSRF = "__GUI_CSRF_TOKEN__";
    const $ = (id) => document.getElementById(id);
    const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));

    let lastState = null;

    async function guiApi(path, method = "GET", body = null) {
      const headers = { "X-ZAV-GUI-Token": GUI_CSRF };
      let payload = undefined;
      if (body !== null) {
        headers["Content-Type"] = "application/json";
        payload = JSON.stringify(body);
      }
      const res = await fetch(path, { method, headers, body: payload });
      const data = await res.json().catch(() => ({ error: "Invalid JSON response" }));
      if (!res.ok) {
        const err = new Error(data.error || ("HTTP " + res.status));
        err.data = data;
        err.status = res.status;
        throw err;
      }
      return data;
    }

    function renderSession(session) {
      const pill = $("authStatusPill");
      const subjSel = $("subjectSelect");
      const signOutBtn = $("signOutBtn");
      const toggleBtn = $("toggleAuthPanelBtn");
      if (session && session.authenticated) {
        pill.dataset.tone = "success";
        pill.textContent = "Authenticated · " + session.user_id + (session.client_id ? (" (" + session.client_id + ")") : "");
        signOutBtn.hidden = false;
        toggleBtn.textContent = "Account";
        const reps = session.representations || [];
        if (reps.length) {
          subjSel.hidden = false;
          subjSel.innerHTML = reps.map((r) =>
            '<option value="' + esc(r.soggetto_id) + '"' + (r.soggetto_id === session.active_subject ? " selected" : "") + '>' +
            esc(r.soggetto_id + " · " + (r.access_scope || "subject") + " (" + r.cliente_id + ")") + "</option>"
          ).join("");
        } else {
          subjSel.hidden = true;
        }
      } else {
        pill.dataset.tone = "warning";
        pill.textContent = "Guest · Public View";
        signOutBtn.hidden = true;
        subjSel.hidden = true;
        toggleBtn.textContent = "Sign In to OMA";
      }
    }

    function addBanner(container, tone, testId, title, detail, extraHtml = "") {
      const div = document.createElement("div");
      div.className = "banner";
      div.dataset.tone = tone;
      div.dataset.testid = testId;
      div.innerHTML = "<div><strong>" + esc(title) + "</strong><div>" + esc(detail) + "</div></div>" + extraHtml;
      container.appendChild(div);
    }

    function renderPackage(pkg, session) {
      const sec = $("packageSection");
      if (!pkg) {
        sec.hidden = true;
        $("rollbackBtn").disabled = true;
        return;
      }
      sec.hidden = false;
      $("rawJsonPre").textContent = JSON.stringify(pkg, null, 2);
      $("rollbackBtn").disabled = !pkg.rollback_available;

      const banners = $("bannersBox");
      banners.replaceChildren();

      if (!pkg.is_signature_valid) {
        addBanner(banners, "danger", "banner-invalid-signature",
          "Invalid or Untrusted Cryptographic Signature",
          pkg.diagnostics || "The container failed Ed25519 signature or integrity verification.");
      }
      if (pkg.is_revoked) {
        addBanner(banners, "danger", "banner-package-revoked",
          "PACKAGE REVOKED / WITHDRAWN",
          "This package revision has been withdrawn by OMA. Reason: " + (pkg.revocation_reason || "Administrative revocation") + ".");
      }
      if (pkg.artwork_revoked) {
        const covs = pkg.active_covers || [];
        const src = (covs.find((c) => c.revoked) || {}).revocation_source || (pkg.offline ? "cached_from_oma" : "oma_live");
        addBanner(banners, "warning", "banner-artwork-revoked",
          "Artwork Revoked — Cover Suppressed (Package Remains Valid)",
          "Cover art distribution has been halted and suppressed locally (" + src + "). The signed package metadata remains valid; emit or fetch a replacement revision to restore authorized artwork.");
      }
      if (pkg.master_base_status === "auth_required") {
        const reqRev = pkg.required_base_full_revision != null ? ("Full r" + pkg.required_base_full_revision) : "updated Full base";
        const cta = (session && session.authenticated)
          ? '<button type="button" class="primary" data-testid="banner-retry-auth-btn" onclick="openCurrentPackage()">Fetch Required Base Full</button>'
          : '<button type="button" class="primary" data-testid="banner-signin-cta" onclick="showAuthPanel()">Sign In to Unlock Master Base</button>';
        addBanner(banners, "warning", "banner-master-auth-required",
          "Master Base Requires Authorized Full (" + reqRev + ")",
          "Public metadata is up to date, but the bound master audio requires authenticated retrieval of " + reqRev + ". Local file remains untouched.",
          cta);
      } else if (pkg.master_base_status === "base_artwork_revoked") {
        addBanner(banners, "danger", "banner-base-artwork-revoked",
          "Required Full Base Halted by Artwork Revocation",
          "This Delta depends on a Full base whose cover art was revoked. Existing holders of that Full base can continue using it; new authorized recipients without the base require a distributable replacement Full revision.");
      } else if (pkg.master_base_status === "unconfirmed") {
        addBanner(banners, "warning", "banner-master-unconfirmed",
          "Legacy Delta Without Signed Base Binding",
          "Connect online to OMA to confirm required Full base compatibility.");
      }
      if (pkg.update_status === "service_unreachable" || pkg.offline_reason === "service_unreachable") {
        addBanner(banners, "warning", "banner-service-unreachable",
          "OMA Service Temporarily Unreachable (Offline Fallback)",
          pkg.update_error || "Showing locally verified package state. Retry when connectivity returns.");
      } else if (pkg.update_status && !["current", "updated", "offline", "auth_required"].includes(pkg.update_status)) {
        addBanner(banners, "warning", "banner-update-error",
          "Update Notice (" + pkg.update_status + ")",
          pkg.update_error || ("Code: " + (pkg.update_error_code || pkg.update_status)));
      }

      // Summary cards
      $("valSignature").textContent = pkg.is_signature_valid ? "✓ Authentic" : "✕ Invalid";
      $("subSignature").textContent = (pkg.is_verified_online ? "Verified Online" : "Verified Offline") + (pkg.key_id ? (" · Key " + pkg.key_id) : "");

      const localRev = pkg.revision != null ? ("r" + pkg.revision) : "—";
      const availRev = pkg.latest_revision != null ? ("r" + pkg.latest_revision) : localRev;
      $("valRevision").textContent = localRev + " / " + availRev;
      $("subRevision").textContent = "Status: " + (pkg.update_status || (pkg.offline ? "offline" : "current")) + (pkg.updated ? " (updated)" : "");

      const mbStatus = pkg.master_base_status || (pkg.master_base_compatible ? "compatible" : "light_metadata_only");
      $("valMasterBase").textContent = pkg.master_base_compatible ? "✓ Compatible" : mbStatus;
      $("subMasterBase").textContent = pkg.required_base_full_revision != null
        ? ("Required Full: r" + pkg.required_base_full_revision + (pkg.base_full_revision ? (" · Local Base: r" + pkg.base_full_revision) : " · Base absent"))
        : (pkg.base_full_revision ? ("Local Full: r" + pkg.base_full_revision) : "Metadata / Light container");

      $("valRevocation").textContent = pkg.is_revoked
        ? "PACKAGE REVOKED"
        : (pkg.artwork_revoked ? "ARTWORK REVOKED" : "Active / Cleared");
      $("subRevocation").textContent = pkg.managed_copy_used ? "Read-only source · Managed copy" : "Per-copy isolated state";

      // Cover art rendering (strictly suppressed when revoked)
      const covBox = $("coverBox");
      const covMeta = $("coverMeta");
      const covers = pkg.active_covers || [];
      const firstValid = covers.find((c) => !c.revoked && c.extracted_path);
      const firstRevoked = covers.find((c) => c.revoked);
      if (firstValid) {
        const idx = covers.indexOf(firstValid);
        covBox.innerHTML = '<img data-testid="cover-image" alt="Verified cover artwork" src="/api/cover?idx=' + idx + "&t=" + Date.now() + '">';
        covMeta.textContent = "Verified cover · " + (firstValid.width || "?") + "×" + (firstValid.height || "?") + " · SHA " + String(firstValid.sha256 || "").slice(0, 12);
      } else if (firstRevoked || pkg.artwork_revoked) {
        covBox.innerHTML = '<span class="pill" data-tone="danger" data-testid="cover-suppressed-badge">Artwork Revoked</span><span style="margin-top:8px;font-size:12px">Suppressed locally</span>';
        covMeta.textContent = "Source: " + ((firstRevoked && firstRevoked.revocation_source) || "oma");
      } else {
        covBox.textContent = "No cover image";
        covMeta.textContent = "0 embedded covers";
      }

      const pm = pkg.public_manifest || {};
      $("pkgHeading").textContent = (pkg.package_id || "Package") + " · " + (pm.profile || "zav") + " (" + localRev + ")";
      $("pkgMeta").innerHTML = 'Issuer: <strong>' + esc(pm.issuer || "OMA") + '</strong> · Active SHA-256: <span class="pill-code">' + esc(pkg.active_sha256 || pkg.sha256 || "") + "</span>";

      const renderList = (elId, arr, fn, emptyMsg) => {
        const el = $(elId);
        if (!arr || !arr.length) {
          el.innerHTML = '<div class="note">' + esc(emptyMsg) + "</div>";
          return;
        }
        el.innerHTML = arr.map((x) => '<div class="list-item">' + fn(x) + "</div>").join("");
      };

      renderList("releasesList", pm.releases || [], (r) =>
        '<div><strong>' + esc(r.titolo || r.title || r.uscita_id) + '</strong><div class="note">UPC ' + esc(r.upc_ean || "—") + " · " + esc(r.formato || "") + "</div></div>" +
        '<span class="pill-code">' + esc(r.uscita_id || "") + "</span>",
        "No releases in public manifest.");

      renderList("recordingsList", pm.recordings || [], (r) =>
        '<div><strong>' + esc(r.titolo || r.title || r.registrazione_id) + '</strong><div class="note">' + esc(r.artista || r.artista_nome || "") + "</div></div>" +
        '<span class="pill-code">' + esc(r.isrc || r.registrazione_id || "") + "</span>",
        "No recordings in public manifest.");

      renderList("worksList", pm.works || [], (w) =>
        '<div><strong>' + esc(w.titolo || w.title || w.opera_id) + '</strong></div>' +
        '<span class="pill-code">' + esc(w.iswc || w.opera_id || "") + "</span>",
        "No musical works in public manifest.");

      const extras = [];
      for (const c of (pm.credits || [])) {
        extras.push({ label: (c.role || "Credit") + ": " + (c.name || c.soggetto_id || ""), code: c.entity_id || "" });
      }
      for (const d of (pm.dsp_links || [])) {
        extras.push({ label: (d.platform || "DSP") + ": " + (d.url || ""), code: d.release_id || "" });
      }
      renderList("extrasList", extras, (x) =>
        '<div>' + esc(x.label) + '</div><span class="pill-code">' + esc(x.code) + "</span>",
        "No credits or DSP links listed.");
    }

    function renderPrivateResult(res) {
      const box = $("prVerdict");
      const pre = $("prOutputPre");
      box.replaceChildren();
      pre.hidden = true;
      if (!res) return;
      if (res.authorized) {
        addBanner(box, "success", "pr-verdict-authorized",
          "Authorized (" + (res.http_status || 200) + ") · " + (res.resource_type || ""),
          "SHA-256: " + (res.sha256 || "verified") + (res.output_path ? (" · Atomically saved to: " + res.output_path) : "") + (res.byte_size != null ? (" · " + res.byte_size + " bytes") : ""));
        if (res.data) {
          pre.hidden = false;
          pre.textContent = JSON.stringify(res.data, null, 2);
        }
      } else {
        const tone = (res.http_status === 401 || res.status === "auth_required") ? "warning" : "danger";
        const extra = res.existing_file_preserved ? " Pre-existing destination file preserved untouched." : "";
        addBanner(box, tone, "pr-verdict-denied",
          "Denied / Blocked · " + (res.code || res.status || "ERROR") + (res.http_status ? (" (HTTP " + res.http_status + ")") : ""),
          (res.error || "Private read did not complete.") + extra);
      }
    }

    function showAuthPanel() {
      $("authPanel").hidden = false;
      $("loginUserInput").focus();
    }

    async function refreshState() {
      const st = await guiApi("/api/state");
      lastState = st;
      if (!$("serverUrlInput").value && st.default_server_url) {
        $("serverUrlInput").value = st.default_server_url;
      }
      if (!$("filePathInput").value && st.current_file_path) {
        $("filePathInput").value = st.current_file_path;
      }
      renderSession(st.session);
      renderPackage(st.current_package, st.session);
    }

    async function openCurrentPackage() {
      const filePath = $("filePathInput").value.trim();
      if (!filePath) {
        $("actionFeedback").textContent = "Select or enter a local ZAV container path first.";
        return;
      }
      $("actionFeedback").textContent = "Verifying container…";
      try {
        const res = await guiApi("/api/package/open", "POST", {
          file_path: filePath,
          server_url: $("serverUrlInput").value.trim(),
          offline: $("offlineCheckbox").checked
        });
        lastState = res;
        renderSession(res.session);
        renderPackage(res.current_package, res.session);
        $("actionFeedback").textContent = "Loaded " + (res.current_package.package_id || filePath) + " (rev " + (res.current_package.revision ?? "?") + ").";
      } catch (err) {
        $("actionFeedback").textContent = "Error: " + err.message;
      }
    }

    $("openForm").onsubmit = (e) => {
      e.preventDefault();
      openCurrentPackage();
    };

    $("uploadFileInput").onchange = async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      $("actionFeedback").textContent = "Importing local copy " + f.name + "…";
      try {
        const buf = new Uint8Array(await f.arrayBuffer());
        let bin = "";
        for (let i = 0; i < buf.length; i += 0x8000) {
          bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
        }
        const res = await guiApi("/api/package/upload", "POST", {
          filename: f.name,
          content_b64: btoa(bin),
          server_url: $("serverUrlInput").value.trim(),
          offline: $("offlineCheckbox").checked
        });
        $("filePathInput").value = res.current_file_path || "";
        renderSession(res.session);
        renderPackage(res.current_package, res.session);
        $("actionFeedback").textContent = "Opened uploaded copy " + f.name + ".";
      } catch (err) {
        $("actionFeedback").textContent = "Upload error: " + err.message;
      }
    };

    $("rollbackBtn").onclick = async () => {
      $("actionFeedback").textContent = "Rolling back active copy…";
      try {
        const res = await guiApi("/api/package/rollback", "POST", {
          file_path: $("filePathInput").value.trim()
        });
        renderSession(res.session);
        renderPackage(res.current_package, res.session);
        const rb = res.rollback || {};
        $("actionFeedback").textContent = rb.rolled_back
          ? ("Rolled back to revision r" + rb.active_revision + ".")
          : ("Rollback notice: " + (rb.error || rb.status || "unavailable"));
      } catch (err) {
        $("actionFeedback").textContent = "Rollback error: " + err.message;
      }
    };

    $("toggleAuthPanelBtn").onclick = () => {
      $("authPanel").hidden = !$("authPanel").hidden;
    };

    $("loginForm").onsubmit = async (e) => {
      e.preventDefault();
      $("loginFeedback").textContent = "Authenticating with OMA…";
      try {
        const res = await guiApi("/api/auth/login", "POST", {
          server_url: $("serverUrlInput").value.trim(),
          user_id: $("loginUserInput").value.trim(),
          password: $("loginPassInput").value,
          client_id: $("loginClientInput").value.trim()
        });
        $("loginPassInput").value = "";
        $("authPanel").hidden = true;
        $("loginFeedback").textContent = "";
        renderSession(res.session);
        if ($("filePathInput").value.trim()) {
          await openCurrentPackage();
        }
      } catch (err) {
        $("loginFeedback").textContent = "Sign in failed: " + err.message;
      }
    };

    $("subjectSelect").onchange = async (e) => {
      try {
        const res = await guiApi("/api/auth/subject", "POST", { subject_id: e.target.value });
        renderSession(res.session);
      } catch (err) {
        $("actionFeedback").textContent = "Subject switch error: " + err.message;
      }
    };

    $("signOutBtn").onclick = async () => {
      const res = await guiApi("/api/auth/logout", "POST", {});
      renderSession(res.session);
      $("prVerdict").replaceChildren();
      $("prOutputPre").hidden = true;
      $("prOutputPre").textContent = "";
      $("actionFeedback").textContent = "Signed out. Session credentials purged from memory.";
      if ($("filePathInput").value.trim()) {
        await openCurrentPackage();
      }
    };

    $("privateReadForm").onsubmit = async (e) => {
      e.preventDefault();
      $("prVerdict").innerHTML = '<div class="note">Contacting OMA unified private gateway…</div>';
      try {
        const res = await guiApi("/api/private/read", "POST", {
          server_url: $("prServerOverride").value.trim() || $("serverUrlInput").value.trim(),
          resource_type: $("prType").value,
          resource_id: $("prId").value.trim(),
          version: $("prVersion").value ? Number($("prVersion").value) : null,
          territory: $("prTerritory").value.trim() || "WORLDWIDE",
          periodo: $("prPeriodo").value.trim() || null,
          output_path: $("prOutput").value.trim() || null
        });
        renderPrivateResult(res);
      } catch (err) {
        renderPrivateResult(err.data || { authorized: false, status: "error", code: "GUI_ERROR", error: err.message });
      }
    };

    refreshState();
  </script>
</body>
</html>
"""


class ZavPlayerGuiController:
    """In-memory state controller for the local ZAV Player desktop GUI."""

    def __init__(
        self,
        storage_dir: Path,
        keys_path: Path,
        default_server_url: str = "",
        initial_file: Optional[Path] = None,
    ):
        self.storage_dir = Path(storage_dir).resolve()
        self.keys_path = Path(keys_path).resolve()
        self.default_server_url = (default_server_url or "").strip().rstrip("/")
        self.lock = threading.RLock()
        self.current_file_path: Optional[Path] = Path(initial_file).resolve() if initial_file else None
        self.current_package: Optional[Dict[str, Any]] = None
        # Credentials remain strictly in RAM and are NEVER written to disk.
        self._auth_token: Optional[str] = None
        self._user_id: Optional[str] = None
        self._is_global_admin: bool = False
        self._client_id: Optional[str] = None
        self._accessible_clients: List[str] = []
        self._representations: List[Dict[str, Any]] = []
        self._active_subject: Optional[str] = None

    def public_session_snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "authenticated": bool(self._auth_token),
                "user_id": self._user_id,
                "is_global_admin": self._is_global_admin,
                "client_id": self._client_id,
                "accessible_clients": list(self._accessible_clients),
                "representations": [
                    {
                        "soggetto_id": r.get("soggetto_id"),
                        "cliente_id": r.get("cliente_id"),
                        "access_scope": r.get("access_scope"),
                    }
                    for r in self._representations
                ],
                "active_subject": self._active_subject,
            }

    def public_state_snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "default_server_url": self.default_server_url,
                "storage_dir": str(self.storage_dir),
                "current_file_path": str(self.current_file_path) if self.current_file_path else None,
                "current_package": self.current_package,
                "session": self.public_session_snapshot(),
            }

    def _can_rollback(self, file_path: Optional[Path], pkg: Optional[Dict[str, Any]]) -> bool:
        if not file_path or not pkg or not pkg.get("package_id"):
            return False
        try:
            safe_id = hashlib.sha256(str(pkg["package_id"]).encode("utf-8")).hexdigest()
            pkg_dir = self.storage_dir / "package_state" / safe_id
            copy_dir = zp._copy_state_dir(pkg_dir, Path(file_path).resolve())
            state_path = copy_dir / "state.json"
            if not state_path.is_file():
                return False
            st = json.loads(state_path.read_text(encoding="utf-8"))
            hist = st.get("history") or []
            deltas = st.get("deltas") or []
            return len(hist) >= 2 or len(deltas) >= 1
        except Exception:
            return False

    def open_package(
        self,
        file_path: Path,
        server_url: Optional[str] = None,
        offline: bool = False,
    ) -> Dict[str, Any]:
        target = Path(file_path).expanduser().resolve()
        if not target.is_file():
            raise FileNotFoundError(f"Container file not found: {target}")
        with self.lock:
            eff_server = None if offline else ((server_url or self.default_server_url or "").strip().rstrip("/") or None)
            if eff_server:
                self.default_server_url = eff_server
            res = zp.open_or_update_package(
                target,
                self.keys_path,
                self.storage_dir,
                server_url=eff_server,
                offline=bool(offline),
                auth_token=self._auth_token,
                client_id=self._client_id,
                controlled_update_errors=True,
            )
            res = dict(res)
            res["rollback_available"] = self._can_rollback(target, res)
            self.current_file_path = target
            self.current_package = res
            return self.public_state_snapshot()

    def rollback_current(self, file_path: Optional[Path] = None) -> Dict[str, Any]:
        with self.lock:
            target = Path(file_path).expanduser().resolve() if file_path else self.current_file_path
            if not target or not target.is_file():
                raise FileNotFoundError("No valid ZAV container open for rollback.")
            rb = zp.rollback_package(target, self.storage_dir, keys_path=self.keys_path, controlled_errors=True)
            # Re-open offline after rollback to render exact rolled-back revision state cleanly
            reopened = zp.open_or_update_package(
                target,
                self.keys_path,
                self.storage_dir,
                server_url=None,
                offline=True,
                auth_token=self._auth_token,
                client_id=self._client_id,
                controlled_update_errors=True,
            )
            reopened = dict(reopened)
            reopened["rollback_available"] = self._can_rollback(target, reopened)
            self.current_file_path = target
            self.current_package = reopened
            snap = self.public_state_snapshot()
            snap["rollback"] = rb
            return snap

    def login(self, server_url: str, user_id: str, password: str, client_id: str = "") -> Dict[str, Any]:
        srv = (server_url or self.default_server_url or "").strip().rstrip("/")
        if not srv:
            raise ValueError("OMA Server URL is required to sign in.")
        req = urllib.request.Request(
            f"{srv}/api/auth/login",
            data=json.dumps({"user_id": user_id, "password": password}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as he:
            raw = he.read().decode("utf-8", errors="replace")
            try:
                msg = json.loads(raw).get("error") or f"HTTP {he.code}"
            except Exception:
                msg = f"HTTP {he.code}"
            raise PermissionError(msg)
        except Exception as exc:
            raise ConnectionError(f"OMA authentication service unreachable: {exc}")

        token = data.get("token")
        if not token:
            raise PermissionError("Authentication response missing session token.")

        reps: List[Dict[str, Any]] = []
        try:
            rreq = urllib.request.Request(
                f"{srv}/api/zav/identity/representations",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(rreq, timeout=15) as rresp:
                rdata = json.loads(rresp.read().decode("utf-8"))
                reps = rdata.get("representations") or []
        except Exception:
            reps = []

        acc = list(data.get("accessible_clients") or [])
        chosen_client = (client_id or "").strip() or (acc[0] if acc else (reps[0]["cliente_id"] if reps else None))
        chosen_subject = None
        if reps:
            matching = [r for r in reps if not chosen_client or r.get("cliente_id") == chosen_client]
            chosen_subject = (matching[0] if matching else reps[0]).get("soggetto_id")

        with self.lock:
            self.default_server_url = srv
            self._auth_token = token
            self._user_id = data.get("user_id") or user_id
            self._is_global_admin = bool(data.get("is_global_admin"))
            self._accessible_clients = acc
            self._representations = reps
            self._client_id = chosen_client
            self._active_subject = chosen_subject
            return self.public_state_snapshot()

    def set_subject(self, subject_id: str) -> Dict[str, Any]:
        with self.lock:
            for r in self._representations:
                if r.get("soggetto_id") == subject_id:
                    self._active_subject = subject_id
                    if r.get("cliente_id"):
                        self._client_id = r["cliente_id"]
                    break
            return self.public_state_snapshot()

    def logout(self) -> Dict[str, Any]:
        with self.lock:
            self._auth_token = None
            self._user_id = None
            self._is_global_admin = False
            self._client_id = None
            self._accessible_clients = []
            self._representations = []
            self._active_subject = None
            return self.public_state_snapshot()

    def private_read(
        self,
        resource_type: str,
        resource_id: str,
        server_url: Optional[str] = None,
        version: Optional[int] = None,
        territory: str = "WORLDWIDE",
        periodo: Optional[str] = None,
        domain: Optional[str] = None,
        output_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock:
            token = self._auth_token
            client_id = self._client_id or ""
            subject_id = self._active_subject
            srv = (server_url or self.default_server_url or "").strip().rstrip("/")
        if not token:
            return {
                "authorized": False,
                "status": "auth_required",
                "code": "AUTH_REQUIRED",
                "http_status": 401,
                "error": "Sign in to OMA before accessing private resources.",
                "resource_type": resource_type,
                "resource_id": resource_id,
            }
        if not srv:
            return {
                "authorized": False,
                "status": "configuration_error",
                "code": "MISSING_SERVER_URL",
                "error": "OMA Server URL is required.",
                "resource_type": resource_type,
                "resource_id": resource_id,
            }
        out_p = Path(output_path).expanduser() if output_path else None
        existed_before = bool(out_p and out_p.is_file())
        pre_sha = zp.hash_file_chunked(out_p) if existed_before else None
        res = zp.read_private_resource_online(
            server_url=srv,
            auth_token=token,
            client_id=client_id,
            resource_type=resource_type,
            resource_id=resource_id,
            version=version,
            territory=territory or "WORLDWIDE",
            periodo=periodo,
            domain=domain,
            subject_id=subject_id,
            output_file=out_p,
        )
        res = dict(res)
        if existed_before and not res.get("authorized") and out_p and out_p.is_file():
            res["existing_file_preserved"] = (zp.hash_file_chunked(out_p) == pre_sha)
        return res

    def resolve_safe_cover_bytes(self, idx: int) -> Tuple[int, Optional[bytes], str]:
        with self.lock:
            pkg = self.current_package
            if not pkg or pkg.get("artwork_revoked"):
                return 403, None, "Artwork revoked or unavailable"
            covers = pkg.get("active_covers") or []
            if idx < 0 or idx >= len(covers):
                return 404, None, "Cover index out of range"
            cov = covers[idx]
            if cov.get("revoked") or not cov.get("extracted_path"):
                return 403, None, "Cover revoked or not extracted"
            cov_path = Path(cov["extracted_path"]).resolve()
            try:
                cov_path.relative_to(self.storage_dir)
            except ValueError:
                return 403, None, "Cover path outside storage root"
            if not cov_path.is_file():
                return 404, None, "Cover file missing"
            return 200, cov_path.read_bytes(), "image/jpeg"


class ZavPlayerGuiServer:
    """Loopback-only HTTP server hosting the ZAV Desktop Player GUI."""

    def __init__(
        self,
        controller: ZavPlayerGuiController,
        host: str = "127.0.0.1",
        port: int = 0,
    ):
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("ZAV Player GUI must bind strictly to loopback (127.0.0.1).")
        self.controller = controller
        self.csrf_token = secrets.token_urlsafe(32)
        self._html_bytes = GUI_HTML.replace("__GUI_CSRF_TOKEN__", self.csrf_token).encode("utf-8")
        parent = self

        class GuiHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _send_json(self, data: Dict[str, Any], status: int = 200):
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _require_csrf(self) -> bool:
                tok = self.headers.get("X-ZAV-GUI-Token") or ""
                if not secrets.compare_digest(tok, parent.csrf_token):
                    self._send_json({"error": "Invalid GUI session token"}, 403)
                    return False
                return True

            def _read_json(self) -> Dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length > 64 * 1024 * 1024:
                    raise ValueError("Payload exceeds 64 MiB GUI upload limit")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                return json.loads(raw.decode("utf-8"))

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)
                if path in ("/", "/index.html"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(parent._html_bytes)))
                    self.end_headers()
                    self.wfile.write(parent._html_bytes)
                    return
                if path == "/api/state":
                    if not self._require_csrf():
                        return
                    self._send_json(parent.controller.public_state_snapshot(), 200)
                    return
                if path == "/api/cover":
                    try:
                        idx = int((qs.get("idx") or ["0"])[0])
                    except ValueError:
                        self._send_json({"error": "Invalid cover index"}, 400)
                        return
                    code, raw, ctype = parent.controller.resolve_safe_cover_bytes(idx)
                    if code != 200 or raw is None:
                        self._send_json({"error": ctype}, code)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self._send_json({"error": "Not found"}, 404)

            def do_POST(self):
                if not self._require_csrf():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                try:
                    payload = self._read_json()
                except Exception as exc:
                    self._send_json({"error": f"Invalid JSON payload: {exc}"}, 400)
                    return

                try:
                    if path == "/api/package/open":
                        fp = (payload.get("file_path") or "").strip()
                        if not fp:
                            self._send_json({"error": "file_path is required"}, 400)
                            return
                        snap = parent.controller.open_package(
                            Path(fp),
                            server_url=payload.get("server_url"),
                            offline=bool(payload.get("offline", False)),
                        )
                        self._send_json(snap, 200)
                        return
                    if path == "/api/package/upload":
                        import base64
                        raw_name = Path((payload.get("filename") or "uploaded.zav")).name
                        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)
                        if not safe_name.lower().endswith((".zav", ".zavlight", ".zavdelta", ".zip")):
                            safe_name += ".zav"
                        raw_bytes = base64.b64decode(payload.get("content_b64") or "", validate=True)
                        inbox = parent.controller.storage_dir / "gui_inbox"
                        inbox.mkdir(parents=True, exist_ok=True)
                        dest = inbox / safe_name
                        dest.write_bytes(raw_bytes)
                        snap = parent.controller.open_package(
                            dest,
                            server_url=payload.get("server_url"),
                            offline=bool(payload.get("offline", False)),
                        )
                        self._send_json(snap, 200)
                        return
                    if path == "/api/package/rollback":
                        fp = (payload.get("file_path") or "").strip()
                        snap = parent.controller.rollback_current(Path(fp) if fp else None)
                        self._send_json(snap, 200)
                        return
                    if path == "/api/auth/login":
                        snap = parent.controller.login(
                            server_url=payload.get("server_url") or "",
                            user_id=(payload.get("user_id") or "").strip(),
                            password=payload.get("password") or "",
                            client_id=payload.get("client_id") or "",
                        )
                        self._send_json(snap, 200)
                        return
                    if path == "/api/auth/subject":
                        snap = parent.controller.set_subject((payload.get("subject_id") or "").strip())
                        self._send_json(snap, 200)
                        return
                    if path == "/api/auth/logout":
                        snap = parent.controller.logout()
                        self._send_json(snap, 200)
                        return
                    if path == "/api/private/read":
                        res = parent.controller.private_read(
                            resource_type=(payload.get("resource_type") or "").strip(),
                            resource_id=(payload.get("resource_id") or "").strip(),
                            server_url=payload.get("server_url"),
                            version=payload.get("version"),
                            territory=payload.get("territory") or "WORLDWIDE",
                            periodo=payload.get("periodo"),
                            domain=payload.get("domain"),
                            output_path=payload.get("output_path"),
                        )
                        self._send_json(res, 200)
                        return
                    self._send_json({"error": "Not found"}, 404)
                except FileNotFoundError as fnf:
                    self._send_json({"error": str(fnf)}, 404)
                except PermissionError as pe:
                    self._send_json({"error": str(pe)}, 401)
                except ConnectionError as ce:
                    self._send_json({"error": str(ce)}, 503)
                except ValueError as ve:
                    self._send_json({"error": str(ve)}, 400)
                except Exception as exc:
                    self._send_json({"error": f"GUI operation failed: {exc}"}, 500)

        self._httpd = ThreadingHTTPServer((host, port), GuiHandler)
        self.host, self.port = self._httpd.server_address
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def start(self) -> str:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def serve_forever(self):
        try:
            self._httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()


def launch_gui(
    storage_dir: Path,
    keys_path: Path,
    default_server_url: str = "",
    initial_file: Optional[Path] = None,
    port: int = 0,
    open_browser: bool = True,
    offline: bool = False,
) -> int:
    ctrl = ZavPlayerGuiController(
        storage_dir=storage_dir,
        keys_path=keys_path,
        default_server_url=default_server_url,
        initial_file=initial_file,
    )
    if initial_file and Path(initial_file).is_file():
        ctrl.open_package(Path(initial_file), server_url=default_server_url, offline=offline)
    srv = ZavPlayerGuiServer(ctrl, host="127.0.0.1", port=port)
    print(json.dumps({"gui_url": srv.url, "storage_dir": str(storage_dir)}, sort_keys=True), flush=True)
    if open_browser:
        webbrowser.open(srv.url)
    srv.serve_forever()
    return 0
