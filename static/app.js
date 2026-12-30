// 聊天前端：登录/注册（JWT）+ 会话列表 + SSE 流式对话

const $ = (id) => document.getElementById(id);

const authView = $('auth-view');
const appView = $('app-view');
const authForm = $('auth-form');
const authUsername = $('auth-username');
const authPassword = $('auth-password');
const authSubmit = $('auth-submit');
const authError = $('auth-error');
const authSub = $('auth-sub');
const authTip = $('auth-tip');
const authModeBtn = $('auth-mode-btn');

const chatEl = $('chat');
const inputEl = $('input');
const sendBtn = $('send');
const systemEl = $('system');
const convListEl = $('conv-list');
const convTitleEl = $('conv-title');
const newConvBtn = $('new-conv');
const userNameEl = $('user-name');
const logoutBtn = $('logout');

const TOKEN_KEY = 'llmops_token';

let token = localStorage.getItem(TOKEN_KEY) || '';
let currentUser = null;      // { id, username, role }
let currentConvId = null;    // 当前会话 id；null 表示尚未创建
let currentConvTitle = '';
let busy = false;            // 是否正在请求中
let authMode = 'login';      // 'login' | 'register'

// ---------- 鉴权视图 ----------
function setAuthMode(mode) {
  authMode = mode;
  const isLogin = mode === 'login';
  authSub.textContent = isLogin ? '登录以开始对话' : '注册新账号（首个注册用户为管理员）';
  authSubmit.textContent = isLogin ? '登录' : '注册';
  authTip.textContent = isLogin ? '还没有账号？' : '已经有账号了？';
  authModeBtn.textContent = isLogin ? '去注册' : '去登录';
  authPassword.placeholder = isLogin ? '请输入密码' : '至少 10 位，需包含字母和数字';
  authError.textContent = '';
}

function showAuth(message = '') {
  appView.classList.add('hidden');
  authView.classList.remove('hidden');
  authError.textContent = message;
  authPassword.value = '';
  authUsername.focus();
}

function showApp() {
  authView.classList.add('hidden');
  appView.classList.remove('hidden');
}

function logout(message = '') {
  token = '';
  currentUser = null;
  currentConvId = null;
  currentConvTitle = '';
  localStorage.removeItem(TOKEN_KEY);
  chatEl.innerHTML = '';
  convListEl.innerHTML = '';
  showAuth(message);
}

authModeBtn.addEventListener('click', () => setAuthMode(authMode === 'login' ? 'register' : 'login'));

authForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const username = authUsername.value.trim();
  const password = authPassword.value;
  if (!username || !password) {
    authError.textContent = '请输入用户名和密码';
    return;
  }
  authSubmit.disabled = true;
  authError.textContent = '';
  try {
    const endpoint = authMode === 'login' ? '/auth/login' : '/auth/register';
    let resp = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    let data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || ('请求失败: HTTP ' + resp.status));
    }
    // 注册成功后自动登录
    if (authMode === 'register') {
      resp = await fetch('/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || '注册成功，但自动登录失败，请手动登录');
    }
    token = data.token || '';
    if (!token) throw new Error('登录响应缺少 token');
    localStorage.setItem(TOKEN_KEY, token);
    authPassword.value = '';
    await enterApp();
  } catch (err) {
    authError.textContent = err.message;
  } finally {
    authSubmit.disabled = false;
  }
});

logoutBtn.addEventListener('click', () => logout());

// ---------- 通用请求 ----------
async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (token) {
    headers['Authorization'] = 'Bearer ' + token;
    headers['X-Auth-Token'] = token;
  }
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) {
    logout('登录已过期，请重新登录');
    throw new Error('未登录或登录已过期');
  }
  return resp;
}

async function requestJSON(path, options = {}) {
  const resp = await api(path, options);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
  return data;
}

// ---------- 进入应用 ----------
async function enterApp() {
  try {
    // /auth/login 不返回 role，/auth/me 拿完整用户信息
    currentUser = await requestJSON('/auth/me');
  } catch (err) {
    if (token) logout(err.message);
    return;
  }
  showApp();
  userNameEl.textContent = currentUser.username + (currentUser.role === 'admin' ? '（管理员）' : '');
  startNewChat();
  await loadConversations();
}

// ---------- 会话列表 ----------
async function loadConversations() {
  try {
    const list = await requestJSON('/conversations');
    renderConversations(Array.isArray(list) ? list : []);
  } catch (err) {
    // 登录过期时 logout 已经处理；其他错误静默，避免打断聊天
  }
}

function renderConversations(list) {
  convListEl.innerHTML = '';
  if (!list.length) {
    const empty = document.createElement('div');
    empty.className = 'conv-empty';
    empty.textContent = '暂无会话';
    convListEl.appendChild(empty);
    return;
  }
  for (const c of list) {
    const item = document.createElement('div');
    item.className = 'conv-item' + (c.id === currentConvId ? ' active' : '');

    const title = document.createElement('button');
    title.type = 'button';
    title.className = 'conv-title';
    title.textContent = c.title || '新对话';
    title.title = c.title || '新对话';
    title.addEventListener('click', () => openConversation(c.id));

    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'conv-del';
    del.textContent = '×';
    del.title = '删除会话';
    del.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (busy) return;
      if (!confirm('删除该会话及全部消息？')) return;
      try {
        await requestJSON('/conversations/' + c.id, { method: 'DELETE' });
        if (currentConvId === c.id) startNewChat();
        await loadConversations();
      } catch (err) {
        if (token) alert(err.message);
      }
    });

    item.append(title, del);
    convListEl.appendChild(item);
  }
}

async function openConversation(id) {
  if (busy) return;
  try {
    const conv = await requestJSON('/conversations/' + id);
    currentConvId = conv.id;
    currentConvTitle = conv.title || '新对话';
    convTitleEl.textContent = currentConvTitle;
    chatEl.innerHTML = '';
    for (const m of conv.messages || []) {
      addMessage(m.role === 'user' ? 'user' : 'assistant', m.content);
    }
    await loadConversations();
  } catch (err) {
    if (token) alert(err.message);
  }
}

function startNewChat() {
  currentConvId = null;
  currentConvTitle = '';
  convTitleEl.textContent = '';
  chatEl.innerHTML = '';
  loadConversations();
}

newConvBtn.addEventListener('click', () => {
  if (busy) return;
  startNewChat();
  inputEl.focus();
});

// ---------- 消息渲染 ----------
function addMessage(role, text) {
  const row = document.createElement('div');
  row.className = 'msg ' + role;
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.textContent = text;
  row.appendChild(bubble);
  chatEl.appendChild(row);
  scrollToBottom();
  return bubble;
}

function appendText(bubble, text) {
  bubble.textContent += text;
  scrollToBottom();
}

function scrollToBottom() {
  chatEl.scrollTop = chatEl.scrollHeight;
}

// ---------- 发送消息（SSE 流式） ----------
async function send() {
  const text = inputEl.value.trim();
  if (!text || busy) return;

  inputEl.value = '';
  inputEl.style.height = 'auto';
  addMessage('user', text);
  const bubble = addMessage('assistant', '');

  busy = true;
  sendBtn.disabled = true;
  let full = '';
  let failed = false;

  try {
    // 懒创建会话：首条消息发送前才建，避免产生大量空会话
    if (!currentConvId) {
      const conv = await requestJSON('/conversations', { method: 'POST' });
      currentConvId = conv.id;
      currentConvTitle = conv.title || '新对话';
      convTitleEl.textContent = currentConvTitle;
    }

    const system = systemEl.value.trim();
    const payload = {
      message: text,
      session_id: currentConvId,
      ...(system ? { system } : {}),
    };

    const resp = await api('/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.error || ('HTTP ' + resp.status));
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    const processEvents = () => {
      let sep;
      while ((sep = buffer.indexOf('\n\n')) !== -1) {
        const rawEvent = buffer.slice(0, sep);
        buffer = buffer.slice(sep + 2);
        for (const line of rawEvent.split('\n')) {
          if (!line.startsWith('data:')) continue;
          const data = line.slice(5).trim();
          if (!data || data === '[DONE]') continue;
          try {
            const obj = JSON.parse(data);
            if (obj.delta) {
              full += obj.delta;
              appendText(bubble, obj.delta);
            }
            if (obj.error) {
              failed = true;
              bubble.classList.add('error');
              appendText(bubble, '\n[错误] ' + obj.error);
            }
          } catch (_) {
            // 忽略无法解析的行
          }
        }
      }
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        // 末尾补一个分隔符，确保缓冲区里最后一条事件也被解析
        buffer += '\n\n';
        processEvents();
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      processEvents();
    }

    if (!full && !failed) {
      bubble.textContent = '（没有返回内容）';
    }
  } catch (e) {
    failed = true;
    bubble.classList.add('error');
    appendText(bubble, (bubble.textContent ? '\n' : '') + '[请求失败] ' + e.message);
  } finally {
    busy = false;
    sendBtn.disabled = false;
  }

  // 刷新会话列表（标题/最后消息可能已变化）
  loadConversations();
}

sendBtn.addEventListener('click', send);

inputEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    send();
  }
});

inputEl.addEventListener('input', () => {
  inputEl.style.height = 'auto';
  inputEl.style.height = Math.min(inputEl.scrollHeight, 120) + 'px';
});

// ---------- 启动 ----------
setAuthMode('login');
if (token) {
  enterApp();
} else {
  showAuth();
}
