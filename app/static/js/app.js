/* RClockMG Wizard */

function _safeStorageGet(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    return value == null ? fallback : value;
  } catch (_) {
    return fallback;
  }
}

function _safeStorageSet(key, value) {
  try { localStorage.setItem(key, value); } catch (_) {}
}

const state = {
  lang: _safeStorageGet('r-migrator-lang', 'fa') || 'fa',
  currentStep: 0,
  panels: [],
  subscriptionLabels: {},
  selectedPanel: null,
  sourceDb: null,
  targetDb: null,
  uploadId: null,
  uploadInfo: null,
  uploadBundleId: null,
  uploadMode: 'zip',
  uploadRequirements: null,
  bundleStatus: null,
  jobId: null,
  serverIp: '',
  detected: {},
  prereqData: null,
  systemCheck: null,
  uploadLimits: null,
  allowLargeUploadOverride: false,
};

function panelLatinName(panel) {
  if (panel?.id === '3x-ui') return '3X-UI';
  return panel?.name?.en || panel?.id || '';
}


function copyTextToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      resolve();
    } catch (e) {
      reject(e);
    } finally {
      document.body.removeChild(ta);
    }
  });
}

function dbDisplayName(db) {
  return DB_DISPLAY_NAMES[db] || db;
}

function fmtBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let size = value;
  let idx = 0;
  while (size >= 1024 && idx < units.length - 1) {
    size /= 1024;
    idx += 1;
  }
  const fixed = size >= 10 || idx === 0 ? 0 : 1;
  return `${size.toFixed(fixed)} ${units[idx]}`;
}

function resourceProfileLabel(profile) {
  if (profile === 'weak') return t('step2.resourceProfileWeak');
  if (profile === 'strong') return t('step2.resourceProfileStrong');
  return t('step2.resourceProfileNormal');
}

function resourceProfileTone(profile) {
  if (profile === 'weak') return 'warn';
  if (profile === 'strong') return 'ok';
  return 'neutral';
}

function resourceProfileHint(profile, limits) {
  const maxUpload = fmtBytes(limits?.max_upload_bytes);
  if (profile === 'weak') return fmtMsg(t('step2.resourceHintWeak'), { maxUpload });
  if (profile === 'strong') return fmtMsg(t('step2.resourceHintStrong'), { maxUpload });
  return fmtMsg(t('step2.resourceHintNormal'), { maxUpload });
}

function largeUploadOverrideEnabled() {
  return !!state.allowLargeUploadOverride;
}

function resourceProfileAction(profile, limits) {
  const maxUpload = fmtBytes(limits?.max_upload_bytes);
  if (profile === 'weak') return fmtMsg(t('step2.resourceActionWeak'), { maxUpload });
  if (profile === 'strong') return fmtMsg(t('step2.resourceActionStrong'), { maxUpload });
  return fmtMsg(t('step2.resourceActionNormal'), { maxUpload });
}

function renderResourceCardInto(card, kind) {
  if (!card) return;
  const resources = state.systemCheck?.resources;
  const limits = state.uploadLimits;
  if (!resources || !limits) {
    card.classList.add('hidden');
    card.innerHTML = '';
    return;
  }

  const profile = resources.profile || 'normal';
  const tone = resourceProfileTone(profile);
  card.classList.remove('tone-warn', 'tone-ok', 'tone-neutral');
  card.classList.add(`tone-${tone}`);

  const memory = resources.memory || {};
  const storage = resources.storage || {};
  const uploadDisk = storage.upload || {};
  const backupDisk = storage.backup || {};
  const loadRatio = Number.isFinite(resources.load_ratio_1m) ? resources.load_ratio_1m.toFixed(2) : '—';
  const cpuCount = resources.cpu_count || '—';
  const reasons = Array.isArray(resources.profile_reasons) ? resources.profile_reasons : [];
  const overrideEnabled = largeUploadOverrideEnabled();
  const overrideLimit = fmtBytes(limits.max_override_upload_bytes);
  const reasonList = reasons.length
    ? `<ul class="upload-resource-reasons-list">${reasons.map((r) => `<li>${t(`step2.resourceReason.${r}`)}</li>`).join('')}</ul>`
    : '';

  const overrideStatus = overrideEnabled
    ? t('step2.resourceOverrideEnabledNote')
    : t('step2.resourceOverrideDisabledNote');
  const checkboxId = `allowLargeUploadOverride-${kind}`;

  card.innerHTML = `
    <div class="upload-resource-head">
      <div>
        <h4>${t('step2.resourceTitle')}</h4>
        <p class="upload-resource-desc">${resourceProfileHint(profile, limits)}</p>
        <p class="upload-resource-action">${resourceProfileAction(profile, limits)}</p>
        ${reasonList}
      </div>
      <span class="upload-resource-badge tone-${tone}">${resourceProfileLabel(profile)}</span>
    </div>
    <details class="upload-resource-more"${state._resourceOpen ? ' open' : ''}><summary>${t('step2.resourceDetails')}</summary>
    <div class="upload-resource-grid">
      <div class="upload-resource-item">
        <span class="upload-resource-label">${t('step2.resourceRam')}</span>
        <strong>${fmtBytes(memory.available_bytes)}</strong>
        <small>${fmtMsg(t('step2.resourceRamDetail'), { total: fmtBytes(memory.total_bytes) })}</small>
      </div>
      <div class="upload-resource-item">
        <span class="upload-resource-label">${t('step2.resourceUploadDisk')}</span>
        <strong>${fmtBytes(uploadDisk.free_bytes)}</strong>
        <small>${uploadDisk.path || '—'}</small>
      </div>
      <div class="upload-resource-item">
        <span class="upload-resource-label">${t('step2.resourceBackupDisk')}</span>
        <strong>${fmtBytes(backupDisk.free_bytes)}</strong>
        <small>${backupDisk.path || '—'}</small>
      </div>
      <div class="upload-resource-item">
        <span class="upload-resource-label">${t('step2.resourceCpuLoad')}</span>
        <strong>${cpuCount} / ${loadRatio}</strong>
        <small>${t('step2.resourceCpuLoadDetail')}</small>
      </div>
      <div class="upload-resource-item">
        <span class="upload-resource-label">${t('step2.resourceUploadLimit')}</span>
        <strong>${overrideEnabled ? overrideLimit : fmtBytes(limits.max_upload_bytes)}</strong>
        <small>
          ${fmtMsg(t('step2.resourceExtractLimit'), { size: fmtBytes(limits.max_zip_total_bytes) })}
          <span class="upload-resource-override-status"> • ${overrideStatus}</span>
        </small>
      </div>
      <div class="upload-resource-item">
        <span class="upload-resource-label">${t('step2.resourceZipPolicy')}</span>
        <strong>${limits.max_zip_files?.toLocaleString?.() || limits.max_zip_files} / ${limits.max_zip_ratio}:1</strong>
        <small>${fmtMsg(t('step2.resourceZipPolicyDetail'), { size: fmtBytes(limits.max_zip_entry_bytes) })}</small>
      </div>
    </div>
    <div class="upload-resource-override toggle-row">
      <label class="ios-toggle" for="${checkboxId}">
        <input type="checkbox" id="${checkboxId}" role="switch" ${overrideEnabled ? 'checked' : ''}>
        <span class="ios-toggle-track"><span class="ios-toggle-thumb"></span></span>
      </label>
      <div class="toggle-text">
        <span class="toggle-label">${t('step2.resourceOverrideTitle')}</span>
        <span class="toggle-hint">${fmtMsg(t('step2.resourceOverrideHint'), { size: overrideLimit })}</span>
      </div>
    </div>
    </details>`;
  card.querySelector('details').addEventListener('toggle', (e) => { state._resourceOpen = e.target.open; });
  const checkbox = card.querySelector(`#${checkboxId}`);
  if (checkbox) {
    checkbox.addEventListener('change', () => {
      state.allowLargeUploadOverride = !!checkbox.checked;
      renderUploadResourceCard();
    });
  }

  card.classList.remove('hidden');
}

function renderUploadResourceCard() {
  renderResourceCardInto(document.getElementById('uploadResourceCard'), 'migrate');
  renderResourceCardInto(document.getElementById('restoreUploadResourceCard'), 'restore');
}

document.addEventListener('DOMContentLoaded', async () => {
  // Avoid leaking the one-time bootstrap token via history/Referer.
  try {
    const u = new URL(window.location.href);
    if (u.searchParams.has('token')) {
      u.searchParams.delete('token');
      const qs = u.searchParams.toString();
      history.replaceState({}, '', u.pathname + (qs ? '?' + qs : '') + u.hash);
    }
  } catch (_) {}

  // Paint UI text immediately — never wait on /api/* before i18n (mobile often
  // looks "empty" until a refresh when the first system-check is slow).
  setLang(state.lang);
  bindAppModal();
  bindHomeDrop();
  const drag = document.getElementById('uploadDragText');
  const sel = document.getElementById('uploadSelectText');
  if (drag) drag.textContent = t('step2.uploadDrag');
  if (sel) sel.textContent = t('step2.uploadSelect');
  const footerGithub = document.getElementById('footerGithubLabel');
  if (footerGithub) footerGithub.textContent = t('footer.star');
  if (typeof applySocialI18n === 'function') applySocialI18n();
  const statusMsg = document.getElementById('statusMsg');
  if (statusMsg) statusMsg.textContent = t('step5.preparing');
  setupUpload();
  updateStepButtons();
  showPhase('welcome');

  await loadInfo();
  if (!state.systemCheck) await loadSystemCheck();
  // Re-apply after API data arrives (IP, version, checks)
  setLang(state.lang);
  updateStepButtons();
  if (state.phase !== 'migrate') showPhase(state.phase);
  if (!openLinkedBackup()) resumeLastJob();
});

async function fetchJson(url, opts = {}, { retries = 2, timeoutMs = 20000 } = {}) {
  let lastErr;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
    try {
      const res = await fetch(url, { ...opts, signal: ctrl?.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await parseResponseJson(res);
    } catch (e) {
      lastErr = e;
      if (attempt < retries) await new Promise(r => setTimeout(r, 400 * (attempt + 1)));
    } finally {
      if (timer) clearTimeout(timer);
    }
  }
  throw lastErr || new Error('fetch failed');
}

/** Parse JSON body safely — empty/truncated responses become a clear Error. */
async function parseResponseJson(res) {
  const text = await res.text();
  if (!text || !String(text).trim()) {
    throw new Error(
      `Empty response from server (HTTP ${res.status}). `
      + 'Migration was not started — check r-migrator is running, then retry once. '
      + `/ پاسخ خالی از سرور (HTTP ${res.status}). مهاجرت شروع نشده؛ سرویس را چک کنید و فقط یک‌بار دوباره بزنید.`,
    );
  }
  try {
    return JSON.parse(text);
  } catch (e) {
    const snippet = String(text).replace(/\s+/g, ' ').slice(0, 160);
    throw new Error(
      `Invalid JSON from server (HTTP ${res.status}): ${snippet}`,
    );
  }
}

function applySystemCheck(sys) {
  if (!sys) return;
  state.systemCheck = sys;
  state.detected = {
    ...state.detected,
    rebecca: sys.rebecca,
    rebecca_db: sys.rebecca_db,
  };
  if (typeof updateWelcomeRStatus === 'function') updateWelcomeRStatus();
  renderUploadResourceCard();
}

async function loadInfo() {
  try {
    const data = await fetchJson('/api/info');
    state.panels = data.panels;
    state.subscriptionLabels = data.subscription_labels || {};
    state.serverIp = data.server_ip;
    if (data.version) {
      const verEl = document.getElementById('appVersion');
      if (verEl) verEl.textContent = `v${data.version}`;
    }
    if (data.upload_limits) state.uploadLimits = data.upload_limits;
    if (data.rebecca_install_guide) state.installGuide = data.rebecca_install_guide;
    if (data.system) applySystemCheck(data.system);
    if (data.panel_access) state.panelAccess = data.panel_access;
    state.installedPanels = data.installed_panels || [];
    state.activeJob = data.active_job || null;
    state.incompleteOperation = data.incomplete_operation || null;
    refreshHome();
    renderUploadResourceCard();
  } catch (e) {
    console.error(e);
  }
}

async function loadSystemCheck() {
  try {
    const data = await fetchJson('/api/system-check', {}, { retries: 2, timeoutMs: 45000 });
    applySystemCheck(data);
    if (state.currentStep === 3) renderDetectedTargetDb();
    updateStepButtons();
  } catch (e) {
    console.error(e);
  }
}

function showStepBlock(step, msg) {
  const el = document.getElementById(`step${step}Block`);
  if (!el) return;
  if (msg) {
    el.textContent = msg;
    el.classList.remove('hidden');
  } else {
    el.textContent = '';
    el.classList.add('hidden');
  }
}


function canProceedStep1() {
  if (!state.selectedPanel) return t('block.noPanel');
  if (!state.prereqData?.ok) return t('block.prereqFailed');
  return null;
}

function canProceedStep2() {
  if (!uploadSatisfied()) return (state.uploadMode !== 'separate' && bundleZipProblem()) || t('block.uploadsIncomplete');
  state.sourceDb = detectSourceDb();
  return state.sourceDb ? null : t('block.detectSourceDb');
}

/** Engine of the uploaded database, else of the panel that runs on this server. */
function detectSourceDb() {
  const analysis = state.bundleStatus?.analysis || state.uploadInfo?.analysis;
  return analysis?.detected_source_db
    || (state.installedPanels || []).find((p) => p.id === state.selectedPanel?.id)?.engine
    || null;
}

function needsRebeccaInstall() {
  return !state.detected?.rebecca;
}

function uploadSatisfied() {
  const reqs = state.uploadRequirements;
  if (!reqs || reqs.upload_mode === 'none') return true;
  if (reqs.upload_mode === 'optional' && !state.uploadBundleId) return true;
  return !!state.bundleStatus?.complete;
}

function canProceedStep3() {
  const db = getDetectedTargetDb();
  if (!db) return t('block.noTargetDbDetected');
  state.targetDb = db;
  if (needsRebeccaInstall()) return t('block.rebeccaMissing');
  return null;
}

function getDetectedTargetDb() {
  return state.systemCheck?.rebecca_db
    || state.detected?.rebecca_db
    || null;
}

function renderDetectedTargetDb() {
  const card = document.getElementById('detectedTargetDb');
  if (!card) return;

  const db = getDetectedTargetDb();
  const s = t('step3.detected');

  if (!db) {
    card.classList.add('hidden');
    card.innerHTML = '';
    return;
  }

  state.targetDb = db;
  card.innerHTML = `
    <h3>${s.title}</h3>
    <div class="detected-db-type">${dbDisplayName(db)}</div>
    <p class="check-detail">${s.auto}</p>
  `;
  card.classList.remove('hidden');
}

function updateStepButtons() {
  try {
    const b1 = document.getElementById('btnStep1');
    const b2 = document.getElementById('btnStep2');
    const b3 = document.getElementById('btnStep3');
    const b4 = document.getElementById('btnStep4');
    if (b1) b1.disabled = !!canProceedStep1();
    if (b2) b2.disabled = !!canProceedStep2();
    if (b3) b3.disabled = !!canProceedStep3();
    if (b4) b4.disabled = !!state._migrateStarting;
    if (state.phase === 'migrate' || state.currentStep >= 1) {
      if (state.currentStep === 1) showStepBlock(1, canProceedStep1());
      if (state.currentStep === 2) showStepBlock(2, canProceedStep2());
      if (state.currentStep === 3) showStepBlock(3, canProceedStep3());
    }
  } catch (e) {
    console.error('updateStepButtons failed:', e);
  }
}

async function goStep(n, opts = {}) {
  state.phase = 'migrate';
  const force = !!(opts && opts.force);
  // Gate forward navigation — but NEVER re-validate when opening the result
  // step (6). Post-migrate .env/DB state often fails validate-migration and
  // previously trapped the UI on step 5 at 100% "Migration completed".
  if (!force && n > state.currentStep && n < 6) {
    let block = null;
    if (n >= 2) block = canProceedStep1();
    if (!block && n >= 3) block = canProceedStep2();
    if (!block && n >= 4) block = canProceedStep2() || canProceedStep3();
    if (!block && n === 5) {
      const v = await validateMigrationRequest();
      if (!v.ok) block = tr(v.errors[0], state.lang) || t('block.validationFailed');
    }
    if (block) {
      showStepBlock(state.currentStep, block);
      updateStepButtons();
      return false;
    }
  }

  if (n === 1) renderPanels();
  if (n === 2) { renderDetectedSource(); renderUploadSection(); }
  if (n === 3) renderTargetDbs();
  if (n === 4) renderSummary();

  state.currentStep = n;
  document.querySelectorAll('main.main > .panel').forEach(p => p.classList.remove('active'));
  const panel = document.getElementById(`step${n}`);
  if (panel) panel.classList.add('active');
  if (typeof renderFlowSteps === 'function') renderFlowSteps();
  showStepBlock(n, null);
  updateStepButtons();
  return true;
}

async function validateMigrationRequest() {
  const body = buildMigrationBody();
  try {
    const res = await fetch('/api/validate-migration', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await parseResponseJson(res);
    if (!res.ok) {
      return {
        ok: false,
        errors: data?.detail?.errors || data?.errors || [
          { en: data?.detail || `HTTP ${res.status}`, fa: data?.detail || `HTTP ${res.status}`, ru: data?.detail || `HTTP ${res.status}` },
        ],
      };
    }
    return data;
  } catch (e) {
    return { ok: false, errors: [{ en: e.message, fa: e.message, ru: e.message }] };
  }
}

/** Old links of this panel are kept through r-redirect. */
function usesRedirect() {
  return state.selectedPanel?.subscription_mode === 'redirect';
}

function buildMigrationBody() {
  const installRedirect = document.getElementById('installRedirect')?.checked ?? true;
  const body = {
    source_panel: state.selectedPanel?.id,
    source_db: state.sourceDb,
    upload_id: state.uploadId,
    upload_bundle_id: state.uploadBundleId,
    install_redirect: installRedirect,
  };
  if (installRedirect && usesRedirect()) {
    // Only what the person typed: the server knows the panel's own address, port and scheme better.
    const typed = (id) => {
      const el = document.getElementById(id);
      return el?.dataset.userEdited === '1' ? el.value.trim() : '';
    };
    const portRaw = typed('redirectPort');
    const domain = typed('redirectDomain') || (portRaw && document.getElementById('redirectDomain').value.trim()) || '';
    const panelDomain = document.getElementById('panelDomain')?.value?.trim() || '';
    const port = portRaw ? parseInt(portRaw, 10) : null;
    body.redirect_domain = domain || null;
    body.redirect_port = Number.isFinite(port) ? port : null;
    body.panel_domain = panelDomain || null;
    body.enable_certbot = document.getElementById('enableCertbot')?.checked ?? false;
  }
  return body;
}

function syncRedirectFormUi() {
  const box = document.getElementById('redirectOption');
  const adv = document.getElementById('redirectAdvanced');
  const on = document.getElementById('installRedirect')?.checked ?? true;
  const panelOk = usesRedirect();
  if (box) box.classList.toggle('hidden', !panelOk);
  if (adv) adv.classList.toggle('hidden', !on || !panelOk);
  const warn = document.getElementById('certbotPrereqWarn');
  const certOn = document.getElementById('enableCertbot')?.checked ?? false;
  if (warn) {
    if (certOn && on && panelOk) {
      warn.classList.remove('hidden');
      warn.innerHTML = `
        <h4>${t('step4.certbotPrereqTitle')}</h4>
        <ul>
          <li>${t('step4.certbotPrereqDns')}</li>
          <li>${t('step4.certbotPrereqPort')}</li>
          <li>${t('step4.certbotPrereqFailSoft')}</li>
        </ul>`;
    } else {
      warn.classList.add('hidden');
      warn.innerHTML = '';
    }
  }
}

async function loadRedirectDefaults() {
  const domainEl = document.getElementById('redirectDomain');
  const portEl = document.getElementById('redirectPort');
  if (!domainEl || !portEl) return;
  // Keep user edits if they already typed something this session.
  if (domainEl.dataset.userEdited === '1' || portEl.dataset.userEdited === '1') {
    syncRedirectFormUi();
    return;
  }
  try {
    const res = await fetch('/api/redirect-defaults');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (domainEl && !domainEl.value) domainEl.value = data.domain || '';
    if (portEl && !portEl.value) portEl.value = String(data.port || 8000);
    const hint = document.getElementById('redirectDefaultHint');
    if (hint && data.base) {
      hint.textContent = `${t('step4.redirectDefaultHint')} (${data.base})`;
    }
  } catch (_) {
    if (portEl && !portEl.value) portEl.value = '8000';
  }
  syncRedirectFormUi();
}

function bindRedirectFormOnce() {
  if (state._redirectFormBound) return;
  state._redirectFormBound = true;
  const install = document.getElementById('installRedirect');
  const cert = document.getElementById('enableCertbot');
  const domainEl = document.getElementById('redirectDomain');
  const portEl = document.getElementById('redirectPort');
  install?.addEventListener('change', () => syncRedirectFormUi());
  cert?.addEventListener('change', () => syncRedirectFormUi());
  domainEl?.addEventListener('input', () => { domainEl.dataset.userEdited = '1'; });
  portEl?.addEventListener('input', () => { portEl.dataset.userEdited = '1'; });
}


function renderPanels() {
  const grid = document.getElementById('panelGrid');
  const lang = state.lang;
  grid.innerHTML = state.panels.map(p => {
    const disabled = p.enabled === false || p.coming_soon;
    const badge = disabled
      ? `<span class="support-badge support-soon">${t('support.comingSoon')}</span>`
      : `<span class="support-badge support-${p.support_level}">${t(`support.${p.support_level}`) || p.support_level}</span>`;
    const subText = disabled
      ? t('support.comingSoon')
      : (t(`sub.${p.subscription_mode}`) || p.subscription_mode);
    const subClass = disabled
      ? 'sub-soon'
      : (p.subscription_mode === 'changed' ? 'sub-no' : 'sub-yes');
    const click = disabled ? '' : `onclick="selectPanel('${p.id}')"`;
    return `
      <div class="panel-card${disabled ? ' panel-card-disabled' : ''}" data-id="${p.id}" ${click}
           aria-disabled="${disabled ? 'true' : 'false'}">
        <div class="panel-card-top">
          <h3>${panelLatinName(p)}</h3>
          ${badge}
        </div>
        <p class="panel-caption">${tr(p.description, lang)}</p>
        <div class="panel-card-footer sub-preserve ${subClass}">${subText}</div>
      </div>`;
  }).join('');
}

async function selectPanel(id) {
  const panelMeta = state.panels.find(p => p.id === id);
  if (!panelMeta || panelMeta.enabled === false || panelMeta.coming_soon) return;

  state.selectedPanel = panelMeta;
  document.querySelectorAll('.panel-card').forEach(c => {
    c.classList.toggle('selected', c.dataset.id === id);
  });

  const panel = state.selectedPanel;
  const lang = state.lang;

  const notesEl = document.getElementById('panelInstallNotes');
  if (panel.prerequisites?.install_notes) {
    notesEl.classList.remove('hidden');
    notesEl.innerHTML = `<strong class="status-inline">${icon('list')} <span>${t('step1.prereqTitle')}</span></strong><p style="margin-top:8px;font-size:0.9rem">${tr(panel.prerequisites.install_notes, lang)}</p>`;
  } else notesEl.classList.add('hidden');

  const warnEl = document.getElementById('panelWarnings');
  const warnings = tr(panel.warnings, lang);
  if (Array.isArray(warnings) && warnings.length) {
    warnEl.classList.remove('hidden');
    warnEl.innerHTML = warnings.map(w => `<p class="warn-line">${statusIcon('warn')}<span>${w}</span></p>`).join('');
  } else warnEl.classList.add('hidden');

  await renderPanelPrereqs(id);
}

async function renderPanelPrereqs(id) {
  const prereqEl = document.getElementById('panelPrereqs');
  prereqEl.classList.remove('hidden');
  prereqEl.innerHTML = '<div style="text-align:center;padding:12px;color:var(--text-dim)">...</div>';

  try {
    const res = await fetch(`/api/prerequisites/${id}`);
    const data = await res.json();
    state.prereqData = data;
    state.detected = data.detected || {};
    const lang = state.lang;

    prereqEl.innerHTML = data.checks.map(c => `
      <div class="check-item">
        <span class="check-icon">${statusIcon(c.ok ? 'ok' : (c.optional ? 'warn' : false))}</span>
        <div>
          <div>${tr(c.label, lang)}</div>
          <div class="check-detail">${tr(c.detail, lang)}</div>
        </div>
      </div>`).join('');

    if (!data.ok) {
      prereqEl.innerHTML += `<div class="info-box" style="margin-top:12px"><span class="status-inline">${icon('info')} <span>${t('step1.uploadHint')}</span></span></div>`;
    }

    document.getElementById('btnStep1').disabled = !!canProceedStep1();
    updateStepButtons();
  } catch (e) {
    prereqEl.innerHTML = `<div class="check-item"><span class="check-icon">${statusIcon(false)}</span><div>Error</div></div>`;
  }
}

function renderDetectedSource() {
  const db = detectSourceDb();
  document.getElementById('marzbanDetectedDbLabel').textContent = t('step2.detectedLabel');
  const value = document.getElementById('marzbanDetectedDbValue');
  value.textContent = db ? dbDisplayName(db) : '—';
  value.classList.toggle('pending', !db);
  document.getElementById('marzbanDetectedDbHint').textContent = t(db ? 'step2.detectedOk' : 'step2.detectedWait');
  if (db) state.sourceDb = db;
}

async function renderTargetDbs() {
  const panel = state.selectedPanel;
  if (!panel || !state.sourceDb) return goStep(2);

  renderDetectedTargetDb();

  const needsR = needsRebeccaInstall();
  const installSection = document.getElementById('installRSection');
  installSection?.classList.toggle('hidden', !needsR);
  if (needsR) {
    const title = document.getElementById('installRMissingTitle');
    const desc = document.getElementById('installRMissingDesc');
    const goBtn = document.getElementById('btnGoInstallTab');
    if (title) title.textContent = t('step3.rMissing');
    if (desc) desc.textContent = t('step3.rMissingDesc');
    if (goBtn) goBtn.textContent = t('needR.goInstall');
  }

  updateStepButtons();
}



async function recheckRebecca() {
  const btn = document.getElementById('btnRecheckR');
  if (btn) btn.disabled = true;
  await loadSystemCheck();
  if (state.selectedPanel) {
    await renderPanelPrereqs(state.selectedPanel.id);
  }
  if (state.currentStep === 3) {
    await renderTargetDbs();
  } else {
    updateStepButtons();
  }
  if (btn) btn.disabled = false;
}

function renderSummary() {
  const panel = state.selectedPanel;
  const lang = state.lang;
  const s = t('step4.summary');

  const analysis = state.bundleStatus?.analysis || state.uploadInfo?.analysis;
  const users = analysis?.database?.users;
  const file = state.uploadInfo?.filename;
  const origin = state.uploadId || state.uploadBundleId
    ? (file || (state.bundleStatus?.mode === 'separate' ? t('upload.separateFiles') : t('upload.fullZip')))
    : s.server;
  const badge = panel.support_level === 'experimental'
    ? ` <span class="support-badge support-experimental">${t('support.experimental')}</span>` : '';
  const rows = [
    [s.source, `${panelLatinName(panel)}${badge}`],
    [s.sourceDb, dbDisplayName(state.sourceDb) || '—'],
    [s.users, users != null ? Number(users).toLocaleString() : ''],
    [s.targetDb, `Rebecca · ${dbDisplayName(state.targetDb) || '—'}`],
    [s.links, t(`sub.${panel.subscription_mode}`)],
    [s.backup, `<span dir="auto">${escapeHtmlApp(origin)}</span>`],
  ];
  document.getElementById('migrationSummary').innerHTML = rows
    .filter(([, value]) => value)
    .map(([label, value]) => `<div class="summary-row"><span class="summary-label">${label}</span><span>${value}</span></div>`)
    .join('');

  document.getElementById('btnStep4Manual')?.classList.toggle('hidden', !state.smart);
  bindRedirectFormOnce();
  loadRedirectDefaults();

  document.getElementById('installRedirectLabel').textContent = t('step4.redirect');
  document.getElementById('installRedirectHint').textContent = t('step4.redirectHint');
  syncRedirectFormUi();

  const warnEl = document.getElementById('finalWarnings');
  // The first two ask to install Rebecca and to upload; here both are done.
  const warnings = (tr(panel.warnings, lang) || []).slice(2);
  if (warnings.length) {
    warnEl.innerHTML = warnings.map(w => `<p class="warn-line">${statusIcon('warn')}<span>${w}</span></p>`).join('');
    warnEl.classList.remove('hidden');
  } else warnEl.classList.add('hidden');
}

async function startMigration() {
  const btn = document.getElementById('btnStep4');
  if (state._migrateStarting) return;
  state._migrateStarting = true;
  if (btn) btn.disabled = true;

  try {
    const v = await validateMigrationRequest();
    if (!v.ok) {
      showStepBlock(4, tr(v.errors[0], state.lang) || t('block.validationFailed'));
      return;
    }

    await goStep(5, { force: true });
    const terminal = document.getElementById('logTerminal');
    terminal.textContent = '';

    const body = buildMigrationBody();

    const res = await fetch('/api/migrate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    let data;
    try {
      data = await parseResponseJson(res);
    } catch (e) {
      // Still on step 5 — show clear message; job was not started without job_id
      showError(e.message);
      return;
    }
    if (!res.ok) {
      const d = data?.detail;
      let msg;
      if (d?.errors?.[0]) msg = tr(d.errors[0], state.lang);
      else if (d && typeof d === 'object' && (d.fa || d.en)) msg = tr(d, state.lang) || d.en || d.fa;
      else if (typeof d === 'string') msg = d;
      else msg = res.statusText;
      showError(typeof msg === 'string' ? msg : JSON.stringify(msg));
      return;
    }
    watchMigration(data.job_id);
  } catch (e) {
    showError(e.message);
  } finally {
    state._migrateStarting = false;
    // Re-enable only if we never left confirmation (validation failed)
    if (btn && state.currentStep === 4) btn.disabled = false;
  }
}

/** Same data, same choices: only the confirmation is shown again. */
function retryMigration() {
  if (state.selectedPanel && state.sourceDb && state.targetDb) goStep(4, { force: true });
  else showPhase('welcome');
}

// Interactive question from the running job (e.g. which backup DB to restore).
function maybePromptJobChoice(jobId, pc, base = '/api/migrate') {
  if (!pc || !pc.key || state._choiceShown === `${jobId}:${pc.key}`) return;
  state._choiceShown = `${jobId}:${pc.key}`;
  const lang = state.lang || 'fa';
  const pick = (o) => (o && (o[lang] || o.en || o.fa)) || '';
  const overlay = document.createElement('div');
  overlay.style.cssText = 'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.65);display:flex;align-items:center;justify-content:center;padding:16px';
  const box = document.createElement('div');
  box.dir = lang === 'fa' ? 'rtl' : 'ltr';
  box.style.cssText = 'max-width:460px;width:100%;background:var(--surface);border:1px solid var(--line-strong);border-radius:var(--radius);padding:20px;color:var(--fg);box-shadow:var(--pop-shadow);font-family:inherit';
  const h = document.createElement('div');
  h.textContent = pick(pc.title);
  h.style.cssText = 'font-weight:700;margin-bottom:14px;line-height:1.7';
  box.appendChild(h);
  (pc.options || []).forEach((o) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = pick(o.label) || o.value;
    b.style.cssText = 'display:block;width:100%;margin:8px 0;padding:12px;border-radius:var(--inner-radius);border:1.5px solid var(--brand-line);background:var(--brand-soft);color:var(--brand-fg);font-family:inherit;font-weight:600;font-size:15px;cursor:pointer';
    b.onclick = async () => {
      box.querySelectorAll('button').forEach((x) => { x.disabled = true; });
      try {
        await fetch(`${base}/${jobId}/choice`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: pc.key, value: o.value }),
        });
      } catch (e) { /* job falls back to default on timeout */ }
      overlay.remove();
    };
    box.appendChild(b);
  });
  overlay.appendChild(box);
  document.body.appendChild(overlay);
}

function transferTableLabel(tableId) {
  const key = `step6.transferTables.${tableId}`;
  const lbl = t(key);
  return lbl !== key ? lbl : tableId;
}

function fmtMsg(template, vars) {
  let s = template;
  Object.entries(vars).forEach(([k, v]) => {
    s = s.replace(new RegExp(`\\{${k}\\}`, 'g'), String(v));
  });
  return s;
}

async function showSuccess(result) {
  await goStep(6, { force: true });
  document.getElementById('resultSuccess').classList.remove('hidden');
  document.getElementById('resultError').classList.add('hidden');
  document.querySelector('#resultSuccess h2').textContent = t('step6.success');

  const panelUrl = result?.panel_url || state.panelAccess?.login_url || '#';
  document.getElementById('panelLink').href = panelUrl;

  const mode = result?.subscription_mode || state.selectedPanel?.subscription_mode;
  // Redirect mode only claims "old links work" when r-redirect actually installed.
  let msgKey = 'successChanged';
  if (mode === 'native') {
    msgKey = 'successLinks';
  } else if (mode === 'redirect' && result?.redirect_installed !== false) {
    msgKey = result.redirect_selftest?.ok && !result.panel_local_only ? 'successRedirect' : 'successRedirectCheck';
  }
  document.getElementById('resultMessage').textContent = t(`step6.${msgKey}`);

  if (typeof renderTransferSummaryGrid === 'function') {
    const enriched = { ...(result || {}) };
    renderTransferSummaryGrid(
      document.getElementById('migrateTransferGrid'),
      document.getElementById('migrateTransferTitle'),
      document.getElementById('migrateTransferSection'),
      enriched,
      'step6.transferTitle',
    );
  }

  const tipsEl = document.getElementById('resultPostSuccessTips');
  if (tipsEl) {
    const tips = result?.old_panel_stopped ? []
      : [`<p class="warn-line">${statusIcon('warn')}<span>${t('step6.disableOldPanelTip')}</span></p>`];
    if (Number(result?.attempts || 1) > 1) tips.push(`<p class="info-note">${statusIcon('ok')}<span>${t('job.repaired')}</span></p>`);
    tipsEl.innerHTML = tips.join('');
    tipsEl.classList.remove('hidden');
  }

  let details = '';
  const warnings = result?.warnings;
  if (warnings) {
    const w = tr(warnings, state.lang);
    if (Array.isArray(w) && w.length) {
      details += '<ul>' + w.map(x => `<li class="warn-line">${statusIcon('warn')}<span>${escapeHtmlApp(x)}</span></li>`).join('') + '</ul>';
    }
  }
  if (result?.redirect_installed) {
    details += `<p class="status-inline">${statusIcon('ok')} <span>${t('step6.redirectInstalled')}</span></p>`;
  }
  const selftestLines = tr(result?.redirect_selftest?.summary, state.lang);
  if (Array.isArray(selftestLines) && selftestLines.length) {
    const okIcon = statusIcon(result?.redirect_selftest?.ok ? 'ok' : 'warn');
    details += selftestLines
      .map((x) => `<p class="status-inline">${okIcon} <span>${escapeHtmlApp(x)}</span></p>`)
      .join('');
  }
  if (result?.certbot_ok) {
    details += `<p class="status-inline">${statusIcon('ok')} <span>${t('step6.certbotOk')}</span></p>`;
  } else if (result?.certbot_attempted) {
    details += `<p class="warn-line">${statusIcon('warn')}<span>${t('step6.certbotFailed')}</span></p>`;
    const guide = result?.certbot_manual_guide;
    const lines = tr(guide, state.lang);
    if (Array.isArray(lines) && lines.length) {
      details += `<h4 class="post-migrate-title">${t('step6.certbotManualTitle')}</h4><ul>`
        + lines.map(x => `<li>${x}</li>`).join('')
        + '</ul>';
    }
  }
  document.getElementById('resultDetails').innerHTML = details;
  renderRedirectVerifyBox(result);
}

function renderRedirectVerifyBox(result) {
  const box = document.getElementById('redirectVerifyBox');
  if (!box) return;
  // Links that passed the test need no commands to test them.
  const show = !!result?.redirect_installed && !result?.redirect_selftest?.ok;
  if (!show) {
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  const redirPort = result?.redirect_port || 2096;
  const redirPath = String(result?.redirect_path || 'sub').replace(/^\/+|\/+$/g, '') || 'sub';
  const sampleOld = String(result?.redirect_sample_old || '').trim();
  const probePath = sampleOld || `/${redirPath}/…`;
  const extraPorts = Array.isArray(result?.redirect_extra_ports)
    ? result.redirect_extra_ports.filter((p) => Number(p) && Number(p) !== Number(redirPort))
    : [];
  const cmds = [
    'systemctl status r-redirect --no-pager',
    `curl -kI https://127.0.0.1:${redirPort}/healthz`,
    `curl -I http://127.0.0.1:${redirPort}/healthz`,
    `curl -kI https://127.0.0.1:${redirPort}${probePath.startsWith('/') ? probePath : '/' + probePath}`,
  ];
  if (extraPorts.length) {
    cmds.push(`# also listening on: ${extraPorts.join(', ')}`);
  }
  const cmdText = cmds.join('\n');
  box.classList.remove('hidden');
  box.innerHTML = `
    <h3 class="post-migrate-title">${t('step6.redirectVerifyTitle')}</h3>
    <p class="desc-sm">${t('step6.redirectVerifyHint')}</p>
    <div class="install-cmd-box"><code id="redirectVerifyCmds">${escapeHtmlApp(cmdText)}</code></div>
    <button type="button" class="btn btn-copy redirect-verify-copy" id="btnCopyRedirectVerify">${t('step6.redirectVerifyCopyAll')}</button>`;
  document.getElementById('btnCopyRedirectVerify')?.addEventListener('click', () => {
    if (typeof copyText === 'function') copyText('redirectVerifyCmds');
    else copyTextToClipboard(cmdText);
  });
}

async function showError(msg, logs, result) {
  await goStep(6, { force: true });
  renderRollback('errorRollback', result);
  document.getElementById('resultError').classList.remove('hidden');
  document.getElementById('resultSuccess').classList.add('hidden');
  document.getElementById('errorMessage').textContent = msg;
  document.getElementById('errorLog').textContent = logs || '';
  const tipsEl = document.getElementById('resultPostSuccessTips');
  if (tipsEl) {
    tipsEl.classList.add('hidden');
    tipsEl.innerHTML = '';
  }
}

function setupUpload() {
  document.getElementById('uploadModeZip')?.addEventListener('click', () => setUploadMode('zip'));
  document.getElementById('uploadModeSeparate')?.addEventListener('click', () => setUploadMode('separate'));

  bindZipUploadZone();
}

/** POST FormData with real upload % (fetch cannot report upload progress). */
function uploadFormWithProgress(url, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    xhr.upload.onprogress = (e) => {
      if (!onProgress) return;
      if (e.lengthComputable && e.total > 0) {
        onProgress(Math.min(99, Math.round((e.loaded / e.total) * 100)));
      } else {
        onProgress(null);
      }
    };
    xhr.onload = () => {
      let data = null;
      try {
        data = JSON.parse(xhr.responseText || 'null');
      } catch (_) {
        data = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        resolve(data || {});
        return;
      }
      let detail = (data && (data.detail || data.message)) || xhr.statusText || 'upload failed';
      if (Array.isArray(detail)) detail = detail.map((x) => x.msg || JSON.stringify(x)).join('; ');
      reject(new Error(typeof detail === 'string' ? detail : JSON.stringify(detail)));
    };
    xhr.onerror = () => reject(new Error(t('uploadErr') || 'Network error'));
    xhr.send(formData);
  });
}

function escapeHtmlApp(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function renderUploadSuccessHtml({ ok = true, message, fileName = '', replaceId }) {
  const tone = ok ? 'ok' : 'warn';
  const file = fileName
    ? `<span class="upload-status-file">(${escapeHtmlApp(fileName)})</span>`
    : '';
  const replace = replaceId
    ? `<button type="button" class="link upload-replace-btn" id="${replaceId}">${t('uploadReplace')}</button>`
    : '';
  return `<span class="status-inline">${statusIcon(tone)}<span class="upload-status-msg">${message}</span></span>${file}${replace}`;
}

function applyUploadSuccessStatus(statusEl, opts) {
  if (!statusEl) return;
  statusEl.classList.remove('hidden', 'is-warn', 'is-error', 'is-ok');
  if (opts.error) statusEl.classList.add('is-error');
  else if (opts.ok) statusEl.classList.add('is-ok');
  else statusEl.classList.add('is-warn');
  statusEl.style.background = '';
  statusEl.style.color = '';
  statusEl.innerHTML = renderUploadSuccessHtml(opts);
  if (opts.replaceId && opts.onReplace) {
    const btn = document.getElementById(opts.replaceId);
    if (btn) btn.onclick = (e) => { e.preventDefault(); opts.onReplace(); };
  }
}

function setUploadProgressUi(ids, { phase, pct = 0, message = '', fileName = '' } = {}) {
  const zone = document.getElementById(ids.zone);
  const panel = document.getElementById(ids.panel);
  const fill = document.getElementById(ids.fill);
  const pctEl = document.getElementById(ids.pct);
  const msgEl = document.getElementById(ids.msg);
  const status = document.getElementById(ids.status);

  if (phase === 'uploading') {
    zone?.classList.add('hidden');
    panel?.classList.remove('hidden');
    status?.classList.add('hidden');
    if (fill) fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    if (pctEl) pctEl.textContent = pct == null ? '…' : `${pct}%`;
    if (msgEl) msgEl.textContent = message || t('uploadProgress');
    return;
  }

  panel?.classList.add('hidden');
  if (fill) fill.style.width = '0%';
  if (pctEl) pctEl.textContent = '0%';

  if (phase === 'success') {
    zone?.classList.add('hidden');
    applyUploadSuccessStatus(status, {
      ok: true,
      message: t('uploadSuccess'),
      fileName,
      replaceId: ids.replaceBtn,
      onReplace: ids.onReplace,
    });
    return;
  }

  if (phase === 'error') {
    zone?.classList.remove('hidden');
    if (status) {
      applyUploadSuccessStatus(status, {
        ok: false,
        error: true,
        message: `${t('uploadErr')}: ${escapeHtmlApp(message)}`,
      });
      // message already escaped in text content path — use plain for error helper
      status.innerHTML = `<span class="status-inline">${statusIcon(false)}<span class="upload-status-msg">${t('uploadErr')}: ${escapeHtmlApp(message)}</span></span>`;
      status.classList.remove('is-ok', 'is-warn');
      status.classList.add('is-error');
    }
    return;
  }

  // idle
  zone?.classList.remove('hidden');
  if (status) {
    status.classList.add('hidden');
    status.innerHTML = '';
  }
}

function primaryUploadSlot() {
  return state.uploadPrimarySlot || 'bundle_zip';
}

function bindZipUploadZone() {
  const zone = document.getElementById('uploadZone');
  const input = document.getElementById('fileInputZip');
  const link = document.getElementById('uploadSelectText');
  if (!zone || !input) return;

  const slot = () => primaryUploadSlot();
  zone.onclick = () => input.click();
  if (link) {
    link.onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      input.click();
    };
  }
  input.multiple = slot() === 'bundle_zip';
  input.onchange = () => {
    if (input.files.length) uploadPrimaryFiles(slot(), Array.from(input.files));
    input.value = '';
  };

  zone.ondragover = (e) => { e.preventDefault(); zone.classList.add('dragover'); };
  zone.ondragleave = () => zone.classList.remove('dragover');
  zone.ondrop = (e) => {
    e.preventDefault();
    zone.classList.remove('dragover');
    if (e.dataTransfer.files.length) uploadPrimaryFiles(slot(), Array.from(e.dataTransfer.files));
  };
}

/** Several files or a split-part name (backup_part_aa.zip, x-1-3.zip …) → server assembles. */
function uploadPrimaryFiles(slot, files) {
  if (!files.length) return;
  const isPart = typeof looksLikeBackupPartName === 'function' && looksLikeBackupPartName(files[0].name);
  if (slot === 'bundle_zip' && (files.length > 1 || isPart)) {
    return uploadSlotFile(slot, files[0], files);
  }
  return uploadSlotFile(slot, files[0]);
}

/** Why the uploaded backup zip is unusable (localized), or ''. */
function bundleZipProblem() {
  const bs = state.bundleStatus;
  if (!bs || bs.complete) return '';
  const msg = tr(bs.zip_error || state.uploadInfo?.error_i18n, state.lang);
  return typeof msg === 'string' ? msg : '';
}

function setUploadMode(mode) {
  state.uploadMode = mode;
  document.querySelectorAll('.upload-mode-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.mode === mode);
  });
  document.getElementById('uploadZipPanel')?.classList.toggle('hidden', mode !== 'zip');
  document.getElementById('uploadSeparatePanel')?.classList.toggle('hidden', mode !== 'separate');
}

async function renderUploadSection() {
  const panel = state.selectedPanel;
  const section = document.getElementById('uploadSection');
  const notNeeded = document.getElementById('uploadNotNeeded');
  if (!panel || !section) return;

  const params = new URLSearchParams({ panel_id: panel.id });
  try {
    const res = await fetch(`/api/upload-requirements?${params}`);
    state.uploadRequirements = await res.json();
  } catch (e) {
    state.uploadRequirements = { upload_mode: 'none', slots: [] };
  }

  const reqs = state.uploadRequirements;
  if (reqs.upload_mode === 'none') {
    section.classList.add('hidden');
    notNeeded?.classList.remove('hidden');
    if (notNeeded) notNeeded.textContent = tr(reqs.reason, state.lang);
    state.bundleStatus = { complete: true, ok: true };
    updateStepButtons();
    return;
  }

  section.classList.remove('hidden');
  notNeeded?.classList.add('hidden');
  document.getElementById('uploadSectionTitle').textContent = t('step2.uploadH3');
  const uploadDesc = tr(reqs.reason, state.lang) || t('step2.uploadDesc');
  document.getElementById('uploadSectionDesc').textContent = uploadDesc;
  renderUploadResourceCard();

  document.getElementById('uploadDragText').textContent = t('step2.uploadDrag');
  document.getElementById('uploadSelectText').textContent = t('step2.uploadSelect');
  document.getElementById('uploadModeZip').textContent = t('upload.modeZip');
  document.getElementById('uploadModeSeparate').textContent = t('upload.modeSeparate');

  // One slot (a panel that is only one file): a single drop zone without tabs.
  const single = (reqs.slots || []).length === 1 ? reqs.slots[0] : null;
  const zipInput = document.getElementById('fileInputZip');
  document.getElementById('uploadModeTabs')?.classList.toggle('hidden', !!single);
  state.uploadPrimarySlot = single ? single.id : 'bundle_zip';
  setUploadMode(single ? 'zip' : state.uploadMode);
  if (zipInput) zipInput.accept = (single?.accept || ['.zip', '.tar.gz', '.tgz', '.gz', '.tar']).join(',');
  bindZipUploadZone();

  const slotsEl = document.getElementById('uploadSlots');
  if (slotsEl) {
    const separateSlots = single
      ? []
      : (reqs.slots || []).filter(s => s.id !== 'bundle_zip');
    slotsEl.innerHTML = separateSlots.map(s => {
      const accept = (s.accept || ['.zip']).join(',');
      const reqLabel = s.required ? t('upload.required') : t('upload.optional');
      const st = (state.bundleStatus?.slots || []).find(x => x.id === s.id);
      const done = statusIcon(st?.ok ? 'ok' : (s.required ? 'wait' : 'empty'));
      return `
        <div class="upload-slot ${st?.ok ? 'done' : ''}" data-slot="${s.id}">
          <div class="upload-slot-head">
            <span class="upload-slot-icon">${done}</span>
            <div>
              <strong>${tr(s.label, state.lang)}</strong>
              <span class="upload-slot-badge">${reqLabel}</span>
              <p class="check-detail">${tr(s.hint, state.lang)}</p>
            </div>
          </div>
          <div class="upload-slot-zone" data-slot="${s.id}">
            <input type="file" id="slot-${s.id}" accept="${accept}" hidden>
            <button type="button" class="btn btn-secondary btn-sm slot-browse-btn" data-slot="${s.id}">${t('upload.browse')}</button>
            <span class="upload-slot-file">${st?.filename || ''}</span>
          </div>
        </div>`;
    }).join('');

    separateSlots.forEach(s => {
      const inp = document.getElementById(`slot-${s.id}`);
      const btn = slotsEl.querySelector(`.slot-browse-btn[data-slot="${s.id}"]`);
      if (btn && inp) {
        btn.onclick = (e) => {
          e.preventDefault();
          inp.click();
        };
      }
      if (inp) {
        inp.onchange = () => {
          if (inp.files.length) uploadSlotFile(s.id, inp.files[0]);
          inp.value = '';
        };
      }
    });
  }
  updateStepButtons();
}

async function uploadSlotFile(slot, file, parts = null) {
  const status = document.getElementById('uploadStatus');
  // Primary dropzone (zip OR single 3X-UI db) uses the same progress UI
  const isPrimaryZone = slot === 'bundle_zip' || slot === primaryUploadSlot();
  const progressIds = {
    zone: 'uploadZone',
    panel: 'uploadZipProgress',
    fill: 'uploadZipProgressFill',
    pct: 'uploadZipProgressPct',
    msg: 'uploadZipProgressMsg',
    status: 'uploadStatus',
    replaceBtn: 'uploadZipReplaceBtn',
    onReplace: () => {
      setUploadProgressUi(progressIds, { phase: 'idle' });
      document.getElementById('fileInputZip')?.click();
    },
  };

  const progressLabel = parts && parts.length > 1
    ? `${file.name} +${parts.length - 1}`
    : file.name;
  if (isPrimaryZone) {
    setUploadProgressUi(progressIds, {
      phase: 'uploading',
      pct: 0,
      message: `${t('uploadProgress')} (${progressLabel})`,
    });
  } else {
    status.classList.remove('hidden');
    status.textContent = `${t('uploading')} ${file.name}...`;
  }

  const form = new FormData();
  if (parts) parts.forEach(f => form.append('files', f));
  else form.append('file', file);
  form.append('slot', slot);
  if (state.uploadBundleId) form.append('bundle_id', state.uploadBundleId);
  if (state.selectedPanel) form.append('panel_id', state.selectedPanel.id);
  if (state.sourceDb) form.append('source_db', state.sourceDb);
  if (largeUploadOverrideEnabled()) form.append('allow_large_upload', '1');

  try {
    const data = await uploadFormWithProgress(parts ? '/api/upload-parts' : '/api/upload', form, (pct) => {
      if (!isPrimaryZone) return;
      setUploadProgressUi(progressIds, {
        phase: 'uploading',
        pct: pct == null ? 0 : pct,
        message: `${t('uploadProgress')} (${progressLabel})`,
      });
    });
    state.uploadBundleId = data.bundle_id;
    state.uploadId = null;
    state.bundleStatus = data.bundle_status;
    state.uploadInfo = data.slot_meta;

    const bs = data.bundle_status || {};
    const ok = !!bs.complete;

    renderDetectedSource();
    renderUploadSection();

    if (isPrimaryZone) {
      document.getElementById('uploadZone')?.classList.add('hidden');
      document.getElementById('uploadZipProgress')?.classList.add('hidden');
      const problem = ok ? '' : bundleZipProblem();
      applyUploadSuccessStatus(status, {
        ok,
        error: !!problem,
        message: ok ? t('upload.allReady') : (problem ? escapeHtmlApp(problem) : t('uploadSuccess')),
        fileName: data.merged_filename || progressLabel,
        replaceId: 'uploadZipReplaceBtn',
        onReplace: progressIds.onReplace,
      });
    } else {
      applyUploadSuccessStatus(status, {
        ok,
        message: `${escapeHtmlApp(file.name)} ${t('uploaded')}`,
      });
    }

    if (state.selectedPanel) await renderPanelPrereqs(state.selectedPanel.id);
    updateStepButtons();
  } catch (e) {
    if (isPrimaryZone) {
      setUploadProgressUi(progressIds, { phase: 'error', message: e.message });
    } else {
      status.innerHTML = `<span class="status-inline">${statusIcon(false)} <span>${t('uploadErr')}: ${escapeHtmlApp(e.message)}</span></span>`;
      status.style.background = 'var(--error-bg)';
      status.style.color = 'var(--error)';
    }
  }
}

