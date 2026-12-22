/**
 * AgentVerse - ChatGPT-style Persistent Session History (Inline Sidebar)
 * Mounts directly inside the permanent left <aside> navigation sidebar and
 * displays selected conversations inline inside the normal Chat Workspace.
 *
 * - Single source of truth: SQLite memory/ via /api/v1/conversations*.
 * - No floating Recent Chats button, no duplicate drawer, no thread overlay.
 * - Hides the sidebar footer `v2.4` label without adding a replacement badge.
 * - Stores only activeConversationId in localStorage.
 * - Renders all conversation titles/messages via textContent (never raw HTML).
 */

(function () {
  if (window.__AGENTVERSE_CHAT_MEMORY_INIT__) return;
  window.__AGENTVERSE_CHAT_MEMORY_INIT__ = true;

  const ACTIVE_ID_KEY = 'agentverse_active_conversation_id';
  const SIDEBAR_MOUNT_ID = 'av-sidebar-chats';
  const THREAD_MOUNT_ID = 'av-cm-workspace-thread';
  const CHAT_SCROLLER_SELECTOR =
    'div.flex-1.overflow-y-auto.px-6.py-8.custom-scrollbar.relative.z-10.scroll-smooth';

  function formatRelative(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const diff = Math.floor((Date.now() - d.getTime()) / 1000);
    if (diff < 60) return 'Just now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return d.toLocaleDateString();
  }

  function newRequestId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    return `req-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
  }

  async function apiJson(url, options) {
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

  const state = {
    activeConversationId: window.localStorage.getItem(ACTIVE_ID_KEY) || null,
    activeDetail: null,
    showingSavedThread: false,
    pendingTurn: null,
    conversations: [],
    loadingList: false,
    listError: '',
    listRequestInFlight: false,
    detailRequestSeq: 0,
    lastListFingerprint: '',
    lastThreadFingerprint: '',
  };

  let bannerEl = null;
  let bannerTextEl = null;
  let observer = null;
  let hookScheduled = false;

  function setActiveId(id) {
    state.activeConversationId = id || null;
    if (state.activeConversationId) {
      window.localStorage.setItem(ACTIVE_ID_KEY, state.activeConversationId);
    } else {
      window.localStorage.removeItem(ACTIVE_ID_KEY);
    }
  }

  function ensureBanner() {
    if (bannerEl && bannerEl.isConnected) return;
    bannerEl = document.createElement('div');
    bannerEl.className = 'av-cm-banner';
    bannerEl.setAttribute('role', 'alert');

    bannerTextEl = document.createElement('span');
    const dismissBtn = document.createElement('button');
    dismissBtn.type = 'button';
    dismissBtn.className = 'av-cm-banner-dismiss';
    dismissBtn.setAttribute('aria-label', 'Dismiss message');
    dismissBtn.textContent = '×';
    dismissBtn.addEventListener('click', () => bannerEl.classList.remove('visible'));

    bannerEl.appendChild(bannerTextEl);
    bannerEl.appendChild(dismissBtn);
    document.body.appendChild(bannerEl);
  }

  function showBanner(message, kind) {
    ensureBanner();
    bannerTextEl.textContent = String(message || '');
    bannerEl.classList.toggle('warn', kind === 'warn');
    bannerEl.classList.add('visible');
  }

  function hideVersionBadge(aside) {
    aside.querySelectorAll('span').forEach((span) => {
      if (span.getAttribute('data-av-cm-hidden-version') === 'true') return;
      if ((span.textContent || '').trim() === 'v2.4') {
        span.style.display = 'none';
        span.setAttribute('data-av-cm-hidden-version', 'true');
        span.setAttribute('aria-hidden', 'true');
      }
    });
  }

  function findChatNavButton(aside) {
    const buttons = aside.querySelectorAll('button');
    for (const btn of buttons) {
      if ((btn.textContent || '').trim() === 'Chat Workspace') {
        return btn;
      }
    }
    return null;
  }

  function hookNewChatButton(aside) {
    aside.querySelectorAll('button').forEach((btn) => {
      if (btn.getAttribute('data-av-cm-newchat-hooked') === 'true') return;
      if ((btn.textContent || '').includes('New Chat Session')) {
        btn.setAttribute('data-av-cm-newchat-hooked', 'true');
        btn.addEventListener(
          'click',
          () => {
            // Defer SQLite row creation until the first message so sidebar stays clean.
            state.detailRequestSeq += 1;
            setActiveId(null);
            state.activeDetail = null;
            state.showingSavedThread = false;
            state.pendingTurn = null;
            restoreWorkspaceChildren();
            renderSidebarList(true);
          },
          true
        );
      }
    });
  }

  function ensureSidebarMount(aside) {
    hideVersionBadge(aside);
    hookNewChatButton(aside);

    const existing = document.getElementById(SIDEBAR_MOUNT_ID);
    if (existing && aside.contains(existing)) {
      return existing;
    }

    // Locate React's built-in "Recent Chats" header & sibling list inside <aside>
    let reactHeaderRow = null;
    aside.querySelectorAll('span').forEach((span) => {
      if (reactHeaderRow) return;
      if ((span.textContent || '').trim() === 'Recent Chats') {
        reactHeaderRow = span.parentElement;
      }
    });

    if (!reactHeaderRow || !reactHeaderRow.parentElement) {
      return null;
    }

    const parent = reactHeaderRow.parentElement;
    const reactListSibling = reactHeaderRow.nextElementSibling;

    if (reactHeaderRow.getAttribute('data-av-cm-replaced') !== 'true') {
      reactHeaderRow.style.display = 'none';
      reactHeaderRow.setAttribute('data-av-cm-replaced', 'true');
      reactHeaderRow.setAttribute('aria-hidden', 'true');
    }
    if (
      reactListSibling &&
      reactListSibling.id !== SIDEBAR_MOUNT_ID &&
      reactListSibling.getAttribute('data-av-cm-replaced') !== 'true'
    ) {
      reactListSibling.style.display = 'none';
      reactListSibling.setAttribute('data-av-cm-replaced', 'true');
      reactListSibling.setAttribute('aria-hidden', 'true');
    }

    const section = document.createElement('section');
    section.id = SIDEBAR_MOUNT_ID;
    section.className = 'av-sidebar-chats';
    section.setAttribute('aria-label', 'Saved conversations');

    const hdr = document.createElement('div');
    hdr.className = 'av-sidebar-chats-hdr';

    const heading = document.createElement('h2');
    heading.className = 'av-sidebar-chats-heading';
    heading.textContent = 'Chats';

    const countBadge = document.createElement('span');
    countBadge.className = 'av-sidebar-chats-count';
    countBadge.setAttribute('data-role', 'count');
    countBadge.textContent = '0';

    hdr.appendChild(heading);
    hdr.appendChild(countBadge);

    const listContainer = document.createElement('div');
    listContainer.className = 'av-sidebar-chats-list';
    listContainer.setAttribute('role', 'list');
    listContainer.setAttribute('data-role', 'list');

    section.appendChild(hdr);
    section.appendChild(listContainer);

    parent.insertBefore(section, reactHeaderRow.nextSibling);
    return section;
  }

  function renderSidebarList(force) {
    const aside = document.querySelector('aside');
    if (!aside) return;
    const mount = ensureSidebarMount(aside);
    if (!mount) return;

    const countBadge = mount.querySelector('[data-role="count"]');
    const listContainer = mount.querySelector('[data-role="list"]');
    if (!listContainer) return;

    const fp = JSON.stringify({
      active: state.activeConversationId,
      loading: state.loadingList,
      error: state.listError,
      items: state.conversations.map((c) => [c.id, c.title, c.updated_at, c.message_count]),
    });
    if (!force && fp === state.lastListFingerprint) return;
    state.lastListFingerprint = fp;

    if (countBadge) {
      countBadge.textContent = String(state.conversations.length);
    }

    listContainer.textContent = '';

    if (state.listError) {
      const errBox = document.createElement('div');
      errBox.className = 'av-sidebar-state error';
      errBox.setAttribute('role', 'alert');

      const msg = document.createElement('span');
      msg.textContent = state.listError;

      const retryBtn = document.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'av-sidebar-retry-btn';
      retryBtn.textContent = 'Retry';
      retryBtn.addEventListener('click', () => refreshConversations());

      errBox.appendChild(msg);
      errBox.appendChild(retryBtn);
      listContainer.appendChild(errBox);
      return;
    }

    if (state.loadingList && state.conversations.length === 0) {
      const loading = document.createElement('div');
      loading.className = 'av-sidebar-state';
      loading.textContent = 'Loading chats…';
      listContainer.appendChild(loading);
      return;
    }

    if (state.conversations.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'av-sidebar-state';
      empty.textContent = 'No saved chats yet.';
      listContainer.appendChild(empty);
      return;
    }

    state.conversations.forEach((conv) => {
      const isActive = conv.id === state.activeConversationId;
      const row = document.createElement('div');
      row.className = `av-sidebar-chat-row${isActive ? ' active' : ''}`;
      row.setAttribute('role', 'listitem');

      const selectBtn = document.createElement('button');
      selectBtn.type = 'button';
      selectBtn.className = 'av-sidebar-chat-btn';
      if (isActive) selectBtn.setAttribute('aria-current', 'true');
      selectBtn.title = conv.title || 'Untitled conversation';
      selectBtn.addEventListener('click', () => openConversation(conv.id));

      const titleSpan = document.createElement('span');
      titleSpan.className = 'av-sidebar-chat-title';
      titleSpan.textContent = conv.title || 'New Chat Session';

      const timeSpan = document.createElement('span');
      timeSpan.className = 'av-sidebar-chat-time';
      const rel = formatRelative(conv.updated_at);
      const countText = `${conv.message_count || 0} msg`;
      timeSpan.textContent = rel ? `${rel} · ${countText}` : countText;

      selectBtn.appendChild(titleSpan);
      selectBtn.appendChild(timeSpan);

      const actions = document.createElement('div');
      actions.className = 'av-sidebar-chat-actions';

      const renameBtn = document.createElement('button');
      renameBtn.type = 'button';
      renameBtn.className = 'av-sidebar-chat-action';
      renameBtn.textContent = '✎';
      renameBtn.title = 'Rename chat';
      renameBtn.setAttribute('aria-label', `Rename ${conv.title || 'chat'}`);
      renameBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        renameConversation(conv.id);
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'av-sidebar-chat-action danger';
      delBtn.textContent = '✕';
      delBtn.title = 'Delete chat';
      delBtn.setAttribute('aria-label', `Delete ${conv.title || 'chat'}`);
      delBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        deleteConversation(conv.id);
      });

      actions.appendChild(renameBtn);
      actions.appendChild(delBtn);

      row.appendChild(selectBtn);
      row.appendChild(actions);
      listContainer.appendChild(row);
    });
  }

  function restoreWorkspaceChildren() {
    state.lastThreadFingerprint = '';
    const scroller = document.querySelector(CHAT_SCROLLER_SELECTOR);
    if (!scroller) return;
    const existing = document.getElementById(THREAD_MOUNT_ID);
    if (existing) existing.remove();
    scroller.querySelectorAll('[data-av-cm-workspace-hidden="true"]').forEach((el) => {
      el.style.display = el.getAttribute('data-av-cm-prev-display') || '';
      el.removeAttribute('data-av-cm-workspace-hidden');
      el.removeAttribute('data-av-cm-prev-display');
    });
  }

  function buildMessageNode(role, label, content, timestamp, isPending, metadata) {
    const group = document.createElement('div');
    group.className = `av-cm-msg-group ${role}${isPending ? ' pending' : ''}`;

    const hdr = document.createElement('div');
    hdr.className = 'av-cm-msg-hdr';
    const who = document.createElement('strong');
    who.textContent = label;
    hdr.appendChild(who);
    if (timestamp) {
      const sep = document.createElement('span');
      sep.textContent = '•';
      const ts = document.createElement('span');
      ts.textContent = timestamp;
      hdr.appendChild(sep);
      hdr.appendChild(ts);
    }

    const bubble = document.createElement('div');
    bubble.className = 'av-cm-msg-bubble';
    if (role === 'assistant' && !isPending && window.AgentVerseMarkdown) {
      const meta = metadata && typeof metadata === 'object' ? metadata : {};
      const prov = meta.provenance && typeof meta.provenance === 'object' ? meta.provenance : {};
      const citations = Array.isArray(prov.citations) ? prov.citations : [];
      const sources = Array.isArray(prov.sources) && prov.sources.length > 0
        ? prov.sources
        : (Array.isArray(meta.sources) ? meta.sources : []);
      window.AgentVerseMarkdown.renderInto(bubble, content || '', {
        citations,
        sources,
        showSourcesFooter: true,
      });
    } else {
      bubble.textContent = content || '';
    }

    group.appendChild(hdr);
    group.appendChild(bubble);
    return group;
  }

  function renderWorkspaceThread(options) {
    const opts = options || {};
    const force = Boolean(opts.force);
    const scrollToBottom = Boolean(opts.scrollToBottom);

    const scroller = document.querySelector(CHAT_SCROLLER_SELECTOR);
    if (!scroller) return;

    if (!state.showingSavedThread || !state.activeDetail) {
      restoreWorkspaceChildren();
      return;
    }

    // Hide React's own message list / welcome view while showing the persisted SQLite thread
    Array.from(scroller.children).forEach((child) => {
      if (child.id === THREAD_MOUNT_ID) return;
      if (child.getAttribute('data-av-cm-workspace-hidden') !== 'true') {
        child.setAttribute('data-av-cm-prev-display', child.style.display || '');
        child.setAttribute('data-av-cm-workspace-hidden', 'true');
        child.style.display = 'none';
      }
    });

    let thread = document.getElementById(THREAD_MOUNT_ID);
    const needsMount = !thread || !scroller.contains(thread);
    if (needsMount) {
      thread = document.createElement('div');
      thread.id = THREAD_MOUNT_ID;
      thread.className = 'av-cm-workspace-thread';
      scroller.appendChild(thread);
    }

    const msgs = Array.isArray(state.activeDetail.messages) ? state.activeDetail.messages : [];
    const fp = JSON.stringify({
      id: state.activeDetail.id,
      msgIds: msgs.map((m) => m.id || `${m.role}:${m.created_at}:${(m.content || '').length}`),
      pending: state.pendingTurn || '',
    });

    // Skip rebuilding & scrolling when content is unchanged (prevents scroll lock!)
    if (!force && !needsMount && fp === state.lastThreadFingerprint) {
      if (scrollToBottom) {
        scroller.scrollTop = scroller.scrollHeight;
      }
      return;
    }

    const prevScrollTop = scroller.scrollTop;
    state.lastThreadFingerprint = fp;
    thread.textContent = '';

    if (msgs.length === 0 && !state.pendingTurn) {
      const empty = document.createElement('div');
      empty.className = 'av-sidebar-state';
      empty.textContent = 'No messages in this conversation yet. Send a message below to continue.';
      thread.appendChild(empty);
    } else {
      msgs.forEach((m) => {
        const role = m.role === 'user' ? 'user' : 'assistant';
        const label = role === 'user' ? 'You' : 'AgentVerse Orchestrator';
        thread.appendChild(
          buildMessageNode(role, label, m.content || '', formatRelative(m.created_at), false, m.metadata)
        );
      });
    }

    if (state.pendingTurn) {
      thread.appendChild(buildMessageNode('user', 'You', state.pendingTurn, 'Just now', false));
      thread.appendChild(buildMessageNode('assistant', 'AgentVerse Orchestrator', 'Thinking…', '', true));
    }

    if (scrollToBottom) {
      scroller.scrollTop = scroller.scrollHeight;
    } else if (!needsMount) {
      scroller.scrollTop = prevScrollTop;
    }
  }

  async function refreshConversations() {
    if (state.listRequestInFlight) return;
    state.listRequestInFlight = true;
    state.loadingList = true;
    state.listError = '';
    renderSidebarList(false);
    try {
      const data = await apiJson('/api/v1/conversations');
      state.conversations = Array.isArray(data.conversations) ? data.conversations : [];
    } catch (err) {
      state.listError = `Unable to load chats: ${err.message}`;
    } finally {
      state.loadingList = false;
      state.listRequestInFlight = false;
      renderSidebarList(false);
    }
  }

  async function openConversation(convId) {
    const reqSeq = ++state.detailRequestSeq;
    const aside = document.querySelector('aside');
    const chatBtn = aside ? findChatNavButton(aside) : null;
    if (chatBtn && !document.querySelector(CHAT_SCROLLER_SELECTOR)) {
      chatBtn.click();
    }

    try {
      const detail = await apiJson(`/api/v1/conversations/${encodeURIComponent(convId)}`);
      if (reqSeq !== state.detailRequestSeq) return; // stale response guard
      const isNewConversation = state.activeConversationId !== detail.id || !state.showingSavedThread;
      const prevCount = (state.activeDetail && Array.isArray(state.activeDetail.messages))
        ? state.activeDetail.messages.length
        : 0;
      const nextCount = Array.isArray(detail.messages) ? detail.messages.length : 0;
      const shouldScroll = isNewConversation || nextCount > prevCount;
      setActiveId(detail.id);
      state.activeDetail = detail;
      state.showingSavedThread = true;
      renderSidebarList(false);
      renderWorkspaceThread({ force: true, scrollToBottom: shouldScroll });
      if (shouldScroll) {
        setTimeout(() => renderWorkspaceThread({ scrollToBottom: true }), 120);
      }
    } catch (err) {
      if (reqSeq !== state.detailRequestSeq) return;
      if (err.status === 404) {
        if (state.activeConversationId === convId) {
          setActiveId(null);
          state.activeDetail = null;
          state.showingSavedThread = false;
          restoreWorkspaceChildren();
        }
        showBanner('That saved conversation was not found.', 'warn');
        await refreshConversations();
      } else {
        // Preserve previously active session ID and visible thread on error
        showBanner(`Unable to open conversation: ${err.message}`, 'error');
      }
    }
  }

  async function renameConversation(convId) {
    const existing = state.conversations.find((c) => c.id === convId);
    const nextTitle = window.prompt('Rename conversation:', existing ? existing.title : '');
    if (!nextTitle || !nextTitle.trim()) return;
    try {
      const updated = await apiJson(`/api/v1/conversations/${encodeURIComponent(convId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ title: nextTitle.trim() }),
      });
      if (state.activeDetail && state.activeDetail.id === convId) {
        state.activeDetail.title = updated.title;
      }
      await refreshConversations();
    } catch (err) {
      showBanner(`Unable to rename chat: ${err.message}`, 'error');
    }
  }

  async function deleteConversation(convId) {
    const existing = state.conversations.find((c) => c.id === convId);
    const label = existing ? `"${existing.title}"` : 'this conversation';
    if (!window.confirm(`Delete ${label} and all of its messages?`)) return;
    try {
      await apiJson(`/api/v1/conversations/${encodeURIComponent(convId)}`, { method: 'DELETE' });
      if (state.activeConversationId === convId) {
        state.detailRequestSeq += 1;
        setActiveId(null);
        state.activeDetail = null;
        state.showingSavedThread = false;
        state.pendingTurn = null;
        restoreWorkspaceChildren();
      }
      await refreshConversations();
    } catch (err) {
      showBanner(`Unable to delete chat: ${err.message}`, 'error');
    }
  }

  function scheduleSync() {
    if (hookScheduled) return;
    hookScheduled = true;
    window.requestAnimationFrame(() => {
      hookScheduled = false;
      const aside = document.querySelector('aside');
      if (aside) {
        ensureSidebarMount(aside);
        renderSidebarList(false);
      }
      if (state.showingSavedThread && state.activeDetail) {
        renderWorkspaceThread({ force: false, scrollToBottom: false });
      }
    });
  }

  function isOwnNodeMutation(mutation) {
    const target = mutation.target;
    if (!target || target.nodeType !== 1) return false;
    return Boolean(
      target.closest(`#${SIDEBAR_MOUNT_ID}`) ||
      target.closest(`#${THREAD_MOUNT_ID}`) ||
      target.closest('.av-cm-banner')
    );
  }

  function startObserver() {
    if (observer) return;
    observer = new MutationObserver((mutations) => {
      if (mutations.every(isOwnNodeMutation)) return;
      scheduleSync();
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  // Intercept POST /api/v1/query to attach active conversation_id + unique per-turn request_id
  const prevFetch = window.fetch;
  window.fetch = async function (...args) {
    let url = '';
    let sentQuery = null;
    let isQueryCall = false;
    try {
      url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url ? args[0].url : '');
      const opts = args[1];
      if (url.includes('/api/v1/query') && opts && typeof opts.body === 'string') {
        isQueryCall = true;
        const parsed = JSON.parse(opts.body);
        if (parsed && typeof parsed === 'object') {
          sentQuery = typeof parsed.query === 'string' ? parsed.query : null;
          if (!parsed.conversation_id && state.activeConversationId) {
            parsed.conversation_id = state.activeConversationId;
          }
          if (!parsed.request_id) {
            parsed.request_id = newRequestId();
          }
          args[1] = { ...opts, body: JSON.stringify(parsed) };
          if (state.showingSavedThread && sentQuery) {
            state.pendingTurn = sentQuery;
            renderWorkspaceThread({ force: true, scrollToBottom: true });
          }
        }
      }
    } catch {
      // Never break outgoing requests
    }

    const resp = await prevFetch.apply(this, args);
    if (isQueryCall) {
      try {
        const cloned = resp.clone();
        cloned
          .json()
          .then((data) => {
            state.pendingTurn = null;
            if (data && data.conversation_id) {
              setActiveId(String(data.conversation_id));
            }
            if (data && data.history_saved === false) {
              showBanner(
                `Reply succeeded, but saving history failed: ${data.history_error || 'storage unavailable'}`,
                'warn'
              );
              if (state.showingSavedThread) renderWorkspaceThread({ force: true, scrollToBottom: false });
            } else if (data && data.history_saved === true) {
              refreshConversations();
              if (state.showingSavedThread && data.conversation_id) {
                openConversation(String(data.conversation_id));
              }
            } else if (state.showingSavedThread) {
              renderWorkspaceThread({ force: true, scrollToBottom: false });
            }
          })
          .catch(() => {
            state.pendingTurn = null;
            if (state.showingSavedThread) renderWorkspaceThread({ force: true, scrollToBottom: false });
          });
      } catch {
        state.pendingTurn = null;
      }
    }
    return resp;
  };

  function init() {
    startObserver();
    scheduleSync();
    refreshConversations().then(() => {
      if (state.activeConversationId && state.conversations.some((c) => c.id === state.activeConversationId)) {
        openConversation(state.activeConversationId);
      } else if (state.activeConversationId) {
        setActiveId(null);
        renderSidebarList(true);
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
