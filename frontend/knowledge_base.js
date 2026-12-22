/**
 * AgentVerse - Maintainable Knowledge Base Workspace Module
 * Connects the existing "Knowledge Base" navigation destination to the
 * same-origin Controller /rag/* API without hand-editing the minified bundle.
 *
 * Security notes:
 * - Calls same-origin /rag/* routes only; never connects to Qdrant directly.
 * - Contains zero API keys, service tokens, or credentials.
 * - Escapes all dynamic/API-returned text before HTML insertion.
 * - Knowledge Base queries always use POST /rag/query (never general chat).
 */

(function () {
  const MOUNT_ID = 'av-kb-workspace';
  let mountedContainer = null;

  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function formatDate(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString();
  }

  async function parseJsonSafe(resp) {
    const text = await resp.text();
    try {
      return text ? JSON.parse(text) : {};
    } catch {
      return { detail: text || `HTTP ${resp.status}` };
    }
  }

  function setHiddenStub(container, hide) {
    Array.from(container.children).forEach((child) => {
      if (child.id === MOUNT_ID) return;
      if (hide) {
        if (!child.hasAttribute('data-av-kb-stub')) {
          child.setAttribute('data-av-kb-prev-display', child.style.display || '');
          child.setAttribute('data-av-kb-stub', 'true');
        }
        child.style.display = 'none';
      }
    });
  }

  function buildMarkup() {
    return `
      <div class="av-kb-root" id="${MOUNT_ID}">
        <div class="av-kb-header">
          <div>
            <h2 class="av-kb-title">Knowledge Base</h2>
            <p class="av-kb-subtitle">Upload documents, inspect indexing status, and ask grounded questions with source citations.</p>
          </div>
          <div class="av-kb-row">
            <span class="av-kb-badge" id="av-kb-overall-badge">CHECKING…</span>
            <button type="button" class="av-kb-btn secondary" id="av-kb-refresh-all">Refresh Status</button>
          </div>
        </div>

        <div class="av-kb-status-grid" id="av-kb-status-grid"></div>
        <div id="av-kb-status-banner"></div>

        <div class="av-kb-main-grid">
          <!-- Documents Column -->
          <section class="av-kb-panel">
            <div class="av-kb-panel-header">
              <h3 class="av-kb-panel-title">Documents</h3>
              <button type="button" class="av-kb-btn secondary" id="av-kb-refresh-docs">Refresh List</button>
            </div>
            <p class="av-kb-hint">Supported types: <strong>.pdf, .docx, .txt, .md, .csv</strong>. Uploaded content is treated as untrusted data.</p>

            <form class="av-kb-upload-form" id="av-kb-upload-form">
              <div class="av-kb-field">
                <label for="av-kb-files">Select File(s)</label>
                <input class="av-kb-input" type="file" id="av-kb-files" multiple accept=".pdf,.docx,.txt,.md,.csv" />
              </div>
              <div class="av-kb-row">
                <div class="av-kb-field">
                  <label for="av-kb-dept">Department</label>
                  <input class="av-kb-input" type="text" id="av-kb-dept" value="general" placeholder="general" />
                </div>
                <div class="av-kb-field">
                  <label for="av-kb-access">Access Level</label>
                  <select class="av-kb-select" id="av-kb-access">
                    <option value="public">public</option>
                    <option value="internal" selected>internal</option>
                    <option value="confidential">confidential</option>
                    <option value="restricted">restricted</option>
                  </select>
                </div>
              </div>
              <div class="av-kb-row" style="justify-content: space-between;">
                <label class="av-kb-checkbox">
                  <input type="checkbox" id="av-kb-replace" />
                  <span>Replace existing if duplicate</span>
                </label>
                <button type="submit" class="av-kb-btn" id="av-kb-upload-btn">Upload &amp; Index</button>
              </div>
              <div id="av-kb-progress-area" style="display:none;">
                <div class="av-kb-progress-wrap"><div class="av-kb-progress-bar" id="av-kb-progress-bar"></div></div>
                <p class="av-kb-hint" id="av-kb-progress-label" style="margin-top:0.35rem;">Uploading…</p>
              </div>
              <div id="av-kb-upload-results" class="av-kb-results-list"></div>
            </form>

            <div class="av-kb-row">
              <div class="av-kb-field" style="max-width:220px;">
                <label for="av-kb-filter-dept">Filter Department</label>
                <input class="av-kb-input" type="text" id="av-kb-filter-dept" placeholder="All departments" />
              </div>
            </div>

            <div id="av-kb-doc-error"></div>
            <div id="av-kb-doc-list">
              <div class="av-kb-empty">Loading indexed documents…</div>
            </div>
          </section>

          <!-- Ask the Knowledge Base Column -->
          <section class="av-kb-panel">
            <div class="av-kb-panel-header">
              <h3 class="av-kb-panel-title">Ask the Knowledge Base</h3>
              <span class="av-kb-badge">POST /rag/query</span>
            </div>
            <p class="av-kb-hint">Answers are grounded strictly in indexed documents. Normal chat remains separate.</p>

            <form id="av-kb-query-form" style="display:flex; flex-direction:column; gap:0.75rem;">
              <div class="av-kb-field">
                <label for="av-kb-query-input">Question</label>
                <textarea class="av-kb-textarea" id="av-kb-query-input" placeholder="Ask a question based on your uploaded documents…"></textarea>
              </div>
              <div class="av-kb-row">
                <div class="av-kb-field" style="max-width:120px;">
                  <label for="av-kb-topk">Top K</label>
                  <input class="av-kb-input" type="number" id="av-kb-topk" value="5" min="1" max="50" />
                </div>
                <div class="av-kb-field" style="max-width:150px;">
                  <label for="av-kb-threshold">Score Threshold</label>
                  <input class="av-kb-input" type="number" id="av-kb-threshold" value="0.35" min="0" max="1" step="0.05" />
                </div>
                <div style="margin-top:1.15rem;">
                  <button type="submit" class="av-kb-btn" id="av-kb-query-btn">Ask Knowledge Base</button>
                </div>
              </div>
            </form>

            <div id="av-kb-query-output" style="display:flex; flex-direction:column; gap:0.75rem;">
              <div class="av-kb-empty">Submit a question to retrieve grounded passages and citations.</div>
            </div>
          </section>
        </div>
      </div>
    `;
  }

  function renderHealth(root, health, fetchErr) {
    const overallBadge = root.querySelector('#av-kb-overall-badge');
    const grid = root.querySelector('#av-kb-status-grid');
    const banner = root.querySelector('#av-kb-status-banner');
    if (!overallBadge || !grid || !banner) return;

    if (fetchErr || !health) {
      overallBadge.className = 'av-kb-badge err';
      overallBadge.textContent = 'UNAVAILABLE';
      grid.innerHTML = `
        <div class="av-kb-status-card err">
          <span class="av-kb-status-label">RAG API</span>
          <span class="av-kb-status-value">Unavailable</span>
          <span class="av-kb-status-detail">${escapeHtml(fetchErr || 'Unable to reach /rag/health')}</span>
        </div>
      `;
      banner.innerHTML = `<div class="av-kb-alert err">Knowledge Base API is unreachable. Normal chat remains usable.</div>`;
      return;
    }

    const q = health.qdrant || {};
    const emb = health.ollama_embeddings || {};
    const llm = health.ollama_llm || {};
    const issues = [];

    if (!q.reachable) {
      issues.push(`Qdrant unavailable at ${q.url || 'configured host'}. Ensure Docker Desktop is running (with auto-start enabled) and run scripts/start_qdrant.ps1.`);
    }
    if (!emb.reachable && !llm.reachable) {
      issues.push(`Ollama unavailable at ${emb.url || llm.url || 'configured host'}. Start Ollama to enable embeddings and grounded answers.`);
    } else {
      if (emb.reachable && !emb.model_available) {
        issues.push(`Embedding model missing: run "ollama pull ${emb.model}".`);
      }
      if (llm.reachable && !llm.model_available) {
        issues.push(`Answer model missing: run "ollama pull ${llm.model}".`);
      }
    }

    const isHealthy = health.status === 'healthy';
    overallBadge.className = `av-kb-badge ${isHealthy ? 'ok' : 'warn'}`;
    overallBadge.textContent = isHealthy ? 'HEALTHY' : 'DEGRADED';

    const qCls = q.reachable ? 'ok' : 'err';
    const embCls = emb.reachable ? (emb.model_available ? 'ok' : 'warn') : 'err';
    const llmCls = llm.reachable ? (llm.model_available ? 'ok' : 'warn') : 'err';

    grid.innerHTML = `
      <div class="av-kb-status-card ok">
        <span class="av-kb-status-label">RAG API</span>
        <span class="av-kb-status-value">Mounted (/rag/*)</span>
        <span class="av-kb-status-detail">Collection: ${escapeHtml((health.config && health.config.qdrant_collection) || q.collection || '—')}</span>
      </div>
      <div class="av-kb-status-card ${qCls}">
        <span class="av-kb-status-label">Qdrant Vector DB</span>
        <span class="av-kb-status-value">${q.reachable ? 'Connected' : 'Unavailable'}</span>
        <span class="av-kb-status-detail">${q.reachable ? `${escapeHtml(q.url)} · ${escapeHtml(q.points_count || 0)} chunk(s)` : escapeHtml(q.error || q.url || 'Not reachable')}</span>
      </div>
      <div class="av-kb-status-card ${embCls}">
        <span class="av-kb-status-label">Embedding Model</span>
        <span class="av-kb-status-value">${emb.reachable ? (emb.model_available ? 'Ready' : 'Missing Model') : 'Ollama Down'}</span>
        <span class="av-kb-status-detail">${escapeHtml(emb.model || '—')} @ ${escapeHtml(emb.url || '—')}</span>
      </div>
      <div class="av-kb-status-card ${llmCls}">
        <span class="av-kb-status-label">Answer Model</span>
        <span class="av-kb-status-value">${llm.reachable ? (llm.model_available ? 'Ready' : 'Missing Model') : 'Ollama Down'}</span>
        <span class="av-kb-status-detail">${escapeHtml(llm.model || '—')} @ ${escapeHtml(llm.url || '—')}</span>
      </div>
    `;

    banner.innerHTML = issues.length > 0
      ? `<div class="av-kb-alert warn">${issues.map((m) => `<div>• ${escapeHtml(m)}</div>`).join('')}<div>Normal chat remains usable while RAG dependencies are unavailable.</div></div>`
      : '';
  }

  async function loadHealth(root) {
    try {
      const resp = await fetch('/rag/health', { cache: 'no-store' });
      const data = await parseJsonSafe(resp);
      if (!resp.ok) {
        renderHealth(root, null, data.detail || `HTTP ${resp.status}`);
        return;
      }
      renderHealth(root, data, null);
    } catch (e) {
      renderHealth(root, null, e.message || 'Network error');
    }
  }

  async function loadDocuments(root) {
    const listEl = root.querySelector('#av-kb-doc-list');
    const errEl = root.querySelector('#av-kb-doc-error');
    const deptFilter = (root.querySelector('#av-kb-filter-dept').value || '').trim();
    if (!listEl || !errEl) return;

    errEl.innerHTML = '';
    const qs = deptFilter ? `?department=${encodeURIComponent(deptFilter)}` : '';
    try {
      const resp = await fetch(`/rag/documents${qs}`, { cache: 'no-store' });
      const data = await parseJsonSafe(resp);
      if (!resp.ok) {
        listEl.innerHTML = '<div class="av-kb-empty">Unable to load documents.</div>';
        errEl.innerHTML = `<div class="av-kb-alert err">Failed to list documents: ${escapeHtml(data.detail || `HTTP ${resp.status}`)}</div>`;
        return;
      }

      const docs = Array.isArray(data.documents) ? data.documents : [];
      if (docs.length === 0) {
        listEl.innerHTML = '<div class="av-kb-empty">Knowledge base is empty. Upload supported documents above to index them.</div>';
        return;
      }

      listEl.innerHTML = `
        <div class="av-kb-table-wrap">
          <table class="av-kb-table">
            <thead>
              <tr>
                <th>Document</th>
                <th>Dept / Scope</th>
                <th>Chunks</th>
                <th>Pages</th>
                <th>Uploaded</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              ${docs.map((d) => `
                <tr>
                  <td>
                    <div style="font-weight:600;">${escapeHtml(d.document_name)}</div>
                    <div class="av-kb-mono" style="color:#64748b;">${escapeHtml(d.file_type || '')} · ${escapeHtml((d.document_id || '').slice(0, 12))}</div>
                  </td>
                  <td>
                    <div>${escapeHtml(d.department || 'general')}</div>
                    <div class="av-kb-mono" style="color:#94a3b8;">${escapeHtml(d.access_level || 'internal')}</div>
                  </td>
                  <td class="av-kb-mono">${escapeHtml(d.chunk_count)}</td>
                  <td class="av-kb-mono">${d.page_count !== null && d.page_count !== undefined ? escapeHtml(d.page_count) : '—'}</td>
                  <td class="av-kb-mono">${escapeHtml(formatDate(d.uploaded_at))}</td>
                  <td>
                    <button type="button" class="av-kb-btn danger" data-delete-id="${escapeHtml(d.document_id)}" data-delete-name="${escapeHtml(d.document_name)}">Delete</button>
                  </td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      `;

      listEl.querySelectorAll('[data-delete-id]').forEach((btn) => {
        btn.addEventListener('click', () => handleDelete(root, btn.getAttribute('data-delete-id'), btn.getAttribute('data-delete-name')));
      });
    } catch (e) {
      listEl.innerHTML = '<div class="av-kb-empty">Unable to load documents.</div>';
      errEl.innerHTML = `<div class="av-kb-alert err">Network error listing documents: ${escapeHtml(e.message)}</div>`;
    }
  }

  async function handleDelete(root, docId, docName) {
    const errEl = root.querySelector('#av-kb-doc-error');
    if (!docId) return;
    if (!window.confirm(`Delete "${docName || docId}" and all of its indexed chunks from Qdrant?`)) {
      return;
    }
    errEl.innerHTML = '';
    try {
      const resp = await fetch(`/rag/documents/${encodeURIComponent(docId)}`, { method: 'DELETE' });
      const data = await parseJsonSafe(resp);
      if (!resp.ok) {
        errEl.innerHTML = `<div class="av-kb-alert err">Delete failed for "${escapeHtml(docName)}": ${escapeHtml(data.detail || `HTTP ${resp.status}`)}</div>`;
        return;
      }
      errEl.innerHTML = `<div class="av-kb-alert ok">Deleted "${escapeHtml(docName)}" (${escapeHtml(data.deleted_chunks || 0)} chunk(s) removed).</div>`;
      await loadDocuments(root);
      await loadHealth(root);
    } catch (e) {
      errEl.innerHTML = `<div class="av-kb-alert err">Delete error: ${escapeHtml(e.message)}</div>`;
    }
  }

  function handleUpload(root, event) {
    event.preventDefault();
    const fileInput = root.querySelector('#av-kb-files');
    const dept = (root.querySelector('#av-kb-dept').value || 'general').trim();
    const accessLevel = (root.querySelector('#av-kb-access').value || 'internal').trim();
    const replaceExisting = root.querySelector('#av-kb-replace').checked;
    const uploadBtn = root.querySelector('#av-kb-upload-btn');
    const progArea = root.querySelector('#av-kb-progress-area');
    const progBar = root.querySelector('#av-kb-progress-bar');
    const progLabel = root.querySelector('#av-kb-progress-label');
    const resultsEl = root.querySelector('#av-kb-upload-results');

    resultsEl.innerHTML = '';
    if (!fileInput.files || fileInput.files.length === 0) {
      resultsEl.innerHTML = '<div class="av-kb-alert warn">Select at least one file (.pdf, .docx, .txt, .md, .csv) to upload.</div>';
      return;
    }

    const formData = new FormData();
    Array.from(fileInput.files).forEach((f) => formData.append('files', f));
    formData.append('department', dept);
    formData.append('access_level', accessLevel);
    formData.append('replace_existing', replaceExisting ? 'true' : 'false');

    uploadBtn.disabled = true;
    progArea.style.display = 'block';
    progBar.style.width = '0%';
    progLabel.textContent = 'Uploading file(s)…';

    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/rag/ingest', true);

    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) {
        const pct = Math.round((e.loaded / e.total) * 100);
        progBar.style.width = `${pct}%`;
        progLabel.textContent = pct < 100 ? `Uploading… ${pct}%` : 'Upload complete. Extracting, chunking, embedding, and indexing…';
      }
    };

    xhr.onload = async () => {
      uploadBtn.disabled = false;
      progArea.style.display = 'none';
      let data = {};
      try { data = JSON.parse(xhr.responseText || '{}'); } catch { data = { detail: xhr.responseText || `HTTP ${xhr.status}` }; }

      if (xhr.status >= 400) {
        resultsEl.innerHTML = `<div class="av-kb-alert err">Upload failed: ${escapeHtml(data.detail || `HTTP ${xhr.status}`)}</div>`;
        return;
      }

      const items = Array.isArray(data.results) ? data.results : [];
      resultsEl.innerHTML = items.map((r) => {
        const cls = r.status === 'error' ? 'err' : (r.status === 'skipped_duplicate' ? 'warn' : 'ok');
        let summary = `${r.document_name}: ${r.status}`;
        if (r.status === 'indexed' || r.status === 'updated') {
          summary += ` (${r.chunk_count} chunk(s))`;
        } else if (r.message) {
          summary += ` — ${r.message}`;
        } else if (r.error) {
          summary += ` — ${r.error}`;
        }
        return `<div class="av-kb-alert ${cls}">${escapeHtml(summary)}</div>`;
      }).join('');

      if (data.indexed_count > 0) {
        fileInput.value = '';
        await loadDocuments(root);
        await loadHealth(root);
      }
    };

    xhr.onerror = () => {
      uploadBtn.disabled = false;
      progArea.style.display = 'none';
      resultsEl.innerHTML = '<div class="av-kb-alert err">Network error during upload. Check that the Controller server is running.</div>';
    };

    xhr.send(formData);
  }

  async function handleQuery(root, event) {
    event.preventDefault();
    const input = root.querySelector('#av-kb-query-input');
    const topKVal = parseInt(root.querySelector('#av-kb-topk').value, 10) || 5;
    const thresholdVal = parseFloat(root.querySelector('#av-kb-threshold').value);
    const btn = root.querySelector('#av-kb-query-btn');
    const out = root.querySelector('#av-kb-query-output');

    const query = (input.value || '').trim();
    if (!query) {
      out.innerHTML = '<div class="av-kb-alert warn">Enter a question to query the knowledge base.</div>';
      return;
    }

    btn.disabled = true;
    out.innerHTML = '<div class="av-kb-empty">Searching indexed documents and generating grounded response…</div>';

    try {
      const resp = await fetch('/rag/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query,
          top_k: Math.max(1, Math.min(50, topKVal)),
          score_threshold: Number.isNaN(thresholdVal) ? 0.35 : Math.max(0, Math.min(1, thresholdVal)),
          generate_answer: true,
        }),
      });
      const data = await parseJsonSafe(resp);
      if (!resp.ok) {
        out.innerHTML = `<div class="av-kb-alert err">Knowledge Base query failed: ${escapeHtml(data.detail || `HTTP ${resp.status}`)}</div>`;
        return;
      }

      if (data.status === 'insufficient_context') {
        out.innerHTML = `
          <div class="av-kb-alert warn">
            <strong>Insufficient information in the indexed documents.</strong>
            <div style="margin-top:0.25rem;">${escapeHtml(data.answer || 'No relevant passages met the similarity threshold.')}</div>
          </div>
        `;
        return;
      }

      const sources = Array.isArray(data.sources) ? data.sources : [];
      const citationsHtml = sources.length > 0
        ? `
          <div style="font-size:0.75rem; font-weight:700; color:#94a3b8; text-transform:uppercase; letter-spacing:0.04em;">Citations (${sources.length})</div>
          <div class="av-kb-citations">
            ${sources.map((s) => {
              const locParts = [];
              if (s.page_number !== null && s.page_number !== undefined) locParts.push(`Page ${s.page_number}`);
              if (s.section) locParts.push(s.section);
              const loc = locParts.length ? ` · ${locParts.join(' · ')}` : '';
              return `
                <div class="av-kb-citation-card">
                  <div class="av-kb-citation-head">
                    <span>[${escapeHtml(s.source_index)}] ${escapeHtml(s.document_name)}${escapeHtml(loc)}</span>
                    <span class="av-kb-mono">score ${escapeHtml(Number(s.score || 0).toFixed(3))}</span>
                  </div>
                  ${s.snippet ? `<div class="av-kb-citation-snippet">${escapeHtml(s.snippet)}</div>` : ''}
                </div>
              `;
            }).join('')}
          </div>
        `
        : '<div class="av-kb-alert warn">No citations returned.</div>';

      out.innerHTML = `
        <div class="av-kb-answer-box" id="av-kb-answer-rendered"></div>
        <div class="av-kb-hint av-kb-mono">Model: ${escapeHtml(data.model || '—')} · Embed: ${escapeHtml(data.embedding_model || '—')} · ${escapeHtml(data.retrieved_chunks || 0)} chunk(s) · ${escapeHtml(data.processing_time_ms || 0)}ms</div>
        ${citationsHtml}
      `;
      const ansEl = out.querySelector('#av-kb-answer-rendered');
      if (ansEl) {
        if (window.AgentVerseMarkdown) {
          window.AgentVerseMarkdown.renderInto(ansEl, data.answer || '', {
            citations: sources,
            showSourcesFooter: false,
          });
        } else {
          ansEl.textContent = data.answer || '';
        }
      }
    } catch (e) {
      out.innerHTML = `<div class="av-kb-alert err">Network error querying knowledge base: ${escapeHtml(e.message)}</div>`;
    } finally {
      btn.disabled = false;
    }
  }

  function wireEvents(root) {
    root.querySelector('#av-kb-refresh-all').addEventListener('click', () => {
      loadHealth(root);
      loadDocuments(root);
    });
    root.querySelector('#av-kb-refresh-docs').addEventListener('click', () => loadDocuments(root));
    root.querySelector('#av-kb-filter-dept').addEventListener('change', () => loadDocuments(root));
    root.querySelector('#av-kb-upload-form').addEventListener('submit', (e) => handleUpload(root, e));
    root.querySelector('#av-kb-query-form').addEventListener('submit', (e) => handleQuery(root, e));
  }

  function unmountIfPresent() {
    const existing = document.getElementById(MOUNT_ID);
    if (existing) existing.remove();
    document.querySelectorAll('[data-av-kb-stub="true"]').forEach((el) => {
      el.style.display = el.getAttribute('data-av-kb-prev-display') || '';
      el.removeAttribute('data-av-kb-stub');
      el.removeAttribute('data-av-kb-prev-display');
    });
    mountedContainer = null;
  }

  function checkAndMount() {
    const headings = Array.from(document.querySelectorAll('h2'));
    const stubHeading = headings.find(
      (h) => h.textContent && h.textContent.trim() === 'Enterprise Knowledge Base'
    );
    if (!stubHeading) {
      unmountIfPresent();
      return;
    }

    // Target the outermost container of the Knowledge Base view (direct child of <main>
    // when present) so it fills the full workspace height/width matching Chat Workspace.
    let viewRoot = stubHeading.parentElement;
    const mainEl = stubHeading.closest('main');
    if (mainEl) {
      while (viewRoot && viewRoot.parentElement && viewRoot.parentElement !== mainEl) {
        viewRoot = viewRoot.parentElement;
      }
    } else if (stubHeading.parentElement && stubHeading.parentElement.parentElement) {
      viewRoot = stubHeading.parentElement.parentElement;
    }
    if (!viewRoot) return;

    const existing = document.getElementById(MOUNT_ID);
    if (existing && mountedContainer === viewRoot) return;

    unmountIfPresent();
    setHiddenStub(viewRoot, true);
    const wrapper = document.createElement('div');
    wrapper.innerHTML = buildMarkup();
    const root = wrapper.firstElementChild;
    viewRoot.appendChild(root);
    mountedContainer = viewRoot;

    wireEvents(root);
    loadHealth(root);
    loadDocuments(root);
  }

  const observer = new MutationObserver(() => {
    checkAndMount();
  });
  observer.observe(document.body, { childList: true, subtree: true });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', checkAndMount);
  } else {
    checkAndMount();
  }
})();
