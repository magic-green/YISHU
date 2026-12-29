"""把书稿 Markdown 渲染成一个能直接看的网页（目录可跳转、手机电脑都合适）。

为什么单独一个模块、不用现成的 markdown 库：
  ① 书稿只有「标题 / 段落 / 分隔线 / 少量 **加粗**」这四种东西，自己转比引依赖稳；
  ② 目录必须和后端 build_outline 同口径（都按 #~#### 标题），否则手机上看到的
     和网页上看到的又对不上——2026-12-06 那次「目录里 47 后面又是 49 出生」就是
     两边各算一套造成的；
  ③ 交付物是一个**自包含单文件**：不拉任何外部 CSS/JS/字体，发给手机、塞进
     任意静态文件服务器都能直接打开。

对外只暴露两个函数：
  render_html(title=..., subtitle=..., content=...) -> str
  save_html(path, ...) -> str
"""

from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .compose import build_outline

# 手写目录块：「**目录**」那一行起，到紧随其后的第一条 --- 为止，整块丢掉。
# 网页自己有可点的目录，书上再留一份手打的，只会让人觉得「重复」。
_TOC_START_RE = re.compile(r"^\s*(?:\*\*)?目录(?:\*\*)?\s*$")
_RULE_RE = re.compile(r"^\s*-{3,}\s*$")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def _inline(s: str) -> str:
    """行内只处理 **加粗**，其余原样转义。"""
    out: List[str] = []
    pos = 0
    for m in _BOLD_RE.finditer(s):
        out.append(_esc(s[pos:m.start()]))
        out.append(f"<strong>{_esc(m.group(1))}</strong>")
        pos = m.end()
    out.append(_esc(s[pos:]))
    return "".join(out)


def _strip_hand_toc(lines: List[str]) -> List[str]:
    """去掉书稿自带的「**目录** + ·小节」块（只动第一个二级标题之前的那一段）。"""
    first_h2 = next((i for i, l in enumerate(lines) if l.lstrip().startswith("## ")), len(lines))
    start = None
    for i in range(first_h2):
        if _TOC_START_RE.match(lines[i].strip().lstrip("#").strip()):
            start = i
            break
    if start is None:
        return lines
    end = None
    for j in range(start + 1, first_h2):
        if _RULE_RE.match(lines[j]):
            end = j
            break
    if end is None:
        return lines
    return lines[:start] + lines[end + 1:]


def _slug(i: int) -> str:
    return f"sec{i}"


def build_page(
    title: str,
    content: str,
    subtitle: str = "",
    meta: str = "",
) -> str:
    """把正文切成 html 片段，同时拿到 toc（章/节两级）。"""
    lines = _strip_hand_toc((content or "").splitlines())
    toc: List[Dict[str, Any]] = []
    body: List[str] = []
    buf: List[str] = []
    idx = 0
    book_title = title

    def flush() -> None:
        if not buf:
            return
        text = "".join(x.strip() for x in buf).strip()
        buf.clear()
        if text:
            body.append(f"<p>{_inline(text)}</p>")

    for raw in lines:
        line = raw.rstrip()
        s = line.strip()
        if not s:
            flush()
            continue
        m = re.match(r"^(#{1,4})[ \t]+(.+)$", s)
        if m:
            flush()
            level, text = len(m.group(1)), m.group(2).strip()
            if level == 1:
                if not book_title:
                    book_title = text
                continue
            idx += 1
            sid = _slug(idx)
            if level == 2:
                body.append(f'<h2 id="{sid}">{_inline(text)}</h2>')
                toc.append({"id": sid, "title": text, "level": 2, "num": idx})
            elif level == 3:
                body.append(f'<h3 id="{sid}">{_inline(text)}</h3>')
                toc.append({"id": sid, "title": text, "level": 3, "num": idx})
            else:
                body.append(f'<h4 id="{sid}">{_inline(text)}</h4>')
                toc.append({"id": sid, "title": text, "level": 4, "num": idx})
            continue
        if _RULE_RE.match(s):
            flush()
            body.append('<hr class="sep">')
            continue
        if s.startswith("·") or s.startswith("•"):
            flush()
            body.append(f'<p class="bullet">{_inline(s)}</p>')
            continue
        buf.append(s)

    flush()
    return _page(book_title or title, subtitle, meta, toc, "\n".join(body))


def _page(title: str, subtitle: str, meta: str, toc: List[Dict[str, Any]], body: str) -> str:
    toc_html: List[str] = []
    for it in toc:
        cls = "toc-ch" if it["level"] == 2 else ("toc-pt" if it["level"] == 3 else "toc-sub")
        toc_html.append(
            f'<a class="{cls}" href="#{it["id"]}" data-id="{it["id"]}">'
            f'<span class="toc-t">{_esc(it["title"])}</span></a>'
        )
    toc_str = "\n".join(toc_html) or '<p class="toc-empty">这一版还没有分节标题</p>'
    sub = f'<p class="sub">{_esc(subtitle)}</p>' if subtitle else ""
    meta_p = f'<p class="meta">{_esc(meta)}</p>' if meta else ""
    return _TEMPLATE.format(
        title=_esc(title), sub=sub, meta=meta_p, toc=toc_str, body=body,
    )


_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#EDE0C4">
<title>{title}</title>
<style>
:root{{
  --paper:#EDE0C4; --paper2:#F8F0DB; --paper3:#F2E6CB;
  --ink:#3B2E1B; --ink2:#6E5B3E; --ink3:#9A8663;
  --line:#D6C29A; --accent:#9A6B2F; --accent2:#6E4A1E;
  --shadow:0 1px 2px rgba(90,66,30,.08),0 8px 24px rgba(90,66,30,.06);
  --fs:19px;
}}
@media (prefers-color-scheme:dark){{
  :root{{
    --paper:#17140F; --paper2:#211C14; --paper3:#2A231A;
    --ink:#E7DCC4; --ink2:#C9B995; --ink3:#9C8C6E;
    --line:#3A3126; --accent:#D6A45E; --accent2:#E7C48B;
    --shadow:0 1px 2px rgba(0,0,0,.4),0 10px 28px rgba(0,0,0,.35);
  }}
}}
*{{box-sizing:border-box}}
html{{-webkit-text-size-adjust:100%}}
body{{
  margin:0;background:var(--paper);color:var(--ink);
  font-family:"Noto Serif SC","Source Han Serif SC","Source Han Serif CN","Songti SC","SimSun","Georgia",serif;
  font-size:var(--fs);line-height:1.85;letter-spacing:.01em;
  /* 正文要能长按选字、自由复制（APP 的阅读窗也是这一份，行为必须一样） */
  -webkit-user-select:text;user-select:text;-webkit-touch-callout:default;
}}
::selection{{background:rgba(154,107,47,.28);color:var(--ink)}}
header.top,aside#toc,#fb{{-webkit-user-select:none;user-select:none}}
#bar{{position:fixed;left:0;top:0;height:3px;width:0;background:var(--accent);z-index:60;transition:width .1s linear}}
header.top{{
  position:sticky;top:0;z-index:50;display:flex;align-items:center;gap:12px;
  padding:10px 16px;padding-top:calc(10px + env(safe-area-inset-top));
  background:var(--paper);
  background:color-mix(in srgb,var(--paper) 88%,transparent);
  backdrop-filter:blur(8px);border-bottom:1px solid var(--line);
}}
header.top .ttl{{font-weight:600;font-size:15px;color:var(--ink2);flex:1;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.btn{{
  border:1px solid var(--line);background:var(--paper2);color:var(--accent2);
  font-family:inherit;font-size:13px;padding:6px 11px;border-radius:10px;cursor:pointer;
  line-height:1.2;white-space:nowrap;text-decoration:none;display:inline-flex;
  align-items:center;justify-content:center;
}}
.btn:active{{transform:translateY(1px)}}
.wrap{{display:block}}
aside#toc{{
  position:fixed;left:0;top:0;bottom:0;width:300px;z-index:70;
  background:var(--paper2);border-right:1px solid var(--line);
  transform:translateX(-102%);transition:transform .22s ease;
  display:flex;flex-direction:column;box-shadow:var(--shadow);
}}
body.toc-open aside#toc{{transform:none}}
aside#toc .hd{{display:flex;align-items:center;justify-content:space-between;
  padding:14px 16px 8px;border-bottom:1px solid var(--line)}}
aside#toc .hd b{{font-size:15px;color:var(--accent2);font-weight:600}}
aside#toc nav{{overflow:auto;padding:8px 8px 28px;flex:1;-webkit-overflow-scrolling:touch}}
#toc a{{
  display:block;text-decoration:none;color:var(--ink2);border-radius:8px;
  padding:7px 10px;font-size:14.5px;line-height:1.45;
}}
#toc a.toc-ch{{color:var(--accent2);font-weight:600;margin-top:12px;font-size:15.5px}}
#toc a.toc-pt{{padding-left:22px}}
#toc a.toc-sub{{padding-left:34px;font-size:13.5px;color:var(--ink3)}}
#toc a:hover{{background:var(--paper3)}}
#toc a.on{{background:var(--paper3);color:var(--accent2);box-shadow:inset 3px 0 0 var(--accent)}}
#mask{{position:fixed;inset:0;background:rgba(40,28,10,.34);z-index:65;opacity:0;
  pointer-events:none;transition:opacity .22s}}
body.toc-open #mask{{opacity:1;pointer-events:auto}}
main{{max-width:736px;margin:0 auto;padding:26px 20px calc(120px + env(safe-area-inset-bottom))}}
main .booktitle{{font-size:1.72em;line-height:1.38;margin:0 0 10px;letter-spacing:.12em;font-weight:600}}
main .sub{{color:var(--ink3);font-size:.82em;margin:0 0 6px;letter-spacing:.08em}}
main .meta{{color:var(--ink3);font-size:.76em;margin:0 0 28px;letter-spacing:.04em}}
h2{{
  font-size:1.24em;line-height:1.5;color:var(--accent2);margin:2.6em 0 1em;
  padding-bottom:.45em;border-bottom:1px solid var(--line);
  scroll-margin-top:70px;letter-spacing:.08em;font-weight:600;
}}
h3{{font-size:1.08em;line-height:1.55;color:var(--accent);margin:2em 0 .6em;
  scroll-margin-top:70px;letter-spacing:.05em;font-weight:600}}
h4{{font-size:1em;color:var(--ink2);margin:1.6em 0 .45em;scroll-margin-top:70px;letter-spacing:.03em}}
p{{
  margin:0 0 1.12em;text-indent:2em;text-align:justify;text-justify:inter-ideograph;
  hanging-punctuation:allow-end;word-break:normal;overflow-wrap:anywhere;
  orphans:2;widows:2;
}}
p.bullet{{text-indent:0;padding-left:1.2em;color:var(--ink2)}}
hr.sep{{border:0;height:1px;background:linear-gradient(90deg,transparent,var(--line),transparent);
  margin:2.4em 0}}
strong{{color:var(--accent2);font-weight:600}}
#fb{{position:fixed;right:16px;bottom:22px;z-index:55;display:flex;flex-direction:column;gap:8px}}
#fb .btn{{width:44px;height:44px;border-radius:50%;font-size:16px;padding:0;
  display:flex;align-items:center;justify-content:center;box-shadow:var(--shadow)}}
@media (min-width:1024px){{
  /* 桌面：目录常驻左侧，整页让出 300px。不用 grid —— grid 里 aside 是 fixed 会占空列 */
  body.toc-open aside#toc,aside#toc{{transform:none;box-shadow:none}}
  body{{padding-left:300px}}
  #mask{{display:none}}
  main{{margin:0 auto;padding:34px 44px 140px}}
  #tocToggle{{display:none}}
  #tocClose{{display:none}}
  #toc a:hover{{background:var(--paper3)}}
}}
@media print{{
  @page{{size:A4 portrait;margin:18mm 16mm 20mm}}
  header.top,#fb,aside#toc,#mask,#bar{{display:none}}
  body{{background:#fff;color:#000;font-size:11pt;line-height:1.78;letter-spacing:0}}
  main{{max-width:none;padding:0}}
  h2,h3,h4{{break-after:avoid;page-break-after:avoid}}
  p{{orphans:2;widows:2}}
}}
</style>
</head>
<body>
<div id="bar"></div>
<header class="top">
  <button class="btn" id="tocToggle">目录</button>
  <div class="ttl">{title}</div>
  <button class="btn" id="fsDown">A−</button>
  <button class="btn" id="fsUp">A＋</button>
  <a class="btn" id="pdfDl" href="/static/memoir/xiaoshihou-print.pdf" download title="适合装订印刷的 A4 PDF">印刷版 PDF</a>
</header>
<div id="mask"></div>
<div class="wrap">
  <aside id="toc">
    <div class="hd"><b>目录</b><button class="btn" id="tocClose">收起</button></div>
    <nav>{toc}</nav>
  </aside>
  <main>
    <h1 class="booktitle">{title}</h1>
    {sub}
    {meta}
    {body}
  </main>
</div>
<div id="fb">
  <button class="btn" id="toTop" title="回到顶部">↑</button>
</div>
<script>
(function(){{
  var b=document.body, fs=parseFloat(localStorage.getItem('memoir.fs')||'19');
  function apply(){{document.documentElement.style.setProperty('--fs',fs+'px');}}
  apply();
  document.getElementById('fsUp').onclick=function(){{fs=Math.min(30,fs+1);localStorage.setItem('memoir.fs',fs);apply();}};
  document.getElementById('fsDown').onclick=function(){{fs=Math.max(14,fs-1);localStorage.setItem('memoir.fs',fs);apply();}};
  function open(){{b.classList.add('toc-open');}}
  function close(){{b.classList.remove('toc-open');}}
  document.getElementById('tocToggle').onclick=open;
  document.getElementById('tocClose').onclick=close;
  document.getElementById('mask').onclick=close;
  document.getElementById('toTop').onclick=function(){{window.scrollTo({{top:0,behavior:'smooth'}});}};
  document.querySelectorAll('#toc a').forEach(function(a){{
    a.addEventListener('click',function(e){{
      e.preventDefault();
      var t=document.getElementById(a.getAttribute('href').slice(1));
      if(t){{t.scrollIntoView({{behavior:'smooth',block:'start'}});}}
      if(window.innerWidth<1024) close();
      history.replaceState(null,'','#'+a.getAttribute('href').slice(1));
    }});
  }});
  var links=[].slice.call(document.querySelectorAll('#toc a'));
  var heads=links.map(function(a){{return document.getElementById(a.getAttribute('href').slice(1));}});
  var ticking=false;
  function spy(){{
    var y=window.scrollY+110,best=0;
    for(var i=0;i<heads.length;i++){{ if(heads[i]&&heads[i].offsetTop<=y) best=i; }}
    links.forEach(function(a,i){{a.classList.toggle('on',i===best);}});
    var h=document.documentElement.scrollHeight-window.innerHeight;
    document.getElementById('bar').style.width=(h>0?(window.scrollY/h*100):0)+'%';
    ticking=false;
  }}
  window.addEventListener('scroll',function(){{if(!ticking){{ticking=true;requestAnimationFrame(spy);}}}},{{passive:true}});
  spy();
  if(location.hash){{
    var el=document.getElementById(location.hash.slice(1));
    if(el) setTimeout(function(){{el.scrollIntoView();}},60);
  }}
}})();
</script>
</body>
</html>
"""


def render_html(
    content: str,
    title: str = "我的回忆录",
    subtitle: str = "",
    meta: str = "",
) -> str:
    return build_page(title=title, content=content, subtitle=subtitle, meta=meta)


def save_html(path: str | Path, content: str, title: str = "我的回忆录",
              subtitle: str = "", meta: str = "") -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(build_page(title, content, subtitle, meta), encoding="utf-8")
    return str(p)


# 发布输出：网页静态目录 + 工作区留档（可用环境变量 MEMOIR_WEB_OUT 覆盖）
_REPO = Path(__file__).resolve().parents[3]
PUBLIC_OUT = _REPO / "web" / "published" / "memoir.html"
LOCAL_OUT = _REPO / "data" / "agent_workspace"


def publish(content: str, title: str = "我的回忆录", word_count: int = 0,
            version: int = 0, subtitle: str = "口述整理") -> List[str]:
    """把这一版同时写两份：公网静态页（手机直接看）+ 工作区留档。

    任何一份写不进去都不抛异常 —— 成书流程不该因为发布失败而失败。
    """
    bits = [f"{word_count} 字" if word_count else "", f"第 {version} 版" if version else ""]
    meta = " · ".join(b for b in bits if b)
    out: List[str] = []
    for target in (Path(os.environ.get("MEMOIR_WEB_OUT") or PUBLIC_OUT),
                   LOCAL_OUT / f"{title or '回忆录'}.html"):
        try:
            out.append(save_html(target, content, title, subtitle, meta))
        except Exception:  # noqa: BLE001
            continue
    return out


def outline_pairs(content: str) -> List[Tuple[int, str]]:
    """给外部（脚本/自检）用：和网页目录同一口径的 (level, title) 序列。"""
    return [(it.get("level", 2), it["title"]) for it in build_outline(content)]
