/**
 * E57 Meshify — Application Controller
 * Author: Maneet Bhuyan (MIT License)
 */

import { MeshViewer } from './viewer.js';

const DEFAULT_PARAMS = {
  quality: 'medium',
  outlier_std_ratio: 2.0,
  density_trim_quantile: 0.02,
  voxel_scale: 5.5,
  bpa_multiplier: 1.5,
  smoothing_iterations: 5,
};

const FALLBACK_STEPS = [
  { id: 'load', label: 'Load & Parse Scan' },
  { id: 'denoise', label: 'Statistical Outlier Removal' },
  { id: 'downsample', label: 'Voxel Downsampling' },
  { id: 'normals', label: 'Normal Estimation & Orientation' },
  { id: 'reconstruct', label: 'Surface Reconstruction' },
  { id: 'smooth', label: 'Taubin Smoothing' },
  { id: 'confidence', label: 'Per-Triangle Confidence Scoring' },
  { id: 'export', label: 'Multi-Format Export (GLB/OBJ/PLY/STL)' },
];

const state = {
  activeTab: 'workspace',
  health: null,
  methods: [],
  selectedFile: null,
  useSample: false,
  profile: null,
  selectedMethod: 'poisson',
  quality: DEFAULT_PARAMS.quality,
  params: { ...DEFAULT_PARAMS },
  recommended: null,
  job: {
    id: null,
    status: 'idle',
    startTime: 0,
    elapsedTimer: null,
    pollTimer: null,
    pollFailures: 0,
  },
  workspaceResult: null,
  showcase: null,
  activeShowcaseMethod: null,
  comparisonHasLoadedMesh: false,
  viewer: null,
  viewerLabel: 'No Mesh',
};

const dom = {};

function cacheDom() {
  const ids = [
    'brand-home', 'tab-btn-workspace', 'tab-btn-comparison', 'tab-workspace', 'tab-comparison',
    'api-status-pill', 'api-status-text',
    'mobile-controls-toggle', 'control-rail-body',
    'dropzone', 'file-input', 'selected-file-bar', 'selected-file-name', 'selected-file-meta',
    'btn-clear-file', 'btn-load-sample',
    'profiler-format-badge', 'profiler-empty', 'profiler-loading', 'profiler-body',
    'prof-scans', 'prof-points', 'prof-diagonal', 'prof-spacing',
    'chip-rgb', 'chip-intensity', 'chip-pose', 'chip-normals', 'prof-recommended',
    'method-list', 'method-count-meta',
    'btn-reset-params', 'param-outlier', 'val-outlier',
    'ctx-poisson', 'param-density-trim', 'val-density-trim',
    'ctx-voxel', 'param-voxel-scale', 'val-voxel-scale',
    'ctx-bpa', 'param-bpa', 'val-bpa',
    'param-smoothing', 'val-smoothing',
    'btn-generate', 'btn-generate-label',
    'stage-idle', 'btn-hero-sample', 'btn-hero-compare',
    'stage-progress', 'progress-method-badge', 'progress-elapsed', 'progress-job-id',
    'progress-track', 'progress-bar-fill', 'progress-pct', 'progress-steps',
    'stage-error', 'error-job-id', 'error-message', 'btn-error-retry',
    'workspace-viewer-slot', 'workspace-result-meta',
    'metric-raw-points', 'metric-proc-points', 'metric-triangles',
    'metric-topology', 'metric-confidence', 'metric-elapsed',
    'download-mesh-file',
    'dl-glb', 'dl-obj', 'dl-ply', 'dl-stl',
    'dl-size-glb', 'dl-size-obj', 'dl-size-ply', 'dl-size-stl',
    'showcase-sample-name', 'showcase-updated', 'showcase-grid',
    'active-method-bar', 'cmp-active-category', 'cmp-active-name', 'cmp-active-desc', 'cmp-active-cite',
    'comparison-viewer-slot', 'comparison-tbody',
    'shared-viewer-park', 'shared-viewer-panel', 'viewer-canvas-container',
    'btn-wireframe', 'btn-reset-view', 'viewer-active-label',
    'confidence-legend', 'viewer-loading', 'viewer-loading-text',
    'slider-confidence-cutoff', 'val-confidence-cutoff', 'cutoff-counter', 'btn-reset-cutoff',
    'toast-container',
  ];
  for (const id of ids) {
    dom[id] = document.getElementById(id);
  }
}

/* --------------------------------------------------------------------------
   Utilities
   -------------------------------------------------------------------------- */

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatInt(n) {
  if (n === null || n === undefined || !Number.isFinite(Number(n))) return '—';
  return Number(n).toLocaleString('en-US');
}

function formatBytes(bytes) {
  const b = Number(bytes);
  if (!Number.isFinite(b) || b <= 0) return '—';
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(2)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function formatMb(mb) {
  const v = Number(mb);
  if (!Number.isFinite(v) || v <= 0) return '—';
  return v >= 1024 ? `${(v / 1024).toFixed(2)} GB` : `${v.toFixed(v < 10 ? 2 : 1)} MB`;
}

function formatSeconds(sec) {
  const s = Number(sec);
  if (!Number.isFinite(s) || s < 0) return '—';
  return s < 10 ? `${s.toFixed(2)}s` : `${s.toFixed(1)}s`;
}

function formatMetricNum(val, decimals = 4) {
  if (val === null || val === undefined || val === '') return '—';
  const n = Number(val);
  if (!Number.isFinite(n)) return '—';
  return n.toFixed(decimals);
}

function toast(message, kind = 'info', durationMs = 3600) {
  if (!dom['toast-container']) return;
  const el = document.createElement('div');
  el.className = `toast is-${kind}`;
  el.innerHTML = `<span class="toast-dot" aria-hidden="true"></span><span>${escapeHtml(message)}</span>`;
  dom['toast-container'].appendChild(el);
  window.setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 180ms ease';
    window.setTimeout(() => el.remove(), 200);
  }, durationMs);
}

async function fetchJson(url, options = {}) {
  let res;
  try {
    res = await fetch(url, options);
  } catch (err) {
    throw new Error(`Network error reaching ${url}: ${err?.message || 'offline'}`);
  }

  const rawText = await res.text();
  let data = null;
  if (rawText) {
    try {
      data = JSON.parse(rawText);
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const msg =
      (data && (data.error || data.message || data.detail)) ||
      (rawText && rawText.slice(0, 180)) ||
      `Request failed (HTTP ${res.status})`;
    throw new Error(msg);
  }

  return data ?? {};
}

/* --------------------------------------------------------------------------
   Viewer Integration
   -------------------------------------------------------------------------- */

function initViewer() {
  try {
    state.viewer = new MeshViewer(dom['viewer-canvas-container'], {
      onLoadStart: () => {
        dom['viewer-loading'].classList.remove('is-hidden');
        dom['viewer-loading-text'].textContent = 'Loading geometry…';
      },
      onLoadComplete: (stats) => {
        dom['viewer-loading'].classList.add('is-hidden');
        updateCutoffCounter(stats);
      },
      onLoadError: (err) => {
        dom['viewer-loading'].classList.add('is-hidden');
        toast(`3D load failed: ${err.message}`, 'error');
      },
      onStatsChange: (stats) => {
        updateCutoffCounter(stats);
      },
    });
  } catch (err) {
    console.error('Failed to initialize Three.js viewer:', err);
    toast('WebGL viewer could not initialize in this browser.', 'error', 6000);
  }
}

function updateCutoffCounter(stats) {
  const total = stats?.totalTris || 0;
  const visible = stats?.visibleTris || 0;
  const pct = total > 0 ? stats.keptPct : 100;
  dom['cutoff-counter'].textContent = `Showing ${formatInt(visible)} / ${formatInt(total)} tris (${pct.toFixed(1)}% kept)`;
  const threshold = Number(dom['slider-confidence-cutoff'].value) || 0;
  dom['btn-reset-cutoff'].classList.toggle('is-hidden', threshold <= 0.001);
}

function mountViewerIn(slotEl) {
  if (!slotEl || !dom['shared-viewer-panel']) return;
  if (dom['shared-viewer-panel'].parentNode !== slotEl) {
    slotEl.appendChild(dom['shared-viewer-panel']);
  }
  slotEl.classList.remove('is-hidden');
  window.requestAnimationFrame(() => {
    state.viewer?.resize();
  });
}

function parkViewer() {
  const park = dom['shared-viewer-park'];
  if (park && dom['shared-viewer-panel'].parentNode !== park) {
    park.appendChild(dom['shared-viewer-panel']);
  }
}

function setViewerLabel(text) {
  state.viewerLabel = text || 'Mesh';
  dom['viewer-active-label'].textContent = state.viewerLabel;
}

/* --------------------------------------------------------------------------
   Navigation Tabs
   -------------------------------------------------------------------------- */

function switchTab(tab) {
  if (tab !== 'workspace' && tab !== 'comparison') return;
  state.activeTab = tab;

  const isWs = tab === 'workspace';
  dom['tab-btn-workspace'].classList.toggle('is-active', isWs);
  dom['tab-btn-workspace'].setAttribute('aria-selected', String(isWs));
  dom['tab-btn-comparison'].classList.toggle('is-active', !isWs);
  dom['tab-btn-comparison'].setAttribute('aria-selected', String(!isWs));

  dom['tab-workspace'].classList.toggle('is-active', isWs);
  dom['tab-comparison'].classList.toggle('is-active', !isWs);

  if (isWs) {
    if (state.workspaceResult?.preview_glb_url && state.job.status === 'complete') {
      mountViewerIn(dom['workspace-viewer-slot']);
      setViewerLabel(`${state.workspaceResult.method || state.selectedMethod} · Workspace`);
      if (state.viewer?.currentUrl !== state.workspaceResult.preview_glb_url) {
        state.viewer.loadGlb(state.workspaceResult.preview_glb_url);
      }
    } else {
      dom['workspace-viewer-slot'].classList.add('is-hidden');
      parkViewer();
    }
  } else {
    mountViewerIn(dom['comparison-viewer-slot']);
    if (!state.showcase) {
      loadShowcase(true);
    } else if (state.activeShowcaseMethod) {
      const m = state.showcase.methods?.find((x) => x.method_id === state.activeShowcaseMethod);
      if (m && m.glb_url) {
        setViewerLabel(`${m.display_name} · Benchmark`);
        if (state.viewer?.currentUrl !== m.glb_url) {
          state.viewer.loadGlb(m.glb_url, { preserveCamera: state.comparisonHasLoadedMesh });
          state.comparisonHasLoadedMesh = true;
        }
      }
    } else {
      autoSelectFirstReadyShowcase();
    }
  }
}

/* --------------------------------------------------------------------------
   Health & Reconstructors
   -------------------------------------------------------------------------- */

async function loadHealth() {
  const pill = dom['api-status-pill'];
  const label = dom['api-status-text'];
  try {
    const data = await fetchJson('/health');
    state.health = data;
    state.methods = Array.isArray(data.methods) ? data.methods : [];

    const accel = data.cuda_available ? 'CUDA' : 'CPU';
    pill.classList.remove('is-checking', 'is-offline');
    pill.classList.add('is-online');
    label.textContent = `API Online · ${accel}`;

    // Pick sensible default method
    const avail = state.methods.filter((m) => m.available);
    if (avail.length > 0 && !avail.some((m) => m.method_id === state.selectedMethod)) {
      const preferred = avail.find((m) => m.method_id === 'poisson') || avail[0];
      state.selectedMethod = preferred.method_id;
    }

    renderMethods();
    updateContextualParam();
    updateGenerateButton();
  } catch (err) {
    pill.classList.remove('is-checking', 'is-online');
    pill.classList.add('is-offline');
    label.textContent = 'API Offline';
    dom['method-list'].innerHTML = `<div class="method-skeleton">Could not connect to backend API.</div>`;
    toast(`Health check failed: ${err.message}`, 'error', 5000);
  }
}

function getUnavailableBadge(method) {
  const reason = (method.unavailable_reason || '').toLowerCase();
  if (method.category === 'gpu' || reason.includes('gpu') || reason.includes('cuda')) {
    return 'GPU Required';
  }
  if (reason.includes('open3d') || reason.includes('docker')) {
    return 'Docker / Open3D';
  }
  return 'Unavailable';
}

function renderMethods() {
  const container = dom['method-list'];
  if (!state.methods.length) {
    container.innerHTML = `<div class="method-skeleton">No reconstruction methods advertised.</div>`;
    return;
  }

  const cpuCount = state.methods.filter((m) => m.category === 'cpu').length;
  const gpuCount = state.methods.filter((m) => m.category === 'gpu').length;
  dom['method-count-meta'].textContent = `${cpuCount} CPU · ${gpuCount} GPU`;

  container.innerHTML = state.methods
    .map((m) => {
      const isSelected = m.method_id === state.selectedMethod && m.available;
      const catBadge =
        m.category === 'gpu'
          ? `<span class="badge badge-amber">GPU</span>`
          : `<span class="badge badge-cyan">CPU</span>`;
      const unavailBadge = !m.available
        ? `<span class="badge badge-subtle">${escapeHtml(getUnavailableBadge(m))}</span>`
        : '';
      const tip = m.available
        ? m.citation || m.description || ''
        : m.unavailable_reason || 'This method is unavailable in the current runtime.';
      const unavailLine = !m.available && m.unavailable_reason
        ? `<p class="method-unavail-note">${escapeHtml(m.unavailable_reason)}</p>`
        : '';

      return `
        <button
          type="button"
          class="method-option${isSelected ? ' is-selected' : ''}"
          role="radio"
          aria-checked="${isSelected ? 'true' : 'false'}"
          data-method="${escapeHtml(m.method_id)}"
          title="${escapeHtml(tip)}"
          ${m.available ? '' : 'disabled'}
        >
          <span class="radio-ring" aria-hidden="true"></span>
          <span class="method-option-body">
            <span class="method-option-top">
              <span class="method-name">${escapeHtml(m.display_name || m.method_id)}</span>
              <span class="method-badges">${catBadge}${unavailBadge}</span>
            </span>
            <p class="method-desc">${escapeHtml(m.description || '')}</p>
            ${unavailLine}
          </span>
        </button>
      `;
    })
    .join('');

  container.querySelectorAll('.method-option').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (btn.disabled) return;
      state.selectedMethod = btn.dataset.method;
      renderMethods();
      updateContextualParam();
    });
  });
}

/* --------------------------------------------------------------------------
   Parameters & Quality
   -------------------------------------------------------------------------- */

function updateContextualParam() {
  const m = (state.selectedMethod || '').toLowerCase();
  dom['ctx-poisson'].classList.add('is-hidden');
  dom['ctx-voxel'].classList.add('is-hidden');
  dom['ctx-bpa'].classList.add('is-hidden');

  if (m.includes('voxel') || m.includes('delaunay')) {
    dom['ctx-voxel'].classList.remove('is-hidden');
  } else if (m.includes('bpa') || m.includes('ball')) {
    dom['ctx-bpa'].classList.remove('is-hidden');
  } else {
    dom['ctx-poisson'].classList.remove('is-hidden');
  }
}

function syncParamInputs() {
  dom['param-outlier'].value = String(state.params.outlier_std_ratio);
  dom['val-outlier'].textContent = Number(state.params.outlier_std_ratio).toFixed(2);

  dom['param-density-trim'].value = String(state.params.density_trim_quantile);
  dom['val-density-trim'].textContent = Number(state.params.density_trim_quantile).toFixed(3);

  dom['param-voxel-scale'].value = String(state.params.voxel_scale);
  dom['val-voxel-scale'].textContent = `${Number(state.params.voxel_scale).toFixed(2)}×`;

  dom['param-bpa'].value = String(state.params.bpa_multiplier);
  dom['val-bpa'].textContent = `${Number(state.params.bpa_multiplier).toFixed(2)}×`;

  dom['param-smoothing'].value = String(state.params.smoothing_iterations);
  const s = Math.round(Number(state.params.smoothing_iterations));
  dom['val-smoothing'].textContent = `${s} ${s === 1 ? 'iter' : 'iters'}`;

  document.querySelectorAll('[data-quality]').forEach((btn) => {
    const active = btn.dataset.quality === state.quality;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  });
}

function applyRecommended(rec) {
  if (!rec || typeof rec !== 'object') return;
  state.recommended = { ...rec };

  if (rec.method && state.methods.some((m) => m.method_id === rec.method && m.available)) {
    state.selectedMethod = rec.method;
    renderMethods();
    updateContextualParam();
  }
  if (rec.quality && ['high', 'medium', 'low'].includes(rec.quality)) {
    state.quality = rec.quality;
  }
  if (Number.isFinite(Number(rec.outlier_std_ratio))) {
    state.params.outlier_std_ratio = Number(rec.outlier_std_ratio);
  }
  if (Number.isFinite(Number(rec.density_trim_quantile))) {
    state.params.density_trim_quantile = Number(rec.density_trim_quantile);
  }
  if (Number.isFinite(Number(rec.voxel_scale))) {
    state.params.voxel_scale = Number(rec.voxel_scale);
  }
  if (Number.isFinite(Number(rec.bpa_multiplier))) {
    state.params.bpa_multiplier = Number(rec.bpa_multiplier);
  }
  if (Number.isFinite(Number(rec.smoothing_iterations))) {
    state.params.smoothing_iterations = Number(rec.smoothing_iterations);
  }

  syncParamInputs();
}

/* --------------------------------------------------------------------------
   Input Scan & Auto-Scan Profiler
   -------------------------------------------------------------------------- */

function updateGenerateButton() {
  const hasInput = Boolean(state.selectedFile || state.useSample);
  const hasMethod = state.methods.some((m) => m.method_id === state.selectedMethod && m.available);
  const isRunning = state.job.status === 'running';
  dom['btn-generate'].disabled = !hasInput || !hasMethod || isRunning;
  dom['btn-generate-label'].textContent = isRunning ? 'Reconstructing…' : 'Generate Mesh';
}

function showSelectedFileBar(name, meta) {
  dom['selected-file-name'].textContent = name;
  dom['selected-file-meta'].textContent = meta;
  dom['selected-file-bar'].classList.remove('is-hidden');
}

function clearInputScan() {
  state.selectedFile = null;
  state.useSample = false;
  state.profile = null;
  dom['file-input'].value = '';
  dom['selected-file-bar'].classList.add('is-hidden');
  dom['profiler-body'].classList.add('is-hidden');
  dom['profiler-loading'].classList.add('is-hidden');
  dom['profiler-format-badge'].classList.add('is-hidden');
  dom['profiler-empty'].classList.remove('is-hidden');
  updateGenerateButton();
}

function renderProfile(profile) {
  state.profile = profile;
  dom['profiler-loading'].classList.add('is-hidden');
  dom['profiler-empty'].classList.add('is-hidden');
  dom['profiler-body'].classList.remove('is-hidden');

  if (profile.format) {
    dom['profiler-format-badge'].textContent = String(profile.format).toUpperCase();
    dom['profiler-format-badge'].classList.remove('is-hidden');
  }

  dom['prof-scans'].textContent = formatInt(profile.scan_count ?? 1);
  dom['prof-points'].textContent = formatInt(profile.raw_point_count);
  dom['prof-diagonal'].textContent = Number.isFinite(Number(profile.bbox_diagonal))
    ? `${Number(profile.bbox_diagonal).toFixed(2)} m`
    : '—';
  dom['prof-spacing'].textContent = Number.isFinite(Number(profile.estimated_spacing))
    ? `${(Number(profile.estimated_spacing) * 1000).toFixed(1)} mm`
    : '—';

  dom['chip-rgb'].classList.toggle('is-present', Boolean(profile.has_rgb));
  dom['chip-intensity'].classList.toggle('is-present', Boolean(profile.has_intensity));
  dom['chip-pose'].classList.toggle('is-present', Boolean(profile.has_sensor_pose));
  dom['chip-normals'].classList.toggle('is-present', Boolean(profile.has_normals));

  const rec = profile.recommended || {};
  const parts = [];
  if (rec.method) parts.push(rec.method);
  if (rec.quality) parts.push(rec.quality);
  if (Number.isFinite(Number(rec.poisson_depth))) parts.push(`d=${rec.poisson_depth}`);
  dom['prof-recommended'].textContent = parts.length ? parts.join(' · ') : 'defaults';

  if (profile.filename) {
    showSelectedFileBar(
      profile.filename,
      `${formatBytes(profile.file_size_bytes)} · ${formatInt(profile.raw_point_count)} pts`
    );
  }
}

async function profileScan({ file = null, useSample = false }) {
  dom['profiler-empty'].classList.add('is-hidden');
  dom['profiler-body'].classList.add('is-hidden');
  dom['profiler-loading'].classList.remove('is-hidden');

  try {
    let data;
    if (useSample) {
      data = await fetchJson('/api/profile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ use_sample: true }),
      });
    } else {
      const fd = new FormData();
      fd.append('file', file);
      data = await fetchJson('/api/profile', { method: 'POST', body: fd });
    }

    renderProfile(data);
    if (data.recommended) {
      applyRecommended(data.recommended);
      toast(
        useSample
          ? 'Sample scan profiled · Recommended parameters applied'
          : 'Scan profiled · Recommended parameters applied',
        'success'
      );
    } else {
      toast('Scan profiled successfully.', 'success');
    }
  } catch (err) {
    dom['profiler-loading'].classList.add('is-hidden');
    dom['profiler-empty'].classList.remove('is-hidden');
    toast(`Profiling failed: ${err.message}`, 'error', 5000);
  } finally {
    updateGenerateButton();
  }
}

function handleSelectedFile(file) {
  if (!file) return;
  const lower = file.name.toLowerCase();
  if (!lower.endsWith('.e57') && !lower.endsWith('.ply')) {
    toast('Unsupported file format. Please upload a .e57 or .ply point cloud.', 'warning');
    return;
  }
  state.selectedFile = file;
  state.useSample = false;
  showSelectedFileBar(file.name, `${formatBytes(file.size)} · ready to profile`);
  updateGenerateButton();
  profileScan({ file });
}

function handleLoadSample() {
  state.selectedFile = null;
  state.useSample = true;
  dom['file-input'].value = '';
  showSelectedFileBar('Sample Industrial Pump', 'Built-in benchmark scan');
  updateGenerateButton();
  profileScan({ useSample: true });
}

/* --------------------------------------------------------------------------
   Pipeline Processing & Polling
   -------------------------------------------------------------------------- */

function clearJobTimers() {
  if (state.job.elapsedTimer) {
    window.clearInterval(state.job.elapsedTimer);
    state.job.elapsedTimer = null;
  }
  if (state.job.pollTimer) {
    window.clearTimeout(state.job.pollTimer);
    state.job.pollTimer = null;
  }
}

function renderProgressSteps(steps, currentStepId, completedIds, timings, isError) {
  const list = steps && steps.length ? steps : FALLBACK_STEPS;
  const doneSet = new Set(completedIds || []);
  const tMap = timings || {};

  dom['progress-steps'].innerHTML = list
    .map((step, idx) => {
      const done = doneSet.has(step.id);
      const active = !done && step.id === currentStepId && !isError;
      const errored = !done && step.id === currentStepId && isError;
      const cls = done
        ? 'is-complete'
        : errored
          ? 'is-error'
          : active
            ? 'is-active'
            : '';
      const icon = done ? '✓' : errored ? '!' : active ? '' : String(idx + 1);
      const timeText = tMap[step.id] !== undefined ? formatSeconds(tMap[step.id]) : active ? '…' : '';

      return `
        <li class="pipeline-step ${cls}">
          <span class="pipeline-step-left">
            <span class="step-state-icon" aria-hidden="true">${escapeHtml(icon)}</span>
            <span class="step-label">${escapeHtml(step.label || step.id)}</span>
          </span>
          <span class="step-time mono">${escapeHtml(timeText)}</span>
        </li>
      `;
    })
    .join('');

  const pct = list.length > 0 ? Math.min(Math.round((doneSet.size / list.length) * 100), 100) : 0;
  dom['progress-bar-fill'].style.width = `${pct}%`;
  dom['progress-pct'].textContent = `${pct}%`;
  dom['progress-track'].setAttribute('aria-valuenow', String(pct));
}

async function startGeneration() {
  if (!state.selectedFile && !state.useSample) {
    toast('Load a scan or the sample before generating a mesh.', 'warning');
    return;
  }

  clearJobTimers();
  state.job.status = 'running';
  state.job.startTime = performance.now();
  state.job.pollFailures = 0;

  // Switch right stage to progress
  dom['stage-idle'].classList.add('is-hidden');
  dom['stage-error'].classList.add('is-hidden');
  dom['workspace-result-meta'].classList.add('is-hidden');
  dom['workspace-viewer-slot'].classList.add('is-hidden');
  dom['stage-progress'].classList.remove('is-hidden');

  dom['progress-method-badge'].textContent = state.selectedMethod;
  dom['progress-job-id'].textContent = 'queued';
  dom['progress-elapsed'].textContent = '0.0s';
  renderProgressSteps(FALLBACK_STEPS, FALLBACK_STEPS[0].id, [], {}, false);
  updateGenerateButton();

  const fd = new FormData();
  if (state.useSample) {
    fd.append('use_sample', 'true');
  } else {
    fd.append('file', state.selectedFile);
  }
  fd.append('method', state.selectedMethod);
  fd.append('quality', state.quality);
  fd.append('outlier_std_ratio', String(state.params.outlier_std_ratio));
  fd.append('density_trim_quantile', String(state.params.density_trim_quantile));
  fd.append('voxel_scale', String(state.params.voxel_scale));
  fd.append('smoothing_iterations', String(Math.round(state.params.smoothing_iterations)));
  fd.append('bpa_multiplier', String(state.params.bpa_multiplier));

  state.job.elapsedTimer = window.setInterval(() => {
    const secs = (performance.now() - state.job.startTime) / 1000;
    dom['progress-elapsed'].textContent = `${secs.toFixed(1)}s`;
  }, 100);

  try {
    const res = await fetchJson('/process', { method: 'POST', body: fd });
    const jobId = res.job_id;
    if (!jobId) {
      throw new Error('Backend did not return a job_id.');
    }
    state.job.id = jobId;
    dom['progress-job-id'].textContent = String(jobId).slice(0, 8);
    pollJobStatus(jobId);
  } catch (err) {
    handleJobError(err.message);
  }
}

async function pollJobStatus(jobId) {
  if (state.job.status !== 'running' || state.job.id !== jobId) return;

  try {
    const data = await fetchJson(`/process/status/${encodeURIComponent(jobId)}`);
    state.job.pollFailures = 0;

    renderProgressSteps(
      data.steps,
      data.current_step,
      data.completed_steps,
      data.step_timings,
      data.status === 'error'
    );

    if (data.profile && !state.profile) {
      renderProfile(data.profile);
    }

    if (data.status === 'complete' && data.result) {
      clearJobTimers();
      state.job.status = 'complete';
      state.workspaceResult = data.result;
      updateGenerateButton();
      showWorkspaceResult(data.result);
      toast(`Mesh generated in ${formatSeconds(data.result.elapsed_seconds)}`, 'success');
      return;
    }

    if (data.status === 'error') {
      handleJobError(data.error || 'Reconstruction failed.', jobId);
      return;
    }

    state.job.pollTimer = window.setTimeout(() => pollJobStatus(jobId), 450);
  } catch (err) {
    state.job.pollFailures += 1;
    if (state.job.pollFailures >= 6) {
      handleJobError(`Lost connection polling job status: ${err.message}`, jobId);
      return;
    }
    state.job.pollTimer = window.setTimeout(() => pollJobStatus(jobId), 900);
  }
}

function handleJobError(message, jobId = state.job.id) {
  clearJobTimers();
  state.job.status = 'error';
  updateGenerateButton();

  dom['stage-progress'].classList.add('is-hidden');
  dom['stage-error'].classList.remove('is-hidden');
  dom['error-job-id'].textContent = jobId ? `job ${String(jobId).slice(0, 8)}` : '';
  dom['error-message'].textContent = message || 'Unexpected reconstruction error.';
  toast(message || 'Reconstruction failed.', 'error', 5500);
}

function showWorkspaceResult(result) {
  dom['stage-progress'].classList.add('is-hidden');
  dom['stage-idle'].classList.add('is-hidden');
  dom['stage-error'].classList.add('is-hidden');
  dom['workspace-result-meta'].classList.remove('is-hidden');

  // Metrics strip
  dom['metric-raw-points'].textContent = formatInt(result.points_raw);
  dom['metric-proc-points'].textContent = formatInt(result.points_processed);
  dom['metric-triangles'].textContent = formatInt(result.triangles);

  if (result.is_watertight) {
    dom['metric-topology'].innerHTML = `<span class="badge badge-emerald">Watertight</span>`;
  } else {
    const bEdges = Number(result.boundary_edges) || 0;
    const nmEdges = Number(result.non_manifold_edges) || 0;
    const tip = nmEdges > 0 ? `${nmEdges} non-manifold edges` : 'Open surface mesh';
    dom['metric-topology'].innerHTML = `<span class="badge badge-amber" title="${escapeHtml(tip)}">${formatInt(bEdges)} boundary edges</span>`;
  }

  const cMean = Number.isFinite(Number(result.confidence_mean))
    ? Number(result.confidence_mean).toFixed(2)
    : '—';
  const cP10 = Number.isFinite(Number(result.confidence_p10))
    ? Number(result.confidence_p10).toFixed(2)
    : '—';
  dom['metric-confidence'].textContent = `${cMean} / ${cP10}`;
  dom['metric-elapsed'].textContent = formatSeconds(result.elapsed_seconds);

  // Downloads
  dom['download-mesh-file'].textContent = result.mesh_file || 'mesh_output';
  const formats = ['glb', 'obj', 'ply', 'stl'];
  const downloads = result.downloads || {};
  const sizes = result.file_sizes || {};
  for (const fmt of formats) {
    const a = dom[`dl-${fmt}`];
    const sz = dom[`dl-size-${fmt}`];
    const url = downloads[fmt];
    if (url) {
      a.href = url;
      a.classList.remove('is-disabled');
      sz.textContent = formatBytes(sizes[fmt]);
    } else {
      a.removeAttribute('href');
      a.classList.add('is-disabled');
      sz.textContent = '—';
    }
  }

  // Mount & load mesh if Workspace tab is currently visible
  if (state.activeTab === 'workspace' && result.preview_glb_url) {
    mountViewerIn(dom['workspace-viewer-slot']);
    setViewerLabel(`${result.method || state.selectedMethod} · ${formatInt(result.triangles)} tris`);
    state.viewer?.loadGlb(result.preview_glb_url);
    if (window.scrollY > 120) {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }
}

/* --------------------------------------------------------------------------
   Method Comparison / Showcase
   -------------------------------------------------------------------------- */

async function loadShowcase(autoLoadFirst = false) {
  try {
    const data = await fetchJson('/api/showcase');
    state.showcase = data;
    dom['showcase-sample-name'].textContent = `Sample: ${data.sample_name || 'Industrial Pump'}`;
    if (data.updated_at) {
      const dt = new Date(data.updated_at);
      dom['showcase-updated'].textContent = Number.isNaN(dt.getTime())
        ? `Updated ${data.updated_at}`
        : `Updated ${dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}`;
    }

    renderShowcase();
    if (autoLoadFirst && state.activeTab === 'comparison') {
      autoSelectFirstReadyShowcase();
    }
  } catch (err) {
    dom['showcase-grid'].innerHTML = `<div class="method-skeleton">Could not load benchmark showcase: ${escapeHtml(err.message)}</div>`;
    dom['comparison-tbody'].innerHTML = `<tr><td colspan="11" class="table-empty">Showcase data unavailable.</td></tr>`;
  }
}

function autoSelectFirstReadyShowcase() {
  const methods = state.showcase?.methods || [];
  const firstReady = methods.find((m) => m.status === 'ready' && m.glb_url);
  if (firstReady) {
    selectShowcaseMethod(firstReady.method_id);
  }
}

function getShowcaseStatusBadge(status) {
  if (status === 'ready') return `<span class="badge badge-emerald">Ready</span>`;
  if (status === 'pending_gpu') return `<span class="badge badge-amber">Pending GPU</span>`;
  if (status === 'requires_open3d') return `<span class="badge badge-subtle">Requires Open3D</span>`;
  return `<span class="badge badge-subtle">${escapeHtml(status || 'Pending')}</span>`;
}

function renderShowcase() {
  const methods = state.showcase?.methods || [];
  if (!methods.length) {
    dom['showcase-grid'].innerHTML = `<div class="method-skeleton">No benchmark methods registered.</div>`;
    dom['comparison-tbody'].innerHTML = `<tr><td colspan="11" class="table-empty">No comparison records found.</td></tr>`;
    return;
  }

  dom['showcase-grid'].innerHTML = methods
    .map((m) => {
      const isReady = m.status === 'ready' && Boolean(m.glb_url);
      const isActive = m.method_id === state.activeShowcaseMethod;
      const mt = m.metrics || {};
      const catBadge =
        m.category === 'gpu'
          ? `<span class="badge badge-amber">GPU</span>`
          : `<span class="badge badge-cyan">CPU</span>`;

      return `
        <button
          type="button"
          class="showcase-card${isActive ? ' is-active' : ''}"
          data-showcase-id="${escapeHtml(m.method_id)}"
          ${isReady ? '' : 'disabled'}
        >
          <div class="showcase-card-top">
            <span class="showcase-card-name">${escapeHtml(m.display_name || m.method_id)}</span>
            ${getShowcaseStatusBadge(m.status)}
          </div>
          <div class="showcase-card-badges">
            ${catBadge}
            ${mt.is_watertight ? `<span class="badge badge-emerald">Watertight</span>` : ''}
          </div>
          <p class="showcase-card-desc">${escapeHtml(m.description || '')}</p>
          <div class="showcase-card-stats mono">
            <span>Tris: <strong>${isReady ? formatInt(mt.triangles) : '—'}</strong></span>
            <span>Time: <strong>${isReady ? formatSeconds(mt.runtime_s) : '—'}</strong></span>
            <span>Conf: <strong>${isReady && Number.isFinite(Number(mt.confidence_mean)) ? Number(mt.confidence_mean).toFixed(2) : '—'}</strong></span>
          </div>
        </button>
      `;
    })
    .join('');

  dom['showcase-grid'].querySelectorAll('.showcase-card').forEach((card) => {
    card.addEventListener('click', () => {
      if (card.disabled) return;
      selectShowcaseMethod(card.dataset.showcaseId);
    });
  });

  dom['comparison-tbody'].innerHTML = methods
    .map((m) => {
      const isReady = m.status === 'ready' && Boolean(m.glb_url);
      const isActive = m.method_id === state.activeShowcaseMethod;
      const mt = m.metrics || {};
      const memText =
        m.category === 'gpu' && Number.isFinite(Number(mt.peak_vram_mb))
          ? `${formatMb(mt.peak_vram_mb)} VRAM`
          : Number.isFinite(Number(mt.peak_ram_mb))
            ? `${formatMb(mt.peak_ram_mb)} RAM`
            : '—';

      return `
        <tr
          class="${isReady ? 'is-ready' : ''}${isActive ? ' is-active' : ''}"
          data-showcase-row="${escapeHtml(m.method_id)}"
        >
          <td class="table-method-name">${escapeHtml(m.display_name || m.method_id)}</td>
          <td>${m.category === 'gpu' ? '<span class="badge badge-amber">GPU</span>' : '<span class="badge badge-cyan">CPU</span>'}</td>
          <td>${getShowcaseStatusBadge(m.status)}</td>
          <td class="num mono">${isReady ? formatSeconds(mt.runtime_s) : '—'}</td>
          <td class="num mono">${isReady ? formatInt(mt.triangles) : '—'}</td>
          <td>${isReady ? (mt.is_watertight ? '<span class="badge badge-emerald">Yes</span>' : `<span class="badge badge-amber">Open (${formatInt(mt.boundary_edges ?? 0)})</span>`) : '—'}</td>
          <td class="num mono">${isReady ? formatMetricNum(mt.confidence_mean, 3) : '—'}</td>
          <td class="num mono">${isReady ? formatMetricNum(mt.chamfer_error, 4) : '—'}</td>
          <td class="num mono">${isReady ? formatMetricNum(mt.hausdorff_p95, 4) : '—'}</td>
          <td class="num mono">${escapeHtml(memText)}</td>
          <td class="num mono">${isReady ? formatMb(mt.file_size_mb) : '—'}</td>
        </tr>
      `;
    })
    .join('');

  dom['comparison-tbody'].querySelectorAll('tr.is-ready').forEach((row) => {
    row.addEventListener('click', () => {
      selectShowcaseMethod(row.dataset.showcaseRow);
    });
  });
}

function selectShowcaseMethod(methodId) {
  const method = (state.showcase?.methods || []).find((m) => m.method_id === methodId);
  if (!method || method.status !== 'ready' || !method.glb_url) return;

  state.activeShowcaseMethod = method.method_id;
  renderShowcase();

  dom['active-method-bar'].classList.remove('is-hidden');
  dom['cmp-active-category'].textContent = (method.category || 'cpu').toUpperCase();
  dom['cmp-active-category'].className = `badge mono ${method.category === 'gpu' ? 'badge-amber' : 'badge-cyan'}`;
  dom['cmp-active-name'].textContent = method.display_name || method.method_id;
  dom['cmp-active-desc'].textContent = method.description || '';
  dom['cmp-active-cite'].textContent = method.citation || '';

  setViewerLabel(`${method.display_name || method.method_id} · Benchmark`);
  if (state.viewer) {
    mountViewerIn(dom['comparison-viewer-slot']);
    state.viewer
      .loadGlb(method.glb_url, { preserveCamera: state.comparisonHasLoadedMesh })
      .then(() => {
        state.comparisonHasLoadedMesh = true;
      })
      .catch(() => {});
  }
}

/* --------------------------------------------------------------------------
   Event Wiring
   -------------------------------------------------------------------------- */

function bindEvents() {
  // Brand & Tabs
  dom['brand-home'].addEventListener('click', (e) => {
    e.preventDefault();
    switchTab('workspace');
  });
  dom['tab-btn-workspace'].addEventListener('click', () => switchTab('workspace'));
  dom['tab-btn-comparison'].addEventListener('click', () => switchTab('comparison'));
  dom['btn-hero-compare'].addEventListener('click', () => switchTab('comparison'));

  // Mobile controls collapse
  dom['mobile-controls-toggle'].addEventListener('click', () => {
    const expanded = dom['mobile-controls-toggle'].getAttribute('aria-expanded') === 'true';
    dom['mobile-controls-toggle'].setAttribute('aria-expanded', String(!expanded));
    dom['control-rail-body'].classList.toggle('is-collapsed', expanded);
  });

  // Dropzone
  const dz = dom['dropzone'];
  dz.addEventListener('click', () => dom['file-input'].click());
  dz.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      dom['file-input'].click();
    }
  });
  ['dragenter', 'dragover'].forEach((evt) => {
    dz.addEventListener(evt, (e) => {
      e.preventDefault();
      dz.classList.add('is-dragover');
    });
  });
  ['dragleave', 'drop'].forEach((evt) => {
    dz.addEventListener(evt, (e) => {
      e.preventDefault();
      dz.classList.remove('is-dragover');
    });
  });
  dz.addEventListener('drop', (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) handleSelectedFile(file);
  });
  dom['file-input'].addEventListener('change', (e) => {
    const file = e.target.files?.[0];
    if (file) handleSelectedFile(file);
  });

  dom['btn-clear-file'].addEventListener('click', clearInputScan);
  dom['btn-load-sample'].addEventListener('click', handleLoadSample);
  dom['btn-hero-sample'].addEventListener('click', handleLoadSample);

  // Quality preset buttons
  document.querySelectorAll('[data-quality]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.quality = btn.dataset.quality;
      syncParamInputs();
    });
  });

  // Parameter sliders
  dom['param-outlier'].addEventListener('input', (e) => {
    state.params.outlier_std_ratio = Number(e.target.value);
    dom['val-outlier'].textContent = state.params.outlier_std_ratio.toFixed(2);
  });
  dom['param-density-trim'].addEventListener('input', (e) => {
    state.params.density_trim_quantile = Number(e.target.value);
    dom['val-density-trim'].textContent = state.params.density_trim_quantile.toFixed(3);
  });
  dom['param-voxel-scale'].addEventListener('input', (e) => {
    state.params.voxel_scale = Number(e.target.value);
    dom['val-voxel-scale'].textContent = `${state.params.voxel_scale.toFixed(2)}×`;
  });
  dom['param-bpa'].addEventListener('input', (e) => {
    state.params.bpa_multiplier = Number(e.target.value);
    dom['val-bpa'].textContent = `${state.params.bpa_multiplier.toFixed(2)}×`;
  });
  dom['param-smoothing'].addEventListener('input', (e) => {
    state.params.smoothing_iterations = Number(e.target.value);
    const s = Math.round(state.params.smoothing_iterations);
    dom['val-smoothing'].textContent = `${s} ${s === 1 ? 'iter' : 'iters'}`;
  });

  dom['btn-reset-params'].addEventListener('click', () => {
    state.params = { ...DEFAULT_PARAMS };
    state.quality = DEFAULT_PARAMS.quality;
    if (state.recommended) {
      applyRecommended(state.recommended);
      toast('Parameters reset to auto-profiled recommendations.');
    } else {
      syncParamInputs();
      toast('Parameters reset to defaults.');
    }
  });

  // Generate & Retry
  dom['btn-generate'].addEventListener('click', startGeneration);
  dom['btn-error-retry'].addEventListener('click', startGeneration);

  // Viewer Shading Toolbar
  document.querySelectorAll('[data-shading]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.shading;
      document.querySelectorAll('[data-shading]').forEach((b) => {
        const active = b.dataset.shading === mode;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-pressed', String(active));
      });
      dom['confidence-legend'].classList.toggle('is-hidden', mode !== 'confidence');
      state.viewer?.setShadingMode(mode);
    });
  });

  dom['btn-wireframe'].addEventListener('click', () => {
    const next = dom['btn-wireframe'].getAttribute('aria-pressed') !== 'true';
    dom['btn-wireframe'].setAttribute('aria-pressed', String(next));
    dom['btn-wireframe'].classList.toggle('is-active', next);
    state.viewer?.setWireframe(next);
  });

  dom['btn-reset-view'].addEventListener('click', () => {
    state.viewer?.resetCamera();
  });

  // Uncertainty Cutoff Slider
  dom['slider-confidence-cutoff'].addEventListener('input', (e) => {
    const val = Number(e.target.value) || 0;
    dom['val-confidence-cutoff'].textContent = val.toFixed(2);
    state.viewer?.setConfidenceThreshold(val);
  });

  dom['btn-reset-cutoff'].addEventListener('click', () => {
    dom['slider-confidence-cutoff'].value = '0';
    dom['val-confidence-cutoff'].textContent = '0.00';
    state.viewer?.setConfidenceThreshold(0);
  });

  // Collapse controls by default on very narrow viewports? Keep expanded so users see Sample button right away.
}

/* --------------------------------------------------------------------------
   Boot
   -------------------------------------------------------------------------- */

function init() {
  cacheDom();
  bindEvents();
  syncParamInputs();
  updateContextualParam();
  initViewer();
  loadHealth();
  loadShowcase(false);
}

init();
