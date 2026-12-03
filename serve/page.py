"""单页问答界面（纯静态 HTML/CSS/JS，不需要构建步骤）。

页面只做三件事：发问题、渲染答案（把 `[n]` 变成可点的角标）、列出引用来源。
设计取向：深色 + 极光渐变，留白大、层级清楚；窄屏自动收成单列，手机上也能用。
"""

from __future__ import annotations

INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="dark" />
<title>MC_RAG · 我的世界知识问答</title>
<style>
  :root {
    --bg: #08090d;
    --bg-soft: #0d0f15;
    --panel: rgba(22, 26, 35, .72);
    --panel-solid: #161a23;
    --line: rgba(255, 255, 255, .08);
    --line-strong: rgba(255, 255, 255, .16);
    --text: #e8ecf3;
    --muted: #98a3b3;
    --faint: #6b7686;
    --green: #4ade80;
    --sky: #38bdf8;
    --amber: #fbbf24;
    --red: #f87171;
    --radius: 16px;
    --shadow: 0 12px 40px rgba(0, 0, 0, .45);
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0; color: var(--text); background: var(--bg);
    font: 15px/1.7 "Inter", -apple-system, "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
    display: flex; flex-direction: column; min-height: 100vh;
    -webkit-font-smoothing: antialiased;
  }
  /* 背景：两团极光，固定不随滚动 */
  body::before {
    content: ""; position: fixed; inset: 0; z-index: -1; pointer-events: none;
    background:
      radial-gradient(680px 420px at 12% -8%, rgba(74, 222, 128, .16), transparent 62%),
      radial-gradient(720px 460px at 92% 4%, rgba(56, 189, 248, .14), transparent 60%),
      radial-gradient(900px 600px at 50% 108%, rgba(129, 140, 248, .10), transparent 65%),
      var(--bg);
  }
  a { color: var(--sky); text-decoration: none; }
  a:hover { text-decoration: underline; }

  /* ---------- 顶栏 ---------- */
  header {
    position: sticky; top: 0; z-index: 20;
    padding: 14px 22px;
    display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
    background: linear-gradient(to bottom, rgba(8, 9, 13, .92), rgba(8, 9, 13, .55));
    backdrop-filter: blur(14px);
    border-bottom: 1px solid var(--line);
  }
  .brand { display: flex; align-items: center; gap: 11px; min-width: 0; }
  .logo {
    width: 34px; height: 34px; border-radius: 11px; flex: 0 0 34px;
    display: grid; place-items: center; font-size: 17px; font-weight: 700;
    color: #05210f;
    background: linear-gradient(145deg, #86efac, #22c55e 55%, #0ea5e9);
    box-shadow: 0 6px 18px rgba(34, 197, 94, .32);
  }
  .brand h1 { font-size: 15.5px; margin: 0; font-weight: 650; letter-spacing: .2px; }
  .brand h1 b { color: var(--green); font-weight: 700; }
  .brand p { margin: 1px 0 0; font-size: 11.5px; color: var(--faint); letter-spacing: .3px; }
  .pills { display: flex; gap: 7px; flex-wrap: wrap; margin-left: auto; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 11.5px; color: var(--muted); letter-spacing: .2px;
    padding: 4px 10px; border-radius: 999px;
    border: 1px solid var(--line); background: rgba(255, 255, 255, .03);
  }
  .dot {
    width: 6px; height: 6px; border-radius: 50%; background: var(--faint);
    box-shadow: 0 0 0 0 rgba(74, 222, 128, 0);
  }
  .dot.ok { background: var(--green); box-shadow: 0 0 8px rgba(74, 222, 128, .8); }
  .dot.bad { background: var(--red); box-shadow: 0 0 8px rgba(248, 113, 113, .7); }

  /* ---------- 主区 ---------- */
  main {
    flex: 1; width: 100%; max-width: 860px; margin: 0 auto;
    padding: 34px 20px 8px;
    display: flex; flex-direction: column;
  }

  /* 欢迎页 */
  .welcome { animation: rise .5s ease both; margin: auto 0; }
  .turn { flex: none; }
  .welcome .eyebrow {
    font-size: 12px; letter-spacing: 2.4px; text-transform: uppercase;
    color: var(--green); margin-bottom: 12px;
  }
  .welcome h2 {
    margin: 0 0 10px; font-size: 30px; line-height: 1.28; font-weight: 700; letter-spacing: -.4px;
    background: linear-gradient(100deg, #ffffff 12%, #a7f3d0 55%, #7dd3fc 92%);
    -webkit-background-clip: text; background-clip: text; color: transparent;
  }
  .welcome .lead { color: var(--muted); margin: 0 0 26px; max-width: 620px; font-size: 14.5px; }
  .cards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .card {
    text-align: left; cursor: pointer; font: inherit; color: var(--text);
    padding: 14px 16px; border-radius: 14px;
    background: var(--panel); border: 1px solid var(--line);
    transition: transform .16s ease, border-color .16s ease, background .16s ease;
    display: flex; gap: 12px; align-items: flex-start;
  }
  .card:hover {
    transform: translateY(-2px); border-color: rgba(74, 222, 128, .45);
    background: rgba(30, 36, 48, .82);
  }
  .card .ico { font-size: 17px; line-height: 1.3; }
  .card .txt { font-size: 14px; }
  .card .sub { display: block; color: var(--faint); font-size: 12px; margin-top: 3px; }

  /* 规模指标 */
  .stats {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px; margin-top: 22px; padding-top: 20px;
    border-top: 1px solid var(--line);
  }
  .stat b {
    display: block; font-size: 21px; font-weight: 680; letter-spacing: -.4px;
    background: linear-gradient(120deg, #e9fff2, #7dd3fc);
    -webkit-background-clip: text; background-clip: text; color: transparent;
  }
  .stat span { font-size: 11.5px; color: var(--faint); letter-spacing: .3px; }

  /* 对话 */
  .turn { margin-bottom: 26px; animation: rise .32s ease both; }
  .q { display: flex; justify-content: flex-end; margin-bottom: 12px; }
  .q .bubble {
    max-width: 80%; padding: 10px 15px; border-radius: 16px 16px 5px 16px;
    background: linear-gradient(135deg, rgba(34, 197, 94, .9), rgba(16, 185, 129, .82));
    color: #04180c; font-weight: 550; white-space: pre-wrap; word-break: break-word;
    box-shadow: 0 8px 22px rgba(16, 185, 129, .22);
  }
  .a { display: flex; gap: 12px; align-items: flex-start; }
  .avatar {
    flex: 0 0 30px; width: 30px; height: 30px; border-radius: 10px;
    display: grid; place-items: center; font-size: 14px; color: var(--green);
    background: linear-gradient(160deg, rgba(74, 222, 128, .18), rgba(56, 189, 248, .12));
    border: 1px solid rgba(74, 222, 128, .3);
  }
  .body {
    flex: 1; min-width: 0; padding: 16px 18px; border-radius: 5px 16px 16px 16px;
    background: var(--panel); border: 1px solid var(--line); box-shadow: var(--shadow);
    backdrop-filter: blur(10px);
  }
  .body p { margin: 0 0 10px; }
  .body p:last-child { margin-bottom: 0; }
  .body ul, .body ol { margin: 8px 0 10px; padding-left: 22px; }
  .body li { margin: 4px 0; }
  .body li::marker { color: var(--green); }
  .body h3, .body h4 { margin: 16px 0 7px; font-size: 15px; color: #d7f7e3; }
  .body strong { color: #f2fff7; font-weight: 620; }
  .body code {
    background: rgba(255, 255, 255, .07); border: 1px solid var(--line);
    border-radius: 6px; padding: 1px 6px; font-size: 13px;
    font-family: "JetBrains Mono", Consolas, "Courier New", monospace;
  }
  .body pre {
    background: #0b0e14; border: 1px solid var(--line); border-radius: 10px;
    padding: 12px 14px; overflow-x: auto; font-size: 13px; line-height: 1.6;
  }
  .body pre code { background: none; border: 0; padding: 0; }
  .cite {
    display: inline-block; min-width: 16px; text-align: center;
    color: #86efac; background: rgba(74, 222, 128, .14);
    border: 1px solid rgba(74, 222, 128, .32);
    border-radius: 6px; padding: 0 4px; margin: 0 1px;
    font-size: 11px; line-height: 17px; vertical-align: 2px;
    cursor: pointer; transition: background .15s ease, transform .15s ease;
  }
  .cite:hover { background: rgba(74, 222, 128, .3); transform: translateY(-1px); }
  .cite.active { background: var(--green); color: #04200f; border-color: var(--green); }

  .gate {
    display: inline-flex; align-items: center; gap: 7px;
    font-size: 12px; color: var(--amber); margin-bottom: 11px;
    background: rgba(251, 191, 36, .08); border: 1px dashed rgba(251, 191, 36, .35);
    border-radius: 9px; padding: 4px 9px;
  }
  .meta {
    display: flex; flex-wrap: wrap; gap: 7px; margin-top: 13px;
    padding-top: 12px; border-top: 1px solid var(--line);
  }
  .meta span {
    font-size: 11.5px; color: var(--faint);
    border: 1px solid var(--line); border-radius: 999px; padding: 2px 8px;
  }
  .meta button {
    margin-left: auto; font: inherit; font-size: 11.5px; cursor: pointer;
    color: var(--muted); background: transparent;
    border: 1px solid var(--line); border-radius: 999px; padding: 2px 9px;
  }
  .meta button:hover { color: var(--text); border-color: var(--line-strong); }

  /* 来源 */
  details { margin-top: 12px; }
  summary {
    cursor: pointer; color: var(--muted); font-size: 13px; list-style: none;
    display: inline-flex; align-items: center; gap: 7px;
    padding: 5px 10px; border-radius: 9px; border: 1px solid var(--line);
    background: rgba(255, 255, 255, .02);
  }
  summary::-webkit-details-marker { display: none; }
  summary:hover { color: var(--text); border-color: var(--line-strong); }
  summary::before { content: "▸"; font-size: 10px; transition: transform .15s ease; }
  details[open] summary::before { transform: rotate(90deg); }
  .src {
    display: flex; align-items: baseline; gap: 9px; flex-wrap: wrap;
    padding: 9px 11px; margin-top: 7px; border-radius: 10px;
    background: rgba(255, 255, 255, .025); border: 1px solid transparent;
    font-size: 13px; transition: background .15s ease, border-color .15s ease;
  }
  .src:hover { background: rgba(255, 255, 255, .05); }
  .src.hl { background: rgba(74, 222, 128, .1); border-color: rgba(74, 222, 128, .38); }
  .src .idx {
    display: inline-grid; place-items: center; width: 20px; height: 20px;
    border-radius: 6px; font-size: 11px; color: #86efac;
    background: rgba(74, 222, 128, .14); border: 1px solid rgba(74, 222, 128, .28);
  }
  .src .t { color: var(--text); }
  .src .h { color: var(--faint); }
  .src .tag {
    font-size: 10.5px; color: var(--faint); letter-spacing: .4px;
    border: 1px solid var(--line); border-radius: 999px; padding: 0 7px;
  }

  /* 打字动画 */
  .typing { display: inline-flex; gap: 5px; align-items: center; padding: 3px 0; }
  .typing i {
    width: 6px; height: 6px; border-radius: 50%; background: var(--green);
    opacity: .3; animation: pulse 1.3s infinite;
  }
  .typing i:nth-child(2) { animation-delay: .16s; }
  .typing i:nth-child(3) { animation-delay: .32s; }
  @keyframes pulse { 0%, 70%, 100% { opacity: .25; transform: translateY(0); } 35% { opacity: 1; transform: translateY(-3px); } }

  /* ---------- 输入区 ---------- */
  footer {
    position: sticky; bottom: 0; z-index: 15;
    padding: 14px 20px 16px;
    background: linear-gradient(to top, rgba(8, 9, 13, .98) 30%, rgba(8, 9, 13, .6));
    backdrop-filter: blur(12px);
  }
  .composer {
    max-width: 860px; margin: 0 auto; display: flex; gap: 10px; align-items: flex-end;
    padding: 8px 8px 8px 14px; border-radius: 18px;
    background: rgba(22, 26, 35, .92); border: 1px solid var(--line-strong);
    box-shadow: 0 14px 40px rgba(0, 0, 0, .5);
    transition: border-color .18s ease, box-shadow .18s ease;
  }
  .composer:focus-within {
    border-color: rgba(74, 222, 128, .55);
    box-shadow: 0 14px 44px rgba(0, 0, 0, .55), 0 0 0 3px rgba(74, 222, 128, .1);
  }
  textarea {
    flex: 1; resize: none; border: 0; outline: none; background: transparent;
    color: var(--text); font: inherit; line-height: 1.6;
    min-height: 26px; max-height: 168px; padding: 7px 0;
  }
  textarea::placeholder { color: var(--faint); }
  #send {
    flex: 0 0 auto; width: 40px; height: 40px; border: 0; border-radius: 13px; cursor: pointer;
    display: grid; place-items: center; color: #04200f;
    background: linear-gradient(145deg, #86efac, #22c55e);
    box-shadow: 0 6px 18px rgba(34, 197, 94, .3);
    transition: transform .15s ease, opacity .15s ease;
  }
  #send:hover:not(:disabled) { transform: translateY(-1px) scale(1.03); }
  #send:disabled { opacity: .45; cursor: default; box-shadow: none; }
  #send svg { width: 18px; height: 18px; }
  .hint {
    max-width: 860px; margin: 9px auto 0; color: var(--faint);
    font-size: 11.5px; display: flex; gap: 14px; flex-wrap: wrap;
  }
  .hint kbd {
    font: inherit; font-size: 10.5px; color: var(--muted);
    border: 1px solid var(--line); border-bottom-width: 2px;
    border-radius: 5px; padding: 0 5px; margin: 0 1px;
  }
  .err { color: var(--red); }

  @keyframes rise { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: none; } }

  @media (max-width: 680px) {
    header { padding: 11px 14px; }
    .brand p { display: none; }
    main { padding: 22px 13px 6px; }
    .welcome h2 { font-size: 23px; }
    .cards { grid-template-columns: 1fr; }
    .q .bubble { max-width: 92%; }
    .body { padding: 13px 14px; }
    footer { padding: 10px 12px 12px; }
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="logo">⛏</div>
    <div>
      <h1>MC_<b>RAG</b></h1>
      <p>Minecraft 知识问答 · 检索增强</p>
    </div>
  </div>
  <div class="pills" id="pills"></div>
</header>

<main id="main">
  <section class="welcome" id="welcome">
    <div class="eyebrow">Retrieval-Augmented · 20303 篇语料</div>
    <h2>问点 Minecraft 的事，<br />答案都有出处。</h2>
    <p class="lead">
      知识来自 Minecraft 中文 Wiki、MC百科的模组与教程、Modrinth 的光影与资源包。
      每条结论后面都带 <span class="cite" style="cursor:default">n</span> 角标，点开就能看到原文片段。
    </p>
    <div class="cards" id="cards"></div>
    <div class="stats">
      <div class="stat"><b>20303</b><span>语料文档</span></div>
      <div class="stat"><b>75935</b><span>检索切片</span></div>
      <div class="stat"><b>93.8%</b><span>Recall@10</span></div>
      <div class="stat"><b>0.73</b><span>MRR</span></div>
    </div>
  </section>
</main>

<footer>
  <div class="composer">
    <textarea id="q" rows="1" placeholder="问点什么，比如：红石中继器怎么调延迟？"></textarea>
    <button id="send" title="发送（Enter）" aria-label="发送">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"
           stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5" /><path d="m5 12 7-7 7 7" /></svg>
    </button>
  </div>
  <div class="hint" id="hint">
    <span><kbd>Enter</kbd> 发送 · <kbd>Shift</kbd>+<kbd>Enter</kbd> 换行</span>
    <span id="stat"></span>
  </div>
</footer>

<script>
const EXAMPLES = [
  ["🧪", "红石中继器怎么调延迟？", "原版机制"],
  ["⚡", "工业时代2 的电力怎么存？", "模组 · IC2"],
  ["🌱", "刷怪笼怎么让怪物持续刷新？", "刷怪机制"],
  ["🌈", "Iris 和 OptiFine 有什么区别？", "光影"],
  ["⛏", "下界合金装备怎么升级？", "装备"],
  ["🏘", "村庄怎么刷出铁傀儡？", "生物"]
];

const main = document.getElementById('main');
const welcome = document.getElementById('welcome');
const cards = document.getElementById('cards');
const box = document.getElementById('q');
const sendBtn = document.getElementById('send');
const hint = document.getElementById('stat');

EXAMPLES.forEach(([ico, text, sub]) => {
  const b = document.createElement('button');
  b.className = 'card';
  b.innerHTML = `<span class="ico">${ico}</span>
    <span class="txt">${text}<span class="sub">${sub}</span></span>`;
  b.onclick = () => { box.value = text; ask(); };
  cards.appendChild(b);
});

function esc(s) {
  return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// 轻量渲染：标题/列表/代码/粗体 + [n] 角标。够用即可，不引第三方库。
function render(text) {
  const lines = esc(text).split('\n');
  let html = '', inList = false, inCode = false;
  for (const raw of lines) {
    const line = raw
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\[(\d{1,2})\]/g, (m, n) => `<span class="cite" data-n="${n}">${n}</span>`);
    if (/^\s*```/.test(raw)) { inCode = !inCode; html += inCode ? '<pre><code>' : '</code></pre>'; continue; }
    if (inCode) { html += line + '\n'; continue; }
    if (/^\s*[-*]\s+/.test(raw)) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += '<li>' + line.replace(/^\s*[-*]\s+/, '') + '</li>';
      continue;
    }
    if (inList) { html += '</ul>'; inList = false; }
    if (/^\s*#{2,4}\s+/.test(raw)) {
      html += '<h4>' + line.replace(/^\s*#{2,4}\s+/, '') + '</h4>';
      continue;
    }
    if (raw.trim() === '') { continue; }
    html += '<p>' + line + '</p>';
  }
  if (inList) html += '</ul>';
  if (inCode) html += '</code></pre>';
  return html;
}

function addTurn(question) {
  const turn = document.createElement('div');
  turn.className = 'turn';
  turn.innerHTML = `<div class="q"><div class="bubble">${esc(question)}</div></div>
    <div class="a"><div class="avatar">⛏</div><div class="body">
      <div class="typing"><i></i><i></i><i></i></div>
    </div></div>`;
  main.appendChild(turn);
  turn.scrollIntoView({ behavior: 'smooth', block: 'end' });
  return turn.querySelector('.body');
}

const TYPE_LABEL = {
  wiki: 'Wiki', mod: '模组', tutorial: '教程', modpack: '整合包',
  item: '物品', shader: '光影', resourcepack: '资源包'
};

function renderSources(body, data) {
  if (!data.sources || !data.sources.length) return;
  const details = document.createElement('details');
  const rows = data.sources.map(s => {
    const tag = s.doc_type
      ? `<span class="tag">${esc(TYPE_LABEL[s.doc_type] || s.doc_type)}</span>` : '';
    const link = s.url
      ? `<a href="${esc(s.url)}" target="_blank" rel="noreferrer">原文 ↗</a>` : '';
    const heading = s.heading ? `<span class="h">› ${esc(s.heading)}</span>` : '';
    return `<div class="src" data-n="${s.index}">
      <span class="idx">${s.index}</span>
      <span class="t">${esc(s.title)}</span>${heading}${tag}${link}
    </div>`;
  }).join('');
  details.innerHTML = `<summary>引用与检索到的片段 · ${data.sources.length}</summary>${rows}`;
  body.appendChild(details);

  body.querySelectorAll('.cite').forEach(el => {
    el.onclick = () => {
      const n = el.dataset.n;
      details.open = true;
      const target = body.querySelector(`.src[data-n="${n}"]`);
      body.querySelectorAll('.src').forEach(s => s.classList.toggle('hl', s === target));
      body.querySelectorAll('.cite').forEach(c => c.classList.toggle('active', c === el));
      if (target) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    };
  });
}

function renderAnswer(body, data) {
  body.innerHTML = '';
  if (data.gate === 'chitchat') {
    const tip = document.createElement('div');
    tip.className = 'gate';
    tip.textContent = '闲聊通道 · 未检索知识库';
    body.appendChild(tip);
  } else if (data.gate === 'fqa' && data.fqa) {
    const tip = document.createElement('div');
    tip.className = 'gate';
    const score = (data.fqa.score || 0).toFixed(3);
    tip.textContent = `问答库直答 · 命中「${data.fqa.matched_question}」（相似度 ${score}）`;
    body.appendChild(tip);
  }
  const content = document.createElement('div');
  content.innerHTML = render(data.answer || '（没有返回内容）');
  body.appendChild(content);

  const meta = document.createElement('div');
  meta.className = 'meta';
  const parts = [`${(data.elapsed_ms / 1000).toFixed(2)}s`];
  const tokens = (data.usage || {}).total_tokens;
  if (tokens) parts.push(`${tokens} tokens`);
  if (data.model) parts.push(data.model);
  if (data.sources && data.sources.length) parts.push(`${data.sources.length} 条来源`);
  meta.innerHTML = parts.map(p => `<span>${esc(p)}</span>`).join('');

  const copy = document.createElement('button');
  copy.textContent = '复制';
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(data.answer || '');
      copy.textContent = '已复制';
      setTimeout(() => { copy.textContent = '复制'; }, 1400);
    } catch (e) { copy.textContent = '复制失败'; }
  };
  meta.appendChild(copy);
  body.appendChild(meta);
  renderSources(body, data);
}

async function ask() {
  const question = box.value.trim();
  if (!question) return;
  box.value = '';
  box.style.height = 'auto';
  sendBtn.disabled = true;
  if (welcome && welcome.parentNode) welcome.remove();
  const body = addTurn(question);
  const started = performance.now();
  try {
    const resp = await fetch('/api/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question })
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
    renderAnswer(body, data);
  } catch (err) {
    body.innerHTML = `<p class="err">出错了：${esc(err.message || String(err))}</p>`;
  } finally {
    sendBtn.disabled = false;
    box.focus();
    hint.textContent = `上一问 ${((performance.now() - started) / 1000).toFixed(2)}s`;
    body.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }
}

sendBtn.onclick = ask;
box.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask(); }
});
box.addEventListener('input', () => {
  box.style.height = 'auto';
  box.style.height = Math.min(box.scrollHeight, 168) + 'px';
});

async function health() {
  try {
    const resp = await fetch('/api/health');
    const data = await resp.json();
    const names = { embed: '向量', rerank: '重排', intent: '意图', milvus: 'Milvus', fts: '检索' };
    document.getElementById('pills').innerHTML = Object.entries(names).map(([key, label]) => {
      const ok = data.services && data.services[key] && data.services[key].ok;
      return `<span class="pill" title="${key}"><i class="dot ${ok ? 'ok' : 'bad'}"></i>${label}</span>`;
    }).join('');
  } catch (err) { /* 健康检查失败不打扰用户 */ }
}
health();
setInterval(health, 30000);
box.focus();
</script>
</body>
</html>
"""

__all__ = ["INDEX_HTML"]
