"""Agent 的单页前端（P4：多 Agent 工作台）。

导航顺序即"使用成本"：便宜、明确的支线放前面，能力最全的"智能助手"放最后。

- **问答**：`/api/stream`，SSE 流式，最快的那条路（问答库直答 → 检索 → 生成）。
- **排障**：`/api/diagnose`，上传或粘贴崩溃日志（先过"是不是 MC 日志"闸门）。
- **创作**：`/api/create`，一句话生成数据包并下载。
- **论坛**：帖子 / 审核 / 互动。
- **智能助手**（原"自动路由"）：`/api/orchestrate`，说一句话由编排器决定查库 / 排障 / 做数据包。
  `#tools` 旧链接也落到这里；`/api/loop` 保留为内部能力（命令行 `agent.cli loop` 可用），
  页面上不再单列入口——它就是"模型自选工具"，业务价值和智能助手重叠。

设计上只做三件事：模式切换、结果渲染、健康状态；不引任何前端框架（这个仓库没有 npm 依赖）。
"""

from __future__ import annotations

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MC_RAG Agent · Minecraft 知识工作台</title>
<style>
:root{
  --bg:#f6f7f9; --card:#fff; --card2:#f3f6f9; --line:#e2e8ef; --text:#16202b;
  --muted:#5f7080; --mint:#0f9d76; --sky:#1e88c7; --grad-a:#0f9d76; --grad-b:#2b7fd4;
  --warn:#b4690e; --err:#c0392b;
}
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0; color:var(--text); font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",
  "PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  background:
    radial-gradient(1100px 520px at 12% -10%, rgba(15,157,118,.10), transparent 60%),
    radial-gradient(900px 480px at 88% 0%, rgba(43,127,212,.10), transparent 55%),
    var(--bg);
  display:flex; flex-direction:column; min-height:100%;
}
header{
  position:sticky; top:0; z-index:20; display:flex; align-items:center; gap:14px;
  padding:10px 18px; background:rgba(255,255,255,.82); backdrop-filter:blur(10px);
  border-bottom:1px solid var(--line); flex-wrap:nowrap;
}
.brand{display:flex; align-items:center; gap:10px; flex:0 0 auto}
.brand b{display:block; font-size:15px; letter-spacing:.2px; white-space:nowrap}
.brand span{display:block; font-size:12px; color:var(--muted); white-space:nowrap}
nav{display:flex; gap:4px; flex:1 1 auto; flex-wrap:nowrap; overflow-x:auto; scrollbar-width:none}
nav::-webkit-scrollbar{display:none}
nav button{
  border:1px solid transparent; background:transparent; color:var(--muted); font-size:14px;
  padding:7px 11px; border-radius:999px; cursor:pointer; transition:.16s; white-space:nowrap;
}
nav button:hover{background:var(--card2); color:var(--text)}
nav button[aria-selected="true"]{
  background:#fff; color:var(--text); border-color:var(--line);
  box-shadow:0 2px 8px rgba(22,32,43,.06); font-weight:600;
}
/* 主入口：对话办业务，放在最后，视觉上稍强一点但不喧宾夺主 */
nav button.primary{
  border-color:rgba(15,157,118,.35); color:#0b7a5b; font-weight:600;
  background:linear-gradient(180deg, rgba(15,157,118,.10), rgba(43,127,212,.06));
}
nav button.primary[aria-selected="true"]{
  border-color:rgba(15,157,118,.55); box-shadow:0 3px 12px rgba(15,157,118,.16);
}
nav button .bdot{
  margin-left:6px; font-size:10.5px; font-weight:600; letter-spacing:.02em;
  padding:2px 6px; border-radius:999px; background:rgba(15,157,118,.14); color:#0b7a5b;
}
.dots{display:flex; gap:6px; flex:0 0 auto}
.dot{display:flex; align-items:center; gap:5px; font-size:12px; color:var(--muted);
  background:#fff; border:1px solid var(--line); border-radius:999px; padding:4px 9px; white-space:nowrap}
.dot i{width:7px; height:7px; border-radius:50%; background:var(--mint); box-shadow:0 0 0 3px rgba(15,157,118,.14)}
.dot.off i{background:#b9c3ce; box-shadow:0 0 0 3px rgba(185,195,206,.18)}

/* ---- 账号 ---- */
.userarea{display:flex; align-items:center; gap:6px; flex:0 0 auto; white-space:nowrap}
#userInfo{display:flex; align-items:center; gap:6px}
.userchip{display:flex; align-items:center; gap:7px; background:#fff; border:1px solid var(--line);
  border-radius:999px; padding:4px 10px 4px 5px; font-size:13px; color:var(--text); white-space:nowrap;
  cursor:pointer; font-family:inherit}
.userchip:hover{border-color:var(--mint)}
.userchip .av{width:22px; height:22px; border-radius:50%; display:grid; place-items:center; color:#fff;
  font-size:12px; font-weight:700; background:linear-gradient(135deg,var(--grad-a),var(--grad-b))}
.role{font-size:11px; border-radius:999px; padding:1px 7px; border:1px solid rgba(43,127,212,.25);
  color:#14538c; background:rgba(43,127,212,.08)}
.role.moderator{color:#8a4a12; background:rgba(216,124,48,.12); border-color:rgba(216,124,48,.28)}
.modal{position:fixed; inset:0; z-index:60; display:none; align-items:center; justify-content:center;
  background:rgba(16,24,33,.42); backdrop-filter:blur(3px); padding:18px}
.modal[data-open="1"]{display:flex}
/* 登录闸门：对外模式下先把人挡在这里，登录后才渲染工作台 */
#gate{position:fixed; inset:0; z-index:200; display:none; align-items:center; justify-content:center;
  padding:22px; background:
    radial-gradient(1200px 600px at 12% -10%, #e8f6f0 0%, transparent 60%),
    radial-gradient(900px 500px at 96% 0%, #e9f1fb 0%, transparent 55%), #f4f7f9}
#gate[data-on="1"]{display:flex}
.gatecard{width:min(420px,100%); background:#fff; border:1px solid var(--line); border-radius:18px;
  padding:26px 24px 20px; box-shadow:0 26px 70px rgba(16,24,33,.16)}
.gatecard .glogo{display:flex; align-items:center; gap:10px; margin-bottom:16px}
.gatecard .glogo .mark{width:34px; height:34px; border-radius:10px; display:grid; place-items:center;
  color:#fff; font-weight:800; background:linear-gradient(135deg,var(--grad-a),var(--grad-b))}
.gatecard h2{margin:0 0 6px; font-size:20px; letter-spacing:-.01em}
.gatecard p.sub{margin:0 0 16px; font-size:13px; color:var(--muted); line-height:1.6}
.gatecard .gmsg{font-size:13px; color:var(--err); min-height:18px; margin-top:8px}
.gatecard .gactions{display:flex; gap:8px; margin-top:12px}
.gatecard .gactions button{flex:1}
.gatefoot{margin-top:14px; font-size:12px; color:var(--muted); text-align:center}
.sheet{width:min(400px,100%); background:#fff; border-radius:16px; padding:20px 20px 16px;
  box-shadow:0 24px 60px rgba(16,24,33,.28)}
.sheet h2{margin:0 0 4px; font-size:19px}
.sheet p.sub{margin:0 0 14px; font-size:13px; color:var(--muted)}
.seg{display:flex; gap:6px; background:var(--card2); border-radius:10px; padding:4px; margin-bottom:14px}
.seg button{flex:1; border:0; background:transparent; padding:7px; border-radius:8px; cursor:pointer;
  font-size:13px; color:var(--muted)}
.seg button[aria-selected="true"]{background:#fff; color:var(--text); font-weight:600;
  box-shadow:0 1px 4px rgba(22,32,43,.08)}
.field{display:block; margin-bottom:10px}
.field span{display:block; font-size:12px; color:var(--muted); margin-bottom:4px}
.field input{width:100%; padding:9px 11px; border:1px solid var(--line); border-radius:10px;
  font-size:14px; outline:none; background:#fbfcfd; color:var(--text)}
.field input:focus{border-color:#9fd8c4; box-shadow:0 0 0 3px rgba(15,157,118,.10)}
.sheet .actions{display:flex; justify-content:space-between; align-items:center; margin-top:14px}
.sheet .msg{font-size:13px; color:var(--err); min-height:18px}
.admin-list{margin-top:8px; border:1px solid var(--line); border-radius:12px; overflow:hidden}
.admin-row{display:flex; align-items:center; gap:10px; padding:9px 12px; font-size:13px;
  border-bottom:1px solid var(--line); background:#fff}
.admin-row:last-child{border-bottom:0}
.admin-row .name{flex:1; font-weight:600}
.admin-row select{padding:4px 8px; border-radius:8px; border:1px solid var(--line); background:#fbfcfd;
  font-size:12px; color:var(--text)}
.admin-row .st{font-size:12px; color:var(--muted); min-width:34px}
.panel h3{margin:6px 0 4px; font-size:15px}
.panel .tip{font-size:12px; color:var(--muted); margin-bottom:8px}

main{flex:1; width:min(940px,100%); margin:0 auto; padding:26px 22px 10px;
  display:flex; flex-direction:column; gap:16px}
.hero{margin:auto 0; text-align:left}.eyebrow{font-size:12px; letter-spacing:.16em; text-transform:uppercase; color:var(--mint); font-weight:700}
h1{font-size:40px; line-height:1.22; margin:12px 0 10px; letter-spacing:-.5px}
h1 .grad{background:linear-gradient(135deg,var(--grad-a),var(--grad-b)); -webkit-background-clip:text; background-clip:text; color:transparent}
.lede{color:var(--muted); max-width:640px; margin:0 0 18px}
.cards{display:grid; grid-template-columns:1fr 1fr; gap:12px}
.card{
  text-align:left; background:var(--card); border:1px solid var(--line); border-radius:14px;
  padding:13px 15px; cursor:pointer; transition:.16s; box-shadow:0 1px 2px rgba(22,32,43,.03);
}
.card:hover{transform:translateY(-1px); box-shadow:0 8px 20px rgba(22,32,43,.07); border-color:#d6e2ec}
.card b{display:block; font-size:15px}
.card span{display:block; font-size:12px; color:var(--muted); margin-top:3px}
.stats{display:flex; gap:30px; margin:22px 0 6px; padding-top:16px; border-top:1px solid var(--line)}
.stats div b{display:block; font-size:22px; background:linear-gradient(135deg,var(--grad-a),var(--grad-b));
  -webkit-background-clip:text; background-clip:text; color:transparent}
.stats div span{font-size:12px; color:var(--muted)}

.turn{background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px 18px;
  box-shadow:0 1px 2px rgba(22,32,43,.03)}
.turn .q{display:flex; gap:10px; align-items:baseline; margin-bottom:8px}
.turn .who{font-size:12px; color:var(--mint); background:rgba(15,157,118,.08);
  border-radius:6px; padding:2px 7px; white-space:nowrap}
.turn .q b{font-size:15px; word-break:break-word}
.meta{display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin:6px 0 10px}
.tag{font-size:12px; border-radius:999px; padding:3px 9px; background:var(--card2); color:var(--muted); border:1px solid var(--line)}
.tag.rag{color:#146b4f; background:rgba(15,157,118,.10); border-color:rgba(15,157,118,.22)}
.tag.fqa{color:#14538c; background:rgba(43,127,212,.10); border-color:rgba(43,127,212,.22)}
.tag.low{color:var(--warn); background:rgba(180,105,14,.10); border-color:rgba(180,105,14,.22)}
.tag.chitchat{color:#6b5f8c; background:rgba(122,99,174,.10); border-color:rgba(122,99,174,.2)}
.tag.setup,.tag.tools,.tag.create{color:#8a4a12; background:rgba(216,124,48,.10); border-color:rgba(216,124,48,.24)}
.answer{font-size:15px}
.answer p{margin:8px 0}
.answer h3{font-size:16px; margin:14px 0 6px}
.answer ul{margin:8px 0; padding-left:22px}
.answer li{margin:4px 0}
.answer code{background:var(--card2); padding:1px 5px; border-radius:5px; font-size:13px}
.answer pre{background:#0f1720; color:#dfe9f3; padding:12px 14px; border-radius:10px; overflow:auto; font-size:13px}
.answer table{border-collapse:collapse; margin:10px 0; font-size:14px; width:auto}
.answer th,.answer td{border:1px solid var(--line); padding:6px 10px; text-align:left}
.answer th{background:var(--card2)}
cite{font-style:normal; font-size:11px; color:var(--sky); background:rgba(30,136,199,.10);
  border-radius:5px; padding:1px 5px; cursor:pointer; margin-left:2px}
cite:hover{background:rgba(30,136,199,.2)}
cite.hl{background:rgba(15,157,118,.22); color:#0b6b52}
.src{display:none; margin-top:12px; border-top:1px dashed var(--line); padding-top:10px}
.src.show{display:block}
.src .item{display:flex; gap:9px; font-size:13px; color:var(--muted); padding:5px 0}
.src .item.hl{background:rgba(15,157,118,.07); border-radius:8px}
.src .n{color:var(--sky); font-weight:700; min-width:18px}
.cite{color:var(--sky); text-decoration:none}
.steps{display:flex; flex-direction:column; gap:6px; margin:10px 0; padding:10px 12px;
  background:var(--card2); border-radius:10px; font-size:13px}
.steps .row{display:flex; gap:8px; align-items:baseline}
.steps .num{color:var(--muted); min-width:52px}
.steps .tool{font-weight:600; color:#8a4a12}
.steps .args{color:var(--muted); font-family:ui-monospace,Consolas,monospace; font-size:12px;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:380px}
.steps .ok{color:var(--mint)}
.steps .bad{color:var(--err)}
.hintfoot{display:flex; justify-content:space-between; align-items:center; margin-top:12px;
  font-size:12px; color:var(--muted)}
.err{color:var(--err)}

footer{position:sticky; bottom:0; z-index:15; padding:10px 22px 16px;
  background:linear-gradient(to top, var(--bg) 62%, rgba(246,247,249,0))}
.composer{width:min(940px,100%); margin:0 auto; background:var(--card); border:1px solid var(--line);
  border-radius:16px; padding:10px 12px; display:flex; gap:10px; align-items:flex-end;
  box-shadow:0 10px 30px rgba(22,32,43,.07)}
.composer textarea{flex:1; border:0; outline:0; resize:none; background:transparent; color:var(--text);
  font-size:15px; line-height:1.55; max-height:160px; min-height:28px; padding:4px 2px}
.composer .send{width:40px; height:40px; border-radius:12px; border:0; cursor:pointer; color:#fff;
  font-size:18px; background:linear-gradient(135deg,var(--grad-a),var(--grad-b));
  box-shadow:0 6px 16px rgba(15,157,118,.28)}
.composer .send:disabled{opacity:.5; cursor:default}
.hintbar{width:min(940px,100%); margin:6px auto 0; display:flex; justify-content:space-between;
  font-size:12px; color:var(--muted)}
.panel{width:min(940px,100%); margin:8px auto 0; display:none; background:var(--card);
  border:1px solid var(--line); border-radius:14px; padding:12px}
.panel[data-open="1"]{display:block}
.panel textarea{width:100%; min-height:150px; max-height:340px; background:#fbfcfd; color:var(--text);
  border:1px solid var(--line); border-radius:10px; padding:10px 12px; font:13px/1.6 ui-monospace,Consolas,monospace;
  resize:vertical; outline:none}
.panel .row{display:flex; gap:10px; align-items:center; margin-top:10px; justify-content:flex-end}
.ghost{background:#fff; color:var(--muted); border:1px solid var(--line); border-radius:10px;
  padding:7px 13px; font-size:13px; cursor:pointer}
.ghost:hover{color:var(--text); border-color:#cfdae5}
.go{background:linear-gradient(135deg,var(--grad-a),#7dd3fc); color:#062018; border:0; border-radius:10px;
  padding:8px 16px; font-size:14px; font-weight:600; cursor:pointer}
.go:disabled{opacity:.55; cursor:default}
@media (max-width:1240px){
  .dot .lbl{display:none}
  .dot{padding:5px 7px}
}
@media (max-width:1040px){
  .dots{display:none}
}
@media (max-width:820px){
  .cards{grid-template-columns:1fr}
  h1{font-size:30px}
  header{gap:8px; padding:9px 12px}
}

/* ---- 论坛 ---- */
.forum-head{display:flex; align-items:flex-end; justify-content:space-between; gap:14px; margin:6px 0 14px; flex-wrap:wrap}
.seg button{white-space:nowrap}
nav button{white-space:nowrap}
.forum-title{font-size:28px; margin:6px 0 0; letter-spacing:-.3px}
.compose{background:var(--card); border:1px solid var(--line); border-radius:16px; padding:14px 16px 12px;
  box-shadow:0 10px 26px -22px rgba(15,23,32,.5); margin-bottom:16px}
.compose-head{display:flex; align-items:baseline; gap:10px; margin-bottom:10px; flex-wrap:wrap}
.compose input[type=text], .compose input:not([type]), .compose textarea, .compose select{
  width:100%; font:inherit; color:var(--text); background:#fbfcfd; border:1px solid var(--line);
  border-radius:10px; padding:10px 12px}
.compose input:focus, .compose textarea:focus, .compose select:focus{outline:none; border-color:var(--mint); box-shadow:0 0 0 3px rgba(15,157,118,.12)}
.compose textarea{min-height:130px; margin-top:8px; resize:vertical; line-height:1.6}
.compose-row{display:flex; align-items:center; gap:10px; margin-top:8px; flex-wrap:wrap}
.compose-row select{width:auto; min-width:130px}
.filebtn{display:inline-flex; align-items:center; gap:6px; padding:8px 12px; border:1px dashed var(--line);
  border-radius:10px; font-size:13px; color:var(--muted); cursor:pointer; background:var(--card2)}
.filebtn:hover{border-color:var(--mint); color:var(--mint)}
.filebtn input{display:none}
.filelist{display:flex; gap:8px; flex-wrap:wrap; margin-top:10px}
.filechip{display:flex; align-items:center; gap:8px; padding:6px 8px; border:1px solid var(--line);
  border-radius:10px; background:#fff; font-size:12px; color:var(--muted)}
.filechip img{width:42px; height:42px; object-fit:cover; border-radius:7px; display:block}
.filechip b{color:var(--text); font-weight:600}
.filechip .del{border:none; background:transparent; color:#c0392b; cursor:pointer; font-size:14px; line-height:1}
.compose-actions{display:flex; align-items:center; justify-content:space-between; gap:12px; margin-top:12px; flex-wrap:wrap}
.reviewbox{margin-top:12px; border-radius:12px; padding:12px 14px; font-size:14px; line-height:1.6;
  border:1px solid var(--line); background:var(--card2)}
.reviewbox.ok{border-color:#b7e4cf; background:#f1fbf5}
.reviewbox.bad{border-color:#f0c3c3; background:#fdf3f3}
.reviewbox .kv{display:flex; gap:14px; flex-wrap:wrap; font-size:13px; color:var(--muted); margin-top:6px}
.postlist{display:flex; flex-direction:column; gap:14px}
.postcard{background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px 18px;
  box-shadow:0 10px 26px -24px rgba(15,23,32,.45)}
.postcard h3{margin:0 0 6px; font-size:19px; letter-spacing:-.2px}
.postmeta{display:flex; gap:10px; align-items:center; flex-wrap:wrap; font-size:12.5px; color:var(--muted); margin-bottom:10px}
.badge{padding:2px 8px; border-radius:999px; font-size:11.5px; border:1px solid var(--line); background:var(--card2)}
.badge.published{color:#0f7a5c; border-color:#b7e4cf; background:#f1fbf5}
.badge.pending_admin{color:#95660f; border-color:#f3e0b5; background:#fdf8ec}
.badge.rejected{color:#a3352f; border-color:#f0c3c3; background:#fdf3f3}
.badge.watch{color:#8a4b12; border-color:#f0d0a8; background:#fff7ec}
.avatar{display:inline-flex; align-items:center; justify-content:center; border-radius:50%;
  background:var(--av); color:var(--avfg); font-weight:700; line-height:1; flex:none;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.25)}
.authorline{display:flex; align-items:center; gap:8px}
.actions{display:flex; align-items:center; gap:6px; margin-top:12px; padding-top:10px; border-top:1px dashed var(--line); flex-wrap:wrap}
.react{display:inline-flex; align-items:center; gap:6px; padding:6px 11px; border-radius:999px;
  border:1px solid var(--line); background:#fff; color:var(--muted); font-size:13px; cursor:pointer}
.react:hover{border-color:var(--mint); color:var(--mint)}
.react[aria-pressed="true"]{background:#eefaf4; border-color:#b7e4cf; color:#0f7a5c}
.react svg{width:15px; height:15px}
.commentbox{margin-top:12px; display:none}
.commentbox[data-open="1"]{display:block}
.comment{margin-top:8px; padding:8px 0; border-top:1px dashed var(--line); font-size:13.5px}
.comment .meta{display:flex; align-items:center; gap:7px; color:var(--muted); font-size:12px; margin-bottom:4px}
.comment-form{display:flex; gap:8px; margin-top:10px}
.comment-form textarea{flex:1; min-height:44px; max-height:120px; padding:9px 11px; border-radius:10px;
  border:1px solid var(--line); background:#fbfcfd; font:inherit; font-size:13.5px; color:var(--text); resize:vertical}
.comment-form textarea:focus{outline:none; border-color:var(--mint); box-shadow:0 0 0 3px rgba(15,157,118,.12)}
.avatarpick{display:grid; grid-template-columns:repeat(8,1fr); gap:10px; margin:12px 0}
.avatarpick button{border:2px solid transparent; background:transparent; padding:3px; border-radius:50%; cursor:pointer}
.avatarpick button[aria-selected="true"]{border-color:var(--mint)}
.avatarpick .avatar{width:38px; height:38px; font-size:16px}
.noticeform{margin-top:14px; border-top:1px dashed var(--line); padding-top:10px}
.noticeform summary{cursor:pointer; font-size:13px; color:var(--muted)}
.droprow{display:flex; align-items:center; gap:10px; flex-wrap:wrap; padding:8px 10px; margin-bottom:8px;
  border:1.5px dashed var(--line); border-radius:12px; background:#fafbfc}
.droprow[data-drag="1"]{border-color:var(--mint); background:#f2fbf7}
.droprow .hint{font-size:12px; color:var(--muted)}
.droprow .verdict{font-size:12px; padding:3px 8px; border-radius:999px; display:none}
.droprow .verdict[data-state="ok"]{display:inline-block; background:#e8f7ef; color:#0f7a5c}
.droprow .verdict[data-state="bad"]{display:inline-block; background:#fdeeee; color:#a3352f}.noticeform .frow{display:flex; align-items:center; gap:10px; margin-top:9px}
.noticeform .frow label{width:64px; flex:none; font-size:12.5px; color:var(--muted)}
.noticeform .frow input, .noticeform .frow select, .noticeform .frow textarea{flex:1; min-width:0;
  padding:7px 10px; border:1px solid var(--line); border-radius:9px; background:#fbfcfd; font:inherit;
  font-size:13px; color:var(--text)}
.noticeform .frow textarea{resize:vertical}
.noticeform .frow input:focus, .noticeform .frow select:focus, .noticeform .frow textarea:focus{
  outline:none; border-color:var(--mint); box-shadow:0 0 0 3px rgba(15,157,118,.12)}
#notice{position:fixed; right:22px; top:88px; z-index:45; width:268px; display:none}
#notice[data-on="1"]{display:block}
#notice .card{background:rgba(255,255,255,.94); backdrop-filter:blur(10px); border:1px solid var(--line);
  border-radius:16px; box-shadow:0 10px 30px rgba(22,32,43,.10); overflow:hidden}
#notice .hd{display:flex; align-items:center; justify-content:space-between; gap:8px;
  padding:9px 12px; border-bottom:1px solid var(--line); font-size:12px; color:var(--muted)}
#notice .hd b{color:var(--text); font-size:12.5px; letter-spacing:.02em}
#notice .hd button{border:0; background:transparent; color:var(--muted); cursor:pointer; font-size:14px; line-height:1; padding:2px 4px}
#notice .hd button:hover{color:var(--text)}
#notice .bd{padding:12px 14px 14px}
#notice .lunar{font-size:22px; font-weight:800; letter-spacing:.02em}
#notice .sub{font-size:12px; color:var(--muted); margin-top:5px; line-height:1.6}
#notice .row{display:flex; gap:8px; align-items:flex-start; margin-top:10px; font-size:12.5px; line-height:1.7}
#notice .row .k{flex:none; width:22px; height:22px; border-radius:6px; display:grid; place-items:center;
  font-weight:700; font-size:12px; margin-top:1px}
#notice .row.yi .k{background:#e8f7ef; color:#0f7a5c}
#notice .row.ji .k{background:#fdeeee; color:#a3352f}
#notice .row .v{color:var(--text)}
#notice .note{margin-top:10px; font-size:11px; color:#8b9aa8}
#notice .tx{font-size:13px; line-height:1.75; white-space:pre-wrap}
#notice .lk{display:inline-block; margin-top:8px; font-size:12.5px; color:#1e88c7}
#notice.pill{width:auto}
#notice.pill .card{display:none}
#notice .mini{display:none; align-items:center; gap:6px; padding:7px 12px; border-radius:999px;
  background:rgba(255,255,255,.94); border:1px solid var(--line); box-shadow:0 6px 18px rgba(22,32,43,.08);
  font-size:12.5px; color:var(--text); cursor:pointer; white-space:nowrap}
#notice.pill .mini{display:inline-flex}
@media (max-width: 1180px){#notice{right:12px; top:78px; width:240px}}
@media (max-width: 900px){#notice{display:none !important}}
#toast{position:fixed; left:50%; bottom:34px; transform:translate(-50%, 20px); z-index:90;
  background:#16202b; color:#fff; padding:9px 16px; border-radius:999px; font-size:13px;
  opacity:0; pointer-events:none; transition:opacity .18s, transform .18s}
#toast[data-on="1"]{opacity:.94; transform:translate(-50%, 0)}
.postbody{font-size:14.5px; line-height:1.7}
.postbody p{margin:8px 0}
.media-grid{display:flex; gap:10px; flex-wrap:wrap; align-items:flex-start; margin-top:12px}
.media-grid img{max-width:100%; max-height:340px; border-radius:12px; border:1px solid var(--line); display:block}
.media-grid a.doc{display:inline-flex; align-items:center; gap:8px; padding:8px 12px; border-radius:10px;
  border:1px solid var(--line); background:var(--card2); font-size:13px; color:var(--text); text-decoration:none}
.media-grid a.doc:hover{border-color:var(--mint); color:var(--mint)}
.modrow{display:flex; gap:8px; margin-top:12px; padding-top:12px; border-top:1px dashed var(--line)}
.reviewnote{margin-top:10px; font-size:13px; color:var(--muted); background:var(--card2);
  border-radius:10px; padding:9px 12px; line-height:1.6}
/* 会话抽屉 */
.sessbar{position:fixed; left:0; top:66px; bottom:0; width:272px; z-index:48;
  background:var(--card); border-right:1px solid var(--line); box-shadow:18px 0 40px rgba(16,32,48,.08);
  transform:translateX(-104%); transition:transform .22s ease; display:flex; flex-direction:column}
.sessbar[data-open="1"]{transform:none}
.sesshead{display:flex; align-items:center; justify-content:space-between; padding:14px 14px 10px;
  border-bottom:1px solid var(--line); font-size:14px}
.sesslist{flex:1; overflow:auto; padding:8px}
.sessitem{border:1px solid transparent; border-radius:12px; padding:9px 10px; cursor:pointer}
.sessitem:hover{background:var(--card2)}
.sessitem.on{border-color:var(--mint); background:#f2fbf7}
.stitle{font-weight:650; font-size:13.5px; line-height:1.4; word-break:break-all}
.smeta{font-size:12px; color:var(--muted); margin-top:3px}
.sacts{display:flex; gap:6px; margin-top:6px; opacity:0; transition:opacity .15s}
.sessitem:hover .sacts, .sessitem.on .sacts{opacity:1}
.sessfoot{padding:10px 12px 14px; border-top:1px solid var(--line)}
.sessfoot .go{width:100%}
.hintbar .sess{display:inline-flex; align-items:center; gap:8px}
.hintbar .tiny{padding:3px 8px; font-size:12px}
.go.small{padding:7px 12px; font-size:13px}
.emptyhint{width:min(940px,100%); margin:20px auto; text-align:center}
.resume{display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-top:18px;
  padding:10px 14px; border:1px dashed #cfe3da; border-radius:12px; background:#f4fbf8}
.resume .resume-label{font-size:12px; color:var(--mint); letter-spacing:.04em}
.resume b{font-size:14px; font-weight:600}
.resume .resume-meta{font-size:12px; color:var(--muted)}
.resume .btn-mini{margin-left:auto; padding:6px 14px; border-radius:999px; border:1px solid #bfe3d6;
  background:#fff; color:var(--mint); font:inherit; font-size:13px; cursor:pointer}
.resume .btn-mini:hover{background:#eefaf5}
@media (max-width:720px){ .sessbar{width:86vw} }
</style>
</head>
<body>
<div id="gate" data-on="0">
  <div class="gatecard">
    <div class="glogo"><div class="mark">M</div><b>MC_RAG Agent</b></div>
    <h2>先登录，再开工</h2>
    <p class="sub">这个站点只对登录用户开放：问答、排障、创作、论坛都要登录后才能用。
      没有账号就点「注册」，用户名 + 密码就行。</p>
    <label class="field"><span>用户名</span><input id="gateUser" autocomplete="username" maxlength="32"></label>
    <label class="field"><span>密码</span><input id="gatePass" type="password" autocomplete="current-password"></label>
    <div class="gmsg" id="gateMsg"></div>
    <div class="gactions">
      <button class="go" id="gateLogin">登录</button>
      <button class="ghost" id="gateRegister">注册</button>
    </div>
    <div class="gatefoot">登录状态 7 天，过期需要重新登录</div>
  </div>
</div>
<header>
  <div class="brand">
    <div class="logo">M</div>
    <div><b>MC_RAG Agent</b><span>Minecraft 知识工作台 · 会路由、会调工具、会产出</span></div>
  </div>
  <nav id="tabs">
    <button data-mode="chat" aria-selected="true">问答</button>
    <button data-mode="crash" aria-selected="false">排障</button>
    <button data-mode="create" aria-selected="false">创作</button>
    <button data-mode="forum" aria-selected="false">论坛</button>
    <button data-mode="auto" aria-selected="false" class="primary">智能助手<span class="bdot">对话办事</span></button>
  </nav>
  <div class="dots" id="dots">
    <div class="dot" data-k="embed"><i></i><span class="lbl">向量</span></div>
    <div class="dot" data-k="intent"><i></i><span class="lbl">意图</span></div>
    <div class="dot" data-k="milvus"><i></i><span class="lbl">Milvus</span></div>
    <div class="dot" data-k="fts"><i></i><span class="lbl">检索</span></div>
    <div class="dot" data-k="llm_key"><i></i><span class="lbl">LLM</span></div>
  </div>
  <div class="userarea" id="userarea"><span id="userInfo"></span></div>
</header>

<aside class="sessbar" id="sessbar" data-open="0">
  <div class="sesshead">
    <strong>我的会话</strong>
    <button class="ghost tiny" id="sessClose" aria-label="关闭">×</button>
  </div>
  <div class="sesslist" id="sesslist"></div>
  <div class="sessfoot"><button class="go small" id="sessNew2">+ 新对话</button></div>
</aside>

<main id="main">
  <section class="hero" id="hero">
    <div class="eyebrow" id="eyebrow">Agent Runtime · 20303 篇语料 · 75935 个切片</div>
    <h1>问点 Minecraft 的事，<br><span class="grad" id="heroline">答案都有出处。</span></h1>
    <p class="lede" id="lede">问答库直答、知识库混合检索、工具自主调用、崩溃日志排障、一句话生成数据包——
      五个入口共用同一套检索底座，每条结论后面带 <sup>[n]</sup> 角标，点开就是原文片段。</p>
    <div class="cards" id="cards"></div>
    <div class="resume" id="resume" hidden>
      <span class="resume-label">上次聊到</span>
      <b id="resumeTitle"></b>
      <span class="resume-meta" id="resumeMeta"></span>
      <button class="btn-mini" id="resumeGo">继续</button>
    </div>
    <div class="stats">
      <div><b>20303</b><span>语料文档</span></div>
      <div><b>75935</b><span>检索切片</span></div>
      <div><b>93.8%</b><span>Recall@10</span></div>
      <div><b>0.73</b><span>MRR</span></div>
    </div>
  </section>

  <section id="forumView" style="display:none">
    <div class="forum-head">
      <div>
        <div class="eyebrow">Community · 帖子先过机器审核，再由管理员确认</div>
        <h2 class="forum-title">Minecraft 论坛</h2>
      </div>
      <div class="seg" id="forumTabs">
        <button data-tab="published" aria-selected="true">全部帖子</button>
        <button data-tab="pending_admin" aria-selected="false" id="pendingTab">待确认</button>
        <button data-tab="mine" aria-selected="false">我的帖子</button>
      </div>
    </div>

    <div class="compose" id="composeBox">
      <div class="compose-head">
        <b>发帖</b>
        <span class="tip">支持 Markdown、图片（png/jpg/webp/gif ≤8MB）和文档（pdf/docx/md/txt ≤12MB）</span>
      </div>
      <input id="postTitle" placeholder="标题，例如「红石中继器 4 个档位分别延迟多少刻？」">
      <div class="compose-row">
        <select id="postCategory"></select>
        <label class="filebtn">
          <input type="file" id="postFiles" multiple accept=".png,.jpg,.jpeg,.webp,.gif,.pdf,.docx,.md,.txt,.log,.json">
          选择附件
        </label>
        <span class="tip" id="fileHint">最多 8 个</span>
      </div>
      <textarea id="postBody" placeholder="正文：说清问题或分享内容，贴代码/命令请用反引号包住。"></textarea>
      <div class="filelist" id="fileList"></div>
      <div class="compose-actions">
        <span class="tip" id="postHint">提交后先由审核 agent 判断「是否与 Minecraft 相关 / 有无违规」，通过后再由管理员确认发布。</span>
        <button class="go" id="postSubmit">提交审核</button>
      </div>
      <div class="reviewbox" id="reviewBox" style="display:none"></div>
    </div>

    <div class="postlist" id="postList"><div class="tip">还没有帖子，来发第一帖吧。</div></div>
  </section>
</main>

<footer>
  <div class="composer" id="composer">
    <textarea id="input" rows="1" placeholder="问点什么，比如：红石中继器怎么调延迟？"></textarea>
    <button class="send" id="send" title="发送（Enter）">↑</button>
  </div>
  <div class="hintbar">
    <span>Enter 发送 · Shift + Enter 换行</span>
    <span class="sess">
      <button class="ghost tiny" id="sessToggle" title="历史会话">会话</button>
      <button class="ghost tiny" id="sessNew" title="新建对话">新对话</button>
      <span id="session">session: default</span>
    </span>
  </div>
  <div class="panel" id="crashPanel">
    <div class="droprow" id="crashDrop">
      <input type="file" id="crashFile" accept=".txt,.log,.crash,.md,text/plain" hidden>
      <button class="ghost" id="crashPick">选择日志文件</button>
      <span class="hint">或把 .txt / latest.log 拖到这里（≤400 KB）</span>
      <span class="verdict" id="crashVerdict"></span>
      <span class="hint" id="crashFileInfo"></span>
      <button class="ghost" id="crashSample" style="margin-left:auto">载入示例</button>
    </div>
    <textarea id="crashInput" placeholder="把 crash-report.txt 或 latest.log 里从 “---- Minecraft Crash Report ----” 开始的全文粘进来（至少几十行，模组清单很关键）"></textarea>
    <div class="row">
      <button class="ghost" id="crashClose">收起</button>
      <button class="go" id="crashGo">开始诊断</button>
    </div>
  </div>
  <div class="panel" id="createPanel">
    <textarea id="createInput" placeholder="用一句话说清你要什么，比如「做个数据包，每 5 秒给最近的玩家一个苹果」或「做一个 10 刻延迟的红石电路」"></textarea>
    <div class="row">
      <button class="ghost" id="createClose">收起</button>
      <button class="go" id="createGo">生成并下载</button>
    </div>
  </div>
</footer>

<div id="notice" data-on="0">
  <div class="card">
    <div class="hd"><b id="noticeTitle">今日农历</b>
      <span><button id="noticeFold" title="收起">—</button><button id="noticeClose" title="今天不再显示">×</button></span>
    </div>
    <div class="bd" id="noticeBody"></div>
  </div>
  <button class="mini" id="noticeMini"></button>
</div>

<div class="modal" id="authModal">
  <div class="sheet">
    <h2 id="authTitle">登录</h2>
    <p class="sub" id="authSub">登录后可以发帖、保存提问记录；密码只存哈希，我们也看不到你的明文。</p>
    <div class="seg" id="authSeg">
      <button data-tab="login" aria-selected="true">登录</button>
      <button data-tab="register" aria-selected="false">注册</button>
    </div>
    <label class="field"><span>用户名（3–24 位，中文/字母/数字/_/-）</span>
      <input id="authUser" autocomplete="username" placeholder="比如 Steve_2026"></label>
    <label class="field" id="displayWrap" style="display:none"><span>昵称（可留空）</span>
      <input id="authDisplay" autocomplete="nickname" placeholder="显示在帖子上的名字"></label>
    <label class="field"><span>密码（至少 8 位，不能纯数字）</span>
      <input id="authPass" type="password" autocomplete="current-password" placeholder="••••••••"></label>
    <div class="msg" id="authMsg"></div>
    <div class="actions">
      <button class="ghost" id="authCancel">取消</button>
      <button class="go" id="authGo">登录</button>
    </div>
  </div>
</div>

<div class="modal" id="adminModal">
  <div class="sheet" style="width:min(560px,100%)">
    <h2>用户管理</h2>
    <p class="sub">只有审核员能进。提升/降级、停用账号都在这里；密码谁也看不到，只能重置。</p>
    <div id="adminList" class="admin-list"></div>
    <div class="msg" id="adminMsg"></div>
    <details class="noticeform" open>
      <summary>主界面浮窗（农历 / 公告 / 关闭）</summary>
      <div class="frow">
        <label>显示什么</label>
        <select id="noticeMode">
          <option value="almanac">今日农历 + 宜忌</option>
          <option value="text">公告 / 文字</option>
          <option value="off">关闭浮窗</option>
        </select>
      </div>
      <div class="frow"><label>标题</label><input id="noticeTitleIn" placeholder="例如：周末活动 / 站点公告" maxlength="80"></div>
      <div class="frow"><label>正文</label><textarea id="noticeTextIn" rows="3" maxlength="2000" placeholder="想展示的文字，换行会保留"></textarea></div>
      <div class="frow"><label>链接</label><input id="noticeLinkIn" placeholder="https://…（可空）"></div>
      <div class="frow"><label>链接文字</label><input id="noticeLinkTextIn" placeholder="查看详情（可空）" maxlength="40"></div>
      <div class="actions"><button class="go" id="noticeSave">保存浮窗</button></div>
    </details>
    <div class="actions">
      <button class="ghost" id="adminClose">关闭</button>
      <button class="go" id="adminRefresh">刷新</button>
    </div>
  </div>
</div>

<div class="modal" id="avatarModal">
  <div class="sheet" style="width:min(460px,100%)">
    <h2>头像颜色</h2>
    <p class="sub">先只给纯色块（不做上传）。挑一个，帖子、评论、顶栏都会跟着变。</p>
    <div class="avatarpick" id="avatarGrid"></div>
    <div class="actions">
      <button class="ghost" onclick="document.getElementById('avatarModal').dataset.open='0'">关闭</button>
    </div>
  </div>
</div>

<script>
const main = document.getElementById('main');
const hero = document.getElementById('hero');
const input = document.getElementById('input');
const sendBtn = document.getElementById('send');
const composer = document.getElementById('composer');
const crashPanel = document.getElementById('crashPanel');
const createPanel = document.getElementById('createPanel');
const SESSION_KEY = 'mcrag_session';
function newSessionId(){
  // 优先用浏览器自带的 UUID（和 Python 的 uuid4 同格式），没有就退化成时间戳
  return (crypto && crypto.randomUUID) ? crypto.randomUUID()
    : 'web-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
}
let session = localStorage.getItem(SESSION_KEY) || newSessionId();
localStorage.setItem(SESSION_KEY, session);
document.getElementById('session').textContent = 'session: ' + session.slice(0, 8);

let mode = 'chat';
let busy = false;

const EXAMPLES = {
  chat: [['红石中继器怎么调延迟？','原版机制'],['潮涌核心怎么激活','问答库直答'],
         ['工业时代2的电力怎么存？','模组 · IC2'],['Iris 和 OptiFine 有什么区别？','光影'],
         ['数据和游戏刻是什么关系？','机制'],['你好呀，今天有点无聊','闲聊识别']],
  auto: [['做个数据包，每 5 秒给最近的玩家一个苹果','路由 → 创作'],
         ['游戏崩了，贴日志帮我看看','路由 → 排障'],
         ['红石中继器怎么调延迟？','路由 → 问答'],
         ['Sodium 在 1.21.1 上能用吗','路由 → 问答']],
};

const LEDE = {
  chat: '问答库直答、知识库混合检索、闲聊识别三层分流；每条结论后面带 <sup>[n]</sup> 角标，点开就是原文片段。多轮对话记得上下文。',
  auto: '一句话说清要什么，助手自己判断该查库、排障还是做数据包——不用先想「该点哪个入口」。偶发问题走上面几条支线更快更省。',
  crash: '把 crash-report.txt 或 latest.log 从 “---- Minecraft Crash Report ----” 开始的全文粘到下面，先解析环境与模组，再逐个去 Modrinth 核对版本兼容，最后给带置信度的结论和分步骤修复建议。',
  create: '一句话说清要什么，Agent 会检索语法、生成 mcfunction、静态校验（命令白名单 + 括号配平），打成带 pack.mcmeta 的 zip 给你下载——丢进 world/datapacks/ 就能用。',
};

function setMode(next){
  mode = next;
  document.querySelectorAll('#tabs button').forEach(b => {
    b.setAttribute('aria-selected', b.dataset.mode === next ? 'true' : 'false');
  });
  const chatty = next === 'chat' || next === 'auto';
  const isForum = next === 'forum';
  composer.style.display = chatty ? 'flex' : 'none';
  document.querySelector('.hintbar').style.display = chatty ? 'flex' : 'none';
  crashPanel.dataset.open = next === 'crash' ? '1' : '0';
  createPanel.dataset.open = next === 'create' ? '1' : '0';
  document.getElementById('forumView').style.display = isForum ? 'block' : 'none';
  document.getElementById('lede').innerHTML = LEDE[next] || LEDE.chat;
  document.getElementById('heroline').textContent = {chat:'答案都有出处。', auto:'由它判断该问谁。',
    tools:'工具由模型自己挑。', crash:'贴日志，定位到模组。', create:'一句话，产出能用的文件。'}[next];
  if (EXAMPLES[next]){
    renderCards(EXAMPLES[next]);
  } else {
    document.getElementById('cards').innerHTML = '';
  }
  hero.style.display = isForum ? 'none' : 'block';
  if (isForum) loadForum();
  if (next === 'crash') document.getElementById('crashInput').focus();
  if (next === 'create') document.getElementById('createInput').focus();
  if (chatty) input.focus();
}

function renderCards(items){
  const box = document.getElementById('cards');
  box.innerHTML = '';
  items.forEach(([q, tag]) => {
    const b = document.createElement('button');
    b.className = 'card';
    b.innerHTML = `<b>${esc(q)}</b><span>${esc(tag)}</span>`;
    b.addEventListener('click', () => { input.value = q; submit(); });
    box.appendChild(b);
  });
}

function avatarHtml(user, size){
  const name = (user && (user.display_name || user.username)) || '?';
  const initial = name.trim().slice(0, 1).toUpperCase();
  const color = (user && user.avatar_color) || '#475569';
  const fg = (user && user.avatar_fg) || '#fff';
  const px = size || 26;
  return `<span class="avatar" style="--av:${color}; --avfg:${fg}; width:${px}px; height:${px}px; font-size:${Math.round(px*0.42)}px">${esc(initial)}</span>`;
}

function esc(s){return (s||'').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}

function inline(text){
  let out = esc(text);
  out = out.replace(/`([^`]+)`/g, '<code>$1</code>');
  out = out.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  out = out.replace(/\[(\d{1,2})\]/g, '<cite data-n="$1">[$1]</cite>');
  return out;
}

// 轻量 markdown：表格 / 标题 / 列表 / 行内代码与引用
function fmt(text){
  const lines = (text || '').split(/\r?\n/);
  const html = [];
  let list = null, table = null;
  const closeList = () => { if (list){ html.push('</' + list + '>'); list = null; } };
  const closeTable = () => { if (table){ html.push('</tbody></table>'); table = null; } };
  const peekList = (from) => {
    // 空行之后如果又是同类列表项，就别关列表——否则每项都会重新从 1 编号
    for (let j = from + 1; j < lines.length; j++){
      const s = lines[j].trim();
      if (!s) continue;
      if (/^[-*]\s+/.test(s)) return 'ul';
      if (/^\d+[.)]\s+/.test(s)) return 'ol';
      return null;
    }
    return null;
  };
  for (let i = 0; i < lines.length; i++){
    const raw = lines[i];
    const line = raw.trim();
    if (!line){
      const next = peekList(i);
      if (!next || next !== list) closeList();
      closeTable();
      continue;
    }
    if (/^\|.*\|$/.test(line)){
      closeList();
      const cells = line.replace(/^\||\|$/g, '').split('|').map(s => s.trim());
      const sep = cells.every(c => /^:?-{2,}:?$/.test(c) || c === '');
      if (!table && !sep){
        table = true;
        html.push('<table><thead><tr>' + cells.map(c => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>');
        continue;
      }
      if (table){
        if (sep) continue;
        html.push('<tr>' + cells.map(c => `<td>${inline(c)}</td>`).join('') + '</tr>');
        continue;
      }
    }
    closeTable();
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    if (h){ closeList(); html.push(`<h3>${inline(h[2])}</h3>`); continue; }
    const ul = line.match(/^[-*]\s+(.*)$/);
    const ol = line.match(/^\d+[.)]\s+(.*)$/);
    if (ul || ol){
      const want = ul ? 'ul' : 'ol';
      if (list !== want){ closeList(); html.push(`<${want}>`); list = want; }
      html.push(`<li>${inline((ul || ol)[1])}</li>`);
      continue;
    }
    closeList();
    html.push(`<p>${inline(line)}</p>`);
  }
  closeList(); closeTable();
  return html.join('');
}

function bindCitations(root, sources){
  root.querySelectorAll('cite').forEach(c => {
    const n = Number(c.dataset.n);
    c.addEventListener('click', () => {
      const target = root.querySelector(`.src .item[data-n="${n}"]`);
      if (!target) return;
      root.querySelectorAll('.src .item.hl').forEach(x => x.classList.remove('hl'));
      root.querySelectorAll('cite.hl').forEach(x => x.classList.remove('hl'));
      target.classList.add('hl'); c.classList.add('hl');
      target.scrollIntoView({block:'nearest', behavior:'smooth'});
    });
  });
}

function renderSources(turn, sources){
  if (!sources || !sources.length) return;
  const box = document.createElement('div');
  box.className = 'src show';
  box.innerHTML = sources.map((s, i) => {
    const n = s.index || (i + 1);
    const head = [s.title, s.heading_text].filter(Boolean).join(' › ') || s.doc_id || '来源';
    const link = s.url ? ` <a class="cite" href="${esc(s.url)}" target="_blank" rel="noreferrer">原文 ↗</a>` : '';
    return `<div class="item" data-n="${n}"><span class="n">${n}</span><span>${esc(head)}
      <span style="color:#93a3b3"> · ${esc(s.doc_type || '')}</span>${link}</span></div>`;
  }).join('');
  turn.appendChild(box);
}

function renderSteps(turn, steps){
  if (!steps || !steps.length) return;
  const box = document.createElement('div');
  box.className = 'steps';
  box.innerHTML = steps.map(s => `<div class="row">
      <span class="num">第 ${s.round} 轮</span>
      <span class="tool">${esc(s.tool)}</span>
      <span class="args">${esc(JSON.stringify(s.args || {}))}</span>
      <span class="${s.ok ? 'ok' : 'bad'}">${s.ok ? '✓' : '✗'}</span>
      <span>${esc(s.summary || '')}</span>
      <span style="color:#93a3b3">${Math.round(s.ms || 0)}ms</span>
    </div>`).join('');
  turn.appendChild(box);
}

function newTurn(who, question, tagText, tagClass){
  hero.style.display = 'none';
  const turn = document.createElement('section');
  turn.className = 'turn';
  turn.innerHTML = `<div class="q"><span class="who">${esc(who)}</span><b>${esc(question)}</b></div>
    <div class="meta"><span class="tag ${tagClass || 'rag'}">${esc(tagText || '检索中…')}</span></div>
    <div class="answer"></div>`;
  main.appendChild(turn);
  turn.scrollIntoView({block:'end', behavior:'smooth'});
  return turn;
}

function finishTurn(turn, ms, channel){
  const foot = document.createElement('div');
  foot.className = 'hintfoot';
  foot.innerHTML = `<span>${((ms || 0) / 1000).toFixed(2)} s</span><span>${esc(channel || '')}</span>`;
  turn.appendChild(foot);
}

async function postJSON(url, payload){
  const resp = await fetch(url, {
    method: 'POST', headers: authHeaders(),
    body: JSON.stringify(payload)
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok){
    // 限流是正常业务反馈，不该显示成"请求失败"——把服务端那句话原样带出来
    const message = resp.status === 429
      ? (data.message || '请求太频繁，歇一会儿再试')
      : (data.error || ('HTTP ' + resp.status));
    const err = new Error(message);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

// ---- 会话（一条对话一个 UUID，可新建/切换/改名/删除） --------------------
const sessbar = document.getElementById('sessbar');
const sesslist = document.getElementById('sesslist');
let sessions = [];
let resumeSession = '';

function setSession(id, opts){
  session = id;
  localStorage.setItem(SESSION_KEY, id);
  document.getElementById('session').textContent = 'session: ' + id.slice(0, 8);
  if (!(opts && opts.keepTurns)){
    main.querySelectorAll('.turn, .emptyhint').forEach(el => el.remove());
    hero.style.display = '';
  }
}

function fmtWhen(iso){
  if (!iso) return '';
  const t = Date.parse(iso);
  if (isNaN(t)) return '';
  const mins = Math.round((Date.now() - t) / 60000);
  if (mins < 1) return '刚刚';
  if (mins < 60) return mins + ' 分钟前';
  if (mins < 1440) return Math.round(mins / 60) + ' 小时前';
  const d = new Date(t);
  return (d.getMonth() + 1) + '/' + d.getDate();
}

function renderSessions(){
  sesslist.innerHTML = '';
  if (!sessions.length){
    sesslist.innerHTML = '<div class="tip">还没有历史对话，问一句就会自动建。</div>';
    return;
  }
  sessions.forEach(s => {
    const row = document.createElement('div');
    row.className = 'sessitem' + (s.session_id === session ? ' on' : '');
    row.innerHTML = `<div class="stitle">${esc(s.title || '（未命名对话）')}</div>
      <div class="smeta"><span>${s.turns || 0} 轮 · ${fmtWhen(s.updated_at || s.created_at)}</span></div>
      <div class="sacts">
        <button class="ghost tiny" data-act="rename">改名</button>
        <button class="ghost tiny" data-act="delete">删除</button>
      </div>`;
    row.querySelector('.stitle').onclick = () => openSession(s.session_id);
    row.querySelector('.smeta').onclick = () => openSession(s.session_id);
    row.querySelector('[data-act="rename"]').onclick = (ev) => { ev.stopPropagation(); renameSession(s); };
    row.querySelector('[data-act="delete"]').onclick = (ev) => { ev.stopPropagation(); deleteSession(s); };
    sesslist.appendChild(row);
  });
}

async function loadSessions(){
  try{
    const data = await (await fetch('/api/sessions', { headers: authHeaders() })).json();
    sessions = data.sessions || [];
    // 本地 UUID 还没进库是正常的（还没问过话）：服务端会在第一次提问时用 ensure_session 登记，
    // 这里千万别自作主张换 id —— 换了会把刚问的那一轮丢在旧 id 上。
    renderSessions();
    renderResume();
  }catch(e){ /* 会话列表挂了不影响聊天 */ }
}

// 首页的"继续上次话题"：取最近一条**有内容**且不是当前会话的记录
function renderResume(){
  const box = document.getElementById('resume');
  if (!box) return;
  const last = sessions
    .filter(s => s.turns > 0 && s.session_id !== session)
    .sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''))[0];
  if (!last || mode !== 'chat'){ box.hidden = true; return; }
  resumeSession = last.session_id;
  document.getElementById('resumeTitle').textContent = last.title || '（未命名会话）';
  document.getElementById('resumeMeta').textContent = `${last.turns} 轮 · ${fmtWhen(last.updated_at)}`;
  box.hidden = false;
}

async function newSession(){
  try{
    const made = await postJSON('/api/sessions', { title: '' });
    const sid = (made.session || {}).session_id;
    if (!sid) return;
    setSession(sid);
    sessions.unshift(made.session);
    renderSessions();
    sessbar.dataset.open = '0';
    input.focus();
  }catch(e){ toast(errorHtml(e)); }
}

async function openSession(id){
  if (id === session) { sessbar.dataset.open = '0'; return; }
  setSession(id);
  sessbar.dataset.open = '0';
  try{
    const data = await (await fetch(`/api/sessions/${id}/history`, { headers: authHeaders() })).json();
    const turns = data.turns || [];
    let q = null;
    turns.forEach(t => {
      if (t.role === 'user'){ q = t; return; }
      const turn = newTurn('你', (q && q.content) || '', tagLabel(t.gate), t.gate || 'rag');
      turn.querySelector('.answer').innerHTML = fmt(t.content || '');
      finishTurn(turn, 0, t.gate || '');
      q = null;
    });
    if (!turns.length){
      const hint = document.createElement('div');
      hint.className = 'emptyhint tip';
      hint.textContent = '这个对话还没开始，问点什么吧。';
      main.appendChild(hint);
    }
  }catch(e){ toast(errorHtml(e)); }
}

async function renameSession(s){
  const title = prompt('给这条对话起个名字：', s.title || '');
  if (title === null) return;
  try{
    await postJSON(`/api/sessions/${s.session_id}/rename`, { title: title.slice(0, 60) });
    s.title = title.slice(0, 60);
    renderSessions();
  }catch(e){ toast(errorHtml(e)); }
}

async function deleteSession(s){
  if (!confirm('删除「' + (s.title || '未命名对话') + '」？聊天记录会一起删掉。')) return;
  try{
    await postJSON(`/api/sessions/${s.session_id}/delete`, {});
    sessions = sessions.filter(x => x.session_id !== s.session_id);
    if (s.session_id === session){
      if (sessions.length) await openSession(sessions[0].session_id);
      else await newSession();
    } else renderSessions();
  }catch(e){ toast(errorHtml(e)); }
}

function tagLabel(gate){
  return {qa:'知识问答', rag:'知识库', fqa:'问答库直答', chitchat:'闲聊',
          low:'资料不足', setup:'排障', pipeline:'排障 + 补知识', create:'创作', tools:'工具'}[gate] || (gate || '检索中…');
}

document.getElementById('sessToggle').onclick = () => {
  sessbar.dataset.open = sessbar.dataset.open === '1' ? '0' : '1';
  if (sessbar.dataset.open === '1') loadSessions();
};
document.getElementById('sessClose').onclick = () => { sessbar.dataset.open = '0'; };
document.getElementById('sessNew').onclick = newSession;
document.getElementById('sessNew2').onclick = newSession;
document.getElementById('resumeGo').onclick = async () => {
  if (!resumeSession) return;
  await openSession(resumeSession);
  document.getElementById('resume').hidden = true;
};

// ---- 账号 ---------------------------------------------------------------
let currentUser = null;
let authTab = 'login';

function authHeaders(){  const headers = {'Content-Type': 'application/json'};
  const token = localStorage.getItem('mcrag_token');
  if (token) headers['Authorization'] = 'Bearer ' + token;
  return headers;
}

let toastTimer = null;
function toast(msg){
  let box = document.getElementById('toast');
  if (!box){
    box = document.createElement('div');
    box.id = 'toast';
    document.body.appendChild(box);
  }
  box.textContent = msg;
  box.dataset.on = '1';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.dataset.on = '0'; }, 2600);
}

async function openAvatars(){
  const modal = document.getElementById('avatarModal');
  modal.dataset.open = '1';
  const grid = document.getElementById('avatarGrid');
  grid.innerHTML = '<div class="muted small">加载中…</div>';
  const resp = await fetch('/api/avatars');
  const data = await resp.json();
  grid.innerHTML = '';
  (data.avatars || []).forEach(item => {
    const b = document.createElement('button');
    b.title = item.label;
    b.setAttribute('aria-selected', currentUser && currentUser.avatar === item.key ? 'true' : 'false');
    b.innerHTML = `<span class="avatar" style="--av:${item.color}; --avfg:${item.fg}; width:38px; height:38px; font-size:16px">${esc(item.label.slice(0,1))}</span>`;
    b.addEventListener('click', async () => {
      const r = await fetch('/api/auth/avatar', {
        method: 'POST', headers: authHeaders(), body: JSON.stringify({avatar: item.key})
      });
      const out = await r.json();
      if (!r.ok){ toast(out.error || '保存失败'); return; }
      currentUser = out.user;
      renderUser();
      modal.dataset.open = '0';
      toast(`头像换成「${item.label}」`);
    });
    grid.appendChild(b);
  });
}

function renderUser(){
  const info = document.getElementById('userInfo');
  if (!currentUser){
    info.innerHTML = '<button class="ghost" id="loginBtn">登录 / 注册</button>';
    document.getElementById('loginBtn').addEventListener('click', () => openAuth('login'));
    return;
  }
  const initial = (currentUser.display_name || currentUser.username || '?').slice(0, 1).toUpperCase();
  info.innerHTML = `${currentUser.role === 'moderator' ? '<button class="ghost" id="adminBtn">用户管理</button>' : ''}
    <button class="userchip" id="avatarBtn" title="换个头像颜色">${avatarHtml(currentUser, 26)}
      <b>${esc(currentUser.display_name || currentUser.username)}</b>
      <span class="role ${currentUser.role === 'moderator' ? 'moderator' : ''}">${esc(currentUser.role_label)}</span>
    </button>
    <button class="ghost" id="logoutBtn">退出</button>`;
  document.getElementById('logoutBtn').addEventListener('click', logout);
  document.getElementById('avatarBtn').addEventListener('click', openAvatars);
  const adminBtn = document.getElementById('adminBtn');
  if (adminBtn) adminBtn.addEventListener('click', openAdmin);
}

async function loadMe(){
  try{
    const resp = await fetch('/api/auth/me', { headers: authHeaders() });
    const data = await resp.json();
    currentUser = data.user || null;
  }catch(e){ currentUser = null; }
  renderUser();
  if (mode === 'forum') loadForum();
  if (new URLSearchParams(location.search).get('avatars') === '1' && currentUser) openAvatars();
}

function openAuth(tab){
  authTab = tab || 'login';
  document.getElementById('authModal').dataset.open = '1';
  document.getElementById('authMsg').textContent = '';
  document.querySelectorAll('#authSeg button').forEach(b => {
    b.setAttribute('aria-selected', b.dataset.tab === authTab ? 'true' : 'false');
  });
  document.getElementById('displayWrap').style.display = authTab === 'register' ? 'block' : 'none';
  document.getElementById('authTitle').textContent = authTab === 'register' ? '注册账号' : '登录';
  document.getElementById('authGo').textContent = authTab === 'register' ? '注册并登录' : '登录';
  document.getElementById('authPass').setAttribute('autocomplete', authTab === 'register' ? 'new-password' : 'current-password');
  setTimeout(() => document.getElementById('authUser').focus(), 50);
}

function closeAuth(){ document.getElementById('authModal').dataset.open = '0'; }

async function submitAuth(){
  const username = document.getElementById('authUser').value.trim();
  const password = document.getElementById('authPass').value;
  const display = document.getElementById('authDisplay').value.trim();
  const msg = document.getElementById('authMsg');
  const go = document.getElementById('authGo');
  msg.textContent = '';
  if (!username || !password){ msg.textContent = '用户名和密码都要填'; return; }
  go.disabled = true; go.textContent = '处理中…';
  try{
    const url = authTab === 'register' ? '/api/auth/register' : '/api/auth/login';
    const payload = authTab === 'register' ? { username, password, display_name: display } : { username, password };
    const resp = await fetch(url, { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
    if (data.token) localStorage.setItem('mcrag_token', data.token);
    currentUser = data.user;
    renderUser(); closeAuth();
    document.getElementById('authPass').value = '';
  }catch(err){
    msg.textContent = String(err.message || err);
  }finally{
    go.disabled = false; go.textContent = authTab === 'register' ? '注册并登录' : '登录';
  }
}

async function logout(){
  try{ await fetch('/api/auth/logout', { method: 'POST', headers: authHeaders() }); }catch(e){}
  localStorage.removeItem('mcrag_token');
  currentUser = null; renderUser();
  document.getElementById('adminModal').dataset.open = '0';
  if (REQUIRE_LOGIN) showGate();
}

// ---- 登录闸门（对外模式） --------------------------------------------------
// 服务端已经把所有业务接口拦在 401 上了，这里是"别让人先看到半截界面"：
// /api/health 里的 require_login 为真且没登录时，整页盖一层登录卡。
let REQUIRE_LOGIN = false;

function showGate(msg){
  const gate = document.getElementById('gate');
  document.getElementById('gateMsg').textContent = msg || '';
  gate.dataset.on = '1';
  setTimeout(() => { const u = document.getElementById('gateUser'); if (u) u.focus(); }, 60);
}

function hideGate(){
  document.getElementById('gate').dataset.on = '0';
  document.getElementById('gatePass').value = '';
}

async function gateSubmit(register){
  const user = document.getElementById('gateUser').value.trim();
  const pass = document.getElementById('gatePass').value;
  const msg = document.getElementById('gateMsg');
  const btn = document.getElementById(register ? 'gateRegister' : 'gateLogin');
  msg.textContent = '';
  if (!user || !pass){ msg.textContent = '用户名和密码都要填'; return; }
  btn.disabled = true;
  const label = btn.textContent;
  btn.textContent = register ? '注册中…' : '登录中…';
  try{
    const url = register ? '/api/auth/register' : '/api/auth/login';
    const resp = await fetch(url, { method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ username: user, password: pass }) });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.message || data.error || ('HTTP ' + resp.status));
    if (data.token) localStorage.setItem('mcrag_token', data.token);
    currentUser = data.user;
    renderUser(); hideGate(); loadSessions();
    toast(register ? '注册成功，已登录' : '登录成功');
  }catch(err){
    msg.textContent = String(err.message || err);
  }finally{
    btn.disabled = false; btn.textContent = label;
  }
}

async function bootGate(){
  try{
    const h = await (await fetch('/api/health')).json();
    REQUIRE_LOGIN = !!(h.config && h.config.require_login);
  }catch(e){ REQUIRE_LOGIN = false; }
  if (REQUIRE_LOGIN && !currentUser){
    showGate();
    return false;
  }
  return true;
}

async function openAdmin(){
  document.getElementById('adminModal').dataset.open = '1';
  await loadAdminUsers();
  await fillNoticeForm();
}

async function fillNoticeForm(){
  try{
    const data = await (await fetch('/api/notice')).json();
    document.getElementById('noticeMode').value = data.mode || 'almanac';
    document.getElementById('noticeTitleIn').value = data.title || '';
    document.getElementById('noticeTextIn').value = data.text || '';
    document.getElementById('noticeLinkIn').value = data.link || '';
    document.getElementById('noticeLinkTextIn').value = data.link_text || '';
  }catch(e){ /* 浮窗而已，读不到就算了 */ }
}

async function saveNotice(){
  const msg = document.getElementById('adminMsg');
  const body = {
    mode: document.getElementById('noticeMode').value,
    title: document.getElementById('noticeTitleIn').value,
    text: document.getElementById('noticeTextIn').value,
    link: document.getElementById('noticeLinkIn').value,
    link_text: document.getElementById('noticeLinkTextIn').value,
  };
  const resp = await fetch('/api/admin/notice', {method: 'POST', headers: authHeaders(), body: JSON.stringify(body)});
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok){ msg.textContent = data.error || '保存失败'; msg.className = 'msg bad'; return; }
  msg.textContent = '浮窗已更新';
  msg.className = 'msg ok';
  renderNotice(data);
}

async function loadAdminUsers(){
  const box = document.getElementById('adminList');
  const msg = document.getElementById('adminMsg');
  msg.textContent = '';
  box.innerHTML = '<div class="admin-row">加载中…</div>';
  try{
    const resp = await fetch('/api/admin/users', { headers: authHeaders() });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
    box.innerHTML = '';
    (data.users || []).forEach(u => {
      const row = document.createElement('div');
      row.className = 'admin-row';
      row.innerHTML = `<span class="name">${esc(u.display_name || u.username)}
          <span style="color:#93a3b3;font-weight:400">@${esc(u.username)}</span></span>
        <select data-id="${u.id}" class="roleSel">
          <option value="user" ${u.role === 'user' ? 'selected' : ''}>普通用户</option>
          <option value="moderator" ${u.role === 'moderator' ? 'selected' : ''}>审核员</option>
        </select>
        <button class="ghost" data-id="${u.id}" data-disabled="${u.disabled ? '0' : '1'}">${u.disabled ? '启用' : '停用'}</button>
        <span class="st">${u.disabled ? '已停用' : '正常'}</span>`;
      box.appendChild(row);
    });
    box.querySelectorAll('.roleSel').forEach(sel => {
      sel.addEventListener('change', async () => {
        try{
          const resp = await fetch(`/api/admin/users/${sel.dataset.id}/role`, {
            method: 'POST', headers: authHeaders(), body: JSON.stringify({ role: sel.value })
          });
          const d = await resp.json();
          if (!resp.ok) throw new Error(d.error || 'HTTP ' + resp.status);
          msg.textContent = '已更新';
          loadMe();
        }catch(err){ msg.textContent = String(err.message || err); loadAdminUsers(); }
      });
    });
    box.querySelectorAll('button[data-id]').forEach(btn => {
      btn.addEventListener('click', async () => {
        try{
          const resp = await fetch(`/api/admin/users/${btn.dataset.id}/disabled`, {
            method: 'POST', headers: authHeaders(),
            body: JSON.stringify({ disabled: btn.dataset.disabled === '1' })
          });
          const d = await resp.json();
          if (!resp.ok) throw new Error(d.error || 'HTTP ' + resp.status);
          loadAdminUsers();
        }catch(err){ msg.textContent = String(err.message || err); }
      });
    });
  }catch(err){
    box.innerHTML = '';
    msg.textContent = String(err.message || err);
  }
}

// ---- 三个聊天类入口 -------------------------------------------------------
async function submit(){
  if (busy) return;
  const q = input.value.trim();
  if (!q) return;
  input.value = '';
  input.style.height = 'auto';
  busy = true; sendBtn.disabled = true;
  try{
    if (mode === 'auto') await runAuto(q);
    else await runChat(q);
  } finally {
    busy = false; sendBtn.disabled = false; input.focus();
    if (sessbar.dataset.open === '1') loadSessions();  // 轮数/时间要跟着变
  }
}

async function runChat(q){
  const turn = newTurn('你', q, '检索中…', 'rag');
  const tag = turn.querySelector('.tag');
  const ans = turn.querySelector('.answer');
  const started = performance.now();
  let sources = [], text = '', gate = 'rag';
  try{
    const resp = await fetch('/api/stream', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ question: q, session_id: session })
    });
    if (resp.status === 429){
      const data = await resp.json().catch(() => ({}));
      const limited = new Error(data.message || '请求太频繁，歇一会儿再试');
      limited.status = 429;
      throw limited;
    }
    if (!resp.ok || !resp.body) throw new Error('HTTP ' + resp.status);
    const reader = resp.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    while (true){
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split('\n\n');
      buffer = parts.pop();
      for (const part of parts){
        const line = part.split('\n').find(x => x.startsWith('data:'));
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line.slice(5).trim()); } catch(e){ continue; }
        if (ev.type === 'meta'){
          gate = ev.gate || 'rag';
          sources = ev.sources || [];
          tag.className = 'tag ' + (gate === 'fqa' ? 'fqa' : gate === 'chitchat' ? 'chitchat' : gate === 'low' ? 'low' : 'rag');
          tag.textContent = (gate === 'fqa' ? '问答库直答' : gate === 'chitchat' ? '闲聊通道' : gate === 'low' ? '资料不足' : '知识库')
            + ' · 置信度 ' + Number(ev.confidence || 0).toFixed(2);
        } else if (ev.type === 'delta'){
          text += ev.text;
          ans.innerHTML = fmt(text);
        } else if (ev.type === 'error'){
          throw new Error(ev.error || '生成失败');
        }
      }
    }
    if (!text) ans.innerHTML = fmt(text || '（没有返回内容）');
    renderSources(turn, sources);
    bindCitations(turn, sources);
    finishTurn(turn, performance.now() - started, gate);
  }catch(err){
    ans.innerHTML = errorHtml(err);
    if (tag) tag.textContent = err && err.status === 429 ? '限流' : '出错';
  }
}

// 限流是「稍后再试」，不是「坏了」：分开显示，别带 Error: 前缀
function errorHtml(err){
  const msg = (err && err.message) ? err.message : String(err);
  if (err && err.status === 429){
    return '<span class="err">⏳ ' + esc(msg) + '</span>';
  }
  return '<span class="err">请求失败：' + esc(msg.replace(/^Error:\s*/, '')) + '</span>';
}

async function runAuto(q){
  const turn = newTurn('你', q, '路由中…', 'setup');
  const tag = turn.querySelector('.tag');
  const ans = turn.querySelector('.answer');
  try{
    const d = await postJSON('/api/orchestrate', { text: q, session_id: session });
    const route = d.orchestrator || {};
    tag.className = 'tag ' + (d.kind === 'datapack' || route.agent === 'create' ? 'create' : (d.gate === 'pipeline' ? 'setup' : 'rag'));
    const agentLabel = {qa: '知识问答', pipeline: '排障 + 补知识', setup: '排障', create: '创作'}[route.agent] || route.agent || d.gate;
    tag.textContent = '路由：' + agentLabel + ' · ' + Number(route.confidence || 0).toFixed(2);
    ans.innerHTML = fmt(d.answer || '');
    const art = d.artifact || null;
    if (art && art.url){
      const box = document.createElement('div');
      box.className = 'src show';
      box.innerHTML = `<div class="item"><span class="n">zip</span><span>
        <a class="cite" href="${esc(art.url)}" download><b>${esc(art.filename)}</b></a>
        <span style="color:#5b6b7c"> · ${Math.round((art.bytes || 0) / 1024 * 10) / 10} KB · ${(art.files || []).length} 个文件</span></span></div>`;
      ans.appendChild(box);
    }
    renderSteps(turn, (d.pipeline_steps || []).map((s, i) => ({
      round: i + 1, tool: s.agent || s.step || 'step', args: s.args || {},
      ok: !s.error, summary: (s.summary || s.gate || '').slice(0, 80), ms: s.elapsed_ms || 0
    })));
    renderSources(turn, d.sources || []);
    bindCitations(turn, d.sources || []);
    finishTurn(turn, d.elapsed_ms, route.agent || d.gate);
  }catch(err){
    ans.innerHTML = errorHtml(err);
    if (tag) tag.textContent = err && err.status === 429 ? '限流' : '出错';
  }
}

// ---- 排障 ---------------------------------------------------------------
const CRASH_MAX = 400 * 1024;
let crashCheckTimer = null;

function setVerdict(state, text){
  const box = document.getElementById('crashVerdict');
  box.dataset.state = state || '';
  box.textContent = text || '';
}

async function checkCrashText(text){
  if (!text || text.length < 40){ setVerdict('', ''); return; }
  const resp = await fetch('/api/logcheck', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})
  });
  const data = await resp.json();
  if (data.is_mc){
    const kind = {crash_report: '崩溃报告', game_log: '游戏日志', stack_trace: '异常栈'}[data.kind] || '日志';
    setVerdict('ok', `✓ 已识别为 Minecraft ${kind}（置信度 ${data.confidence}）`);
  } else {
    setVerdict('bad', `✗ ${data.explain || '不像 Minecraft 日志'}`);
    document.getElementById('crashFileInfo').textContent = (data.evidence || []).join(' / ');
  }
}

function loadCrashFile(file){
  if (!file) return;
  if (file.size > CRASH_MAX){
    setVerdict('bad', `✗ 文件 ${(file.size / 1024).toFixed(0)} KB，超过 400 KB`);
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const text = String(reader.result || '');
    document.getElementById('crashInput').value = text;
    document.getElementById('crashFileInfo').textContent =
      `${file.name} · ${(file.size / 1024).toFixed(1)} KB · ${text.split('\n').length} 行`;
    checkCrashText(text);
  };
  reader.readAsText(file, 'utf-8');
}

const CRASH_SAMPLE = `---- Minecraft Crash Report ----
// Don't be sad, have a hug! <3

Time: 2026-11-15 12:00:00
Description: Initializing game

java.lang.NoSuchMethodError: 'net.minecraft.client.renderer.block.model.BlockModel net.minecraft.client.renderer.block.model.BlockModel.fromJson(net.minecraft.util.GsonHelper)'
	at net.minecraft.client.Minecraft.<init>(Minecraft.java:512)
	at net.fabricmc.loader.impl.game.minecraft.MinecraftGameProvider.launch(MinecraftGameProvider.java:480)

Minecraft Version: 1.21.1
Launcher Version: 3.4.9
Java Version: 21.0.4, Microsoft

Suspected Mods: sodium-extra
--fml.mods "sodium:0.6.0,sodium-extra:0.5.9"
`;

document.getElementById('crashSample').addEventListener('click', () => {
  const ta = document.getElementById('crashInput');
  ta.value = CRASH_SAMPLE;
  document.getElementById('crashFileInfo').textContent = '示例日志（1.21.1 + Fabric + sodium-extra）';
  checkCrashText(CRASH_SAMPLE);
});

document.getElementById('crashPick').addEventListener('click', () => document.getElementById('crashFile').click());document.getElementById('crashFile').addEventListener('change', e => loadCrashFile(e.target.files[0]));
const dropZone = document.getElementById('crashDrop');
['dragenter', 'dragover'].forEach(evt => dropZone.addEventListener(evt, e => {
  e.preventDefault(); dropZone.dataset.drag = '1';
}));
['dragleave', 'drop'].forEach(evt => dropZone.addEventListener(evt, e => {
  e.preventDefault(); dropZone.dataset.drag = '0';
}));
dropZone.addEventListener('drop', e => loadCrashFile(e.dataTransfer.files[0]));
document.getElementById('crashInput').addEventListener('input', e => {
  clearTimeout(crashCheckTimer);
  const text = e.target.value;
  crashCheckTimer = setTimeout(() => checkCrashText(text), 600);
});

async function diagnose(){
  if (busy) return;
  const report = document.getElementById('crashInput').value.trim();
  if (report.length < 50){ document.getElementById('crashInput').focus(); return; }
  busy = true;
  const go = document.getElementById('crashGo');
  go.disabled = true; go.textContent = '诊断中…';
  const turn = newTurn('崩溃日志', report.slice(0, 120) + (report.length > 120 ? ' …' : ''), '诊断中…', 'setup');
  const tag = turn.querySelector('.tag');
  const ans = turn.querySelector('.answer');
  try{
    const d = await postJSON('/api/diagnose', { report, session_id: session });
    const c = d.crash || {};
    tag.className = 'tag setup';
    tag.textContent = '崩溃排障 · 置信度 ' + Number(d.confidence || 0).toFixed(2);
    const meta = document.createElement('div');
    meta.className = 'src show';
    meta.innerHTML = `<div class="item"><span class="n">env</span><span>
      <b>${esc(c.loader || '未知加载器')} ${esc(c.version || '')}</b>
      <span style="color:#5b6b7c"> · Java ${esc(c.java_version || '?')} · ${c.mod_count || 0} 个模组</span><br>
      <span style="color:#5b6b7c">${(c.signatures || []).join(' / ')}</span></span></div>`;
    ans.innerHTML = fmt(d.answer || '（无结论）');
    turn.insertBefore(meta, ans);
    finishTurn(turn, d.elapsed_ms, 'setup');
  }catch(err){
    const data = err.data || {};
    if (data.code === 'not_minecraft_log'){
      const v = data.verdict || {};
      tag.className = 'tag low';
      tag.textContent = '不是 MC 日志 · 已拒收';
      const ev = (v.evidence || []).length ? `命中特征：${v.evidence.join(' / ')}` : '没有命中任何 Minecraft 特征';
      const neg = (v.negatives || []).length ? `；反向证据：${v.negatives.join(' / ')}` : '';
      ans.innerHTML = `<span class="err">${esc(data.error)}</span><br>
        <span style="color:#5b6b7c">${esc(ev + neg)}</span><br>
        <span style="color:#5b6b7c">排障只处理 Minecraft 的崩溃报告或 latest.log；换成真正的游戏日志再试一次。</span>`;
      setVerdict('bad', '✗ ' + (data.error || '不是 MC 日志'));
      finishTurn(turn, 0, 'setup');
      return;
    }
    ans.innerHTML = '<span class="err">诊断失败：' + esc(String(err)) + '</span>';
  }finally{
    busy = false; go.disabled = false; go.textContent = '开始诊断';
  }
}

// ---- 创作 ---------------------------------------------------------------
async function createArtifact(){
  if (busy) return;
  const text = document.getElementById('createInput').value.trim();
  if (text.length < 6){ document.getElementById('createInput').focus(); return; }
  busy = true;
  const go = document.getElementById('createGo');
  go.disabled = true; go.textContent = '生成中…';
  const turn = newTurn('创作需求', text, '生成中…', 'create');
  const tag = turn.querySelector('.tag');
  const ans = turn.querySelector('.answer');
  try{
    const d = await postJSON('/api/create', { text, session_id: session });
    tag.className = 'tag create';
    tag.textContent = '创作 · ' + (d.kind || 'artifact') + (d.repaired ? ' · 已自修' : '');
    ans.innerHTML = fmt(d.answer || '（无内容）');
    const art = d.artifact || {};
    if (art.url){
      const box = document.createElement('div');
      box.className = 'src show';
      box.innerHTML = `<div class="item"><span class="n">zip</span><span>
        <a class="cite" href="${esc(art.url)}" download><b>${esc(art.filename)}</b></a>
        <span style="color:#5b6b7c"> · ${Math.round((art.bytes || 0) / 1024 * 10) / 10} KB · ${(art.files || []).length} 个文件</span></span></div>`;
      ans.appendChild(box);
    }
    finishTurn(turn, d.elapsed_ms, 'create');
  }catch(err){
    ans.innerHTML = '<span class="err">生成失败：' + esc(String(err)) + '</span>';
  }finally{
    busy = false; go.disabled = false; go.textContent = '生成并下载';
  }
}

// ---- 绑定 ---------------------------------------------------------------
document.getElementById('tabs').addEventListener('click', e => {
  const b = e.target.closest('button[data-mode]');
  if (b) setMode(b.dataset.mode);
});
sendBtn.addEventListener('click', submit);
input.addEventListener('input', () => {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 160) + 'px';
});
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey){ e.preventDefault(); submit(); }
});
document.getElementById('crashGo').addEventListener('click', diagnose);
document.getElementById('crashClose').addEventListener('click', () => setMode('chat'));
document.getElementById('createGo').addEventListener('click', createArtifact);
document.getElementById('createClose').addEventListener('click', () => setMode('chat'));

// ---- 论坛 ---------------------------------------------------------------
const forum = { tab: 'published', files: [], meta: null };

async function loadForum(){
  try{
    const meta = await (await fetch('/api/forum/meta')).json();
    forum.meta = meta;
    const sel = document.getElementById('postCategory');
    if (!sel.options.length){
      sel.innerHTML = (meta.categories || []).map(c => `<option value="${c.key}">${esc(c.label)}</option>`).join('');
    }
    const pend = document.getElementById('pendingTab');
    const isMod = currentUser && currentUser.role === 'moderator';
    pend.style.display = isMod ? '' : 'none';
    if (!isMod && forum.tab === 'pending_admin') forum.tab = 'published';
    renderList();
  }catch(e){ /* 静默：页面其它部分还能用 */ }
}

async function renderList(){
  const box = document.getElementById('postList');
  const params = new URLSearchParams({ status: forum.tab === 'mine' ? 'published' : forum.tab, limit: '20' });
  if (forum.tab === 'mine') params.set('mine', '1');
  let data = { posts: [] };
  try{ data = await (await fetch('/api/posts?' + params)).json(); }catch(e){}
  if (data.error){ box.innerHTML = `<div class="tip">${esc(data.error)}</div>`; return; }
  const posts = data.posts || [];
  if (!posts.length){
    box.innerHTML = `<div class="tip">${forum.tab === 'pending_admin' ? '没有待确认的帖子。' : '还没有帖子，来发第一帖吧。'}</div>`;
    return;
  }
  box.innerHTML = '';
  posts.forEach(p => box.appendChild(postCard(p)));
  // ?comments=<post_id>（放 search 或 #forum?comments= 都行）：把那条的评论区展开
  const hashQuery = location.hash.includes('?') ? location.hash.split('?')[1] : '';
  const wantComments = new URLSearchParams(location.search).get('comments')
    || new URLSearchParams(hashQuery).get('comments');
  if (wantComments){
    const card = box.querySelector(`[data-post="${wantComments}"]`);
    const btn = card && card.querySelector('button[data-react="comment"]');
    if (btn) btn.click();
  }
}

function postCard(p){
  const el = document.createElement('article');
  el.className = 'postcard';
  el.dataset.post = p.id;
  const isMod = currentUser && currentUser.role === 'moderator';
  const when = fmtTime(p.published_at || p.created_at);
  const media = p.media || [];
  const canSeeMedia = media.length;
  el.innerHTML = `
    <h3>${esc(p.title)}</h3>
    <div class="postmeta">
      <span class="badge ${p.status}">${esc(p.status_label)}</span>
      <span>${esc(p.category_label)}</span>
      ${p.author ? `<span class="authorline">${avatarHtml(p.author, 20)}${esc(p.author.display_name || p.author.username)}</span>` : ''}
      <span>${when}</span>
      ${p.media_count ? `<span>${p.media_count} 个附件</span>` : ''}
      ${p.needs_image_review ? '<span class="badge watch">含图待人工看图</span>' : ''}
    </div>
    <div class="postbody">${fmt(p.body || '')}</div>
    ${canSeeMedia ? `<div class="media-grid">${media.map(mediaHtml).join('')}</div>` : ''}
    ${p.reject_reason ? `<div class="reviewnote">退回理由：${esc(p.reject_reason)}</div>` : ''}
    ${p.review ? `<div class="reviewnote">机器审核：${esc(p.review.reason || '')}（相关度 ${(p.review.topic_score ?? 0).toFixed(2)}，风险 ${(p.review.risk ?? 0).toFixed(2)}）</div>` : ''}
    ${isMod && (p.status === 'pending_admin' || p.status === 'rejected' || p.status === 'reviewing')
      ? `<div class="modrow">
           <button class="go" data-act="publish" data-id="${p.id}">确认发布</button>
           <button class="ghost" data-act="reject" data-id="${p.id}">退回</button>
         </div>` : ''}
    ${p.status === 'published' ? `
    <div class="actions">
      <button class="react" data-react="like" aria-pressed="${p.liked ? 'true' : 'false'}">
        ${ICON.like}<span>${p.likes || 0}</span>
      </button>
      <button class="react" data-react="favorite" aria-pressed="${p.favorited ? 'true' : 'false'}">
        ${ICON.star}<span>${p.favorites || 0}</span>
      </button>
      <button class="react" data-react="comment">${ICON.chat}<span>${p.comments || 0}</span> 条评论</button>
    </div>
    <div class="commentbox" data-open="0">
      <div class="commentlist">${(p.comments_list || []).map(commentHtml).join('') || '<div class="muted small">还没有评论</div>'}</div>
      <div class="comment-form">
        <textarea placeholder="说点什么…（≤600 字）" maxlength="600"></textarea>
        <button class="go" data-act="send">发送</button>
      </div>
    </div>` : ''}`;
  el.querySelectorAll('button[data-act]').forEach(b => {
    if (b.dataset.act === 'send'){
      b.addEventListener('click', () => sendComment(el, p.id));
      return;
    }
    b.addEventListener('click', () => moderatePost(p.id, b.dataset.act));
  });
  el.querySelectorAll('button[data-react]').forEach(b => {
    b.addEventListener('click', () => react(el, p.id, b));
  });
  if (p.status === 'published' && !p._commentsLoaded) loadComments(el, p.id);
  return el;
}

const ICON = {
  like: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M7 10v11H4V10zM7 10l4-7a2 2 0 0 1 2 2v4h5a2 2 0 0 1 2 2l-2 7a2 2 0 0 1-2 2H7"/></svg>',
  star: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3l3 6 6 .9-4.5 4.3 1 6-5.5-3-5.5 3 1-6L3 9.9 9 9z"/></svg>',
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a8 8 0 0 1-8 8H7l-4 3V12a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8z"/></svg>',
};

function commentHtml(c){
  return `<div class="comment">
    <div class="meta">${avatarHtml(c.author || {}, 18)}
      <b>${esc((c.author && (c.author.display_name || c.author.username)) || '匿名')}</b>
      <span>${fmtTime(c.created_at)}</span></div>
    <div>${esc(c.body).replace(/\n/g, '<br>')}</div>
  </div>`;
}

async function loadComments(card, postId){
  try{
    const resp = await fetch(`/api/posts/${postId}/comments`);
    const data = await resp.json();
    const list = card.querySelector('.commentlist');
    if (!list) return;
    const items = data.comments || [];
    list.innerHTML = items.length ? items.map(commentHtml).join('') : '<div class="muted small">还没有评论</div>';
    card.dataset.commentsLoaded = '1';
  }catch(e){ /* 静默 */ }
}

async function react(card, postId, btn){
  const kind = btn.dataset.react;
  if (kind === 'comment'){
    const box = card.querySelector('.commentbox');
    box.dataset.open = box.dataset.open === '1' ? '0' : '1';
    if (box.dataset.open === '1'){
      await loadComments(card, postId);
      box.querySelector('textarea').focus();
    }
    return;
  }
  if (!currentUser){
    openAuth('login');
    return;
  }
  const resp = await fetch(`/api/posts/${postId}/${kind}`, {method: 'POST', headers: authHeaders()});
  if (!resp.ok){
    const err = await resp.json().catch(() => ({}));
    toast(err.error || '操作失败');
    return;
  }
  const data = await resp.json();
  const on = kind === 'like' ? data.liked : data.favorited;
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  btn.querySelector('span').textContent = data.count;
}

async function sendComment(card, postId){
  if (!currentUser){ openAuth('login'); return; }
  const ta = card.querySelector('.comment-form textarea');
  const text = (ta.value || '').trim();
  if (!text){ toast('评论不能为空'); return; }
  const resp = await fetch(`/api/posts/${postId}/comments`, {
    method: 'POST', headers: authHeaders(), body: JSON.stringify({body: text})});
  if (!resp.ok){
    const err = await resp.json().catch(() => ({}));
    toast(err.error || '评论失败');
    return;
  }
  ta.value = '';
  await loadComments(card, postId);
  const btn = card.querySelector('button[data-react="comment"] span');
  if (btn) btn.textContent = String(Number(btn.textContent || 0) + 1);
}

function mediaHtml(m){
  if (m.kind === 'image'){
    return `<a href="${m.url}" target="_blank" rel="noopener"><img src="${m.url}" alt="${esc(m.filename)}" loading="lazy"></a>`;
  }
  const size = fmtBytes(m.bytes);
  return `<a class="doc" href="${m.url}" target="_blank" rel="noopener">📄 ${esc(m.filename)} · ${size}</a>`;
}

function fmtBytes(n){
  if (!n) return '空';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1024 / 1024).toFixed(2) + ' MB';
}

function fmtTime(ts){
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

async function moderatePost(id, action){
  let reason = '';
  if (action === 'reject'){
    reason = prompt('退回理由（作者能看到）：', '与 Minecraft 无关') || '';
    if (reason === null) return;
  }
  const resp = await fetch(`/api/posts/${id}/moderate`, {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({action, reason}),
  });
  const data = await resp.json();
  if (!resp.ok){ alert(data.error || '操作失败'); return; }
  renderList();
}

// 附件选择
document.getElementById('postFiles').addEventListener('change', e => {
  const picked = Array.from(e.target.files || []);
  forum.files = forum.files.concat(picked).slice(0, 8);
  e.target.value = '';
  renderFileList();
});

function renderFileList(){
  const box = document.getElementById('fileList');
  box.innerHTML = '';
  forum.files.forEach((f, i) => {
    const chip = document.createElement('div');
    chip.className = 'filechip';
    const isImg = /\.(png|jpe?g|webp|gif)$/i.test(f.name);
    const kb = (f.size / 1024).toFixed(0);
    chip.innerHTML = `${isImg ? `<img src="${URL.createObjectURL(f)}" alt="">` : '📄'}
      <span><b>${esc(f.name)}</b><br>${kb} KB</span>
      <button class="del" title="移除">×</button>`;
    chip.querySelector('.del').addEventListener('click', () => { forum.files.splice(i, 1); renderFileList(); });
    box.appendChild(chip);
  });
}

async function uploadFile(file){
  const resp = await fetch('/api/media', {
    method: 'POST',
    headers: {'Content-Type': file.type || 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name)},
    body: file,
  });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || '上传失败');
  return data.media;
}

async function submitPost(){
  const btn = document.getElementById('postSubmit');
  const hint = document.getElementById('postHint');
  const box = document.getElementById('reviewBox');
  const title = document.getElementById('postTitle').value.trim();
  const body = document.getElementById('postBody').value.trim();
  if (!currentUser){ openAuth('login'); return; }
  if (!title || !body){ alert('标题和正文都要填'); return; }
  btn.disabled = true; btn.textContent = '上传附件…';
  try{
    const ids = [];
    for (const f of forum.files){
      const media = await uploadFile(f);
      ids.push(media.id);
    }
    btn.textContent = '审核中…';
    const resp = await fetch('/api/posts', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({title, body, category: document.getElementById('postCategory').value, media_ids: ids}),
    });
    const data = await resp.json();
    if (!resp.ok){ throw new Error(data.error || '提交失败'); }
    const review = data.review || {};
    const rejected = (data.post || {}).status === 'rejected';
    box.style.display = 'block';
    box.className = 'reviewbox ' + (rejected ? 'bad' : 'ok');
    box.innerHTML = `<b>${rejected ? '被退回' : '机器审核通过，等待管理员确认'}</b>
      <div>${esc(review.reason || '')}</div>
      <div class="kv">
        <span>相关：${review.on_topic ? '是' : '否'}（${(review.topic_score ?? 0).toFixed(2)}）</span>
        <span>风险：${(review.risk ?? 0).toFixed(2)}</span>
        <span>违规项：${(review.violations || []).length}</span>
        <span>耗时：${review.elapsed_ms || 0} ms</span>
      </div>`;
    if (!rejected){
      document.getElementById('postTitle').value = '';
      document.getElementById('postBody').value = '';
      forum.files = []; renderFileList();
    }
    if (currentUser && currentUser.role === 'moderator'){ renderList(); }
  }catch(e){
    box.style.display = 'block';
    box.className = 'reviewbox bad';
    box.textContent = e.message || String(e);
  }finally{
    btn.disabled = false; btn.textContent = '提交审核';
    hint.textContent = '提交后先由审核 agent 判断「是否与 Minecraft 相关 / 有无违规」，通过后再由管理员确认发布。';
  }
}

document.getElementById('postSubmit').addEventListener('click', submitPost);
document.getElementById('forumTabs').addEventListener('click', e => {
  const b = e.target.closest('button[data-tab]');
  if (!b) return;
  forum.tab = b.dataset.tab;
  document.querySelectorAll('#forumTabs button').forEach(x => x.setAttribute('aria-selected', x === b ? 'true' : 'false'));
  renderList();
});

// 分享/截图：?q= 问一句、?create= 生成一次、#auto / #crash / #create / #forum 直接进对应模式
const params = new URLSearchParams(location.search);
const autoQ = params.get('q');
const autoCreate = params.get('create');
const hashKey = location.hash.split('?')[0];
let initial = ({'#auto':'auto', '#tools':'auto', '#crash':'crash', '#create':'create', '#forum':'forum'})[hashKey]
  || (autoCreate ? 'create' : 'chat');
setMode(initial);
if (autoQ){ input.value = autoQ; setTimeout(submit, 80); }
if (autoCreate){ document.getElementById('createInput').value = autoCreate; setTimeout(createArtifact, 120); }

// ---- 浮窗（农历 / 公告）------------------------------------------------
const noticeBox = document.getElementById('notice');
const noticeBody = document.getElementById('noticeBody');
const noticeTitle = document.getElementById('noticeTitle');
const noticeMini = document.getElementById('noticeMini');

function noticeKey(kind){ return `mcrag_notice_${kind}`; }

function noticeHiddenToday(){
  const data = JSON.parse(localStorage.getItem(noticeKey('state')) || '{}');
  return data.hidden === new Date().toISOString().slice(0, 10);
}

function setNoticeState(state){  // expand / pill / off
  localStorage.setItem(noticeKey('state'), JSON.stringify({state, hidden: ''}));
  noticeBox.dataset.state = state;
  noticeBox.classList.toggle('pill', state !== 'expand');
  if (state === 'off') noticeBox.dataset.on = '0';
}

function renderNotice(data){
  if (!data || data.mode === 'off' || noticeHiddenToday()){ noticeBox.dataset.on = '0'; return; }
  noticeBox.dataset.on = '1';
  if (data.mode === 'text'){
    noticeTitle.textContent = data.title || '站点公告';
    noticeBody.innerHTML = `<div class="tx">${esc(data.text || '').replace(/\n/g, '<br>')}</div>
      ${data.link ? `<a class="lk" href="${esc(data.link)}" target="_blank" rel="noopener">${esc(data.link_text || '查看详情')} →</a>` : ''}`;
    noticeMini.textContent = data.title || '站点公告';
  } else {
    const a = data.almanac || {};
    noticeTitle.textContent = '今日农历';
    if (!a.available){
      noticeBody.innerHTML = `<div class="sub">农历暂时算不出来：${esc(a.note || '')}</div>`;
      noticeMini.textContent = '农历不可用';
      return;
    }
    noticeBody.innerHTML = `
      <div class="lunar">${esc(a.lunar_date)}</div>
      <div class="sub">${esc(a.ganzhi_year)}年 · 生肖${esc(a.zodiac)} · 星期${esc(a.weekday)}<br>
        ${esc(a.ganzhi_day)}日 · ${esc(a.officer)}日</div>
      <div class="row yi"><span class="k">宜</span><span class="v">${(a.yi || []).map(esc).join(' · ')}</span></div>
      <div class="row ji"><span class="k">忌</span><span class="v">${(a.ji || []).map(esc).join(' · ')}</span></div>
      <div class="note">${esc(a.note || '')}</div>`;
    noticeMini.textContent = `${a.lunar_date} · ${a.officer}日`;
  }
  const saved = JSON.parse(localStorage.getItem(noticeKey('state')) || '{}');
  const state = saved.state || (window.innerWidth < 1180 ? 'pill' : 'expand');
  noticeBox.dataset.state = state;
  noticeBox.classList.toggle('pill', state !== 'expand');
}

async function loadNotice(){
  try{
    const resp = await fetch('/api/notice');
    renderNotice(await resp.json());
  }catch(e){ noticeBox.dataset.on = '0'; }
}

document.getElementById('noticeFold').addEventListener('click', () => setNoticeState('pill'));
noticeMini.addEventListener('click', () => setNoticeState('expand'));
document.getElementById('noticeClose').addEventListener('click', () => {
  const today = new Date().toISOString().slice(0, 10);
  localStorage.setItem(noticeKey('state'), JSON.stringify({state: 'pill', hidden: today}));
  noticeBox.dataset.on = '0';
});

// ---- 账号交互 -----------------------------------------------------------
document.getElementById('authSeg').addEventListener('click', e => {
  const b = e.target.closest('button[data-tab]');
  if (b) openAuth(b.dataset.tab);
});
document.getElementById('authGo').addEventListener('click', submitAuth);
document.getElementById('authCancel').addEventListener('click', closeAuth);
document.getElementById('authPass').addEventListener('keydown', e => { if (e.key === 'Enter') submitAuth(); });
document.getElementById('authUser').addEventListener('keydown', e => { if (e.key === 'Enter') document.getElementById('authPass').focus(); });
document.getElementById('authModal').addEventListener('click', e => { if (e.target.id === 'authModal') closeAuth(); });
document.getElementById('adminClose').addEventListener('click', () => { document.getElementById('adminModal').dataset.open = '0'; });
document.getElementById('adminRefresh').addEventListener('click', loadAdminUsers);
document.getElementById('noticeSave').addEventListener('click', saveNotice);
document.getElementById('adminModal').addEventListener('click', e => {
  if (e.target.id === 'adminModal') document.getElementById('adminModal').dataset.open = '0';
});
renderUser();
loadNotice();
document.getElementById('gateLogin').addEventListener('click', () => gateSubmit(false));
document.getElementById('gateRegister').addEventListener('click', () => gateSubmit(true));
document.getElementById('gatePass').addEventListener('keydown', e => { if (e.key === 'Enter') gateSubmit(false); });
document.getElementById('gateUser').addEventListener('keydown', e => { if (e.key === 'Enter') document.getElementById('gatePass').focus(); });
// 会话列表要在 loadMe 之后：匿名用户靠 Set-Cookie 认人，先拿到 Cookie 再登记会话
loadMe().then(bootGate).then(ok => { if (ok) loadSessions(); });
if (params.get('login') === '1') setTimeout(() => openAuth('login'), 120);
if (params.get('register') === '1') setTimeout(() => openAuth('register'), 120);
if (params.get('admin') === '1') setTimeout(() => { if (currentUser && currentUser.role === 'moderator') openAdmin(); }, 500);
if (params.get('avatars') === '1' && currentUser) setTimeout(openAvatars, 500);
if (params.get('sample') === 'crash') setTimeout(() => document.getElementById('crashSample').click(), 400);
if (params.get('sessions') === '1') setTimeout(() => {
  sessbar.dataset.open = '1';
  loadSessions();
  // 带 ?q= 时等回答落地再张开，截图/演示能看到轮数
}, params.get('q') ? 12000 : 700);

// ---- 健康状态 -----------------------------------------------------------
async function pollHealth(){
  try{
    const resp = await fetch('/api/health');
    const h = await resp.json();
    const svc = h.services || {};
    document.querySelectorAll('#dots .dot').forEach(d => {
      const k = d.dataset.k;
      d.classList.toggle('off', !svc[k]);
    });
  }catch(e){
    document.querySelectorAll('#dots .dot').forEach(d => d.classList.add('off'));
  }
}
pollHealth();
setInterval(pollHealth, 30000);
</script>
</body>
</html>
"""


