'use strict';

const $ = selector => document.querySelector(selector);
const $$ = selector => document.querySelectorAll(selector);
const icon = window.icons;
const modelNames = {deepseek: 'DeepSeek', kimi: 'Kimi', glm: 'GLM', minimax: 'MiniMax'};
const defaults = {
  dry_run: false, disease_name: '', candidate_generation_goal: '', literature_email: '',
  output_label: 'robin_agent', literature_query_count: 5, candidate_count: 8,
  assay_count: 5, ranking_pair_count: 20, falcon_subqueries: 2, falcon_per_subquery_top_k: 4,
  round_2_enabled: true, use_fulltext_round2: true, validate_dois: true,
  language: '简体中文', max_tokens: 4096, max_concurrent_requests: 2,
};
let settings = {...defaults};
let state = {threads: [], runs: [], models: Object.keys(modelNames), busy: false};
let thread = null;
let model = 'deepseek';
let endpointId = null;
let personal = {};
let localHealth;
let mode = 'chat';
let attachments = [];
let sending = false;
let revision = 0;
const drafts = new Map();
const box = $('#question');
const transcript = $('#transcript');
const dialog = $('#modal');
const mobile = matchMedia('(max-width: 760px)');

function esc(text) {
  return String(text).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);
}

let toastTimer;
function notify(message) {
  const notice = $('#notice');
  (dialog.open ? dialog : document.body).append(notice);
  notice.textContent = message;
  notice.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => notice.hidden = true, 4400);
}

async function request(url, method = 'GET', data) {
  const headers = {'X-Robin': '1'};
  let body = data;
  if (data && !(data instanceof FormData)) {
    body = JSON.stringify(data);
    headers['Content-Type'] = 'application/json';
  }
  let response;
  try {
    response = await fetch('/api/' + url, {method, headers, body});
  } catch {
    throw new Error('无法连接本机 Robin 服务。');
  }
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || '请求失败，请检查本地服务。');
  }
  return response;
}

async function api(...args) {
  return (await request(...args)).json();
}

function action(fn) {
  return async e => {
    if (e.type === 'submit') e.preventDefault();
    try { await fn(e); } catch (err) { notify(err.message); }
  };
}

for (const el of $$('[data-icon]')) {
  el.innerHTML = icon(el.dataset.icon, Number(el.dataset.size) || 18);
  if (el.title) el.setAttribute('aria-label', el.title);
}

function showSidebar(show) {
  document.body.classList.toggle('sidebar-open', show);
  $('#shade').hidden = !(mobile.matches && show);
  $('#sidebar').inert = !show;
}
mobile.onchange = () => showSidebar(!mobile.matches);
showSidebar(!mobile.matches);
$('#expand').onclick = () => showSidebar(true);
$('#collapse').onclick = $('#shade').onclick = () => showSidebar(false);

function hideMenus() {
  for (const menu of $$('.menu')) menu.hidden = true;
  for (const button of $$('[aria-expanded]')) button.setAttribute('aria-expanded', 'false');
}
function openMenu(button, menu) {
  const open = menu.hidden;
  hideMenus();
  if (open) {
    menu.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    menu.querySelector('button').focus();
  }
}
document.addEventListener('click', e => {
  if (!e.target.closest('.popover')) hideMenus();
});
document.addEventListener('focusin', e => {
  if (!e.target.closest('.popover')) hideMenus();
});
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || dialog.open) return;
  const trigger = $('[aria-expanded="true"]');
  if (trigger) {
    hideMenus();
    trigger.focus();
  } else if (mobile.matches) showSidebar(false);
});

function modal(title, content, wide = false) {
  hideMenus();
  $('#caption').textContent = title;
  $('#body').innerHTML = content;
  $('#body').scrollTop = 0;
  dialog.classList.toggle('wide', wide);
  if (!dialog.open) dialog.showModal();
  $('#body [autofocus]')?.focus();
}
$('#close').onclick = () => dialog.close();
dialog.onclick = e => {
  if (e.target !== dialog) return;
  const r = dialog.getBoundingClientRect();
  if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dialog.close();
};
dialog.onclose = () => {
  document.body.append($('#notice'));
  $('#body').replaceChildren();
};

const logo = (id, size) => window.modelIcon?.(id, size) || icon('brain-circuit', size);

function qoderButtons() {
  return state.models.map(id => `
    <button data-model="${esc(id)}">${logo(id, 21)}${esc(modelNames[id])}
    ${!endpointId && id === model ? icon('check', 16) : ''}</button>`).join('');
}

function modelLabel(connection) {
  return connection.kind === 'workbuddy_cli' && connection.model === 'default' ? 'WorkBuddy 默认' : connection.model;
}

function updateModel() {
  const label = !endpointId ? modelNames[model] : endpointId === personal.endpoint_id ? modelLabel(personal) : model;
  const symbol = endpointId ? icon('network', 21) : logo(model, 24);
  $('#model').innerHTML = symbol + `<span>${esc(label)}</span>` + icon('chevron-down', 16);
  $('#model').title = '选择模型 · ' + label;
  $('#models').innerHTML = '<small>本机 Qoder</small>' + qoderButtons() +
    (personal.endpoint_id ? `<small>${sourceName(personal.kind)}</small>
      <button data-personal title="${esc(modelLabel(personal))}">${rowLabel(modelLabel(personal), 'network')}
      ${endpointId === personal.endpoint_id ? icon('check', 16) : ''}</button>` : '') +
    `<button data-access>${icon('settings-2', 18)}模型接入与 API Key</button>`;
  $('#simulation').hidden = !settings.dry_run;
  drawConnection();
}
$('#model').onclick = () => openMenu($('#model'), $('#models'));
$('#models').onclick = action(async e => {
  if (e.target.closest('[data-access]')) return access();
  if (e.target.closest('[data-personal]')) return chooseModel(personal.model, personal.endpoint_id);
  const id = e.target.closest('[data-model]')?.dataset.model;
  if (id) chooseModel(id);
});

function chooseModel(id, endpoint = null) {
  hideMenus();
  if (mobile.matches) showSidebar(false);
  if (thread && (thread.endpoint_id || null) !== endpoint) {
    selectThread(null);
    notify('已新建对话，原会话仍使用原接入。');
  }
  model = id;
  endpointId = endpoint;
  updateModel();
  box.focus();
}

function sourceName(kind) {
  if (kind === 'workbuddy_cli') return 'WorkBuddy 本机 CLI';
  return kind === 'workbuddy' ? 'WorkBuddy 反代' : '自定义 API';
}

async function access() {
  hideMenus();
  const [saved, health] = await Promise.all([api('connection'), api('health').catch(() => null)]);
  personal = saved;
  localHealth = health;
  updateModel();
  modal('模型接入', $('#access-form').innerHTML);
  const form = $('#credentials');
  const {base_url: address, model: name, api_key: key} = form.elements;
  const connect = $('#connect');
  const error = $('#probe-error');
  $('#local-models').innerHTML = qoderButtons();
  $('#qoder-state').textContent = localHealth?.online ? '本机 Qoder 已连接' : '本机 Qoder 未连接';
  $('#cli-state span').textContent = localHealth?.codebuddy ? '已检测到 codebuddy' : '未检测到 codebuddy';
  let kind;
  let route = saved.kind === 'workbuddy' ? 'workbuddy' : 'workbuddy_cli';
  function source(next) {
    if (kind === next) return;
    error.hidden = true;
    kind = next;
    const cli = kind === 'workbuddy_cli';
    const buddy = cli || kind === 'workbuddy';
    const current = kind === saved.kind;
    for (const tab of $$('[data-source]')) {
      tab.setAttribute('aria-pressed', String(tab.dataset.source === (buddy ? 'workbuddy' : kind)));
    }
    for (const tab of $$('[data-route]')) tab.setAttribute('aria-pressed', String(tab.dataset.route === kind));
    $('#local').hidden = kind !== 'qoder';
    form.hidden = kind === 'qoder';
    $('#routes').hidden = !buddy;
    $('#cli-state').hidden = $('#cli-note').hidden = !cli;
    $('#api-note').hidden = cli;
    for (const input of [address, key]) input.disabled = input.closest('label').hidden = cli;
    name.required = !cli;
    name.placeholder = cli ? '留空使用 CLI 默认模型' : '填写服务商提供的模型名';
    address.placeholder = kind === 'workbuddy' ? 'http://127.0.0.1:端口/v1' : 'https://api.example.com/v1';
    address.value = current ? saved.base_url : '';
    name.value = current && !(cli && saved.model === 'default') ? saved.model : '';
    key.value = '';
    key.placeholder = current ? '如需更换，请输入新密钥' : '仅用于此接口';
  }
  for (const tab of $$('[data-source]')) tab.onclick = () => {
    source(tab.dataset.source === 'workbuddy' ? route : tab.dataset.source);
  };
  for (const tab of $$('[data-route]')) tab.onclick = () => {
    route = tab.dataset.route;
    source(route);
  };
  source(!endpointId && localHealth?.online ? 'qoder' : saved.kind || (localHealth?.codebuddy ? route : 'external'));
  address.oninput = () => { key.value = ''; };
  if (saved.endpoint_id) {
    $('#connected').hidden = false;
    const detail = saved.kind === 'workbuddy_cli' && saved.model === 'default' ? '默认模型' : saved.model;
    $('#connected .label').innerHTML = `${icon('circle-check', 16)} ${sourceName(saved.kind)} · ${esc(detail)}
      ${saved.base_url ? '<small>' + esc(saved.base_url) + '</small>' : ''}`;
  }
  $('#local').onclick = e => {
    const id = e.target.closest('[data-model]')?.dataset.model;
    if (!id) return;
    dialog.close();
    chooseModel(id);
  };
  $('#disconnect').onclick = action(async () => {
    personal = await api('connection', 'DELETE');
    dialog.close();
    if (mobile.matches) showSidebar(false);
    if (!thread && endpointId) chooseModel('deepseek');
    else updateModel();
    notify('已清除 Robin 中的接入配置。');
  });
  form.onsubmit = action(async () => {
    if (connect.disabled) return;
    error.hidden = true;
    connect.disabled = true;
    connect.textContent = '正在测试…';
    const body = kind === 'workbuddy_cli' ? {kind, model: name.value.trim() || 'default'}
      : {kind, base_url: address.value, model: name.value, api_key: key.value};
    key.value = '';
    form.inert = true;
    $('#sources').inert = true;
    $('#disconnect').disabled = true;
    try {
      personal = await api('connection', 'POST', body);
      if (form.isConnected && dialog.open) {
        dialog.close();
        chooseModel(personal.model, personal.endpoint_id);
      } else {
        updateModel();
        notify('测试通过，可从模型菜单选择。');
      }
    } catch (err) {
      if (form.isConnected && dialog.open) {
        error.textContent = err.message;
        error.hidden = false;
        error.scrollIntoView({block: 'nearest'});
      }
    } finally {
      form.inert = false;
      if (form.isConnected) {
        $('#sources').inert = false;
        $('#disconnect').disabled = false;
      }
      connect.disabled = false;
      connect.textContent = '测试并使用';
    }
  });
}
$('#access').onclick = action(access);

function configure() {
  modal('研究设置', $('#config').innerHTML);
  const form = $('#params');
  function fill(values) {
    for (const [name, value] of Object.entries(values)) {
      const input = form.elements.namedItem(name);
      if (input.type === 'checkbox') input.checked = value;
      else input.value = value;
    }
    form.elements.use_fulltext_round2.disabled = !values.round_2_enabled;
  }
  fill(settings);
  form.elements.round_2_enabled.onchange = e => {
    form.elements.use_fulltext_round2.disabled = !e.target.checked;
  };
  $('#reset').onclick = () => fill(defaults);
  form.addEventListener('invalid', () => form.querySelector('details').open = true, true);
  form.onsubmit = action(() => {
    for (const name of Object.keys(defaults)) {
      const input = form.elements.namedItem(name);
      settings[name] = input.type === 'checkbox' ? input.checked :
        input.type === 'number' ? input.valueAsNumber : input.value.trim();
    }
    dialog.close();
    updateModel();
    updateInput();
  });
}
$('#settings').onclick = $('#preferences').onclick = $('#simulation').onclick = configure;

function updateInput() {
  const busy = state.busy || sending || thread?.status === 'running';
  const send = $('#send');
  const stop = $('#stop');
  send.hidden = thread?.status === 'running' && thread.mode === 'chat' && !thread.dry_run;
  stop.hidden = !send.hidden;
  stop.disabled = Boolean(thread?.cancelling);
  send.disabled = Boolean(busy || !box.value.trim());
  send.title = busy ? '正在运行，请稍候' : '发送';
  if (send.classList.contains('busy') !== Boolean(busy)) {
    send.classList.toggle('busy', Boolean(busy));
    send.innerHTML = busy ? icon('loader-circle', 20) : icon('arrow-up', 22);
  }
  box.placeholder = mode === 'research' ? (thread?.run_dir ? '描述新数据和下一轮研究目标…' : '描述研究问题、背景和目标…') :
    thread ? '继续提问…' : '提出问题，或描述你的研究目标…';
  box.style.height = 'auto';
  box.style.height = box.scrollHeight + 'px';
}
function setMode(next) {
  if (next === 'research' && thread?.read_only) {
    notify('历史版本仅可查看和追问，继续研究请新建对话。');
    return;
  }
  if (next === 'chat' && attachments.some(a => /\.fcs$/i.test(a.file.name))) {
    notify('FCS 数据需要使用深度研究。');
    return;
  }
  mode = next;
  for (const button of $$('[data-mode]')) {
    button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
  }
  updateInput();
}
for (const button of $$('[data-mode]')) button.onclick = () => {
  setMode(button.dataset.mode);
  box.focus();
};
for (const button of $$('[data-starter]')) button.onclick = () => {
  if (!box.value.startsWith(button.dataset.starter)) {
    const prev = Array.from($$('[data-starter]')).find(el => box.value.startsWith(el.dataset.starter));
    box.value = button.dataset.starter + box.value.slice(prev?.dataset.starter.length || 0);
  }
  setMode(button.dataset.target || 'chat');
  box.focus();
};
box.oninput = updateInput;
box.onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    if (!$('#send').hidden && !$('#send').disabled) $('#prompt').requestSubmit();
  }
};

function fileChip({name, kind}, index) {
  const label = kind === 'data' ? '实验数据' : '参考资料';
  return `<span class="chip" title="${label}：${esc(name)}">
    ${icon(kind === 'data' ? 'table-2' : 'file-text', 16)}<span>${esc(name)}</span>
    ${index == null ? '' : `<button class="icon" type="button" title="移除附件" data-remove="${index}">${icon('x', 15)}</button>`}
    </span>`;
}
function drawAttachments() {
  $('#attachments').innerHTML = attachments.map(({file, kind}, i) => fileChip({name: file.name, kind}, i)).join('');
}
$('#add').onclick = () => openMenu($('#add'), $('#upload'));
for (const kind of ['data', 'evidence']) {
  const input = $('#' + kind);
  $('button[data-kind="' + kind + '"]').onclick = () => {
    hideMenus();
    input.click();
  };
  input.onchange = () => {
    const pending = [...attachments, ...Array.from(input.files, file => ({file, kind}))];
    input.value = '';
    if (kind === 'data' && thread?.read_only) return notify('请新建对话后再添加实验数据。');
    if (pending.length > 12 || pending.reduce((n, a) => n + a.file.size, 0) > 64 * 1024 * 1024) {
      return notify('单次最多添加 12 个附件，共 64 MiB。');
    }
    if (new Set(pending.map(a => a.file.name.toLowerCase())).size !== pending.length) {
      return notify('同一次上传的文件不能重名。');
    }
    attachments = pending;
    if (kind === 'data') setMode('research');
    drawAttachments();
    box.focus();
  };
}
$('#attachments').onclick = e => {
  const button = e.target.closest('[data-remove]');
  if (!button) return;
  attachments.splice(Number(button.dataset.remove), 1);
  drawAttachments();
};

function rowLabel(title, symbol, hint = '') {
  return `${icon(symbol, 17)}<span class="label">${esc(title)}${hint ? `<small>${esc(hint)}</small>` : ''}</span>`;
}
function historyIcon(item) {
  if (item.status === 'running') return 'loader-circle';
  if (item.status === 'failed') return 'circle-alert';
  return item.run_dir ? 'telescope' : 'message-square';
}
function historyList() {
  $('#history').innerHTML = state.threads.map(item => `
    <div class="row ${thread?.id === item.id ? 'active' : ''}">
      <button data-id="${esc(item.id)}" title="${esc(item.title)}">
        ${rowLabel(item.title, historyIcon(item))}
      </button>
      <button class="icon" data-more="${esc(item.id)}" title="管理对话">${icon('ellipsis', 16)}</button>
    </div>`).join('') || '<p>暂无对话记录</p>';
}

function editThread(item) {
  modal('管理对话', `
    <form id="rename">
      <label>对话名称<input id="title" value="${esc(item.title)}" maxlength="100" required autofocus></label>
      <footer><button type="button" id="delete" class="danger">${icon('trash-2', 16)}删除对话</button>
      <button class="primary">保存</button></footer>
    </form>`);
  $('#rename').onsubmit = action(async () => {
    await api('threads/' + item.id + '/rename', 'POST', {title: $('#title').value});
    dialog.close();
    await refresh();
  });
  $('#delete').onclick = () => {
    modal('删除这段对话？', `<p>对话记录将被删除。研究文件和已上传的附件仍保存在本机。</p>
      <footer><button id="cancel">取消</button><button id="confirm" class="danger">确认删除</button></footer>`);
    $('#cancel').onclick = () => dialog.close();
    $('#confirm').onclick = action(async () => {
      await api('threads/' + item.id, 'DELETE');
      dialog.close();
      if (item.id === thread?.id) selectThread(null, false);
      drafts.delete(item.id);
      await refresh();
    });
  };
}
$('#history').onclick = action(async e => {
  const button = e.target.closest('button');
  if (!button) return;
  if (button.dataset.more) {
    editThread(state.threads.find(t => t.id === button.dataset.more));
  } else {
    await visit(button.dataset.id);
  }
});

function browse(archive) {
  modal(archive ? '研究档案' : '搜索对话', `
    <input type="search" id="filter" placeholder="${archive ? '搜索研究主题或编号' : '搜索对话标题'}" autofocus>
    <div id="matches" class="list"></div>`);
  const list = archive ? state.runs : state.threads;
  function filter() {
    const text = $('#filter').value.toLowerCase().trim();
    $('#matches').innerHTML = list.filter(item =>
      (item.title + (archive ? ' ' + item.id : '')).toLowerCase().includes(text)
    ).map(item => `<button data-id="${esc(item.id)}">
      ${rowLabel(item.title, archive ? 'folder' : historyIcon(item),
        archive ? `${item.id} · 第 ${item.cycle} 轮` : new Date(item.updated_at).toLocaleString('zh-CN'))}
      ${icon('chevron-right', 16)}</button>`).join('') ||
      `<p>${text ? '没有匹配的结果' : archive ? '暂无研究档案' : '暂无对话记录'}</p>`;
  }
  $('#filter').oninput = filter;
  filter();
  $('#matches').onclick = action(async e => {
    const id = e.target.closest('button')?.dataset.id;
    if (!id) return;
    const target = archive ? (await api('import', 'POST', {id})).id : id;
    await visit(target);
    if (archive) await refresh();
  });
}
$('#search').onclick = () => browse(false);
$('#archive').onclick = action(async () => { await refresh(); browse(true); });

function fileURL(file) {
  return `threads/${thread.id}/files/${encodeURIComponent(file.key)}`;
}
function downloadLink(file) {
  return `<a class="icon" href="/api/${fileURL(file)}?download=1" download title="下载文件">${icon('download')}</a>`;
}
function fileList() {
  const files = thread.files;
  modal('研究文件', `<div class="list">${files.map((f, i) => `
    <div class="row">
      <button data-index="${i}">${rowLabel(f.title, 'file-text', `第 ${f.cycle} 轮 · ${f.name}`)}</button>
      ${downloadLink(f)}
    </div>`).join('')}</div>`);
  $('#body .list').onclick = action(async e => {
    const button = e.target.closest('button');
    if (button) await preview(files[button.dataset.index]);
  });
}
async function preview(file) {
  const response = await request(fileURL(file));
  const content = await response.text();
  const truncated = response.headers.has('X-Robin-Truncated');
  modal(file.title, `<div class="filebar">
      <button id="back">${icon('chevron-left', 16)}研究文件</button>
      <span>第 ${file.cycle} 轮</span>${downloadLink(file)}
    </div>${truncated ? '<p>预览仅显示前 512 KiB，下载可查看完整文件。</p>' : ''}
    <article class="markdown">${file.name.endsWith('.md') ? renderMD(content) : `<pre>${esc(content)}</pre>`}</article>`, true);
  $('#back').onclick = fileList;
}
$('#results').onclick = fileList;

function message(m, i) {
  const user = m.role === 'user';
  const files = m.attachments.map(a => fileChip(a)).join('');
  const copy = `<button class="icon copy" title="复制内容" data-copy="${i}">${icon('copy', 15)}</button>`;
  if (user) return `<article class="user">
    ${files ? `<div class="chips">${files}</div>` : ''}
    <div class="bubble">${esc(m.content)}</div>${copy}</article>`;
  return `<article class="assistant">
    <div class="author"><i>${icon('feather', 17)}</i>Robin
      <small>${esc(thread.endpoint_id ? m.model : modelNames[m.model])}${m.mode === 'chat' ? '' : ' · 深度研究'}</small>
      ${m.dry_run ? '<span class="badge">离线演练</span>' : ''}
    </div>
    <div class="markdown ${m.failed ? 'danger' : ''}">${renderMD(m.content)}</div>${copy}
  </article>`;
}

function drawActivity() {
  const area = $('#activity');
  const expanded = area.querySelector('details')?.open;
  const p = thread?.progress;
  const running = thread?.status === 'running';
  const research = thread?.mode !== 'chat';
  let html = '';
  if (running && !research && thread.partial && !thread.cancelling) {
    html = `<div class="author"><i>${icon('feather', 17)}</i>Robin <small>${esc(thread.endpoint_id ? thread.model : modelNames[thread.model])}</small></div>
            <div class="markdown streaming">${esc(thread.partial)}</div>`;
  } else if (running && (!research || !p)) {
    const status = thread.cancelling ? '正在停止…' : research ? '正在准备研究…' : '正在思考…';
    html = `<div class="working">${icon('loader-circle')}${status}</div>`;
  } else if (research && p) {
    html = `<details ${expanded ? 'open' : ''}>
      <summary>${icon(running ? 'loader-circle' : thread.research_status === 'completed' ? 'circle-check' : 'circle-alert')}
        第 ${p.cycle} 轮 · ${running ? esc(p.stage) : thread.research_status === 'completed' ? '研究完成' : '研究中断'}
        <small>${p.done} / ${p.total}</small>${icon('chevron-down', 16)}
      </summary>
      <progress max="${p.total}" value="${p.done}"></progress>
      <ul>${p.stages.map(s => `<li>${icon(s.done ? 'circle-check' : 'circle', 14)}${esc(s.name)}</li>`).join('')}</ul>
      <small>${esc(p.calls)} 次调用 · ${esc(p.tokens)} tokens</small>
    </details>`;
  }
  if (!running && thread?.research_status === 'failed' && !thread.read_only) {
    html += `<button id="retry">${icon('refresh-cw', 16)}按原配置重试${thread.research_dry_run ? '（离线演练）' : ''}</button>`;
  } else if (!running && thread?.files.length && research) {
    html += `<button id="report">${icon('file-text')}查看${esc(thread.files[0].title)}${icon('chevron-right', 16)}</button>`;
  }
  area.innerHTML = html;
  if ($('#retry')) $('#retry').onclick = action(() => send(true));
  if ($('#report')) $('#report').onclick = action(() => preview(thread.files[0]));
}
$('#messages').onclick = action(async e => {
  const btn = e.target.closest('[data-copy]');
  if (btn) {
    await navigator.clipboard.writeText(thread.messages[btn.dataset.copy].content);
    btn.innerHTML = icon('check', 15);
    setTimeout(() => btn.innerHTML = icon('copy', 15), 1500);
  }
});
const nearBottom = () => transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 80;
function scrollBottom() {
  transcript.scrollTop = transcript.scrollHeight;
  $('#bottom').hidden = true;
}
transcript.onscroll = () => { $('#bottom').hidden = nearBottom(); };
$('#bottom').onclick = scrollBottom;

function render(jump = false, redraw = true) {
  const follow = jump || nearBottom();
  $('main').classList.toggle('empty', !thread);
  document.title = thread ? thread.title + ' · Robin Lite' : 'Robin Lite';
  $('#results').hidden = !thread?.files.length;
  historyList();
  if (redraw) $('#messages').innerHTML = thread ? thread.messages.map(message).join('') : '';
  drawActivity();
  updateInput();
  if (follow) scrollBottom();
}
function selectThread(next, saveDraft = true) {
  ++revision;
  if (saveDraft) {
    drafts.set(thread?.id, {text: box.value, mode, attachments, model, endpointId, settings: {...settings}});
  }
  thread = next;
  try {
    if (thread) sessionStorage.setItem('robin-thread', thread.id);
    else sessionStorage.removeItem('robin-thread');
  } catch { /* Browser storage can be disabled. */ }
  const draft = drafts.get(thread?.id);
  attachments = draft?.attachments || [];
  box.value = draft?.text || '';
  if (draft) {
    model = draft.model;
    endpointId = draft.endpointId;
    settings = draft.settings;
  } else {
    if (saveDraft || !thread) {
      settings = {...settings, disease_name: '', candidate_generation_goal: '', output_label: defaults.output_label};
    }
    if (thread) {
      model = thread.model;
      endpointId = thread.endpoint_id || null;
      settings.dry_run = thread.dry_run;
    }
  }
  dialog.close();
  if (mobile.matches) showSidebar(false);
  updateModel();
  drawAttachments();
  setMode(draft?.mode || 'chat');
  render(true);
}
async function visit(id) {
  const order = ++revision;
  const next = await api('threads/' + id);
  if (order === revision) selectThread(next);
}
$('#new').onclick = $('#mobile-new').onclick = () => {
  if (!thread) drafts.delete(undefined);
  selectThread(null, Boolean(thread));
  box.focus();
};

async function send(retry) {
  if (sending || state.busy || thread?.status === 'running') return;
  const text = box.value.trim();
  if (!retry && !text) return;
  const endpoint = retry ? thread.research_endpoint_id : endpointId;
  if (endpoint && endpoint !== personal.endpoint_id) {
    await access();
    return notify('请先接入此会话使用的原接口和模型。');
  }
  const {dry_run, ...options} = settings;
  const files = retry ? [] : attachments;
  const data = new FormData();
  data.set('payload', JSON.stringify({
    id: thread?.id || null, text: retry ? '' : text, mode: retry ? 'retry' : mode,
    model: retry ? thread.research_model : model,
    endpoint_id: endpoint,
    dry_run: retry ? thread.research_dry_run : dry_run, options,
    kinds: files.map(a => a.kind),
  }));
  for (const {file} of files) data.append('files', file);
  const order = ++revision;
  sending = true;
  $('#prompt').inert = true;
  updateInput();
  try {
    const result = await api('send', 'POST', data);
    const next = await api('threads/' + result.id);
    if (order === revision) {
      if (!retry) {
        drafts.delete(thread?.id);
        drafts.delete(next.id);
      }
      selectThread(next, retry);
    }
  } finally {
    sending = false;
    $('#prompt').inert = false;
    updateInput();
    schedule(0);
  }
}
$('#prompt').onsubmit = action(() => send(false));
$('#stop').onclick = action(async () => {
  const current = thread;
  $('#stop').disabled = true;
  try {
    await api('threads/' + current.id + '/stop', 'POST', {turn: current.messages.at(-1).created_at});
    if (current === thread) {
      thread.cancelling = true;
      drawActivity();
    }
  } finally {
    schedule(0);
  }
});

let timer, pollId = 0;
function schedule(ms) {
  clearTimeout(timer);
  timer = setTimeout(poll, ms);
}
async function refresh() {
  const ticket = ++pollId;
  const order = revision;
  const latest = await api('state');
  if (ticket !== pollId || order !== revision || sending) return;
  if (!revision && !thread) {
    let saved;
    try { saved = sessionStorage.getItem('robin-thread'); } catch { /* No session storage. */ }
    if (saved && latest.threads.some(t => t.id === saved)) {
      state = latest;
      await visit(saved);
      return;
    }
  }
  const historyChanged = JSON.stringify(state.threads) !== JSON.stringify(latest.threads);
  state = latest;
  const item = thread && state.threads.find(t => t.id === thread.id);
  if (thread && !item) {
    selectThread(null, false);
    return;
  }
  const changed = item && (item.updated_at !== thread.updated_at || item.status !== thread.status);
  if (changed || item?.status === 'running') {
    const next = await api('threads/' + item.id);
    if (ticket !== pollId || order !== revision || sending) return;
    if (!historyChanged && !changed && next.partial === thread.partial && next.cancelling === thread.cancelling &&
        JSON.stringify(next.progress) === JSON.stringify(thread.progress)) return;
    const redraw = next.messages.length !== thread.messages.length;
    thread = next;
    render(false, redraw);
  } else {
    if (historyChanged) historyList();
    updateInput();
  }
}
let disconnected = false;
async function poll() {
  try {
    await refresh();
    disconnected = false;
  } catch (err) {
    if (!disconnected) notify(err.message);
    disconnected = true;
  } finally {
    const chatting = thread?.status === 'running' && thread.mode === 'chat';
    schedule(chatting && !document.hidden ? 450 : state.busy || thread?.status === 'running' ? 1500 : 12000);
  }
}
function drawConnection() {
  const status = $('#connection');
  const ready = endpointId === personal.endpoint_id;
  status.classList.toggle('online', endpointId ? ready : Boolean(localHealth?.online));
  status.textContent = endpointId ? (ready ? sourceName(personal.kind) + ' 已配置' : '请重新接入')
    : localHealth === undefined ? '正在连接' : !localHealth ? '服务未连接'
      : localHealth.online ? 'Qoder 已连接' : 'Qoder 未连接';
}
async function health() {
  const [health, saved] = await Promise.all([api('health').catch(() => null), api('connection').catch(() => null)]);
  localHealth = health;
  if (saved && JSON.stringify(saved) !== JSON.stringify(personal)) {
    personal = saved;
    updateModel();
  } else drawConnection();
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) {
    health();
    schedule(0);
  }
});
updateModel();
render();
health();
setInterval(health, 30000);
poll();
