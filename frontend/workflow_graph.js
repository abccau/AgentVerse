/**
 * AgentVerse - Configuration-Driven Completed Execution Trace Graph
 * Renders only recorded HTTP request/response events returned by the backend.
 * Contains no hard-coded IP addresses, ports, inferred worker types, or fabricated hops.
 */

(function () {
  // Store recorded traces keyed by request_id / session_id, query text, and chronological order
  const traceStore = new Map();
  const traceHistory = [];
  let latestTraceEntry = null;

  // 1. Capture /api/v1/query responses (including error responses carrying trace data)
  const originalFetch = window.fetch;
  window.fetch = async function (...args) {
    const response = await originalFetch.apply(this, args);
    try {
      const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url ? args[0].url : '');
      if (url.includes('/api/v1/query')) {
        const cloned = response.clone();
        cloned.json().then((data) => {
          const entry = {
            request_id: (data && (data.request_id || data.session_id)) ? String(data.request_id || data.session_id).trim() : null,
            query: (data && data.query) ? String(data.query).trim() : null,
            status: (data && data.status) ? String(data.status) : (response.ok ? 'COMPLETED' : 'ERROR'),
            trace: (data && data.trace && typeof data.trace === 'object') ? data.trace : null,
            provenance: (data && data.provenance && typeof data.provenance === 'object') ? data.provenance : null,
            diagnostics: (data && data.diagnostics && typeof data.diagnostics === 'object') ? data.diagnostics : null,
            plan: (data && data.plan && typeof data.plan === 'object') ? data.plan : null,
            evaluations: (data && Array.isArray(data.evaluations)) ? data.evaluations : [],
          };

          if (entry.request_id) {
            traceStore.set(entry.request_id, entry);
            traceStore.set(entry.request_id.toLowerCase(), entry);
            traceStore.set(entry.request_id.toUpperCase(), entry);
          }
          if (entry.query) {
            traceStore.set(`q:${entry.query.toLowerCase()}`, entry);
          }
          traceHistory.push(entry);
          latestTraceEntry = entry;

          setTimeout(injectTraceControls, 100);
          setTimeout(injectTraceControls, 300);
          setTimeout(injectTraceControls, 700);
          setTimeout(injectTraceControls, 1500);
        }).catch(() => { });
      }
    } catch (e) {
      console.warn('[ExecutionTrace] fetch interceptor error:', e);
    }
    return response;
  };

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function formatDuration(ms) {
    if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return '—';
    const num = Number(ms);
    if (num >= 1000) return `${(num / 1000).toFixed(2)}s`;
    return `${num.toFixed(1)}ms`;
  }

  function outcomeClass(outcome) {
    const o = String(outcome || '').toLowerCase();
    if (o === 'success' || o === 'completed') return 'ok';
    if (o === 'timeout') return 'timeout';
    if (o === 'error' || o === 'failed') return 'err';
    if (o === 'partial') return 'partial';
    return 'neutral';
  }

  function outcomeLabel(outcome) {
    const o = String(outcome || 'unknown').toUpperCase();
    return o;
  }

  function pairEventsByCall(events) {
    const byCallId = new Map();
    const order = [];
    (events || []).forEach((ev) => {
      const cid = ev.call_id || ev.event_id;
      if (!byCallId.has(cid)) {
        byCallId.set(cid, { call_id: cid, request: null, response: null });
        order.push(cid);
      }
      const pair = byCallId.get(cid);
      if (ev.event_type === 'request') {
        pair.request = ev;
      } else if (ev.event_type === 'response') {
        pair.response = ev;
      }
    });
    return order.map((cid) => byCallId.get(cid));
  }

  function parseMs(iso) {
    if (!iso) return null;
    const t = Date.parse(iso);
    return Number.isNaN(t) ? null : t;
  }

  // Single-pass syntax highlighter for assistant code blocks (presentation only)
  function highlightSyntax(code) {
    if (!code) return '';
    const tokenRegex = /(#.*$|\/\/.*$)|("""[\s\S]*?"""|'''[\s\S]*?'''|"[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*')|\b(def|return|class|import|from|as|for|in|while|if|elif|else|try|except|finally|with|pass|break|continue|lambda|async|await|None|True|False|const|let|var|function)\b|\b(print|len|range|enumerate|dict|list|set|int|str|bool|float|map|filter|type|self)\b|\b(\d+(?:\.\d+)?)\b|\b([a-zA-Z_]\w*)(?=\()|([<>&])/gm;

    return code.replace(tokenRegex, (match, comment, str, kw, builtin, num, fn, htmlChar) => {
      if (comment) return `<span class="av-syntax-com">${escapeHtml(comment)}</span>`;
      if (str) return `<span class="av-syntax-str">${escapeHtml(str)}</span>`;
      if (kw) return `<span class="av-syntax-kw">${escapeHtml(kw)}</span>`;
      if (builtin) return `<span class="av-syntax-builtin">${escapeHtml(builtin)}</span>`;
      if (num) return `<span class="av-syntax-num">${escapeHtml(num)}</span>`;
      if (fn) return `<span class="av-syntax-fn">${escapeHtml(fn)}</span>`;
      if (htmlChar) {
        if (htmlChar === '<') return '&lt;';
        if (htmlChar === '>') return '&gt;';
        if (htmlChar === '&') return '&amp;';
      }
      return escapeHtml(match);
    });
  }

  function renderMarkdownToHtml(md) {
    if (!md) return '';
    const codeBlocks = [];
    let processed = md.replace(/```([a-zA-Z0-9_\-\+]*)\n([\s\S]*?)```/g, (match, lang, code) => {
      const idx = codeBlocks.length;
      const language = escapeHtml((lang || 'TEXT').toUpperCase());
      const highlighted = highlightSyntax(code.trim());
      codeBlocks.push(`
        <div class="av-code-card">
          <div class="av-code-topbar">
            <div class="av-code-badge">
              <span class="av-lang-dot"></span>
              <span>${language}</span>
            </div>
            <button type="button" class="av-copy-code-btn" onclick="window.avCopyCode(this)">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
                <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
              </svg>
              <span>Copy Code</span>
            </button>
          </div>
          <pre class="av-code-pre"><code>${highlighted}</code></pre>
        </div>
      `);
      return `__AV_CODE_BLOCK_${idx}__`;
    });

    processed = processed.replace(/^#### (.*$)/gim, '<h5 class="av-resp-h4">$1</h5>');
    processed = processed.replace(/^### (.*$)/gim, '<h4 class="av-resp-h3">$1</h4>');
    processed = processed.replace(/^## (.*$)/gim, '<h3 class="av-resp-h2">$1</h3>');
    processed = processed.replace(/^# (.*$)/gim, '<h2 class="av-resp-h1">$1</h2>');
    processed = processed.replace(/\*\*([^*]+)\*\*/g, '<strong class="av-resp-bold">$1</strong>');
    processed = processed.replace(/`([^`\n]+)`/g, '<code class="av-resp-inline-code">$1</code>');
    processed = processed.replace(/^[\*\-] (.*$)/gim, '<div class="av-resp-bullet"><span class="av-bullet-dot"></span><span>$1</span></div>');
    processed = processed.replace(/^\d+\.\s+(.*$)/gim, '<div class="av-resp-bullet"><span class="av-bullet-dot"></span><span>$1</span></div>');

    const lines = processed.split('\n');
    const formattedLines = [];
    for (let line of lines) {
      line = line.trim();
      if (!line) continue;
      if (line.startsWith('__AV_CODE_BLOCK_') || line.startsWith('<h') || line.startsWith('<div class="av-resp-bullet"')) {
        formattedLines.push(line);
      } else {
        formattedLines.push(`<p>${line}</p>`);
      }
    }
    processed = formattedLines.join('\n');
    codeBlocks.forEach((blockHtml, idx) => {
      processed = processed.replace(`__AV_CODE_BLOCK_${idx}__`, blockHtml);
    });
    return processed;
  }

  window.avCopyCode = function (btn) {
    const card = btn.closest('.av-code-card');
    if (!card) return;
    const pre = card.querySelector('pre');
    if (!pre) return;
    navigator.clipboard.writeText(pre.innerText).then(() => {
      const span = btn.querySelector('span');
      if (span) {
        const orig = span.textContent;
        span.textContent = 'Copied!';
        btn.style.color = '#34d399';
        btn.style.borderColor = 'rgba(52, 211, 153, 0.4)';
        setTimeout(() => {
          span.textContent = orig;
          btn.style.color = '';
          btn.style.borderColor = '';
        }, 2000);
      }
    });
  };

  function formatResponseElement(el) {
    if (!el || el._avFormatted) return;
    const raw = el.innerText || el.textContent || '';
    if (!raw.trim()) return;
    el.innerHTML = renderMarkdownToHtml(raw);
    el.classList.remove('whitespace-pre-wrap');
    el.classList.add('av-formatted-content');
    el._avFormatted = true;
  }

  function copyTextToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(() => fallbackCopyText(text));
    }
    return fallbackCopyText(text);
  }

  function fallbackCopyText(text) {
    return new Promise((resolve) => {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch (_) { }
      document.body.removeChild(ta);
      resolve();
    });
  }

  const COPY_ICON_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>';
  const CHECK_ICON_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#34d399" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>';

  function injectUserCopyButtons() {
    document.querySelectorAll('div.flex.gap-4.justify-end.animate-fade-in').forEach((row) => {
      const bubble = row.querySelector('div.rounded-2xl.relative');
      if (!bubble) return;
      const textEl = bubble.querySelector('.whitespace-pre-wrap, .av-formatted-content, .font-sans');
      if (!textEl) return;

      // Capture raw question text once and ensure it stays selectable
      if (typeof bubble._avRawUserText !== 'string') {
        bubble._avRawUserText = (textEl.textContent || '').trim();
      }
      textEl.classList.add('av-selectable-text');

      if (bubble.querySelector('.av-user-copy-btn')) return;

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'av-user-copy-btn';
      btn.title = 'Copy question';
      btn.setAttribute('aria-label', 'Copy question');
      btn.innerHTML = COPY_ICON_SVG;
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const textToCopy = bubble._avRawUserText || (textEl.textContent || '').trim();
        copyTextToClipboard(textToCopy).then(() => {
          btn.innerHTML = CHECK_ICON_SVG;
          btn.classList.add('copied');
          setTimeout(() => {
            btn.innerHTML = COPY_ICON_SVG;
            btn.classList.remove('copied');
          }, 2000);
        });
      });
      bubble.appendChild(btn);
    });
  }

  // 2. Attach completed execution trace summary & modal trigger after each rendered answer
  function injectTraceControls() {
    // Add copy buttons & text selection on user question bubbles first (before any formatting)
    injectUserCopyButtons();

    document.querySelectorAll('button').forEach((btn) => {
      if (btn.textContent && btn.textContent.includes('View Execution Plan')) {
        const card = btn.closest('.rounded-2xl, [class*="border"]');
        if (card) {
          card.style.setProperty('display', 'none', 'important');
          card.classList.add('av-hidden-breakdown');
          card.setAttribute('data-breakdown-card', 'true');
        }
      }
    });

    document.querySelectorAll('.whitespace-pre-wrap').forEach((el) => {
      // Never rewrite user question bubbles as markdown; keep them verbatim and selectable
      if (el.closest('div.flex.gap-4.justify-end.animate-fade-in')) {
        el.classList.add('av-selectable-text');
        return;
      }
      el.classList.add('av-selectable-text');
      if (!el._avFormatted) {
        formatResponseElement(el);
      }
    });

    const allSpans = Array.from(document.querySelectorAll('span, div, h3'));
    const breakdownTitles = allSpans.filter(
      (el) => el.textContent && el.textContent.trim() === 'Multi-Agent Execution Breakdown'
    );

    breakdownTitles.forEach((titleEl, idx) => {
      const breakdownCard = titleEl.closest('.rounded-2xl, [class*="border"]');
      if (!breakdownCard) return;

      breakdownCard.style.setProperty('display', 'none', 'important');
      breakdownCard.classList.add('av-hidden-breakdown');
      breakdownCard.setAttribute('data-breakdown-card', 'true');

      const parentMsg = breakdownCard.parentElement;
      if (!parentMsg) return;

      const existingBar = parentMsg.querySelector('.av-workflow-action-bar');
      if (existingBar && existingBar._boundEntry) {
        const contentEl = parentMsg.querySelector('.whitespace-pre-wrap');
        if (contentEl && !contentEl._avFormatted) {
          formatResponseElement(contentEl);
        }
        return;
      }
      if (existingBar) existingBar.remove();

      // Match trace strictly by session/request ID, chronological index, or preceding prompt text.
      // Never infer worker type from answer text or code fences.
      let matchedEntry = null;
      let cardSessionId = null;
      const spans = breakdownCard.querySelectorAll('span');
      for (const sp of spans) {
        const txt = (sp.textContent || '').trim();
        if (txt.startsWith('Session:')) {
          cardSessionId = txt.replace(/^Session:\s*/, '').replace(/Status.*$/, '').trim();
          break;
        }
      }
      if (!cardSessionId) {
        const text = breakdownCard.textContent || '';
        const m = text.match(/Session:\s*([0-9a-fA-F\-]{36}|[a-zA-Z0-9\-_]+)/);
        if (m && m[1]) {
          cardSessionId = m[1].replace(/Status.*$/, '').trim();
        }
      }

      if (cardSessionId) {
        matchedEntry = traceStore.get(cardSessionId)
          || traceStore.get(cardSessionId.toLowerCase())
          || traceStore.get(cardSessionId.toUpperCase());
      }
      if (!matchedEntry && traceHistory[idx]) {
        matchedEntry = traceHistory[idx];
      }
      if (!matchedEntry) {
        let prev = parentMsg.previousElementSibling;
        while (prev) {
          const promptEl = prev.querySelector('.whitespace-pre-wrap') || prev.querySelector('p');
          if (promptEl && promptEl.textContent.trim()) {
            const key = `q:${promptEl.textContent.trim().toLowerCase()}`;
            if (traceStore.has(key)) {
              matchedEntry = traceStore.get(key);
              break;
            }
          }
          prev = prev.previousElementSibling;
        }
      }
      if (!matchedEntry) {
        matchedEntry = latestTraceEntry;
      }

      const contentEl = parentMsg.querySelector('.whitespace-pre-wrap');
      if (contentEl && !contentEl._avFormatted) {
        formatResponseElement(contentEl);
      }

      const actionBar = document.createElement('div');
      actionBar.className = 'av-workflow-action-bar';
      actionBar._boundEntry = matchedEntry || { trace: null };

      const trace = matchedEntry ? matchedEntry.trace : null;
      const prov = matchedEntry ? matchedEntry.provenance : null;
      const diag = matchedEntry ? matchedEntry.diagnostics : null;
      const evaluations = (matchedEntry && Array.isArray(matchedEntry.evaluations)) ? matchedEntry.evaluations : [];
      const events = (trace && Array.isArray(trace.events)) ? trace.events : [];
      const calls = pairEventsByCall(events);
      const nodes = (trace && Array.isArray(trace.nodes)) ? trace.nodes : [];
      const undispatched = (trace && Array.isArray(trace.undispatched_steps)) ? trace.undispatched_steps : [];
      const workerNodes = nodes.filter((n) => n.role === 'worker service');
      const statusText = trace ? outcomeLabel(trace.status) : 'UNAVAILABLE';
      const statusCls = trace ? outcomeClass(trace.status) : 'neutral';

      // Truthful provenance badge (never displays "verified" or "web grounded" without evidence)
      let provBadgeHtml = '';
      if (prov) {
        let pLabel = 'LOCAL MODEL ONLY';
        let pCls = 'neutral';
        if ((prov.knowledge_basis === 'web_grounded' || prov.knowledge_basis === 'web_evidence') && prov.web_search_status === 'completed') {
          const backendSuffix = prov.backend ? ` · ${String(prov.backend).toUpperCase()}` : '';
          pLabel = prov.knowledge_basis === 'web_evidence'
            ? `WEB EVIDENCE (DDGS${backendSuffix})`
            : `WEB SEARCH (DDGS${backendSuffix})`;
          pCls = 'ok';
        } else if (prov.knowledge_basis === 'mixed') {
          pLabel = 'LOCAL + SUPPLIED SOURCES';
          pCls = 'partial';
        } else if (prov.web_search_status === 'unavailable') {
          pLabel = 'WEB SEARCH UNAVAILABLE';
          pCls = 'timeout';
        } else if (prov.web_search_status === 'disabled') {
          pLabel = 'WEB SEARCH DISABLED (LOCAL ONLY)';
          pCls = 'timeout';
        } else if (prov.web_search_status === 'failed') {
          pLabel = 'WEB SEARCH FAILED';
          pCls = 'err';
        }
        const cutoffStr = prov.knowledge_as_of ? `cutoff: ${prov.knowledge_as_of}` : 'cutoff: unknown';
        provBadgeHtml = `<span class="av-hud-badge ${pCls}" title="${escapeHtml(prov.verification_note || cutoffStr)}">${escapeHtml(pLabel)}</span>`;
      }

      const hud = document.createElement('div');
      hud.className = 'av-agent-network-hud';

      if (!trace || events.length === 0) {
        hud.innerHTML = `
          <div class="av-hud-header">
            <div class="av-hud-title">
              <span class="av-hud-dot-static neutral"></span>
              <span>Completed Execution Trace</span>
            </div>
            <span class="av-hud-badge neutral">TRACE UNAVAILABLE</span>
          </div>
          <div class="av-trace-empty">Trace unavailable — no recorded HTTP events were returned for this query.</div>
        `;
      } else {
        const servicesSummary = workerNodes.length > 0
          ? workerNodes.map((n) => escapeHtml(n.service_id)).join(', ')
          : 'None dispatched';
        const endpointsSummary = workerNodes.length > 0
          ? workerNodes.map((n) => escapeHtml(n.endpoint)).join(', ')
          : escapeHtml(trace.controller_endpoint || 'unavailable');

        const overrides = (diag && Array.isArray(diag.overrides) && diag.overrides.length > 0)
          ? ` · guards: ${escapeHtml(diag.overrides.join(', '))}`
          : '';
        const diagHtml = diag
          ? `<div class="av-hud-note">Mode: <strong>${escapeHtml(diag.requested_mode || 'auto')}</strong> (${escapeHtml(diag.response_mode_source || 'auto')}) · Format: <strong>${escapeHtml(diag.response_mode || 'conversation')}</strong> · Intent: <strong>${escapeHtml(diag.validated_intent || diag.planner_intent || 'n/a')}</strong>${(diag.planner_intent && diag.validated_intent && diag.planner_intent !== diag.validated_intent) ? ` (raw: ${escapeHtml(diag.planner_intent)})` : ''} · Web search: <strong>${escapeHtml(diag.web_search_status || 'n/a')}</strong>${overrides}</div>`
          : '';

        hud.innerHTML = `
          <div class="av-hud-header">
            <div class="av-hud-title">
              <span class="av-hud-dot-static ${statusCls}"></span>
              <span>Completed Execution Trace</span>
            </div>
            <div style="display:flex; gap:0.4rem; flex-wrap:wrap; align-items:center;">
              ${provBadgeHtml}
              <span class="av-hud-badge ${statusCls}">${escapeHtml(statusText)} · ${escapeHtml(formatDuration(trace.total_duration_ms))}</span>
            </div>
          </div>
          <div class="av-hud-grid">
            <div class="av-hud-item">
              <span class="av-hud-label">CALLED WORKER SERVICE(S)</span>
              <span class="av-hud-val agent-name">${servicesSummary}</span>
            </div>
            <div class="av-hud-item">
              <span class="av-hud-label">CONFIGURED ENDPOINT(S)</span>
              <span class="av-hud-val ip-name font-mono">${endpointsSummary}</span>
            </div>
            <div class="av-hud-item">
              <span class="av-hud-label">RECORDED HTTP CALLS</span>
              <span class="av-hud-val">${calls.length} call${calls.length === 1 ? '' : 's'} (${events.length} events)</span>
            </div>
            <div class="av-hud-item">
              <span class="av-hud-label">NOT DISPATCHED STEPS</span>
              <span class="av-hud-val">${undispatched.length}</span>
            </div>
          </div>
          ${diagHtml}
          <div class="av-hud-note">Configured endpoints only (not verified remote peer identity). Transport outcomes only.</div>
        `;
      }
      actionBar.appendChild(hud);

      // Render DDGS candidate web search evidence when actually returned
      if (prov && (prov.knowledge_basis === 'web_grounded' || prov.knowledge_basis === 'web_evidence') && prov.web_search_status === 'completed') {
        const citList = Array.isArray(prov.citations) ? prov.citations : [];
        if (citList.length > 0) {
          const webBox = document.createElement('div');
          webBox.className = 'av-web-grounding-box';
          const tsLabel = prov.retrieved_at ? ` · Retrieved ${escapeHtml(prov.retrieved_at)}` : '';
          const backendLabel = prov.backend ? ` (${escapeHtml(prov.backend)})` : '';
          const provName = prov.provider ? escapeHtml(String(prov.provider).toUpperCase()) : 'DDGS';
          const provLabel = prov.model_id
            ? `Authored by ${escapeHtml(prov.model_id)} · ${provName}${backendLabel}${tsLabel}`
            : `Provider: ${provName}${backendLabel}${tsLabel}`;

          const citsHtml = `
            <div class="av-web-cits">
              ${citList.map((c, ci) => {
                const rawUrl = String(c.url || '').trim();
                const safeUrl = /^https?:\/\//i.test(rawUrl) ? rawUrl : '';
                const title = escapeHtml(c.title || c.reference_label || safeUrl || `Source ${ci + 1}`);
                const domain = c.domain ? ` <span class="av-cell-sub">(${escapeHtml(c.domain)})</span>` : '';
                const pub = c.published_at ? ` <span class="av-cell-sub">· ${escapeHtml(c.published_at)}</span>` : '';
                const snippet = c.snippet ? `<div class="av-cell-sub">${escapeHtml(c.snippet)}</div>` : '';
                const linkHtml = safeUrl
                  ? `<a class="av-web-cit-link" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">[${ci + 1}] ${title}${domain}${pub}</a>`
                  : `<span class="av-web-cit-link">[${ci + 1}] ${title}${domain}${pub}</span>`;
                return `<div>${linkHtml}${snippet}</div>`;
              }).join('')}
            </div>
          `;

          webBox.innerHTML = `
            <div class="av-hud-header">
              <span class="av-hud-title">Web Search Evidence (DDGS)</span>
              <span class="av-cell-sub">${provLabel}</span>
            </div>
            ${citsHtml}
          `;

          actionBar.appendChild(webBox);
        }
      }

      if (trace && events.length > 0) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'av-workflow-btn';
        btn.innerHTML = `
          <span>View Completed Execution Trace (${calls.length} HTTP call${calls.length === 1 ? '' : 's'})</span>
          <span class="av-btn-badge">Recorded Events</span>
        `;
        const immutableTrace = trace;
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          openTraceModal(immutableTrace);
        });
        actionBar.appendChild(btn);
      }

      // Render distinct post-generation Report Verification cards (kept separate from report citations)
      evaluations.forEach((ev) => {
        const evStatus = String(ev.status || 'unavailable').toLowerCase();
        const evCls = evStatus === 'passed' ? 'ok' : (evStatus === 'failed' ? 'err' : (evStatus === 'passed_with_caveats' ? 'partial' : 'timeout'));
        const evLabel = evStatus.replace(/_/g, ' ').toUpperCase();
        const claims = Array.isArray(ev.claim_assessments) ? ev.claim_assessments : [];
        const evSources = Array.isArray(ev.sources) ? ev.sources : [];
        const lims = Array.isArray(ev.limitations) ? ev.limitations : [];

        const evBox = document.createElement('div');
        evBox.className = `av-eval-box ${evCls}`;
        const countsText = `Checked: ${ev.claims_checked || 0} · Supported: ${ev.claims_supported || 0} · Contradicted: ${ev.claims_contradicted || 0} · Unverified: ${ev.claims_unverified || 0}`;

        const claimsHtml = claims.length > 0
          ? `<div class="av-eval-claims">${claims.map((c) => {
              const cCls = c.status === 'supported' ? 'ok' : (c.status === 'contradicted' ? 'err' : 'partial');
              return `<div class="av-eval-claim"><span class="av-outcome-pill ${cCls}">${escapeHtml(String(c.status).replace(/_/g, ' '))}</span> <strong>${escapeHtml(c.claim)}</strong><div class="av-cell-sub">${escapeHtml(c.rationale || '')}</div></div>`;
            }).join('')}</div>`
          : '';

        const srcHtml = evSources.length > 0
          ? `<div class="av-web-cits"><div class="av-hud-label">Evaluator Search Sources (separate from report citations)</div>${evSources.map((s, si) => {
              const u = String(s.url || '').trim();
              const safeUrl = /^https?:\/\//i.test(u) ? u : '';
              const t = escapeHtml(s.title || safeUrl || `Source ${si + 1}`);
              return safeUrl ? `<a class="av-web-cit-link" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">[E${si + 1}] ${t}</a>` : `<span class="av-web-cit-link">[E${si + 1}] ${t}</span>`;
            }).join('')}</div>`
          : '';

        evBox.innerHTML = `
          <div class="av-hud-header">
            <span class="av-hud-title">Report Verification (Search Evaluator)</span>
            <span class="av-hud-badge ${evCls}">${escapeHtml(evLabel)}</span>
          </div>
          <div class="av-cell-sub">${escapeHtml(countsText)}${ev.verification_mode ? ` · ${escapeHtml(ev.verification_mode)}` : ''}</div>
          ${ev.unavailable_reason ? `<div class="av-eval-note">${escapeHtml(ev.unavailable_reason)}</div>` : ''}
          ${claimsHtml}
          ${srcHtml}
          ${lims.length > 0 ? `<div class="av-hud-note">${lims.map((l) => `• ${escapeHtml(l)}`).join('<br>')}</div>` : ''}
          ${ev.repair_recommendation ? `<div class="av-eval-note">Recommendation: ${escapeHtml(ev.repair_recommendation)}</div>` : ''}
        `;

        actionBar.appendChild(evBox);
      });

      let insertAfterEl = breakdownCard;
      if (breakdownCard.nextElementSibling && breakdownCard.nextElementSibling.textContent.includes('Sources Cited')) {
        insertAfterEl = breakdownCard.nextElementSibling;
      }
      if (insertAfterEl.nextElementSibling) {
        parentMsg.insertBefore(actionBar, insertAfterEl.nextElementSibling);
      } else {
        parentMsg.appendChild(actionBar);
      }
    });
  }

  function renderNodeCard(node) {
    const srcLabel = node.address_source === 'controller_listener'
      ? 'Listener address'
      : (node.address_source === 'configured_registry' ? 'Configured registry' : 'Address unavailable');
    return `
      <div class="av-node-card">
        <div class="av-node-header">
          <span class="av-node-badge">${escapeHtml(node.role || 'service')}</span>
        </div>
        <div class="av-node-name">${escapeHtml(node.label || node.service_id)}</div>
        <div class="av-node-ip">${escapeHtml(node.endpoint || 'unavailable')}</div>
        <div class="av-node-role">${escapeHtml(srcLabel)}</div>
      </div>
    `;
  }

  function renderCallLink(callPair) {
    const req = callPair.request;
    const resp = callPair.response;
    const outcome = resp ? resp.outcome : 'sent';
    const cls = outcomeClass(outcome);
    const reqText = req ? `→ ${req.http_method} ${req.path}` : '→ request';
    let respText = '← awaiting response';
    if (resp) {
      const statusPart = resp.http_status !== null && resp.http_status !== undefined
        ? `HTTP ${resp.http_status}`
        : outcome.toUpperCase();
      respText = `← ${statusPart} · ${formatDuration(resp.duration_ms)}`;
    }
    const stepBadge = (req && req.step_id) || (resp && resp.step_id);
    return `
      <div class="av-link-pair">
        ${stepBadge ? `<span class="av-step-pill">step: ${escapeHtml(stepBadge)}</span>` : ''}
        <span class="av-rest-pill post">${escapeHtml(reqText)}</span>
        <span class="av-rest-pill resp-${cls}">${escapeHtml(respText)}</span>
      </div>
    `;
  }

  function renderTopologyHtml(trace, calls) {
    const nodes = Array.isArray(trace.nodes) ? trace.nodes : [];
    const nodesByService = new Map();
    nodes.forEach((n) => {
      if (!nodesByService.has(n.service_id)) nodesByService.set(n.service_id, n);
    });

    const controllerNode = nodesByService.get('controller');
    const plannerCalls = calls.filter((c) => c.request && c.request.to_service === 'planner');
    const orchCalls = calls.filter((c) => c.request && c.request.to_service === 'orchestrator');
    const workerCalls = calls.filter(
      (c) => c.request && c.request.from_service === 'orchestrator' && c.request.to_service !== 'orchestrator'
    );

    const plannerNode = nodesByService.get('planner');
    const orchNode = nodesByService.get('orchestrator');

    // Parallel worker branch rows — each actual dispatched call gets its own branch row
    const workerBranchesHtml = workerCalls.length > 0
      ? `
        <div class="av-topology-col av-workers-col">
          ${workerCalls.map((wc) => {
            const targetNode = nodesByService.get(wc.request.to_service) || {
              service_id: wc.request.to_service,
              label: wc.request.to_service,
              endpoint: wc.request.to_endpoint || 'unavailable',
              role: 'worker service',
              address_source: 'unavailable',
            };
            return `
              <div class="av-worker-branch">
                ${renderCallLink(wc)}
                ${renderNodeCard(targetNode)}
              </div>
            `;
          }).join('')}
        </div>
      `
      : '';

    const controlColHtml = (plannerNode || orchNode)
      ? `
        <div class="av-topology-col av-control-col">
          ${plannerNode ? `
            <div class="av-worker-branch">
              ${plannerCalls.map((pc) => renderCallLink(pc)).join('')}
              ${renderNodeCard(plannerNode)}
            </div>
          ` : ''}
          ${orchNode ? `
            <div class="av-worker-branch">
              ${orchCalls.map((oc) => renderCallLink(oc)).join('')}
              ${renderNodeCard(orchNode)}
            </div>
          ` : ''}
        </div>
      `
      : '';

    return `
      <div class="av-topology-grid">
        ${controllerNode ? `<div class="av-topology-col">${renderNodeCard(controllerNode)}</div>` : ''}
        ${controlColHtml}
        ${workerBranchesHtml}
      </div>
    `;
  }

  function renderTimelineHtml(trace, calls) {
    if (!calls.length) {
      return '<div class="av-trace-empty">No HTTP calls were recorded.</div>';
    }
    const baseStart = parseMs(trace.started_at);
    const baseEnd = parseMs(trace.completed_at);
    const totalSpan = (baseStart !== null && baseEnd !== null && baseEnd > baseStart)
      ? (baseEnd - baseStart)
      : Math.max(1, Number(trace.total_duration_ms) || 1);

    return `
      <div class="av-timeline-list">
        ${calls.map((c) => {
          const req = c.request || c.response;
          const resp = c.response;
          const sMs = parseMs(req.started_at);
          const eMs = resp ? parseMs(resp.completed_at) : null;
          let leftPct = 0;
          let widthPct = 100;
          if (baseStart !== null && sMs !== null) {
            leftPct = Math.max(0, Math.min(98, ((sMs - baseStart) / totalSpan) * 100));
            const dur = (eMs !== null && eMs >= sMs)
              ? (eMs - sMs)
              : (resp && resp.duration_ms ? Number(resp.duration_ms) : 0);
            widthPct = Math.max(2, Math.min(100 - leftPct, (dur / totalSpan) * 100));
          }
          const outcome = resp ? resp.outcome : 'sent';
          const cls = outcomeClass(outcome);
          const statusStr = resp
            ? (resp.http_status !== null && resp.http_status !== undefined ? `HTTP ${resp.http_status} · ${outcome.toUpperCase()}` : outcome.toUpperCase())
            : 'SENT';
          return `
            <div class="av-timeline-row">
              <div class="av-timeline-meta">
                <div class="av-timeline-title">
                  ${req.step_id ? `<span class="av-step-pill">${escapeHtml(req.step_id)}</span>` : ''}
                  <span>${escapeHtml(req.from_service)} → ${escapeHtml(req.to_service)}</span>
                  <span class="av-timeline-path">${escapeHtml(req.http_method)} ${escapeHtml(req.path)}</span>
                </div>
                <div class="av-timeline-status ${cls}">${escapeHtml(statusStr)} · ${escapeHtml(formatDuration(resp ? resp.duration_ms : null))}</div>
              </div>
              <div class="av-timeline-track">
                <div class="av-timeline-bar ${cls}" style="left:${leftPct.toFixed(2)}%; width:${widthPct.toFixed(2)}%;" title="${escapeHtml(req.started_at)} → ${escapeHtml(resp ? resp.completed_at : 'pending')}"></div>
              </div>
              ${resp && resp.error ? `<div class="av-timeline-error">${escapeHtml(resp.error)}</div>` : ''}
            </div>
          `;
        }).join('')}
      </div>
    `;
  }

  function renderUndispatchedHtml(undispatched) {
    if (!Array.isArray(undispatched) || undispatched.length === 0) return '';
    return `
      <div class="av-table-section">
        <div class="av-table-header">
          <span>Planned Steps Not Dispatched (no HTTP call made)</span>
          <span class="av-status-badge neutral">${undispatched.length} step${undispatched.length === 1 ? '' : 's'}</span>
        </div>
        <div style="overflow-x:auto;">
          <table class="av-trace-table">
            <thead>
              <tr>
                <th>Step ID</th>
                <th>Service</th>
                <th>Status</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              ${undispatched.map((s) => `
                <tr>
                  <td class="av-mono">${escapeHtml(s.step_id)}</td>
                  <td>${escapeHtml(s.service)}</td>
                  <td><span class="av-outcome-pill neutral">NOT DISPATCHED</span></td>
                  <td>${escapeHtml(s.reason || 'Skipped before dispatch')}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  // 3. Render Completed Execution Trace Modal
  function openTraceModal(trace) {
    const existing = document.getElementById('av-workflow-modal');
    if (existing) existing.remove();

    const events = (trace && Array.isArray(trace.events)) ? trace.events : [];
    const calls = pairEventsByCall(events);
    const statusCls = trace ? outcomeClass(trace.status) : 'neutral';
    const statusText = trace ? outcomeLabel(trace.status) : 'UNAVAILABLE';

    const bodyHtml = (!trace || events.length === 0)
      ? '<div class="av-trace-empty">Trace unavailable — no recorded HTTP events exist for this request.</div>'
      : `
        <div class="av-query-banner">
          <div class="av-trace-note">${escapeHtml(trace.endpoint_note || 'Addresses represent configured endpoints only. Outcomes reflect HTTP transport status.')}</div>
          <div class="av-query-target ${statusCls}">
            <span>${escapeHtml(statusText)}</span>
            <span>·</span>
            <span>${escapeHtml(formatDuration(trace.total_duration_ms))}</span>
          </div>
        </div>

        <div class="av-graph-wrapper">
          <div class="av-section-label">Call Topology (Parallel Branches & Directed Request/Response)</div>
          ${renderTopologyHtml(trace, calls)}
        </div>

        <div class="av-table-section">
          <div class="av-table-header">
            <span>Execution Timeline (overlapping intervals indicate concurrent calls)</span>
            <span class="av-status-badge neutral">${escapeHtml(formatDuration(trace.total_duration_ms))} total</span>
          </div>
          ${renderTimelineHtml(trace, calls)}
        </div>

        ${renderUndispatchedHtml(trace.undispatched_steps)}

        <div class="av-table-section">
          <div class="av-table-header">
            <span>Recorded HTTP Events (Requests & Reverse-Direction Responses)</span>
            <span class="av-status-badge neutral">${events.length} events</span>
          </div>
          <div style="overflow-x:auto;">
            <table class="av-trace-table">
              <thead>
                <tr>
                  <th>Dir</th>
                  <th>Step</th>
                  <th>From (Configured)</th>
                  <th>To (Configured)</th>
                  <th>Method & Path</th>
                  <th>HTTP</th>
                  <th>Duration</th>
                  <th>Outcome</th>
                </tr>
              </thead>
              <tbody>
                ${events.map((ev) => {
                  const isReq = ev.event_type === 'request';
                  const cls = outcomeClass(ev.outcome);
                  return `
                    <tr>
                      <td><span class="av-method-tag ${isReq ? '' : 'resp'}">${isReq ? '→ REQ' : '← RESP'}</span></td>
                      <td class="av-mono">${escapeHtml(ev.step_id || '—')}</td>
                      <td>
                        <div class="av-cell-title">${escapeHtml(ev.from_service)}</div>
                        <div class="av-cell-sub">${escapeHtml(ev.from_endpoint)}</div>
                      </td>
                      <td>
                        <div class="av-cell-title">${escapeHtml(ev.to_service)}</div>
                        <div class="av-cell-sub">${escapeHtml(ev.to_endpoint)}</div>
                      </td>
                      <td class="av-mono">${escapeHtml(ev.http_method)} ${escapeHtml(ev.path)}</td>
                      <td class="av-mono">${ev.http_status !== null && ev.http_status !== undefined ? escapeHtml(ev.http_status) : '—'}</td>
                      <td class="av-mono">${escapeHtml(formatDuration(ev.duration_ms))}</td>
                      <td>
                        <span class="av-outcome-pill ${cls}">${escapeHtml(outcomeLabel(ev.outcome))}</span>
                        ${ev.error ? `<div class="av-cell-err">${escapeHtml(ev.error)}</div>` : ''}
                      </td>
                    </tr>
                  `;
                }).join('')}
              </tbody>
            </table>
          </div>
        </div>
      `;

    const modalHtml = `
      <div class="av-modal-backdrop" id="av-workflow-modal">
        <div class="av-modal-window" onclick="event.stopPropagation()">
          <div class="av-modal-header">
            <div class="av-header-left">
              <div class="av-header-icon">⇄</div>
              <div>
                <h3 class="av-header-title">
                  Completed Execution Trace
                  <span class="av-outcome-pill ${statusCls}">${escapeHtml(statusText)}</span>
                </h3>
                <p class="av-header-subtitle">Request ID: ${escapeHtml(trace ? trace.request_id : 'unavailable')} • Recorded after completion</p>
              </div>
            </div>
            <button type="button" class="av-modal-close-btn" id="av-close-modal-btn">&times;</button>
          </div>
          <div class="av-modal-body">
            ${bodyHtml}
          </div>
        </div>
      </div>
    `;

    document.body.insertAdjacentHTML('beforeend', modalHtml);

    const modal = document.getElementById('av-workflow-modal');
    const closeBtn = document.getElementById('av-close-modal-btn');

    function closeModal() {
      if (modal) modal.remove();
      document.removeEventListener('keydown', handleEsc);
    }
    function handleEsc(e) {
      if (e.key === 'Escape') closeModal();
    }
    if (closeBtn) closeBtn.addEventListener('click', closeModal);
    if (modal) {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) closeModal();
      });
    }
    document.addEventListener('keydown', handleEsc);
  }

  const observer = new MutationObserver(() => {
    injectTraceControls();
  });
  observer.observe(document.body, { childList: true, subtree: true });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', injectTraceControls);
  } else {
    injectTraceControls();
  }
})();
