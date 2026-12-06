"""Shared look and feel: design tokens (light + dark), components and the page shell used by every screen.

Style: minimal / Swiss, calm blue, status-first. System font stack (no external requests, fast through a tunnel).
Contrast: text pairs >= 4.5:1 in both themes; focus rings always visible; targets >= 44px; reduced-motion respected.
"""
from __future__ import annotations

import html
import re

from flask import g, has_request_context, request

E = html.escape

CSS = """
:root{
  --bg:#f4f7fb;--surface:#fff;--surface-2:#eef3f9;--text:#0f172a;--muted:#475569;--border:#d3dde9;
  --primary:#0369a1;--on-primary:#fff;--primary-soft:#e0f2fe;--on-primary-soft:#075985;
  --success:#15803d;--success-soft:#dcfce7;--warn:#92400e;--warn-soft:#fef3c7;--danger:#b91c1c;--danger-soft:#fee2e2;
  --shadow:0 1px 2px rgba(15,23,42,.06),0 1px 8px rgba(15,23,42,.04);--ring:#0369a1;
  --r:10px;--s1:4px;--s2:8px;--s3:12px;--s4:16px;--s5:24px;--s6:32px;
  --font:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){
  --bg:#0b1220;--surface:#111a2b;--surface-2:#16213a;--text:#e6edf7;--muted:#a3b3c9;--border:#26354f;
  --primary:#38bdf8;--on-primary:#04283a;--primary-soft:#0c2a42;--on-primary-soft:#bae6fd;
  --success:#4ade80;--success-soft:#0f2e1c;--warn:#fcd34d;--warn-soft:#33270a;--danger:#f87171;--danger-soft:#3a1517;
  --shadow:0 1px 2px rgba(0,0,0,.5);--ring:#7dd3fc}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 var(--font)}
a{color:var(--primary);text-underline-offset:2px}
a:hover{text-decoration-thickness:2px}
:focus-visible{outline:3px solid var(--ring);outline-offset:2px;border-radius:6px}
.skip{position:absolute;left:-999px;top:8px;background:var(--surface);color:var(--text);padding:8px 12px;border-radius:8px;z-index:100}
.skip:focus{left:8px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.wrap{max-width:1100px;margin:0 auto;padding:var(--s5) var(--s4) 64px}
.wrap.wide{max-width:1400px}
h1{font-size:1.65rem;line-height:1.2;margin:0 0 var(--s1);letter-spacing:-.01em}
h2{font-size:1.1rem;margin:var(--s6) 0 var(--s3);display:flex;align-items:center;gap:var(--s2)}
h3{font-size:1rem;margin:0 0 var(--s2)}
.sub,.muted{color:var(--muted)}.sub{margin:0 0 var(--s4)}.sm{font-size:.85rem}
.count{font-weight:600;font-size:.8rem;background:var(--surface-2);color:var(--muted);border-radius:99px;padding:1px 9px}
/* top bar */
.top{background:var(--surface);border-bottom:1px solid var(--border);position:sticky;top:0;z-index:20}
.top .in{max-width:1400px;margin:0 auto;padding:0 var(--s4);display:flex;align-items:center;gap:var(--s2);min-height:56px;flex-wrap:wrap}
.brand{font-weight:700;color:var(--text);text-decoration:none;display:flex;align-items:center;gap:8px;margin-right:var(--s3);min-height:44px}
.brand svg{color:var(--primary)}
.top a.nl{color:var(--muted);text-decoration:none;padding:0 var(--s3);min-height:44px;display:inline-flex;align-items:center;
  border-bottom:3px solid transparent;font-weight:500}
.top a.nl:hover{color:var(--text)}
.top a.nl[aria-current=page]{color:var(--text);border-bottom-color:var(--primary);font-weight:600}
.top .who{margin-left:auto;display:flex;align-items:center;gap:var(--s3);color:var(--muted);font-size:.9rem}
/* cards, stats */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:var(--s4) var(--s5);box-shadow:var(--shadow);margin:0 0 var(--s4)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:var(--s3);margin:var(--s4) 0}
.stat{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:var(--s3) var(--s4);box-shadow:var(--shadow)}
.stat b{display:block;font-size:1.8rem;line-height:1.1;font-variant-numeric:tabular-nums}.stat span{color:var(--muted);font-size:.85rem}
.head{display:flex;gap:var(--s4);align-items:flex-start;justify-content:space-between;flex-wrap:wrap}
/* buttons */
button,.btn{font:inherit;font-weight:600;min-height:44px;padding:0 var(--s4);border-radius:8px;border:1px solid var(--primary);background:var(--primary);
  color:var(--on-primary);cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:8px;text-decoration:none;
  transition:background-color .15s,border-color .15s,opacity .15s}
button:hover,.btn:hover{filter:brightness(1.08)}
button:active{filter:brightness(.95)}
button.sec,.btn.sec{background:var(--surface);color:var(--primary)}
button.sec:hover,.btn.sec:hover{background:var(--primary-soft);filter:none}
button.red{background:var(--surface);color:var(--danger);border-color:var(--danger)}
button.red:hover{background:var(--danger-soft);filter:none}
button:disabled{opacity:.5;cursor:not-allowed;filter:none}
button[aria-busy=true]{cursor:progress}
.row{display:flex;gap:var(--s2);flex-wrap:wrap;align-items:center;margin:var(--s3) 0}
/* forms */
label{display:block;margin:var(--s3) 0 var(--s1);font-weight:600;font-size:.9rem}
input,textarea,select{width:100%;font:inherit;color:var(--text);background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:10px 12px;min-height:44px}
input[type=file]{padding:8px}textarea{min-height:92px;resize:vertical}
input:hover,textarea:hover,select:hover{border-color:var(--muted)}
.hint{color:var(--muted);font-size:.85rem;margin:var(--s1) 0 0}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:0 var(--s4)}
.split{display:grid;grid-template-columns:minmax(300px,1fr) minmax(420px,1.5fr);gap:var(--s4);align-items:start}
@media(max-width:860px){.grid,.split{grid-template-columns:1fr}.top .who{margin-left:0;width:100%}}
/* tables */
.tablewrap{overflow-x:auto;background:var(--surface);border:1px solid var(--border);border-radius:var(--r);box-shadow:var(--shadow)}
table{border-collapse:collapse;width:100%;min-width:560px}
th{font-size:.78rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);text-align:left;padding:var(--s3) var(--s4);background:var(--surface-2);white-space:nowrap}
td{padding:var(--s3) var(--s4);border-top:1px solid var(--border);vertical-align:middle}
tbody tr:hover{background:var(--surface-2)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
td a.title{font-weight:600;color:var(--text);text-decoration:none}td a.title:hover{color:var(--primary);text-decoration:underline}
/* badges: always colour + text */
.badge{display:inline-flex;align-items:center;gap:6px;border-radius:99px;padding:2px 10px;font-size:.8rem;font-weight:600;white-space:nowrap;
  background:var(--surface-2);color:var(--text);font-variant-numeric:tabular-nums}
.badge.good{background:var(--success-soft);color:var(--success)}.badge.mid{background:var(--primary-soft);color:var(--on-primary-soft)}
.badge.warn{background:var(--warn-soft);color:var(--warn)}.badge.bad{background:var(--danger-soft);color:var(--danger)}
.pill{display:inline-block;padding:2px 10px;border-radius:99px;background:var(--surface-2);font-size:.82rem;margin:0 var(--s1) var(--s1) 0}
.pill.good{background:var(--success-soft);color:var(--success)}.pill.bad{background:var(--danger-soft);color:var(--danger)}
.notice{background:var(--warn-soft);color:var(--warn);border-radius:8px;padding:var(--s3) var(--s4);margin:var(--s3) 0}
.notice a{color:inherit;font-weight:600}
.empty{text-align:center;padding:var(--s6) var(--s4);background:var(--surface);border:1px dashed var(--border);border-radius:var(--r)}
.empty svg{color:var(--muted);margin-bottom:var(--s2)}.empty p{margin:var(--s1) auto var(--s3);max-width:46ch;color:var(--muted)}
#msg,.msg{min-height:1.5em;font-weight:600;margin:var(--s2) 0}
.ok{color:var(--success)}.err{color:var(--danger)}
/* steps */
.steps{display:flex;gap:var(--s2);list-style:none;margin:var(--s3) 0 var(--s4);padding:0;flex-wrap:wrap}
.steps li{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:.9rem}
.steps li::before{content:attr(data-n);display:inline-grid;place-items:center;width:26px;height:26px;border-radius:50%;border:2px solid var(--border);font-weight:700;font-size:.8rem}
.steps li[aria-current=step]{color:var(--text);font-weight:600}.steps li[aria-current=step]::before{border-color:var(--primary);background:var(--primary);color:var(--on-primary)}
.steps li.done::before{content:"\\2713";border-color:var(--success);color:var(--success)}
.steps li+li::after{content:"";display:none}
/* job page */
.jd{max-height:420px;overflow:auto;white-space:pre-wrap;font-size:.92rem}
.tabs{display:flex;gap:var(--s1);border-bottom:1px solid var(--border);margin:var(--s3) 0}
.tabs button{border-radius:8px 8px 0 0;border:1px solid transparent;background:transparent;color:var(--muted);min-height:44px}
.tabs button[aria-selected=true]{background:var(--surface);color:var(--text);border-color:var(--border);border-bottom-color:var(--surface);margin-bottom:-1px}
.hide{display:none}
.role{margin-top:var(--s3)}li.reworded{background:var(--warn-soft);border-radius:4px}
code,pre{font-family:var(--mono);font-size:.85em}pre{white-space:pre-wrap;word-break:break-all}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important;scroll-behavior:auto!important}}
"""

JS = """const $=s=>document.querySelector(s);
function say(m,bad){const s=$('#msg');if(!s)return;s.textContent=m;s.className=bad?'err':'ok'}
function busy(on,btn){document.querySelectorAll('button').forEach(b=>{b.disabled=on});if(btn)btn.setAttribute('aria-busy',on)}
async function api(path,body,form){const o={method:'POST',headers:{'X-Requested-With':'jobagent'}};
 if(form){o.body=form}else{o.headers['Content-Type']='application/json';o.body=JSON.stringify(body||{})}
 const r=await fetch(path,o);const j=await r.json().catch(()=>({error:'Unexpected response from the server'}));
 if(!r.ok)throw new Error(j.error||r.statusText);return j}
async function go(label,fn){busy(true);say(label+'...');try{const j=await fn();say('Done.');return j}catch(e){say(e.message,true)}finally{busy(false)}}"""

ICONS = {  # Lucide-style line icons (stroke 2, 24px grid)
    "logo": '<path d="M4 7h16M4 12h10M4 17h7"/><circle cx="18" cy="16" r="3"/><path d="m20.2 18.2 1.8 1.8"/>',
    "inbox": '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
}


def icon(name: str, size: int = 20) -> str:
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">{ICONS[name]}</svg>')


def nav_html() -> str:
    u = g.get("user") if has_request_context() else None
    path = request.path if has_request_context() else "/"

    def link(href, label, match=None):
        cur = ' aria-current="page"' if (path == href or (match and path.startswith(match))) else ""
        return f'<a class="nl" href="{href}"{cur}>{label}</a>'
    links = [link("/", "Queue", "/job/")]
    who = ""
    if u:
        if u["role"] != "reviewer":
            links.append(link("/settings", "Settings"))
        if u["role"] == "admin":
            links.append(link("/admin/users", "Users"))
        links.append(link("/account", "Account"))
        name = E(u["username"]) + (f' <span class="sm">(reviewing {E(u["owner"])})</span>' if u["role"] == "reviewer" else "")
        who = (f'<div class="who"><span>{name}</span><button class="sec" type="button" '
               "onclick=\"fetch('/logout',{method:'POST',headers:{'X-Requested-With':'jobagent'}}).then(()=>location='/login')\">"
               "Log out</button></div>")
    return (f'<header class="top"><div class="in"><a class="brand" href="/">{icon("logo", 22)}Job Copilot</a>'
            f'<nav aria-label="Main" style="display:flex;flex-wrap:wrap">{"".join(links)}</nav>{who}</div></header>')


def page(title: str, body: str, *, script: str = "", wide: bool = False, nav: bool = True) -> str:
    # one bare <script> tag whose body starts on its own line with `const` (tests rely on this shape)
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="light dark"><title>{E(title)} - Job Copilot</title><style>{CSS}</style>'
            f'<a class="skip" href="#main">Skip to content</a>{nav_html() if nav else ""}'
            f'<main id="main" class="wrap{" wide" if wide else ""}">{body}</main><script>\n{JS}\n{script}</script></html>')


def score_badge(score) -> str:
    """Number plus a word, so meaning never depends on colour alone."""
    if score is None:
        return '<span class="badge">not scored</span>'
    s = int(score)
    cls, word = ("good", "Strong") if s >= 85 else ("mid", "Good") if s >= 70 else ("warn", "Fair") if s >= 50 else ("bad", "Weak")
    return f'<span class="badge {cls}"><span>{s}</span><span>{word}</span></span>'


STATUS_CLASS = {"approved": "good", "submitted": "mid", "acknowledged": "mid", "assessment": "warn", "interview": "good",
                "offer": "good", "rejected": "bad", "ghosted": "bad", "prepared": "", "applied": "mid", "skipped": ""}


def status_badge(status: str) -> str:
    return f'<span class="badge {STATUS_CLASS.get(status, "")}">{E(status or "")}</span>'


def table(caption: str, cols: list[tuple[str, str]], rows: list[list[str]], empty_html: str = "") -> str:
    """cols: (header, class). rows: already-escaped cell html. Wrapped for horizontal scroll on small screens."""
    if not rows:
        return empty_html
    head = "".join(f'<th scope="col" class="{c}">{E(h)}</th>' for h, c in cols)
    body = "".join("<tr>" + "".join(f'<td class="{cols[i][1]}">{cell}</td>' for i, cell in enumerate(r)) + "</tr>" for r in rows)
    return (f'<div class="tablewrap" role="region" aria-label="{E(caption)}" tabindex="0"><table><caption class="sr">{E(caption)}</caption>'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def empty_state(icon_name: str, title: str, text: str, action_html: str = "") -> str:
    return f'<div class="empty">{icon(icon_name, 36)}<h3>{E(title)}</h3><p>{text}</p>{action_html}</div>'


def strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)
