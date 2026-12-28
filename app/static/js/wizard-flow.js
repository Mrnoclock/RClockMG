/* Wizard screens around the migration steps: start, install guide, restore */

Object.assign(state, {
  phase: 'welcome', // welcome | r | restore | database | migrate
  wizardGoal: null, // install | smart | restore | database | migrate
  panelAccess: null,
  installGuide: null,
  restoreUploadId: null,
  restoreAnalysis: null,
  restoreStage: 'form', // form | running | error | done
  cleanupPlan: null,
  cleanupSelected: null,
});

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function writeClipboard(text) {
  // navigator.clipboard is only available in secure contexts (https or localhost).
  // The wizard is usually served over http://SERVER_IP:7000, so fall back to
  // the legacy execCommand('copy') via a temporary textarea.
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.top = '0';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, text.length);
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      ok ? resolve() : reject(new Error('execCommand copy failed'));
    } catch (e) {
      reject(e);
    }
  });
}

async function copyText(codeOrId, raw) {
  const el = typeof codeOrId === 'string' ? document.getElementById(codeOrId) : null;
  const text = (raw != null ? String(raw) : (el?.textContent || codeOrId || '')).trim();
  // Capture the button synchronously — `event` is not reliable after an await.
  const btn = (typeof event !== 'undefined' && (event?.currentTarget || event?.target)) || null;
  const flash = (label, cls) => {
    if (!btn || !btn.classList) return;
    const prev = btn.dataset.origLabel || btn.textContent;
    btn.dataset.origLabel = prev;
    btn.textContent = label;
    if (cls) btn.classList.add(cls);
    setTimeout(() => {
      btn.textContent = btn.dataset.origLabel || prev;
      if (cls) btn.classList.remove(cls);
    }, 1600);
  };
  try {
    await writeClipboard(text);
    flash(t('copied'), 'copied');
  } catch (e) {
    flash(t('copyFailed') || 'Copy failed', 'copy-failed');
    await showAppModal({
      title: t('copyManual.title') || t('copy'),
      body: t('copyManual.body') || '',
      copyText: text,
      okText: t('uninstall.ok') || 'OK',
      showCancel: false,
    });
  }
}

function applyUiProgress(fillEl, textEl, pct, key) {
  const next = Math.max(0, Math.min(100, Number(pct) || 0));
  const prev = Number(state[key] || 0);
  const shown = Math.max(prev, next);
  state[key] = shown;
  if (fillEl) fillEl.style.width = `${shown}%`;
  if (textEl) textEl.textContent = `${Math.round(shown)}%`;
  return shown;
}

function resolveLoginUrl(access) {
  const a = access || state.panelAccess || {};
  // Prefer server-built URL (already includes DASHBOARD_PATH from .env)
  const preferred = a.login_url || a.panel_url || a.public_url || a.localhost_url || '';
  if (preferred) return preferred;
  const host = (state.rDomain || a.domain || state.rIp || a.host || a.ip || '').trim();
  const port = a.port || '8000';
  let dash = (a.dashboard_path || '/dashboard/').trim();
  if (!dash.startsWith('/')) dash = `/${dash}`;
  if (!dash.endsWith('/')) dash = `${dash}/`;
  dash = dash.replace(/\/{2,}/g, '/');
  if (host && host !== '127.0.0.1' && host !== 'localhost') {
    return `https://${host}:${port}${dash}`;
  }
  return '';
}

let _appModalResolver = null;

function showAppModal({ title, body, okText, cancelText, danger = false, showCancel = false, copyText = '', input = false }) {
  return new Promise((resolve) => {
    const overlay = document.getElementById('appModal');
    const titleEl = document.getElementById('appModalTitle');
    const bodyEl = document.getElementById('appModalBody');
    const okBtn = document.getElementById('appModalOk');
    const cancelBtn = document.getElementById('appModalCancel');
    const copyWrap = document.getElementById('appModalCopyWrap');
    const copyEl = document.getElementById('appModalCopyText');
    if (!overlay || !okBtn) {
      resolve(true);
      return;
    }
    if (_appModalResolver) {
      _appModalResolver(false);
      _appModalResolver = null;
    }
    _appModalResolver = resolve;
    titleEl.textContent = title || t('uninstall.noticeTitle') || 'Notice';
    bodyEl.textContent = body || '';
    okBtn.textContent = okText || t('uninstall.ok') || 'OK';
    okBtn.className = danger ? 'btn btn-ghost btn-danger' : 'btn btn-primary';
    if (showCancel) {
      cancelBtn.classList.remove('hidden');
      cancelBtn.textContent = cancelText || t('uninstall.cancel') || 'Cancel';
    } else {
      cancelBtn.classList.add('hidden');
    }
    if (copyText && copyWrap && copyEl) {
      copyWrap.classList.remove('hidden');
      copyEl.textContent = copyText;
    } else if (copyWrap) {
      copyWrap.classList.add('hidden');
      if (copyEl) copyEl.textContent = '';
    }
    const field = document.getElementById('appModalInput');
    field.classList.toggle('hidden', !input);
    field.value = '';
    overlay.classList.remove('hidden');
    (input ? field : okBtn).focus();
  });
}

/** Ask for one line; null when cancelled. */
async function askPassword({ title, body }) {
  const ok = await showAppModal({ title, body, okText: t('unlock.open'), showCancel: true, input: true });
  return ok ? document.getElementById('appModalInput').value : null;
}

function closeAppModal(result) {
  const overlay = document.getElementById('appModal');
  if (overlay) overlay.classList.add('hidden');
  if (_appModalResolver) {
    const r = _appModalResolver;
    _appModalResolver = null;
    r(!!result);
  }
}

function bindAppModal() {
  const overlay = document.getElementById('appModal');
  const okBtn = document.getElementById('appModalOk');
  const cancelBtn = document.getElementById('appModalCancel');
  if (!overlay || overlay.dataset.bound) return;
  overlay.dataset.bound = '1';
  okBtn?.addEventListener('click', () => closeAppModal(true));
  document.getElementById('appModalInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') closeAppModal(true);
  });
  cancelBtn?.addEventListener('click', () => closeAppModal(false));
  overlay.addEventListener('click', (e) => {
    if (e.target === overlay) closeAppModal(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && overlay && !overlay.classList.contains('hidden')) {
      closeAppModal(false);
    }
  });
}

async function uninstallWizard(skipConfirm) {
  const errEls = [
    document.getElementById('restoreUninstallErr'),
    document.getElementById('migrateUninstallErr'),
  ];
  errEls.forEach(el => { if (el) { el.textContent = ''; el.classList.add('hidden'); } });

  if (!skipConfirm) {
    const ok = await showAppModal({
      title: t('uninstall.confirmTitle') || t('uninstall.title'),
      body: t('uninstall.confirm'),
      okText: t('uninstall.confirmBtn') || t('uninstall.button'),
      cancelText: t('uninstall.cancel'),
      showCancel: true,
      danger: true,
    });
    if (!ok) return;
  }
  try {
    const res = await fetch('/api/self-uninstall', { method: 'POST' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = (typeof data.detail === 'string' ? data.detail : null)
        || data.message
        || t('uninstall.failed');
      throw new Error(msg);
    }
    if (!skipConfirm) {
      await showAppModal({
        title: t('uninstall.noticeTitle'),
        body: t('uninstall.scheduled'),
        okText: t('uninstall.ok'),
        showCancel: false,
      });
    }
  } catch (e) {
    const msg = e.message || String(e) || t('uninstall.failed');
    errEls.forEach(el => {
      if (!el) return;
      el.textContent = msg;
      el.classList.remove('hidden');
    });
    if (skipConfirm) {
      await showAppModal({
        title: t('uninstall.errorTitle'),
        body: msg,
        okText: t('uninstall.ok'),
        showCancel: false,
        danger: true,
      });
    }
  }
}

window.copyText = copyText;
window.uninstallWizard = uninstallWizard;
window.bindAppModal = bindAppModal;

const PHASE_PANELS = {
  welcome: 'panel-welcome',
  r: 'panel-r',
  restore: 'panel-restore',
  database: 'panel-database',
};

function hideAllMainPanels() {
  document.querySelectorAll('main.main > .panel').forEach(p => p.classList.remove('active'));
}

function showPhase(phase) {
  state.phase = phase;
  if (phase !== 'migrate') {
    hideAllMainPanels();
    const id = PHASE_PANELS[phase];
    if (id) document.getElementById(id)?.classList.add('active');
  }
  if (phase === 'welcome') refreshHome();
  if (phase === 'r') renderRSetup();
  if (phase === 'database') renderDatabasePhase();
  if (phase === 'restore') {
    renderLocalBackups();
    if (!state.job) setRestoreStage('form');
    setupRestoreUpload();
  }
  renderFlowSteps();
  applyPhaseI18n();
}

/** The user picked a task on the start screen. */
async function startWizardGoal(goal) {
  state.wizardGoal = goal;
  if (goal !== 'smart') state.smart = null;
  await loadSystemCheck();
  await refreshPanelAccess();
  const installed = !!(state.systemCheck?.rebecca || state.panelAccess?.installed);

  // Install tab = official command guide (never auto-installs)
  if (goal === 'install') {
    showPhase('r');
    return;
  }

  // Restore / migrate require Rebecca first
  if (!installed) {
    openNeedRModal();
    return;
  }
  await continueAfterRReady();
}

/** After Rebecca is confirmed installed, jump to chosen goal. */
async function continueAfterRReady() {
  const installed = !!(state.systemCheck?.rebecca || state.panelAccess?.installed);
  if (!installed) {
    openNeedRModal();
    return;
  }
  const goal = state.wizardGoal || 'install';
  if (goal === 'smart') return openSmart();
  if (goal === 'migrate') return startManualMigration();
  showPhase({ restore: 'restore', database: 'database' }[goal] || 'r');
}

/** Leaving the progress screen does not stop the job on the server. */
async function backFromRestore() {
  if (state.job && !(await confirmLeaveJob())) return;
  stopWatchingJob();
  showPhase('welcome');
}

function openNeedRModal() {
  applyPhaseI18n();
  document.getElementById('needRModal')?.classList.remove('hidden');
}

function closeNeedRModal() {
  document.getElementById('needRModal')?.classList.add('hidden');
}

function goToInstallGuide() {
  closeNeedRModal();
  showPhase('r');
}

window.openNeedRModal = openNeedRModal;
window.closeNeedRModal = closeNeedRModal;
window.goToInstallGuide = goToInstallGuide;

async function refreshPanelAccess() {
  try {
    const res = await fetch('/api/rebecca/status');
    state.panelAccess = await res.json();
  } catch (e) {
    console.error(e);
  }
}

function renderFlowSteps() {
  const nav = document.getElementById('stepsNav');
  if (!nav) return;

  let labels = [];
  let activeIdx = 0;
  if (state.phase === 'migrate') {
    labels = t(state.smart ? 'stepsShort' : 'stepsMigrate');
    activeIdx = (state.currentStep || 1) - (state.smart ? 3 : 1);
  } else if (state.phase === 'restore') {
    labels = t(state.jobKind === 'database' ? 'stepsDatabase' : 'stepsRestore');
    activeIdx = { form: 0, running: 1, error: 1, done: 2 }[state.restoreStage] || 0;
  } else if (state.phase === 'database') {
    labels = t('stepsDatabase');
  }

  const list = labels || [];
  const checkSvg = (typeof icon === 'function')
    ? icon('check')
    : '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 12.5l2.5 2.5L16 9"/></svg>';
  const parts = [];
  list.forEach((label, i) => {
    if (i > 0) {
      parts.push(`<div class="step-rail ${i <= activeIdx ? 'done' : ''}" aria-hidden="true"></div>`);
    }
    const cls = i === activeIdx ? 'active' : (i < activeIdx ? 'done' : '');
    const numInner = i < activeIdx ? checkSvg : String(i + 1);
    parts.push(
      `<div class="step ${cls}" data-step="${i}">`
      + `<span class="step-num">${numInner}</span>`
      + `<span class="step-label">${escapeHtml(label)}</span>`
      + `</div>`
    );
  });
  nav.innerHTML = parts.join('');
}

function applyPhaseI18n() {
  const set = (id, key) => {
    const el = document.getElementById(id);
    if (el) el.textContent = t(key);
  };
  applyHomeI18n();
  updateWelcomeRStatus();

  set('rH2', 'r.h2');
  set('rDesc', 'r.desc');
  set('rInstalledTitle', 'r.installedTitle');
  set('rInstalledDetail', 'r.installedDetail');
  set('btnRBack', 'r.back');
  set('btnRInstalledBack', 'r.back');
  set('btnROpenPanel', 'r.openPanel');
  set('rGuideIntro', 'r.guideIntro');
  set('rCmdsTitle', 'r.cmdsTitle');
  set('rCmdsHint', 'r.cmdsHint');
  set('rTutorialTitle', 'r.tutorialTitle');
  set('lblOwnerKey', 'r.ownerKeyLabel');
  set('rOwnerKeyHint', 'r.ownerKeyHint');
  set('lblSshTunnel', 'r.sshTunnelLabel');
  set('rSshTunnelHint', 'r.sshTunnelHint');
  set('rDocsLink', 'r.docsLink');
  set('rGithubLink', 'r.githubLink');
  set('btnRRecheck', 'r.recheck');
  set('btnCopyOwnerKey', 'copy');
  set('btnCopySshTunnel', 'copy');

  set('needRModalTitle', 'needR.title');
  set('needRModalDesc', 'needR.desc');
  set('btnNeedRCancel', 'needR.cancel');
  set('btnNeedRGoInstall', 'needR.goInstall');

  set('installRMissingTitle', 'step3.rMissing');
  set('installRMissingDesc', 'step3.rMissingDesc');
  const goInstallBtn = document.getElementById('btnGoInstallTab');
  if (goInstallBtn) goInstallBtn.textContent = t('needR.goInstall');

  renderInstallCmdList();
  renderTutorialSteps();
  set('restoreH2', 'restore.h2');
  set('restoreDesc', 'restore.desc');
  set('restoreDbTipText', 'restore.tip');
  set('restoreDragText', 'restore.drag');
  set('restoreSelectText', 'restore.select');
  set('restorePartsHint', 'restore.partsHint');
  set('restoreStreamHint', 'restore.streamHint');
  set('btnStreamListen', 'restore.streamListen');
  set('chkAutoRestoreOnStreamLabel', 'restore.autoRestoreOnStream');
  set('chkAutoRestoreOnStreamHint', 'restore.autoRestoreOnStreamHint');
  set('restoreStreamUrlHint', 'restore.streamPairHint');
  set('btnCopyStreamToken', 'copy');
  set('btnCopyStreamPair', 'copy');
  const streamSteps = document.getElementById('restoreStreamSteps');
  if (streamSteps) {
    streamSteps.innerHTML = [t('restore.streamStep1'), t('restore.streamStep2'), t('restore.streamStep3')]
      .map((s) => `<li>${escapeHtml(s)}</li>`).join('');
  }
  const streamTag = document.getElementById('restoreStreamStatusTag');
  if (streamTag && !streamTag.dataset.live) {
    streamTag.classList.remove('is-connected', 'is-disconnected');
    streamTag.classList.add('is-unknown');
    streamTag.textContent = t('restore.streamIdle');
  }
  set('btnRestoreConfirm', 'restore.confirm');
  set('btnRestoreBack', 'restore.back');
  {
    const warn = state.panelAccess?.panel_boot_warning;
    const doneTitle = document.getElementById('restoreDoneTitle');
    if (doneTitle) {
      doneTitle.textContent = warn
        ? (t('restore.doneWithPanelWarnTitle') || t(jobText('doneTitle')))
        : t(jobText('doneTitle'));
    }
    renderPanelBootWarningBox(
      document.getElementById('restorePanelBootWarn'),
      warn,
      'restore.panelBootWarnTitle',
    );
  }
  set('restorePanelLabel', 'restore.openPanel');
  set('restoreRunningTitle', jobText('runningTitle'));
  set('restoreRunningDesc', jobText('runningDesc'));
  set('restoreErrorTitle', jobText('errorTitle'));
  set('restoreErrorDetailToggle', 'restore.errorDetail');
  set('btnRestoreErrorBack', 'restore.back');
  set('btnRestoreRetry', 'restore.retry');
  set('btnRestoreRunningBack', 'restore.hideProgress');
  set('btnStep5Back', 'step5.hideProgress');
  set('btnCopyRestorePath', 'copy');
  // Re-render options labels in case language changed while analysis is showing
  if (state.restoreAnalysis) {
    renderRestoreOptions(state.restoreAnalysis);
    renderRestoreDbInfoCard(state.restoreAnalysis);
    renderRestoreCleanup(state.restoreAnalysis);
  }
  set('restoreUninstallTitle', 'uninstall.title');
  set('restoreUninstallTip', 'uninstall.tip');
  set('btnUninstallRestore', 'uninstall.button');
  set('migrateUninstallTitle', 'uninstall.title');
  set('migrateUninstallTip', 'uninstall.tip');
  set('btnUninstallMigrate', 'uninstall.button');
}

function renderInstallCmdList() {
  const list = document.getElementById('rInstallCmdList');
  if (!list) return;
  const guide = state.installGuide;
  if (!guide) return;
  const lang = state.lang || 'fa';
  list.innerHTML = Object.entries(guide.commands).map(([id, item]) => {
    const label = (item.label && (item.label[lang] || item.label.fa || item.label.en)) || id;
    const desc = (item.desc && (item.desc[lang] || item.desc.fa || item.desc.en)) || '';
    const cmd = item.cmd || '';
    const codeId = `rInstallCmd_${id}`;
    return `<div class="install-cmd-card">
      <div class="install-cmd-card-head">
        <strong>${escapeHtml(label)}</strong>
      </div>
      ${desc ? `<p class="desc-sm">${escapeHtml(desc)}</p>` : ''}
      <div class="install-cmd-row">
        <div class="install-cmd-box"><code id="${codeId}">${escapeHtml(cmd)}</code></div>
        <button type="button" class="btn btn-copy" data-copy-id="${codeId}">${escapeHtml(t('copy'))}</button>
      </div>
    </div>`;
  }).join('');

  list.querySelectorAll('[data-copy-id]').forEach((btn) => {
    btn.addEventListener('click', () => copyText(btn.getAttribute('data-copy-id')));
  });

  document.getElementById('rOwnerKeyCmd').textContent = guide.create_admin_cmd;
  document.getElementById('rSshTunnelCmd').textContent = `ssh -L 8000:localhost:8000 root@${state.serverIp || 'SERVER_IP'}`;
  document.getElementById('rDocsLink').href = guide.node_url;
  document.getElementById('rGithubLink').href = guide.github_url;
}

function renderTutorialSteps() {
  const ol = document.getElementById('rTutorialSteps');
  if (!ol) return;
  const steps = t('r.tutorialSteps');
  const items = Array.isArray(steps) ? steps : [];
  ol.innerHTML = items.map((s) => `<li>${escapeHtml(s)}</li>`).join('');
}

function formatDbLabel(db) {
  return DB_DISPLAY_NAMES[db] || db || '';
}

function updateWelcomeRStatus() {
  const el = document.getElementById('welcomeRStatus');
  if (!el) return;
  const sys = state.systemCheck;
  el.classList.toggle('hidden', !sys);
  if (!sys) return;
  const installed = !!(sys.rebecca || state.panelAccess?.installed);
  const db = formatDbLabel(sys.rebecca_db || state.panelAccess?.db_type) || '—';
  el.classList.toggle('is-ready', installed);
  el.textContent = installed ? fmtMsg(t('welcome.rInstalled'), { db }) : t('welcome.rMissing');
}

function renderInstalledSpecs() {
  const el = document.getElementById('rInstalledSpecs');
  if (!el) return;
  const access = state.panelAccess || {};
  const sys = state.systemCheck || {};
  const db = sys.rebecca_db || access.db_type || '—';
  const port = access.port || '8000';
  const ssl = access.ssl === true ? t('r.specSslYes') : (access.ssl === false ? t('r.specSslNo') : '—');
  const url = access.login_url || access.dashboard_url || '';
  const rows = [
    [t('r.specPath'), '/opt/rebecca', 'path'],
    [t('r.specDb'), db, 'text'],
    [t('r.specPort'), String(port), 'text'],
    [t('r.specSsl'), ssl, 'text'],
    [t('r.specEnv'), '/opt/rebecca/.env', 'path'],
    [t('r.specUrl'), url || '—', url ? 'url' : 'text'],
  ];
  el.innerHTML = rows.map(([label, value, kind]) => {
    let valHtml;
    if (kind === 'url') {
      valHtml = `<a class="specs-value" href="${escapeHtml(value)}" target="_blank" rel="noopener" title="${escapeHtml(value)}">${escapeHtml(value)}</a>`;
    } else if (kind === 'path') {
      valHtml = `<code class="specs-value" title="${escapeHtml(value)}">${escapeHtml(value)}</code>`;
    } else {
      valHtml = `<span class="specs-value" title="${escapeHtml(value)}">${escapeHtml(value)}</span>`;
    }
    return `<div class="specs-item"><span class="specs-label">${escapeHtml(label)}</span>${valHtml}</div>`;
  }).join('');
}

function openInstalledPanel() {
  const url = resolveLoginUrl(state.panelAccess) || state.panelAccess?.login_url;
  if (url) window.open(url, '_blank', 'noopener');
}
window.openInstalledPanel = openInstalledPanel;

async function renderRSetup() {
  await loadSystemCheck();
  await refreshPanelAccess();
  const installed = !!(state.systemCheck?.rebecca || state.panelAccess?.installed);
  const installedCard = document.getElementById('rInstalledCard');
  const guide = document.getElementById('rInstallGuide');

  // If installed: ONLY specs. If not: ONLY manual guide. Never auto-install.
  if (installed) {
    guide?.classList.add('hidden');
    installedCard?.classList.remove('hidden');
    document.getElementById('rInstalledActions')?.classList.remove('hidden');
    const db = formatDbLabel(state.systemCheck?.rebecca_db || state.panelAccess?.db_type);
    const title = document.getElementById('rInstalledTitle');
    if (title) {
      title.textContent = db
        ? String(t('r.installedTitleDb') || t('r.installedTitle')).replace('{db}', db)
        : t('r.installedTitle');
    }
    const detail = document.getElementById('rInstalledDetail');
    if (detail) detail.textContent = t('r.installedDetail');
    const openBtn = document.getElementById('btnROpenPanel');
    if (openBtn) openBtn.textContent = t('r.openPanel');
    const backBtn = document.getElementById('btnRInstalledBack');
    if (backBtn) backBtn.textContent = t('r.back');
    renderInstalledSpecs();
    // Title/desc for status mode
    const h2 = document.getElementById('rH2');
    const desc = document.getElementById('rDesc');
    if (h2) h2.textContent = t('r.h2Installed');
    if (desc) desc.textContent = t('r.descInstalled');
  } else {
    installedCard?.classList.add('hidden');
    document.getElementById('rInstalledActions')?.classList.add('hidden');
    guide?.classList.remove('hidden');
    renderInstallCmdList();
    renderTutorialSteps();
    const h2 = document.getElementById('rH2');
    const desc = document.getElementById('rDesc');
    if (h2) h2.textContent = t('r.h2');
    if (desc) desc.textContent = t('r.desc');
  }
  updateWelcomeRStatus();
}

async function recheckAfterManualInstall() {
  const btn = document.getElementById('btnRRecheck');
  if (btn) btn.disabled = true;
  try {
    await loadSystemCheck();
    await refreshPanelAccess();
    await renderRSetup();
    const installed = !!(state.systemCheck?.rebecca || state.panelAccess?.installed);
    // After user installs manually, resume pending restore/migrate
    if (installed && state.wizardGoal && state.wizardGoal !== 'install') {
      await continueAfterRReady();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

window.recheckAfterManualInstall = recheckAfterManualInstall;

function setupRestoreUpload() {
  const zone = document.getElementById('restoreUploadZone');
  const input = document.getElementById('restoreFileInput');
  if (!zone || zone.dataset.ready) return;
  zone.dataset.ready = '1';
  zone.addEventListener('click', () => input.click());
  zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('dragover'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', e => {
    e.preventDefault();
    zone.classList.remove('dragover');
    const list = e.dataTransfer.files;
    if (list?.length) uploadRestoreFiles(list);
  });
  input.addEventListener('change', () => {
    const list = input.files;
    if (list?.length) uploadRestoreFiles(list);
  });
}

/** Telegram-style ``stem-1-3.zip`` or ``name.zip.001`` / ``name.z01``. */
function looksLikeBackupPartName(name) {
  let n = String(name || '');
  // Match server-side download-noise stripping so renamed parts still route to assemble.
  n = n.replace(/(?:\s*\(\d+\))+(?=\.[^.]+$)/g, '');
  n = n.replace(/(?:\s*[-_.]?copy)+(?=\.[^.]+$)/ig, '');
  n = n.replace(/(?:\.download|\.crdownload|\.part)$/i, '');
  n = n.replace(/\.zip\.zip$/i, '.zip');
  if (/^.+-\d+-\d+\.[A-Za-z0-9]+$/.test(n)) {
    const m = n.match(/^.+-(\d+)-(\d+)\.[A-Za-z0-9]+$/);
    if (m) {
      const idx = Number(m[1]);
      const total = Number(m[2]);
      return total >= 2 && idx >= 1 && idx <= total;
    }
  }
  if (/\.zip\.\d{1,3}$/i.test(n)) return true;
  if (/\.z\d{2}$/i.test(n)) return true;
  // GNU split with a part prefix: backup_part_aa.zip, backup.zip.part_ab
  if (/^.+?[._-]part[._-]?[a-z]{2}(?:\.zip|\.tar\.gz|\.tgz)?$/i.test(n)) return true;
  return false;
}

function restoreUploadLabel(files) {
  const arr = Array.from(files || []);
  if (arr.length <= 1) return arr[0]?.name || '';
  return arr.map((f) => f.name).join(', ');
}

async function uploadRestoreFiles(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;

  const btn = document.getElementById('btnRestoreConfirm');
  const progressIds = {
    zone: 'restoreUploadZone',
    panel: 'restoreUploadProgress',
    fill: 'restoreUploadProgressFill',
    pct: 'restoreUploadProgressPct',
    msg: 'restoreUploadProgressMsg',
    status: 'restoreUploadStatus',
  };

  if (btn) btn.disabled = true;
  state.restoreAnalysis = null;

  // Restore always uses /api/upload-parts so zip-of-parts, renamed parts, and
  // heal/repack run here — migration keeps using /api/upload unchanged.
  const multi = files.length > 1 || looksLikeBackupPartName(files[0].name);
  const label = restoreUploadLabel(files);
  const uploadMsg = multi
    ? (t('restore.partsUploading') || '').replace('{count}', String(files.length))
    : `${t('uploadProgress')} (${files[0].name})`;

  setUploadProgressUi(progressIds, {
    phase: 'uploading',
    pct: 0,
    message: uploadMsg,
  });

  const fd = new FormData();
  for (const f of files) fd.append('files', f);
  if (typeof largeUploadOverrideEnabled === 'function' && largeUploadOverrideEnabled()) {
    fd.append('allow_large_upload', '1');
  }

  try {
    let data = await uploadFormWithProgress('/api/upload-parts', fd, (pct) => {
      setUploadProgressUi(progressIds, {
        phase: 'uploading',
        pct: pct == null ? 0 : pct,
        message: uploadMsg,
      });
    });
    if (!data?.upload_id) throw new Error('upload failed');
    if (data.needs_password) data = await unlockUpload(data);
    state.restoreUploadId = data.upload_id;

    setUploadProgressUi(progressIds, {
      phase: 'uploading',
      pct: 100,
      message: t('restore.partsAssembling') || t('restore.analyzing'),
    });

    let note = t('uploadSuccess');
    if (Array.isArray(data.heals) && data.heals.length) note += ` · ${t('restore.partsHealed')}`;
    await openRestoreBackup(data.upload_id, data.merged_filename || label, note);
  } catch (e) {
    setUploadProgressUi(progressIds, { phase: 'error', message: e.message });
    if (btn) btn.disabled = true;
  }
}

/** Check a backup that is already on the server and show what will happen with it. */
async function openRestoreBackup(uploadId, fileName, note = t('uploadSuccess')) {
  document.getElementById('restoreFormStage').classList.add('has-backup');
  const btn = document.getElementById('btnRestoreConfirm');
  const res = await fetch(`/api/rebecca/restore/analyze/${uploadId}`);
  const analysis = await res.json();
  if (!res.ok) throw new Error(analysis.detail || 'analyze failed');
  state.restoreUploadId = uploadId;
  state.restoreAnalysis = analysis;
  await loadCleanupPlan(uploadId);
  renderRestoreAnalysis(analysis);
  if (btn) btn.disabled = !analysis.ok;
  document.getElementById('restoreUploadZone')?.classList.add('hidden');
  document.getElementById('restoreUploadProgress')?.classList.add('hidden');
  applyUploadSuccessStatus(document.getElementById('restoreUploadStatus'), {
    ok: !!analysis.ok,
    message: note,
    fileName,
    replaceId: 'restoreUploadReplaceBtn',
    onReplace: () => {
      clearRestoreBackup();
      document.getElementById('restoreFileInput')?.click();
    },
  });
  return analysis;
}

function clearRestoreBackup() {
  document.getElementById('restoreFormStage').classList.remove('has-backup');
  state.restoreUploadId = null;
  state.restoreAnalysis = null;
  document.getElementById('btnRestoreConfirm').disabled = true;
  ['restoreUploadStatus', 'restoreDbInfoCard', 'restoreCleanup', 'restoreOptions', 'restoreBlock',
    'restoreStreamTokenBox', 'restoreStreamPairBox'].forEach((id) => document.getElementById(id)?.classList.add('hidden'));
  document.getElementById('restoreUploadZone')?.classList.remove('hidden');
  renderLocalBackups();
}

function setRestoreStage(stage) {
  state.restoreStage = stage;
  document.getElementById('restoreFormStage')?.classList.toggle('hidden', stage !== 'form');
  document.getElementById('restoreRunningStage')?.classList.toggle('hidden', stage !== 'running');
  document.getElementById('restoreErrorStage')?.classList.toggle('hidden', stage !== 'error');
  document.getElementById('restoreDone')?.classList.toggle('hidden', stage !== 'done');
  renderFlowSteps();
}

function resetRestoreForm() {
  stopWatchingJob();
  if (state.jobKind === 'database') {
    showPhase('database');
    return;
  }
  setRestoreStage('form');
  document.getElementById('btnRestoreConfirm').disabled = !state.restoreAnalysis?.ok;
  applyPhaseI18n();
}

const DB_DISPLAY_NAMES = {
  timescaledb: 'TimescaleDB',
  postgresql: 'PostgreSQL',
  mysql: 'MySQL',
  mariadb: 'MariaDB',
  sqlite: 'SQLite',
};

function dbLabel(key) {
  return DB_DISPLAY_NAMES[key] || (key ? key.charAt(0).toUpperCase() + key.slice(1) : '—');
}

function renderRestoreDbInfoCard(a) {
  const card = document.getElementById('restoreDbInfoCard');
  if (!card || !a) return;
  if (!a.backup_db && !a.installed_db) {
    card.classList.add('hidden');
    return;
  }
  const lang = state.lang || 'fa';
  const s = (I18N[lang] || I18N.fa).restore.dbInfo;

  const bkDb = dbLabel(a.backup_db);
  const instDb = dbLabel(a.installed_db);

  let matchClass = 'db-match-ok';
  let matchText = '';
  if (a.convert_blocked) {
    matchClass = 'db-match-blocked';
    matchText = s.matchBlocked;
  } else if (a.db_match) {
    matchClass = 'db-match-ok';
    matchText = s.matchYes;
  } else if (a.soft_match) {
    matchClass = 'db-match-soft';
    matchText = s.matchSoft;
  } else if (a.experimental_db_change) {
    matchClass = 'db-match-convert';
    matchText = s.matchConvert;
  } else if (a.ok) {
    matchClass = 'db-match-convert';
    matchText = s.matchConvert;
  } else {
    matchClass = 'db-match-blocked';
    matchText = s.matchBlocked;
  }

  let layoutHtml = '';
  if (a.layout && a.layout !== 'none') {
    layoutHtml = `<div class="db-info-row">
      <span class="db-info-label">${s.layout}</span>
      <span class="db-info-value">${a.layout}</span>
    </div>`;
  }

  card.innerHTML = `
    <div class="db-info-body">
      <div class="db-info-engines">
        <div class="db-info-engine">
          <span class="db-info-engine-label">${s.backupDb}</span>
          <span class="db-badge db-badge-backup">${bkDb}</span>
        </div>
        <div class="db-info-arrow" aria-hidden="true">
          <svg viewBox="0 0 20 20" fill="none" width="18" height="18"><path d="M4 10h12M12 6l4 4-4 4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </div>
        <div class="db-info-engine">
          <span class="db-info-engine-label">${s.installedDb}</span>
          <span class="db-badge db-badge-installed">${instDb}</span>
        </div>
      </div>
      <div class="db-info-match ${matchClass}">${matchText}</div>
      ${layoutHtml}
    </div>
  `;
  card.classList.remove('hidden');
}

function renderRestoreOptions(a) {
  const opts = document.getElementById('restoreOptions');
  const lbl = document.getElementById('chkDisableNodesLabel');
  const hint = document.getElementById('chkDisableNodesHint');
  const chk = document.getElementById('chkDisableNodes');
  if (!opts) return;
  if (!a || !a.ok || a.convert_blocked) {
    opts.classList.add('hidden');
    return;
  }
  const lang = state.lang || 'fa';
  const s = (I18N[lang] || I18N.fa).restore;
  if (lbl) lbl.textContent = s.disableNodes;
  if (hint) hint.textContent = s.disableNodesHint;
  if (chk) chk.checked = false;
  opts.classList.remove('hidden');
}

function formatBytesShort(n) {
  const bytes = Number(n) || 0;
  if (bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let v = bytes;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

function formatCountShort(n) {
  const locales = { fa: 'fa-IR', ru: 'ru-RU', en: 'en-US' };
  return (Number(n) || 0).toLocaleString(locales[state.lang] || 'en-US');
}

// Cleanup is a bonus: any failure here must leave the restore exactly as it was
// without it, so every path ends with the plan simply not being offered.
async function loadCleanupPlan(uploadId) {
  state.cleanupPlan = null;
  state.cleanupSelected = null;
  try {
    const res = await fetch(`/api/rebecca/cleanup/analyze/${uploadId}`);
    if (!res.ok) return;
    const plan = await res.json();
    if (!plan || plan.available !== true) return;
    if (!(plan.removable_rows > 0)) return;
    state.cleanupPlan = plan;
    state.cleanupSelected = new Set(); // history is left out only when the operator says so
  } catch (e) {
    state.cleanupPlan = null;
  }
}

function renderRestoreCleanup(a) {
  const card = document.getElementById('restoreCleanup');
  if (!card) return;
  const plan = state.cleanupPlan;
  const offer = !!plan && !!a && !!a.ok && !a.convert_blocked;
  if (!offer) {
    card.classList.add('hidden');
    return;
  }

  const lang = state.lang || 'fa';
  const s = (I18N[lang] || I18N.fa).restore.cleanup;
  const selected = state.cleanupSelected || new Set();

  const setText = (id, value) => {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
  };
  setText('restoreCleanupTitle', s.title);
  setText('restoreCleanupDesc', s.desc);
  setText('restoreCleanupNote', s.note);
  setText('restoreCleanupBadge', fmtMsg(s.badge, { size: formatBytesShort(plan.removable_bytes) }));

  const rows = (plan.rules || [])
    .filter((r) => r.rows > 0)
    .map((r) => {
      const id = `cleanupRule_${r.id}`;
      const checked = selected.has(r.id) ? ' checked' : '';
      const size = r.bytes > 0 ? ` · ${formatBytesShort(r.bytes)}` : '';
      const amount = fmtMsg(s.rows, { rows: formatCountShort(r.rows) }) + size;
      return `
        <div class="toggle-row">
          <label class="ios-toggle" for="${id}">
            <input type="checkbox" id="${id}" role="switch" data-cleanup-rule="${escapeHtml(r.id)}"${checked}>
            <span class="ios-toggle-track"><span class="ios-toggle-thumb"></span></span>
          </label>
          <div class="toggle-text">
            <span class="toggle-label">${escapeHtml(tr(r.label, lang))} <span class="cleanup-amount">${escapeHtml(amount)}</span></span>
            <span class="toggle-hint">${escapeHtml(tr(r.description, lang))}</span>
          </div>
        </div>`;
    })
    .join('');

  const list = document.getElementById('restoreCleanupRules');
  if (list) {
    list.innerHTML = rows;
    list.querySelectorAll('input[data-cleanup-rule]').forEach((input) => {
      input.addEventListener('change', () => {
        const rid = input.getAttribute('data-cleanup-rule');
        if (!state.cleanupSelected) state.cleanupSelected = new Set();
        if (input.checked) state.cleanupSelected.add(rid);
        else state.cleanupSelected.delete(rid);
      });
    });
  }
  card.classList.remove('hidden');
}

function renderRestoreAnalysis(a) {
  const card = document.getElementById('restoreAnalysis');
  const warn = document.getElementById('restoreWarnings');
  if (card) {
    card.classList.add('hidden');
    card.innerHTML = '';
  }
  if (warn) {
    warn.classList.add('hidden');
    warn.innerHTML = '';
  }

  renderRestoreDbInfoCard(a);
  renderRestoreOptions(a);
  renderRestoreCleanup(a);

  const block = document.getElementById('restoreBlock');
  const lang = state.lang || 'fa';
  const blocking = !(a && a.ok) || !!a?.convert_blocked;
  if (block) {
    if (blocking) {
      const msgs = (a?.warnings || [])
        .map((w) => tr(w, lang))
        .filter(Boolean);
      block.textContent = msgs[0] || t('restore.confirmNeeded');
      block.classList.remove('hidden');
    } else {
      block.textContent = '';
      block.classList.add('hidden');
    }
  }

  updateRestoreConfirmEnabled();
}

function updateRestoreConfirmEnabled() {
  const btn = document.getElementById('btnRestoreConfirm');
  const a = state.restoreAnalysis;
  if (!btn || !a) return;
  // Blocked conversions  set ok=false
  btn.disabled = !a.ok || !!a.convert_blocked;
}

// Returns the upload_id the restore should use. Falls back to the uploaded one
// whenever slimming is not offered, not selected, or does not succeed.
async function applyCleanupBeforeRestore(term) {
  const original = state.restoreUploadId;
  const selected = Array.from(state.cleanupSelected || []);
  if (!state.cleanupPlan || !selected.length) return original;

  const lang = state.lang || 'fa';
  const s = (I18N[lang] || I18N.fa).restore.cleanup;
  const note = (msg) => {
    if (term) term.textContent += `${msg}\n`;
  };

  const status = document.getElementById('restoreStatusMsg');
  if (status) status.textContent = s.working;
  note(s.working);

  try {
    const res = await fetch('/api/rebecca/cleanup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ upload_id: original, rule_ids: selected }),
    });
    const data = await res.json();
    if (!res.ok || !data?.applied || !data.upload_id) {
      note(s.skipped);
      return original;
    }
    note(fmtMsg(s.applied, {
      rows: formatCountShort(data.removed_rows),
      size: formatBytesShort(Math.max((data.size_before || 0) - (data.size_after || 0), 0)),
    }));
    return data.upload_id;
  } catch (e) {
    note(s.skipped);
    return original;
  } finally {
    if (status) status.textContent = t('restore.restoring');
  }
}

async function startRestore() {
  if (!state.restoreUploadId || !state.restoreAnalysis?.ok) {
    const el = document.getElementById('restoreBlock');
    if (el) {
      el.textContent = t('restore.confirmNeeded');
      el.classList.remove('hidden');
    }
    return;
  }
  if (state.restoreStage === 'running' || window._restoreStartLock) return;
  window._restoreStartLock = true;

  showJobRunning('restore');
  const term = document.getElementById('restoreLogTerminal');

  const disableNodes = document.getElementById('chkDisableNodes')?.checked || false;
  const uploadId = await applyCleanupBeforeRestore(term);

  try {
    const res = await fetch('/api/rebecca/restore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        upload_id: uploadId,
        confirmed: true,
        disable_nodes_after_restore: disableNodes,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : (data.detail?.msg || JSON.stringify(data)));
    window._restoreStartLock = false;
    watchRestoreJob('restore', data.job_id);
  } catch (e) {
    window._restoreStartLock = false;
    showRestoreError({ fa: e.message, en: e.message, causes_fa: [], detail: e.message });
  }
}

function showRestoreError(explain, logs, result) {
  setRestoreStage('error');
  renderRollback('restoreRollback', result);
  applyPhaseI18n();
  const lang = state.lang || 'fa';
  const msg = (lang === 'fa' ? explain.fa : lang === 'ru' ? explain.ru : explain.en)
    || explain.fa || explain.en || t(jobText('errorTitle'));
  const msgEl = document.getElementById('restoreErrorMsg');
  if (msgEl) msgEl.textContent = msg;

  const causesBox = document.getElementById('restoreErrorCauses');
  const causes = (
    lang === 'fa' ? (explain.causes_fa || [])
      : lang === 'ru' ? (explain.causes_ru || explain.causes_en || explain.causes_fa || [])
        : (explain.causes_en || explain.causes_fa || [])
  );
  if (causesBox) {
    if (causes.length) {
      causesBox.innerHTML = `<h4>${escapeHtml(t('restore.causesTitle'))}</h4><ul>${
        causes.map(c => `<li>${escapeHtml(c)}</li>`).join('')
      }</ul>`;
      causesBox.classList.remove('hidden');
    } else {
      causesBox.classList.add('hidden');
      causesBox.innerHTML = '';
    }
  }

  const detail = document.getElementById('restoreErrorDetail');
  if (detail) {
    // Prefer structured detail; avoid dumping entire noisy job logs as "the error".
    const tech = (explain.detail || '').trim();
    const tail = Array.isArray(logs)
      ? logs.filter((l) => /error|fail|denied|fatal|panic/i.test(String(l))).slice(-40).join('\n')
      : '';
    detail.textContent = tech || tail || '';
  }
}

function renderTransferSummaryGrid(gridEl, titleEl, sectionEl, result, titleKey) {
  if (!gridEl || !sectionEl) return;
  const prefer = ['users', 'admins', 'nodes', 'hosts', 'inbounds', 'services'];
  const preferSet = new Set(prefer);
  let summary = Array.isArray(result?.transfer_summary) && result.transfer_summary.length
    ? result.transfer_summary
    : Object.entries(result?.verified_counts || result?.copy_stats || {})
      .map(([table, count]) => ({ table, count }));
  // Headline tables only, drop zeros / association junk.
  summary = summary.filter((item) => (
    preferSet.has(item.table)
    && typeof item.count === 'number'
    && item.count > 0
  ));
  summary.sort((a, b) => {
    const ia = prefer.indexOf(a.table);
    const ib = prefer.indexOf(b.table);
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
  });
  if (!summary.length) {
    sectionEl.classList.add('hidden');
    gridEl.innerHTML = '';
    return;
  }
  if (titleEl) titleEl.textContent = t(titleKey);
  const labelFn = typeof transferTableLabel === 'function'
    ? transferTableLabel
    : (id) => id;
  gridEl.innerHTML = summary.map((item) => `
    <div class="transfer-summary-card">
      <div class="tsc-name" title="${escapeHtml(labelFn(item.table))}">${escapeHtml(labelFn(item.table))}</div>
      <div class="tsc-count">${Number(item.count).toLocaleString()}</div>
    </div>`).join('');
  sectionEl.classList.remove('hidden');
}

function renderPanelBootWarningBox(el, warning, titleKey) {
  if (!el) return;
  if (!warning || typeof warning !== 'object') {
    el.classList.add('hidden');
    el.innerHTML = '';
    return;
  }
  const lang = state.lang || 'fa';
  const body = (lang === 'fa' ? warning.fa : lang === 'ru' ? warning.ru : warning.en)
    || warning.fa || warning.en || '';
  const causes = (
    lang === 'fa' ? (warning.causes_fa || [])
      : lang === 'ru' ? (warning.causes_ru || warning.causes_en || [])
        : (warning.causes_en || warning.causes_fa || [])
  );
  const icon = typeof statusIcon === 'function' ? statusIcon('warn') : '⚠️';
  let html = `<h4>${escapeHtml(t(titleKey || 'restore.panelBootWarnTitle'))}</h4>`;
  html += `<p class="warn-line">${icon}<span>${escapeHtml(body)}</span></p>`;
  if (causes.length) {
    html += `<ul>${causes.map((c) => `<li>${escapeHtml(c)}</li>`).join('')}</ul>`;
  }
  el.innerHTML = html;
  el.classList.remove('hidden');
}

function showRestoreDone(result) {
  setRestoreStage('done');
  applyPhaseI18n();
  const access = { ...(state.panelAccess || {}), ...(result || {}) };
  state.panelAccess = access;
  const warn = access.panel_boot_warning || result?.panel_boot_warning || null;
  const doneCard = document.querySelector('#restoreDone .result-card');
  if (doneCard) {
    doneCard.classList.toggle('has-panel-boot-warn', !!warn);
  }
  const titleEl = document.getElementById('restoreDoneTitle');
  if (titleEl) {
    titleEl.textContent = warn
      ? (t('restore.doneWithPanelWarnTitle') || t(jobText('doneTitle')))
      : t(jobText('doneTitle'));
  }
  const link = document.getElementById('restorePanelLink');
  const url = resolveLoginUrl(access);
  if (link) {
    link.href = url || '#';
    const label = document.getElementById('restorePanelLabel');
    if (label) label.textContent = t('restore.openPanel');
  }
  const urlLine = document.getElementById('restorePanelUrl');
  if (urlLine) {
    if (url) {
      urlLine.textContent = url;
      urlLine.classList.remove('hidden');
    } else {
      urlLine.textContent = '';
      urlLine.classList.add('hidden');
    }
  }
  const msg = document.getElementById('restoreDoneMsg');
  if (msg) {
    const convert = access.auto_db_convert
      ? ` (${access.backup_db || '?'} → ${access.final_db || '?'})`
      : '';
    msg.textContent = convert
      ? `${t(jobText('doneTitle')) || ''}${convert}`.trim()
      : (t(jobText('doneTitle')) || '');
  }
  renderPanelBootWarningBox(
    document.getElementById('restorePanelBootWarn'),
    warn,
    'restore.panelBootWarnTitle',
  );
  renderTransferSummaryGrid(
    document.getElementById('restoreTransferGrid'),
    document.getElementById('restoreTransferTitle'),
    document.getElementById('restoreTransferSection'),
    result || access,
    'restore.transferTitle',
  );
  const tipsEl = document.getElementById('restorePostSuccessTips');
  if (tipsEl) {
    const tips = [state.jobKind === 'database'
      ? `<p class="info-note">${statusIcon('ok')}<span>${fmtMsg(t('database.downtime'), { seconds: result?.downtime_seconds ?? '?' })}</span></p>`
      : `<p class="warn-line">${statusIcon('warn')}<span>${t('restore.disableOldPanelTip')}</span></p>`];
    (tr(result?.warnings, state.lang) || []).forEach((text) => {
      tips.push(`<p class="warn-line">${statusIcon('warn')}<span>${escapeHtml(text)}</span></p>`);
    });
    if (result?.set_aside) {
      tips.push(`<p class="info-note">${statusIcon('warn')}<span>${escapeHtml(fmtMsg(t('database.setAside'), { path: result.set_aside }))}</span></p>`);
    }
    if (Number(result?.attempts || 1) > 1) {
      tips.push(`<p class="info-note">${statusIcon('ok')}<span>${t('job.repaired')}</span></p>`);
    }
    // Old subscription links (r-redirect) restored automatically from the backup
    const redirMsgs = (result?.redirect_restore || access.redirect_restore)?.messages || [];
    if (Array.isArray(redirMsgs)) {
      const lang = state.lang || 'fa';
      redirMsgs.forEach((m) => {
        const text = (m && (m[lang] || m.en || m.fa)) || '';
        if (!text) return;
        const kind = m.level === 'ok' ? 'ok' : (m.level === 'warn' ? 'warn' : 'info');
        const ico = typeof statusIcon === 'function' ? statusIcon(kind === 'info' ? 'ok' : kind) : '';
        const cls = kind === 'warn' ? 'warn-line' : 'info-note';
        tips.push(`<p class="${cls}">${ico}<span>${escapeHtml(text)}</span></p>`);
      });
    }
    tipsEl.innerHTML = tips.join('');
    tipsEl.classList.remove('hidden');
  }
  const nodesNote = document.getElementById('restoreNodesDisabledNote');
  if (nodesNote) {
    if (access.nodes_disabled) {
      nodesNote.textContent = t('restore.nodesDisabledNote');
      nodesNote.classList.remove('hidden');
    } else {
      nodesNote.classList.add('hidden');
    }
  }
  const tip = document.getElementById('restoreUninstallTip');
  const btn = document.getElementById('btnUninstallRestore');
  const title = document.getElementById('restoreUninstallTitle');
  if (title) title.textContent = t('uninstall.title');
  if (tip) tip.textContent = t('uninstall.tip');
  if (btn) btn.textContent = t('uninstall.button');
}

// Expose for inline handlers / debugging
window.showPhase = showPhase;
window.startWizardGoal = startWizardGoal;
window.continueAfterRReady = continueAfterRReady;
window.backFromRestore = backFromRestore;
window.startRestore = startRestore;
window.applyUiProgress = applyUiProgress;
window.resetRestoreForm = resetRestoreForm;
window.setRestoreStage = setRestoreStage;
window.startStreamListen = startStreamListen;

let _streamPollTimer = null;

async function startStreamListen() {
  const status = document.getElementById('restoreStreamStatus');
  const tokenBox = document.getElementById('restoreStreamTokenBox');
  const tokenEl = document.getElementById('restoreStreamToken');
  const btn = document.getElementById('btnStreamListen');
  const prog = document.getElementById('restoreStreamProgress');
  const pctEl = document.getElementById('restoreStreamProgressPct');
  const fill = document.getElementById('restoreStreamProgressFill');
  if (_streamPollTimer) {
    clearTimeout(_streamPollTimer);
    _streamPollTimer = null;
  }
  const setTag = (state) => {
    const el = document.getElementById('restoreStreamStatusTag');
    if (!el) return;
    el.classList.remove('is-connected', 'is-disconnected', 'is-unknown');
    if (state === 'listening') {
      el.classList.add('is-unknown');
      el.textContent = t('restore.streamListening');
    } else if (state === 'receiving') {
      el.classList.add('is-connected');
      el.textContent = t('restore.streamConnected');
    } else if (state === 'ready') {
      el.classList.add('is-connected');
      el.textContent = t('restore.streamReady');
    } else if (state === 'interrupted') {
      el.classList.add('is-unknown');
      el.textContent = t('restore.streamInterruptedTag');
    } else if (state === 'error') {
      el.classList.add('is-disconnected');
      el.textContent = t('restore.streamError');
    } else {
      el.classList.add('is-unknown');
      el.textContent = t('restore.streamIdle');
    }
  };
  const setProgress = (pct, label) => {
    if (prog) prog.classList.remove('hidden');
    if (status) status.textContent = label || '';
    const width = Math.max(0, Math.min(100, Number(pct) || 0));
    if (pctEl) pctEl.textContent = `${width}%`;
    if (fill) fill.style.width = `${width}%`;
  };
  const human = (n) => {
    const v = Number(n) || 0;
    if (v < 1024) return `${v} B`;
    if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
    if (v < 1024 * 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB`;
    return `${(v / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  };
  try {
    if (btn) btn.disabled = true;
    const res = await fetch('/api/stream/listen', { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'listen failed');
    tokenEl.textContent = data.token;
    tokenBox.classList.remove('hidden');
    const pairBox = document.getElementById('restoreStreamPairBox');
    const pairEl = document.getElementById('restoreStreamPair');
    const urlHint = document.getElementById('restoreStreamUrlHint');
    if (pairEl && data.copy_pair) {
      pairEl.textContent = data.copy_pair;
      if (pairBox) pairBox.classList.remove('hidden');
    }
    if (urlHint && data.suggested_base_url) {
      urlHint.textContent = `${t('restore.streamUrlHint')} ${data.suggested_base_url}`;
      urlHint.classList.remove('hidden');
    }
    setTag('listening');
    setProgress(0, t('restore.streamWaiting'));
    let missed = 0;
    const poll = async () => {
      let sres;
      try {
        sres = await fetch(`/api/stream/status/${encodeURIComponent(data.token)}`);
        missed = 0;
      } catch (_) {
        // A short network drop between this page and the server is no failed transfer.
        missed += 1;
      }
      if (missed && missed < 30) {
        _streamPollTimer = setTimeout(poll, 2000);
        return;
      }
      try {
        if (!sres) throw new Error('connection_lost');
        const st = await sres.json();
        if (!sres.ok) throw new Error(st.detail || 'status failed');
        const got = Number(st.bytes_received) || 0;
        const total = Number(st.expected_size) || 0;
        if (st.status === 'receiving') {
          setTag('receiving');
          const pct = total > 0 ? Math.round((got / total) * 100) : Math.min(95, Math.max(5, Math.round(got / (1024 * 1024))));
          const meta = total > 0 ? `${human(got)} / ${human(total)}` : human(got);
          setProgress(pct, `${t('restore.streamReceiving')} ${meta}`);
        }
        if (st.status === 'interrupted') {
          setTag('interrupted');
          setProgress(total > 0 ? Math.round((got / total) * 100) : 0, `${t('restore.streamInterrupted')} ${human(got)}`);
        }
        if (st.status === 'ready' && st.upload_id) {
          setTag('ready');
          setProgress(100, t('restore.streamReady'));
          const analysis = await openRestoreBackup(st.upload_id, st.filename || 'streamed-backup.zip');
          // On by default: the restore starts by itself when the backup is sound.
          if (analysis.ok && document.getElementById('chkAutoRestoreOnStream')?.checked) await startRestore();
          if (btn) btn.disabled = false;
          return;
        }
        if (st.status === 'error') {
          setTag('error');
          setProgress(100, `${t('restore.streamError')}: ${st.error || ''}`);
          if (btn) btn.disabled = false;
          return;
        }
        _streamPollTimer = setTimeout(poll, 800);
      } catch (e) {
        setTag('error');
        setProgress(100, `${t('restore.streamError')}: ${e.message}`);
        if (btn) btn.disabled = false;
      }
    };
    poll();
  } catch (e) {
    setTag('error');
    if (prog) prog.classList.remove('hidden');
    if (status) status.textContent = `${t('restore.streamError')}: ${e.message}`;
    if (btn) btn.disabled = false;
  }
}

