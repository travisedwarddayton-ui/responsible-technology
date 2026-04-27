// Virtual Marker rules engine console
// One-page chat client. Talks to /chat (the LLM tool-using loop).

const $messages = document.getElementById('messages');
const $input    = document.getElementById('input');
const $send     = document.getElementById('send');
const $form     = document.getElementById('composer');
const $health   = document.getElementById('health');

let history = []; // { role, content, tool_calls?, tool_call_id?, name? }

// ── health ──────────────────────────────────────────────────────────────
async function checkHealth() {
  try {
    const r = await fetch('/chat/health');
    const j = await r.json();
    if (j.llm === 'ok') {
      $health.textContent = `LLM ok · ${j.model} · ${j.tools} tools`;
      $health.className = 'hint ok';
    } else {
      $health.textContent = `LLM unreachable (${j.endpoint}) · ${j.error || ''}`;
      $health.className = 'hint err';
    }
  } catch (e) {
    $health.textContent = `health check failed: ${e}`;
    $health.className = 'hint err';
  }
}
checkHealth();

// ── render ──────────────────────────────────────────────────────────────
function renderMarkdownLite(text) {
  if (!text) return '';
  // VERY light markdown — bold, code, lists, paragraphs
  let html = text
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/```([\s\S]*?)```/g, (_, c) => `<pre>${c.trim()}</pre>`);
  // paragraph splits + lists
  const blocks = html.split(/\n{2,}/).map(b => {
    if (/^[-*]\s/.test(b)) {
      const items = b.split(/\n/).map(line =>
        `<li>${line.replace(/^[-*]\s/, '')}</li>`).join('');
      return `<ul>${items}</ul>`;
    }
    if (/^\d+\.\s/.test(b)) {
      const items = b.split(/\n/).map(line =>
        `<li>${line.replace(/^\d+\.\s/, '')}</li>`).join('');
      return `<ol>${items}</ol>`;
    }
    return `<p>${b.replace(/\n/g, '<br>')}</p>`;
  });
  return blocks.join('');
}

function appendUser(text) {
  const el = document.createElement('div');
  el.className = 'msg user';
  el.innerHTML = `<div class="role">you</div><div class="body">${renderMarkdownLite(text)}</div>`;
  $messages.appendChild(el);
  $messages.scrollTop = $messages.scrollHeight;
}

function appendAssistant(text, toolCalls) {
  const el = document.createElement('div');
  el.className = 'msg assistant';
  let body = '';
  if (toolCalls && toolCalls.length) {
    for (const tc of toolCalls) {
      body += `
        <details class="tool-call">
          <summary>${escapeHtml(tc.name)}(${escapeHtml(JSON.stringify(tc.arguments))})</summary>
          <div class="body">
            <pre>${escapeHtml(JSON.stringify(tc.result, null, 2))}</pre>
          </div>
        </details>
      `;
    }
  }
  body += renderMarkdownLite(text || '');
  el.innerHTML = `<div class="role">virtual marker</div><div class="body">${body}</div>`;
  $messages.appendChild(el);
  $messages.scrollTop = $messages.scrollHeight;
}

function appendThinking() {
  const el = document.createElement('div');
  el.className = 'msg assistant';
  el.innerHTML = `<div class="role">virtual marker</div>
    <div class="thinking">
      <span class="t-text">thinking…</span>
      <span class="t-elapsed" style="margin-left:8px;color:var(--dim);font-size:11px;">0s</span>
      <button type="button" class="t-cancel" style="margin-left:auto;background:transparent;border:1px solid var(--border);color:var(--dim);font-size:11px;padding:2px 8px;border-radius:4px;cursor:pointer;">cancel</button>
    </div>`;
  $messages.appendChild(el);
  $messages.scrollTop = $messages.scrollHeight;
  return el;
}

function appendError(text) {
  const el = document.createElement('div');
  el.className = 'msg system';
  el.textContent = text;
  $messages.appendChild(el);
}

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ── send ────────────────────────────────────────────────────────────────
const REQUEST_TIMEOUT_MS = 120000;   // 2 min — plenty for local LLM

async function send(text) {
  const trimmed = text.trim();
  if (!trimmed) return;
  appendUser(trimmed);
  history.push({ role: 'user', content: trimmed });

  $send.disabled = true;
  $input.disabled = true;
  const thinkingEl = appendThinking();

  // Live elapsed counter
  const t0 = Date.now();
  const elapsedEl = thinkingEl.querySelector('.t-elapsed');
  const tick = setInterval(() => {
    elapsedEl.textContent = `${Math.floor((Date.now() - t0) / 1000)}s`;
  }, 500);

  // Cancel control
  const ctrl = new AbortController();
  const timeoutId = setTimeout(() => ctrl.abort('timeout'), REQUEST_TIMEOUT_MS);
  const cancelBtn = thinkingEl.querySelector('.t-cancel');
  cancelBtn.addEventListener('click', () => ctrl.abort('user_cancel'));

  try {
    const resp = await fetch('/chat', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ messages: history }),
      signal: ctrl.signal,
    });
    if (!resp.ok) {
      thinkingEl.remove();
      const err = await resp.text();
      appendError(`error ${resp.status}: ${err}`);
      // roll back the user message we added so retry doesn't double it
      history.pop();
      return;
    }
    const data = await resp.json();
    thinkingEl.remove();

    history = data.messages;
    const lastAsst = [...data.messages].reverse().find(
      m => m.role === 'assistant' && m.content
    );
    appendAssistant(lastAsst ? lastAsst.content : '(no reply)',
                    data.tool_calls || []);
  } catch (e) {
    thinkingEl.remove();
    history.pop();   // roll back user message
    if (ctrl.signal.aborted) {
      const reason = ctrl.signal.reason === 'user_cancel' ? 'cancelled' : 'timed out (>2 min)';
      appendError(`request ${reason}. Local LLM may be slow under load — try a shorter question or check the workbench GPU.`);
    } else {
      appendError(`network error: ${e.message || e}`);
    }
  } finally {
    clearInterval(tick);
    clearTimeout(timeoutId);
    $send.disabled = false;
    $input.disabled = false;
    $input.focus();
  }
}

// ── wire ────────────────────────────────────────────────────────────────
$form.addEventListener('submit', (e) => {
  e.preventDefault();
  const text = $input.value;
  $input.value = '';
  send(text);
});
$input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    $form.requestSubmit();
  }
});

// Click any prompt → fill the input (and close mobile drawer)
document.addEventListener('click', (e) => {
  const li = e.target.closest('aside .prompts li');
  if (!li) return;
  $input.value = li.textContent.trim();
  closeSidebar();
  $input.focus();
});

// ── Mobile sidebar drawer ───────────────────────────────────────────────
const $menuToggle = document.getElementById('menu-toggle');
const $backdrop   = document.getElementById('sidebar-backdrop');

function openSidebar() {
  document.body.classList.add('sidebar-open');
  $menuToggle.setAttribute('aria-expanded', 'true');
  $backdrop.hidden = false;
}
function closeSidebar() {
  document.body.classList.remove('sidebar-open');
  $menuToggle.setAttribute('aria-expanded', 'false');
}
$menuToggle.addEventListener('click', () => {
  if (document.body.classList.contains('sidebar-open')) closeSidebar();
  else openSidebar();
});
$backdrop.addEventListener('click', closeSidebar);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeSidebar();
});

// First-load welcome
appendAssistant(
  "Welcome. Ask me anything about the rules engine — personas, decisions, " +
  "rules, simulations, audit chain. Click a prompt on the left to try one."
);
