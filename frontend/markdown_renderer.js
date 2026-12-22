/**
 * AgentVerse - Safe ChatGPT-style Markdown & Citation Renderer
 *
 * Offline-safe, zero-dependency renderer used across:
 *   1. Live React chat assistant bubbles (non-destructive sibling overlay; never edits the minified bundle)
 *   2. Persisted conversation history threads (frontend/chat_memory.js)
 *   3. Knowledge Base answers (frontend/knowledge_base.js)
 *
 * Security invariants:
 *   - Raw HTML is strictly disabled (all text is HTML-escaped prior to Markdown formatting).
 *   - Only http://, https://, and single-slash relative URLs are permitted (javascript:/data:/vbscript: blocked).
 *   - Inline [n] references link ONLY to actual supplied citations; missing citations are never fabricated.
 *   - Document citations are visually distinguished from public web links.
 *   - User messages and execution trace panels are never transformed.
 */

(function (global) {
  'use strict';

  const HTML_ESCAPE_MAP = {
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  };

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
  }

  function safeUrl(rawUrl) {
    if (typeof rawUrl !== 'string') return null;
    const trimmed = rawUrl.trim();
    if (!trimmed) return null;
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    if (trimmed.startsWith('/') && !trimmed.startsWith('//')) return trimmed;
    return null;
  }

  function extractDomain(url) {
    try {
      const parsed = new URL(url);
      return parsed.hostname.replace(/^www\./i, '');
    } catch {
      return '';
    }
  }

  function isDocumentCitation(cit) {
    if (!cit || typeof cit !== 'object') return false;
    return Boolean(cit.document_name || cit.document_id || cit.page_number != null || cit.section);
  }

  function normalizeCitations(citations, sources) {
    const out = [];
    const seen = new Set();

    if (Array.isArray(citations)) {
      citations.forEach((raw, idx) => {
        if (!raw || typeof raw !== 'object') return;
        const url = safeUrl(raw.url || raw.link || '');
        const isDoc = !url && isDocumentCitation(raw);
        const index =
          Number.isInteger(raw.source_index) && raw.source_index >= 1
            ? raw.source_index
            : Number.isInteger(raw.rank) && raw.rank >= 1
              ? raw.rank
              : idx + 1;
        const title = String(
          raw.title || raw.document_name || raw.reference_label || url || `Source ${index}`
        ).trim();
        const key = `${isDoc ? 'doc' : 'web'}:${url || title}:${raw.page_number ?? ''}:${raw.section ?? ''}`.toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);

        const locParts = [];
        if (raw.page_number !== null && raw.page_number !== undefined && raw.page_number !== '') {
          locParts.push(`Page ${raw.page_number}`);
        }
        if (raw.section) locParts.push(String(raw.section).trim());

        out.push({
          source_index: index,
          kind: isDoc ? 'document' : url ? 'web' : 'note',
          title,
          url,
          domain: url ? (raw.domain || extractDomain(url)) : '',
          location: locParts.join(' · '),
          snippet: raw.snippet ? String(raw.snippet).trim() : '',
          reference_label: raw.reference_label ? String(raw.reference_label).trim() : title,
        });
      });
    }

    if (out.length === 0 && Array.isArray(sources)) {
      sources.forEach((raw, idx) => {
        if (typeof raw !== 'string' || !raw.trim()) return;
        const text = raw.trim();
        const urlMatch = text.match(/https?:\/\/[^\s)]+/i);
        const url = urlMatch ? safeUrl(urlMatch[0]) : null;
        const cleanTitle = url
          ? text.replace(/\(\s*https?:\/\/[^\s)]+\s*\)/i, '').trim() || extractDomain(url) || url
          : text;
        const isDoc = !url && /\.(pdf|docx|txt|md|csv)\b/i.test(text);
        out.push({
          source_index: idx + 1,
          kind: isDoc ? 'document' : url ? 'web' : 'note',
          title: cleanTitle,
          url,
          domain: url ? extractDomain(url) : '',
          location: '',
          snippet: '',
          reference_label: text,
        });
      });
    }

    return out;
  }

  function buildCitationMap(normalizedCitations) {
    const map = new Map();
    normalizedCitations.forEach((c) => {
      if (!map.has(c.source_index)) {
        map.set(c.source_index, c);
      }
    });
    return map;
  }

  function renderInlineCitation(numStr, citMap) {
    const idx = parseInt(numStr, 10);
    if (!citMap || !citMap.has(idx)) return `[${escapeHtml(numStr)}]`;
    const c = citMap.get(idx);
    const tipParts = [c.title];
    if (c.location) tipParts.push(c.location);
    if (c.domain) tipParts.push(c.domain);
    const tip = escapeHtml(tipParts.join(' — '));

    if (c.url) {
      return `<a class="av-md-cite-link" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer" title="${tip}">[${idx}]</a>`;
    }
    if (c.kind === 'document') {
      return `<span class="av-md-cite-doc" title="${tip}">[${idx}]</span>`;
    }
    return `<span class="av-md-cite-note" title="${tip}">[${idx}]</span>`;
  }

  function formatInline(rawText, citMap) {
    // Tokenize inline code and Markdown links BEFORE escaping so syntax inside code stays literal.
    const placeholders = [];
    const stash = (html) => {
      const token = `\u0000AVMD${placeholders.length}\u0000`;
      placeholders.push(html);
      return token;
    };

    let s = String(rawText == null ? '' : rawText);

    // 1. Inline code spans
    s = s.replace(/`([^`\n]+)`/g, (_, code) => stash(`<code class="av-md-inline-code">${escapeHtml(code)}</code>`));

    // 2. Markdown links [label](url)
    s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (full, label, href) => {
      const safe = safeUrl(href);
      if (!safe) return full;
      return stash(
        `<a class="av-md-link" href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
      );
    });

    // 3. Bare http(s) URLs (trim trailing sentence punctuation)
    s = s.replace(/(https?:\/\/[^\s<>"'`)\]]+)/gi, (match) => {
      let url = match;
      let trailing = '';
      while (/[.,;:!?]$/.test(url)) {
        trailing = url.slice(-1) + trailing;
        url = url.slice(0, -1);
      }
      const safe = safeUrl(url);
      if (!safe) return match;
      return (
        stash(
          `<a class="av-md-link" href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${escapeHtml(url)}</a>`
        ) + trailing
      );
    });

    // 4. Escape all remaining raw text (disables raw HTML completely)
    s = escapeHtml(s);

    // 5. Bold, italic, strikethrough
    s = s.replace(/\*\*([^\n*]+?)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/__([^\n_]+?)__/g, '<strong>$1</strong>');
    s = s.replace(/~~([^\n~]+?)~~/g, '<del>$1</del>');
    s = s.replace(/(^|[\s(])\*([^*\n]+?)\*(?=$|[\s).,;:!?])/g, '$1<em>$2</em>');
    s = s.replace(/(^|[\s(])_([^_\n]+?)_(?=$|[\s).,;:!?])/g, '$1<em>$2</em>');

    // 6. Numbered inline citations [1], [2] mapped to real supplied sources
    if (citMap && citMap.size > 0) {
      s = s.replace(/\[(\d{1,3})\]/g, (_, num) => renderInlineCitation(num, citMap));
    }

    // 7. Restore stashed inline code / links
    s = s.replace(/\u0000AVMD(\d+)\u0000/g, (_, i) => placeholders[Number(i)] || '');
    return s;
  }

  function splitTableRow(line) {
    let trimmed = line.trim();
    if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
    if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1);
    return trimmed.split('|').map((cell) => cell.trim());
  }

  function isTableSeparator(line) {
    if (!line || !line.includes('|')) return false;
    const cells = splitTableRow(line);
    if (cells.length === 0) return false;
    return cells.every((c) => /^:?-{2,}:?$/.test(c));
  }

  function parseTableAlignments(line) {
    return splitTableRow(line).map((c) => {
      const left = c.startsWith(':');
      const right = c.endsWith(':');
      if (left && right) return 'center';
      if (right) return 'right';
      return 'left';
    });
  }

  function renderCodeBlock(lang, codeLines) {
    const cleanLang = String(lang || '').trim().replace(/[^a-zA-Z0-9_+#.-]/g, '').slice(0, 24);
    const label = cleanLang || 'text';
    const rawCode = codeLines.join('\n');
    return (
      `<div class="av-md-code-block">` +
      `<div class="av-md-code-head">` +
      `<span class="av-md-code-lang">${escapeHtml(label)}</span>` +
      `<button type="button" class="av-md-copy-btn" data-av-md-copy="true" aria-label="Copy code">Copy</button>` +
      `</div>` +
      `<pre class="av-md-pre"><code class="language-${escapeHtml(label)}">${escapeHtml(rawCode)}</code></pre>` +
      `</div>`
    );
  }

  function isBlockStart(lines, idx) {
    const line = lines[idx];
    if (!line || !line.trim()) return true;
    if (/^\s*(```|~~~)/.test(line)) return true;
    if (/^\s{0,3}#{1,6}\s+/.test(line)) return true;
    if (/^\s{0,3}([-*_])\1{2,}\s*$/.test(line)) return true;
    if (/^\s*>\s?/.test(line)) return true;
    if (/^\s*[-*+]\s+/.test(line)) return true;
    if (/^\s*\d+[.)]\s+/.test(line)) return true;
    if (line.includes('|') && idx + 1 < lines.length && isTableSeparator(lines[idx + 1])) return true;
    return false;
  }

  function renderListBlock(lines, startIdx, citMap) {
    const items = [];
    let i = startIdx;
    const firstMatch = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
    const rootIndent = firstMatch[1].length;
    const rootOrdered = /\d/.test(firstMatch[2]);

    while (i < lines.length) {
      const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
      if (!m) break;
      const indent = m[1].length;
      const ordered = /\d/.test(m[2]);
      if (indent < rootIndent) break;
      if (indent === rootIndent && ordered !== rootOrdered) break;
      items.push({ indent, ordered, text: m[3] });
      i += 1;
    }

    // Build nested list HTML cleanly
    function buildTree(itemList, idx, baseIndent, isOrdered) {
      const tag = isOrdered ? 'ol' : 'ul';
      const parts = [`<${tag} class="av-md-list">`];
      while (idx < itemList.length) {
        const it = itemList[idx];
        if (it.indent < baseIndent) break;
        if (it.indent === baseIndent && it.ordered !== isOrdered) break;
        parts.push(`<li class="av-md-li">${formatInline(it.text, citMap)}`);
        idx += 1;
        if (idx < itemList.length && itemList[idx].indent > baseIndent) {
          const nested = buildTree(itemList, idx, itemList[idx].indent, itemList[idx].ordered);
          parts.push(nested.html);
          idx = nested.nextIdx;
        }
        parts.push('</li>');
      }
      parts.push(`</${tag}>`);
      return { html: parts.join(''), nextIdx: idx };
    }

    const built = buildTree(items, 0, rootIndent, rootOrdered);
    return { html: built.html, nextIdx: i };
  }

  function renderMarkdown(rawText, options) {
    const opts = options || {};
    const normalized = normalizeCitations(opts.citations, opts.sources);
    const citMap = buildCitationMap(normalized);
    const text = String(rawText == null ? '' : rawText).replace(/\r\n?/g, '\n');
    const lines = text.split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        i += 1;
        continue;
      }

      // 1. Fenced code blocks
      const fenceMatch = line.match(/^\s*(```|~~~)\s*([^\s`~]*)\s*$/);
      if (fenceMatch) {
        const marker = fenceMatch[1];
        const lang = fenceMatch[2] || '';
        const codeLines = [];
        i += 1;
        while (i < lines.length && !new RegExp(`^\\s*${marker}\\s*$`).test(lines[i])) {
          codeLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        out.push(renderCodeBlock(lang, codeLines));
        continue;
      }

      // 2. Headings (# - ######)
      const hMatch = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*$/);
      if (hMatch) {
        const level = hMatch[1].length;
        out.push(`<h${level} class="av-md-h av-md-h${level}">${formatInline(hMatch[2], citMap)}</h${level}>`);
        i += 1;
        continue;
      }

      // 3. Horizontal rule
      if (/^\s{0,3}([-*_])\1{2,}\s*$/.test(line)) {
        out.push('<hr class="av-md-hr" />');
        i += 1;
        continue;
      }

      // 4. GFM Table
      if (line.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
        const headers = splitTableRow(line);
        const aligns = parseTableAlignments(lines[i + 1]);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          rows.push(splitTableRow(lines[i]));
          i += 1;
        }
        const thead =
          '<thead><tr>' +
          headers
            .map((h, col) => `<th style="text-align:${aligns[col] || 'left'}">${formatInline(h, citMap)}</th>`)
            .join('') +
          '</tr></thead>';
        const tbody =
          '<tbody>' +
          rows
            .map(
              (r) =>
                '<tr>' +
                headers
                  .map(
                    (_, col) =>
                      `<td style="text-align:${aligns[col] || 'left'}">${formatInline(r[col] || '', citMap)}</td>`
                  )
                  .join('') +
                '</tr>'
            )
            .join('') +
          '</tbody>';
        out.push(`<div class="av-md-table-wrap"><table class="av-md-table">${thead}${tbody}</table></div>`);
        continue;
      }

      // 5. Blockquote
      if (/^\s*>\s?/.test(line)) {
        const quoteLines = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          quoteLines.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        const inner = renderMarkdown(quoteLines.join('\n'), {
          citations: opts.citations,
          sources: opts.sources,
        });
        out.push(`<blockquote class="av-md-quote">${inner}</blockquote>`);
        continue;
      }

      // 6. Ordered / unordered list
      if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
        const list = renderListBlock(lines, i, citMap);
        out.push(list.html);
        i = list.nextIdx;
        continue;
      }

      // 7. Paragraph (coalesce contiguous non-block lines)
      const paraLines = [];
      while (i < lines.length && !isBlockStart(lines, i)) {
        paraLines.push(lines[i].trim());
        i += 1;
      }
      if (paraLines.length > 0) {
        out.push(`<p class="av-md-p">${paraLines.map((l) => formatInline(l, citMap)).join('<br />')}</p>`);
      } else {
        // Safety guard against unexpected non-advancing state
        out.push(`<p class="av-md-p">${formatInline(line, citMap)}</p>`);
        i += 1;
      }
    }

    return out.join('');
  }

  function renderSourcesList(citations, sources) {
    const normalized = normalizeCitations(citations, sources);
    if (normalized.length === 0) return '';

    const webItems = normalized.filter((c) => c.kind === 'web' && c.url);
    const docItems = normalized.filter((c) => c.kind === 'document');
    const noteItems = normalized.filter((c) => c.kind === 'note');
    const sections = [];

    if (webItems.length > 0) {
      sections.push(
        `<div class="av-md-sources-group">` +
          `<div class="av-md-sources-label">Web Sources</div>` +
          `<div class="av-md-sources-pills">` +
          webItems
            .map(
              (c) =>
                `<a class="av-md-source-pill web" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(c.title)}">` +
                `<span class="av-md-source-idx">${c.source_index}</span>` +
                `<span class="av-md-source-title">${escapeHtml(c.title)}</span>` +
                (c.domain ? `<span class="av-md-source-meta">${escapeHtml(c.domain)}</span>` : '') +
                `</a>`
            )
            .join('') +
          `</div>` +
          `</div>`
      );
    }

    if (docItems.length > 0) {
      sections.push(
        `<div class="av-md-sources-group">` +
          `<div class="av-md-sources-label">Knowledge Base Documents</div>` +
          `<div class="av-md-sources-pills">` +
          docItems
            .map(
              (c) =>
                `<span class="av-md-source-pill doc" title="${escapeHtml(c.reference_label)}">` +
                `<span class="av-md-source-idx">${c.source_index}</span>` +
                `<span class="av-md-source-title">${escapeHtml(c.title)}</span>` +
                (c.location ? `<span class="av-md-source-meta">${escapeHtml(c.location)}</span>` : '') +
                `</span>`
            )
            .join('') +
          `</div>` +
          `</div>`
      );
    }

    if (noteItems.length > 0 && webItems.length === 0 && docItems.length === 0) {
      sections.push(
        `<div class="av-md-sources-group">` +
          `<div class="av-md-sources-label">Sources</div>` +
          `<div class="av-md-sources-pills">` +
          noteItems
            .map(
              (c) =>
                `<span class="av-md-source-pill note">` +
                `<span class="av-md-source-idx">${c.source_index}</span>` +
                `<span class="av-md-source-title">${escapeHtml(c.title)}</span>` +
                `</span>`
            )
            .join('') +
          `</div>` +
          `</div>`
      );
    }

    if (sections.length === 0) return '';
    return `<div class="av-md-sources">${sections.join('')}</div>`;
  }

  function copyTextToClipboard(text, btn) {
    const done = () => {
      const orig = btn.textContent;
      btn.textContent = 'Copied';
      btn.classList.add('copied');
      setTimeout(() => {
        btn.textContent = orig;
        btn.classList.remove('copied');
      }, 1600);
    };
    if (global.navigator && global.navigator.clipboard && global.navigator.clipboard.writeText) {
      global.navigator.clipboard.writeText(text).then(done).catch(() => {});
      return;
    }
    try {
      const ta = global.document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      global.document.body.appendChild(ta);
      ta.select();
      global.document.execCommand('copy');
      ta.remove();
      done();
    } catch {
      // Ignore clipboard failure silently
    }
  }

  function bindCopyButtons(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('button[data-av-md-copy="true"]').forEach((btn) => {
      if (btn.getAttribute('data-av-md-copy-bound') === 'true') return;
      btn.setAttribute('data-av-md-copy-bound', 'true');
      btn.addEventListener('click', () => {
        const block = btn.closest('.av-md-code-block');
        const codeEl = block ? block.querySelector('pre code') : null;
        if (codeEl) copyTextToClipboard(codeEl.textContent || '', btn);
      });
    });
  }

  function renderInto(container, rawText, options) {
    if (!container) return;
    const opts = options || {};
    const html = renderMarkdown(rawText, opts);
    const sourcesHtml = opts.showSourcesFooter !== false ? renderSourcesList(opts.citations, opts.sources) : '';
    container.innerHTML = `<div class="av-md-body">${html}${sourcesHtml}</div>`;
    bindCopyButtons(container);
  }

  // Browser integration: cache /api/v1/query provenance so live React assistant bubbles
  // get linked numbered citations without modifying the compiled React bundle.
  const queryMetaByAnswer = new Map();

  function rememberAnswerMeta(answerText, data) {
    if (!answerText || !data || typeof data !== 'object') return;
    const prov = data.provenance && typeof data.provenance === 'object' ? data.provenance : {};
    const citations = Array.isArray(prov.citations) ? prov.citations : [];
    const sources = Array.isArray(prov.sources) && prov.sources.length > 0
      ? prov.sources
      : (Array.isArray(data.sources) ? data.sources : []);
    if (citations.length > 0 || sources.length > 0) {
      queryMetaByAnswer.set(answerText.trim(), { citations, sources });
      if (queryMetaByAnswer.size > 50) {
        const oldest = queryMetaByAnswer.keys().next().value;
        queryMetaByAnswer.delete(oldest);
      }
    }
  }

  function enhanceLiveAssistantBubbles() {
    const doc = global.document;
    if (!doc) return;
    // Target ONLY assistant bubbles (which contain React's copy button `button[title="Copy text"]`)
    doc.querySelectorAll('button[title="Copy text"]').forEach((copyBtn) => {
      const bubble = copyBtn.parentElement;
      if (!bubble) return;
      if (bubble.closest('#av-cm-workspace-thread') || bubble.closest('#av-kb-root')) return;
      const rawDiv = bubble.querySelector('div.whitespace-pre-wrap');
      if (!rawDiv) return;

      const rawText = rawDiv.textContent || '';
      const meta = queryMetaByAnswer.get(rawText.trim()) || {};
      const fp = `${rawText.length}:${rawText.slice(0, 48)}:${(meta.citations || []).length}:${(meta.sources || []).length}`;
      const existing = bubble.querySelector(':scope > .av-md-rendered');
      if (existing && existing.getAttribute('data-av-md-fp') === fp) return;

      // Hide React's raw text node without removing it so React reconciliation remains intact
      if (rawDiv.getAttribute('data-av-md-raw') !== 'true') {
        rawDiv.setAttribute('data-av-md-raw', 'true');
        rawDiv.style.display = 'none';
      }

      const target = existing || doc.createElement('div');
      target.className = 'av-md-rendered pr-6';
      target.setAttribute('data-av-md-fp', fp);
      renderInto(target, rawText, {
        citations: meta.citations || [],
        sources: meta.sources || [],
        showSourcesFooter: true,
      });
      if (!existing) {
        rawDiv.insertAdjacentElement('afterend', target);
      }
    });
  }

  function installBrowserHooks() {
    if (!global.document || global.__AGENTVERSE_MD_INIT__) return;
    global.__AGENTVERSE_MD_INIT__ = true;

    if (typeof global.fetch === 'function') {
      const prevFetch = global.fetch;
      global.fetch = async function (...args) {
        const resp = await prevFetch.apply(this, args);
        try {
          const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url ? args[0].url : '');
          if (url.includes('/api/v1/query')) {
            resp
              .clone()
              .json()
              .then((data) => {
                if (data && typeof data.final_synthesized_answer === 'string') {
                  rememberAnswerMeta(data.final_synthesized_answer, data);
                  global.requestAnimationFrame(enhanceLiveAssistantBubbles);
                }
              })
              .catch(() => {});
          }
        } catch {
          // Never interfere with fetch calls
        }
        return resp;
      };
    }

    let scheduled = false;
    const schedule = () => {
      if (scheduled) return;
      scheduled = true;
      global.requestAnimationFrame(() => {
        scheduled = false;
        enhanceLiveAssistantBubbles();
      });
    };

    const start = () => {
      const observer = new MutationObserver((mutations) => {
        if (
          mutations.every(
            (m) => m.target && m.target.nodeType === 1 && m.target.closest('.av-md-rendered')
          )
        ) {
          return;
        }
        schedule();
      });
      observer.observe(global.document.body, { childList: true, subtree: true });
      schedule();
    };

    if (global.document.readyState === 'loading') {
      global.document.addEventListener('DOMContentLoaded', start);
    } else {
      start();
    }
  }

  const api = {
    escapeHtml,
    safeUrl,
    normalizeCitations,
    renderMarkdown,
    renderSourcesList,
    renderInto,
    bindCopyButtons,
    enhanceLiveAssistantBubbles,
  };

  global.AgentVerseMarkdown = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    installBrowserHooks();
  }
})(typeof window !== 'undefined' ? window : globalThis);
