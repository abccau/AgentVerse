/**
 * AgentVerse - Conversational Memory Sidebar & Session Client Module
 * Manages chat session creation, listing, restoration, renaming, deletion,
 * and sends `session_id` + `request_id` with every query (matching PRD §12).
 *
 * Usage:
 *   const memoryUI = window.AgentVerseMemory.mount({
 *     container: document.getElementById('chat-sidebar'),
 *     onSelectSession: (session) => { ...restore messages... },
 *     onNewChat: (session) => { ...clear chat window... },
 *     onDeleteActive: () => { ...reset chat window... },
 *   });
 */

(function () {
  const STORAGE_KEY = 'agentverse_active_session_id';

  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function formatRelativeTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
    if (diffSec < 60) return 'Just now';
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return d.toLocaleDateString();
  }

  function createRequestId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    return `req-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
  }

  async function apiFetch(url, options) {
    const resp = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...(options || {}),
    });
    const text = await resp.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text || `HTTP ${resp.status}` };
    }
    if (!resp.ok) {
      const err = new Error(data.detail || data.error || `HTTP ${resp.status}`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  class ConversationMemoryClient {
    constructor(baseUrl) {
      this.baseUrl = (baseUrl || '').replace(/\/$/, '');
    }

    createConversation(title) {
      return apiFetch(`${this.baseUrl}/api/v1/conversations`, {
        method: 'POST',
        body: JSON.stringify(title ? { title } : {}),
      });
    }

    listConversations(limit, cursor) {
      const params = new URLSearchParams();
      if (limit) params.set('limit', String(limit));
      if (cursor) params.set('cursor', cursor);
      const qs = params.toString();
      return apiFetch(`${this.baseUrl}/api/v1/conversations${qs ? `?${qs}` : ''}`);
    }

    getConversation(sessionId, limit, cursor) {
      const params = new URLSearchParams();
      if (limit) params.set('limit', String(limit));
      if (cursor) params.set('cursor', cursor);
      const qs = params.toString();
      return apiFetch(
        `${this.baseUrl}/api/v1/conversations/${encodeURIComponent(sessionId)}${qs ? `?${qs}` : ''}`
      );
    }

    renameConversation(sessionId, title) {
      return apiFetch(`${this.baseUrl}/api/v1/conversations/${encodeURIComponent(sessionId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ title }),
      });
    }

    deleteConversation(sessionId) {
      return apiFetch(`${this.baseUrl}/api/v1/conversations/${encodeURIComponent(sessionId)}`, {
        method: 'DELETE',
      });
    }

    sendQuery({ query, sessionId, requestId, mode, context }) {
      return apiFetch(`${this.baseUrl}/api/v1/query`, {
        method: 'POST',
        body: JSON.stringify({
          query,
          session_id: sessionId || undefined,
          request_id: requestId || createRequestId(),
          mode: mode || 'Auto',
          context: context || {},
        }),
      });
    }
  }

  function mount(options) {
    const opts = options || {};
    const container = opts.container;
    if (!container) {
      throw new Error('AgentVerseMemory.mount requires a target container element.');
    }
    const client = new ConversationMemoryClient(opts.baseUrl || '');
    const state = {
      activeSessionId: window.localStorage.getItem(STORAGE_KEY) || null,
      conversations: [],
      nextCursor: null,
      hasMore: false,
      loading: false,
      error: '',
    };

    function setActiveSessionId(id) {
      state.activeSessionId = id || null;
      if (state.activeSessionId) {
        window.localStorage.setItem(STORAGE_KEY, state.activeSessionId);
      } else {
        window.localStorage.removeItem(STORAGE_KEY);
      }
    }

    function render() {
      const itemsHtml = state.conversations.length
        ? state.conversations
            .map((c) => {
              const activeClass = c.session_id === state.activeSessionId ? 'active' : '';
              const countText = `${c.message_count || 0} msg`;
              const timeText = formatRelativeTime(c.updated_at);
              return `
                <div class="av-mem-item ${activeClass}" data-session-id="${escapeHtml(c.session_id)}">
                  <div class="av-mem-item-main">
                    <div class="av-mem-item-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
                    <div class="av-mem-item-meta">${escapeHtml(timeText)} · ${escapeHtml(countText)}</div>
                  </div>
                  <div class="av-mem-item-actions">
                    <button type="button" class="av-mem-icon-btn" data-action="rename" title="Rename">✎</button>
                    <button type="button" class="av-mem-icon-btn danger" data-action="delete" title="Delete">✕</button>
                  </div>
                </div>
              `;
            })
            .join('')
        : `<div class="av-mem-empty">${state.loading ? 'Loading chats…' : 'No conversations yet.'}</div>`;

      container.innerHTML = `
        <aside class="av-mem-sidebar" aria-label="Chat history">
          <div class="av-mem-header">
            <h3 class="av-mem-title">Conversations</h3>
            <button type="button" class="av-mem-new-btn" data-action="new-chat">+ New Chat</button>
          </div>
          ${state.error ? `<div class="av-mem-banner">${escapeHtml(state.error)}</div>` : ''}
          <div class="av-mem-list">${itemsHtml}</div>
          ${
            state.hasMore
              ? `<div class="av-mem-footer"><button type="button" class="av-mem-load-more" data-action="load-more">Load older chats</button></div>`
              : ''
          }
        </aside>
      `;

      const newBtn = container.querySelector('[data-action="new-chat"]');
      if (newBtn) newBtn.addEventListener('click', handleNewChat);

      const loadMoreBtn = container.querySelector('[data-action="load-more"]');
      if (loadMoreBtn) loadMoreBtn.addEventListener('click', () => refresh(true));

      container.querySelectorAll('.av-mem-item').forEach((el) => {
        const sid = el.getAttribute('data-session-id');
        el.addEventListener('click', (ev) => {
          const actionBtn = ev.target.closest('[data-action]');
          if (actionBtn) {
            ev.stopPropagation();
            const action = actionBtn.getAttribute('data-action');
            if (action === 'rename') handleRename(sid);
            if (action === 'delete') handleDelete(sid);
            return;
          }
          handleSelect(sid);
        });
      });
    }

    async function refresh(append) {
      state.loading = true;
      state.error = '';
      if (!append) render();
      try {
        const page = await client.listConversations(20, append ? state.nextCursor : undefined);
        state.conversations = append
          ? state.conversations.concat(page.conversations || [])
          : page.conversations || [];
        state.nextCursor = page.next_cursor || null;
        state.hasMore = Boolean(page.has_more);
      } catch (err) {
        state.error = err.message || 'Failed to load conversations.';
      } finally {
        state.loading = false;
        render();
      }
    }

    async function handleNewChat() {
      state.error = '';
      try {
        const session = await client.createConversation();
        setActiveSessionId(session.session_id);
        await refresh(false);
        if (typeof opts.onNewChat === 'function') opts.onNewChat(session);
      } catch (err) {
        state.error = err.message || 'Failed to start new chat.';
        render();
      }
    }

    async function handleSelect(sessionId) {
      state.error = '';
      try {
        const detail = await client.getConversation(sessionId, 50);
        setActiveSessionId(detail.session_id);
        render();
        if (typeof opts.onSelectSession === 'function') opts.onSelectSession(detail);
      } catch (err) {
        state.error = err.message || 'Failed to open conversation.';
        if (err.status === 404) {
          setActiveSessionId(null);
          await refresh(false);
        } else {
          render();
        }
      }
    }

    async function handleRename(sessionId) {
      const existing = state.conversations.find((c) => c.session_id === sessionId);
      const nextTitle = window.prompt('Rename conversation:', existing ? existing.title : '');
      if (!nextTitle || !nextTitle.trim()) return;
      state.error = '';
      try {
        await client.renameConversation(sessionId, nextTitle.trim());
        await refresh(false);
      } catch (err) {
        state.error = err.message || 'Failed to rename conversation.';
        render();
      }
    }

    async function handleDelete(sessionId) {
      if (!window.confirm('Delete this conversation and all its messages?')) return;
      state.error = '';
      try {
        await client.deleteConversation(sessionId);
        const wasActive = state.activeSessionId === sessionId;
        if (wasActive) setActiveSessionId(null);
        await refresh(false);
        if (wasActive && typeof opts.onDeleteActive === 'function') opts.onDeleteActive();
      } catch (err) {
        state.error = err.message || 'Failed to delete conversation.';
        render();
      }
    }

    refresh(false).then(() => {
      if (state.activeSessionId && typeof opts.onSelectSession === 'function') {
        handleSelect(state.activeSessionId);
      }
    });

    return {
      client,
      refresh: () => refresh(false),
      newChat: handleNewChat,
      selectSession: handleSelect,
      getActiveSessionId: () => state.activeSessionId,
      setActiveSessionId,
      createRequestId,
    };
  }

  window.AgentVerseMemory = {
    ConversationMemoryClient,
    mount,
    createRequestId,
  };
})();
