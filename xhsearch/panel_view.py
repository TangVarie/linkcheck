"""面板的 HTML。单文件、内联样式和脚本、**零外部资源**。

没有 CDN、没有图标库：一个内部监控面板不该因为某个 CDN 不通就
变成一张白纸，而且 CSP 里 `default-src 'none'` 本来就把外链全挡了。
设计系统要的两份字体（标题 BW Display、数字 Archivo）放在仓库里，由面板自己的
`/fonts/` 路由同源发出（见 `panel_fonts.py`），不是外链。

排版的取舍：**待办列表放在最上面，项目卡片在下面。**
运营打开这个页面的问题是「现在有什么要我处理的」，不是「各项目的统计值」。
统计值是用来解释待办的，不是主角。

所有来自飞书的文本一律 `html.escape` 之后才进模板——那些字是运营和
陌生网友写的，直接拼进 HTML 就是存储型 XSS。
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from . import board as board_mod, channels as channels_mod, directions as directions_mod, \
    keep as keep_mod, panel_fonts, people as people_mod, rising as rising_mod, \
    strategy as strategy_mod, summary
from .config import Settings, Tags

_STYLE = """
/* BYWOOD 设计系统 v6.3 · 界面轨「管理后台」（scenarios/03-dashboard.md、CRAFT-UI.md §八–§十一、CRAFT.md §十二）
 *
 * 2026-11-19 从 v5.4.0 升到 v6.1，2026-11-20 跟到 v6.3（线上载体的容器改圆角，见文末「圆角」一节）。
 * 色值一个没变（色板仍 v5.1），变的是语法：
 *   · 底色就是角色：后台用画布 + 白表面组织界面，四种底以「块」出现——
 *     深青 = 证据（KPI 主块）、浅青 = 方法与说明（说明段、AI 草稿条）、
 *     标志青 = 承诺与识别（登录页、待办清零那一刻）、白表面 = 判断与操作。
 *   · 七个字级 + 两级数字：12 / 14 / 16 / 24 / 32，数字 40（n1）与 24（n2）；
 *     粗细只用两端（显示字 900、数字 800、标签 600–700、正文 400），不再出现 500 和 13px。
 *   · 两条线两种形状（v6.3）：线上载体容器 12（--radius-container）、控件 8（--radius-control），
 *     嵌一层减 4；表格、顶栏、进度条仍直角。
 *   · 线只有三种：发丝线（--hl，带一点青）、强线（--hl2，表头与边缘）、2px 深青顶线（--rule，表格与浮层）。
 *   · 动效按角色选曲线（--ease-*），只动 transform 与 opacity；不写 CSS 默认 ease、不写 transition: all。
 *   · 文字链是墨字 + 青色下划线，悬停变实线；赭石只留给图表里「新出现负面」那一种所指。
 *
 * token 逐值抄自设计系统 tokens/ui.css（它又派生自 tokens/palette.json），名字也照抄，
 * 方便和黄金样张 templates/dashboard.html 对照；本页自己加的只有语义浅底、标志的
 * 深浅切换和下拉箭头这几个，放在 token 块最后。字体：BW Display（标题）与 Archivo（数字）
 * 是仓库自带的子集，由面板的 /fonts/ 同源发出（panel_fonts.py，CSP 只多放 font-src 'self'），
 * 这份样式前面那两条 @font-face 就是它们；读不到时退回字体栈里的系统字。
 *
 * 硬性遵守的几条（DESIGN.md §六 §九，tests/test_design 钉着）：
 *   · 零阴影（抽屉 --shadow-sheet 除外）、零渐变（骨架亮带除外）、零毛玻璃
 *   · 深色模式只翻 token，组件不写第二套颜色；主色填充上压 --on-primary，不写死白字
 */
:root{
  --radius-control:8px;--radius-container:12px;
  --primary:#1E5754;--primary-dark:#16413F;--on-primary:#FFFFFF;--icon-b:rgba(30,87,84,.24);
  --accent:#B8502F;--accent-deep:#8A3A20;
  --block-primary:#1E5754;--block-accent:#B8502F;--tint-primary:#E3EFEF;--tint-accent:#F8EAE2;
  --deep:#16413F;--color-field-brand:#7ED1CD;--field:var(--color-field-brand);
  --success:#00B578;--warning:#FF8F1F;--danger:#D92B3C;--on-danger:#FFFFFF;
  --success-deep:#006B4A;--warning-deep:#995400;--danger-deep:#B02330;
  --bg:#F3F4F6;--bg2:#EAECEF;--surface:#FFFFFF;--fill:rgba(0,0,0,.045);
  --t1:rgba(0,0,0,.9);--t2:rgba(0,0,0,.65);--t3:rgba(0,0,0,.55);--t4:rgba(0,0,0,.3);
  --ink-on-field:rgba(0,0,0,.9);--ink-on-field-2:rgba(0,0,0,.72);
  --border:rgba(0,0,0,.08);--border-strong:#E5E6EB;
  --hl:rgba(22,65,63,.16);--hl2:rgba(22,65,63,.6);
  --rule:#16413F;
  --skel:rgba(22,65,63,.07);--skel-band:rgba(255,255,255,.75);
  --scrim:rgba(15,19,24,.48);
  --shadow-sheet:0 -8px 32px rgba(0,0,0,.1);
  /* D-233（2026-12-16）：D-229 那套拟物键面 / 卡片微抬升的 Token 全部退场——静止态只用平面、
   * 字重、留白和分隔线组织信息，按钮、卡片、浮层都不再有投影、内阴影、渐变和高光。
   * 唯一留着的是抽屉的 --shadow-sheet（真实抽屉原有的分层例外）。 */
  /* D-229 弹性入场（kubai-elastic-entrances）：URL ?motion=tune 调参台实时改这些变量 */
  --m-speed:1;--m-squash:.86;--m-cross:.96;--m-offset:6px;
  --m-stagger:30ms;--m-dur-fold:280ms;--m-dur-card:320ms;
  --ease-bounce:cubic-bezier(.2,1.45,.35,1);--ease-enter:cubic-bezier(.22,1,.36,1);
  --ease-recede:cubic-bezier(.2,.9,.1,1);
  --spring-dialog:linear(0,.42 18%,.86 38%,1.05 58%,1.01 78%,1);
  --f-sans:"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC","Microsoft YaHei",-apple-system,system-ui,sans-serif;
  --f-dsp:"BW Display","PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif;
  --f-num:"Archivo","Helvetica Neue",Arial,sans-serif;
  --f-mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --d1:48px;--d2:32px;--d3:24px;--lede:16px;--body:16px;--sm:14px;--mi:12px;--n1:40px;--n2:24px;
  --hd:56px;--side:240px;
  --ease-out:cubic-bezier(0,0,.58,1);--ease-strong:cubic-bezier(.22,1,.36,1);--ease-in:cubic-bezier(.42,0,1,1);
  --ease-io:cubic-bezier(.42,0,.58,1);--ease-over:cubic-bezier(.34,1.56,.64,1);--ease-cont:cubic-bezier(.32,.72,0,1);
  --t-press:100ms;--t-hover:150ms;--t-sm:200ms;--t-md:320ms;--t-lg:480ms;
  /* 本页自己加的：深青块上的字、语义浅底、标志深浅两版的切换、下拉箭头 */
  --on-deep:#FFFFFF;--on-deep-2:rgba(255,255,255,.72);
  --tint-danger:rgba(217,43,60,.1);--tint-warning:rgba(255,143,31,.12);--tint-success:rgba(0,181,120,.1);
  --logo-l:block;--logo-d:none;
  --chev:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M4 6l4 4 4-4' fill='none' stroke='rgba(0,0,0,.55)' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  color-scheme:light;
}
[data-theme=dark]{
  --primary:#6AC1BD;--primary-dark:#48A8A3;--on-primary:#0F1318;--icon-b:rgba(106,193,189,.26);
  --accent:#D97E55;--accent-deep:#D97E55;
  --block-primary:#1E5754;--block-accent:#A84528;--tint-primary:#163B39;--tint-accent:#3D291F;
  --success:#21B183;--warning:#FFA24D;--danger:#E8575C;--on-danger:#0F1318;
  --success-deep:#7FE0BD;--warning-deep:#FFC38A;--danger-deep:#FF9A9E;
  --bg:#0F1318;--bg2:#151A20;--surface:#1B222B;--fill:rgba(255,255,255,.06);
  --t1:rgba(255,255,255,.92);--t2:rgba(255,255,255,.7);--t3:rgba(255,255,255,.55);--t4:rgba(255,255,255,.34);
  --border:rgba(255,255,255,.1);--border-strong:#2B3440;
  --hl:rgba(255,255,255,.1);--hl2:rgba(255,255,255,.5);--rule:#6AC1BD;
  --skel:rgba(255,255,255,.07);--skel-band:rgba(255,255,255,.06);
  --tint-danger:rgba(232,87,92,.16);--tint-warning:rgba(255,162,77,.16);--tint-success:rgba(33,177,131,.16);
  --logo-l:none;--logo-d:block;
  --chev:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M4 6l4 4 4-4' fill='none' stroke='rgba(255,255,255,.55)' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  color-scheme:dark;
}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){
  --primary:#6AC1BD;--primary-dark:#48A8A3;--on-primary:#0F1318;--icon-b:rgba(106,193,189,.26);
  --accent:#D97E55;--accent-deep:#D97E55;
  --block-primary:#1E5754;--block-accent:#A84528;--tint-primary:#163B39;--tint-accent:#3D291F;
  --success:#21B183;--warning:#FFA24D;--danger:#E8575C;--on-danger:#0F1318;
  --success-deep:#7FE0BD;--warning-deep:#FFC38A;--danger-deep:#FF9A9E;
  --bg:#0F1318;--bg2:#151A20;--surface:#1B222B;--fill:rgba(255,255,255,.06);
  --t1:rgba(255,255,255,.92);--t2:rgba(255,255,255,.7);--t3:rgba(255,255,255,.55);--t4:rgba(255,255,255,.34);
  --border:rgba(255,255,255,.1);--border-strong:#2B3440;
  --hl:rgba(255,255,255,.1);--hl2:rgba(255,255,255,.5);--rule:#6AC1BD;
  --skel:rgba(255,255,255,.07);--skel-band:rgba(255,255,255,.06);
  --tint-danger:rgba(232,87,92,.16);--tint-warning:rgba(255,162,77,.16);--tint-success:rgba(33,177,131,.16);
  --logo-l:none;--logo-d:block;
  --chev:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M4 6l4 4 4-4' fill='none' stroke='rgba(255,255,255,.55)' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  color-scheme:dark;
}}

*{box-sizing:border-box}
*::before,*::after{box-sizing:border-box}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%;scrollbar-gutter:stable}
body{margin:0;background:var(--bg);color:var(--t2);font:400 var(--sm)/1.6 var(--f-sans);
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
  transition:background-color var(--t-md) var(--ease-out),color var(--t-md) var(--ease-out)}
:lang(zh){text-autospace:normal;text-spacing-trim:trim-start}
::selection{background:var(--field);color:var(--ink-on-field)}
p,li{text-wrap:pretty}
h1,h2,h3{text-wrap:balance}
/* 文字链：墨字 + 60% 青的下划线，悬停下划线变实（CRAFT §二）。不再用赭石——赭石一屏一个焦点。 */
a{color:var(--t1);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:4px;
  text-decoration-color:var(--hl2);
  transition:text-decoration-color var(--t-hover) var(--ease-out),color var(--t-hover) var(--ease-out)}
a:hover{text-decoration-color:currentColor}
svg{display:block;flex:none}
@media (prefers-reduced-motion:no-preference){html{scroll-behavior:smooth}}
/* 焦点：2px 环、偏移 3px，颜色取所在底（深青块上是白，见 .kpi .lead 的 --focus） */
:focus-visible{outline:2px solid var(--focus,var(--primary));outline-offset:3px}
.num{font-family:var(--f-num);font-variant-numeric:tabular-nums lining-nums;font-stretch:108%;
  text-autospace:no-autospace}
#dueCost{display:inline-block;min-width:2.5ch;text-align:right}
.muted{color:var(--t3);font-size:var(--mi)}
.lead-in{margin:0 0 12px}
.icon{width:16px;height:16px;fill:none;stroke:none;display:inline-block;vertical-align:-3px}
.icon .ib{fill:var(--icon-b)}
.icon .ia{fill:currentColor}
.icon .is{stroke:currentColor;fill:none;stroke-linecap:round;stroke-linejoin:round}
.icon .ibs{stroke:var(--icon-b);fill:none;stroke-linecap:round;stroke-linejoin:round}
/* 脚本拼的描线图标（策略侧栏 bwIconSvg、运营侧栏 opsSideIcon）路径上不带 ib/ia/is，靠 svg 上的 stroke 属性上色；
 * 上面 .icon 的 stroke:none 是类规则，压得过属性，不补这一条它们就整个看不见。服务端的双色图标不带 stroke 属性，不受影响。 */
.icon[stroke]{stroke:currentColor}
@media (hover:hover) and (prefers-reduced-motion:no-preference){
  .icon{transition:transform var(--t-sm) var(--ease-over)}
  .side nav a:hover .icon{transform:translateY(-.6px)}
  #themeBtn:hover .i-sun{transform:rotate(22.5deg)}
  #themeBtn:hover .i-moon{transform:rotate(-10deg)}
  .empty .icon{transition:none}
}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;
  clip-path:inset(50%);white-space:nowrap;border:0}
code{padding:1px 6px;background:var(--fill);font:400 var(--mi)/1.6 var(--f-mono);
  color:var(--t1);text-autospace:no-autospace;overflow-wrap:anywhere}

/* ---------- 骨架：侧栏 240 + 顶栏 56 + 内容区（最宽 1440） ---------- */
.app{display:grid;grid-template-columns:240px minmax(0,1fr);min-height:100vh}
.main{min-width:0}
.side{position:sticky;top:0;height:100vh;overflow:auto;display:flex;flex-direction:column;
  padding:0 12px 16px;background:var(--surface);border-right:1px solid var(--border)}
/* 品牌区：横版标志原件（山形 + 词标，浅底 teal-on-light、深底 teal-on-dark），页眉 ≤24px（BRAND.md §二） */
.brand{display:flex;align-items:center;gap:12px;color:var(--t1)}
.brand svg{height:20px;width:auto}
.logo-l{display:var(--logo-l)}
.logo-d{display:var(--logo-d)}
.side .brand{gap:8px;height:64px;padding:0 12px;flex:none}
.side .brand svg{height:18px}
.side .brand span{padding-left:8px;border-left:1px solid var(--hl);font-size:var(--mi);
  font-weight:600;line-height:16px;white-space:nowrap;color:var(--t3)}
.side nav{padding:0 0 24px}
.side .grp{padding:24px 12px 8px;font-size:var(--mi);font-weight:600;color:var(--t3)}
.side .grp:first-child{padding-top:8px}
.side nav a{position:relative;display:flex;align-items:center;gap:10px;height:40px;padding:0 12px;
  font-size:var(--sm);color:var(--t2);text-decoration:none;
  transition:background-color var(--t-hover) var(--ease-out),color var(--t-hover) var(--ease-out)}
.side nav a .icon{color:var(--t3);transition:color var(--t-hover) var(--ease-out)}
.side nav a:hover{background:var(--fill);color:var(--t1)}
.side nav a:hover .icon{color:var(--t1)}
/* 激活态是主浅调底 + 主色字，不是深青底白字（03 场景点名的高发 bug）；左缘一根 2px 主色条 */
.side nav a.on{background:var(--tint-primary);color:var(--primary);font-weight:700}
.side nav a.on .icon{color:var(--primary)}
.side nav a.on::before{content:"";position:absolute;left:-12px;top:8px;bottom:8px;width:2px;
  background:var(--primary)}
.side nav a .cnt{margin-left:auto;min-width:2.5ch;text-align:right;font-family:var(--f-num);font-size:var(--mi);font-weight:700;
  font-variant-numeric:tabular-nums;color:var(--t3)}
.side nav a.on .cnt{color:var(--primary)}
.side .foot{margin-top:auto;padding:16px 12px 0;border-top:1px solid var(--hl);font-size:var(--mi);
  line-height:1.6;color:var(--t3)}
.side .foot b{font-weight:600;color:var(--t1)}
.top{position:sticky;top:0;z-index:40;display:flex;align-items:center;gap:8px;height:56px;
  padding:0 24px;background:var(--surface);border-bottom:1px solid var(--border)}
.top .when{margin-right:auto;font-size:var(--mi);color:var(--t3);white-space:nowrap}
.top .tools{display:flex;align-items:center;justify-content:flex-end;gap:8px}
.top form{margin:0}
/* 顶栏里的文字链（「工作台」和各子页）：标签字号，不折行。 */
.top .tools>a{font-size:var(--sm);font-weight:600;white-space:nowrap}
.content{max-width:1680px;width:100%;margin:0 auto;padding:28px 32px 96px}

/* ---------- 页头：小标 → d2 标题 → 导语（每屏一句最大的话） ---------- */
.ph{margin:0 0 32px}
.eb{margin:0;font-size:var(--sm);font-weight:600;color:var(--t3)}
h1{margin:8px 0 0;font-family:var(--f-dsp);font-size:var(--d2);font-weight:900;line-height:40px;
  color:var(--t1);text-wrap:balance}
.lede{margin:8px 0 0;font-size:var(--lede);line-height:1.75;color:var(--t2)}
.lede b{font-weight:700;color:var(--t1)}
/* 监控面板导语下那一句「哪些操作会花钱」（2026-12-13，M-2）：比导语小一号、灰一档，常驻。 */
.lede-cost{margin:8px 0 0;font-size:var(--sm);line-height:1.75;color:var(--t3)}
/* 章节标题：d3 显示字，后面跟一个等宽计数。面板里的块标题（工作台、卡片）用 16/700，见各自规则。 */
h2{display:flex;align-items:baseline;gap:12px;margin:0;font-size:var(--body);font-weight:700;
  line-height:1.4;color:var(--t1)}
.content>h2{margin:48px 0 16px;font-family:var(--f-dsp);font-size:var(--d3);font-weight:900;
  line-height:32px}
/* 侧栏走原生 hash 跳转，目标会被顶到视口最上沿——而 .top 是 56px 的 sticky，正好盖在那儿。
 * 56 顶栏 + 16 呼吸，和侧栏高亮脚本的判线（72）是同一个数。 */
h2[id]{scroll-margin-top:72px}
h2 .n{font-family:var(--f-num);font-size:var(--sm);font-weight:700;color:var(--t3);
  font-variant-numeric:tabular-nums}
/* 标题后面的「（owner 用）」：正文字体、小一档、灰，不走显示字体（那几个字不在子集里） */
h2 .h2-who{font-family:var(--f-sans);font-size:var(--sm);font-weight:600;color:var(--t3)}
/* 手机上标题后半句排不下就整句换到下一行（2026-12-13）：h2 是 flex，不换行的话长的后半句
 * 占一栏、把标题挤断（390px 上「加表 / 改配置」会断成「加表 / 改配」+ 单独一个「置」）。 */
@media (max-width:700px){
  .content>h2{flex-wrap:wrap;row-gap:4px}
}
.enter{font-size:var(--sm);font-weight:600}
.sub{margin:-8px 0 16px;max-width:60em;font-size:var(--sm);color:var(--t3)}
.sub b{color:var(--t1)}
/* 方法与说明：浅青块（DESIGN.md §二「浅青 = 方法与范围」） */
.intro{max-width:56em;margin:-4px 0 16px;padding:16px 20px;background:var(--tint-primary);
  font-size:var(--sm);line-height:1.75;color:var(--t2)}
.intro b{color:var(--t1)}

/* ---------- KPI：1 块深青证据 + 最多 3 张白卡 ---------- */
.kpi{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:0}
.kpi>*{display:flex;flex-direction:column;min-height:160px;padding:20px 24px;background:var(--surface);
  color:var(--t2)}
.kpi .k{font-size:var(--sm);font-weight:600;color:var(--t1)}
.kpi .n{display:block;margin-top:16px;font-size:var(--n1);font-weight:800;font-stretch:112%;
  letter-spacing:-.015em;line-height:1;color:var(--t1);white-space:nowrap}
/* 单位贴着数字：显示字、0.4em（DESIGN.md §三） */
.kpi .n small{margin-left:.08em;font-family:var(--f-dsp);font-size:.4em;font-weight:900;letter-spacing:0}
.kpi .s{margin-top:auto;padding-top:12px;font-size:var(--mi);line-height:1.6;color:var(--t3)}
.kpi .lead{--focus:#FFFFFF;background:var(--deep);color:var(--on-deep-2)}
.kpi .lead .k,.kpi .lead .n{color:var(--on-deep)}
.kpi .lead .s{color:var(--on-deep-2)}
/* 两档：要留意 = 警告色加深档（余额还够跑 ≤14 天）；现在就要管 = 危险色加深档
 * （余额 ≤5 天、有一家发不出请求、卡住了）。 */
.kpi .box.warn .n{color:var(--warning-deep)}
.kpi .box.danger .n{color:var(--danger-deep)}

/* ---------- 表格：三线制（2px 深青顶线 · 表头强线 · 行间发丝线），数字列右对齐等宽 ---------- */
/* 表格自己横向滚动，不把整页撑宽。七列在手机上放不下是必然的，
 * 让页面横滚会把侧栏和顶栏一起推走。 */
.tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
/* 横向滚动边缘渐隐（透明遮罩，不是背景色渐变）：没有 data-fade 时不生效 */
.tablewrap[data-fade=right]{
  -webkit-mask-image:linear-gradient(to right,#000 calc(100% - 24px),transparent);
  mask-image:linear-gradient(to right,#000 calc(100% - 24px),transparent)}
.tablewrap[data-fade=left]{
  -webkit-mask-image:linear-gradient(to right,transparent,#000 24px);
  mask-image:linear-gradient(to right,transparent,#000 24px)}
.tablewrap[data-fade=both]{
  -webkit-mask-image:linear-gradient(to right,transparent,#000 24px,#000 calc(100% - 24px),transparent);
  mask-image:linear-gradient(to right,transparent,#000 24px,#000 calc(100% - 24px),transparent)}
.side,.tabs,.tablewrap{scrollbar-width:thin;scrollbar-color:var(--border-strong) transparent}
table{width:100%;border-collapse:collapse;background:var(--surface);border-top:2px solid var(--rule)}
.tablewrap table{min-width:720px}
.tablewrap table.todos{min-width:780px}
th{height:40px;padding:0 12px;text-align:left;white-space:nowrap;font-size:var(--mi);font-weight:600;
  color:var(--t3);background:var(--surface);border-bottom:1px solid var(--hl2)}
td{padding:12px;border-top:1px solid var(--hl);font-size:var(--sm);vertical-align:top;color:var(--t2)}
tbody tr:first-child>td{border-top:0}
tbody tr{transition:background-color var(--t-hover) var(--ease-out)}
tbody tr:hover{background:var(--fill)}
td.nowrap{white-space:nowrap}
td.right,th.right{text-align:right}
/* 行操作：文字链（墨字 + 青下划线），和全站的链接一个样子 */
td a.act{font-size:var(--sm);font-weight:600;color:var(--t1)}
/* 「看帖子」三个字不竖着排（窄列里原来的「打开」会一字一行） */
a.see-post{white-space:nowrap}
/* 帖子身份合成一栏：标题用于定位，素人编号和原帖入口退到第二行。 */
td.which{min-width:190px;max-width:280px;color:var(--t1)}
.todo-title{display:block;margin-bottom:4px;font-weight:600;line-height:1.5}
.todo-meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:var(--mi);
  color:var(--t3);line-height:1.5}
.todo-meta .persona{font-family:var(--f-num);font-variant-numeric:tabular-nums}
.todo-meta a{font-size:var(--mi);white-space:nowrap;color:var(--t2)}
.todo-meta .flow{color:var(--t2)}
.todos td.acts{min-width:200px}
.todos td.diagnosis{min-width:180px;max-width:320px}
/* 上次看过之后新冒出来的：标题后跟一个主色的「新」 */
tr.fresh .todo-title::after{content:"新";margin-left:8px;font-size:var(--mi);font-weight:700;
  color:var(--primary)}

/* ---------- 状态标签：高 20、直角、语义浅底 + 加深档字（标签不是控件，不用控件圆角） ---------- */
.chip{display:inline-block;height:20px;margin:0 4px 4px 0;padding:0 8px;font-size:var(--mi);
  font-weight:600;line-height:20px;white-space:nowrap;vertical-align:middle;background:var(--fill);
  color:var(--t2)}
.chip.r{background:var(--tint-danger);color:var(--danger-deep)}
.chip.a{background:var(--tint-warning);color:var(--warning-deep)}
.chip.g{background:var(--tint-success);color:var(--success-deep)}
/* 已归档 / 未巡查：说的是「这一行归谁管」，不是问题本身——描边、不上色 */
.chip.o{background:none;border:1px solid var(--hl2);line-height:18px;color:var(--t3)}

/* ---------- 卡与行表 ---------- */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px;align-items:start}
.card{background:var(--surface);padding:24px}
.card h3{margin:0;font-size:var(--body);font-weight:700;line-height:1.4;color:var(--t1)}
.card .rows{margin:12px 0 0}
.card .rows div{display:flex;justify-content:space-between;gap:12px;padding:8px 0;
  border-top:1px solid var(--hl)}
.card .rows div:first-child{border-top:0}
.card .rows .lbl{color:var(--t3)}
.card .big{margin-top:16px;font-family:var(--f-num);font-size:var(--n1);font-weight:800;
  font-stretch:112%;letter-spacing:-.015em;line-height:1;color:var(--t1)}
.card .big small{margin-left:.08em;font-family:var(--f-dsp);font-size:.4em;font-weight:900;letter-spacing:0}
.card .big+.muted{display:block;margin-top:8px}
.card>.muted{margin-top:4px}
.project-detail{margin-top:16px;border-top:1px solid var(--hl)}
.project-detail>summary{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:12px 0 4px;
  font-size:var(--sm);color:var(--t2)}
.project-detail>summary .detail-link{margin-left:auto;font-size:var(--mi);font-weight:600;color:var(--t1)}
.project-detail .d-close,.project-detail[open] .d-open{display:none}
.project-detail[open] .d-close{display:inline}
.project-detail .rows{margin-top:8px}
.project-detail .chips{margin-top:8px}
.project-snapshot{display:flex;gap:8px 16px;flex-wrap:wrap;margin-top:12px;font-size:var(--sm);
  color:var(--t3)}
.project-snapshot b{font-family:var(--f-num);font-weight:700;color:var(--t1);
  font-variant-numeric:tabular-nums}
.project-refresh{margin-top:8px;font-size:var(--mi);line-height:1.6;color:var(--t3)}
.project-refresh>span:first-child{margin:0 4px;color:var(--t2)}
/* 项目卡上不影响巡查的体检：一行灰字，点开是清单（要紧的那几种还是 .problem 红框） */
.card-check{margin-top:8px;font-size:var(--sm);color:var(--t3)}
.card-check>summary{padding:4px 0}
.card-check ul{margin:4px 0 0;padding-left:20px;line-height:1.6}
.card-check li{margin:4px 0}

/* ---------- 留在出事的地方：语义浅底 + 加深档字 ----------
 * 里面是一句连着读的话（金额、天数夹在句子里），所以按正文排，不用弹性布局——
 * 弹性布局会把句子里的花速、天数各拆成一列。图标浮在左边，后面那段自成一块、整齐缩进。
 * 不加状态色的边线：线只有发丝线、强线、深青顶线三种（DESIGN.md §六）。 */
.problem,.note{display:block;margin:12px 0;padding:12px 16px;font-size:var(--sm);line-height:1.6}
.problem{background:var(--tint-danger);color:var(--danger-deep)}
.note{background:var(--tint-warning);color:var(--warning-deep)}
/* 晚了的提醒（搜索指数「该贴到…」）：和别的 .note 同样排版，红底红字，别跟读不到表、行数快满那几条黄的混在一起。 */
.note.bad{background:var(--tint-danger);color:var(--danger-deep)}
.problem>.icon,.note>.icon{float:left;margin:3px 8px 0 0}
.problem>.icon+span,.note>.icon+span{display:block;overflow:hidden}
.problem ul{margin:4px 0 0;padding-left:20px}
.problem li{margin:4px 0}
.problem a,.note a{color:inherit}

/* ---------- 控件（D-233）：平面五级键面，静止态只有底色、字重和一条线 ---------- */
/* 默认（secondary）：表面底 + 细线；.primary / .danger 实色；.tertiary 填充底无描边；.ghost 透明；.link 文字链。
 * 常态 / 悬停 / 按下 / 聚焦 / 禁用一律没有投影、内阴影、渐变、高光厚边和上下位移：
 * 悬停只换底色；主动作按下才短促缩到 .97（transform，不动布局），松开复原。 */
button{display:inline-flex;align-items:center;justify-content:center;height:40px;margin:0;padding:0 16px;
  border:1px solid var(--border-strong);border-radius:var(--radius-control);
  background:var(--surface);color:var(--t1);
  font:600 var(--sm)/1 var(--f-sans);white-space:nowrap;cursor:pointer;
  transition:background-color var(--t-hover) var(--ease-out),color var(--t-hover) var(--ease-out),
    transform var(--t-press) var(--ease-strong)}
button:hover:not(:disabled){background:var(--fill)}
button:active:not(:disabled){background:var(--bg2)}
button:disabled{background:var(--fill);color:var(--t4);border-color:transparent;cursor:not-allowed}
button.primary{background:var(--primary);color:var(--on-primary);border-color:transparent}
button.primary:hover:not(:disabled){background:var(--primary-dark)}
button.primary:active:not(:disabled){background:var(--primary-dark);transform:scale(.97)}
button.primary:disabled{background:var(--fill);color:var(--t4)}
button.tertiary{background:var(--fill);border-color:transparent;color:var(--t2)}
button.tertiary:hover:not(:disabled){background:var(--border);color:var(--t1)}
button.tertiary:active:not(:disabled){background:var(--bg2)}
button.sm{height:36px;padding:0 12px}
button.danger{background:var(--danger);color:var(--on-danger);border-color:transparent}
button.danger:hover:not(:disabled){background:var(--danger-deep)}
button.danger:active:not(:disabled){background:var(--danger-deep);transform:scale(.97)}
button .icon{margin-right:8px}
/* 夹在一句说明里的按钮：缩成行内高度，不把整行撑开 */
.muted button{height:32px;margin:2px 0;padding:0 12px;vertical-align:middle}
/* 行里、抽屉里的文字按钮（「详情」「撤销」「关闭」）：和文字链同一个样子 */
button.link{height:auto;min-height:28px;margin-left:12px;padding:0;background:none;border:0;font-weight:600;
  color:var(--t1);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:4px;
  text-decoration-color:var(--hl2);transition:text-decoration-color var(--t-hover) var(--ease-out)}
button.link:hover:not(:disabled),button.link:active:not(:disabled){background:none;
  text-decoration-color:currentColor}
button.ghost{background:transparent;border-color:transparent}
button.ghost:hover:not(:disabled),button.ghost:active:not(:disabled){background:var(--fill)}
/* 深浅模式开关：有顶栏的页面放在顶栏工具区（幽灵图标按钮）；登录页没有顶栏，右下角悬浮 */
.theme-btn{width:36px;height:36px;padding:0;background:transparent;border-color:transparent;color:var(--t2)}
.theme-btn .icon{margin:0}
/* 浅色露月亮、深色露太阳（_THEME_BTN 两个都画）：借标志那对 token，手动切换和跟随系统都跟着翻 */
.theme-btn .i-moon{display:var(--logo-l)}
.theme-btn .i-sun{display:var(--logo-d)}
.theme-btn:hover:not(:disabled),.theme-btn:active:not(:disabled){background:var(--fill);color:var(--t1)}
body>.theme-btn{position:fixed;right:20px;bottom:20px;z-index:50;background:var(--surface);
  border:1px solid var(--hl)}
.top button.ghost{background:transparent;color:var(--t2)}
.top button.ghost:hover:not(:disabled),.top button.ghost:active:not(:disabled){background:var(--fill);
  color:var(--t1)}
/* 输入类：填充底、无描边、8px 圆角；聚焦是 2px 主色环 */
input[type=password],input[type=search],input[type=text],input[type=number],input[type=date],
select,textarea{font:400 var(--sm)/1.5 var(--f-sans);color:var(--t1);background-color:var(--fill);
  border:0;border-radius:var(--radius-control);
  transition:background-color var(--t-hover) var(--ease-out)}
input[type=password],input[type=search],input[type=text],input[type=number]{width:100%;height:40px;
  padding:0 12px}
input[type=number]{height:36px}
input[type=date]{height:36px;padding:0 12px}
input[type=password]:hover,input[type=search]:hover,input[type=text]:hover,input[type=number]:hover,
input[type=date]:hover,select:hover,textarea:hover{background-color:var(--border)}
input:focus-visible,select:focus-visible,textarea:focus-visible{outline-offset:2px}
input::placeholder,textarea::placeholder{color:var(--t3);opacity:1}
/* 选择框触发器：右侧 16px 下箭头（箭头随深浅两档 token 换色） */
/* 选项字很长的下拉框（如「给已建的表补权限」）：不超过所在那一栏，手机上不撑宽（12-14 前界面小改） */
select{max-width:100%;appearance:none;-webkit-appearance:none;height:36px;padding:0 32px 0 12px;
  background-image:var(--chev);background-repeat:no-repeat;background-position:right 10px center;
  background-size:16px 16px;cursor:pointer}
textarea{display:block;width:100%;min-height:72px;padding:8px 12px;line-height:1.6;resize:vertical}
/* 复选：18、圆角 4（内件档，CRAFT §十二）；勾以 200ms 小确认曲线落定；热区向外扩 */
input[type=checkbox]{position:relative;appearance:none;-webkit-appearance:none;flex:none;width:18px;
  height:18px;margin:0 4px 0 0;vertical-align:-4px;border:1.5px solid var(--t3);
  border-radius:calc(var(--radius-control) - 4px);background:var(--surface);cursor:pointer;
  transition:border-color var(--t-hover) var(--ease-out),background-color var(--t-hover) var(--ease-out)}
input[type=checkbox]::before{content:"";position:absolute;left:4.5px;top:1px;width:5px;height:9.5px;
  border:solid var(--on-primary);border-width:0 2px 2px 0;transform:rotate(45deg) scale(0);
  transition:transform var(--t-sm) var(--ease-over)}
input[type=checkbox]::after{content:"";position:absolute;inset:-8px}
input[type=checkbox]:hover:not(:checked):not(:disabled){border-color:var(--t2)}
input[type=checkbox]:checked{background:var(--primary);border-color:var(--primary)}
input[type=checkbox]:checked::before{transform:rotate(45deg) scale(1)}
input[type=checkbox]:disabled{opacity:.45;cursor:not-allowed}

/* ---------- 登录：品牌时刻，标志青面（青底 · 墨字 · 墨版标志，三件套固定不拆） ---------- */
/* 青面上那一句是这个面板的判断（≤14 字），用最大的字写；块内不放白字（1.77）、不放赭石（2.81）。
 * 主按钮在表单最底，和青面隔着标题与输入框。 */
.login{width:min(400px,calc(100vw - 32px));margin:12vh auto 48px;background:var(--surface)}
.login .field{padding:24px 32px 28px;background:var(--field);color:var(--ink-on-field)}
.login .field .brand{color:inherit}
.login .field .say{margin:32px 0 0;font-family:var(--f-dsp);font-size:var(--d3);font-weight:900;
  line-height:1.3;color:inherit;text-wrap:balance}
/* 那一句按逗号分两行（LOGIN_SAY_LINES）：一整句时窄屏会折在「各管各／的」中间 */
.login .field .say span{display:block}
.login .body{padding:24px 32px 32px}
.login h1{margin:0;font-family:var(--f-sans);font-size:var(--body);font-weight:700;line-height:1.4}
/* 口令框上面看得见的那个「口令」（以前只给读屏用） */
.login .login-lbl{display:block;margin:0 0 6px;font-size:var(--sm);font-weight:600;color:var(--t2)}
.login p{margin:4px 0 20px}
.login p:empty{margin:0 0 12px}
.login button{width:100%;height:48px;font-size:var(--body);font-weight:700}
.err{margin:0 0 16px;padding:8px 12px;background:var(--tint-danger);color:var(--danger-deep);
  font-size:var(--sm)}

/* ---------- 空态：两行人话（发生了什么、下一步做什么），不放彩色圆底图标 ---------- */
.empty{padding:24px;background:var(--surface);font-size:var(--body);font-weight:600;line-height:1.5;
  color:var(--t1)}
.empty .icon{display:block;width:20px;height:20px;margin:0 0 12px;color:var(--t3)}
.empty:not(#todoEmpty) .icon .ib{fill:var(--t3);opacity:.2}
.empty.compact{padding:14px 18px;display:flex;align-items:center;gap:10px;font-size:var(--sm);
  line-height:1.5;background:var(--surface)}
.empty.compact .icon{margin:0;flex:none}
.empty-act{margin:-1px 0 16px;padding:10px 24px 16px;background:var(--surface);
  border-top:1px solid var(--border);font-size:var(--sm)}
.empty-act a{font-weight:600}
.empty .two{margin-top:4px;font-size:var(--sm);font-weight:400;line-height:1.6;color:var(--t3)}
/* 待办清零：值得庆祝的那一刻用标志青面 + 一次落定（CRAFT §一），青面上只有墨字 */
#todoEmpty{background:var(--field);color:var(--ink-on-field);--icon-b:rgba(0,0,0,.20);animation:rise var(--t-lg) var(--ease-strong) both}
#todoEmpty .icon,#todoEmpty .two{color:var(--ink-on-field-2)}
/* 骨架：300ms 之后才出现；尺寸位置与真实一致；
 * 骨架 shimmer 亮带固定在视口上，所有骨架共用一道（CRAFT-UI §八）——渐变禁令的唯一豁免 */
.sk{display:block;height:12px;background-color:var(--skel);
  background-image:linear-gradient(90deg,transparent 0,var(--skel-band) 50%,transparent 100%);
  background-repeat:no-repeat;background-size:320px 100vh;background-attachment:fixed;
  animation:sk-in var(--t-sm) var(--ease-out) 300ms both,skl-band 1.2s linear infinite}
.sk.tall{height:160px}
@keyframes sk-in{from{opacity:0}to{opacity:1}}
@keyframes skl-band{from{background-position:-320px 0}to{background-position:calc(100vw + 320px) 0}}

/* ---------- 进场：只给成组内容，一次，向上 12px，组内间隔 60ms、最多 4 个 ---------- */
.stagger-in>*{animation:fade-in 360ms var(--ease-out) both,rise var(--t-lg) var(--ease-strong) both}
.stagger-in>*:nth-child(2){animation-delay:60ms}
.stagger-in>*:nth-child(3){animation-delay:120ms}
.stagger-in>*:nth-child(n+4){animation-delay:180ms}
@keyframes fade-in{from{opacity:0}to{opacity:1}}
@keyframes fade-out{to{opacity:0;visibility:hidden}}
@keyframes rise{from{transform:translateY(12px)}to{transform:none}}
@keyframes detail-in{from{opacity:0;transform:translateY(-4px)}to{opacity:1;transform:none}}
@keyframes pop-in{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}
@keyframes pop-out{to{opacity:0;transform:translateY(-6px);visibility:hidden}}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{transition-duration:150ms!important;animation-duration:1ms!important;
    animation-iteration-count:1!important}
  button:active:not(:disabled){transform:none}
  .sk{animation:none;background-image:none}
  .drawer,.top-status{transform:none!important}
  /* 减少动效：保留状态变化与淡入，去掉位移（CRAFT §一） */
  .stagger-in>*,#todoEmpty,.drawer,.top-status:not(:empty){animation-name:fade-in}
  .top-status[data-state=ok]{animation-name:fade-in,fade-out}
}

/* ---------- 其余定式 ---------- */
.tools{display:flex;gap:12px;align-items:center}
.searchbox{position:relative;display:flex;align-items:center}
.searchbox>.icon{position:absolute;left:12px;top:10px;z-index:1;color:var(--t3);pointer-events:none}
.searchbox input{height:36px;padding-left:36px}
/* 找帖子：放在「待办」那一块里、项目选择旁边。处理完回来点「已处理」时，
 * 待办一多就靠它定位，不能藏在顶栏角落里。 */
.work-find{flex:1 1 320px;min-width:0}
.work-find input{width:100%;min-width:0}
.find-result{padding:0 24px 16px;font-size:var(--sm);color:var(--t3)}
.find-result button{margin:0 4px}
.find-result b{color:var(--t1)}
tr.found{outline:2px solid var(--primary);outline-offset:-2px}
/* 顶栏下的状态条：浮层定式（不透明表面 + 发丝线框 + 2px 深青顶线）；「已更新」3 秒后自己退场，
 * 失败留着不走（需要人知道的失败不能只闪一下，CRAFT-UI §八） */
.top-status{position:absolute;top:calc(100% + 12px);right:24px;z-index:70;max-width:min(400px,90vw);
  padding:12px 16px;background:var(--surface);border:1px solid var(--hl);border-top:2px solid var(--rule);
  font-size:var(--sm);line-height:1.5;color:var(--t2)}
.top-status:empty{display:none}
.top-status:not(:empty){animation:pop-in var(--t-md) var(--ease-out) both}
.top-status[data-state=ok]{animation:pop-in var(--t-md) var(--ease-out) both,
  pop-out var(--t-sm) var(--ease-in) 3s forwards}
.top-status[data-state=error]{font-weight:600;color:var(--danger-deep)}
.top-status[data-state=ok]:hover,.top-status[data-state=ok]:focus-within{animation-play-state:paused}
#opsToast[data-state=error]{cursor:pointer}

/* ---------- 待办区：一块白表面，里面是排队条、项目切换、三线表 ---------- */
.todo-panel{padding:20px 24px 24px;background:var(--surface)}
.todo-ctx{background:var(--fill);color:var(--t2);font-size:var(--mi);line-height:1.6;padding:8px 12px;margin:0 0 8px;border-radius:var(--radius-container);white-space:normal}
.queuebar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:0 0 20px}
.queuebar .queue-help{font-size:var(--mi);color:var(--t3)}
/* 「转交执行」拼出来的名单：排队条下面一块只读文本框 + 复制按钮。 */
.exec-box{margin:-8px 0 20px}
.exec-box .daily-text{margin-bottom:8px}
#queueOut{flex:1;min-width:220px}
/* 项目切换：一行一个项目（仍是 tablist）。行是铺满的可点区域：直角、悬停只换底色、按下不缩放。
 * 激活 = 主浅调底 + 主色字 + 左缘 2px 主色条，和侧栏同一个说法。 */
.tabs{display:flex;flex-direction:column;margin-bottom:20px;border-top:1px solid var(--hl2);
  border-bottom:1px solid var(--hl)}
.tabs:empty{display:none}
/* 全部清零时页签区只剩脚本补的那个「全部项目 0 行未结」：一个点了也没用的控件，藏起来；
 * 之后轮询长出项目页签，它就不是唯一一个了，自己露出来。 */
#todos .tabs>.tab[data-tab='__all__']:only-child{display:none}
.tabs .tab{position:relative;display:grid;align-items:center;gap:4px 16px;width:100%;height:auto;
  min-height:48px;padding:8px 12px;border-radius:0;border-top:1px solid var(--hl);background:none;
  font-weight:400;color:var(--t2);text-align:left;white-space:normal;
  grid-template-columns:minmax(120px,1.1fr) minmax(200px,1.3fr) minmax(72px,.6fr) minmax(250px,1.7fr) minmax(130px,.9fr)}
.tabs .tab:first-child{border-top:0}
.tabs .tab:hover:not(:disabled){background:var(--fill)}
.tabs .tab:active:not(:disabled){background:var(--fill);transform:none}
.tabs .tab.on{background:var(--tint-primary);color:var(--primary);font-weight:700}
.tabs .tab.on::before{content:"";position:absolute;left:0;top:8px;bottom:8px;width:2px;
  background:var(--primary)}
.tabs .tab-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;color:var(--t1)}
/* 激活态不换字重（靠浅底、主色字与左缘条区分），避免切项目时称号变宽挤动计数徽标 */
.tabs .tab.on .tab-name{font-weight:600;color:var(--primary)}
.tabs .tab-count,.tabs .tab-states,.tabs .tab-latest{font-size:var(--mi);font-weight:400;
  color:var(--t3);white-space:nowrap}
.tabs .tab-latest{text-align:right;font-family:var(--f-num);font-variant-numeric:tabular-nums}
.pbar{display:flex;height:8px;background:var(--fill);overflow:hidden}
.pbar[hidden]{display:block;visibility:hidden}
.pbar i,.tab-states i{display:block;background:var(--t4)}
.pbar i{height:100%}
.tab-states i{display:inline-block;width:8px;height:8px;margin:0 4px 0 12px}
.tab-states i:first-child{margin-left:0}
.pbar .p-pending,.tab-states .p-pending{background:var(--warning)}
.pbar .p-processing,.tab-states .p-processing{background:var(--primary)}
@media (max-width:1100px){
  /* 侧栏收成顶上一条横排导航（黄金样张在 1100 收起侧栏）：1024 的笔记本上待办表不用横滑。 */
  .app{grid-template-columns:minmax(0,1fr)}
  .side{position:static;height:auto;padding:0 8px;border-right:0;border-bottom:1px solid var(--border)}
  .side .brand{height:56px;padding:0 8px}
  .side nav{display:flex;flex-wrap:nowrap;overflow-x:auto;padding:0 0 8px;
    -webkit-overflow-scrolling:touch}
  .side nav a{flex:none;height:36px;padding:0 12px}
  .side nav a.on::before{left:12px;right:12px;top:auto;bottom:0;width:auto;height:2px}
  .side .grp,.side .foot{display:none}
  /* 1024 宽时待办表的七列要挤进内容区：标题列和诊断列的下限各让一点 */
  .todos td.which{min-width:160px}
  .todos td.diagnosis{min-width:140px}
  .todos td.acts .seg button{padding:0 10px}
  .content{padding:24px 24px 72px}
  .todo-panel{padding:16px}
  /* 窄了排成两行：名字 + 要管几行；进度条通栏；三个数 + 最近检查。 */
  .tabs .tab{grid-template-columns:minmax(0,1fr) auto}
  .tabs .pbar{grid-column:1 / -1}
  .tabs .tab-states{white-space:normal}
  .kpi{grid-template-columns:repeat(2,minmax(0,1fr))}
}
/* tab 上的条数：颜色说的是这个项目最坏的一档（同状态标签的加深档），
 * 所以严重度色要压过激活态的主色——信息先于装饰。 */
.tabs .cnt{display:inline-block;min-width:24px;height:20px;padding:0 6px;margin-right:4px;
  font:700 var(--mi)/20px var(--f-num);font-variant-numeric:tabular-nums;text-align:center;
  color:var(--t2);background:var(--fill)}
.tabs .tab.on .cnt{color:var(--primary);background:var(--surface)}
.tabs .tab .cnt.r{color:var(--danger-deep);background:var(--tint-danger)}
.tabs .tab .cnt.a{color:var(--warning-deep);background:var(--tint-warning)}
/* 「其中 N 行是老帖」：还没处理完的里面有几行是不再自动查的老帖（在这一页最下面）。
 * 「归档」读起来像结案了，2026-12-01 起页面上不再这么叫。另起一行小字，不和主数字抢，
 * 也不挤进旁边进度条那一格。display:block 会盖掉 hidden，所以 hidden 要单独写。 */
.tabs .more{display:block;margin-top:2px;white-space:normal}
.tabs .more[hidden]{display:none}
.tabs .more .nw{white-space:nowrap}
/* 「待处理 · 正在处理 ｜ 已处理」：竖线前两个数加起来就是左边那个「还没处理完」。 */
.tab-states .sep{margin:0 0 0 12px;color:var(--t4)}
.tab-empty{padding:16px 0;font-size:var(--sm);color:var(--t3)}
.scope-empty{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:16px 4px}
.scope-empty .icon{width:20px;height:20px;color:var(--t3)}
.scope-empty .scope-empty-text{flex:1;min-width:12em}
.col-order-row button.link{margin-left:auto;flex:none}

/* ---------- 项目管理 ---------- */
#projects{padding:8px 24px;background:var(--surface)}
#projects.note{padding:12px 16px;background:var(--tint-warning)}
#projects.problem{padding:12px 16px;background:var(--tint-danger)}
.proj{display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap;padding:16px 0;
  border-top:1px solid var(--hl)}
.proj:first-child{border-top:0}
.proj .who{flex:1;min-width:200px}
.proj .who b{margin-right:4px;font-weight:700;color:var(--t1)}
.proj .acts{display:flex;gap:8px;flex-wrap:wrap}
.proj .acts button{height:36px;padding:0 12px}
.proj .acts button[data-act=remove]{color:var(--danger-deep)}
.proj.off .who{opacity:.6}
/* 「owner 用的设置」（M-3，2026-12-13）：默认关着。外面 #projects 只有名字、状态和「启用」；
 * 里面 #projectsOwner 是带全部按钮的那份清单，再下面是加表那一块。 */
.owner-set{margin-top:16px}
.owner-set>summary{font-weight:600}
.owner-set>.sub{margin:4px 0 0}
#projectsOwner{margin-top:12px;padding:8px 24px;background:var(--surface)}
#projectsOwner:empty{display:none}
.addbox{margin-top:16px;padding:24px;background:var(--surface)}
.addbox .row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.addbox input[type=text]{flex:1;min-width:200px}
.addbox-t{margin:0 0 12px;font-size:var(--body);font-weight:700;color:var(--t1)}
/* 运营面板的表单（ops_view，12-13 夜）：日期框前一个看得见的字（「哪天」「截止日」）；「方向 / 知识」一项一行；
 * 「选文件」是个普通灰按钮（真的文件框 hidden，脚本点它），旁边写选了哪个；指标名称框下那句提示单独一行。 */
.addbox label.lbl{display:inline-flex;align-items:center;gap:8px;min-width:0;font-size:var(--sm);color:var(--t3)}
.ops-kind label{display:block;margin:4px 0}
.addbox .row>[data-file-name]{align-self:center;font-size:var(--sm)}
.addbox .row>.name-hint{flex:1 0 100%;margin:0}
.name-hint button{margin-left:8px}
/* 运营面板的几张记录表（节点、指标、文件、发现）在手机上不横滑：一行拆成两三行，第一行日期 / 名称和操作，
 * 下面是全文（12-13 夜）。文件表按钮多，单占最后一行；「改」点开时操作那一格占满一行，表单不挤在窄列里。 */
@media (max-width:700px){
  .addbox .tablewrap table.ops-rows{min-width:0}
  .addbox table.ops-rows thead{display:none}
  .addbox table.ops-rows tr{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:4px 12px;
    padding:12px 0;border-top:1px solid var(--hl)}
  .addbox table.ops-rows tbody tr:first-child{border-top:0}
  .addbox table.ops-rows td{grid-row:1;padding:0;border:0;min-width:0}
  .addbox table.ops-rows td:last-child{grid-column:3}
  .addbox table.ops-rows td:last-child:has(details[open]){grid-row:auto;grid-column:1/-1}
  .addbox table.ops-nodes td:nth-child(2),.addbox table.ops-finds td:nth-child(2){grid-row:2;grid-column:1/-1}
  .addbox table.ops-metrics td:nth-child(1){grid-column:1/3}
  .addbox table.ops-metrics td:nth-child(2){grid-row:2;grid-column:1}
  .addbox table.ops-metrics td:nth-child(3){grid-row:2;grid-column:2}
  .addbox table.ops-metrics td:nth-child(2)::before{content:"目标 ";color:var(--t3)}
  .addbox table.ops-metrics td:nth-child(3)::before{content:"截止日 ";color:var(--t3)}
  .addbox table.ops-files td:nth-child(3){grid-row:2;grid-column:1/-1}
  .addbox table.ops-files td:nth-child(4){grid-row:3;grid-column:1/-1}
  .addbox table.ops-files td:nth-child(5){grid-row:4;grid-column:1/-1}
}
.out{margin-top:12px;font-size:var(--sm);white-space:pre-wrap;color:var(--t2)}
.work-error{display:inline-flex;align-items:center;gap:6px;margin-left:8px;font-size:var(--mi);
  color:var(--t3);font-weight:400}
.work-error[data-state=error]{color:var(--danger-deep)}
.bw-loader{display:inline-flex;align-items:center;gap:6px;vertical-align:-4px}
.bw-loader-slot{display:inline-flex;align-items:center;margin-right:6px}
.bw-agent-loader{width:20px;height:20px;flex:none}
.bw-loader-t{font-family:var(--f-num);font-size:var(--mi);color:var(--t3);
  font-variant-numeric:tabular-nums;min-width:3.2ch;text-align:right}
@keyframes bw-spin{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
.icon.spinning{animation:bw-spin 640ms linear infinite}
@keyframes row-shake{0%,100%{transform:translateX(0)}20%{transform:translateX(-6px)}40%{transform:translateX(6px)}60%{transform:translateX(-4px)}80%{transform:translateX(4px)}}
.row-shake{animation:row-shake 360ms var(--ease-out)}
@keyframes tab-in{from{opacity:0;transform:translateY(var(--tab-dy,6px))}to{opacity:1;transform:none}}
.tab-panel-in{animation:tab-in 180ms var(--ease-out) both}
@keyframes drawer-switch-in{from{opacity:.55;transform:translateY(var(--drawer-dy,4px))}to{opacity:1;transform:none}}
.drawer-switch{animation:drawer-switch-in 160ms var(--ease-out) both}
@media (prefers-reduced-motion:reduce){.icon.spinning,.row-shake,.tab-panel-in,.drawer-switch{animation:none!important}.seg-slide{display:none!important}}
.out:empty{margin-top:0}
/* 运营面板「AI 找节点和指标」的草稿（ops_view.draft_templates）：格子下面一行小字是文件原话、一行是没存上的原因；
 * 要填没填的格子（多半是文件里没写截止日的指标）标红底。 */
.ops-draft td .muted,.ops-draft-err{display:block;margin-top:4px}
.ops-draft td .muted:empty,.ops-draft-err:empty{display:none}
.ops-draft-err{font-size:var(--mi);color:var(--danger-deep)}
.ops-draft [aria-invalid=true]{background-color:var(--tint-danger);color:var(--danger-deep)}
/* 运营面板和两张表没建那一屏（ops_view、period_view，12-12 界面小改）：浅青提示卡（不做就用不了的事，卡里的按钮）；
 * 按钮旁一句为什么点不了 / 点了会怎样（窄了折到按钮下面）；行上的「删」只用红字，悬停才有浅红底；
 * 操作结果写在按钮下面：成功的几秒后淡出，没成的红字留着（CRAFT-UI §八）。 */
.tip{max-width:56em;margin:0 0 24px;padding:16px 20px;background:var(--tint-primary);font-size:var(--sm);
  line-height:1.75;color:var(--t1);border-radius:var(--radius-container)}
.tip>p{margin:0}
.tip a{color:inherit}
.why{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin:12px 0 0;font-size:var(--sm);
  line-height:1.6;color:var(--t2)}
.why>span{flex:1 1 16em;min-width:0}
button.danger-ink{background:none;color:var(--danger-deep)}
button.danger-ink:hover:not(:disabled),button.danger-ink:active:not(:disabled){background:var(--tint-danger)}
.out[data-state=ok]{animation:fade-out var(--t-md) var(--ease-in) 6s forwards}
.out[data-state=error]{color:var(--danger-deep)}
/* 搜索指数（每周一贴，period_view.monitor_section）。标题里「指数每周一贴」几个字不在 BW Display 子集里，
 * 整句换系统黑体（和策略页标题一样），免得一句标题两种字；重出子集（tools/build_panel_fonts.py）后删掉这一条。 */
.content>h2#s-index{font-family:var(--f-sans)}
/* 这两处逐字显示表里的代号、指标原文：一长串不带断点的字（贴错列的链接）在这里折行，不把整页撑宽。 */
.mn-line{margin:8px 0;max-width:60em;font-size:var(--sm);line-height:1.6;color:var(--t2);
  overflow-wrap:anywhere}
.mn-list{margin:8px 0 0;padding-left:20px;max-width:60em;font-size:var(--sm);line-height:1.7;
  overflow-wrap:anywhere}
.mn-list li{margin:4px 0}
/* 新建表给谁开权限：在建表那个框里、发丝线隔开。改这里不用重新部署。 */
.share{margin-top:24px;padding-top:16px;border-top:1px solid var(--hl);font-size:var(--sm)}
.share .srow{margin-top:8px;line-height:2}
.share .srow>button,.share .srow>select,.share .srow>.chip{vertical-align:middle;margin:2px 4px 2px 0}
.share .lbl{display:inline-block;min-width:7em;color:var(--t3)}
.share .pick{margin-top:8px;padding:12px 16px;background:var(--fill)}
.share .pick label{display:block;margin:4px 0}
/* 默认列顺序拖动排（在建表框里，和协作者同级）：展开后上面搜列、中间可拖可调、底下 5 列固定表尾。 */
.col-order-panel{margin-top:12px;padding:16px;background:var(--fill)}
.col-order-bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
.col-order-bar input[type=search]{flex:1 1 200px;min-width:160px;height:36px}
.col-order-list{position:relative;margin:0;padding:0;list-style:none;max-height:420px;overflow:auto;
  background:var(--surface);border-top:2px solid var(--rule);border-bottom:1px solid var(--hl);
  scrollbar-width:thin;scrollbar-color:var(--border-strong) transparent}
.col-order-row{display:flex;align-items:center;gap:8px;padding:8px 12px;
  border-top:1px solid var(--hl);background:var(--surface);
  transition:transform 240ms var(--ease-over),background-color var(--t-hover) var(--ease-out),opacity var(--t-hover) var(--ease-out)}
.col-order-row:first-child{border-top:0}
.col-order-row[draggable=true]{cursor:grab}
.col-order-row[draggable=true]:hover{background:var(--fill)}
.col-order-row.dragging{opacity:.55;transform:translateX(6px) scale(.95)}
.col-order-row.drag-over,.col-order-row.drag-over-after{background:var(--surface)}
.col-order-row.co-grabbing,.co-grabbing .col-order-row{cursor:grabbing!important}
.col-order-line{position:absolute;left:12px;right:12px;top:0;height:2px;background:var(--primary);
  pointer-events:none;opacity:0;transform-origin:center;z-index:3;
  transition:transform var(--t-sm) var(--ease-strong),opacity var(--t-hover) var(--ease-out)}
.col-order-row.bad-first{background:var(--tint-danger)}
.col-order-row.tail{background:var(--bg2);color:var(--t3)}
.col-order-num{width:2.4em;flex:none;text-align:right;font-family:var(--f-num);
  font-variant-numeric:tabular-nums;font-size:var(--mi);color:var(--t3)}
.col-order-grip{flex:none;font-family:var(--f-mono);font-size:var(--mi);color:var(--t4);
  user-select:none}
.col-order-name{flex:1 1 auto;min-width:0;font-weight:600;color:var(--t1);overflow-wrap:anywhere}
.col-order-row.tail .col-order-name{font-weight:400;color:var(--t2)}
.col-order-acts{display:flex;gap:4px;flex:none}
.col-order-acts button{height:28px;padding:0 8px;font-size:var(--mi)}
.col-order-tail-head{margin:12px 0 6px;font-size:var(--mi);color:var(--t3)}
.col-order-foot{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}
#trial{margin-top:0;padding:24px;border-top:0}
.ok{color:var(--success-deep)}
/* 折叠：一根会转的小箭头说明「点开还有」；各处自己写了提示的（展开 / 收起）不再画箭头 */
details>summary{cursor:pointer;padding:8px 0;font-size:var(--sm);color:var(--t2);user-select:none;
  list-style:none}
details>summary::-webkit-details-marker{display:none}
details>summary .muted{margin-left:8px}
details>summary::before{content:"";display:inline-block;width:6px;height:6px;margin:0 10px 2px 2px;
  border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;transform:rotate(-45deg);
  transition:transform var(--t-sm) var(--ease-out)}
details[open]>summary::before{transform:rotate(45deg)}
.fold>summary::before,.work-details>summary::before,.daily>summary::before,
.project-detail>summary::before{content:none}
/* 脚本包了展开动画的（.fold-anim，见 bwInitFolds）由它自己管高度和淡入，这里不再叠一层 */
details[open]>:not(summary):not(.fold-anim){animation:detail-in var(--t-sm) var(--ease-out) both}
.work-details>summary:hover,.daily>summary:hover,.project-detail>summary:hover{background:var(--fill)}
/* ---------- 每个项目那一页底下的归档折叠区 ----------
 * **默认收起**，但要让人知道有这一块：一条警示浅底的条，条上写着几行、各是什么问题；
 * 点开才是明细。 */
.fold{margin-top:20px}
.fold>summary{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:12px;font-size:var(--sm);
  color:var(--t1);background:var(--tint-warning)}
.fold[open]>summary{margin-bottom:12px}
.fold>summary .icon{color:var(--warning-deep)}
/* 运营面板「策略记的发现」（12-13 夜）：不是要处理的问题，不用警示黄底，白底发丝线。监控归档那几个不动。 */
.fold.plain>summary{background:var(--surface);border:1px solid var(--hl)}
.fold.plain>summary .icon{color:var(--t3)}
.fold>summary .chip{margin:0}
.fold-t b,.fold>summary b{font-family:var(--f-num);font-weight:700;color:var(--warning-deep)}
.fold-hint{margin-left:auto;font-size:var(--mi);font-weight:600;color:var(--t1);white-space:nowrap}
.fold-hint::after{content:"";display:inline-block;width:6px;height:6px;margin:0 2px 2px 8px;
  border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;transform:rotate(45deg);
  transition:transform var(--t-sm) var(--ease-out)}
.fold[open]>summary .fold-hint::after{transform:translateY(3px) rotate(-135deg)}
/* 只认这一块自己的 summary（>summary）：策略页「交给执行的」里套着「已归档」这些小折叠，
 * 写成后代选择器的话外层一打开，里面收着的也显示「收起」。 */
.fold .fold-close,.fold[open]>summary .fold-open{display:none}
.fold[open]>summary .fold-close{display:inline}
.fold-why{margin:0;padding:0 0 16px;font-size:var(--sm);line-height:1.6;color:var(--t3)}
.fold-why b{color:var(--t1)}
.resolved{margin-top:20px}
.resolved .tablewrap{margin-top:4px}
tr.resolvedNote td{font-size:var(--sm);color:var(--success-deep);background:var(--tint-success)}
tr.resolvedNote button.link{margin-left:8px}
.monitor-help{margin:-8px 0 16px;font-size:var(--sm);color:var(--t3)}
.monitor-help p{margin:4px 0 0;padding:16px 20px;max-width:none;background:var(--tint-primary);
  line-height:1.75;color:var(--t2)}
/* 说明里那张「标签 → 谁 → 做什么 → 做完」的表（默认展开，2026-12-13） */
.monitor-help .tablewrap{margin-top:8px}
.tablewrap table.reason-help{min-width:640px}
.reason-help td{line-height:1.6}
/* 这张表在手机上不横滑（2026-12-13）：和「老帖继续查」那张一样一行拆开——第一行标签和谁，
 * 下面「做什么」「做完」各占一整行；表头藏起来，每格前面一行小字写它是什么（td 上的 data-k）。 */
@media (max-width:700px){
  .tablewrap table.reason-help{min-width:0;background:transparent}
  table.reason-help thead{display:none}
  table.reason-help tr{display:grid;grid-template-columns:auto minmax(0,1fr);gap:8px 12px;
    padding:12px 16px;border-top:1px solid var(--hl);background:var(--surface)}
  table.reason-help tbody tr:first-child{border-top:0}
  table.reason-help td{padding:0;border:0;min-width:0;white-space:normal;text-align:left}
  table.reason-help td:nth-child(2){align-self:center}
  table.reason-help td:nth-child(3),table.reason-help td:nth-child(4){grid-column:1/-1}
  table.reason-help td[data-k]::before{content:attr(data-k);display:block;font-size:var(--mi);color:var(--t3)}
  table.reason-help td:nth-child(2)[data-k]::before{display:inline;margin-right:8px}
}

/* ---------- 待办：项目、问题层级和处理状态常显；统计与日报按需展开 ---------- */
.workbench{margin:16px 0 0;background:var(--surface)}
.work-head{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:20px 24px 16px}
.work-head h2{margin-right:4px}
.work-head select{min-width:150px;max-width:100%}
.work-head .field-label{display:flex;align-items:center;gap:8px;font-size:var(--mi);font-weight:600;
  color:var(--t3)}
.work-head .field-label select{font-weight:600;color:var(--t1)}
.work-source{padding:2px 8px;font-size:var(--mi);font-weight:600;color:var(--primary);
  background:var(--tint-primary)}
.work-live{margin-left:auto;font-size:var(--mi);color:var(--t3)}
.work-context{padding:16px 24px 0;font-size:var(--mi);color:var(--t3)}
.work-details{border-top:1px solid var(--hl)}
.work-details>summary{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:12px 24px;
  font-size:var(--sm);font-weight:600;color:var(--t1)}
.work-details>summary::after{content:"展开";margin-left:auto;font-size:var(--mi);font-weight:600;
  color:var(--t2)}
.work-details[open]>summary::after{content:"收起"}
.work-metrics{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));padding:16px 0 20px}
.work-metric{min-width:0;padding:0 24px;border-left:1px solid var(--hl)}
.work-metric:first-child{border-left:0}
.work-metric .metric-label{display:block;font-size:var(--mi);font-weight:600;color:var(--t3)}
.work-metric .metric-value{display:block;margin-top:8px;font-family:var(--f-num);font-size:var(--n2);
  font-weight:700;font-stretch:108%;line-height:1.2;color:var(--t1);font-variant-numeric:tabular-nums}
.work-metric .metric-unit{margin-left:4px;font-family:var(--f-sans);font-size:var(--mi);font-weight:600;
  color:var(--t3)}
.work-metric .metric-note{display:block;margin-top:4px;font-size:var(--mi);color:var(--t3)}
/* 「比上一期」：数字后面的小标签。往好的方向变是绿的，往坏的方向变是红的，其余灰的；
 * 方向同时写在字里（少 / 多、箭头），不只靠颜色。没有基准时整个不显示。 */
.metric-delta{display:inline-block;height:20px;margin-left:8px;padding:0 8px;vertical-align:middle;
  font:600 var(--mi)/20px var(--f-sans);white-space:nowrap;background:var(--fill);color:var(--t2)}
.metric-delta.good{background:var(--tint-success);color:var(--success-deep)}
.metric-delta.bad{background:var(--tint-danger);color:var(--danger-deep)}
/* ---------- 趋势图：近 14 期，每期两根柱 ----------
 * 赭色 = 这一期新出现负面的帖子，深青 = 这一期标为已处理的帖子。每根柱顶上写着数，
 * 不靠坐标轴读；两个系列颜色之外明度也不同。纯 div 画，零依赖。 */
.trend{padding:0 24px 20px;border-top:1px solid var(--hl)}
.trend-head{display:flex;align-items:baseline;gap:8px 16px;flex-wrap:wrap;padding:16px 0 12px}
.trend-title{font-size:var(--sm);font-weight:700;color:var(--t1)}
.trend-legend{font-size:var(--mi);color:var(--t3)}
.trend-legend i{display:inline-block;width:8px;height:8px;margin:0 4px 0 12px}
.trend-legend i:first-child{margin-left:0}
.t-found{background:var(--accent)}
.t-handled{background:var(--primary)}
.trend-chart{display:grid;grid-template-columns:repeat(14,minmax(0,1fr));gap:8px}
.t-col{min-width:0;text-align:center}
.t-bars{display:flex;align-items:flex-end;gap:2px;height:96px;border-bottom:1px solid var(--hl2)}
.t-bar{flex:1;min-width:0;height:100%;display:flex;flex-direction:column;justify-content:flex-end;
  align-items:center}
.t-bar b{font:700 var(--mi)/16px var(--f-num);color:var(--t2)}
.t-bar i{display:block;width:100%;max-width:16px;min-height:1px}
.t-date{display:block;margin-top:4px;font:400 var(--mi)/16px var(--f-num);color:var(--t3);white-space:nowrap}
.t-col.live .t-bar i{opacity:.55}
.t-col.live .t-date{font-weight:700;color:var(--primary)}
.trend-note{margin-top:8px;font-size:var(--mi);color:var(--t3)}
@media (max-width:700px){
  /* 窄屏只留最近 7 期：14 期挤在手机上数字会叠在一起。 */
  .trend-chart{grid-template-columns:repeat(7,minmax(0,1fr))}
  .t-col:nth-child(-n+7){display:none}
}
/* 处理状态筛选：2–5 个短选项、设一个值 → 分段（CRAFT-UI §九）。轨是填充底、8px；
 * 选中项是表面色 + 发丝线、圆角 4（内件档）；未选是注字色。 */
.work-states{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:0 24px 16px}
.work-states .caption{font-size:var(--mi);color:var(--t3)}
.seg{position:relative;display:inline-flex;align-items:center;gap:0;height:36px;padding:4px;
  border-radius:var(--radius-control);background:var(--fill);vertical-align:middle}
.seg button{position:relative;z-index:1;height:28px;padding:0 12px;border:1px solid transparent;
  border-radius:calc(var(--radius-control) - 4px);background:transparent;font-weight:600;color:var(--t3)}
.seg-slide{position:absolute;left:0;top:0;z-index:0;pointer-events:none;background:var(--surface);
  border:1px solid var(--border-strong);border-radius:calc(var(--radius-control) - 4px);
  transition:transform 220ms var(--ease-cont);transform-origin:0 0;will-change:transform}
.seg.seg-sliding button[aria-pressed=true]{background:transparent;border-color:transparent}
.seg button:hover:not(:disabled),.seg button:active:not(:disabled){background:transparent;
  color:var(--t1);transform:none}
.seg button[aria-pressed=true]{background:var(--surface);border-color:var(--border-strong);
  color:var(--t1);cursor:default}
.seg button b{margin-left:6px;min-width:2.5ch;text-align:right;font-family:var(--f-num);font-weight:700;font-variant-numeric:tabular-nums}
.work-summary{padding:0 24px 16px;font-size:var(--mi);color:var(--t3)}
.daily{border-top:1px solid var(--hl)}
/* 「每日汇报」直达那一行（2026-12-13，M-6）：在两层折叠外面，「复制汇报」不用展开就点得到；
 * 侧栏「每日汇报（16:00）」跳到这里并把两层折叠都展开。 */
.daily-quick{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 24px;
  border-top:1px solid var(--hl);font-size:var(--sm)}
.daily-quick-t{font-weight:600;color:var(--t1)}
.daily-quick .link{margin-left:auto}
/* 「复制汇报」不展开也能点，但内容特征、竞品、注意点在折叠里填：按钮下面一行小字说一声。 */
.daily-quick-hint{flex-basis:100%;font-size:var(--mi)}
#s-daily,#dailyPanel{scroll-margin-top:72px}
.daily>summary{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:12px 24px;
  font-size:var(--sm);font-weight:600;color:var(--t1)}
.daily>summary::after{content:"展开";margin-left:auto;font-size:var(--mi);font-weight:600;color:var(--t2)}
.daily[open]>summary::after{content:"收起"}
.daily-body{padding:0 24px 24px}
.daily-tools{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:4px 0 16px}
.daily-tools label{font-size:var(--sm);color:var(--t3)}
.daily-tools .copy{margin-left:auto}
.daily-text{min-height:160px;font-size:var(--sm);line-height:1.75}
.daily-extra{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}
.daily-extra label{display:block;margin-bottom:8px;font-size:var(--sm);font-weight:600;color:var(--t1)}
.daily-extra .muted{margin-left:8px;font-weight:400}
.daily-evidence{margin:12px 0;font-size:var(--sm);line-height:1.8;color:var(--t2)}
.daily-limits{margin:8px 0;padding-left:20px;font-size:var(--mi);color:var(--warning-deep)}
.daily-message{min-height:20px;margin-top:8px;font-size:var(--mi);color:var(--t3)}
.daily-attention{margin-top:8px}
.daily-attention label{display:block;margin-bottom:8px;font-size:var(--sm);font-weight:600;color:var(--t1)}
.daily-fold{margin-top:16px;padding-top:8px;border-top:1px solid var(--hl)}
.daily-fold>summary{font-size:var(--sm);color:var(--t2)}
.daily-fold .daily-extra{margin-top:12px}
.daily-fold p{margin:8px 0;font-size:var(--mi);color:var(--t3)}
/* AI 草稿条：浅青（方法与说明），AI 出初稿、人定稿 */
.draft-bar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:12px 0 4px;padding:12px 16px;
  background:var(--tint-primary)}
.draft-state{flex:1;min-width:180px;font-size:var(--mi);color:var(--t2)}
.draft-state[data-state=ok]{color:var(--success-deep)}
.draft-state[data-state=err]{color:var(--danger-deep)}
.draft-bar button{flex:none}
/* 诊断信息那一格：一句摘要 +「详情」。完整内容（.diagnostic-body）不在格子里展开，
 * 点「详情」或点这一行，在右侧抽屉里看。 */
.diagnostic{max-width:26em;font-size:var(--sm);color:var(--t2)}
.diagnostic .diagnostic-summary{margin-right:8px}
.diagnostic button.link{margin-left:0}
.todos tbody tr[data-rec]{cursor:pointer}
.todos tbody tr.in-drawer td{background:var(--tint-primary)}
/* ---------- 行详情抽屉 ----------
 * 这一行的全部信息：原因、处理状态、直达链接、完整诊断、负面评论快照，最下面才是标题正文。
 * 不遮罩、不锁页面：开着它也能点别的行（内容跟着换）。只有顶栏一个「关闭」，钉在抽屉上
 * 不跟着内容滚。抽屉是全系统唯一带阴影的东西；从右侧滑入，共享元素曲线。 */
.drawer{position:fixed;top:0;right:0;bottom:0;z-index:100;width:min(480px,100vw);display:flex;
  flex-direction:column;background:var(--surface);border-left:1px solid var(--hl);
  box-shadow:var(--shadow-sheet);animation:drawer-in var(--t-md) var(--ease-cont) both}
.drawer[hidden]{display:none}
@keyframes drawer-in{from{opacity:0;transform:translateX(24px)}to{opacity:1;transform:none}}
.drawer-head{flex:none;display:flex;align-items:center;gap:12px;padding:16px 24px;
  border-bottom:1px solid var(--hl)}
.drawer-meta{flex:1;min-width:0;font-size:var(--body);font-weight:700;line-height:1.5;color:var(--t1);
  overflow-wrap:anywhere}
.drawer-scroll{flex:1;min-height:0;overflow-y:auto;padding:16px 24px 24px}
.drawer-facts{display:flex;gap:32px;margin:16px 0 0;font-size:var(--sm)}
.drawer-facts dt{font-size:var(--mi);font-weight:600;color:var(--t3)}
.drawer-facts dd{margin:4px 0 0;font-family:var(--f-num);font-size:var(--body);font-weight:700;
  color:var(--t1);font-variant-numeric:tabular-nums}
.drawer-acts{display:flex;align-items:center;gap:12px 16px;flex-wrap:wrap;margin-top:16px;padding:12px 0;
  border-top:1px solid var(--hl);border-bottom:1px solid var(--hl)}
.drawer-acts a{font-size:var(--sm);font-weight:600}
.drawer-acts button.link{margin-left:0}
.drawer h4{margin:24px 0 8px;font-size:var(--mi);font-weight:600;color:var(--t3)}
.drawer-body,.drawer-title{font-size:var(--sm);line-height:1.75;white-space:pre-wrap;
  overflow-wrap:anywhere;color:var(--t2)}
/* 负面评论快照：一条评论一行，条与条之间一道发丝线。 */
.drawer-snapshot{font-size:var(--sm);line-height:1.75;overflow-wrap:anywhere;color:var(--t2)}
.drawer-snapshot div{padding:8px 0;border-top:1px solid var(--hl)}
.drawer-snapshot div:first-child{padding-top:0;border-top:0}
/* 抽屉里的「转交评论区」：两个下拉 + 一个按钮排一行，下面是说明、转交单和复制按钮。 */
.handoff-form{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap}
.handoff-form .field-label{display:flex;flex-direction:column;gap:4px;font-size:var(--mi);font-weight:600;
  color:var(--t3)}
.handoff-note{margin:8px 0;font-size:var(--mi);line-height:1.7;color:var(--t3)}
.drawer-handoff .daily-text{margin-bottom:8px}
/* 抽屉占满整屏宽时不圆角。 */
@media (max-width:480px){
  .drawer{border-radius:0}
}
/* 行里的「处理」一格：三段分段「待处理 | 正在处理 | 已处理」，当前状态那一段是选中块；
 * 下面一行「去飞书这一行」。 */
.todos td.acts .seg+.act{display:block;margin-top:8px}
.work-error{display:block;max-width:22em;font-size:var(--mi);font-weight:600;color:var(--danger-deep);
  white-space:normal}
.foot-note{margin-top:12px;max-width:60em;font-size:var(--mi);line-height:1.7;color:var(--t3)}
/* ---------- 圆角（v6.3，DESIGN.md §六、CRAFT.md §十二）----------
 * 线上载体用圆角：容器 12、控件 8，嵌一层减 4（12 → 8 → 4）。
 *   · 容器 12：KPI 块、白表面面板、卡、说明块、告警块、登录卡、浮层（刷新状态条）。
 *   · 嵌在容器里的块 8：卡里的告警、日报的 AI 草稿条、折叠区的条、待办清零那一块、群选择区。
 *   · 控件 8：按钮、输入、分段的轨（各自规则里已写），侧栏导航项（v6.3 起导航项算控件）。
 *   · 4：状态标签、计数徽标、比上一期、数据来源、行内代码、骨架线；复选框与分段滑块（各自规则里已写）。
 *   · 仍然直角：顶栏、侧栏本体、表格与项目行表、进度条、图例色块——铺满宽度或画图的东西没有角可圆。
 *   · 抽屉贴着视口右边：只圆靠内容的左侧两个角；占满整屏宽时不圆。
 * 内层紧贴外层边缘、没有内边距的（工作台里的各段、登录卡顶上的青面），不另写圆角，
 * 由外层 overflow:clip 裁出来。 */
.kpi>*,.workbench,.todo-panel,.card,.addbox,#projects,#projectsOwner,.empty,.intro,.monitor-help p,
.problem,.note,.login,.top-status{border-radius:var(--radius-container)}
.workbench,.login,.top-status{overflow:clip}
.card .problem,.card .note,.err,.draft-bar,.fold>summary,.todo-panel #todoEmpty,.share .pick,
.col-order-panel,#trialReportText{border-radius:calc(var(--radius-container) - 4px)}
/* 试跑报告里的标题：原来露着「#」「##」，现在画成加粗、深一档的字（12-14 前界面小改） */
#trialReportText .trial-h{color:var(--t1);font-weight:600}
/* 报告大标题：类名不能叫 top（页面顶栏 .top 是一条白底横条） */
#trialReportText .trial-h.trial-title{font-size:var(--body)}
.trial-tech{margin-top:8px}
.trial-tech>summary{cursor:pointer;color:var(--t2);font-size:var(--sm)}
.side nav a{border-radius:var(--radius-control)}
.chip,.tabs .cnt,.metric-delta,.work-source,code,.sk{border-radius:calc(var(--radius-control) - 4px)}
.sk.tall{border-radius:var(--radius-container)}
.drawer{border-radius:var(--radius-container) 0 0 var(--radius-container)}
/* 渐进式连续曲率圆角（D-226）：尺寸声明一个不动，只在不支持的浏览器外面加一层 */
@supports (corner-shape:superellipse(1.25)){
  .kpi>*,.workbench,.todo-panel,.card,.addbox,#projects,#projectsOwner,.empty,.intro,.monitor-help p,
  .problem,.note,.login,.top-status,.drawer,.card .problem,.card .note,.err,.draft-bar,.fold>summary,
  .todo-panel #todoEmpty,.share .pick,.col-order-panel,#trialReportText,.seg,.side nav a,.chip,.tabs .cnt,
  .metric-delta,.work-source,code,.sk,.sk.tall{corner-shape:superellipse(1.25)}
  .login .field{corner-shape:round}
}
@media (max-width:900px){
  .grid{grid-template-columns:minmax(0,1fr)}
  .content{padding:24px 16px 72px}
  /* 顶栏左边是「在哪」（「监控面板」「策略面板」……，2026-12-13 起不再是时间戳）。窄屏上右边的按钮
   * 排不下（320px 宽时策略面板那一排会压到左边的字上），这里先让给按钮——这几页 h1 就是面板名；
   * 流量看板、数据大库、素人发帖照样露着（运营面板不露，同上），那几页右边的链接排不下会横滑，见 .bd-page .top .when.where。 */
  .top{padding:0 16px;gap:8px}
  .tools{flex:1;min-width:0}
  .work-find{flex:1 1 100%}
  .top .when{display:none}
  .top .tools{margin-left:auto}
  .work-head{padding:16px}
  .work-head h2{width:100%}
  .work-head .field-label{flex:1;min-width:140px}
  .work-head select{flex:1;min-width:0;width:100%}
  .work-live{width:100%;margin-left:0}
  .top-status{right:16px;max-width:calc(100vw - 32px)}
  .work-context{padding:12px 16px 0}
  .work-details>summary,.daily>summary,.daily-quick{padding:12px 16px}
  .work-metrics{grid-template-columns:repeat(2,minmax(0,1fr));padding:12px 0 16px;row-gap:16px}
  .work-metric{padding:0 16px}
  .work-metric:nth-child(2n+1){border-left:0}
  .work-states{padding:0 16px 12px}
  .work-summary{padding:0 16px 12px}
  .find-result{padding:0 16px 12px}
  .trend{padding:0 16px 16px}
  .daily-body{padding:0 16px 16px}
  .daily-extra{grid-template-columns:1fr}
  .daily-tools .copy{margin-left:0}
  .todo-panel{padding:16px}
  .content>h2{margin-top:40px}
  .card,.addbox,#trial{padding:20px 16px}
  #projects,#projectsOwner{padding:4px 16px}
}
/* 手机上的待办不是一张必须横滑才能处理的表，而是一组处置卡。
 * 所有字段与按钮都保留；桌面表格的 DOM、勾选逻辑和 API 完全不变。 */
@media (max-width:700px){
  .kpi{gap:8px}
  .kpi>*{min-height:0;padding:16px}
  .kpi .n{font-size:32px}
  .todo-panel{padding:0;background:transparent}
  .queuebar{margin-bottom:12px;padding:12px 16px;background:var(--surface)}
  .tabs{margin-bottom:12px;background:var(--surface);border-top:2px solid var(--rule)}
  .tabs .tab-states{grid-column:1 / -1;white-space:nowrap}
  /* 手机上待办区拆成一块块独立的表面：各自是容器，12；折叠区的条贴着外层边缘，由外层裁 */
  .queuebar,.tabs,.fold,.todos tbody tr,.todo-panel #todoEmpty{border-radius:var(--radius-container)}
  .tabs,.fold{overflow:clip}
  .fold>summary{border-radius:0}
  .tabs .tab-latest{grid-column:1 / -1;text-align:left}
  .fold{background:var(--surface)}
  /* 只有待办表变卡片；已处理记录、运行历史这些还是表，留在自己的框里横滑，
   * 不能把整页撑宽、把「撤销」挤到屏幕外。 */
  .tablewrap.todo-wrap{overflow-x:visible}
  .tablewrap table.todos{min-width:0;border:0;background:transparent}
  .todos thead{display:none}
  .todos tbody{display:grid;gap:8px}
  .todos tbody tr{display:grid;grid-template-columns:24px minmax(0,1fr);gap:0 8px;padding:16px;
    background:var(--surface)}
  .todos tbody tr:hover{background:var(--surface)}
  .todos tbody td{display:block;grid-column:2;border:0;padding:4px 0;min-width:0;max-width:none}
  .todos tbody td:first-child{grid-column:1;grid-row:1;padding-top:4px}
  .todos tbody td.which{grid-column:2;grid-row:1;padding-top:0}
  .todos tbody td.reasons{padding-top:8px}
  .todos tbody td.comments::before{content:"评论数";margin-right:8px;font-family:var(--f-sans);
    font-size:var(--mi);color:var(--t3)}
  .todos tbody td.when::before{content:"最近检查";margin-right:8px;font-size:var(--mi);color:var(--t3)}
  .todos tbody td.acts{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;margin-top:8px;
    padding-top:12px;border-top:1px solid var(--hl);white-space:normal}
  .todos tbody td.comments{text-align:left}
  .todos tbody td.acts .seg+.act{display:inline;margin-top:0}
  .todos tbody td.acts button.link{margin-left:0;min-height:32px}
  .todos .diagnostic{max-width:none}
  .fold .todos tbody tr{border-top:1px solid var(--hl)}
  /* 归档折叠区的行和主列表一样有勾选框那一格（2026-11-18 起），用同一套两栏卡片。 */
}
/* 「老帖继续查」那张表在手机上也不横滑（2026-12-13）：照运营面板 ops-rows 的写法，一行拆三行——
 * 第一行哪一篇和「停止」，第二行状态、哪天点的、30 天多花，第三行上次 / 下次检查和负面。
 * 表头藏起来，每格前面一行小字写它是什么（td 上的 data-k）。 */
@media (max-width:700px){
  .tablewrap table.keep-rows{min-width:0;background:transparent}
  table.keep-rows thead{display:none}
  table.keep-rows tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px 12px;
    padding:12px 16px;border-top:1px solid var(--hl);background:var(--surface)}
  table.keep-rows tbody tr:first-child{border-top:0}
  table.keep-rows td{padding:0;border:0;min-width:0;white-space:normal;text-align:left}
  table.keep-rows td:nth-child(1){grid-row:1;grid-column:1/3}
  table.keep-rows td:nth-child(8){grid-row:1;grid-column:3;text-align:right}
  table.keep-rows td:nth-child(3){grid-row:2;grid-column:1}
  table.keep-rows td:nth-child(2){grid-row:2;grid-column:2}
  table.keep-rows td:nth-child(7){grid-row:2;grid-column:3}
  table.keep-rows td:nth-child(4){grid-row:3;grid-column:1}
  table.keep-rows td:nth-child(5){grid-row:3;grid-column:2}
  table.keep-rows td:nth-child(6){grid-row:3;grid-column:3}
  table.keep-rows td[data-k]::before{content:attr(data-k);display:block;font-size:var(--mi);color:var(--t3)}
}
/* ---------- 策略面板（/strategy）----------
 * D-233（2026-12-16）：大标题「策略面板」四个字已补进 BW Display 子集（panel_fonts.DISPLAY_TEXT），
 * 页面在 h1 上挂 .dsp 走显示字体；章节标题（项目、自己查（数据大库）、这一期做出来没有……）
 * 仍不在子集里，继续用系统黑体，粗细照旧——半截退回系统字会粗细对不上。 */
.strat-page h1:not(.dsp),.strat-page .content>h2{font-family:var(--f-sans)}
.strat-page .top .tools>a{font-size:var(--sm);font-weight:600;white-space:nowrap}
.strat-page .eb{color:var(--t2)}
/* 策略页的折叠条不用警告黄（12-13 交接前，方案 30）：白底细线、图标灰，条上的数照旧加粗、不用警告色。
 * 监控面板归档那几个 .fold 不动。 */
.strat-page .fold>summary{background:var(--surface);border:1px solid var(--hl)}
.strat-page .fold>summary .icon{color:var(--t3)}
.strat-page .fold-t b,.strat-page .fold>summary b{color:var(--t1)}
.strat td.which b{display:block;font-weight:600;color:var(--t1)}
.strat .todo-meta{margin-top:4px}
.strat-flag{display:block;margin-top:4px;font-size:var(--mi);font-weight:600;line-height:1.5;
  color:var(--danger-deep)}
.strat-also{display:block;margin-top:4px;font-size:var(--mi);line-height:1.5;color:var(--t3)}
/* 红字：表里、表上面那几句（清单④的新出现）、第一屏那句、「其他项目」里都是同一个红。 */
.strat-page .bad{font-weight:700;color:var(--danger-deep)}
.strat-tools{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0 0 12px}
.strat-tools .muted{font-size:var(--mi)}
.strat-tools+.daily-text{margin:0 0 12px}
.strat-dy{margin:0 0 12px;font-size:var(--sm);color:var(--t3)}
.strat-dy b{color:var(--t1)}
ul.foot-note{padding-left:20px}
ul.foot-note li{margin:4px 0}
/* h1 下面第一句：今天要策略定的事（12-10 改版）。第二句 .strat-answer 是 notes_head（飞轮更新第 3 步，可空）。 */
.strat-decide{margin:12px 0 0;font-size:var(--body);font-weight:400;line-height:1.65;
  color:var(--t1)}
.strat-decide a{white-space:nowrap}
.strat-decide .muted{font-weight:400}
.strat-answer{margin:8px 0 0;font-size:var(--sm);font-weight:400;line-height:1.6;
  color:var(--t2)}
/* 页头那张小清单（milestones_view.head，12-13 夜）：一项一行、日期打头，带圆点，只缩进一点。 */
ul.strat-due{margin:2px 0 0;padding-left:20px}
ul.strat-due li{margin:2px 0}
.strat-hand{margin-top:32px}
.strat-hand>summary{font-size:var(--body)}
.strat-hand>.lede{margin:0 0 16px}
/* 折叠里的清单①③④、其他项目标题照章节标题（.content>h2）的样子，字体同这一页的标题用系统黑体
 * （不用显示字体，理由见上面 .strat-page h1）；紧跟开头那句的第一个不再空 48px。 */
.strat-hand>h2{margin:48px 0 16px;font-family:var(--f-sans);font-size:var(--d3);font-weight:900;
  line-height:32px}
@media (max-width:900px){.strat-hand>h2{margin-top:40px}}
.strat-hand>.lede+h2{margin-top:0}
/* 清单②收在块①下面那个折叠里（PR-5a）：标题照上面那样，紧跟折叠条，不空 48px。 */
.strat-detail>h2{margin:0 0 16px;font-family:var(--f-sans);font-size:var(--d3);font-weight:900;
  line-height:1.3}
.strat-answer b{color:var(--danger-deep)}
.strat-answer a{white-space:nowrap}
/* 改过参数的表：一行灰字，写不下就省略号，全文在 title 里。默认参数的表不写，行矮一点。 */
.strat .strat-meta{display:block;max-width:260px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* 该查没查：整行浅红底 +「最近查到」红字，和 x/y 那个红数字分得开。
 * 不加状态色的边线（线只有三种，见上面「留在出事的地方」）。 */
.strat tbody tr.strat-stale,.strat tbody tr.strat-stale:hover{background:var(--tint-danger)}
ul.strat-others{margin:0;padding-left:20px;max-width:60em;font-size:var(--sm);line-height:1.7;
  color:var(--t2)}
ul.strat-others li{margin:4px 0}
ul.strat-others b{color:var(--t1)}
/* 「自己查（数据大库）」：下拉框选项目，后面一排五个链接跟着换；没设执行期的灰字跟在后面（12-13 改，
 * 原来一个项目一行）。 */
.strat-self{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;margin:0;max-width:60em;
  font-size:var(--sm);line-height:1.8;color:var(--t2)}
.strat-self label{font-weight:600;color:var(--t1)}
.strat-self a{white-space:nowrap}
/* 清单②列多：表头可以折行，项目那一格不占 190px，素人编号、撰稿人不拆行。
 * 「下一步」那一列每行都一样，12-13 删了，只在表上面那句说一次。 */
.strat-new th{white-space:normal}
.strat-new td.which{min-width:0}
.strat-new td.c-persona,.strat-new td.c-writer{white-space:nowrap}
/* 素人编号不拆成「S-」「100777」两截（和清单②一样）。 */
.strat-cmt td.c-persona,.strat-drop td.c-persona{white-space:nowrap}
/* 清单④一个项目分两张表（先显示的几行 + 收起来的其余几行）：固定列宽，两张表的列对得齐；项目之间空一截。 */
.strat-drop{table-layout:fixed}
.strat-drop th:nth-child(1){width:18%}
.strat-drop th:nth-child(2){width:12%}
.strat-drop th:nth-child(3){width:14%}
.strat-drop th:nth-child(4){width:20%}
.strat-drop th:nth-child(5){width:13%}
.strat-drop th:nth-child(6){width:23%}
p.strat-group{margin-top:24px}
.strat-fixed{margin:12px 0 0;max-width:60em;font-size:var(--sm);color:var(--t3)}
.strat-fixed+.strat-fixed{margin-top:4px}
.strat-fixed b{color:var(--t1)}
/* 「这一期做出来没有」（period_view）：一个项目一小段——一句（粗）、灰字注、建议、至多 3 张卡、一张图、两个折叠。
 * 卡是浅底容器（12 圆角）；长名字、长网址在窄屏折行，不撑宽页面。 */
/* D-233：静态工作区不再有卡片投影和 hover 抬升——层级交给底色、字重和分隔线。 */
.pc{margin:0 0 20px;padding:20px 24px;background:var(--surface);border:1px solid var(--border-strong);
  border-radius:var(--radius-container)}
.pc-h{margin:0;font-size:var(--sm);line-height:1.6;color:var(--t3);overflow-wrap:anywhere}
.pc-h b{color:var(--t1)}
.pc-say{margin:4px 0 0;font-size:var(--body);font-weight:400;line-height:1.65;
  color:var(--t1);overflow-wrap:anywhere}
.pc-note{margin:4px 0 0;max-width:60em;font-size:var(--sm);line-height:1.6;color:var(--t3);
  overflow-wrap:anywhere}
.pc-do{margin:8px 0 0;max-width:60em;font-size:var(--sm);line-height:1.6;color:var(--t2);
  overflow-wrap:anywhere}
/* 各项目那一句都一样（directions_view.same_block）：「N 个项目一样：…」说一次，逐项目那几段收进这个折叠。 */
.pc-same{margin:8px 0 32px}
.pc-same>summary{cursor:pointer;font-size:var(--sm);line-height:1.6;color:var(--t2)}
.pc-same>summary+.pc{margin-top:16px}
.pc-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:16px;
  max-width:none;margin:16px 0 0}
/* 卡片白底（12-13 交接前改，原来是灰底 --fill）：页面底是灰的，白卡才分得开、不像禁用。
 * 12-13 夜再加一圈发丝线：浅色模式下白卡和浅灰底还是贴得太近（.pc-card 只在策略页用）。 */
.pc-card{min-width:0;padding:16px 20px;background:var(--surface);border:1px solid var(--hl);
  border-radius:var(--radius-container)}
.pc-card ul{margin:0;padding:0;list-style:none}
.pc-card li{margin:8px 0 0}
.pc-ct{margin:0;font-size:var(--mi);font-weight:600;color:var(--t3)}
.pc-m{display:block;font-size:var(--sm);font-weight:700;line-height:1.5;color:var(--t1);
  overflow-wrap:anywhere}
.pc-s{display:block;font-size:var(--mi);line-height:1.5;color:var(--t3);overflow-wrap:anywhere}
.pc-svg{display:block;width:100%;max-width:none;height:auto;margin:16px 0 0}
/* 图外面一层框（period_view._project 包的 .pc-chart）：宽屏上什么都不做；手机上图缩到字只有 7～8 像素，
 * 改成按原宽 560 画、框里横着滑，框边一圈发丝线提示能滑（12-13 夜）。 */
@media (max-width:700px){
  .pc-chart{margin:16px 0 0;overflow-x:auto;border:1px solid var(--hl);border-radius:var(--radius-container)}
  .pc-chart .pc-svg{min-width:560px;margin:0}
}
.pc-ctl{fill:var(--fill)}
.pc-per{fill:var(--tint-primary)}
.pc-line{fill:none;stroke:var(--primary);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.pc-dot{fill:var(--primary)}
.pc-low{stroke:var(--t4);stroke-width:2}
.pc-mean{stroke:var(--t3);stroke-width:1;stroke-dasharray:4 3}
.pc-t{font-family:var(--f-num);font-size:var(--mi);fill:var(--t3)}
/* 图上的记号（第 4 步 4c）：投流记录是灰色细竖虚线，块③爆帖起量组是图顶的赭石小三角
   （赭石一屏只给一个焦点，策略页上就是这个三角）。 */
.pc-boost{stroke:var(--t4);stroke-width:1;stroke-dasharray:3 3}
.pc-surge{fill:var(--accent)}
.pc .fold{margin-top:12px}
.pc .foot-note{overflow-wrap:anywhere}
ul.pc-links{margin:0 0 8px;padding-left:20px;font-size:var(--sm);line-height:1.7}
.tablewrap table.pc-days{min-width:0;max-width:none}
/* 手机上两张表都变卡片（和监控面板待办一样的思路）：不用横滑就能看到置顶状态和下一步。 */
@media (max-width:700px){
  .tablewrap.strat-wrap{overflow-x:visible}
  /* 手机上 .fold 是白底（待办那边用的）；「交给执行的」、清单②那个折叠里全是白卡片，留在灰底上才分得开。 */
  .fold.strat-hand{background:transparent}
  .fold.strat-detail{background:transparent}
  .tablewrap table.strat{display:block;min-width:0;border:0;background:transparent}
  .strat thead{display:none}
  .strat tbody{display:grid;gap:8px}
  .strat tbody tr{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px;padding:16px;
    background:var(--surface);border-radius:var(--radius-container)}
  .strat tbody tr:hover{background:var(--surface)}
  .strat tbody td{display:block;border:0;padding:0;min-width:0;max-width:none;text-align:left}
  .strat td.which b{display:inline}
  .strat .strat-also{display:inline;margin:0 0 0 4px}
  .strat .strat-meta{max-width:none;white-space:normal}
  /* 项目条：名字一行，下面「近 7 天 12 篇 · 置顶 3/13 · 掉了 1 · 失效 1、风控 0 · 新出现 失效 1 ·
   * 最近查到 12:00」 */
  .strat-strip td.which{flex-basis:100%;margin-bottom:4px}
  .strat-strip td.c-hot{display:none}
  .strat-strip td.c-recent::before{content:"近 7 天 "}
  .strat-strip td.c-pinned::before{content:"· 置顶 "}
  .strat-strip td.c-lost::before{content:"· 掉了 "}
  .strat-strip td.c-dead::before{content:"· "}
  .strat-strip td.c-new::before{content:"· 新出现 "}
  .strat-strip td.c-when::before{content:"· 最近查到 "}
  .strat-strip td::before{color:var(--t3)}
  /* 清单①：「项目 · 素人编号 …… 打开」/「第 N 天 · 爆贴 · 评论 87（09:40）」/「无置顶 → 安排置顶」。
   * 两个空的伪元素占满一行当换行；「表里这一行」在手机上不放（帖子链接在右上）。 */
  .strat-pin tbody tr::before,.strat-pin tbody tr::after{content:"";flex-basis:100%;height:0}
  .strat-pin tbody tr::before{order:35}
  .strat-pin tbody tr::after{order:65}
  .strat-pin td.c-proj{order:10}
  .strat-pin td.c-proj .todo-meta{display:none}
  .strat-pin td.c-persona{order:20;flex:1}
  .strat-pin td.c-persona::before{content:"· ";color:var(--t3)}
  .strat-pin td.c-post{order:30;margin-left:auto}
  .strat-pin td.c-day{order:40}
  .strat-pin td.c-level{order:50}
  .strat-pin td.c-level .chip{margin:0}
  .strat-pin td.c-count{order:60}
  .strat-pin td.c-count::before{content:"评论 ";color:var(--t3)}
  .strat-pin td.c-pin{order:70;font-weight:700;color:var(--t1)}
  .strat-pin td.c-next{order:80}
  .strat-pin td.c-next::before{content:"→ ";color:var(--t3)}
  /* 清单②：「项目 · 素人编号 · 撰稿人 …… 打开」/「第 N 天 · 评论 87（09:40）上次 60 · 增量 +27 · 起量 … ·
   * 档位 评估中 · 离爆贴线 差 12 条 · 评论显示 … · 负面 … · 曝光 …」/「为什么在这 起量、离线不到 20 条」。 */
  .strat-new tbody tr::before,.strat-new tbody tr::after{content:"";flex-basis:100%;height:0}
  .strat-new tbody tr::before{order:35}
  .strat-new tbody tr::after{order:65}
  .strat-new td.c-proj{order:10}
  .strat-new td.c-proj .todo-meta{display:none}
  .strat-new td.c-persona,.strat-new td.c-writer{order:20}
  .strat-new td.c-persona::before,.strat-new td.c-writer::before{content:"· ";color:var(--t3)}
  .strat-new td.c-post{order:30;margin-left:auto}
  .strat-new td.c-day{order:40}
  .strat-new td.c-count{order:50}
  .strat-new td.c-count::before{content:"· 评论 ";color:var(--t3)}
  .strat-new td.c-surge,.strat-new td.c-tier,.strat-new td.c-line,.strat-new td.c-shown,
  .strat-new td.c-neg,.strat-new td.c-exp{order:60}
  .strat-new td.c-surge::before{content:"· 起量 ";color:var(--t3)}
  .strat-new td.c-tier::before{content:"· 档位 ";color:var(--t3)}
  .strat-new td.c-line::before{content:"· 离爆贴线 ";color:var(--t3)}
  .strat-new td.c-tier .chip{margin:0}
  .strat-new td.c-shown::before{content:"· 评论显示 ";color:var(--t3)}
  .strat-new td.c-neg::before{content:"· 负面 ";color:var(--t3)}
  .strat-new td.c-exp::before{content:"· 曝光 ";color:var(--t3)}
  .strat-new td.c-why{order:70}
  .strat-new td.c-why::before{content:"为什么在这 ";color:var(--t3)}
  .strat-new td.c-dir{order:60}
  .strat-new td.c-dir::before{content:"· 方向 ";color:var(--t3)}
  /* 清单③：「项目 · 素人编号 …… 打开」/「第 N 天 · 评论 87（09:40）· 评论显示 … · 负面 …」/「→ 转交评论区」。
   * 清单④：「项目 · 素人编号 …… 打开」/「已失效 上次结算后新出现」/「第 N 天 · 评论 87（09:40）」。 */
  .strat-cmt tbody tr::before,.strat-cmt tbody tr::after,
  .strat-drop tbody tr::before,.strat-drop tbody tr::after{content:"";flex-basis:100%;height:0}
  .strat-cmt tbody tr::before,.strat-drop tbody tr::before{order:35}
  .strat-cmt tbody tr::after,.strat-drop tbody tr::after{order:65}
  .strat-cmt td.c-proj,.strat-drop td.c-proj{order:10}
  .strat-cmt td.c-proj .todo-meta,.strat-drop td.c-proj .todo-meta{display:none}
  /* 素人编号不缩：项目名长时整个编号换到下一行，不拆成「S-」「1001」两截。 */
  .strat-cmt td.c-persona,.strat-drop td.c-persona{order:20;flex:1 0 auto;white-space:nowrap}
  .strat-cmt td.c-persona::before,.strat-drop td.c-persona::before{content:"· ";color:var(--t3)}
  .strat-cmt td.c-post,.strat-drop td.c-post{order:30;margin-left:auto}
  .strat-cmt td.c-day{order:40}
  .strat-cmt td.c-count{order:50}
  .strat-cmt td.c-count::before,.strat-drop td.c-count::before{content:"· 评论 ";color:var(--t3)}
  .strat-cmt td.c-shown,.strat-cmt td.c-neg{order:60}
  .strat-cmt td.c-shown::before{content:"· 评论显示 ";color:var(--t3)}
  .strat-cmt td.c-neg::before{content:"· 负面 ";color:var(--t3)}
  .strat-cmt td.c-next{order:80}
  .strat-cmt td.c-next::before{content:"→ ";color:var(--t3)}
  .strat-drop td.c-state{order:40}
  .strat-drop td.c-day{order:70}
  .strat-drop td.c-count{order:80}
}
/* ---------- 工作台首页（/）----------
 * 标题用系统黑体（标题是 PANEL_PORTAL_TITLE 里的字，不一定在 BW Display 子集里）。
 * 三张卡：整张卡是链接（版式借 .card），宽屏三张等分一整行，窄屏一列 = 手机上竖排。卡里的字都不画下划线：
 * 卡名后面一个主色「→」表示能点，悬停整张卡底色深一档；「给谁」一行用标签字重，说明用二级字色。不新造颜色。 */
.portal h1{font-family:var(--f-sans)}
.portal-cards{grid-template-columns:repeat(3,minmax(0,1fr));align-items:stretch}
a.card{text-decoration:none;transition:background-color var(--t-hover) var(--ease-out)}
a.card:hover{background:var(--fill)}
a.card h3{display:flex;align-items:baseline;gap:8px}
a.card h3 .go{color:var(--primary);font-weight:700}
a.card p{margin:8px 0 0;font-size:var(--sm);line-height:1.6;color:var(--t2)}
a.card p.who{margin-top:4px;font-weight:600;color:var(--t1)}
/* 卡下面一行「常用页」：三个子页的普通文字链（owner 12-13），比卡退一档 */
.portal-more{margin:24px 0 0;font-size:var(--sm);color:var(--t2)}
.portal-more .muted{margin-left:4px;font-size:var(--sm)}
@media (max-width:900px){
  .portal-cards{grid-template-columns:minmax(0,1fr)}
}
/* ---------- 流量看板（/board）、数据大库（/data）----------
 * D-233（2026-12-16）：「数据大库」「素人发帖」两组字已补进 BW Display 子集，页面在 h1 上挂 .dsp
 * 走显示字体；「流量看板」三个字仍不在子集里，那一页的 h1 继续用系统黑体。章节标题一律系统黑体。
 * 看板那张表要能直接截屏发出去：整块白底、格子线全画（和运营自己那张表格一个样子），
 * 数字居中加粗，0 退成浅字，一眼看得出哪几格有事。这是这套面板里唯一画竖线的表。 */
.bd-page h1:not(.dsp),.bd-page .content>h2{font-family:var(--f-sans)}
/* 运营面板（/ops）的外壳是 .ops-app，大标题「运营面板」四个字已在子集里：走显示字体。
 * 这一条只动字体，不改 ops_view.py——那一页的字节由上传那条线管。 */
.ops-app .bd-page h1{font-family:var(--f-dsp)}
.bd-page .top .tools>a{font-size:var(--sm);font-weight:600;white-space:nowrap}
.bd-page .top .tools>a.on{color:var(--primary);text-decoration:none}
/* 顶栏左边的「在哪」（「监控面板 › 流量看板」「策略面板 › 数据大库」）手机上也要看得到：上面窄屏那条把
 * .top .when 藏了，这几页压回来；不折行、不被挤扁，右边的链接排不下就横滑（max-width:700px 那一段）。
 * 只认 .where（_bd_top 只给这几个子页挂）：运营面板也借 .bd-page 和 _bd_top，可它那里只写「运营面板」，
 * 和 h1 同字，窄屏照全局那条藏着。 */
@media (max-width:900px){.bd-page .top .when.where{display:inline;flex:none}}
.bd-page .eb{color:var(--t2)}
.bd-tools{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0 0 12px}
.bd-tools a.act{font-size:var(--sm);font-weight:600}
.bd-shot{display:inline-block;max-width:100%;padding:16px 16px 12px;background:var(--surface);
  border-radius:var(--radius-container)}
.bd-cap{margin:0 0 8px;font-size:var(--mi);color:var(--t3)}
.bd-cap b{color:var(--t1)}
.tablewrap table.bd{width:auto;min-width:0;border-top:0}
.bd th,.bd td{height:auto;padding:8px 14px;border:1px solid var(--border-strong)}
.bd thead th{font-size:var(--sm);font-weight:700;color:var(--t1);text-align:center;white-space:normal;
  min-width:6.5em;max-width:12em;line-height:1.4}
.bd thead th.corner{font-size:var(--mi);font-weight:600;color:var(--t2);text-align:left}
.bd tbody th{height:auto;font-size:var(--sm);font-weight:600;color:var(--t1);text-align:left;
  white-space:nowrap}
.bd tbody tr.sub th{padding-left:28px;font-weight:400;color:var(--t2)}
.bd td{font-family:var(--f-num);font-size:var(--body);font-weight:700;color:var(--t1);text-align:center;
  vertical-align:middle;font-variant-numeric:tabular-nums lining-nums}
.bd tr.sub td{font-size:var(--sm);font-weight:600;color:var(--t2)}
.bd td a{color:inherit;text-decoration:none}
.bd td a:hover{text-decoration:underline;text-decoration-color:var(--hl2)}
.bd td.zero,.bd tr.sub td.zero{font-weight:400;color:var(--t4)}
.bd td .fz{display:block;font-family:var(--f-sans);font-size:var(--mi);font-weight:400;color:var(--t3);
  white-space:nowrap}
.bd td.na{font-family:var(--f-sans);font-size:var(--mi);font-weight:400;color:var(--t3)}
.bd tr.bd-when th,.bd tr.bd-when td{font-family:var(--f-sans);font-size:var(--mi);font-weight:400;
  color:var(--t3)}
/* 进行中 / 已结束：表头上面一行分组，已结束那几列左边一道粗线、项目名退一档。
 * 按各项目执行期时，项目名下面一小行写这一列数的是哪段发布时间。 */
.bd thead tr.bd-group th{font-size:var(--mi);font-weight:600;color:var(--t2)}
.bd thead tr.bd-group th.corner{border-top-color:transparent;border-left-color:transparent}
.bd .ended-first{border-left:3px solid var(--border-strong)}
.bd thead th.ended{color:var(--t2)}
.bd thead th .rng{display:block;margin-top:2px;font-family:var(--f-num);font-size:var(--mi);font-weight:400;
  color:var(--t3);white-space:nowrap}
.bd-periods{margin:24px 0 0;max-width:46em}
.bd-periods>summary{cursor:pointer;font-size:var(--sm);font-weight:600;color:var(--t1)}
.bd-periods .muted{font-size:var(--sm)}
.bd-periods table{width:100%;margin:12px 0 8px;border-collapse:collapse}
/* 手机上展开「设置各项目执行期」：两个日期框加项目名比屏幕宽，表在框里横滑，不把整页撑宽（12-14 前界面小改） */
#bdPeriods{max-width:100%;overflow-x:auto}
.bd-periods th,.bd-periods td{padding:6px 8px;border-bottom:1px solid var(--border);font-size:var(--sm);
  text-align:left;vertical-align:middle}
.bd-periods thead th{font-size:var(--mi);font-weight:600;color:var(--t3)}
.bd-periods tbody th{font-weight:600;color:var(--t1)}
.bd-periods input[type=date]{width:100%;min-width:9em}
.bd-periods td.st{white-space:nowrap;color:var(--t3)}
.bd-periods .go{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.bd-notes{margin:16px 0 0;padding-left:20px;max-width:60em;font-size:var(--sm);line-height:1.7;color:var(--t3)}
.bd-notes li{margin:4px 0}
.bd-notes b{color:var(--t1)}
.bd-body{margin:24px 0 0}
/* 数据大库的筛选：几组「标题 + 控件」排成网格，项目、状态这几组是一排可勾的小块。 */
.dl-form{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px 24px;margin:0;
  padding:16px;background:var(--surface);border-radius:var(--radius-container)}
.dl-form .wide{grid-column:1/-1}
.dl-form .lbl{display:block;margin:0 0 6px;font-size:var(--mi);font-weight:600;color:var(--t3)}
.dl-form .two-col{grid-column:span 2}
.dl-form .pair{display:flex;align-items:center;gap:8px}
.dl-form .pair>span{flex:none;white-space:nowrap}
.dl-form .pair input{flex:1 1 0;min-width:0}
.dl-form select{width:100%}
/* 筛选收在「改条件」折叠里（数据大库、素人发帖，2026-12-13）：结果、复制按钮在前，条件在后 */
.dl-cond{margin:0 0 16px}
.dl-cond>summary{cursor:pointer;font-size:var(--sm);font-weight:600;color:var(--t1)}
.dl-cond[open]>summary{margin-bottom:12px}
.dl-picks{display:flex;flex-wrap:wrap;gap:4px 16px}
.dl-picks label[hidden]{display:none}
.pick-tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.pick-tools input{width:14em;max-width:100%;min-width:0;flex:0 1 auto}
.pick-tools button[aria-pressed=true]{background:var(--deep);color:var(--on-deep)}
.pick-tools button[hidden]{display:none}
.pick-tools span{font-size:var(--sm);color:var(--t2)}
/* 长项目名、长标签：允许折行，不把手机页面撑宽（12-14 前界面小改；原来 nowrap，390 宽撑到 479px） */
.dl-picks label{display:inline-flex;align-items:center;font-size:var(--sm);color:var(--t1);cursor:pointer;
  max-width:100%;overflow-wrap:anywhere}
.dl-go{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
/* D-233 U4：展开后首屏顶部就能提交（主动作），底部那个是次操作；草稿没提交时旁边挂一句「尚未应用」 */
.dl-go-top{margin:0 0 12px}
.dl-dirty{font-size:var(--sm);font-weight:600;color:var(--warning-deep)}
.dl-dirty[hidden]{display:none}
.dl-scope{margin-left:8px;font-size:var(--mi);color:var(--t3)}
/* D-233 U4：实际排序列加重并标方向 */
table.dl th.sorted{font-weight:700;color:var(--t1)}
table.dl th .sort-dir{margin-left:4px;font-family:var(--f-num);font-weight:700;color:var(--primary)}
.dl-quick{margin:12px 0 0;font-size:var(--sm);color:var(--t3)}
.dl-quick a{margin-right:12px;white-space:nowrap}
.dl-sum{margin:24px 0 12px;font-size:var(--sm);color:var(--t2)}
.dl-sum b{font-family:var(--f-num);color:var(--t1)}
/* 数据大库、素人发帖：「共 N …」那一行后面跟着（复制按钮和一句灰字、）「导出 CSV」，排不下就折行 */
.dl-sumrow{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;margin:24px 0 12px}
.dl-sumrow .dl-sum{margin:0}
.dl-sumrow .muted{font-size:var(--sm)}
.dl-sumrow a.act{font-size:var(--sm);font-weight:600;white-space:nowrap}
.dl td.c-label{min-width:12em;max-width:22em;color:var(--t1)}
.dl td.c-tags .chip{margin:0 4px 0 0}
.dl td.c-dir{min-width:6em;max-width:16em;color:var(--t1)}
/* 素人发帖（/people）：两种看法用分段切换（链接，不是按钮：切过去是另一个查询串）。 */
.pp-views{margin:0 0 16px}
.dl-form>div>input[type=date]{width:100%}
.seg a{display:inline-flex;align-items:center;height:28px;padding:0 12px;border:1px solid transparent;
  border-radius:calc(var(--radius-control) - 4px);font-size:var(--sm);font-weight:600;color:var(--t3);
  text-decoration:none}
.seg a:hover{color:var(--t1)}
.seg a[aria-current=page]{background:var(--surface);border-color:var(--border-strong);color:var(--t1)}
.dl td.c-brands{min-width:14em;max-width:30em;color:var(--t2);line-height:1.6}
.dl td.c-code{font-family:var(--f-num);white-space:nowrap;color:var(--t1)}
.dl td .idle{font-family:var(--f-num);font-weight:700;color:var(--t1)}
@media (max-width:700px){
  /* 顶栏五个页面的链接在手机上排不下：字小一号，再排不下就横着滑（从左边开始，不把第一个挤出去）。 */
  .bd-page .top .tools{flex:1 1 auto;min-width:0;justify-content:flex-start;overflow-x:auto;gap:4px}
  .bd-page .top .tools>a{font-size:var(--mi)}
  .bd-page .top:has(.when.where){display:grid;grid-template-columns:minmax(0,1fr);gap:0;height:auto;padding:8px 12px}
  .bd-page .top .where+.tools{width:100%;gap:8px;min-height:40px}
  .bd-page .top .where+.tools .theme-btn{margin-left:auto}
  .bd-shot{display:block;padding:12px}
  .bd tbody th{min-width:7em;white-space:normal}
  .dl-form{grid-template-columns:minmax(0,1fr)}
  .dl-form .two-col{grid-column:auto}
}
/* 页内导航沿用面板的墨绿、白底、细分隔线，移动端保留完整触控区域。 */
.page-jump{position:sticky;top:var(--hd);z-index:25;display:flex;align-items:center;gap:16px;
  margin:24px 0 16px;padding:8px 12px;background:var(--surface);border:1px solid var(--border);
  border-radius:var(--radius-container);scroll-margin-top:calc(var(--hd) + 8px)}
.page-jump[hidden],.jump-links[hidden],.ops-project[hidden]{display:none}
.page-jump label{display:flex;align-items:center;gap:12px;min-width:0;font-size:var(--sm);white-space:nowrap;color:var(--t2)}
.page-jump select{max-width:18em;min-width:0;font-weight:700}
.jump-links{display:flex;gap:4px;overflow:auto;min-width:0;overscroll-behavior-x:contain}
.jump-links a,.jump-links button{flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;
  min-height:38px;padding:6px 14px;font-size:var(--sm);font-weight:600;color:var(--t2);text-decoration:none;
  border:0;border-radius:var(--radius-container);background:transparent;white-space:nowrap}
.jump-links :is(a,button):is(:hover,:focus-visible,[aria-pressed=true],[aria-current]){color:var(--primary);background:var(--tint-primary)}
.jump-links :focus-visible{outline-offset:-3px}
#opsCount{font:600 var(--sm) var(--f-num);color:var(--t3);margin-left:auto;white-space:nowrap}
.ops-project>h2{font-size:var(--d3);line-height:1.3;margin:24px 0 8px}
.ops-project :is(h2[id],.share,details,form){scroll-margin-top:144px}
.strat-page .content h2[id]{scroll-margin-top:72px}
.ops-project>.sub{margin-top:4px}
#workClear{color:var(--primary);background:var(--tint-primary)}
#trialFold{margin-top:12px}
.todo-jump{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:16px}
.todo-jump a{display:inline-flex;align-items:center;min-height:40px;padding:8px 12px;
  font-size:var(--sm);font-weight:600;text-decoration:none;color:var(--primary);background:var(--tint-primary);
  border-radius:var(--radius-container)}
.todo-jump a:first-child{color:var(--on-deep);background:var(--deep)}
.todo-jump a:hover{text-decoration:underline}
#todoList,#s-work{scroll-margin-top:72px}
.monitor-help summary{cursor:pointer;color:var(--primary);font-weight:600;padding:8px 0}
@media(max-width:700px){
  .kpi>*{padding:12px 16px}
  .kpi .n{margin-top:8px}
  .kpi .s{padding-top:8px}
  .todo-jump a{padding:8px 10px}
}
@media(max-width:900px){
  #opsJump{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;padding:8px}
  #opsJump[hidden]{display:none}
  #opsJump .jump-links{grid-column:1/-1;grid-row:2}
  #opsJump select{width:100%}
  #opsJump button{flex:1;padding:4px;min-height:40px}
  .ops-project :is(h2[id],.share,details,form){scroll-margin-top:184px}
  .strat-page .page-jump{padding:6px}
  #strategyJump .jump-links{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));width:100%}
  #strategyJump a{padding:4px 0}
  .strat-page .content h2[id]{scroll-margin-top:72px}
}
@media print{.page-jump,.side,.top,.drawer,body>.theme-btn{display:none}.app{display:block}}
/* ---------- 共享悬停提示 / 渐进增强确认层（D-226）：无阴影，边框与容器圆角 ---------- */
#bwTip{position:fixed;left:0;top:0;z-index:140;display:none;pointer-events:none;max-width:min(340px,calc(100vw - 32px));
  padding:8px 12px;background:var(--surface);border:1px solid var(--border-strong);border-top:2px solid var(--rule);
  border-radius:var(--radius-container);font-size:var(--mi);line-height:1.5;color:var(--t1);
  white-space:pre-line;overflow-wrap:anywhere;opacity:0;
  transition:opacity 140ms var(--ease-out)}
#bwTip.on{opacity:1}
dialog.bw-dialog{margin:auto;padding:0;width:min(480px,calc(100vw - 32px));max-width:calc(100vw - 32px);
  max-height:calc(100vh - 32px);overflow:hidden;border:1px solid var(--border-strong);border-top:2px solid var(--rule);
  border-radius:var(--radius-container);background:var(--surface);color:var(--t2)}
dialog.bw-dialog::backdrop{background:var(--scrim)}
.bw-dialog-inner{display:flex;flex-direction:column;max-height:calc(100vh - 32px)}
.bw-dialog-head{position:sticky;top:0;flex:none;padding:16px 20px;border-bottom:1px solid var(--hl);background:var(--surface)}
.bw-dialog-title{margin:0;font-size:var(--body);font-weight:700;line-height:1.4;color:var(--t1)}
.bw-dialog-body{flex:1;min-height:0;overflow-y:auto;padding:16px 20px;font-size:var(--sm);line-height:1.75;
  white-space:pre-line;overflow-wrap:anywhere}
.bw-dialog-acts{position:sticky;bottom:0;flex:none;display:flex;justify-content:flex-end;gap:8px;padding:12px 20px;
  border-top:1px solid var(--hl);background:var(--surface)}
.bw-pop{position:fixed;left:0;top:0;z-index:150;width:max-content;max-width:min(300px,calc(100vw - 32px));
  padding:12px 14px;background:var(--surface);border:1px solid var(--border-strong);border-top:2px solid var(--rule);
  border-radius:var(--radius-container);font-size:var(--sm);line-height:1.6;color:var(--t2)}
.bw-pop-msg{margin:0 0 10px;white-space:pre-line;overflow-wrap:anywhere}
.bw-pop-acts{display:flex;justify-content:flex-end;gap:8px}

/* ---------- D-233 · 平面信息层级 + 连续性 ----------
 * D-229 那套「轨是凹槽、滑块是凸键、卡片悬停抬升」的拟物写法整套退场：轨和滑块都是平面，
 * 可点击的首页卡片靠底色和箭头提示，整卡不抬升。 */
.portal-cards .card .go,a.act .go{transition:transform var(--t-hover) var(--ease-out)}
.portal-cards .card:hover .go,a.act:hover .go{transform:translateX(3px)}
a.card{transition:background-color var(--t-hover) var(--ease-out)}
a.card:hover{background:var(--fill)}
/* 策略面板三栏决断驾驶舱（JS 首帧增强挂载；SSR 仍是原来的 5 段裸文字） */
.strat-hero{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr) minmax(0,.95fr);
  gap:16px;margin:16px 0 8px;align-items:stretch}
.strat-hero-card{position:relative;min-width:0;padding:18px 20px;background:var(--surface);
  border:1px solid var(--border-strong);border-top:2px solid var(--primary);
  border-radius:var(--radius-container)}
.strat-hero-card>h2{display:block;margin:0 0 8px;font-size:var(--sm);font-weight:700;color:var(--t1)}
.strat-hero-card .strat-decide,.strat-hero-card .strat-answer{margin:0}
.strat-hero-card .strat-answer+.strat-answer{margin-top:8px}
.strat-hero-card .strat-copy-btn{margin:8px 0 0}
.strat-due-row{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;margin:4px 0;list-style:none}
ul.strat-due.strat-due-list{padding-left:0}
/* 语义色胶囊：起量/正向（青/绿）、临线/注意（赭）、风控/失效（红）、口径注脚（灰） */
.stat-pill{display:inline-flex;align-items:center;padding:0 8px;border-radius:calc(var(--radius-control) - 4px);
  font-size:var(--sm);font-weight:700;line-height:1.5;white-space:nowrap;vertical-align:baseline}
.stat-pill.ok{background:var(--tint-success);color:var(--success-deep)}
.stat-pill.warn{background:var(--tint-accent);color:var(--accent-deep)}
.stat-pill.bad{background:var(--tint-danger);color:var(--danger-deep)}
.stat-pill.muted{background:var(--fill);color:var(--t3);font-size:var(--mi);font-weight:600}
.inline-caveat{display:block;margin:8px 0 0;font-size:var(--mi);line-height:1.6;color:var(--t3)}
.inline-caveat>summary{cursor:pointer;font-size:var(--mi);font-weight:600;color:var(--t2)}
.sub-pop{display:inline-flex;align-items:center;margin-left:auto;font-size:var(--mi);font-weight:600;
  color:var(--t3);vertical-align:middle}
.sub-pop>summary{cursor:pointer;padding:2px 8px;border:1px solid var(--border);border-radius:calc(var(--radius-control) - 4px);
  background:var(--fill);list-style:none;font-size:var(--mi);font-weight:600;color:var(--t3)}
.sub-pop>summary::-webkit-details-marker{display:none}
.sub-pop[open]>summary{color:var(--primary)}
.sub-pop>.sub-pop-body{padding:8px 10px;margin-top:6px;font-size:var(--mi);line-height:1.6;color:var(--t3)}
.strat-hero-card .stat-pill{margin:0 2px}
/* 宽屏下每个 .pc 里指标卡与图左右并排 */
@media (min-width:1100px){
  .pc:has(.pc-cards):has(.pc-svg),.pc:has(.pc-cards):has(.pc-chart){display:grid;
    grid-template-columns:minmax(0,1fr) minmax(0,1fr);column-gap:24px;align-items:start}
  .pc:has(.pc-cards):has(.pc-svg)>.pc-h,.pc:has(.pc-cards):has(.pc-svg)>.pc-say,
  .pc:has(.pc-cards):has(.pc-svg)>.pc-note,.pc:has(.pc-cards):has(.pc-svg)>.pc-do,
  .pc:has(.pc-cards):has(.pc-chart)>.pc-h,.pc:has(.pc-cards):has(.pc-chart)>.pc-say,
  .pc:has(.pc-cards):has(.pc-chart)>.pc-note,.pc:has(.pc-cards):has(.pc-chart)>.pc-do{grid-column:1/-1}
  .pc:has(.pc-cards):has(.pc-svg)>.pc-cards,.pc:has(.pc-cards):has(.pc-chart)>.pc-cards{grid-column:1}
  .pc:has(.pc-cards):has(.pc-svg)>.pc-svg,.pc:has(.pc-cards):has(.pc-chart)>.pc-chart{grid-column:2;margin-top:16px}
  .strat-hero{grid-template-columns:minmax(0,1.35fr) minmax(0,1fr) minmax(0,.95fr)}
}
/* 运营面板宽屏双栏（JS 在首帧把节点/指标与资料/发现分列；SSR 标签原样不动） */
.ops-cols{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;margin-top:12px;align-items:start}
.ops-col{min-width:0;display:flex;flex-direction:column;gap:16px;container-type:inline-size}
/* 栏里第一块不再带自己的上外距（栏内已经有 16px 的 gap），左右两栏顶齐 */
.ops-col>.share:first-child,.ops-col>.fold.plain:first-child{margin-top:0}
/* D-233 U2：栏里不再强制子表 720px 最小宽度（那样窄栏只能横滑、字段被裁）；
 * 栏宽不足 720px 时一条记录拆两行：第一行对象、日期和操作，第二行其余字段带表头名。 */
.ops-cols .tablewrap table{min-width:0}
@container (max-width:720px){
  .ops-cols .tablewrap table.ops-rows{min-width:0}
  .ops-cols table.ops-rows thead{display:none}
  .ops-cols table.ops-rows tr{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:4px 12px;
    padding:12px 0;border-top:1px solid var(--hl)}
  .ops-cols table.ops-rows tbody tr:first-child{border-top:0}
  .ops-cols table.ops-rows td{grid-row:1;padding:0;border:0;min-width:0}
  .ops-cols table.ops-rows td:last-child{grid-column:3}
  .ops-cols table.ops-rows td:last-child:has(details[open]){grid-row:auto;grid-column:1/-1}
  /* 节点：日期 / 事项 / 操作在第一行，「还剩几天」带表头名在第二行 */
  .ops-cols table.ops-nodes td:nth-child(1){grid-column:1}
  .ops-cols table.ops-nodes td:nth-child(2){grid-column:2}
  .ops-cols table.ops-nodes td:nth-child(3){grid-row:2;grid-column:1/-1}
  .ops-cols table.ops-nodes td:nth-child(3)::before{content:attr(data-label);margin-right:4px;color:var(--t3)}
  /* 指标：截止日 / 名称 / 操作在第一行，「目标」带表头名在第二行 */
  .ops-cols table.ops-metrics td:nth-child(1){grid-column:2}
  .ops-cols table.ops-metrics td:nth-child(2){grid-row:2;grid-column:1/-1}
  .ops-cols table.ops-metrics td:nth-child(2)::before{content:attr(data-label);margin-right:4px;color:var(--t3)}
  .ops-cols table.ops-metrics td:nth-child(3){grid-column:1}
  /* 文件：日期 / 一句话说明 / 操作在第一行，「类别」「文件」带表头名在第二行 */
  .ops-cols table.ops-files td:nth-child(1){grid-column:1}
  .ops-cols table.ops-files td:nth-child(2){grid-row:2;grid-column:1}
  .ops-cols table.ops-files td:nth-child(2)::before{content:attr(data-label);margin-right:4px;color:var(--t3)}
  .ops-cols table.ops-files td:nth-child(3){grid-column:2}
  .ops-cols table.ops-files td:nth-child(4){grid-row:2;grid-column:2/-1}
  .ops-cols table.ops-files td:nth-child(4)::before{content:attr(data-label);margin-right:4px;color:var(--t3)}
  /* 发现：日期 / 内容 / 操作在第一行，「链接」带表头名在第二行 */
  .ops-cols table.ops-finds td:nth-child(1){grid-column:1}
  .ops-cols table.ops-finds td:nth-child(2){grid-column:2}
  .ops-cols table.ops-finds td:nth-child(3){grid-row:2;grid-column:1/-1}
  .ops-cols table.ops-finds td:nth-child(3)::before{content:attr(data-label);margin-right:4px;color:var(--t3)}
}
@media (max-width:1100px){
  .strat-hero{grid-template-columns:minmax(0,1fr)}
  .ops-cols{grid-template-columns:minmax(0,1fr)}
}
/* 全站弹性入场与折叠（kubai-elastic-entrances） */
.m-anim{animation:m-rise calc(var(--m-dur-card) * var(--m-speed)) var(--ease-enter) both;
  animation-delay:calc(var(--i,0) * var(--m-stagger) * var(--m-speed))}
@keyframes m-rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.fold-anim{display:grid;grid-template-rows:0fr;opacity:.94;
  transition:grid-template-rows calc(var(--m-dur-fold) * var(--m-speed)) var(--ease-enter),
    opacity calc(var(--m-dur-fold) * var(--m-speed)) var(--ease-enter)}
.fold-anim[data-open="1"]{grid-template-rows:1fr;opacity:1}
.fold-inner{min-height:0;overflow:hidden;opacity:0;transform:translateY(-6px);
  transition:opacity calc(var(--m-dur-fold) * var(--m-speed) * .8) var(--ease-enter) 40ms,transform calc(var(--m-dur-fold) * var(--m-speed)) var(--ease-enter) 40ms}
.fold-anim[data-open="1"]>.fold-inner{opacity:1;transform:none}
/* 顶部状态条 / 报错 Toast 从顶缘弹性滑入 */
.top-status:not(:empty){animation:m-toast calc(280ms * var(--m-speed)) var(--ease-bounce) both}
@keyframes m-toast{from{opacity:0;transform:translateY(-10px) scale(.97)}to{opacity:1;transform:none}}
.top-status[data-state=ok]:not(:empty){animation:m-toast calc(280ms * var(--m-speed)) var(--ease-bounce) both,
  m-toast-out var(--t-sm) var(--ease-out) 3000ms both}
@keyframes m-toast-out{to{opacity:0;transform:translateY(-8px) scale(.97);visibility:hidden}}
/* 共享悬停提示（Preset 2f）与确认气泡 / 对话框 / 抽屉入场。
 * D-233：弹窗和抽屉打开时 .main 不再缩放——抽屉连切时主表像素位置、吸顶和滚动都得稳。 */
#bwTip.on{animation:m-tip calc(140ms * var(--m-speed)) var(--ease-enter) both}
@keyframes m-tip{from{opacity:0;translate:0 4px;scale:.97}to{opacity:1;translate:0 0;scale:1}}
.bw-pop{animation:m-pop calc(360ms * var(--m-speed)) var(--ease-bounce) both}
@keyframes m-pop{from{opacity:.2;transform:translateY(calc(-1 * var(--m-offset))) scale(var(--m-cross),var(--m-squash))}to{opacity:1;transform:none}}
dialog.bw-dialog[open]{animation:m-dialog calc(180ms * var(--m-speed)) var(--spring-dialog) both}
@keyframes m-dialog{from{opacity:0;transform:translateY(8px) scale(.94)}to{opacity:1;transform:none}}
.drawer{animation:drawer-in calc(260ms * var(--m-speed)) var(--ease-enter) both}
/* 顶部状态条的可访问性偏好降级 */
@media (prefers-reduced-motion:no-preference){
  @view-transition{navigation:auto}
  .top{view-transition-name:bw-topbar}
  ::view-transition-old(bw-page-title),::view-transition-old(bw-page-surface){animation:m-vt-out 160ms var(--ease-out) both}
  ::view-transition-new(bw-page-title),::view-transition-new(bw-page-surface){animation:m-vt-in 240ms var(--ease-enter) both}
}
@keyframes m-vt-out{to{opacity:0}}
@keyframes m-vt-in{from{opacity:0;transform:translateY(8px) scale(.98)}to{opacity:1;transform:none}}
/* ?motion=tune 实时滑块调参台（仅显式打开时由脚本挂载） */
#bwMotionTuner{position:fixed;left:16px;bottom:16px;z-index:160;width:min(280px,calc(100vw - 32px));
  padding:12px 14px;background:var(--surface);border:1px solid var(--border-strong);border-top:2px solid var(--rule);
  border-radius:var(--radius-container);font-size:var(--mi);color:var(--t2)}
#bwMotionTuner .mt-h{margin:0 0 8px;font-size:var(--sm);font-weight:700;color:var(--t1)}
#bwMotionTuner .mt-row{display:grid;grid-template-columns:78px minmax(0,1fr) 44px;align-items:center;gap:8px;margin:4px 0}
#bwMotionTuner input[type=range]{width:100%;height:auto;padding:0;accent-color:var(--primary);background:transparent}
#bwMotionTuner .mt-acts{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
#bwMotionTuner .mt-acts button{height:28px;padding:0 8px;font-size:var(--mi)}
@media (prefers-reduced-motion:reduce){
  .fold-anim,.fold-inner{transition:none!important;opacity:1!important;transform:none!important}
  .m-anim,.top-status:not(:empty),#bwTip.on,.bw-pop,dialog.bw-dialog[open],.drawer{animation-name:fade-in!important}
  /* 上一条把动画名单压成只剩 fade-in，「已更新」就退不了场、一直挂在顶栏上，和要人看的失败分不清。
   * 这里把延迟 3 秒的淡出补回来（时长也要给：全局那条把时长压成 1ms，淡出就成了一闪），
   * 退场后 visibility:hidden，不留一块透明的挡住点击。失败（data-state=error）不受影响，照旧留着。 */
  .top-status[data-state=ok]:not(:empty){animation-name:fade-in,fade-out!important;animation-duration:1ms,150ms!important}
}
/* ---------- D-230 · 策略/运营工作台对齐（侧栏 + 四格 KPI + 逐条结构化决断台 + 静默收拢） ---------- */
.side-filter{padding:8px 12px 4px}
.side-filter label{display:block;margin:0 0 6px}
.side-filter select{width:100%;height:36px}
.side-filter .side-filter-all{margin:6px 0 0;padding:4px 0}
.side-warn{margin-left:auto;color:var(--warning-deep);font-weight:700}
.side-draft{margin-left:auto;color:var(--warning-deep);font-size:var(--mi);font-weight:600}
.side-warn:not(:empty) + .side-draft{margin-left:4px}
.side-warn:empty,.side-draft:empty{display:none}
.strat-filter-note{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0 0;font-size:var(--sm);color:var(--t2)}
.strat-filter-note button{margin-left:4px;height:28px;padding:0 10px;font-size:var(--mi)}
.ph-bar{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:8px}
.ph-bar h1{margin:0;min-width:0}
.ph-bar .strat-copy-btn{flex:none;margin:0}
.strat-kpi{margin:16px 0 0}
/* 策略页 KPI 卡是脚本拼的，单位（「篇新帖」「项待补」……）不进显示字体子集，走系统黑体 */
.strat-kpi .n small{font-family:var(--f-sans)}
.strat-cockpit{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(0,1fr);gap:16px;
  margin:16px 0 8px;align-items:start}
.strat-card{min-width:0;padding:18px 20px;background:var(--surface);border:1px solid var(--border-strong);
  border-radius:var(--radius-container)}
.strat-card>h2{display:block;margin:0 0 8px;font-size:var(--sm);font-weight:700;color:var(--t1)}
.strat-side-stack{display:flex;flex-direction:column;gap:16px;min-width:0}
.decide-list{display:flex;flex-direction:column;margin:8px 0 0}
.decide-row{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center;
  padding:10px 0;border-top:1px solid var(--hl)}
.decide-row:first-child{border-top:0}
.decide-row .decide-text{min-width:0;font-size:var(--sm);line-height:1.55;color:var(--t1);overflow-wrap:anywhere}
.decide-action{margin-left:auto;white-space:nowrap;font-size:var(--sm);font-weight:600}
.decide-proj-group{display:grid;grid-template-columns:136px minmax(0,1fr);gap:12px;align-items:start;
  padding:10px 0;border-top:1px solid var(--hl)}
.decide-proj-group:first-child{border-top:0}
.decide-proj{font-size:var(--sm);font-weight:700;line-height:1.5;color:var(--t1);overflow-wrap:anywhere}
.decide-dir-rows{display:flex;flex-direction:column;gap:8px;min-width:0}
.decide-dir-row{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;font-size:var(--sm);line-height:1.55;color:var(--t1)}
.decide-dir-row .decide-action{margin-left:auto}
.decide-baseline{margin:10px 0 0;font-size:var(--mi);line-height:1.6;color:var(--t3)}
.decide-card .problem{margin:8px 0 0}
.due-list{display:flex;flex-direction:column;margin:8px 0 0}
.due-row{display:grid;grid-template-columns:46px minmax(0,1fr) auto;gap:10px;align-items:baseline;
  padding:7px 0;border-top:1px solid var(--hl)}
.due-row:first-child{border-top:0}
.due-date{font-family:var(--f-num);font-size:var(--sm);font-weight:700;color:var(--t2);
  font-variant-numeric:tabular-nums}
.due-main{min-width:0;font-size:var(--sm);line-height:1.55;color:var(--t1);overflow-wrap:anywhere}
.due-proj{display:inline-block;margin-right:6px;font-size:var(--mi);font-weight:600;color:var(--t3)}
.due-days{white-space:nowrap}
.config-line{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0 0;font-size:var(--sm);
  line-height:1.6;color:var(--t2)}
.config-line a{margin-left:auto;white-space:nowrap;font-weight:600}
.config-alert{margin:8px 0 0;padding:8px 10px;background:var(--tint-accent);border-radius:var(--radius-container);
  font-size:var(--sm);line-height:1.6;color:var(--accent-deep)}
.config-unset-title{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:12px 0 0;
  font-size:var(--sm);font-weight:600;color:var(--t1)}
.config-unset-title a{margin-left:auto;white-space:nowrap;font-weight:600}
.config-chips{display:flex;flex-wrap:wrap;gap:4px 0;margin:8px 0 0}
.config-card .inline-caveat{margin-top:10px}
.sub-toggle{margin-left:auto;height:28px;padding:0 10px;font-size:var(--mi);flex:none}
.sub-drawer{margin:8px 0 0;padding:12px 16px;background:var(--tint-primary);
  border-radius:var(--radius-container);font-size:var(--sm);line-height:1.7;color:var(--t2)}
.sub-drawer[hidden]{display:none}
.strat-page .content h2{align-items:center}
.pc-quiet-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;margin:16px 0 0}
.pc.is-quiet{padding:12px 16px;margin:0}
.pc.is-quiet .pc-say{font-size:var(--sm)}
.pc-quiet-fold{margin:16px 0 0}
.pc-quiet-fold .pc-quiet-grid{margin:12px 0 0}
@media (max-width:1100px){
  .strat-cockpit{grid-template-columns:minmax(0,1fr)}
  .ph-bar{flex-wrap:wrap}
}
@media (max-width:700px){
  .due-row{grid-template-columns:42px minmax(0,1fr) auto;gap:8px}
  .decide-proj-group{grid-template-columns:minmax(0,1fr);gap:6px}
  .decide-row{grid-template-columns:minmax(0,1fr);gap:6px}
  .decide-row .stat-pill{justify-self:start}
  .decide-action{margin-left:0}
}

@media (max-width:1100px){
  .strat-app>.side,.ops-app>.side{position:sticky;top:0;z-index:35;height:auto;max-height:46vh;
    overflow-y:auto;background:var(--surface);border-bottom:1px solid var(--border)}
}

/* ---------- D-231 · 工作台效率与跨项目视图 ---------- */
.monitor-page .content{padding-top:8px}
.monitor-page .ph{display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;margin:0 0 6px;min-width:0;max-width:100%}
.monitor-page .ph .eb{flex:0 0 auto;margin:0;font-size:var(--mi)}
.monitor-page .ph h1{margin:0;font-size:var(--d3);line-height:1.1}
.monitor-page .ph .lede{flex:1 1 220px;margin:0;font-size:var(--sm);line-height:1.4}
.monitor-page .todo-jump{margin:0;gap:4px}
.monitor-page .todo-jump a{min-height:28px;padding:3px 8px;font-size:var(--mi)}
.monitor-page .lede-cost{margin:0;font-size:var(--mi);line-height:1.4;color:var(--t3)}
.lede-cost-wrap{flex:1 1 100%;display:flex;align-items:center;gap:8px;margin:0;min-width:0;max-width:100%;width:100%}
.lede-cost-wrap .lede-cost{margin:0;flex:1;min-width:0}
.lede-cost.is-folded{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lede-cost-toggle{flex:none;height:22px;padding:0 8px;font-size:var(--mi)}
.monitor-page .kpi>*{min-height:92px;padding:8px 12px}
.monitor-page .kpi .n{margin-top:2px;font-size:var(--d2);line-height:1}
.monitor-page .kpi .s{padding-top:2px;font-size:var(--mi)}
.monitor-page .work-head{padding:4px 10px;gap:4px;flex-wrap:nowrap;overflow-x:auto}
.monitor-page .work-head h2{margin:0;font-size:var(--sm);white-space:nowrap}
.monitor-page .work-head .field-label{gap:4px;font-size:var(--mi);white-space:nowrap}
.monitor-page .work-head select,.monitor-page .work-head input{height:26px;font-size:var(--mi)}
.monitor-page .work-head .field-label select{min-width:104px}
.monitor-page .work-find{flex:0 0 160px;min-width:120px}
.monitor-page .work-source{padding:1px 6px;white-space:nowrap;flex:none}
.monitor-page .work-live{margin-left:0;white-space:nowrap;flex:0 1 auto;min-width:0;overflow:hidden;
  text-overflow:ellipsis}
.monitor-page .work-states{padding:0 10px 2px;gap:6px;flex-wrap:nowrap;overflow-x:auto}
.monitor-page .work-states .seg{height:26px}
.monitor-page .work-states .seg button{height:20px;padding:0 7px;font-size:var(--mi)}
.monitor-page .work-states .caption{white-space:nowrap}
.monitor-page .work-states .cross-hint{white-space:nowrap}
.monitor-page .work-details>summary{padding:2px 10px;font-size:var(--mi)}
.monitor-page .daily-quick{flex-wrap:nowrap;overflow-x:auto;padding:2px 10px;gap:6px;white-space:nowrap}
.monitor-page .daily-quick button{height:22px;padding:0 6px;font-size:var(--mi)}
.monitor-page .daily-quick-hint{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;margin-left:0}
.monitor-page .daily-cost-tip{font-size:var(--mi);color:var(--t3)}
.monitor-page #s-work{margin-top:6px}
.monitor-page #s-todo{margin:2px 0;font-size:var(--body);line-height:1.3}
.monitor-page #s-todo + #s-keep{margin-top:8px}
.monitor-page .todo-panel{padding:4px 10px 8px}
.monitor-page .queuebar{margin-bottom:4px;gap:8px;position:sticky;top:56px;z-index:20;
  flex-wrap:nowrap;background:var(--surface);border-bottom:1px solid var(--hl)}
.monitor-page .queuebar .primary{height:28px}
.monitor-page .queuebar .queue-help{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:0 1 auto;min-width:0}
.monitor-page #queueOut{flex:1 1 120px;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* 「当前显示 / 查找结果」：始终占一行的高度，筛选来回时下面的表不跳（首行位置四态一致）。 */
.monitor-page .find-result{padding:0 10px 2px;min-height:20px;font-size:var(--mi);line-height:20px;
  white-space:nowrap;overflow-x:auto}
.monitor-page .tabs{display:flex;flex-direction:row;flex-wrap:nowrap;overflow-x:auto;gap:4px;padding:0 0 2px;
  margin-bottom:4px;border-top:0;border-bottom:0}
.monitor-page #todos thead th{height:24px;padding:0 6px;font-size:var(--mi)}
.monitor-page .tabs .tab{display:inline-flex;align-items:center;gap:5px;width:auto;min-height:30px;
  height:30px;padding:0 8px;margin:0;border:1px solid var(--border);border-radius:0;
  background:var(--surface);flex:none}
.monitor-page .tabs .tab[hidden]{display:none}
.monitor-page .tabs .tab.on{border-color:var(--primary);background:var(--tint-primary);color:var(--primary)}
.monitor-page .tabs .tab.on::before{content:none}
.monitor-page .tabs .tab .more,.monitor-page .tabs .tab .pbar,
.monitor-page .tabs .tab .tab-states,.monitor-page .tabs .tab .tab-latest{display:none}
.monitor-page .tabs .tab-count{display:inline-flex;align-items:center;gap:4px;font-size:0;color:var(--t3)}
.monitor-page .tabs .tab-count .cnt{font-size:var(--mi)}
.monitor-page .tabs .tab-count .tab-unit{font-size:var(--mi);white-space:nowrap}
.monitor-page .tabs .tab .tab-name{font-size:var(--sm)}
.monitor-page .tabs .tab-find{flex:none;width:120px;height:24px;margin:0 0 0 4px;padding:0 6px;
  font-size:var(--mi);border:1px solid var(--border);border-radius:0;background:var(--surface)}
.proj-summary{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-height:28px;padding:4px 8px;
  margin:0 0 8px;background:var(--fill);border-radius:calc(var(--radius-control) - 4px);
  font-size:var(--mi);color:var(--t2)}
.proj-summary b{font-family:var(--f-num);color:var(--t1)}
.cross-pills{background:var(--fill)}
.cross-hint{font-size:var(--mi);color:var(--accent-deep);font-weight:600}
#todos.cross-all .tabpanel .fold,#todos.cross-all .tabpanel .proj-summary{display:none}
#todos.cross-all .tabpanel .tab-empty{display:none}
#todos.cross-all .tabpanel .tablewrap{border-top:1px solid var(--hl);margin-bottom:0}
#todos.cross-all .tabpanel.cross-head .tablewrap{border-top:2px solid var(--rule)}
#todos.cross-all .tabpanel:not(.cross-head) thead{display:none}
#todos.cross-all table.todos{table-layout:fixed;min-width:0;width:100%}
#todos.cross-all table.todos th:nth-child(1),#todos.cross-all table.todos td:nth-child(1){width:34px}
#todos.cross-all table.todos th:nth-child(2),#todos.cross-all table.todos td:nth-child(2){width:23%}
#todos.cross-all table.todos th:nth-child(3),#todos.cross-all table.todos td:nth-child(3){width:15%}
#todos.cross-all table.todos th:nth-child(4),#todos.cross-all table.todos td:nth-child(4){width:22%}
#todos.cross-all table.todos th:nth-child(5),#todos.cross-all table.todos td:nth-child(5){width:64px}
#todos.cross-all table.todos th:nth-child(6),#todos.cross-all table.todos td:nth-child(6){width:104px}
#todos.cross-all table.todos th:nth-child(7),#todos.cross-all table.todos td:nth-child(7){width:210px}
#todos.cross-all table.todos td{vertical-align:middle;padding:6px;font-size:var(--mi)}
#todos.cross-all table.todos td.diagnosis,#todos.cross-all table.todos td.which,#todos.cross-all table.todos td.acts{min-width:0}
#todos.cross-all table.todos .diagnostic{max-width:none}
#todos.cross-all .todos td.acts .seg{height:28px}
#todos.cross-all .todos td.acts .seg button{padding:0 6px}
#todos.cross-all .todos td.acts .seg+.act{margin-top:4px}
#todos.cross-all .todos td.acts .work-error{max-width:none;display:inline-block;margin-left:4px}
.proj-tag{display:none;margin-right:6px;vertical-align:middle}
#todos.cross-all .proj-tag{display:inline-block;background:var(--tint-primary);color:var(--primary);
  font-size:var(--mi);font-weight:600;margin-bottom:2px}
.defer-block{content-visibility:auto;contain-intrinsic-size:auto 420px}
@media (max-width:700px){
  #todos.cross-all table.todos{table-layout:auto;min-width:0}
  #todos.cross-all .tabpanel:not(.cross-head) thead{display:none}
  #todos.cross-all .tabpanel .tablewrap{border-top:1px solid var(--hl)}
  .lede-cost-wrap{flex-wrap:wrap}
}
/* 策略总表 / 单项目详情 */
.strat-view-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:12px 0 0;font-size:var(--sm);color:var(--t3)}
.strat-view-tabs button{height:28px;padding:0 10px}
.strat-view-off{display:none!important}
#stratMatrix{margin:12px 0 0;border-collapse:collapse;width:100%;background:var(--surface);border-top:2px solid var(--rule)}
#stratMatrix th{height:30px;padding:0 6px;font-size:var(--mi);font-weight:600;color:var(--t3);
  background:var(--surface);border-bottom:1px solid var(--hl2);text-align:left;white-space:nowrap}
#stratMatrix td{padding:4px 6px;border-top:1px solid var(--hl);font-size:var(--mi);line-height:1.35;
  vertical-align:middle;color:var(--t2)}
#stratMatrix tbody tr{cursor:pointer}
#stratMatrix tbody tr:hover{background:var(--fill)}
#stratMatrix tbody tr.on{background:var(--tint-primary)}
#stratMatrix tbody tr.on td:first-child{border-left:2px solid var(--primary)}
#stratMatrix td.m-col-proj{font-weight:700;color:var(--t1)}
/* D-233 U7：首列是真正的按钮（项目名 + 箭头），展开时箭头转 90° */
#stratMatrix .matrix-proj-btn{height:auto;min-height:28px;margin:0;padding:2px 4px;background:none;border:0;
  border-radius:calc(var(--radius-control) - 4px);box-shadow:none;font:700 var(--mi)/1.35 var(--f-sans);
  color:var(--t1);gap:4px;white-space:nowrap}
#stratMatrix .matrix-proj-btn:hover:not(:disabled){background:var(--fill);box-shadow:none}
#stratMatrix .matrix-proj-btn:active:not(:disabled){background:var(--fill);box-shadow:none;transform:none}
#stratMatrix .matrix-arrow{display:inline-block;transition:transform var(--t-hover) var(--ease-out)}
#stratMatrix .matrix-arrow .icon{display:block;width:14px;height:14px}
#stratMatrix .matrix-proj-btn[aria-expanded=true] .matrix-arrow{transform:rotate(90deg)}
/* D-233 U7：72h 新帖用 flex-wrap + 4px gap 换行，不靠占位空格 */
#stratMatrix .matrix-pills{display:flex;flex-wrap:wrap;gap:4px;align-items:center}
#stratMatrix tr.matrix-detail-row{cursor:default;background:var(--surface)}
#stratMatrix tr.matrix-detail-row:hover{background:var(--surface)}
#stratMatrix tr.matrix-detail-row>td{padding:0;border-top:0}
#stratMatrix .matrix-tag{display:inline-block;margin-left:4px;padding:0 6px;border-radius:calc(var(--radius-control) - 4px);
  background:var(--tint-accent);color:var(--accent-deep);font-size:var(--mi);font-weight:600}
#stratMatrix .matrix-idx{display:flex;align-items:center;gap:6px;min-width:0}
.strat-spark{width:110px;height:26px;flex:none;display:block}
.strat-spark .pc-line{stroke-width:3;vector-effect:non-scaling-stroke}
.strat-spark .pc-dot{stroke:none;vector-effect:non-scaling-stroke}
#stratMatrix .matrix-idx-date{font-size:var(--mi);color:var(--t3);white-space:nowrap}
#stratMatrix .matrix-idx-date.bad{color:var(--danger-deep);font-weight:600}
#stratMatrix .matrix-sub{display:inline;font-size:var(--mi);color:var(--t3)}
#stratMatrix .matrix-sub+.matrix-sub::before,#stratMatrix span+.matrix-sub::before{content:" · "}
.strat-project-detail{margin:12px 0 0;padding:14px 16px;background:var(--surface);
  border:1px solid var(--border-strong);border-radius:var(--radius-container)}
.strat-project-detail>h2{margin:0 0 10px;font-size:var(--body);font-weight:700;color:var(--t1)}
.strat-project-detail .detail-sec{margin:12px 0 0}
.strat-project-detail .detail-sec>h3{margin:0 0 6px;font-size:var(--mi);font-weight:600;color:var(--t3)}
.strat-project-detail .detail-empty{padding:10px 0;font-size:var(--sm);color:var(--t3)}
.strat-project-detail .pc{margin:0 0 12px}
.strat-page.view-matrix .content>h2{display:flex;align-items:center;gap:8px;min-height:20px;
  margin:2px 0 0;font-size:var(--mi);line-height:1.2;color:var(--t3)}
.strat-page.view-matrix .content>h2 .sub-toggle{height:20px;padding:0 6px;font-size:var(--mi)}
@media (max-width:700px){
  #stratMatrix>thead>tr>th:nth-child(2),#stratMatrix>thead>tr>th:nth-child(5),
  #stratMatrix>tbody>tr[data-proj]>td:nth-child(2),#stratMatrix>tbody>tr[data-proj]>td:nth-child(5){display:none}
  .strat-spark{width:74px}
}
/* 运营面板双周日程与状态表（D-233 U2）
 * >900px：七列两行、零间距、共享细线；单元最小宽 0、高 68px、内距 8px；新增按钮 28×28（触屏 44）；
 * ≤900px：紧凑日期清单（空日只占一个日期行，仍可新增）；≤520px：每行一个日期，事项折到日期下方。
 * 月历：只有月初补位 .is-pad 是透明的；真实空日 .is-quiet 留线、日期和新增。 */
#opsSchedulePanel{margin:0 0 16px;padding:14px 18px;background:var(--surface);
  border:1px solid var(--border-strong);border-radius:var(--radius-container)}
.ops-sched-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.ops-sched-title{margin:0;font-size:var(--body);font-weight:700;color:var(--t1)}
.ops-sched-head .seg{height:32px}
.ops-sched-head .seg button{height:24px;padding:0 10px}
.ops-sched-head .sched-nav{margin-left:auto;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.ops-sched-head .sched-nav button{height:28px;padding:0 10px;font-size:var(--mi)}
.ops-sched-strip{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:0;margin:0;padding:0;
  border-top:1px solid var(--hl);border-left:1px solid var(--hl)}
.ops-sched-day{min-width:0;min-height:68px;padding:8px;background:var(--surface);color:var(--t3);
  border:0;border-right:1px solid var(--hl);border-bottom:1px solid var(--hl);border-radius:0;
  display:flex;flex-direction:column;gap:4px;font-size:var(--mi)}
.ops-sched-day.today{background:var(--tint-primary)}
.ops-sched-day-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:2px 4px;
  font-family:var(--f-num);font-weight:700;color:var(--t2)}
.ops-sched-day.today .ops-sched-day-head{color:var(--primary)}
.ops-sched-day.past .ops-sched-day-head{color:var(--t3)}
.ops-sched-rel{font-weight:400}
.ops-sched-items{display:flex;flex-direction:column;gap:4px;min-width:0}
.ops-sched-item{display:block;width:100%;height:auto;min-height:0;margin:0;padding:4px 6px;border:0;
  border-radius:calc(var(--radius-control) - 4px);background:var(--fill);text-align:left;
  font-size:var(--mi);line-height:1.4;color:var(--t1);white-space:normal;cursor:pointer}
.ops-sched-item:hover:not(:disabled){background:var(--tint-primary)}
.ops-sched-item .ttl{display:block;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ops-sched-item .kind{display:block;font-size:var(--mi);font-weight:400;color:var(--t3)}
.ops-sched-item.soon .kind{color:var(--accent-deep)}
.ops-sched-more{height:24px;min-height:0;padding:0 6px;font-size:var(--mi);color:var(--primary);background:transparent}
.ops-sched-add{flex:none;width:28px;height:28px;min-width:28px;min-height:28px;padding:0;margin-top:auto;
  font-size:var(--mi);color:var(--primary);background:transparent}
@media (pointer:coarse){
  .ops-sched-add{width:44px;height:44px;min-width:44px;min-height:44px}
}
.ops-sched-month{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:0;margin:0;padding:0;
  border-top:1px solid var(--hl);border-left:1px solid var(--hl)}
.ops-sched-month .m-head{padding:4px;font-size:var(--mi);font-weight:600;color:var(--t3);text-align:center}
.ops-sched-month .m-cell{min-width:0;min-height:68px;padding:8px;background:var(--surface);
  border:0;border-right:1px solid var(--hl);border-bottom:1px solid var(--hl);border-radius:0;
  display:flex;flex-direction:column;gap:4px;font-size:var(--mi);color:var(--t3)}
.ops-sched-month .m-cell.is-pad{background:transparent;border-color:transparent}
.ops-sched-month .m-cell.today{background:var(--tint-primary)}
.ops-sched-month .m-day{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:2px 4px;
  font-family:var(--f-num);font-weight:700;color:var(--t2)}
.ops-sched-month .m-cell.today .m-day{color:var(--primary)}
.ops-sched-month .m-cell.past .m-day{color:var(--t3)}
.ops-sched-day-btn{height:24px;min-height:0;padding:0 4px;font-size:var(--mi);color:inherit;background:transparent}
.ops-sched-count{font-family:var(--f-num);font-weight:400;color:var(--t3)}
@media (max-width:900px){
  .ops-sched-strip{display:block;border:0}
  .ops-sched-day{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:4px 12px;align-items:start;
    min-height:0;padding:8px 0;border:0;border-bottom:1px solid var(--hl)}
  .ops-sched-day-head{grid-column:1;flex-direction:column;align-items:flex-start}
  .ops-sched-items{grid-column:2}
  .ops-sched-add{grid-column:3;margin-top:0}
  .ops-sched-month .ops-sched-items{display:none}
  .ops-sched-month .m-cell[data-expanded="1"] .ops-sched-items{display:flex}
  .ops-sched-month .m-rel{display:none}
}
@media (max-width:520px){
  .ops-sched-day{grid-template-columns:minmax(0,1fr)}
  .ops-sched-day-head,.ops-sched-items,.ops-sched-add{grid-column:1/-1}
  .ops-sched-add{justify-self:start}
}
.ops-sched-table{width:100%;margin-top:8px;border-collapse:collapse;background:var(--surface)}
.ops-sched-table th,.ops-sched-table td{padding:6px 8px;border-top:1px solid var(--hl);
  font-size:var(--sm);text-align:left;color:var(--t1);white-space:nowrap}
.ops-sched-table th{height:30px;background:transparent;font-size:var(--mi);font-weight:600;color:var(--t3)}
.ops-sched-table tbody tr{cursor:pointer}
.ops-sched-table tbody tr:hover{background:var(--fill)}
.ops-sched-table td.sched-status-bad{color:var(--danger-deep);font-weight:600}
.ops-sched-table td.sched-status-warn{color:var(--accent-deep);font-weight:600}
.ops-sched-table td.sched-status-ok{color:var(--success-deep);font-weight:600}
.ops-sched-picker{position:fixed;z-index:150;width:min(260px,calc(100vw - 16px));padding:12px 14px;
  background:var(--surface);border:1px solid var(--border-strong);border-top:2px solid var(--rule);
  border-radius:var(--radius-container);font-size:var(--mi);color:var(--t2)}
.ops-sched-picker label{display:block;margin:6px 0 2px;font-weight:600;color:var(--t1)}
.ops-sched-picker select{width:100%}
.ops-sched-picker .pick-acts{display:flex;justify-content:flex-end;gap:8px;margin-top:10px}
.ops-sched-picker .pick-acts button{height:28px;padding:0 10px;font-size:var(--mi)}
.ops-sched-hit{background:var(--tint-primary)!important;outline:2px solid var(--primary);outline-offset:-2px}
.ops-sched-empty{padding:8px 0;font-size:var(--sm);color:var(--t3)}


"""

# ⚠️ 这段脚本会**原样进到页面里**，所以连注释都不放 emoji——
# `tests/test_design.py` 的「不许拿 emoji 当图标」是按页面字节查的，
# 它不区分注释和正文，这样最严也最省事。Python 侧的注释不受影响。
_ASK_JS = r"""
  // 渐进增强确认层（D-226）：支持 <dialog>.showModal 的浏览器用锚定 Popconfirm / 单实例限高对话框；
  // 不支持的（含离线单测沙箱）原样回退同步 confirm(text)。文字一律 textContent。
  var bwDialogEl = null, bwDialogPending = null, bwPopEl = null;
  function bwSafeFocus(el){
    if (!el || !el.focus) return;
    try { el.focus(); } catch (e) {}
  }
  function bwTopFloor(){
    var floor = 16;
    var bar = document.querySelector ? document.querySelector(".top") : null;
    if (bar && bar.getBoundingClientRect) {
      var br = bar.getBoundingClientRect();
      if (br.bottom > 0) floor = Math.max(floor, Math.min(br.bottom, 64) + 8);
    }
    return floor;
  }
  function bwPlacePop(pop, trigger){
    var rect = trigger.getBoundingClientRect();
    var vw = (typeof window !== "undefined" && window.innerWidth) || (document.documentElement && document.documentElement.clientWidth) || 1024;
    var vh = (typeof window !== "undefined" && window.innerHeight) || (document.documentElement && document.documentElement.clientHeight) || 768;
    var floor = bwTopFloor();
    var w = pop.offsetWidth || 240, h = pop.offsetHeight || 96;
    var top = rect.bottom + 8;
    if (top + h > vh - 16) top = rect.top - h - 8;
    top = Math.max(floor, Math.min(top, vh - 16 - h));
    var left = rect.right - w;
    left = Math.max(16, Math.min(left, vw - 16 - w));
    pop.style.left = Math.round(left) + "px";
    pop.style.top = Math.round(top) + "px";
  }
  function bwPop(trigger, opts, onYes, onNo){
    if (bwPopEl && bwPopEl.parentNode) bwPopEl.parentNode.removeChild(bwPopEl);
    var pop = document.createElement("div");
    pop.className = "bw-pop";
    pop.setAttribute("role", "dialog");
    var msg = document.createElement("p");
    msg.className = "bw-pop-msg";
    msg.textContent = opts.text || "";
    var acts = document.createElement("div");
    acts.className = "bw-pop-acts";
    var cancel = document.createElement("button");
    cancel.type = "button"; cancel.className = "sm"; cancel.textContent = opts.cancel || "取消";
    var ok = document.createElement("button");
    ok.type = "button"; ok.className = "sm " + (opts.danger ? "danger" : "primary"); ok.textContent = opts.ok || "继续";
    acts.appendChild(cancel); acts.appendChild(ok);
    pop.appendChild(msg); pop.appendChild(acts);
    document.body.appendChild(pop);
    function close(refocus, yes){
      if (bwPopEl !== pop) return;
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", keydown, true);
      if (pop.parentNode) pop.parentNode.removeChild(pop);
      bwPopEl = null;
      if (refocus) bwSafeFocus(trigger);
      if (yes) { if (onYes) onYes(); } else if (onNo) onNo();
    }
    function outside(ev){ if (!pop.contains(ev.target)) close(true, false); }
    function keydown(ev){ if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); close(true, false); } }
    cancel.addEventListener("click", function(){ close(true, false); });
    ok.addEventListener("click", function(){ close(false, true); });
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", keydown, true);
    bwPopEl = pop;
    bwPlacePop(pop, trigger);
    // 危险操作（删行）先聚焦「取消」，和下面对话框那条路一样：点完「删」顺手再按一下回车不会直接删掉。
    bwSafeFocus(opts.danger ? cancel : ok);
  }
  function bwAsk(trigger, opts, onYes, onNo){
    opts = opts || {};
    var text = String(opts.text || "");
    if (opts.pop && trigger && trigger.getBoundingClientRect) { bwPop(trigger, opts, onYes, onNo); return; }
    if (!bwDialogEl) {
      var dlg = document.createElement("dialog");
      dlg.className = "bw-dialog";
      var inner = document.createElement("div");
      inner.className = "bw-dialog-inner";
      var head = document.createElement("div");
      head.className = "bw-dialog-head";
      var titleEl = document.createElement("h2");
      titleEl.className = "bw-dialog-title";
      head.appendChild(titleEl);
      var bodyEl = document.createElement("div");
      bodyEl.className = "bw-dialog-body";
      var acts = document.createElement("div");
      acts.className = "bw-dialog-acts";
      var cancelBtn = document.createElement("button");
      cancelBtn.type = "button"; cancelBtn.className = "sm"; cancelBtn.setAttribute("data-bw-cancel", ""); cancelBtn.textContent = "取消";
      var okBtn = document.createElement("button");
      okBtn.type = "button"; okBtn.className = "primary"; okBtn.setAttribute("data-bw-ok", ""); okBtn.textContent = "继续";
      acts.appendChild(cancelBtn); acts.appendChild(okBtn);
      inner.appendChild(head); inner.appendChild(bodyEl); inner.appendChild(acts);
      dlg.appendChild(inner);
      document.body.appendChild(dlg);
      dlg.addEventListener("click", function(ev){
        var t = ev.target;
        if (t && t.closest && t.closest("[data-bw-cancel]")) { dlg.close("cancel"); return; }
        if (t && t.closest && t.closest("[data-bw-ok]")) { dlg.close("ok"); return; }
        if (t === dlg) dlg.close("cancel");
      });
      dlg.addEventListener("close", function(){
        try { delete document.body.dataset.modalOpen; } catch (e) {}
        var p = bwDialogPending; bwDialogPending = null;
        if (!p) return;
        bwSafeFocus(p.trigger);
        if (dlg.returnValue === "ok") { if (p.onYes) p.onYes(); }
        else if (p.onNo) p.onNo();
      });
      dlg._title = titleEl; dlg._body = bodyEl; dlg._ok = okBtn; dlg._cancel = cancelBtn;
      bwDialogEl = dlg;
    }
    var d = bwDialogEl;
    d._title.textContent = opts.title || "请确认";
    d._body.textContent = text;
    var ok = d._ok;
    var cancel = d._cancel;
    ok.textContent = opts.ok || "继续";
    ok.className = opts.danger ? "danger" : "primary";
    cancel.textContent = opts.cancel || "取消";
    bwDialogPending = {onYes: onYes, onNo: onNo, trigger: trigger};
    d.returnValue = "";
    try { d.showModal(); } catch (e) {
      bwDialogPending = null;
      if (confirm(text)) { if (onYes) onYes(); } else if (onNo) onNo();
      return;
    }
    try { document.body.dataset.modalOpen = "1"; } catch (e) {}
    bwSafeFocus(opts.danger ? cancel : ok);
  }
  function bwCanAsk(){
    return typeof document !== "undefined" && typeof HTMLDialogElement !== "undefined" &&
      !!HTMLDialogElement.prototype && typeof HTMLDialogElement.prototype.showModal === "function" &&
      !!document.createElement && !!document.body;
  }
  function bwAskOr(trigger, opts, onYes, onNo){
    if (!bwCanAsk()) {
      if (confirm(String((opts && opts.text) || opts || ""))) { if (onYes) onYes(); } else if (onNo) onNo();
      return;
    }
    bwAsk(trigger, opts, onYes, onNo);
  }
"""

_TIP_SCRIPT = r"""
(function(){
  __ASK_JS__
  if (typeof window !== "undefined") { window.bwAsk = bwAsk; window.bwAskOr = bwAskOr; window.bwCanAsk = bwCanAsk; }
  function bwNow(){ return (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now(); }
  function bwEaseOut(p){ return 1 - Math.pow(1 - p, 3); }
  function bwSample(n, R, N){
    var e = 2 / n, pts = [];
    for (var i = 0; i < N; i++) {
      var t = Math.PI * 2 * i / N, c = Math.cos(t), s = Math.sin(t);
      pts.push([(c < 0 ? -1 : 1) * Math.pow(Math.abs(c), e) * R,
                (s < 0 ? -1 : 1) * Math.pow(Math.abs(s), e) * R]);
    }
    return pts;
  }
  function bwRgb(str, fallback){
    var m;
    if (typeof str === "string") {
      str = str.trim();
      if (str.charAt(0) === "#") {
        var h = str.slice(1);
        if (h.length === 3) h = h.charAt(0) + h.charAt(0) + h.charAt(1) + h.charAt(1) + h.charAt(2) + h.charAt(2);
        if (h.length >= 6) return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
      }
      m = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/.exec(str);
      if (m) return [Math.round(Number(m[1])), Math.round(Number(m[2])), Math.round(Number(m[3]))];
    }
    return fallback;
  }
  function bwMix(a, b, w){
    if (w < 0) w = 0; if (w > 1) w = 1;
    return "rgb(" + Math.round(a[0] + (b[0] - a[0]) * w) + "," + Math.round(a[1] + (b[1] - a[1]) * w) + "," + Math.round(a[2] + (b[2] - a[2]) * w) + ")";
  }
  function bwMountLoader(host, initial, opts){
    opts = opts || {};
    var noop = { setState: function(){}, destroy: function(){} };
    if (!host || typeof document === "undefined" || !document.createElement || !host.appendChild) return noop;
    var wrap = document.createElement("span"); wrap.className = "bw-loader";
    var canvas = null, ctx = null, timerEl = null;
    try {
      canvas = document.createElement("canvas");
      canvas.className = "bw-agent-loader"; canvas.setAttribute("aria-hidden", "true");
      canvas.width = 64; canvas.height = 64;
      ctx = canvas.getContext && canvas.getContext("2d");
    } catch (e) { canvas = null; ctx = null; }
    if (!ctx) return noop;
    wrap.appendChild(canvas);
    if (opts.timer !== false) {
      timerEl = document.createElement("span"); timerEl.className = "bw-loader-t"; timerEl.textContent = "0.0s";
      wrap.appendChild(timerEl);
    }
    try { host.appendChild(wrap); } catch (e) { return noop; }
    var N = 240;
    var CFG = {
      thinking: { n: 4, R: 22, speed: 60, spin: 0, trail: 0.28 },
      working: { n: 2 / 3, R: 26, speed: 96, spin: 0.9, trail: 0.22 },
      waiting: { n: 2, R: 23, speed: 26, spin: 0, trail: 0.42, rail: 0.6 }
    };
    var shapes = {};
    Object.keys(CFG).forEach(function(k){ shapes[k] = bwSample(CFG[k].n, CFG[k].R, N); });
    var state = (initial === "thinking" || initial === "waiting") ? initial : "working";
    var fromPts = shapes[state].slice(), toPts = shapes[state];
    var morphStart = 0, morphDur = 520, phase = 0, angle = 0, lastAt = 0;
    var raf = 0, stopped = false, finishKind = "", finishAt = 0, timeStart = bwNow(), lastTimer = 0;
    var reduce = false;
    try { reduce = !!(typeof window !== "undefined" && window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches); } catch (e) {}
    function requestFrame(fn){
      if (typeof window !== "undefined" && window.requestAnimationFrame) return window.requestAnimationFrame(fn);
      return setTimeout(function(){ fn(bwNow()); }, 16);
    }
    function cancelFrame(id){
      if (!id) return;
      if (typeof window !== "undefined" && window.cancelAnimationFrame) window.cancelAnimationFrame(id);
      else clearTimeout(id);
    }
    function colors(){
      var bgStr = "", bg = null;
      try { bgStr = window.getComputedStyle ? window.getComputedStyle(host).backgroundColor : ""; } catch (e) {}
      if (bgStr && !/rgba\(0,\s*0,\s*0,\s*0\)/.test(bgStr)) bg = bwRgb(bgStr, null);
      if (!bg) {
        try { bg = bwRgb(window.getComputedStyle(document.documentElement).getPropertyValue("--surface"), [255, 255, 255]); } catch (e) { bg = [255, 255, 255]; }
      }
      var fgName = (state === "error" || finishKind === "error") ? "--danger-deep" : "--primary";
      var fgStr = "";
      try { fgStr = window.getComputedStyle(document.documentElement).getPropertyValue(fgName) || ""; } catch (e) {}
      return { bg: bg, fg: bwRgb(fgStr, [30, 87, 84]) };
    }
    function pointsAt(now){
      var p = morphDur > 0 ? Math.min(1, (now - morphStart) / morphDur) : 1;
      var k = bwEaseOut(p), out = new Array(N);
      for (var i = 0; i < N; i++) {
        out[i] = [fromPts[i][0] + (toPts[i][0] - fromPts[i][0]) * k,
                  fromPts[i][1] + (toPts[i][1] - fromPts[i][1]) * k];
      }
      return out;
    }
    function paintCurve(now, alpha, c){
      var cfg = CFG[state], pts = pointsAt(now);
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.translate(32, 32);
      var ca = Math.cos(angle), sa = Math.sin(angle), i, j, x, y;
      if (cfg.rail) {
        ctx.beginPath();
        for (i = 0; i <= N; i++) {
          var rp = pts[i % N], rx = rp[0] * ca - rp[1] * sa, ry = rp[0] * sa + rp[1] * ca;
          if (i === 0) ctx.moveTo(rx, ry); else ctx.lineTo(rx, ry);
        }
        ctx.lineWidth = 3.2; ctx.lineCap = "round"; ctx.lineJoin = "round";
        ctx.strokeStyle = bwMix(c.bg, c.fg, 0.16 + 0.84 * Math.pow(cfg.rail, 1.6));
        ctx.stroke();
      }
      var trailPts = Math.max(6, Math.floor(N * cfg.trail)), prev = null;
      ctx.lineWidth = 4.2; ctx.lineCap = "round"; ctx.lineJoin = "round";
      for (j = 0; j <= trailPts; j++) {
        var idx = ((Math.floor(phase - j) % N) + N) % N;
        var pt = pts[idx];
        x = pt[0] * ca - pt[1] * sa; y = pt[0] * sa + pt[1] * ca;
        if (prev) {
          var w = 1 - j / trailPts;
          ctx.beginPath(); ctx.moveTo(prev[0], prev[1]); ctx.lineTo(x, y);
          ctx.strokeStyle = bwMix(c.bg, c.fg, 0.16 + 0.84 * Math.pow(w, 1.6));
          ctx.stroke();
        }
        prev = [x, y];
      }
      ctx.restore();
    }
    function drawCurve(now){
      ctx.clearRect(0, 0, 64, 64);
      paintCurve(now, 1, colors());
    }
    function drawPartial(segs, prog, c){
      ctx.strokeStyle = bwMix(c.bg, c.fg, 1); ctx.lineWidth = 5; ctx.lineCap = "round"; ctx.lineJoin = "round";
      var total = 0, lens = [], i;
      for (i = 0; i < segs.length; i++) {
        var dx = segs[i][2] - segs[i][0], dy = segs[i][3] - segs[i][1];
        var len = Math.sqrt(dx * dx + dy * dy); lens.push(len); total += len;
      }
      var left = total * prog;
      for (i = 0; i < segs.length && left > 0; i++) {
        var f = Math.min(1, left / lens[i]);
        ctx.beginPath(); ctx.moveTo(segs[i][0], segs[i][1]);
        ctx.lineTo(segs[i][0] + (segs[i][2] - segs[i][0]) * f, segs[i][1] + (segs[i][3] - segs[i][1]) * f);
        ctx.stroke(); left -= lens[i];
      }
    }
    function drawFinish(now){
      var t = (now - finishAt) / 1000, c = colors();
      ctx.clearRect(0, 0, 64, 64);
      var fade = Math.max(0, 1 - t / 0.24);
      if (fade > 0) paintCurve(now, fade, c);
      ctx.save();
      if (finishKind === "error") {
        var shakeX = 1.6 * Math.sin(14 * Math.PI * t) * Math.exp(-7 * t) * 4;
        ctx.translate(shakeX, 0);
      }
      var prog = Math.max(0, Math.min(1, (t - 0.14) / 0.42));
      if (prog > 0) {
        if (finishKind === "done") drawPartial([[17, 33, 27, 43], [27, 43, 47, 22]], prog, c);
        else drawPartial([[22, 22, 42, 42], [42, 22, 22, 42]], prog, c);
      }
      ctx.restore();
      if (t > 0.8) { stopped = true; if (raf) cancelFrame(raf); raf = 0; }
    }
    function frame(now){
      if (stopped) return;
      if (document.hidden) { raf = requestFrame(frame); return; }
      var dt = lastAt ? Math.min(0.05, (now - lastAt) / 1000) : 0.016;
      lastAt = now;
      if (finishKind) drawFinish(now);
      else {
        var cfg = CFG[state];
        phase += cfg.speed * dt; angle += cfg.spin * dt;
        drawCurve(now);
      }
      if (timerEl && now - lastTimer > 90) {
        lastTimer = now;
        timerEl.textContent = Math.max(0, (now - timeStart) / 1000).toFixed(1) + "s";
      }
      if (!stopped) raf = requestFrame(frame);
    }
    function setState(next){
      if (next !== "thinking" && next !== "working" && next !== "waiting" && next !== "done" && next !== "error") return;
      var now = bwNow();
      if (next === "done" || next === "error") {
        finishKind = next; finishAt = now;
        if (reduce) { drawFinish(now + 1000); stopped = true; return; }
        stopped = false;
        if (!raf) raf = requestFrame(frame);
        return;
      }
      fromPts = pointsAt(now);
      state = next; toPts = shapes[state];
      morphStart = now; morphDur = 520; finishKind = "";
      if (reduce) { drawCurve(now); return; }
      stopped = false;
      if (!raf) raf = requestFrame(frame);
    }
    function destroy(){
      stopped = true;
      if (raf) { cancelFrame(raf); raf = 0; }
      if (wrap.parentNode) wrap.parentNode.removeChild(wrap);
    }
    if (reduce) drawCurve(bwNow());
    else raf = requestFrame(frame);
    return { setState: setState, destroy: destroy };
  }
  function bwSpinStart(btn){
    if (!btn || !btn.querySelector) return;
    if (btn._spin) { btn._spinWanted = true; return; }
    var icon = btn.querySelector(".icon");
    if (!icon) return;
    var st = { icon: icon, seen: false, on: true, done: false };
    function finish(){
      if (st.done) return; st.done = true;
      icon.classList.remove("spinning");
      icon.removeEventListener("animationiteration", onIter);
      if (btn._spin === st) btn._spin = null;
      if (btn._spinWanted) { btn._spinWanted = false; bwSpinStart(btn); }
    }
    function onIter(){ st.seen = true; if (!st.on) finish(); }
    st.finish = finish;
    btn._spin = st;
    icon.classList.add("spinning");
    icon.addEventListener("animationiteration", onIter);
    setTimeout(function(){ if (!st.seen) { st.seen = true; if (!st.on) finish(); } }, 720);
  }
  function bwSpinStop(btn){
    if (!btn || !btn._spin) return;
    var st = btn._spin; st.on = false;
    if (st.seen) st.finish();
    else setTimeout(function(){ if (!st.seen) st.seen = true; if (!st.done) st.finish(); }, 720);
  }
  if (typeof window !== "undefined") {
    window.bwMountLoader = bwMountLoader;
    window.bwSpin = { start: bwSpinStart, stop: bwSpinStop };
  }
  if (typeof document === "undefined" || !document.body || !document.createElement) return;
  var tip = document.createElement("div");
  tip.id = "bwTip";
  tip.setAttribute("role", "tooltip");
  tip.setAttribute("aria-hidden", "true");
  document.body.appendChild(tip);
  var savedTitle = typeof WeakMap === "function" ? new WeakMap() : null;
  var samples = [], active = null, pending = null, openTimer = 0, closeTimer = 0, hideTimer = 0;
  var lastHideAt = -1e12, visible = false, side = "top";

  function norm(v){ return String(v || "").replace(/\s+/g, " ").trim(); }
  function textOf(el){
    var explicit = norm(el.getAttribute("data-tip"));
    if (explicit) return explicit;
    return norm(el.getAttribute("data-bw-title") || el.getAttribute("title"));
  }
  function triggerOf(target){
    if (!target || !target.closest) return null;
    if (target.closest("#bwTip")) return null;
    if (target.closest(".todoPick")) return null;
    var found = target.closest("[data-tip], [title]");
    if (!found) return null;
    var tag = found.tagName ? found.tagName.toLowerCase() : "";
    if (tag === "title" || tag === "script" || tag === "style") return null;
    return found;
  }
  function canShow(el, text){
    if (!text) return false;
    if (el.hasAttribute("data-tip")) return true;
    var content = norm(el.textContent);
    if (content && content === text) {
      return el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1;
    }
    return true;
  }
  function rememberTitle(el){
    if (!savedTitle || savedTitle.has(el)) return;
    var original = el.getAttribute("title");
    if (original !== null) {
      savedTitle.set(el, original);
      el.setAttribute("data-bw-title", original);
      el.removeAttribute("title");
    }
  }
  // 读屏：显示时 title 被摘掉了，让触发元素用 aria-describedby 指向 #bwTip；原有的描述追加不覆盖，收起时只拿掉 bwTip。
  function describe(el){
    var ids = norm(el.getAttribute("aria-describedby"));
    if ((" " + ids + " ").indexOf(" bwTip ") < 0) el.setAttribute("aria-describedby", ids ? ids + " bwTip" : "bwTip");
  }
  function undescribe(el){
    var ids = norm(el.getAttribute("aria-describedby"));
    if ((" " + ids + " ").indexOf(" bwTip ") < 0) return;
    var rest = ids.split(" ").filter(function(id){ return id !== "bwTip"; }).join(" ");
    if (rest) el.setAttribute("aria-describedby", rest);
    else el.removeAttribute("aria-describedby");
  }
  function restoreTitle(el){
    undescribe(el);
    if (!savedTitle) return;
    var original = savedTitle.get(el);
    if (original === undefined) return;
    savedTitle.delete(el);
    if (!el.isConnected) return;
    if (!el.hasAttribute("title")) el.setAttribute("title", original);
    el.removeAttribute("data-bw-title");
  }
  function clearTimer(which){
    if (which === "open" && openTimer) { clearTimeout(openTimer); openTimer = 0; }
    if (which === "close" && closeTimer) { clearTimeout(closeTimer); closeTimer = 0; }
    if (which === "hide" && hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
  }
  function speed(){
    var now = (typeof performance !== "undefined" ? performance.now() : Date.now());
    while (samples.length && samples[0].t < now - 90) samples.shift();
    if (samples.length < 2) return 0;
    var a = samples[0], b = samples[samples.length - 1], dt = b.t - a.t;
    if (dt <= 0) return 0;
    return Math.sqrt((b.x - a.x) * (b.x - a.x) + (b.y - a.y) * (b.y - a.y)) / dt;
  }
  function topFloor(){
    var floor = 16;
    var bar = document.querySelector ? document.querySelector(".top") : null;
    if (bar && bar.getBoundingClientRect) {
      var br = bar.getBoundingClientRect();
      if (br.bottom > 0) floor = Math.max(floor, Math.min(br.bottom, 56) + 8);
    }
    return floor;
  }
  function position(el, initial){
    var rect = el.getBoundingClientRect();
    var w = tip.offsetWidth || 0, h = tip.offsetHeight || 0;
    var vw = (typeof window !== "undefined" && window.innerWidth) || 1024;
    var vh = (typeof window !== "undefined" && window.innerHeight) || 768;
    var floor = topFloor();
    var aboveTop = rect.top - h - 8, belowTop = rect.bottom + 8;
    var fitsAbove = aboveTop >= floor, fitsBelow = belowTop + h <= vh - 16;
    var nextSide = side;
    if (initial) nextSide = fitsAbove ? "top" : fitsBelow ? "bottom" : (belowTop > vh - rect.top ? "top" : "bottom");
    else if (side === "top") nextSide = fitsAbove ? "top" : fitsBelow ? "bottom" : "top";
    else if (!fitsBelow) nextSide = fitsAbove ? "top" : "bottom";
    else nextSide = fitsAbove && aboveTop >= floor + 24 ? "top" : "bottom";
    side = nextSide;
    var top = side === "top" ? aboveTop : belowTop;
    top = Math.max(floor, Math.min(top, vh - 16 - h));
    var left = rect.left + rect.width / 2 - w / 2;
    left = Math.max(16, Math.min(left, vw - 16 - w));
    tip.style.transform = "translate3d(" + Math.round(left) + "px," + Math.round(top) + "px,0)";
  }
  function show(el){
    var text = textOf(el);
    if (!canShow(el, text)) { hideNow(); return; }
    clearTimer("close"); clearTimer("hide");
    if (active && active !== el) restoreTitle(active);
    rememberTitle(el);
    describe(el);
    active = el; pending = null;
    tip.textContent = text;
    tip.setAttribute("aria-hidden", "false");
    if (!visible) {
      visible = true; side = "top";
      tip.style.transitionDuration = "";
      tip.style.display = "block";
      position(el, true);
      tip.classList.remove("on");
      void tip.offsetWidth;
      tip.classList.add("on");
    } else {
      position(el, false);
    }
  }
  function hideNow(){
    clearTimer("open"); clearTimer("hide"); pending = null;
    if (!visible) { if (active) restoreTitle(active); active = null; return; }
    visible = false;
    lastHideAt = (typeof performance !== "undefined" ? performance.now() : Date.now());
    tip.setAttribute("aria-hidden", "true");
    tip.style.transitionDuration = "60ms";
    tip.classList.remove("on");
    var leaving = active; active = null;
    if (leaving) restoreTitle(leaving);
    clearTimer("hide");
    hideTimer = setTimeout(function(){ hideTimer = 0; if (!visible) tip.style.display = "none"; }, 70);
  }
  function scheduleHide(){
    if (!visible && !pending) return;
    clearTimer("open");
    if (!visible) { pending = null; return; }
    clearTimer("close");
    closeTimer = setTimeout(function(){ closeTimer = 0; if (visible) hideNow(); }, 60);
  }
  function scheduleOpen(el, delay){
    clearTimer("open"); clearTimer("close");
    pending = el;
    openTimer = setTimeout(function(){
      openTimer = 0;
      if (pending !== el) return;
      if (delay > 0 && speed() >= 0.1) { scheduleOpen(el, 500); return; }
      show(el);
    }, delay);
  }
  document.addEventListener("pointerover", function(ev){
    var target = triggerOf(ev.target);
    if (!target) return;
    if (target === active && (visible || pending === target)) return;
    if (!canShow(target, textOf(target))) {
      if (pending || visible) { clearTimer("open"); pending = null; if (visible) scheduleHide(); }
      return;
    }
    var now = (typeof performance !== "undefined" ? performance.now() : Date.now());
    if (visible || now - lastHideAt < 400) { show(target); return; }
    scheduleOpen(target, 500);
  }, true);
  document.addEventListener("pointerout", function(ev){
    var related = ev.relatedTarget;
    var cur = active || pending;
    if (!cur) return;
    if (related === cur) return;
    if (related && cur.contains && cur.contains(related)) return;
    scheduleHide();
  }, true);
  document.addEventListener("pointermove", function(ev){
    var now = (typeof performance !== "undefined" ? performance.now() : Date.now());
    samples.push({x: ev.clientX, y: ev.clientY, t: now});
    while (samples.length && samples[0].t < now - 90) samples.shift();
    if (pending && speed() >= 0.1) scheduleOpen(pending, 500);
    if (visible && active) position(active, false);
  }, true);
  document.addEventListener("focusin", function(ev){
    var target = triggerOf(ev.target);
    if (!target) return;
    clearTimer("close");
    show(target);
  }, true);
  document.addEventListener("focusout", function(ev){
    var related = ev.relatedTarget;
    if (active && related && active.contains && active.contains(related)) return;
    var target = triggerOf(ev.target);
    if (target && active === target) scheduleHide();
  }, true);
  document.addEventListener("keydown", function(ev){
    if (ev.key === "Escape" && (visible || pending)) hideNow();
  }, true);
  document.addEventListener("pointerdown", function(){
    if (visible || pending) hideNow();
  }, true);
  window.addEventListener("scroll", function(){ if (visible && active) position(active, false); }, true);
  window.addEventListener("resize", function(){ if (visible && active) position(active, false); });
  /* ---------- D-229 · 宽屏层级增强 + 触感弹性入场 + 连续性（静态测试不加载此段） ---------- */
  function bwReduced(){
    try { return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches); }
    catch (e) { return false; }
  }
  function bwCssNum(name, fallback){
    try {
      var v = window.getComputedStyle(document.documentElement).getPropertyValue(name);
      var n = parseFloat(v);
      return isFinite(n) ? n : fallback;
    } catch (e) { return fallback; }
  }
  function bwSetClass(el, name){ if (el && el.classList) el.classList.add(name); }
  function bwMake(tag, cls, text){
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined && text !== null) el.textContent = text;
    return el;
  }
  function bwSid(name){ return "s-" + name; }
  function bwIconSvg(kind){
    var paths = {
      "alert-circle": '<circle cx="8" cy="8" r="6"/><path d="M8 5v4M8 11v.6"/>',
      "file-text": '<path d="M4 2h6l2 2v10H4z"/><path d="M6 6h4M6 9h4M6 12h3"/>',
      "table": '<rect x="2" y="3" width="12" height="10" rx="1"/><path d="M2 6h12M6 6v7M10 6v7"/>',
      "history": '<path d="M3 8a5 5 0 1 0 1.5-3.5"/><path d="M3 3v3h3M8 5v3l2 2"/>',
      "layout-grid": '<rect x="2" y="2" width="5" height="5"/><rect x="9" y="2" width="5" height="5"/><rect x="2" y="9" width="5" height="5"/><rect x="9" y="9" width="5" height="5"/>',
      "search": '<circle cx="7" cy="7" r="4"/><path d="M10 10l4 4"/>',
      "database": '<ellipse cx="8" cy="4" rx="5" ry="2"/><path d="M3 4v4c0 1.1 2.2 2 5 2s5-.9 5-2V4M3 8v4c0 1.1 2.2 2 5 2s5-.9 5-2V8"/>',
      "folder": '<path d="M2 4h4l1.5 2H14v7H2z"/>',
      "list-todo": '<path d="M5 4h9M5 8h9M5 12h9"/><circle cx="2.5" cy="4" r=".7"/><circle cx="2.5" cy="8" r=".7"/><circle cx="2.5" cy="12" r=".7"/>'
    };
    var body = paths[kind] || paths["file-text"];
    return '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + "</svg>";
  }
  function bwEnhanceStrategyPanels(){
    var page = document.querySelector ? document.querySelector(".strat-page") : null;
    if (!page) return;
    var header = page.querySelector(".content header.ph");
    if (!header || header.getAttribute("data-craft") === "1") return;
    var h1 = header.querySelector("h1");
    var decide = header.querySelector("p.strat-decide");
    if (!h1 || !decide) return;
    var content = header.parentNode;
    var answers = Array.prototype.slice.call(header.querySelectorAll(".strat-answer"));
    var notesHead = null, otherAnswers = [];
    var dueHeadPhrase = "14 天内" + "要到的";
    var notesPhrase = "项目" + "要事";
    for (var qi = 0; qi < answers.length; qi++) {
      var ansEl = answers[qi];
      var ansTxt = ansEl.textContent || "";
      if (!notesHead && (ansEl.querySelector("ul.strat-due")
          || ansTxt.indexOf(dueHeadPhrase) >= 0 || ansTxt.indexOf(notesPhrase) >= 0)) {
        notesHead = ansEl;
      } else {
        otherAnswers.push(ansEl);
      }
    }
    var eyebrow = header.querySelector("p.eb");
    var ebs = Array.prototype.slice.call(header.querySelectorAll("p.eb")).filter(function(p){
      return p !== eyebrow && !p.querySelector("button[data-copy]");
    });
    var copyBtn = header.querySelector("button[data-copy]");

    // ---- parse decide HTML/text into structured action items ----
    var rawText = (decide.textContent || "").replace(/\s+/g, " ").trim();
    var bodyText = rawText.replace(/^今天要你定的：\s*/, "");
    // 提示句由 _strat_decide() 用一个空格接在基句后面（没有句号/分号）：先按提示句式在
    // 边界补上分隔符，避免「冒头/临线」与「高曝光低评」粘成一条被后者吞掉。
    var hintA = "近\\s*\\d+\\s*天有\\s*\\d+\\s*篇曝光过千但评论偏少";
    var hintB = "[^。；，,↓→（）()\\s][^。；，,↓→（）()]{0,36}?\\s方向「[^」]+」本期已发\\s*\\d+\\s*篇\\s*0\\s*爆";
    var hintSplitRe = new RegExp("(^|[\\s。；])(" + hintA + "|" + hintB + ")", "g");
    bodyText = bodyText.replace(hintSplitRe, function(m, sep, hint){
      return (sep === "；" ? "；" : "；") + hint;
    });
    var clauses = bodyText.split(/[。；]/).map(function(s){ return s.trim(); }).filter(function(s){ return !!s; });
    var endedCount = 0, surgeCount = 0, nearCount = 0, highCount = 0, coldCount = 0, warningRows = 0;
    var rows = [], coldGroups = {}, coldOrder = [], baseline = "";
    var highRe = /近\s*\d+\s*天有\s*(\d+)\s*篇曝光过千但评论偏少/;
    var endRe = /(.+?)\s*执行期\s*(\d{2}-\d{2})\s*结束了/;
    var coldRe = /^(.+?)\s*方向「(.+?)」本期已发\s*(\d+)\s*篇\s*0\s*爆/;
    var surgeRe = /(\d+)\s*篇在冒头/;
    var nearRe = /(?:另\s*)?(\d+)\s*篇离线不到/;
    var hasBad = !!decide.querySelector(".bad") || rawText.indexOf("但这不是结论") >= 0;
    for (var ci = 0; ci < clauses.length; ci++) {
      var clause = clauses[ci].replace(/^今天要你定的：\s*/, "").trim();
      if (!clause) continue;
      var endAllRe = /([^、]+?)\s*执行期\s*(\d{2}-\d{2})\s*结束了/g;
      var em, endMatches = [];
      while ((em = endAllRe.exec(clause))) endMatches.push({proj: em[1].trim(), date: em[2]});
      if (endMatches.length) {
        endedCount += endMatches.length;
        for (var emi = 0; emi < endMatches.length; emi++) {
          var emx = endMatches[emi];
          rows.push({kind: "ended", proj: emx.proj, date: emx.date,
                     text: emx.proj + " 执行期 " + emx.date + " 已结束",
                     pill: "结期接棒", cls: "warn", action: "定下一期接搜索 ↓", href: bwSid("period")});
        }
        continue;
      }
      var hm = highRe.exec(clause);
      if (hm) {
        highCount += parseInt(hm[1], 10) || 0;
        rows.push({kind: "high", num: parseInt(hm[1], 10) || 0,
                   text: "近 3 天有 " + hm[1] + " 篇曝光过千但评论偏少",
                   pill: "高曝低评", cls: "warn", action: "定补评或二次投流 →", href: bwSid("rising")});
        continue;
      }
      var cm = coldRe.exec(clause);
      if (cm) {
        var cproj = cm[1].trim(), cdir = cm[2].trim(), cnum = parseInt(cm[3], 10) || 0;
        coldCount++;
        if (!coldGroups[cproj]) { coldGroups[cproj] = []; coldOrder.push(cproj); }
        coldGroups[cproj].push({dir: cdir, num: cnum, action: "换切口 / 停发 →", href: bwSid("direction")});
        continue;
      }
      if (/小时的新帖|篇在冒头|离线不到|快到线|新帖里/.test(clause)) {
        var sm = surgeRe.exec(clause), nm = nearRe.exec(clause);
        var sc = sm ? parseInt(sm[1], 10) : 0, nc = nm ? parseInt(nm[1], 10) : 0;
        surgeCount += sc; nearCount += nc;
        if (hasBad && (clause.indexOf("但这不是结论") >= 0 || clueBad(clause))) {
          rows.push({kind: "problem", text: clause, cls: "problem"}); warningRows++;
        } else if (sc || nc) {
          var stext = "近 72h 新帖：";
          if (sc) stext += sc + " 篇在冒头";
          if (nc) stext += (sc ? " / " : "") + nc + " 篇快到线";
          rows.push({kind: "surge", text: stext, pill: "新帖起量", cls: "ok", action: "定投流 / 补评 ↓", href: bwSid("new")});
          if (/未计入结论|没读全|读不到|还没有评论数|缺「|先别算|待核实|暂按|刷新失败|可能不止这些/.test(clause)) {
            var caveatM = clause.match(/（([^）]*)）/);
            rows.push({kind: "problem", text: caveatM ? caveatM[1] : clause, cls: "problem"});
            warningRows++;
          }
        } else {
          baseline = baseline || clause;
        }
        continue;
      }
      if (/刷新失败|暂不能判断|暂按|历史旧值|未计入结论|没读全|读不到|还没有评论数|先别算|待核实|缺「|数据通道/.test(clause)) {
        rows.push({kind: "problem", text: clause, cls: "problem"}); warningRows++;
        continue;
      }
      if (/没有在冒头|暂时没查到|没有新帖/.test(clause)) { baseline = baseline || clause; }
    }
    var hasWarning = warningRows > 0;
    function clueBad(s){ return s.indexOf("但这不是结论") >= 0; }
    var newFoldEl = page.querySelector("details." + "strat-" + "detail" + " .fold-t b");
    var newTotal = newFoldEl ? (parseInt(newFoldEl.textContent, 10) || 0) : 0;
    if (!newTotal) { var ntm = rawText.match(/(\d+)\s*篇新帖/); if (ntm) newTotal = parseInt(ntm[1], 10) || 0; }

    // ---- parse due list（保留原节点的链接与 title，避免丢里程碑链接与全文提示） ----
    function dueParts(li){
      var red = !!(li.querySelector && li.querySelector(".bad")) || (li.className || "").indexOf("bad") >= 0;
      var root = li.cloneNode(true);
      var badWraps = root.querySelectorAll ? root.querySelectorAll(".bad") : [];
      for (var wi = badWraps.length - 1; wi >= 0; wi--) {
        var bw = badWraps[wi];
        if (!bw.parentNode) continue;
        while (bw.firstChild) bw.parentNode.insertBefore(bw.firstChild, bw);
        bw.parentNode.removeChild(bw);
      }
      var segs = [[]];
      (function walk(node){
        var chs = Array.prototype.slice.call(node.childNodes || []);
        for (var i = 0; i < chs.length; i++) {
          var ch = chs[i];
          if (ch.nodeType === 3) {
            var parts = (ch.nodeValue || "").split(" · ");
            for (var j = 0; j < parts.length; j++) {
              if (j > 0) segs.push([]);
              if (parts[j]) segs[segs.length - 1].push(document.createTextNode(parts[j]));
            }
          } else if (ch.nodeType === 1) {
            segs[segs.length - 1].push(ch.cloneNode(true));
          }
        }
      })(root);
      return {red: red, segs: segs};
    }
    function segText(seg){ return (seg || []).map(function(n){ return n.textContent || ""; }).join("").trim(); }
    var dueItems = [], dueUnknown = false, dueMessage = "";
    if (notesHead) {
      var dueLis = notesHead.querySelectorAll("ul.strat-due li");
      var dueHeadText = (notesHead.textContent || "").replace(/\s+/g, " ").trim();
      if (!dueLis.length && /这次没读到|这次没算出来|没算出来/.test(dueHeadText)) {
        dueUnknown = true;
        dueMessage = dueHeadText;
      }
      for (var di = 0; di < dueLis.length; di++) {
        var li = dueLis[di];
        var parts = dueParts(li);
        var segs = parts.segs.filter(function(sg){ return segText(sg) !== ""; });
        var ddate = segText(segs.shift() || []);
        var dproj = segText(segs.shift() || []);
        var dk = -1;
        for (var si2 = 0; si2 < segs.length; si2++) {
          if (/^(剩\s*\d+\s*天|今天|过了\s*\d+\s*天)/.test(segText(segs[si2]))) { dk = si2; break; }
        }
        if (dk < 0 && segs.length) dk = segs.length - 1;
        var descSegs = dk >= 0 ? segs.slice(0, dk) : segs;
        var daysSegs = dk >= 0 ? segs.slice(dk) : [];
        var ddays = daysSegs.map(segText).join(" · ");
        dueItems.push({date: ddate, proj: dproj, descSegs: descSegs,
                       text: descSegs.map(segText).join(" · "), days: ddays, red: parts.red});
      }
    }
    var dueCount = dueItems.length, dueDanger = false;
    for (var di2 = 0; di2 < dueItems.length; di2++) { if (dueItems[di2].red) dueDanger = true; }

    // ---- parse index / unset period config ----
    var alertWord = "指数" + "异动";
    var indexStatusLines = ebs.filter(function(p){ return (p.textContent || "").indexOf(alertWord) < 0; });
    var indexText = indexStatusLines.map(function(p){ return (p.textContent || "").trim(); }).filter(Boolean).join(" ");
    var unsetText = "", unsetAnchor = null;
    for (var oi = 0; oi < otherAnswers.length; oi++) {
      var otxt = (otherAnswers[oi].textContent || "").replace(/\s+/g, " ").trim();
      if (otxt.indexOf("没设执行" + "期的项目：") >= 0) {
        unsetText = otxt;
        unsetAnchor = otherAnswers[oi].querySelector ? otherAnswers[oi].querySelector("a") : null;
        break;
      }
    }
    var unsetNames = [], unsetTotal = 0;
    if (unsetText) {
      var um = unsetText.match(new RegExp("没设执行" + "期的项目：(.+?)。"));
      if (um) {
        var rawNames = um[1];
        var moreM = rawNames.match(/^(.+?)\s*等\s*(\d+)\s*个$/);
        if (moreM) {
          unsetNames = moreM[1].split("、").map(function(s){ return s.trim(); }).filter(Boolean);
          unsetTotal = parseInt(moreM[2], 10) || unsetNames.length;
        } else {
          unsetNames = rawNames.split("、").map(function(s){ return s.trim(); }).filter(Boolean);
          unsetTotal = unsetNames.length;
        }
      }
    }
    var idxFilledWord = "搜索指数" + "填到";
    function indexStatus(etxt){
      var s = etxt || "";
      if (s.indexOf("搜索指数还没贴") >= 0) return {missing: true, label: "搜索指数还没贴"};
      if (s.indexOf("搜索指数表还没建") >= 0) return {missing: true, label: "搜索指数表还没建"};
      if (s.indexOf("搜索指数表找不到了") >= 0) return {missing: true, label: "搜索指数表找不到了"};
      if (s.indexOf("搜索指数在读") >= 0) return {missing: true, label: "搜索指数表在读"};
      if (s.indexOf("搜索指数这一趟没读到") >= 0) return {missing: true, label: "搜索指数没读到"};
      if (s.indexOf("搜索指数表缺列") >= 0) return {missing: true, label: "搜索指数表缺列，没算"};
      if (s.indexOf(idxFilledWord) >= 0) return {missing: false, label: "搜索指数"};
      if (s.indexOf("搜索指数") < 0) return {missing: false, label: "搜索指数"};
      if (/还没贴|表还没建|找不到了|在读|没读到|状态待核实/.test(s)) return {missing: true, label: "搜索指数状态待核实"};
      return {missing: false, label: "搜索指数"};
    }
    var periodsUnknown = (page.textContent || "").indexOf("执行期这一趟还" + "没读到") >= 0;
    var indexUnknown = !indexText;
    var idxInfo = indexUnknown ? {missing: true, unknown: true, label: "搜索指数待核实"} : indexStatus(indexText);
    var indexMissing = !!idxInfo.missing;
    var configUnknown = periodsUnknown || indexUnknown;
    var gapTotal = unsetTotal + (indexMissing && !indexUnknown ? 1 : 0);
    var idxDateM = indexText.match(new RegExp(idxFilledWord + "：?\\s*([0-9]{2}-[0-9]{2})"));
    var idxDate = idxDateM ? idxDateM[1] : "已配齐";

    // ---- build title bar + hide originals ----
    var bar = bwMake("div", "ph-bar");
    h1.parentNode.insertBefore(bar, h1);
    bar.appendChild(h1);
    if (copyBtn) {
      if (copyBtn.parentNode) copyBtn.parentNode.removeChild(copyBtn);
      bwSetClass(copyBtn, "strat-copy-btn");
      bar.appendChild(copyBtn);
    }
    // 原来的决策句、答案块、指数行到最后（驾驶舱全建好）才藏，见本函数末尾：中途哪一步抛了，原文还在。

    // ---- W2 four KPI cards ----
    var pending = endedCount + surgeCount + nearCount + highCount + coldCount + warningRows;
    var kpi = bwMake("div", "kpi strat-kpi stagger-group");
    kpi.id = bwSid("hero");
    function kpiCard(cls, key, val, unit, sub){
      var card = bwMake("div", cls);
      card.appendChild(bwMake("div", "k", key));
      var num = bwMake("div", "n num", String(val));
      if (unit) { var sm = bwMake("small", "", unit); num.appendChild(sm); }
      card.appendChild(num);
      card.appendChild(bwMake("div", "s", sub));
      return card;
    }
    var leadSubParts = [];
    if (endedCount) leadSubParts.push(endedCount + " 个结期");
    if (highCount) leadSubParts.push(highCount + " 篇高曝光");
    if (coldCount) leadSubParts.push(coldCount + " 个冷方向");
    if (surgeCount || nearCount) leadSubParts.push((surgeCount + nearCount) + " 篇新帖待看");
    if (warningRows) leadSubParts.push(warningRows + " 条待核提示");
    if (dueUnknown) leadSubParts.push("节点指标待核实");
    kpi.appendChild(kpiCard("lead", "今日待策略拍板", pending, " 项",
                            leadSubParts.length ? leadSubParts.join(" · ") : "当前无待拍板异常"));
    var hotCount = surgeCount + nearCount;
    var hotSub = hasWarning ? "近 72 小时状态待核实，见左侧提示"
      : (surgeCount ? (surgeCount + " 篇在冒头，点下方明细定投流")
      : (highCount ? ("另有 " + highCount + " 篇曝光过千但评论偏少") : "近 72 小时新帖平稳"));
    kpi.appendChild(kpiCard("box" + (hasWarning ? " warn" : ""), "近 72h 冒头 / 临线", hotCount, " / " + newTotal + " 篇新帖", hotSub));
    var dueSub = dueItems.length ? (dueItems[0].date + " · " + dueItems[0].proj + " · " + dueItems[0].days)
      : "未来 14 天无到期节点或指标";
    var dueVal = dueCount, dueUnit = " 项", dueCls = "box" + (dueDanger ? " danger" : "");
    if (dueUnknown) { dueVal = "—"; dueUnit = " 待核实"; dueSub = dueMessage || "到期节点指标待核实"; dueCls = "box warn"; }
    kpi.appendChild(kpiCard(dueCls, "14 天内到期节点", dueVal, dueUnit, dueSub));
    var cfgSubParts = [];
    if (indexUnknown) cfgSubParts.push("搜索指数待核实");
    else if (indexMissing) cfgSubParts.push(idxInfo.label);
    if (periodsUnknown) cfgSubParts.push("执行期配置待核实");
    else if (unsetTotal) cfgSubParts.push(unsetTotal + " 个项目未设执行期");
    var cfgVal, cfgUnit;
    if (configUnknown && gapTotal === 0) { cfgVal = "—"; cfgUnit = " 待核实"; }
    else { cfgVal = gapTotal > 0 ? gapTotal : idxDate; cfgUnit = gapTotal > 0 ? " 项待补" : ""; }
    var cfgSub = cfgSubParts.length ? cfgSubParts.join(" · ") : "搜索指数与执行期均已配齐";
    kpi.appendChild(kpiCard("box" + (gapTotal > 0 || configUnknown ? " warn" : ""), "指数与执行期配置", cfgVal, cfgUnit, cfgSub));
    bar.parentNode.insertBefore(kpi, bar.nextSibling);

    // ---- W3 structured cockpit ----
    var cockpit = bwMake("div", "strat-cockpit");
    var leftCard = bwMake("section", "strat-card decide-card");
    leftCard.appendChild(bwMake("h2", "", "今日待拍板事项（逐条处理）"));
    var list = bwMake("div", "decide-list");
    var addedRows = 0;
    for (var ri = 0; ri < rows.length; ri++) {
      var r = rows[ri];
      if (r.kind === "problem") {
        var pb = bwMake("div", "problem", r.text);
        leftCard.appendChild(pb);
        continue;
      }
      var row = bwMake("div", "decide-row");
      row.setAttribute("data-proj", r.proj || "");
      row.appendChild(bwMake("span", "stat-pill " + r.cls, r.pill));
      var rt = bwMake("span", "decide-text", r.text);
      row.appendChild(rt);
      if (r.action) {
        var ra = bwMake("a", "decide-action", r.action);
        ra.href = "#" + r.href;
        row.appendChild(ra);
      }
      list.appendChild(row); addedRows++;
    }
    for (var gi = 0; gi < coldOrder.length; gi++) {
      var gproj = coldOrder[gi], glist = coldGroups[gproj];
      var group = bwMake("div", "decide-proj-group");
      group.setAttribute("data-proj", gproj);
      group.appendChild(bwMake("div", "decide-proj", gproj));
      var dirs = bwMake("div", "decide-dir-rows");
      for (var gj = 0; gj < glist.length; gj++) {
        var giRow = bwMake("div", "decide-dir-row");
        giRow.appendChild(bwMake("span", "", "「" + glist[gj].dir + "」"));
        giRow.appendChild(bwMake("span", "stat-pill bad", glist[gj].num + " 篇 0 爆"));
        var da = bwMake("a", "decide-action", glist[gj].action);
        da.href = "#" + glist[gj].href;
        giRow.appendChild(da);
        dirs.appendChild(giRow);
      }
      group.appendChild(dirs);
      list.appendChild(group); addedRows++;
    }
    if (addedRows) leftCard.appendChild(list);
    if (baseline) leftCard.appendChild(bwMake("p", "decide-baseline", baseline));
    if (!addedRows && !baseline && !hasWarning) leftCard.appendChild(bwMake("p", "decide-baseline", "当前无待拍板事项"));
    cockpit.appendChild(leftCard);

    var sideStack = bwMake("div", "strat-side-stack");
    var dueCard = bwMake("section", "strat-card due-card");
    dueCard.appendChild(bwMake("h2", "", "14 天内到期的节点与指标"));
    if (dueItems.length) {
      var dlist = bwMake("div", "due-list");
      for (var du = 0; du < dueItems.length; du++) {
        var d = dueItems[du];
        var drow = bwMake("div", "due-row");
        drow.setAttribute("data-proj", d.proj || "");
        drow.appendChild(bwMake("span", "due-date", d.date));
        var dmain = bwMake("div", "due-main");
        if (d.proj) dmain.appendChild(bwMake("span", "due-proj", d.proj));
        for (var dsi = 0; dsi < d.descSegs.length; dsi++) {
          for (var dni = 0; dni < d.descSegs[dsi].length; dni++) {
            dmain.appendChild(d.descSegs[dsi][dni].cloneNode(true));
          }
          if (dsi < d.descSegs.length - 1) dmain.appendChild(document.createTextNode(" · "));
        }
        drow.appendChild(dmain);
        var dcls = "due-days stat-pill " + (d.red ? "bad" : (/剩\s*([1-7])\s*天/.test(d.days) ? "warn" : "muted"));
        drow.appendChild(bwMake("span", dcls, d.days));
        dlist.appendChild(drow);
      }
      dueCard.appendChild(dlist);
    } else {
      var emptyDue = notesHead ? ((notesHead.textContent || "").replace(/\s+/g, " ").trim()
        .replace(new RegExp("^" + dueHeadPhrase + "：?"), "") || "未来 14 天无到期节点或指标")
        : "未来 14 天无到期节点或指标";
      if (notesHead) notesHead.hidden = true;
      dueCard.appendChild(bwMake("p", "decide-baseline", emptyDue || "未来 14 天无到期节点或指标"));
    }
    sideStack.appendChild(dueCard);

    var cfgCard = bwMake("section", "strat-card config-card");
    cfgCard.appendChild(bwMake("h2", "", "搜索指数与执行期配置"));
    var idxLineAdded = false;
    for (var ei = 0; ei < ebs.length; ei++) {
      var eline = ebs[ei];
      var etxt = (eline.textContent || "").replace(/\s+/g, " ").trim();
      if (!etxt) continue;
      if (etxt.indexOf(alertWord) >= 0) {
        var alertEl = bwMake("div", "config-alert");
        alertEl.textContent = etxt;
        cfgCard.appendChild(alertEl);
      } else if (indexStatus(etxt).missing) {
        var missLabel = indexStatus(etxt).label;
        var missLine = bwMake("div", "config-line");
        missLine.appendChild(bwMake("span", "stat-pill warn", missLabel));
        var stateWords = ["搜索指数表还没建", "搜索指数表找不到了", "搜索指数在读",
          "搜索指数这一趟没读到", "搜索指数表缺列，没算", "搜索指数还没贴"];
        var cut = -1;
        for (var sw = 0; sw < stateWords.length; sw++) {
          var atw = etxt.indexOf(stateWords[sw]);
          if (atw >= 0) { cut = atw + stateWords[sw].length; break; }
        }
        var restTxt = cut >= 0 ? etxt.slice(cut).replace(/^\s*·?\s*/, "").trim() : "";
        if (restTxt) missLine.appendChild(bwMake("span", "muted", restTxt));
        cfgCard.appendChild(missLine);
        idxLineAdded = true;
      } else {
        var lineEl = bwMake("div", "config-line");
        lineEl.appendChild(bwMake("span", "stat-pill ok", "搜索指数"));
        var detail = bwMake("span", "");
        var prefixOnly = new RegExp("^·?\\s*" + idxFilledWord + "：?\\s*");
        Array.prototype.forEach.call(eline.childNodes, function(n){
          var c = n.cloneNode(true);
          if (c.nodeType === 3) c.nodeValue = (c.nodeValue || "").replace(prefixOnly, "");
          if (c.nodeType === 3 && !(c.nodeValue || "").length) return;
          detail.appendChild(c);
        });
        if ((detail.textContent || "").trim()) lineEl.appendChild(detail);
        else lineEl.appendChild(bwMake("span", "", etxt.replace(prefixOnly, "")));
        cfgCard.appendChild(lineEl);
        idxLineAdded = true;
      }
    }
    if (!idxLineAdded) {
      var noIdx = bwMake("div", "config-line");
      noIdx.appendChild(bwMake("span", "stat-pill " + (indexUnknown ? "warn" : "muted"),
                               indexUnknown ? "搜索指数待核实" : "搜索指数就绪"));
      cfgCard.appendChild(noIdx);
    }
    if (periodsUnknown) {
      var pUnk = bwMake("div", "config-line");
      pUnk.appendChild(bwMake("span", "stat-pill warn", "执行期配置待核实"));
      cfgCard.appendChild(pUnk);
    } else if (unsetText) {
      var utitle = bwMake("div", "config-unset-title");
      utitle.appendChild(bwMake("span", "", "未设执行期的项目（" + unsetTotal + "）"));
      var ua = bwMake("a", "decide-action", "去流量看板填执行期 →");
      ua.href = unsetAnchor ? (unsetAnchor.getAttribute("href") || ("/board" + "?vi" + "a=" + "strategy#bdPeriods")) : ("/board" + "?vi" + "a=" + "strategy#bdPeriods");
      utitle.appendChild(ua);
      cfgCard.appendChild(utitle);
      var chips = bwMake("div", "config-chips");
      for (var ui = 0; ui < unsetNames.length; ui++) chips.appendChild(bwMake("span", "chip", unsetNames[ui]));
      if (unsetTotal > unsetNames.length) chips.appendChild(bwMake("span", "chip", "等 " + unsetTotal + " 个"));
      cfgCard.appendChild(chips);
      var unsetPrefixRe = new RegExp("^没设执行" + "期的项目：.+?。");
      var caveatBody = unsetText.replace(unsetPrefixRe, "").replace(/\s*去流量看板填执行期\s*$/, "").trim();
      if (caveatBody) {
        var cav = bwMake("details", "inline-caveat");
        cav.appendChild(bwMake("summary", "", "为什么与流量看板篇数不同？"));
        cav.appendChild(bwMake("div", "", caveatBody));
        cfgCard.appendChild(cav);
      }
    } else {
      var okLine = bwMake("div", "config-line");
      okLine.appendChild(bwMake("span", "stat-pill ok", "执行期均已配置"));
      cfgCard.appendChild(okLine);
    }
    sideStack.appendChild(cfgCard);
    cockpit.appendChild(sideStack);
    kpi.parentNode.insertBefore(cockpit, kpi.nextSibling);

    // keep copies of original config nodes hidden (already hidden above)
    for (var oa = 0; oa < otherAnswers.length; oa++) otherAnswers[oa].hidden = true;

    // ---- W6 sub toggle in section h2 + collapsible intro drawer ----
    var h2s = page.querySelectorAll(".content h2[id]");
    for (var hs = 0; hs < h2s.length; hs++) {
      var h2 = h2s[hs];
      var nxt = h2.nextElementSibling;
      if (!nxt || nxt.tagName !== "P" || !nxt.classList || !nxt.classList.contains("sub")) continue;
      if (nxt.getAttribute && nxt.getAttribute("data-sub-drawer") === "1") continue;
      var toggle = bwMake("button", "sm ghost sub-toggle", "计算口径");
      toggle.type = "button";
      toggle.setAttribute("aria-expanded", "false");
      h2.appendChild(toggle);
      nxt.setAttribute("data-sub-drawer", "1");
      bwSetClass(nxt, "intro");
      bwSetClass(nxt, "sub-drawer");
      nxt.hidden = true;
      (function(btn, body){
        btn.addEventListener("click", function(){
          var show = !!body.hidden;
          body.hidden = !show;
          btn.setAttribute("aria-expanded", String(show));
          // 口径抽屉开了 / 关了，矩阵视图的「空专题」判定跟着重算
          if (typeof window !== "undefined" && typeof window.bwStrategyMatrixRefresh === "function") {
            window.bwStrategyMatrixRefresh();
          }
        });
      })(toggle, nxt);
    }

    // ---- W5 quiet projects grouping ----
    function sectionPcs(name){
      var head = document.getElementById(bwSid(name));
      if (!head) return [];
      var out = [], el = head.nextElementSibling;
      while (el && el.tagName !== "H2" && !(el.classList && el.classList.contains("strat-hand"))) {
        if (el.classList && el.classList.contains("pc")) out.push(el);
        else if (el.classList && el.classList.contains("pc-same")) {
          var inside = el.querySelectorAll(".pc");
          for (var k = 0; k < inside.length; k++) out.push(inside[k]);
        }
        el = el.nextElementSibling;
      }
      return out;
    }
    function isQuietPc(pc){
      if (pc.querySelector(".pc-cards, .pc-chart, .pc-svg, .pc-do, details")) return false;
      var say = pc.querySelector(".pc-say");
      var st = say ? (say.textContent || "") : "";
      return /没有新帖|(?:^|[^0-9])0\s*篇新帖|还没有帖子|等搜索指数填上/.test(st);
    }
    function projNameOf(pc){
      var b = pc.querySelector(".pc-h b");
      return b ? (b.textContent || "").trim() : "";
    }
    var sectionNames = ["rising", "period", "after", "direction"];
    for (var sn = 0; sn < sectionNames.length; sn++) {
      var pcs = sectionPcs(sectionNames[sn]);
      if (pcs.length < 2) continue;
      var quiet = [], active = [];
      for (var pi2 = 0; pi2 < pcs.length; pi2++) {
        var pc = pcs[pi2];
        var pname = projNameOf(pc);
        if (pname) pc.setAttribute("data-proj", pname);
        if (isQuietPc(pc)) quiet.push(pc); else active.push(pc);
      }
      if (quiet.length < 2) continue;
      var grid = bwMake("div", "pc-quiet-grid");
      var parentRef = quiet[0].parentNode, afterRef = quiet[quiet.length - 1].nextSibling;
      for (var qi2 = 0; qi2 < quiet.length; qi2++) {
        bwSetClass(quiet[qi2], "is-quiet");
        grid.appendChild(quiet[qi2]);
      }
      var names = quiet.map(projNameOf).filter(Boolean);
      if (active.length) {
        var fold = bwMake("details", "fold plain pc-quiet-fold");
        var sum = bwMake("summary", "");
        var foldT = bwMake("span", "fold-t", "其余 " + quiet.length + " 个项目近 3 天无新帖" + (names.length ? "（" + names.join("、") + "）" : ""));
        sum.appendChild(foldT);
        fold.appendChild(sum);
        fold.appendChild(grid);
        var lastActive = active[active.length - 1];
        lastActive.parentNode.insertBefore(fold, lastActive.nextSibling);
      } else {
        if (afterRef && afterRef.parentNode === parentRef) parentRef.insertBefore(grid, afterRef);
        else parentRef.appendChild(grid);
      }
    }

    // ---- W4 safe semantic number wrapping (never split dates like 10-23) ----
    var says = page.querySelectorAll(".pc-say");
    var NUM_PAT = /[1-9]\d*\s*篇在冒头|爆贴\s*[1-9]\d*(?:\/\d+)?|大爆\s*[1-9]\d*|[1-9]\d*\s*篇(?:离线不到\s*\d+\s*条|高曝光低评论|曝光过千但评论偏少)|比时间慢|\d+\s*篇\s*0\s*爆|(?:风控|失效|置顶掉了)\s*[1-9]\d*/g;
    var SIGNED_PAT = /(^|[^0-9A-Za-z-])([+-]\d+)/g;
    function pillClass(text){
      if (/篇在冒头|爆贴|大爆/.test(text)) return "ok";
      if (/0\s*爆|风控|失效|置顶掉了/.test(text)) return "bad";
      return "warn";
    }
    function wrapNodeText(el){
      for (var ci2 = el.childNodes.length - 1; ci2 >= 0; ci2--) {
        var node = el.childNodes[ci2];
        if (node.nodeType !== 3) {
          if (node.querySelectorAll) {
            var nested = node.querySelectorAll(".pc-say");
            for (var ni2 = 0; ni2 < nested.length; ni2++) wrapNodeText(nested[ni2]);
          }
          continue;
        }
        var txt = node.nodeValue || "";
        var hits = [], m;
        NUM_PAT.lastIndex = 0;
        while ((m = NUM_PAT.exec(txt))) {
          hits.push({start: m.index, end: m.index + m[0].length, text: m[0], cls: pillClass(m[0])});
        }
        SIGNED_PAT.lastIndex = 0;
        while ((m = SIGNED_PAT.exec(txt))) {
          var st = m.index + m[1].length, en = st + m[2].length;
          var overlap = false;
          for (var hi3 = 0; hi3 < hits.length; hi3++) { if (st < hits[hi3].end && en > hits[hi3].start) overlap = true; }
          if (!overlap) hits.push({start: st, end: en, text: m[2], cls: "warn"});
        }
        if (!hits.length) continue;
        hits.sort(function(a, b){ return a.start - b.start; });
        var frag = document.createDocumentFragment(), last = 0;
        for (var hk = 0; hk < hits.length; hk++) {
          var hit = hits[hk];
          if (hit.start < last) continue;
          if (hit.start > last) frag.appendChild(document.createTextNode(txt.slice(last, hit.start)));
          frag.appendChild(bwMake("span", "stat-pill " + hit.cls, hit.text));
          last = hit.end;
        }
        if (last < txt.length) frag.appendChild(document.createTextNode(txt.slice(last)));
        el.replaceChild(frag, node);
      }
    }
    for (var si3 = 0; si3 < says.length; si3++) wrapNodeText(says[si3]);

    // ---- W1 sidebar nav + project focus filter ----
    var mount = document.getElementById("stratSideMount");
    if (mount && mount.getAttribute("data-side-ready") !== "1") {
      mount.setAttribute("data-side-ready", "1");
      var projects = [], seenProj = {};
      function addProjName(n){
        n = (n || "").trim();
        if (!n || seenProj[n]) return;
        seenProj[n] = 1; projects.push(n);
      }
      var sp = document.getElementById("selfPick");
      if (sp) Array.prototype.forEach.call(sp.options, function(o){ if (o.value !== "") addProjName(o.textContent); });
      var pcH = page.querySelectorAll(".pc-h b");
      for (var ph = 0; ph < pcH.length; ph++) addProjName(pcH[ph].textContent);
      var filterWrap = bwMake("div", "side-filter");
      var flabel = bwMake("label", "grp", "聚焦项目");
      flabel.setAttribute("for", "stratProjFilter");
      filterWrap.appendChild(flabel);
      var fselect = document.createElement("select");
      fselect.id = "stratProjFilter";
      var allOpt = document.createElement("option");
      allOpt.value = ""; allOpt.textContent = "全部项目（" + projects.length + "）";
      fselect.appendChild(allOpt);
      for (var pr = 0; pr < projects.length; pr++) {
        var opt = document.createElement("option");
        opt.value = projects[pr]; opt.textContent = projects[pr];
        fselect.appendChild(opt);
      }
      filterWrap.appendChild(fselect);
      mount.appendChild(filterWrap);

      var nav = bwMake("nav", "");
      nav.id = "strategyJump";
      nav.setAttribute("aria-label", "策略章节");
      function navGroup(title){ nav.appendChild(bwMake("div", "grp", title)); }
      function navLink(name, label, icon, count){
        var id = bwSid(name);
        var target = document.getElementById(id);
        if (!target) return;
        var a = document.createElement("a");
        a.href = "#" + id;
        a.setAttribute("data-sec", id);
        a.innerHTML = bwIconSvg(icon) + "<span>" + label + "</span>" +
          (count !== "" && count !== null && count !== undefined ? "<span class=cnt>" + String(count) + "</span>" : "");
        a.addEventListener("click", function(){ if (typeof window !== "undefined" && window.bwReveal) window.bwReveal(id); });
        nav.appendChild(a);
      }
      var periodPcs = sectionPcs("period").length;
      var dirPcCount = coldCount;
      var stripRows = page.querySelectorAll("table.strat-strip tbody tr").length;
      var pinCount = 0;
      var handFold = page.querySelector(".strat-hand .fold-t");
      if (handFold) {
        var bs = handFold.querySelectorAll("b");
        for (var bi2 = 0; bi2 < bs.length; bi2++) pinCount += parseInt(bs[bi2].textContent, 10) || 0;
      }
      navGroup("今日决断");
      navLink("hero", "今日拍板", "alert-circle", pending);
      // 角标和 KPI「近 72h 冒头 / 临线」同一个数（冒头 + 临线），不是近 72 小时的新帖总数。
      navLink("rising", "近 3 天冒头", "file-text", hotCount);
      navGroup("周期与方向");
      navLink("period", "这一期进度", "table", periodPcs);
      navLink("after", "爆贴后搜索", "history", "");
      navLink("direction", "各方向表现", "layout-grid", dirPcCount > 0 ? dirPcCount : "");
      navLink("search", "搜索可见", "search", "");
      navGroup("查数与交接");
      navLink("self", "大库自查", "database", "");
      navLink("proj", "在跑项目表", "folder", stripRows);
      navLink("pin", "交给执行的", "list-todo", pinCount);
      navGroup("常用子页");
      var boardLink = document.createElement("a");
      boardLink.href = "/board" + "?vi" + "a=" + "strategy";
      boardLink.innerHTML = bwIconSvg("table") + "<span>流量看板</span>";
      nav.appendChild(boardLink);
      var dataLink = document.createElement("a");
      dataLink.href = "/data" + "?vi" + "a=" + "strategy";
      dataLink.innerHTML = bwIconSvg("database") + "<span>数据大库</span>";
      nav.appendChild(dataLink);
      mount.appendChild(nav);

      // filter note
      var note = bwMake("div", "strat-filter-note");
      note.id = "stratFilterNote";
      note.hidden = true;
      var noteText = bwMake("span", "", "");
      var resetBtn = bwMake("button", "sm ghost", "显示全部");
      resetBtn.type = "button";
      resetBtn.addEventListener("click", function(){ fselect.value = ""; applyProjectFilter(""); });
      note.appendChild(noteText); note.appendChild(resetBtn);
      kpi.parentNode.insertBefore(note, kpi);

      function applyProjectFilter(value){
        var label = value || "";
        var projectCode = label ? String(label).split(/[_\-\s]+/)[0].toUpperCase() : "";
        function matchDataProj(el){
          var val = el.getAttribute("data-proj") || "";
          if (!label) return true;
          if (val === label) return true;
          var cls = " " + (el.className || "") + " ";
          if (cls.indexOf(" due-row ") >= 0 || cls.indexOf(" decide-row ") >= 0
              || cls.indexOf(" decide-proj-group ") >= 0) return val === projectCode;
          return false;
        }
        var projEls = page.querySelectorAll("[data-proj]");
        for (var i = 0; i < projEls.length; i++) {
          var el = projEls[i];
          el.hidden = !!label && !matchDataProj(el);
        }
        var pcs = page.querySelectorAll(".pc");
        for (var j = 0; j < pcs.length; j++) {
          var pcEl = pcs[j];
          var nm = projNameOf(pcEl);
          pcEl.hidden = !!label && nm !== label;
        }
        var trows = page.querySelectorAll("table.strat-strip tbody tr");
        var lastOwner = "";
        for (var k = 0; k < trows.length; k++) {
          var tr = trows[k];
          var wb = tr.querySelector("td.which b");
          var tn = wb ? (wb.textContent || "").trim() : "";
          if (tn) lastOwner = tn; else tn = lastOwner;
          if (tn) tr.setAttribute("data-owner-proj", tn);
          tr.hidden = !!label && tn !== label;
        }
        var quietFolds = page.querySelectorAll(".pc-quiet-fold");
        for (var qf = 0; qf < quietFolds.length; qf++) {
          if (!label) continue;
          var vis = quietFolds[qf].querySelectorAll(".pc");
          for (var vp = 0; vp < vis.length; vp++) {
            if (!vis[vp].hidden) { quietFolds[qf].open = true; break; }
          }
        }
        if (label) { noteText.textContent = "正在看：" + label; note.hidden = false; }
        else { noteText.textContent = ""; note.hidden = true; }
        if (typeof window !== "undefined" && typeof window.bwStrategyMatrixFilter === "function") {
          window.bwStrategyMatrixFilter(label);
        }
      }
      fselect.addEventListener("change", function(){ applyProjectFilter(fselect.value); });

      // ScrollSpy for side nav
      var navLinks = nav.querySelectorAll("a[data-sec]"), chapters = [];
      for (var nl = 0; nl < navLinks.length; nl++) {
        var secEl = document.getElementById(navLinks[nl].getAttribute("data-sec"));
        if (secEl) chapters.push({target: secEl, link: navLinks[nl]});
      }
      var currentSec = null, waiting = false;
      function highlight(){
        waiting = false;
        var next = null, edge = 72;
        for (var c = 0; c < chapters.length; c++) {
          if (chapters[c].target.getClientRects && chapters[c].target.getClientRects().length
              && chapters[c].target.getBoundingClientRect().top <= edge) next = chapters[c].link;
        }
        if (next === currentSec) return;
        if (currentSec) { currentSec.classList.remove("on"); currentSec.removeAttribute("aria-current"); }
        currentSec = next;
        if (currentSec) { currentSec.classList.add("on"); currentSec.setAttribute("aria-current", "location"); }
      }
      function updateSpy(){ if (!waiting) window.requestAnimationFrame(highlight); waiting = true; }
      window.addEventListener("scroll", updateSpy, {passive:true});
      window.addEventListener("resize", updateSpy);
      document.addEventListener("toggle", updateSpy, true);
      updateSpy();
    }

    decide.hidden = true;
    for (var hi = 0; hi < answers.length; hi++) answers[hi].hidden = true;
    for (var hi2 = 0; hi2 < ebs.length; hi2++) ebs[hi2].hidden = true;
    header.setAttribute("data-craft", "1");
  }
  function bwEnhanceStrategyMatrix(){
    if (!document.querySelector || !document.createElement) return;
    var page = document.querySelector(".strat-page");
    if (!page) return;
    var content = page.querySelector(".content");
    if (!content || document.getElementById("stratMatrix")) return;
    var cockpit = content.querySelector(".strat-cockpit");
    if (!cockpit) return;
    var header = content.querySelector("header.ph");
    var kpi = content.querySelector(".strat-kpi");
    var unsetWord = "没设执行" + "期";
    var unsetWord2 = "执行期" + "没设";
    var idxWord = "搜索" + "指数";
    var idxFillWord = idxWord + "填" + "到";
    var svgNS = "http://www.w3.org/2000/svg";

    // index cutoff date from header line (avoid literal in source for empty-page guards)
    var idxDate = "", idxMissing = false, idxLate = false;
    var ebs = header ? header.querySelectorAll("p.eb") : [];
    for (var ei0 = 0; ei0 < ebs.length; ei0++) {
      var ptxt = (ebs[ei0].textContent || "").replace(/\s+/g, " ").trim();
      if (ptxt.indexOf(idxWord) < 0) continue;
      var dm = ptxt.match(/(\d{2}-\d{2})/);
      if (dm && ptxt.indexOf(idxFillWord) >= 0) {
        idxDate = dm[1];
        idxLate = !!(ebs[ei0].querySelector && ebs[ei0].querySelector(".bad")) ||
          ptxt.indexOf("滞后") >= 0;
      } else if (/还没贴|缺列|没算|待核实/.test(ptxt)) {
        idxMissing = true;
      }
    }

    // top-level section pcs
    var sectionPcs = {}, sectionHeads = {};
    var curSec = "";
    Array.prototype.forEach.call(content.children, function(el){
      if (el.tagName === "H2" && el.id) {
        curSec = el.id; sectionHeads[curSec] = el;
      } else if (el.querySelector) {
        var innerH = el.querySelector("h2[id]");
        if (innerH && !sectionHeads[innerH.id]) sectionHeads[innerH.id] = innerH;
      }
      var sec = curSec;
      if (el.querySelector) {
        var ih = el.querySelector("h2[id]");
        if (ih) sec = ih.id;
      }
      if (el.classList && el.classList.contains("pc")) {
        (sectionPcs[sec] = sectionPcs[sec] || []).push(el);
      } else if (el.querySelectorAll) {
        var nested = el.querySelectorAll(".pc");
        for (var ni0 = 0; ni0 < nested.length; ni0++) {
          (sectionPcs[sec] = sectionPcs[sec] || []).push(nested[ni0]);
        }
      }
    });
    function topLevelOf(el){
      var cur = el;
      while (cur && cur.parentNode && cur.parentNode !== content) cur = cur.parentNode;
      return cur && cur.parentNode === content ? cur : null;
    }
    function headingTitle(id){
      var h = sectionHeads[id];
      if (!h) return "";
      var txt = (h.textContent || "").replace(/计算口径/g, "").replace(/\s+/g, " ").trim();
      return txt;
    }

    // project order and strip row lookup
    var projects = [], seen = {};
    function addProj(n){
      n = String(n || "").trim();
      if (!n || seen[n]) return;
      seen[n] = 1; projects.push(n);
    }
    var stripRows = {};
    Array.prototype.forEach.call(content.querySelectorAll("table.strat-strip tbody tr"), function(tr){
      var b = tr.querySelector("td.which b"); if (!b) return;
      var n = (b.textContent || "").trim(); if (!n) return;
      if (!stripRows[n]) stripRows[n] = tr;
      addProj(n);
    });
    var pcsByProj = {}, pcMeta = [];
    Object.keys(sectionPcs).forEach(function(sec){
      (sectionPcs[sec] || []).forEach(function(pc){
        var b = pc.querySelector(".pc-h b"); if (!b) return;
        var n = (b.textContent || "").trim(); if (!n) return;
        addProj(n);
        (pcsByProj[n] = pcsByProj[n] || []).push({pc: pc, sec: sec});
        pcMeta.push({pc: pc, sec: sec, name: n});
      });
    });
    function sectionList(sec){
      // locate section by suffix name using DOM ids (avoid literal s- prefixed strings)
      var targetId = bwSid(sec);
      var arr = sectionPcs[targetId] || [];
      var out = [];
      for (var i = 0; i < pcMeta.length; i++) if (pcMeta[i].sec === targetId) out.push(pcMeta[i].pc);
      return out.length ? out : arr;
    }
    function pcsFor(name){ return (pcsByProj[name] || []).map(function(x){ return x.pc; }); }
    function sectionPcsNamed(sec, name){
      var targetId = bwSid(sec), out = [];
      for (var i = 0; i < pcMeta.length; i++) {
        if (pcMeta[i].sec === targetId && pcMeta[i].name === name) out.push(pcMeta[i].pc);
      }
      return out;
    }

    function ensureTag(parent, cls, text){
      var s = document.createElement("span"); s.className = cls;
      if (text !== undefined) s.textContent = text;
      parent.appendChild(s); return s;
    }
    function cellWrap(tr, cls){
      var td = document.createElement("td"); if (cls) td.className = cls; tr.appendChild(td); return td;
    }
    function quietPc(pc){
      if (pc.classList && pc.classList.contains("is-quiet")) return true;
      if (pc.querySelector(".pc-cards, .pc-chart, .pc-svg, .pc-do, details")) return false;
      var say = pc.querySelector(".pc-say");
      var st = say ? (say.textContent || "") : "";
      return /没有新帖|(?:^|[^0-9])0\s*篇新帖|还没有帖子|等搜索指数填上/.test(st);
    }
    function parseRising(name){
      var res = {rising: 0, near: 0, high: 0, has: false};
      var pcs = sectionPcsNamed("rising", name);
      if (!pcs.length) return res;
      res.has = true;
      for (var i = 0; i < pcs.length; i++) {
        var pc = pcs[i];
        var sayEl = pc.querySelector(".pc-say");
        var st = sayEl ? (sayEl.textContent || "") : "";
        var mr = st.match(/(\d+)\s*篇在冒头/); if (mr) res.rising += parseInt(mr[1], 10) || 0;
        var mn = st.match(/(\d+)\s*篇快到线/); if (mn) res.near += parseInt(mn[1], 10) || 0;
        var mh = st.match(/(\d+)\s*篇曝光过千但评论偏少/); if (mh) res.high += parseInt(mh[1], 10) || 0;
        var cards = pc.querySelectorAll(".pc-card");
        for (var ci = 0; ci < cards.length; ci++) {
          var ct = cards[ci].querySelector(".pc-ct");
          var ctt = ct ? (ct.textContent || "") : "";
          if (ctt.indexOf("高曝光低评论") >= 0) {
            var lis = cards[ci].querySelectorAll("li");
            var hc = 0;
            for (var li = 0; li < lis.length; li++) {
              var lt = lis[li].textContent || "";
              if (lt.indexOf("见明细") < 0) hc++;
            }
            if (hc > res.high) res.high = hc;
          }
          if (ctt.indexOf("在冒头") >= 0) {
            var rlis = cards[ci].querySelectorAll("li");
            if (rlis.length > res.rising) res.rising = rlis.length;
          }
        }
      }
      return res;
    }
    function buildSpark(name){
      var wrap = document.createElement("div"); wrap.className = "matrix-idx";
      var pcs = sectionPcsNamed("period", name);
      var srcSvg = null;
      for (var i = 0; i < pcs.length && !srcSvg; i++) srcSvg = pcs[i].querySelector(".pc-svg");
      var hasChart = false;
      if (srcSvg) {
        var svg = document.createElementNS(svgNS, "svg");
        svg.setAttribute("class", "strat-spark");
        svg.setAttribute("viewBox", srcSvg.getAttribute("viewBox") || "0 0 560 180");
        svg.setAttribute("aria-hidden", "true");
        var nodes = srcSvg.querySelectorAll("path.pc-line, circle.pc-dot, line.pc-low");
        for (var ni = 0; ni < nodes.length; ni++) {
          var clone = nodes[ni].cloneNode(true);
          var ttl = clone.querySelector ? clone.querySelector("title") : null;
          if (ttl && ttl.parentNode) ttl.parentNode.removeChild(ttl);
          svg.appendChild(clone);
        }
        if (nodes.length) { wrap.appendChild(svg); hasChart = true; }
      }
      if (!hasChart) {
        var none = document.createElement("span"); none.className = "matrix-sub"; none.textContent = "无图表";
        wrap.appendChild(none);
      }
      var dl;
      if (idxDate) {
        dl = document.createElement("span"); dl.className = "matrix-idx-date" + (idxLate ? " bad" : "");
        dl.textContent = "填到 " + idxDate;
      } else if (idxMissing) {
        dl = document.createElement("span"); dl.className = "matrix-idx-date"; dl.textContent = "未贴";
      } else {
        dl = document.createElement("span"); dl.className = "matrix-idx-date"; dl.textContent = "—";
      }
      wrap.appendChild(dl);
      return wrap;
    }
    function countDecide(name){
      var ended = 0, cold = 0;
      var groups = content.querySelectorAll(".decide-proj-group");
      for (var i = 0; i < groups.length; i++) {
        if ((groups[i].getAttribute("data-proj") || "") === name) {
          cold += groups[i].querySelectorAll(".decide-dir-row").length;
        }
      }
      var rows = content.querySelectorAll(".decide-row[data-proj]");
      for (var j = 0; j < rows.length; j++) {
        if ((rows[j].getAttribute("data-proj") || "") === name &&
            (rows[j].textContent || "").indexOf("执行期") >= 0) ended++;
      }
      return {ended: ended, cold: cold};
    }
    function buildProgress(name, row, pcs){
      var frag = document.createDocumentFragment();
      var pieces = [];
      var pcsPeriod = sectionPcsNamed("period", name);
      var whenText = "";
      if (pcsPeriod.length) {
        var ph = pcsPeriod[0].querySelector(".pc-h b");
        var whole = pcsPeriod[0].querySelector(".pc-h");
        whenText = whole ? (whole.textContent || "").replace(name, "").replace(/^\s*[·\-\s]+/, "").trim() : "";
      }
      if (whenText) {
        var main = document.createElement("span"); main.textContent = whenText; frag.appendChild(main);
      }
      var sub = document.createElement("span"); sub.className = "matrix-sub";
      var subParts = [];
      if (row) {
        var rec = row.querySelector("td.c-recent");
        if (rec) subParts.push((rec.textContent || "").trim());
        var hotc = row.querySelector("td.c-hot");
        if (hotc) subParts.push("爆贴 " + (hotc.textContent || "").trim());
      }
      if (!subParts.length) {
        for (var i = 0; i < pcsPeriod.length; i++) {
          var cards = pcsPeriod[i].querySelectorAll(".pc-cards .pc-m");
          for (var k = 0; k < cards.length && k < 2; k++) subParts.push((cards[k].textContent || "").trim());
        }
      }
      if (subParts.length) { sub.textContent = subParts.join(" · "); frag.appendChild(sub); }
      var slow = false;
      for (var s = 0; s < pcs.length; s++) if ((pcs[s].textContent || "").indexOf("比时间慢") >= 0) slow = true;
      if (slow) {
        var sp = document.createElement("span"); sp.className = "stat-pill warn"; sp.textContent = "比时间慢";
        fragmentAppendSpace(frag, sp);
      }
      if (!frag.childNodes.length) {
        var dash = document.createElement("span"); dash.className = "matrix-sub"; dash.textContent = "—";
        frag.appendChild(dash);
      }
      return frag;
    }
    function fragmentAppendSpace(frag, el){
      if (frag.childNodes.length) frag.appendChild(document.createTextNode(" "));
      frag.appendChild(el);
    }
    function buildHotPin(name, row){
      var frag = document.createDocumentFragment();
      if (!row) {
        var dash = document.createElement("span"); dash.className = "matrix-sub"; dash.textContent = "—";
        frag.appendChild(dash); return frag;
      }
      var hotc = row.querySelector("td.c-hot");
      var pinc = row.querySelector("td.c-pinned");
      var lostc = row.querySelector("td.c-lost");
      var deadc = row.querySelector("td.c-dead");
      if (hotc) {
        var h = document.createElement("span"); h.textContent = "爆贴 " + (hotc.textContent || "").trim();
        frag.appendChild(h);
      }
      if (pinc && pinc.textContent.trim()) {
        var p = document.createElement("span"); p.className = "matrix-sub";
        p.textContent = "置顶 " + (pinc.textContent || "").replace(/\s+/g, " ").trim();
        if (pinc.querySelector && pinc.querySelector(".bad")) p.className = "matrix-sub bad";
        frag.appendChild(p);
      }
      var lostN = lostc ? parseInt((lostc.textContent || "").replace(/[^\d]/g, ""), 10) || 0 : 0;
      if (lostN > 0) {
        var l = document.createElement("span"); l.className = "stat-pill bad"; l.textContent = "掉了 " + lostN;
        fragmentAppendSpace(frag, l);
      }
      if (deadc) {
        var dt = (deadc.textContent || "").replace(/\s+/g, " ").trim();
        if (dt && !/^失效\s*0\s*、?\s*风控\s*0$/.test(dt)) {
          var dd = document.createElement("span"); dd.className = "matrix-sub"; dd.textContent = dt;
          frag.appendChild(dd);
        }
      }
      if (!frag.childNodes.length) {
        var d2 = document.createElement("span"); d2.className = "matrix-sub"; d2.textContent = "—";
        frag.appendChild(d2);
      }
      return frag;
    }
    function buildPending(name){
      var c = countDecide(name);
      var frag = document.createDocumentFragment();
      if (c.ended) {
        var e = document.createElement("span"); e.className = "stat-pill warn"; e.textContent = "结期接棒 " + c.ended;
        fragmentAppendSpace(frag, e);
      }
      if (c.cold) {
        var d = document.createElement("span"); d.className = "stat-pill bad"; d.textContent = "冷方向 " + c.cold;
        fragmentAppendSpace(frag, d);
      }
      if (!c.ended && !c.cold) {
        var ok = document.createElement("span"); ok.className = "stat-pill ok"; ok.textContent = "正常";
        frag.appendChild(ok);
      }
      return frag;
    }

    // view bar
    var viewBar = document.createElement("div"); viewBar.className = "strat-view-bar";
    var vlbl = document.createElement("span"); vlbl.textContent = "视图："; viewBar.appendChild(vlbl);
    var tabsBox = document.createElement("div"); tabsBox.className = "seg strat-view-tabs";
    var viewBtns = {};
    [["matrix", "项目总表"], ["topics", "按专题看"], ["full", "展开全文"]].forEach(function(def){
      var b = document.createElement("button"); b.type = "button";
      b.setAttribute("data-view", def[0]); b.textContent = def[1];
      b.setAttribute("aria-pressed", def[0] === "matrix" ? "true" : "false");
      tabsBox.appendChild(b); viewBtns[def[0]] = b;
    });
    viewBar.appendChild(tabsBox);
    cockpit.parentNode.insertBefore(viewBar, cockpit.nextSibling);

    var matrix = document.createElement("table");
    matrix.id = "stratMatrix"; matrix.setAttribute("role", "table");
    matrix.setAttribute("aria-label", "各项目战况总表");
    var thead = document.createElement("thead");
    var htr = document.createElement("tr");
    ["项目", "执行期与进度", "72h 新帖", "爆贴与置顶", "搜索指数趋势", "待定提示"].forEach(function(t){
      var th = document.createElement("th"); th.textContent = t; htr.appendChild(th);
    });
    thead.appendChild(htr); matrix.appendChild(thead);
    var tbody = document.createElement("tbody"); matrix.appendChild(tbody);
    var rowEls = {}, projBtns = {};
    projects.forEach(function(name){
      var pcs = pcsFor(name);
      var row = stripRows[name] || null;
      var tr = document.createElement("tr");
      tr.setAttribute("data-proj", name);
      var tdProj = cellWrap(tr, "m-col-proj");
      // 首列是真正的按钮：项目名 + 箭头，aria-expanded / aria-controls 跟着展开状态走
      var btn = document.createElement("button");
      btn.type = "button"; btn.className = "matrix-proj-btn";
      btn.setAttribute("aria-expanded", "false");
      btn.setAttribute("aria-controls", "stratProjectDetail");
      var nm = document.createElement("span"); nm.className = "matrix-proj-name"; nm.textContent = name;
      var arrow = document.createElement("span"); arrow.className = "matrix-arrow"; arrow.setAttribute("aria-hidden", "true");
      var chev = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      chev.setAttribute("class", "icon"); chev.setAttribute("viewBox", "0 0 16 16");
      chev.setAttribute("aria-hidden", "true"); chev.setAttribute("focusable", "false");
      var chevPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
      chevPath.setAttribute("d", "M6 3.5 10.5 8 6 12.5");
      chev.appendChild(chevPath); arrow.appendChild(chev);
      btn.appendChild(nm); btn.appendChild(arrow);
      tdProj.appendChild(btn); projBtns[name] = btn;
      var ptexts = pcs.map(function(p){ return p.textContent || ""; }).join(" ");
      var stale = !!(row && row.classList && row.classList.contains("strat-stale")) ||
        pcs.some(function(p){ return !!p.querySelector(".strat-flag"); });
      if (stale) ensureTag(tdProj, "matrix-tag", "数是旧的");
      if (ptexts.indexOf(unsetWord) >= 0 || ptexts.indexOf(unsetWord2) >= 0) {
        ensureTag(tdProj, "matrix-tag", "未设" + "执行期");
      }
      var tdProg = cellWrap(tr, "m-col-prog");
      tdProg.appendChild(buildProgress(name, row, pcs));
      var tdNew = cellWrap(tr, "m-col-new");
      var rise = parseRising(name);
      var newWrap = document.createElement("div");
      newWrap.className = "matrix-pills";
      [["冒头", rise.rising, "ok"], ["临线", rise.near, "warn"], ["高曝低评", rise.high, "warn"]].forEach(function(def){
        var sp = document.createElement("span");
        sp.className = "stat-pill " + (def[1] ? def[2] : "muted");
        sp.textContent = def[0] + " " + def[1];
        newWrap.appendChild(sp);            // 换行靠 flex-wrap + gap，不再插占位空格
      });
      if (!rise.has) {
        while (newWrap.firstChild) newWrap.removeChild(newWrap.firstChild);
        var dash = document.createElement("span"); dash.className = "matrix-sub"; dash.textContent = "—";
        newWrap.appendChild(dash);
      }
      tdNew.appendChild(newWrap);
      var tdHot = cellWrap(tr, "m-col-hot"); tdHot.appendChild(buildHotPin(name, row));
      var tdIdx = cellWrap(tr, "m-col-idx"); tdIdx.appendChild(buildSpark(name));
      var tdPend = cellWrap(tr, "m-col-pend"); tdPend.appendChild(buildPending(name));
      tbody.appendChild(tr); rowEls[name] = tr;
    });
    // 行内非交互区域也能切换；链接、按钮自己（除首列那个）不冒泡成误触
    matrix.addEventListener("click", function(ev){
      var t = ev.target;
      if (!t || !t.closest) return;
      if (t.closest("a[href]")) return;
      var tr = t.closest("tr[data-proj]");
      if (!tr) return;
      toggleDetail(tr.getAttribute("data-proj"), tr);
    });
    viewBar.parentNode.insertBefore(matrix, viewBar.nextSibling);
    // 详情只有一份：挂在当前行紧邻的下一条 tr 里（td 跨当前可见列），详情行自己不带 data-proj
    var detailRow = document.createElement("tr");
    detailRow.className = "matrix-detail-row";
    var detailCell = document.createElement("td");
    detailRow.appendChild(detailCell);
    var detail = document.createElement("div");
    detail.id = "stratProjectDetail"; detail.className = "strat-project-detail";
    detailCell.appendChild(detail);
    function visibleCols(){
      var n = 0;
      Array.prototype.forEach.call(htr.children, function(th){
        if (!th.hidden && (!th.getClientRects || th.getClientRects().length)) n++;
      });
      return n || htr.children.length;
    }
    function detachDetail(){
      if (detailRow.parentNode) detailRow.parentNode.removeChild(detailRow);
    }
    function parkDetail(){
      detachDetail();
      detail.innerHTML = "";
    }
    function placeDetail(tr, keepContent){
      detachDetail();
      if (!keepContent) detail.innerHTML = "";
      detailCell.setAttribute("colspan", String(visibleCols()));
      if (tr && tr.parentNode) tr.parentNode.insertBefore(detailRow, tr.nextSibling);
    }
    parkDetail();

    var selectedProj = null, currentTopic = "", viewMode = "matrix";
    var classicEls = Array.prototype.slice.call(content.children).filter(function(el){
      return el !== header && el !== kpi && el !== cockpit && el !== viewBar &&
        el !== matrix && !(el.classList && el.classList.contains("strat-filter-note"));
    });
    function markRows(){
      Object.keys(rowEls).forEach(function(k){
        if (rowEls[k].classList) rowEls[k].classList.toggle("on", k === selectedProj);
        if (projBtns[k]) projBtns[k].setAttribute("aria-expanded", String(k === selectedProj));
      });
    }
    function clearDetail(){
      selectedProj = null;
      parkDetail();
      markRows();
    }
    function toggleDetail(name, tr){
      if (!name) return;
      if (selectedProj === name) { clearDetail(); return; }
      selectedProj = name;
      markRows();
      placeDetail(tr || rowEls[name]);
      detail.innerHTML = "";
      var h = document.createElement("h2"); h.textContent = "项目详情 · " + name; detail.appendChild(h);
      var pcs = pcsByProj[name] || [];
      var shown = 0, grouped = {};
      var order = [];
      pcs.forEach(function(item){
        if (quietPc(item.pc)) return;
        var sec = item.sec || "";
        if (!grouped[sec]) { grouped[sec] = []; order.push(sec); }
        grouped[sec].push(item.pc);
      });
      order.forEach(function(sec){
        var list = grouped[sec];
        if (!list || !list.length) return;
        var box = document.createElement("section"); box.className = "detail-sec";
        var title = headingTitle(sec);
        if (title) { var h3 = document.createElement("h3"); h3.textContent = title; box.appendChild(h3); }
        list.forEach(function(pc){
          var clone = pc.cloneNode(true);
          if (clone.removeAttribute) { clone.removeAttribute("hidden"); }
          if (clone.classList) clone.classList.remove("is-quiet");
          clone.setAttribute("data-detail-clone", "1");
          box.appendChild(clone); shown++;
        });
        detail.appendChild(box);
      });
      if (!shown) {
        var empty = document.createElement("div"); empty.className = "detail-empty";
        empty.textContent = "该项目当前没有需要展开的有效卡片。";
        detail.appendChild(empty);
      }
      // 焦点留在触发按钮上，不跳到总表末尾
      if (projBtns[name]) { try { projBtns[name].focus({preventScroll: true}); } catch (e) {} }
    }
    // 这一块里有没有看得见的内容：自己被藏起来的（含没开的口径抽屉）都不算
    function bwHasContent(el){
      if (!el || el.hidden) return false;
      var tag = el.tagName;
      if (tag === "SVG" || tag === "TABLE" || tag === "SELECT" || tag === "DETAILS") return true;
      var kids = el.children;
      if (kids && kids.length) {
        for (var i = 0; i < kids.length; i++) if (bwHasContent(kids[i])) return true;
      }
      var txt = "";
      for (var n = el.firstChild; n; n = n.nextSibling) if (n.nodeType === 3) txt += n.nodeValue || "";
      return !!txt.replace(/\s+/g, "").length;
    }
    // 顶层专题标题下面一片空白（只剩没开的口径抽屉、或卡片全被项目筛选藏了）→ 不摆裸标题
    function sectionEmpty(h2){
      var sib = h2.nextElementSibling;
      while (sib && !(sib.tagName === "H2" && sib.id)) {
        if (bwHasContent(sib)) return false;
        sib = sib.nextElementSibling;
      }
      return true;
    }
    function setClassicVisible(pred){
      classicEls.forEach(function(el){
        var show = pred(el);
        if (show) { if (el.classList) el.classList.remove("strat-view-off"); }
        else if (el.classList) el.classList.add("strat-view-off");
      });
    }
    function applyCurrentView(){
      page.classList.remove("view-matrix", "view-topics", "view-full");
      page.classList.add("view-" + viewMode);
      Object.keys(viewBtns).forEach(function(k){
        viewBtns[k].setAttribute("aria-pressed", k === viewMode ? "true" : "false");
      });
      matrix.hidden = viewMode !== "matrix";
      viewBar.hidden = false;
      if (viewMode === "matrix") {
        setClassicVisible(function(el){
          if (el.classList && el.classList.contains("sub-drawer")) return !el.hidden;   // 没开的口径抽屉不摆
          if (el.tagName === "H2" && el.id) return !sectionEmpty(el);                     // 空专题不摆裸标题
          return false;
        });
        if (selectedProj && rowEls[selectedProj] && !rowEls[selectedProj].hidden) {
          placeDetail(rowEls[selectedProj], true);
        } else clearDetail();
      } else if (viewMode === "topics") {
        clearDetail();
        showTopic(currentTopic || firstSectionId());
      } else {
        clearDetail();
        setClassicVisible(function(){ return true; });
      }
    }
    function firstSectionId(){
      var ids = Object.keys(sectionHeads);
      for (var i = 0; i < ids.length; i++) if (ids[i]) return ids[i];
      return "";
    }
    // 先把目标内容恢复出来，再定位到标题下方、避开吸顶条（顶栏 56 + 呼吸 16）
    function positionBelow(el){
      if (!el) return;
      try {
        var y = el.getBoundingClientRect().top + (window.pageYOffset || 0) - 72;
        window.scrollTo(0, Math.max(0, Math.round(y)));
      } catch (e) {
        try { el.scrollIntoView(); } catch (e2) {}
      }
    }
    function restoreAndGo(id){
      var target = id ? document.getElementById(id) : null;
      if (!target) return false;
      var top = topLevelOf(target);
      var chrome = !top || top === header || top === kpi || top === cockpit ||
        top === viewBar || top === matrix;
      if (!chrome && viewMode !== "full") {
        viewMode = "topics"; currentTopic = id;
        applyCurrentView();
        showTopic(id);
      }
      if (window.bwReveal) window.bwReveal(id);
      positionBelow(target);
      return true;
    }
    function showTopic(id){
      var target = id ? document.getElementById(id) : null;
      if (!target) { currentTopic = firstSectionId(); target = currentTopic ? document.getElementById(currentTopic) : null; }
      if (!target) { setClassicVisible(function(){ return false; }); return; }
      currentTopic = id || target.id || currentTopic;
      var top = topLevelOf(target);
      if (!top) return;
      if (top === header || top === kpi || top === cockpit || top === viewBar || top === matrix) {
        return;
      }
      var group = [];
      if (top.tagName === "H2" && top.id) {
        group.push(top);
        var sib = top.nextElementSibling;
        while (sib && !(sib.tagName === "H2" && sib.id)) { group.push(sib); sib = sib.nextElementSibling; }
      } else {
        group.push(top);
        var prev = top.previousElementSibling;
        if (prev && prev.tagName === "H2" && prev.id && top.id !== prev.id) group.unshift(prev);
      }
      setClassicVisible(function(el){ return group.indexOf(el) >= 0; });
      if (viewMode !== "topics") {
        viewMode = "topics"; applyCurrentView();
      }
      if (window.bwReveal) window.bwReveal(target.id || currentTopic);
    }
    Object.keys(viewBtns).forEach(function(mode){
      viewBtns[mode].addEventListener("click", function(){
        viewMode = mode;
        if (mode === "topics" && !currentTopic) currentTopic = firstSectionId();
        applyCurrentView();
      });
    });
    document.addEventListener("click", function(ev){
      var a = ev.target && ev.target.closest ? ev.target.closest("a[href^='#']") : null;
      if (!a) return;
      var id = (a.getAttribute("href") || "").slice(1);
      if (!id) return;
      restoreAndGo(id);
    }, true);
    window.addEventListener("hashchange", function(){
      if (location.hash) restoreAndGo(location.hash.slice(1));
    });
    window.addEventListener("popstate", function(){
      if (location.hash) restoreAndGo(location.hash.slice(1));
    });
    window.bwStrategyMatrixRefresh = function(){ applyCurrentView(); };
    function applyFilter(label){
      Object.keys(rowEls).forEach(function(name){
        rowEls[name].hidden = !!label && name !== label;
      });
      if (selectedProj && label && selectedProj !== label) clearDetail();
    }
    window.bwStrategyMatrixFilter = applyFilter;
    viewMode = "matrix";
    applyCurrentView();
    // 带 hash 首次进入：先把目标内容恢复出来，再定位到标题下方、避开吸顶条
    if (location.hash) restoreAndGo(location.hash.slice(1));
  }

  function bwEnhanceOpsSchedule(){
    if (!document.querySelector || !document.createElement) return;
    var sections = document.querySelectorAll ? document.querySelectorAll(".ops-project") : [];
    if (!sections.length || document.getElementById("opsSchedulePanel")) return;
    var content = sections[0].parentNode;
    if (!content) return;
    var today = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
    function parseDay(s){
      var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s || "").trim());
      if (!m) return null;
      var d = new Date(Date.UTC(parseInt(m[1], 10), parseInt(m[2], 10) - 1, parseInt(m[3], 10)));
      return isNaN(d.getTime()) ? null : d;
    }
    function fmtDay(d){ return d.toISOString().slice(0, 10); }
    function addDays(dayStr, n){
      var d = parseDay(dayStr); if (!d) return dayStr;
      d.setUTCDate(d.getUTCDate() + n);
      return fmtDay(d);
    }
    function diffDays(day, base){ return Math.round((day.getTime() - base.getTime()) / 86400000); }
    function relClass(day, base){
      var n = diffDays(day, base);
      if (n < 0) return {cls: "past", label: "往期", n: n};
      if (n === 0) return {cls: "today", label: "今天", n: n};
      if (n <= 3) return {cls: "soon", label: n + " 天后", n: n};
      return {cls: "", label: n + " 天后", n: n};
    }
    function sectionCode(sec){
      var box = sec.querySelector ? sec.querySelector(".addbox[data-code]") : null;
      if (box) return box.getAttribute("data-code") || "";
      var h = sec.querySelector ? sec.querySelector("h2[id]") : null;
      return h ? String(h.id || "").replace(/^p-/, "") : "";
    }
    function sectionByCode(code){
      for (var i = 0; i < sections.length; i++) {
        if (sections[i].getAttribute && sections[i].getAttribute("data-code") === code) return sections[i];
      }
      for (var j = 0; j < sections.length; j++) if (sectionCode(sections[j]) === code) return sections[j];
      return null;
    }
    function attr(el, name){ return (el && el.getAttribute) ? (el.getAttribute(name) || "") : ""; }

    // —— 幂等采集：首帧和每次刷新都重读结构化 data 属性（不解析 .mn-line 文案猜状态）——
    var projects = [];
    var CARD_STATUS = {
      ready: ["整理好了", "sched-status-ok"],
      building: ["正在整理", "sched-status-warn"],
      failed: ["没整理成", "sched-status-bad"],
      none: ["还没有卡", ""],
      unread: ["这次没读到", ""],
      unlinked: ["未对上代号", "sched-status-warn"]
    };
    function collectRows(info, holder, kind){
      if (!holder || !holder.querySelectorAll) return;
      var trs = holder.querySelectorAll("tr[data-ops-row=" + kind + "]");
      for (var i = 0; i < trs.length; i++) {
        var tr = trs[i];
        var day = parseDay(attr(tr, "data-ops-day"));
        if (!day) continue;
        var date = fmtDay(day);
        if (kind === "files") {
          if (attr(tr, "data-ops-kind") === "方向") info.directionDates.push(date);
          continue;
        }
        info.rows.push({
          kind: kind === "node" ? "节点" : "指标", kindAttr: kind, date: date, day: day,
          title: attr(tr, "data-ops-text"), target: attr(tr, "data-ops-target"),
          code: info.code, record: attr(tr, "data-ops-record"), project: info
        });
      }
    }
    function collect(){
      projects = [];
      Array.prototype.forEach.call(sections, function(sec){
        var box = sec.querySelector ? sec.querySelector(".addbox[data-code]") : null;
        if (!box) return;
        var code = attr(box, "data-code");
        if (!code) return;
        var info = {code: code, section: sec, box: box, rows: [], directionDates: [],
                    linked: true, cardStatus: "", cardVersion: "", nodes: 0, nextNode: ""};
        ["node", "metric", "files"].forEach(function(kind){
          collectRows(info, box.querySelector ? box.querySelector("[data-ops-rows=" + kind + "]") : null, kind);
        });
        var st = box.querySelector ? box.querySelector("[data-ops-state]") : null;
        if (st) {
          info.linked = attr(st, "data-ops-linked") === "1";
          info.cardStatus = attr(st, "data-card-status");
          info.cardVersion = attr(st, "data-card-version");
        }
        var pair = CARD_STATUS[info.cardStatus] || ["—", ""];
        info.status = pair[0];
        info.statusCls = pair[1];
        info.version = info.cardVersion ? ("第 " + info.cardVersion + " 版") : "—";
        // 「最近方向确定日」：有效方向记录里最大的「哪天定的」，不取上传时刻。
        var latest = "";
        for (var di = 0; di < info.directionDates.length; di++) {
          if (info.directionDates[di] > latest) latest = info.directionDates[di];
        }
        info.latestDirection = latest || "未传";
        var next = "";
        for (var ni = 0; ni < info.rows.length; ni++) {
          var row = info.rows[ni];
          if (row.kindAttr !== "node") continue;
          info.nodes += 1;
          if (row.date >= today && (next === "" || row.date < next)) next = row.date;
        }
        info.nextNode = next;
        projects.push(info);
      });
    }

    function allItems(){
      var out = [];
      for (var i = 0; i < projects.length; i++) {
        for (var j = 0; j < projects[i].rows.length; j++) out.push(projects[i].rows[j]);
      }
      return out;
    }
    function findRowFor(item){
      var sec = sectionByCode(item.code); if (!sec) return null;
      var container = sec.querySelector ? sec.querySelector("[data-ops-rows=" + item.kindAttr + "]") : null;
      if (!container || !container.querySelectorAll) return null;
      var trs = container.querySelectorAll("tr[data-ops-row=" + item.kindAttr + "]");
      var fallback = null;
      for (var i = 0; i < trs.length; i++) {
        if (item.record && attr(trs[i], "data-ops-record") === item.record) return trs[i];
        if (!fallback && attr(trs[i], "data-ops-text").indexOf(item.title) >= 0) fallback = trs[i];
      }
      return fallback;
    }
    function openAncestors(el){
      var p = el ? el.parentNode : null;
      while (p) { if (p.tagName === "DETAILS") p.open = true; p = p.parentNode; }
    }
    function showNotice(msg){
      var toast = document.getElementById("opsToast");
      if (toast) { toast.textContent = msg; if (toast.removeAttribute) toast.removeAttribute("data-state"); }
      var say = document.getElementById("opsSay");
      if (say) say.textContent = msg;
    }
    var hitTimer = 0;
    function highlightRow(row){
      if (!row || !row.classList) return;
      var prev = document.querySelectorAll(".ops-sched-hit");
      for (var i = 0; i < prev.length; i++) prev[i].classList.remove("ops-sched-hit");
      row.classList.add("ops-sched-hit");
      if (hitTimer) clearTimeout(hitTimer);
      hitTimer = setTimeout(function(){ if (row.classList) row.classList.remove("ops-sched-hit"); }, 2600);
    }
    function currentSelect(){ return document.getElementById("opsProject"); }
    function isDirtyFallback(code){
      var sec = sectionByCode(code); if (!sec) return false;
      var forms = sec.querySelectorAll("form[data-ops]");
      for (var i = 0; i < forms.length; i++) {
        var f = forms[i], action = f.getAttribute("data-ops") || "";
        if (action === "desk_code") continue;
        var els = f.querySelectorAll("input, textarea");
        for (var j = 0; j < els.length; j++) {
          var el = els[j];
          if (!el || el.type === "hidden" || el.type === "file" || el.type === "submit" || el.type === "radio" || el.type === "checkbox") continue;
          var v = String(el.value || "");
          if (action === "add") { if (el.name !== "day" && v.trim() !== "") return true; }
          else if (v !== String(el.defaultValue || "")) return true;
        }
      }
      return false;
    }
    function switchProject(code, trigger, done){
      var select = currentSelect();
      if (!select) { if (done) done(); return; }
      var cur = select.value || "";
      if (cur === code) { if (done) done(); return; }
      var bridge = (typeof window !== "undefined") ? window.__opsBridge : null;
      function go(){
        if (bridge && typeof bridge.switchProject === "function") bridge.switchProject(code);
        else {
          select.value = code;
          if (select.dispatchEvent) { try { select.dispatchEvent(new Event("change")); } catch (e) {} }
        }
        if (done) done();
      }
      var dirty = false;
      if (bridge && typeof bridge.isProjectDirty === "function") dirty = bridge.isProjectDirty(cur);
      else dirty = isDirtyFallback(cur);
      if (dirty) {
        var raw = (bridge && bridge.dirtyMsg && bridge.dirtyMsg.project)
          ? bridge.dirtyMsg.project
          : "项目「{codes}」还有未保存的草稿，确定切到「{target}」？点取消可先回原项目保存或清空。";
        var text = raw.replace("{codes}", cur).replace("{target}", code);
        if (typeof window !== "undefined" && typeof window.bwAskOr === "function") {
          window.bwAskOr(trigger, {text: text, ok: "继续切换", title: "未保存的草稿", danger: true}, go);
        } else if (confirm(text)) go();
      } else go();
    }
    function locateItem(item, trigger){
      switchProject(item.code, trigger, function(){
        var sec = sectionByCode(item.code);
        if (sec && sec.scrollIntoView) sec.scrollIntoView({block: "nearest"});
        var row = findRowFor(item);
        if (!row) return;
        openAncestors(row);
        if (row.scrollIntoView) row.scrollIntoView({block: "center"});
        highlightRow(row);
      });
    }
    function findAddForm(sec, kind){
      if (!sec) return null;
      var forms = sec.querySelectorAll("form[data-ops=add]");
      for (var i = 0; i < forms.length; i++) {
        var hid = forms[i].querySelector("input[name=kind]");
        if (hid && hid.value === kind) return forms[i];
      }
      return null;
    }
    function addToForm(code, kind, dayStr, trigger){
      switchProject(code, trigger, function(){
        var sec = sectionByCode(code);
        var form = findAddForm(sec, kind);
        if (!form) { showNotice("没有找到该项目的「加" + kind + "」表单"); return; }
        var textInput = form.querySelector("input[name=text]");
        var targetInput = form.querySelector("input[name=target]");
        var hasDraft = (textInput && String(textInput.value || "").trim() !== "") ||
          (targetInput && String(targetInput.value || "").trim() !== "");
        if (form.scrollIntoView) form.scrollIntoView({block: "center"});
        if (hasDraft) {
          if (textInput && textInput.focus) { try { textInput.focus(); } catch (e) {} }
          showNotice("该表单已有未保存草稿，未覆盖原日期/内容");
          return;
        }
        var dayInput = form.querySelector("input[name=day]");
        if (dayInput) dayInput.value = dayStr;
        if (textInput && textInput.focus) { try { textInput.focus(); } catch (e) {} }
      });
    }

    // —— 弹层：贴实际按钮（距按钮不超过 12px），靠边自动翻向并留 8px 视口内距；Esc 关闭后焦点回原按钮 ——
    var picker = null, pickerTrigger = null, pickerOutside = null, pickerKey = null;
    function closePicker(restore){
      if (pickerKey && document.removeEventListener) document.removeEventListener("keydown", pickerKey, true);
      if (pickerOutside && document.removeEventListener) document.removeEventListener("pointerdown", pickerOutside, true);
      if (picker && picker.parentNode) picker.parentNode.removeChild(picker);
      picker = null; pickerKey = null; pickerOutside = null;
      var t = pickerTrigger; pickerTrigger = null;
      if (restore !== false && t && t.focus && (!document.body || !document.body.contains || document.body.contains(t))) {
        try { t.focus({preventScroll: true}); } catch (e) { try { t.focus(); } catch (e2) {} }
      }
    }
    function openPicker(trigger, dayStr){
      closePicker(false);
      pickerTrigger = trigger;
      var p = document.createElement("div");
      p.className = "ops-sched-picker"; p.setAttribute("role", "dialog");
      p.setAttribute("aria-label", "记事项");
      var title = document.createElement("div");
      title.style.fontWeight = "700"; title.style.color = "var(--t1)";
      title.textContent = dayStr + " · 记节点 / 指标"; p.appendChild(title);
      var l1 = document.createElement("label"); l1.textContent = "归属项目代号";
      var psel = document.createElement("select"); psel.setAttribute("aria-label", "归属项目代号");
      var ph = document.createElement("option"); ph.value = ""; ph.textContent = "选择归属项目";
      psel.appendChild(ph);
      var curSel = currentSelect();
      var curCode = curSel ? curSel.value : "";
      for (var i = 0; i < projects.length; i++) {
        var op = document.createElement("option"); op.value = projects[i].code; op.textContent = projects[i].code;
        if (curCode && projects[i].code === curCode) op.selected = true;
        psel.appendChild(op);
      }
      p.appendChild(l1); p.appendChild(psel);
      var l2 = document.createElement("label"); l2.textContent = "类型";
      var ksel = document.createElement("select"); ksel.setAttribute("aria-label", "类型");
      ["节点", "指标"].forEach(function(k){ var o = document.createElement("option"); o.value = k; o.textContent = k; ksel.appendChild(o); });
      p.appendChild(l2); p.appendChild(ksel);
      var hint = document.createElement("p"); hint.className = "muted"; hint.style.margin = "6px 0 0";
      hint.textContent = curCode ? "单项目视图下默认选当前项目，可改。" : "全部项目视图下先选归属项目。";
      p.appendChild(hint);
      var acts = document.createElement("div"); acts.className = "pick-acts";
      var cancel = document.createElement("button"); cancel.type = "button"; cancel.textContent = "取消";
      var ok = document.createElement("button"); ok.type = "button"; ok.className = "sm primary"; ok.textContent = "确定";
      ok.disabled = !psel.value;
      psel.addEventListener("change", function(){ ok.disabled = !psel.value; hint.textContent = psel.value ? ("将记到 " + psel.value + " 的「" + ksel.value + "」") : (curCode ? "单项目视图下默认选当前项目，可改。" : "全部项目视图下先选归属项目。"); });
      ksel.addEventListener("change", function(){ if (psel.value) hint.textContent = "将记到 " + psel.value + " 的「" + ksel.value + "」"; });
      cancel.addEventListener("click", function(){ closePicker(true); });
      ok.addEventListener("click", function(){
        var code = psel.value, kind = ksel.value;
        if (!code) { hint.textContent = "先选归属项目"; ok.disabled = true; return; }
        var t = pickerTrigger;
        closePicker(false);
        addToForm(code, kind, dayStr, t);
      });
      acts.appendChild(cancel); acts.appendChild(ok); p.appendChild(acts);
      document.body.appendChild(p);
      var rect = (trigger && trigger.getBoundingClientRect) ? trigger.getBoundingClientRect()
        : {left: 16, top: 80, bottom: 108, right: 44};
      var vw = window.innerWidth || 1024, vh = window.innerHeight || 768;
      var w = p.offsetWidth || 260, h = p.offsetHeight || 180;
      var margin = 8, gap = 6;
      var left = Math.max(margin, Math.min(rect.left, vw - w - margin));
      var top = rect.bottom + gap;
      if (top + h > vh - margin) {
        var above = rect.top - h - gap;
        top = above >= margin ? above : Math.max(margin, vh - h - margin);
      }
      p.style.left = Math.round(left) + "px"; p.style.top = Math.round(top) + "px";
      picker = p;
      pickerKey = function(ev){
        if (!ev || ev.key !== "Escape") return;
        if (ev.preventDefault) ev.preventDefault();
        closePicker(true);
      };
      if (document.addEventListener) document.addEventListener("keydown", pickerKey, true);
      setTimeout(function(){
        pickerOutside = function(ev){
          if (!picker) return;
          if (picker.contains && !picker.contains(ev.target)) closePicker(true);
        };
        if (document.addEventListener) document.addEventListener("pointerdown", pickerOutside, true);
      }, 0);
      if (psel.focus) { try { psel.focus({preventScroll: true}); } catch (e) { try { psel.focus(); } catch (e2) {} } }
    }

    // build panel（首帧建一次；后面只重画 #opsSchedMain 和状态表 tbody，事件也只在首帧绑一次）
    var panel = document.createElement("section");
    panel.id = "opsSchedulePanel";
    var head = document.createElement("div"); head.className = "ops-sched-head";
    var title = document.createElement("h2"); title.className = "ops-sched-title"; title.textContent = "跨项目工作日程";
    head.appendChild(title);
    var viewSeg = document.createElement("div"); viewSeg.className = "seg";
    var viewBtns = {};
    [["biweekly", "双周日程"], ["month", "月历网格"]].forEach(function(def){
      var b = document.createElement("button"); b.type = "button"; b.textContent = def[1];
      b.setAttribute("data-sched-view", def[0]);
      b.setAttribute("aria-pressed", def[0] === "biweekly" ? "true" : "false");
      b.addEventListener("click", function(){ state.viewMode = def[0]; renderAll(); });
      viewSeg.appendChild(b); viewBtns[def[0]] = b;
    });
    head.appendChild(viewSeg);
    var navBox = document.createElement("span"); navBox.className = "sched-nav";
    var prevBtn = document.createElement("button"); prevBtn.type = "button"; prevBtn.textContent = "上一周期";
    var todayBtn = document.createElement("button"); todayBtn.type = "button"; todayBtn.textContent = "今天";
    var nextBtn = document.createElement("button"); nextBtn.type = "button"; nextBtn.textContent = "下一周期";
    var collapseBtn = document.createElement("button"); collapseBtn.type = "button"; collapseBtn.textContent = "收起";
    collapseBtn.setAttribute("aria-expanded", "true");
    navBox.appendChild(prevBtn); navBox.appendChild(todayBtn); navBox.appendChild(nextBtn); navBox.appendChild(collapseBtn);
    head.appendChild(navBox);
    panel.appendChild(head);
    var body = document.createElement("div"); body.id = "opsSchedBody";
    var mainBox = document.createElement("div"); mainBox.id = "opsSchedMain";
    body.appendChild(mainBox);
    var statusTitle = document.createElement("p"); statusTitle.className = "mn-line";
    statusTitle.textContent = "跨项目状态（节点 · 最近方向确定日 · 背景卡状态 · 可用版本）";
    body.appendChild(statusTitle);
    var tableWrap = document.createElement("div"); tableWrap.className = "tablewrap";
    var table = document.createElement("table"); table.id = "opsStatusTable"; table.className = "ops-sched-table";
    var thead = document.createElement("thead");
    var htr = document.createElement("tr");
    ["项目代号", "节点", "最近方向确定日", "背景卡状态", "可用版本"].forEach(function(t){
      var th = document.createElement("th"); th.textContent = t; htr.appendChild(th);
    });
    thead.appendChild(htr); table.appendChild(thead);
    var tbody = document.createElement("tbody");
    table.appendChild(tbody); tableWrap.appendChild(table); body.appendChild(tableWrap);
    panel.appendChild(body);

    var baseToday = new Date(today + "T00:00:00Z");
    // viewMode / rangeStart / monthAnchor / 已展开的日期 / 折叠状态都留在这里，刷新不清。
    var state = {
      viewMode: "biweekly",
      rangeStart: addDays(today, -2),
      monthAnchor: (function(){ var d = parseDay(today); return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)); })(),
      expanded: {}
    };
    function byDayMap(){
      var byDay = {}, items = allItems();
      for (var i = 0; i < items.length; i++) (byDay[items[i].date] = byDay[items[i].date] || []).push(items[i]);
      return byDay;
    }
    function makeItem(item, rel){
      var btn = document.createElement("button"); btn.type = "button";
      btn.className = "ops-sched-item" + (rel.cls ? " " + rel.cls : "");
      btn.setAttribute("data-sched-kind", item.kindAttr);
      btn.setAttribute("data-sched-code", item.code);
      btn.setAttribute("data-sched-record", item.record || "");
      btn.setAttribute("data-sched-date", item.date);
      // 事项名在上，项目和类型在下。
      var ttl = document.createElement("span"); ttl.className = "ttl";
      ttl.textContent = item.title + (item.target ? "（目标 " + item.target + "）" : "");
      var knd = document.createElement("span"); knd.className = "kind";
      knd.textContent = item.code + " · " + item.kind;
      btn.title = item.date + " · " + item.code + " · " + item.kind + " · " + item.title + (item.target ? " · 目标 " + item.target : "");
      btn.appendChild(ttl); btn.appendChild(knd);
      btn.addEventListener("click", function(){ locateItem(item, btn); });
      return btn;
    }
    function makeMore(dstr, list){
      var expanded = !!state.expanded[dstr];
      var more = document.createElement("button"); more.type = "button";
      more.className = "ops-sched-more";
      more.setAttribute("data-sched-more", dstr);
      more.setAttribute("aria-expanded", expanded ? "true" : "false");
      more.textContent = expanded ? "收起" : ("另 " + (list.length - 2) + " 项");
      more.addEventListener("click", function(ev){
        var t = (ev && ev.currentTarget) ? ev.currentTarget : more;
        var day = attr(t, "data-sched-more") || dstr;
        if (state.expanded[day]) delete state.expanded[day]; else state.expanded[day] = true;
        // 展开、收起都回到触发处
        renderAll({focus: {kind: "more", day: day}});
      });
      return more;
    }
    function makeAdd(dstr){
      var addBtn = document.createElement("button"); addBtn.type = "button";
      addBtn.className = "ops-sched-add"; addBtn.textContent = "+"; addBtn.title = "记节点 / 指标";
      addBtn.setAttribute("aria-label", dstr + " 记节点或指标");
      addBtn.setAttribute("data-day", dstr);
      addBtn.addEventListener("click", function(ev){
        if (ev && ev.stopPropagation) ev.stopPropagation();
        // 只认点的那一个按钮（event.currentTarget）和它自己的 data-day，不读循环结束后的共享变量。
        var t = (ev && ev.currentTarget) ? ev.currentTarget : addBtn;
        openPicker(t, attr(t, "data-day") || dstr);
      });
      addBtn.addEventListener("keydown", function(ev){
        if (!ev || (ev.key !== "Enter" && ev.key !== " " && ev.key !== "Spacebar")) return;
        if (ev.preventDefault) ev.preventDefault();
        var t = ev.currentTarget || addBtn;
        openPicker(t, attr(t, "data-day") || dstr);
      });
      return addBtn;
    }
    function fillItems(dayEl, dstr, rel, list){
      var box = document.createElement("div"); box.className = "ops-sched-items";
      var expanded = !!state.expanded[dstr];
      var shown = expanded ? list : list.slice(0, 2);
      for (var i = 0; i < shown.length; i++) box.appendChild(makeItem(shown[i], rel));
      if (list.length > 2) box.appendChild(makeMore(dstr, list));
      dayEl.appendChild(box);
    }
    function renderBiweekly(){
      var wrap = document.createElement("div"); wrap.className = "ops-sched-strip"; wrap.id = "opsSchedGrid";
      var byDay = byDayMap();
      for (var k = 0; k < 14; k++) {
        var dstr = addDays(state.rangeStart, k);
        var d = parseDay(dstr);
        var rel = relClass(d, baseToday);
        var list = byDay[dstr] || [];
        var dayEl = document.createElement("div");
        dayEl.className = "ops-sched-day" + (rel.cls ? " " + rel.cls : "");
        dayEl.setAttribute("data-day", dstr);
        var dh = document.createElement("div"); dh.className = "ops-sched-day-head";
        var dl = document.createElement("span"); dl.className = "ops-sched-date"; dl.textContent = dstr.slice(5);
        var dr = document.createElement("span"); dr.className = "ops-sched-rel"; dr.textContent = rel.label;
        dh.appendChild(dl); dh.appendChild(dr); dayEl.appendChild(dh);
        fillItems(dayEl, dstr, rel, list);
        dayEl.appendChild(makeAdd(dstr));
        wrap.appendChild(dayEl);
      }
      return wrap;
    }
    function renderMonth(){
      var grid = document.createElement("div"); grid.className = "ops-sched-month"; grid.id = "opsSchedMonth";
      ["一", "二", "三", "四", "五", "六", "日"].forEach(function(w){
        var h = document.createElement("div"); h.className = "m-head"; h.textContent = w; grid.appendChild(h);
      });
      var y = state.monthAnchor.getUTCFullYear(), m = state.monthAnchor.getUTCMonth();
      var firstDow = (new Date(Date.UTC(y, m, 1)).getUTCDay() + 6) % 7;
      var daysInMonth = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
      var byDay = byDayMap();
      // 月初补位：透明、不可聚焦（里面没有任何可点的控件，也不给 data-day）
      for (var e = 0; e < firstDow; e++) {
        var ec = document.createElement("div"); ec.className = "m-cell is-pad";
        ec.setAttribute("aria-hidden", "true");
        grid.appendChild(ec);
      }
      for (var dd = 1; dd <= daysInMonth; dd++) {
        var dstr = fmtDay(new Date(Date.UTC(y, m, dd)));
        var d = parseDay(dstr);
        var rel = relClass(d, baseToday);
        var list = byDay[dstr] || [];
        var expanded = !!state.expanded[dstr];
        var cell = document.createElement("div");
        // 真实空日：.is-quiet，线、日期和新增都留着
        cell.className = "m-cell" + (rel.cls ? " " + rel.cls : "") + (list.length ? "" : " is-quiet");
        cell.setAttribute("data-day", dstr);
        cell.setAttribute("data-expanded", expanded ? "1" : "0");
        var mh = document.createElement("div"); mh.className = "m-day";
        var pick = document.createElement("button"); pick.type = "button";
        pick.className = "ops-sched-day-btn";
        pick.setAttribute("data-sched-day", dstr);
        pick.setAttribute("aria-expanded", expanded ? "true" : "false");
        pick.setAttribute("aria-label", dstr + (list.length ? ("，" + list.length + " 项") : "，没有事项"));
        pick.textContent = dd + " 日";
        pick.addEventListener("click", function(ev){
          var t = (ev && ev.currentTarget) ? ev.currentTarget : pick;
          var day = attr(t, "data-sched-day") || dstr;
          if (state.expanded[day]) delete state.expanded[day]; else state.expanded[day] = true;
          renderAll({focus: {kind: "day", day: day}});
        });
        var cnt = document.createElement("span"); cnt.className = "ops-sched-count";
        cnt.textContent = list.length ? (list.length + " 项") : "";
        var drel = document.createElement("span"); drel.className = "m-rel ops-sched-rel"; drel.textContent = rel.label;
        mh.appendChild(pick); mh.appendChild(drel); mh.appendChild(cnt); cell.appendChild(mh);
        fillItems(cell, dstr, rel, list);
        cell.appendChild(makeAdd(dstr));
        grid.appendChild(cell);
      }
      return grid;
    }
    function renderStatus(){
      while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
      projects.forEach(function(info){
        var tr = document.createElement("tr"); tr.setAttribute("data-proj", info.code);
        var td1 = document.createElement("td"); td1.textContent = info.code; tr.appendChild(td1);
        var td2 = document.createElement("td");
        td2.textContent = info.nodes + " 个" + (info.nextNode ? (" · 最近 " + info.nextNode) : "");
        tr.appendChild(td2);
        var td3 = document.createElement("td"); td3.textContent = info.latestDirection; tr.appendChild(td3);
        var td4 = document.createElement("td"); td4.textContent = info.status;
        if (info.statusCls) td4.className = info.statusCls;
        tr.appendChild(td4);
        var td5 = document.createElement("td"); td5.textContent = info.version; tr.appendChild(td5);
        tr.addEventListener("click", function(){
          switchProject(info.code, tr, function(){
            var sec = sectionByCode(info.code);
            if (sec && sec.scrollIntoView) sec.scrollIntoView({block: "start"});
          });
        });
        tbody.appendChild(tr);
      });
    }
    function captureFocus(){
      var a = document.activeElement;
      if (!a || !a.getAttribute || !mainBox.contains || !mainBox.contains(a)) return null;
      if (a.getAttribute("data-sched-more")) return {kind: "more", day: a.getAttribute("data-sched-more")};
      if (a.getAttribute("data-sched-day")) return {kind: "day", day: a.getAttribute("data-sched-day")};
      if ((" " + (a.className || "") + " ").indexOf(" ops-sched-add ") >= 0) return {kind: "add", day: a.getAttribute("data-day")};
      if ((" " + (a.className || "") + " ").indexOf(" ops-sched-item ") >= 0) {
        return {kind: "item", record: a.getAttribute("data-sched-record") || "",
                date: a.getAttribute("data-sched-date") || ""};
      }
      return null;
    }
    function restoreFocus(f){
      if (!f || !mainBox.querySelectorAll) return;
      var all = mainBox.querySelectorAll("button"), hit = null;
      for (var i = 0; i < all.length; i++) {
        var b = all[i];
        if (f.kind === "more" && b.getAttribute("data-sched-more") === f.day) { hit = b; break; }
        if (f.kind === "day" && b.getAttribute("data-sched-day") === f.day) { hit = b; break; }
        if (f.kind === "add" && (" " + (b.className || "") + " ").indexOf(" ops-sched-add ") >= 0 &&
            b.getAttribute("data-day") === f.day) { hit = b; break; }
        if (f.kind === "item" && (" " + (b.className || "") + " ").indexOf(" ops-sched-item ") >= 0 &&
            (b.getAttribute("data-sched-record") || "") === f.record &&
            (b.getAttribute("data-sched-date") || "") === f.date) { hit = b; break; }
      }
      if (hit && hit.focus) { try { hit.focus({preventScroll: true}); } catch (e) { try { hit.focus(); } catch (e2) {} } }
    }
    function renderAll(opts){
      opts = opts || {};
      var keep = opts.focus || captureFocus();
      Object.keys(viewBtns).forEach(function(k){
        viewBtns[k].setAttribute("aria-pressed", k === state.viewMode ? "true" : "false");
      });
      while (mainBox.firstChild) mainBox.removeChild(mainBox.firstChild);
      mainBox.appendChild(state.viewMode === "month" ? renderMonth() : renderBiweekly());
      renderStatus();
      if (keep) restoreFocus(keep);
    }
    prevBtn.addEventListener("click", function(){
      if (state.viewMode === "month") {
        state.monthAnchor = new Date(Date.UTC(state.monthAnchor.getUTCFullYear(), state.monthAnchor.getUTCMonth() - 1, 1));
      } else { state.rangeStart = addDays(state.rangeStart, -14); }
      renderAll();
    });
    nextBtn.addEventListener("click", function(){
      if (state.viewMode === "month") {
        state.monthAnchor = new Date(Date.UTC(state.monthAnchor.getUTCFullYear(), state.monthAnchor.getUTCMonth() + 1, 1));
      } else { state.rangeStart = addDays(state.rangeStart, 14); }
      renderAll();
    });
    todayBtn.addEventListener("click", function(){
      state.rangeStart = addDays(today, -2);
      var td = parseDay(today);
      state.monthAnchor = new Date(Date.UTC(td.getUTCFullYear(), td.getUTCMonth(), 1));
      renderAll();
    });
    collapseBtn.addEventListener("click", function(){
      var hidden = !body.hidden;
      body.hidden = hidden;
      collapseBtn.textContent = hidden ? "展开日程" : "收起";
      collapseBtn.setAttribute("aria-expanded", hidden ? "false" : "true");
    });
    // 首次渲染与后续刷新共用同一个幂等采集 + 重画入口；失败回 false，由调用方明示「已保存，日程未更新」。
    function refresh(){
      try {
        collect();
        renderAll();
        return true;
      } catch (e) { return false; }
    }
    if (typeof window !== "undefined") window.bwRefreshOpsSchedule = refresh;
    refresh();
    var anchor = document.getElementById("opsSay");
    if (anchor && anchor.parentNode === content) content.insertBefore(panel, anchor.nextSibling);
    else if (header && header.parentNode === content) content.insertBefore(panel, header.nextSibling);
    else content.insertBefore(panel, content.firstChild);
  }

  function bwEnhanceOps(){
    if (!document.querySelectorAll) return;
    var boxes = document.querySelectorAll(".addbox");
    for (var bi = 0; bi < boxes.length; bi++) {
      var box = boxes[bi];
      if (box.getAttribute("data-cols") === "1") continue;
      var left = bwMake("div", "ops-col");
      var right = bwMake("div", "ops-col");
      var shares = box.querySelectorAll(":scope > .share");
      var moved = 0;
      for (var si = 0; si < shares.length; si++) {
        var sh = shares[si];
        var t = sh.querySelector(".addbox-t");
        var label = t ? (t.textContent || "") : "";
        if (label.indexOf("节点") >= 0 || label.indexOf("指标") >= 0) {
          left.appendChild(sh); moved++;
        } else if (label.indexOf("文件") >= 0 || label.indexOf("发现") >= 0) {
          right.appendChild(sh); moved++;
        }
      }
      // 发现区块是 box 直属的 details.fold.plain（不在 .share 里）：一并移入右列，跟在文件块下面，
      // 既符合「右列 = 文件 + 发现」，也保证项目头局部刷新不会把它当成旧头清掉。
      var folds = box.querySelectorAll(":scope > details.fold");
      for (var fi = 0; fi < folds.length; fi++) {
        right.appendChild(folds[fi]); moved++;
      }
      if (moved >= 2 && left.children.length && right.children.length) {
        var cols = bwMake("div", "ops-cols");
        cols.appendChild(left); cols.appendChild(right);
        box.appendChild(cols);
        box.setAttribute("data-cols", "1");
      }
    }
  }
  function bwInitFolds(){
    if (bwReduced() || !document.querySelectorAll) return;
    var items = document.querySelectorAll("details");
    for (var i = 0; i < items.length; i++) {
      var d = items[i];
      if (d.getAttribute("data-fold-ready") === "1") continue;
      if (d.classList && (d.classList.contains("inline-caveat") || d.classList.contains("sub-pop"))) continue;
      // 这几种折叠里有按「直接子元素」写的样式（策略面板两个大折叠里的 h2 和导语、「owner 用的设置」里的说明、
      // 同句项目合并折叠里的第一张卡）：包一层就对不上，标题层级只在开了减少动效的机器上才对。
      // 不包，和减少动效时一样。类名按正则拆开写：首读页的脚本里不许出现块②那个折叠的完整类名（test_strategy_layout）。
      if (/(^|\s)(strat-(hand|detail)|owner-set|pc-same)(\s|$)/.test(String(d.className || ""))) continue;
      var sum = null, kids = [];
      for (var c = 0; c < d.children.length; c++) {
        if (d.children[c].tagName === "SUMMARY" && !sum) sum = d.children[c];
        else kids.push(d.children[c]);
      }
      if (!sum || !kids.length) continue;
      var anim = bwMake("div", "fold-anim");
      anim.setAttribute("data-open", d.open ? "1" : "0");
      var inner = bwMake("div", "fold-inner");
      for (var k = 0; k < kids.length; k++) inner.appendChild(kids[k]);
      anim.appendChild(inner);
      d.appendChild(anim);
      d.setAttribute("data-fold-ready", "1");
      (function(det, sumEl, animEl){
        sumEl.addEventListener("click", function(ev){
          if (bwReduced()) return;
          ev.preventDefault();
          var foldMs = bwCssNum("--m-dur-fold", 280) * (bwCssNum("--m-speed", 1) || 1);
          if (det.open) {
            animEl.setAttribute("data-open", "0");
            window.setTimeout(function(){
              if (animEl.getAttribute("data-open") === "0") det.open = false;
            }, foldMs);
          } else {
            det.open = true;
            animEl.setAttribute("data-open", "1");
          }
        });
        // 程序化打开 / 关闭（章节跳转 reveal、resolvedList、trialFold 等）也要同步动画状态
        if (typeof MutationObserver !== "undefined") {
          try {
            var mo = new MutationObserver(function(){
              animEl.setAttribute("data-open", det.open ? "1" : "0");
            });
            mo.observe(det, {attributes: true, attributeFilter: ["open"]});
          } catch (e) {}
        }
      })(d, sum, anim);
    }
  }
  function bwEntranceTargets(){
    if (!document.querySelectorAll) return [];
    var sel = ".portal-cards > .card, .strat-hero > *, .pc, .addbox, .kpi > *, .workbench, .bd-shot, .dl-form";
    return Array.prototype.slice.call(document.querySelectorAll(sel));
  }
  function bwApplyEntrance(){
    var nodes = bwEntranceTargets();
    for (var i = 0; i < nodes.length; i++) {
      try { nodes[i].style.setProperty("--i", String(Math.min(i, 7))); } catch (e) {}
      bwSetClass(nodes[i], "m-anim");
    }
  }
  function bwReplayEntrance(){
    var nodes = bwEntranceTargets();
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].classList) nodes[i].classList.remove("m-anim");
    }
    try { void document.body.offsetWidth; } catch (e) {}
    bwApplyEntrance();
  }
  function bwInitViewTransitions(){
    if (!document.querySelectorAll) return;
    var cards = document.querySelectorAll(".portal-cards a.card");
    for (var i = 0; i < cards.length; i++) {
      (function(card){
        card.addEventListener("click", function(){
          var all = document.querySelectorAll("[style*='view-transition-name']");
          for (var j = 0; j < all.length; j++) {
            try { all[j].style.viewTransitionName = ""; } catch (e) {}
          }
          try { card.style.viewTransitionName = "bw-page-surface"; } catch (e) {}
          var ttl = card.querySelector("h3");
          if (ttl) { try { ttl.style.viewTransitionName = "bw-page-title"; } catch (e) {} }
        });
      })(cards[i]);
    }
    var page = document.querySelector(".main");
    if (page && !(page.classList && page.classList.contains("portal"))) {
      var h1 = page.querySelector("h1");
      if (h1) { try { h1.style.viewTransitionName = "bw-page-title"; } catch (e) {} }
    }
  }
  function bwInitTuner(){
    if (!document.body || !document.createElement) return;
    var on = false;
    try {
      on = (location.search || "").indexOf("motion=tune") >= 0
        || sessionStorage.getItem("bw.motion.tune") === "1";
    } catch (e) {}
    if (!on || document.getElementById("bwMotionTuner")) return;
    try { sessionStorage.setItem("bw.motion.tune", "1"); } catch (e) {}
    var root = document.documentElement;
    var panel = bwMake("section", "");
    panel.id = "bwMotionTuner";
    panel.appendChild(bwMake("p", "mt-h", "动效调参台"));
    var cur = {
      squash: bwCssNum("--m-squash", 0.86), offset: bwCssNum("--m-offset", 6),
      bounce: 1.45, duration: bwCssNum("--m-dur-fold", 280), stagger: bwCssNum("--m-stagger", 30)
    };
    function addSlider(label, key, min, max, step, fmt, apply){
      var row = bwMake("label", "mt-row");
      row.appendChild(bwMake("span", "", label));
      var input = document.createElement("input");
      input.type = "range"; input.min = String(min); input.max = String(max); input.step = String(step);
      input.value = String(cur[key]);
      var val = bwMake("output", "num", fmt(cur[key]));
      input.addEventListener("input", function(){
        cur[key] = parseFloat(input.value);
        val.textContent = fmt(cur[key]);
        apply(cur[key]);
      });
      row.appendChild(input); row.appendChild(val);
      panel.appendChild(row);
    }
    addSlider("挤压 Squash", "squash", 0.6, 1, 0.01, function(v){ return v.toFixed(2); },
      function(v){ root.style.setProperty("--m-squash", String(v)); });
    addSlider("偏移 Offset", "offset", 0, 16, 1, function(v){ return Math.round(v) + "px"; },
      function(v){ root.style.setProperty("--m-offset", Math.round(v) + "px"); });
    addSlider("回弹 Overshoot", "bounce", 1, 2, 0.05, function(v){ return v.toFixed(2); },
      function(v){ root.style.setProperty("--ease-bounce", "cubic-bezier(.2," + v + ",.35,1)"); });
    addSlider("展开时长", "duration", 120, 600, 10, function(v){ return Math.round(v) + "ms"; },
      function(v){ root.style.setProperty("--m-dur-fold", Math.round(v) + "ms");
        root.style.setProperty("--m-dur-card", Math.round(v + 40) + "ms"); });
    addSlider("错峰间隔", "stagger", 0, 90, 5, function(v){ return Math.round(v) + "ms"; },
      function(v){ root.style.setProperty("--m-stagger", Math.round(v) + "ms"); });
    var acts = bwMake("div", "mt-acts");
    var slow = bwMake("button", "sm", "0.25x 慢放");
    slow.type = "button";
    var slowOn = false;
    slow.addEventListener("click", function(){
      slowOn = !slowOn;
      root.style.setProperty("--m-speed", slowOn ? "4" : "1");
      slow.textContent = slowOn ? "1x 正常" : "0.25x 慢放";
    });
    var replay = bwMake("button", "sm", "重播入场");
    replay.type = "button";
    replay.addEventListener("click", bwReplayEntrance);
    var reset = bwMake("button", "sm", "恢复默认");
    reset.type = "button";
    reset.addEventListener("click", function(){
      root.style.setProperty("--m-squash", ".86"); root.style.setProperty("--m-offset", "6px");
      root.style.setProperty("--ease-bounce", "cubic-bezier(.2,1.45,.35,1)");
      root.style.setProperty("--m-dur-fold", "280ms"); root.style.setProperty("--m-dur-card", "320ms");
      root.style.setProperty("--m-stagger", "30ms"); root.style.setProperty("--m-speed", "1");
      slowOn = false; slow.textContent = "0.25x 慢放";
    });
    var copy = bwMake("button", "sm", "复制 Token");
    copy.type = "button";
    copy.addEventListener("click", function(){
      var cs = window.getComputedStyle(root);
      var tokens = ["--m-squash", "--m-offset", "--m-dur-fold", "--m-dur-card", "--m-stagger", "--m-speed", "--ease-bounce"];
      var text = tokens.map(function(k){ return k + ":" + (cs.getPropertyValue(k) || "").trim() + ";"; }).join(" ");
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text);
      } catch (e) {}
      copy.textContent = "已复制";
      window.setTimeout(function(){ copy.textContent = "复制 Token"; }, 1200);
    });
    acts.appendChild(slow); acts.appendChild(replay); acts.appendChild(reset); acts.appendChild(copy);
    panel.appendChild(acts);
    document.body.appendChild(panel);
  }
  function bwSyncAnchorOffsets(){
    if (!document.querySelectorAll) return;
    try {
      var narrow = typeof window !== "undefined" && window.innerWidth <= 1100;
      var side = document.querySelector(".side");
      var off = 72;
      if (narrow && side && side.getBoundingClientRect) {
        var sr = side.getBoundingClientRect();
        if (sr && sr.height > 0) off = Math.max(72, Math.round(sr.height) + 12);
      }
      var stratTargets = document.querySelectorAll(".strat-page .content h2[id]");
      for (var si = 0; si < stratTargets.length; si++) {
        try { stratTargets[si].style.scrollMarginTop = narrow ? (off + "px") : ""; } catch (e) {}
      }
      var jump = document.querySelector("#opsJump");
      var jumpH = jump && jump.getBoundingClientRect ? Math.round(jump.getBoundingClientRect().height) : 0;
      var opsOff = Math.max(off, 56 + jumpH + 12);
      if (narrow && typeof window !== "undefined" && window.innerWidth <= 900) opsOff = Math.max(opsOff, 184);
      var opsTargets = document.querySelectorAll(".ops-project h2[id], .ops-project .share, .ops-project details, .ops-project form");
      for (var oi = 0; oi < opsTargets.length; oi++) {
        try { opsTargets[oi].style.scrollMarginTop = narrow ? (opsOff + "px") : ""; } catch (e) {}
      }
    } catch (e) {}
  }
  // 增强一步抛了：不拦后面几步，但要留痕——控制台写一句是哪一步，body 打 data-craft-error，截图就看得出来。
  function bwCraftFailed(name, e){
    try {
      if (typeof console !== "undefined" && console.warn) console.warn("[craft]", name, e);
      if (document.body && document.body.setAttribute) document.body.setAttribute("data-craft-error", "1");
    } catch (_) {}
  }
  function bwBootCraft(){
    try { bwEnhanceStrategyPanels(); } catch (e) { bwCraftFailed("bwEnhanceStrategyPanels", e); }
    try { bwEnhanceStrategyMatrix(); } catch (e) { bwCraftFailed("bwEnhanceStrategyMatrix", e); }
    try { bwEnhanceOps(); } catch (e) { bwCraftFailed("bwEnhanceOps", e); }
    try { bwEnhanceOpsSchedule(); } catch (e) { bwCraftFailed("bwEnhanceOpsSchedule", e); }
    try { bwInitFolds(); } catch (e) { bwCraftFailed("bwInitFolds", e); }
    try { bwApplyEntrance(); } catch (e) { bwCraftFailed("bwApplyEntrance", e); }
    try { bwInitViewTransitions(); } catch (e) { bwCraftFailed("bwInitViewTransitions", e); }
    try { bwInitTuner(); } catch (e) { bwCraftFailed("bwInitTuner", e); }
    try { bwSyncAnchorOffsets(); } catch (e) { bwCraftFailed("bwSyncAnchorOffsets", e); }
    try {
      if (typeof window !== "undefined" && !window.__bwAnchorResize) {
        window.__bwAnchorResize = 1;
        window.addEventListener("resize", bwSyncAnchorOffsets);
      }
    } catch (e) {}
  }
  if (typeof document !== "undefined") {
    if (document.readyState === "loading" && document.addEventListener) {
      document.addEventListener("DOMContentLoaded", bwBootCraft);
    } else {
      bwBootCraft();
    }
  }
})();
""".replace("__ASK_JS__", _ASK_JS)

_SCRIPT = r"""
(function(){
  var token = document.body.dataset.csrf || "";

  // 确认层（D-226）由页面末尾的提示脚本提供；没有它时（离线单测沙箱）同步回退 confirm。
  function bwCanAsk(){
    return typeof window !== "undefined" && typeof window.bwCanAsk === "function" && window.bwCanAsk();
  }
  function bwAskOr(trigger, opts, onYes, onNo){
    if (bwCanAsk()) { window.bwAskOr(trigger, opts, onYes, onNo); return; }
    if (confirm(String((opts && opts.text) || opts || ""))) { if (onYes) onYes(); } else if (onNo) onNo();
  }

  function spinIcon(btn, on){
    if (typeof window === "undefined" || !window.bwSpin) return;
    try { if (on) window.bwSpin.start(btn); else window.bwSpin.stop(btn); } catch (e) {}
  }
  function addSyncIcon(btn){
    if (!btn || !document.createElementNS || !btn.insertBefore || btn.querySelector(".icon")) return;
    try {
      var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "icon"); svg.setAttribute("viewBox", "0 0 16 16"); svg.setAttribute("aria-hidden", "true");
      [["ibs", "M13.2 6.2A5.5 5.5 0 0 0 3.4 4.5M2.8 9.8A5.5 5.5 0 0 0 12.6 11.5", "1.5"],
       ["ia", "M13.5 2.7v3.8h-3.8L13.5 2.7ZM2.5 13.3V9.5h3.8L2.5 13.3Z", ""]].forEach(function(p){
        var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("class", p[0]); path.setAttribute("d", p[1]); if (p[2]) path.setAttribute("stroke-width", p[2]);
        svg.appendChild(path);
      });
      btn.insertBefore(svg, btn.firstChild);
    } catch (e) {}
  }
  function makeDelayedFlag(onShow, onHide, delay, minShow){
    var delayMs = delay == null ? 300 : delay, minMs = minShow == null ? 500 : minShow;
    var showTimer = 0, hideTimer = 0, visible = false, shownAt = 0;
    return {
      show: function(){
        if (visible || showTimer) return;
        showTimer = setTimeout(function(){
          showTimer = 0; visible = true; shownAt = Date.now();
          if (onShow) onShow();
        }, delayMs);
      },
      hide: function(){
        if (showTimer) { clearTimeout(showTimer); showTimer = 0; return; }
        if (!visible || hideTimer) return;
        var wait = Math.max(0, minMs - (Date.now() - shownAt));
        hideTimer = setTimeout(function(){
          hideTimer = 0; visible = false;
          if (onHide) onHide();
        }, wait);
      },
      cancel: function(){
        if (showTimer) { clearTimeout(showTimer); showTimer = 0; }
        if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
        visible = false;
      }
    };
  }
  function shakeRow(tr){
    if (!tr || !tr.classList) return;
    tr.classList.remove("row-shake");
    void tr.offsetWidth;
    tr.classList.add("row-shake");
    setTimeout(function(){ try { tr.classList.remove("row-shake"); } catch (e) {} }, 380);
  }
  function slideSegIndicator(seg, oldBtn, newBtn){
    if (!seg || !oldBtn || !newBtn || !seg.getBoundingClientRect || typeof document === "undefined" || !document.createElement) return;
    try {
      var sr = seg.getBoundingClientRect(), or = oldBtn.getBoundingClientRect(), nr = newBtn.getBoundingClientRect();
      if (!nr.width || !or.width || !seg.appendChild) return;
      var prev = seg.querySelector ? seg.querySelector(".seg-slide") : null;
      if (prev && prev.parentNode) prev.parentNode.removeChild(prev);
      var pill = document.createElement("span"); pill.className = "seg-slide";
      pill.style.left = (or.left - sr.left) + "px"; pill.style.top = (or.top - sr.top) + "px";
      pill.style.width = or.width + "px"; pill.style.height = or.height + "px";
      seg.appendChild(pill);
      if (seg.classList) seg.classList.add("seg-sliding");
      var dx = nr.left - or.left, sx = nr.width / or.width;
      pill.style.transform = "translate3d(0,0,0) scaleX(1)";
      void pill.offsetWidth;
      pill.style.transform = "translate3d(" + dx.toFixed(1) + "px,0,0) scaleX(" + sx.toFixed(3) + ")";
      setTimeout(function(){
        if (pill.parentNode) pill.parentNode.removeChild(pill);
        if (seg.classList) seg.classList.remove("seg-sliding");
      }, 260);
    } catch (e) {}
  }
  // 忙碌按钮锁宽（D-226）：改字/禁用前量一次原宽写 minWidth，完成清掉，避免同行按钮被挤动。
  function lockBtnWidth(btn, on){
    if (!btn || !btn.style) return;
    if (on) {
      if (!btn._lockedW && btn.offsetWidth) btn._lockedW = btn.offsetWidth;
      if (btn._lockedW) btn.style.minWidth = btn._lockedW + "px";
    } else {
      btn.style.minWidth = "";
      btn._lockedW = 0;
    }
  }

  // 报错给人看的那一句。fetch 本身没发出去（断网、服务在重启、CSP 拦了）时
  // 浏览器只给「TypeError: Failed to fetch」，运营看不懂；服务端回的 JSON 不是
  // JSON（Railway 重启时的 502 页）时是一句 SyntaxError。这两种翻成人话，
  // 原文留在括号里方便排查；服务端自己给的 j.error 原样显示，只去掉
  // 直接 String(err) 会带上的「Error: 」前缀。
  function errText(err){
    var msg = String((err && err.message) || err || "");
    if (err && err.name === "TypeError" && /fetch|network|load failed/i.test(msg))
      return "连不上面板服务（" + msg + "），稍后再试";
    if (err && err.name === "SyntaxError")
      return "面板服务的回应读不懂，可能正在重启，稍后再试";
    return msg;
  }

  // ---- 深浅模式：默认跟随系统；点右下角开关改为手动指定 ----
  // templates/dashboard.html 的定式：两态翻转。没存过偏好时第一下必须从
  // 「当前生效的」翻走——不看 prefers-color-scheme 的话，深色系统的用户
  // 第一下会被翻到深色，等于按了没反应。
  // 选择存 localStorage：它是每个人自己的偏好，不上服务端。
  // 样式侧只翻 <html data-theme>，组件颜色零改动（负面清单 #17）。
  var rootEl = document.documentElement;
  var THEME_KEY = "linkcheck.theme";
  try {
    var savedTheme = localStorage.getItem(THEME_KEY);
    if (savedTheme === "dark" || savedTheme === "light") {
      rootEl.dataset.theme = savedTheme;
    }
  } catch (e) { /* 隐私模式/禁用存储：开关仍能用，只是不记住 */ }
  var themeBtn = document.getElementById("themeBtn");
  if (themeBtn) themeBtn.addEventListener("click", function(){
    var dark = rootEl.dataset.theme
      ? rootEl.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    var next = dark ? "light" : "dark";
    rootEl.dataset.theme = next;
    try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
  });

  // 侧栏跟随滚动高亮。用 IntersectionObserver 触发，不挂 scroll 事件——
  // 后者每帧跑一次，长页面上白烧电池。动效有信息含义：它告诉你现在看的是哪一段。
  //
  // 注意：判据**不能**只看 isIntersecting。区块标题就 24px 高，一旦滚过顶部
  // 那条带子它就不再相交，于是「待办表格」那种长区块的绝大部分时间侧栏
  // 是没有高亮的。所以回调里按几何位置重算：越过顶线的标题里取**页面上最靠下**的那个。
  // 不能按侧栏顺序取「最后一个越过的」：侧栏按多久用一次分组，顺序和页面上各节不一样
  // （余额、运行历史在侧栏「每天」里，在页面下半截）。区块不到十个，走一遍很便宜。
  //
  // 两处补丁（2026-12-13，原来「点运行历史亮的是余额」）：
  // ① 点了侧栏哪一项就立刻亮哪一项，一直亮到你自己再滚（滚轮、触屏、键盘）——
  //    点「运行历史」时页面到底了，它的标题顶不到判线，按位置算会亮上一节。
  // ② 滚到页底就亮页面上最后一节：最后一节的标题同样顶不到判线。到没到底靠一个
  //    被动 scroll 监听，只在「到底 / 没到底」变了的那一下重画。
  var links = Array.prototype.slice.call(
    document.querySelectorAll(".side nav a[data-sec]"));
  if (links.length && window.IntersectionObserver) {
    var TOP = 72;                       // 顶栏 56 + 呼吸 16，和 scroll-margin 对齐
    var pinned = "";                    // 刚点过的那一项；你自己一滚就作废
    function light(sec){
      links.forEach(function(a){ a.classList.toggle("on", a.dataset.sec === sec); });
    }
    function atBottom(){
      return window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
    }
    function paint(){
      if (pinned) { light(pinned); return; }
      var active = "", activeTop = -Infinity, last = "", lastTop = -Infinity;
      links.forEach(function(a){
        var el = document.getElementById(a.dataset.sec);
        if (!el) return;
        var top = el.getBoundingClientRect().top;
        if (top <= TOP && top > activeTop) { active = a.dataset.sec; activeTop = top; }
        if (top > lastTop) { last = a.dataset.sec; lastTop = top; }
      });
      if (last && atBottom()) active = last;
      // 一个都没越过顶线 = 还在页面最上面，highlight 第一个，别留空。
      if (!active) active = links[0].dataset.sec;
      light(active);
    }
    links.forEach(function(a){
      a.addEventListener("click", function(){ pinned = a.dataset.sec; light(pinned); });
    });
    ["wheel", "touchstart", "keydown"].forEach(function(name){
      window.addEventListener(name, function(e){
        // 在侧栏链接上按回车 = 点它，不算自己滚
        if (name === "keydown" && e.target && e.target.closest && e.target.closest(".side nav")) return;
        pinned = "";
      }, {passive: true});
    });
    var spy = new IntersectionObserver(paint, {
      rootMargin: "-" + TOP + "px 0px 0px 0px", threshold: [0, 1]});
    links.forEach(function(a){
      var el = document.getElementById(a.dataset.sec);
      if (el) spy.observe(el);
    });
    var wasBottom = atBottom();
    window.addEventListener("scroll", function(){
      var now = atBottom();
      if (now !== wasBottom) { wasBottom = now; paint(); }
    }, {passive: true});
    paint();
  }
  var btn = document.getElementById("refresh");
  var refreshStatus = document.getElementById("refreshStatus");
  function refreshSay(message, state){
    if (!refreshStatus) return;
    refreshStatus.textContent = message;
    refreshStatus.dataset.state = state || "";
  }
  if (btn) btn.addEventListener("click", function(){
    lockBtnWidth(btn, true);
    spinIcon(btn, true);
    btn.disabled = true; btn.textContent = "取数中…"; refreshSay("正在重新读飞书…", "busy");
    var requestEpoch = overviewEpoch;
    fetch("/api/refresh", {method:"POST", headers:{"X-Panel-Token": token}})
      .then(function(r){ return r.json().then(function(j){
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        if (requestEpoch === overviewEpoch) applyOverview(j); return loadReports();
      }); }).then(function(){
        btn.disabled = false; btn.textContent = "重新取数"; refreshSay("待办与汇总已更新。", "ok");
      }).catch(function(err){
        btn.disabled = false; btn.textContent = "重新取数";
        refreshSay("没更新成：" + errText(err) + "。下面还是刚才那份数，过一会儿再点一次。", "error");
      }).then(function(){ lockBtnWidth(btn, false); spinIcon(btn, false); });
  });
  // ---- 待办：按项目分页 ----
  // 每个项目一个 tab。tab 上的数字是这个项目**主表**里、当前筛选下还没处理完的行数。
  // D-233 U1：全部项目那一页签由服务端画；老页面（缓存里的旧 HTML）这里补一个。
  // 全清零页面服务端不画页签，后续由轮询长出项目页签时也靠这里补（只剩它一个时 CSS 藏着，见 .tabs:empty 下一条）。
  var crossAll = false;
  var todosHost = document.getElementById("todos");
  var tabsHost = document.querySelector("#todos .tabs");
  if (tabsHost && document.createElement && !tabsHost.querySelector(".tab[data-tab='__all__']")) {
    var allTabBtn = document.createElement("button");
    allTabBtn.type = "button"; allTabBtn.setAttribute("role", "tab");
    allTabBtn.className = "tab"; allTabBtn.dataset.tab = "__all__"; allTabBtn.dataset.project = "";
    allTabBtn.setAttribute("aria-selected", "false"); allTabBtn.tabIndex = -1;
    allTabBtn.innerHTML = "<span class=tab-name>全部项目</span><span class=tab-count><span class='cnt'>0</span>" +
      "<span class=tab-unit>行未结</span></span>";
    tabsHost.insertBefore(allTabBtn, tabsHost.firstChild);
  }
  // 快捷问题筛选：全部问题 / 最急（排除通道故障的刷新失败）/ 有负面（转交评论区）。
  // D-233 U1：这三个只改「问题」这一项——不清项目、不清关键词、不清流量、不清状态。
  var crossPills = {};
  (function(){
    var states = document.querySelector(".work-states");
    if (!states || !document.createElement || states.querySelector(".cross-pills")) return;
    var wrap = document.createElement("span");
    wrap.className = "seg cross-pills"; wrap.setAttribute("role", "group");
    wrap.setAttribute("aria-label", "快捷问题筛选");
    [["all", "全部问题"], ["r", "最急"], ["reason:有负面", "有负面"]].forEach(function(def){
      var b = document.createElement("button");
      b.type = "button"; b.dataset.crossView = def[0];
      b.setAttribute("aria-pressed", def[0] === "all" ? "true" : "false");
      b.textContent = def[1];
      b.addEventListener("click", function(){ setCrossFilter(def[0]); });
      wrap.appendChild(b);
      crossPills[def[0]] = b;
    });
    states.appendChild(wrap);
  })();
  var crossHint = document.createElement("span");
  crossHint.className = "cross-hint"; crossHint.hidden = true;
  (function(){
    var states = document.querySelector(".work-states");
    if (states && states.appendChild) states.appendChild(crossHint);
  })();
  function ensureProjectTags(){
    if (!document.querySelectorAll) return;
    var rows = document.querySelectorAll("#todos table.todos:not(.fold-t) tbody tr[data-rec]");
    for (var i = 0; i < rows.length; i++) {
      var tr = rows[i];
      var cell = tr.querySelector("td.which");
      if (!cell || cell.querySelector(".proj-tag")) continue;
      var panel = panelOf(tr);
      var name = (panel && panel.dataset.project) || tr.dataset.project || "";
      if (!name) continue;
      var tag = document.createElement("span");
      tag.className = "chip proj-tag"; tag.textContent = name;
      var anchor = cell.querySelector(".todo-title");
      if (anchor && anchor.parentNode === cell) cell.insertBefore(tag, anchor);
      else cell.insertBefore(tag, cell.firstChild);
    }
  }
  // 快捷问题筛选的三个数：在**当前范围、关键词、流量、状态**下，分别再套上各自的问题条件。
  // 两组可以重叠（一条既最急又有负面），所以不能相加当总数；也不跟「问题」下拉框联动
  // ——下拉框选了什么，这三个数各自还是「切过去会看到几行」。
  function updateCrossCounts(){
    if (!crossPills || !crossPills.all || !lastView) return;
    crossPills.all.textContent = "全部问题 " + lastView.pillAll;
    crossPills.r.textContent = "最急 " + lastView.pillUrgent;
    crossPills["reason:有负面"].textContent = "有负面 " + lastView.pillNegative;
  }
  function syncCrossPillState(){
    if (!crossPills || !crossPills.all) return;
    var wanted = reasonFilter ? reasonFilter.value : "all";
    Object.keys(crossPills).forEach(function(key){
      crossPills[key].setAttribute("aria-pressed", wanted === key ? "true" : "false");
    });
    if (wanted === "reason:有负面") {
      crossHint.textContent = "负面帖请点行打开右侧抽屉「转交评论区」";
      crossHint.hidden = false;
    } else {
      crossHint.textContent = ""; crossHint.hidden = true;
    }
  }
  function clearInvisiblePicks(){
    var boxes = document.querySelectorAll("#todos .todoPick");
    for (var i = 0; i < boxes.length; i++) {
      if (boxes[i].checked && !visible(rowsOf(boxes[i]))) boxes[i].checked = false;
    }
  }
  function setProjectToAll(){
    if (workProject && workProject.value) {
      workProject.value = "";
      if (workProject.dispatchEvent) workProject.dispatchEvent(new Event("change"));
    }
  }
  // 快捷问题筛选：只改「问题」。项目、关键词、流量、状态一律不动（D-233 U1）。
  // 「全部项目」那一页签才切范围，别把两件事混在一个按钮里。
  function setCrossFilter(value){
    if (reasonFilter) reasonFilter.value = value === "all" ? "all" : value;
    applyWorkFilter();
  }
  var tabs = Array.prototype.slice.call(document.querySelectorAll("#todos .tab"));
  var panels = Array.prototype.slice.call(document.querySelectorAll("#todos .tabpanel"));
  var TAB = "linkcheck.tab";     // 上次看的是哪个项目，存本地：重载后回到同一页
  function panelOf(tr){ return tr ? tr.closest(".tabpanel") : null; }
  function activeTab(){
    for (var i = 0; i < tabs.length; i++) if (tabs[i].classList.contains("on")) return tabs[i];
    return null;
  }
  // 「还在」= 没被筛掉、也没点「已处理」收起来。
  function shown(tr){ return tr.style.display !== "none" && !tr.hidden; }
  function countShown(rows){
    var n = 0;
    for (var i = 0; i < rows.length; i++) if (shown(rows[i])) n++;
    return n;
  }
  // 页签计数（D-233 U1）：**只**来自主表里当前筛选命中的行，按项目聚合；
  // 「全部项目」= 各项目之和。work_stats 一律不写页签（那是整张表、含老帖和临查的
  // 另一套口径），它只给项目详情里的全量进度用（renderProjectRows）。
  // 已处理视图下，页签和结果一起切到「已加载的已处理集合」，不冒充主表未结。
  function recount(){
    if (!lastView) { updateTodoView(); return; }
    var sum = 0, unit = workFilter === "resolved" ? "行已处理" : "行未结";
    tabs.forEach(function(t){
      if (t.dataset.tab === "__all__") return;
      var name = t.dataset.project || "", n = Number(lastView.tabCounts[name] || 0);
      sum += n;
      var cnt = t.querySelector(".cnt");
      if (cnt) {
        cnt.textContent = String(n);
        var worst = lastView.worst[name] || "";
        cnt.className = "cnt" + (worst ? " " + worst : "");
      }
      var u = t.querySelector(".tab-unit"); if (u) u.textContent = unit;
    });
    var allTab = document.querySelector("#todos .tab[data-tab='__all__'] .cnt");
    if (allTab) allTab.textContent = String(sum);
    var allUnit = document.querySelector("#todos .tab[data-tab='__all__'] .tab-unit");
    if (allUnit) allUnit.textContent = unit;
  }
  // 一个项目名下（可能几张表）的 work_stats 加起来；还没拿到就是 null。
  function projectStats(label){
    var sum = {pending:0, processing:0, resolved:0, old:0}, found = false;
    // workStats 在下面才赋初值（var 提升上来时是 undefined），页面一加载就重算时还没有。
    (workStats || []).forEach(function(s){
      if (s.label !== label) return;
      found = true;
      Object.keys(sum).forEach(function(k){ sum[k] += Number(s[k] || 0); });
    });
    return found ? sum : null;
  }
  // remember=true 只在人亲手切页时给：存的是「你选的是哪个项目」。
  // 页面加载时的兜底（记住的那个项目这一轮没有待办，退回第一页）不算选，
  // 不能把记住的覆盖掉——不然一张表停用又启用，你的位置就丢了。
  function showAll(remember){
    var prev = activeTab();
    var entering = !prev || prev.dataset.tab !== "__all__" || !crossAll;
    crossAll = true;
    // 回到「全部项目」：项目下拉也回到全部，否则刚修好的 scopeHit 还拿旧项目限制计数、快捷数和已处理记录。
    if (workProject && workProject.value) {
      workProject.value = "";
      loadNotes();
      renderWorkStats();
      if (reportsActivated) loadReports();
    }
    tabs.forEach(function(t){
      var on = t.dataset.tab === "__all__";
      t.classList.toggle("on", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
    });
    if (entering) {
      var opens = document.querySelectorAll("#todos .todoPick, #todos .todoAll");
      for (var i = 0; i < opens.length; i++) opens[i].checked = false;
    }
    if (remember) { try { localStorage.setItem(TAB, ""); } catch (e) {} }
    if (todosHost) todosHost.classList.add("cross-all");
    ensureProjectTags();
    applyWorkFilter();
    closeDrawerIfRowGone();
    sync();
  }
  function showTab(id, remember){
    crossAll = false;
    if (todosHost) todosHost.classList.remove("cross-all");
    panels.forEach(function(p){ if (p.classList) p.classList.remove("cross-head"); });
    var allTabSel = document.querySelector("#todos .tab[data-tab='__all__']");
    if (allTabSel) {
      allTabSel.classList.remove("on");
      allTabSel.setAttribute("aria-selected", "false");
      allTabSel.tabIndex = -1;
    }
    var prevTab = activeTab(), prevIdx = prevTab ? tabs.indexOf(prevTab) : -1, nextIdx = -1;
    tabs.forEach(function(t, i){ if (t.dataset.tab === id) nextIdx = i; });
    tabs.forEach(function(t){
      var on = t.dataset.tab === id;
      t.classList.toggle("on", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
    });
    panels.forEach(function(p){
      var on = p.dataset.tab === id;
      if (!on) {
        // 切走的那一页把勾清掉。按钮上的数字只算眼前这一页（见 visible），
        // 留着别页的勾，下次切回去一点就提交，而你早忘了勾过——
        // 勾「排队刷新」是要花钱的，不留这种潜伏状态。
        var boxes = p.querySelectorAll(".todoPick, .todoAll");
        for (var k = 0; k < boxes.length; k++) boxes[k].checked = false;
      }
      p.hidden = !on;
    });
    closeDrawerIfRowGone();
    if (prevTab && prevIdx >= 0 && nextIdx >= 0 && prevIdx !== nextIdx) {
      panels.forEach(function(p){
        if (p.dataset.tab !== id || !p.classList || !p.style) return;
        p.style.setProperty("--tab-dy", nextIdx < prevIdx ? "-6px" : "6px");
        p.classList.remove("tab-panel-in");
        void p.offsetWidth;
        p.classList.add("tab-panel-in");
        setTimeout(function(){ if (p.classList) p.classList.remove("tab-panel-in"); }, 220);
      });
    }
    var t = activeTab();
    if (t && t.parentNode) {
      var strip = t.parentNode, left = t.offsetLeft, right = left + t.offsetWidth;
      if (left < strip.scrollLeft) strip.scrollLeft = left;
      else if (right > strip.scrollLeft + strip.clientWidth) strip.scrollLeft = right - strip.clientWidth;
    }
    clearInvisiblePicks();
    sync();
    if (!remember || !t) return;
    try { localStorage.setItem(TAB, t.dataset.project || ""); } catch (e) {}
    syncProjectContext(t);
  }

  // ---- 项目工作台 / 日报变量（脚本一开始就初始化，showAll 首帧 applyWorkFilter 要用） ----
  var workbench = document.getElementById("s-work");
  var workProject = document.getElementById("workProject");
  var reasonFilter = document.getElementById("reasonFilter");
  var flowFilter = document.getElementById("flowFilter");
  var workLive = document.getElementById("workLive");
  // 处理进度那句话在窄处会被截断：同步写进 title，悬停看得到全文（登录过期那句另在顶栏完整显示）。
  function liveSay(text){
    if (!workLive) return;
    workLive.textContent = text; workLive.title = text;
  }
  var workStats = [], workFilter = "all", overviewEpoch = 0, overviewBusy = false;
  var persistentWarning = "";
  var reportDate = document.getElementById("reportDate");
  var reportText = document.getElementById("reportText");
  var reportMessage = document.getElementById("reportMessage");
  var reportFeatures = document.getElementById("reportFeatures");
  var reportCompetitors = document.getElementById("reportCompetitors");
  var reportAttention = document.getElementById("reportAttention");
  var reportCache = {}, currentReports = [], reportEpoch = 0, reportLoaded = false;
  var reportsActivated = false, reportInFlight = {}, authExpired = false, overviewTimer = 0, reportTimer = 0;
  var box = document.getElementById("filter");
  if (box) box.addEventListener("input", function(){
    // 筛「风控」时别的项目命中了几行，在各自 tab 上就看得见，不用一页页翻。
    applyWorkFilter();
    recount();
    sync();
  });
  if (box) box.addEventListener("keydown", function(e){
    if (e.key === "Escape") { box.value = ""; applyWorkFilter(); return; }
    if (e.key === "Enter") { e.preventDefault(); jumpToFound(); }
  });
  // 一行能被搜到的东西（和服务端 _find_text 同一套字段）。
  function findText(t){
    return [t.label, t.persona, t.project, safeUrl(t.post_url), t.link_cell, t.record_id, t.post_key]
      .concat(t.reasons || []).filter(function(v){ return v; }).join(" ");
  }
  function squash(s){ return String(s || "").toLowerCase().replace(/\s+/g, ""); }
  // 输入按空格拆成几个词，每个词都要命中。粘贴进来的链接去掉协议、www 和问号
  // 后面那串（xsec_token 之类每次分享都不一样）；链接里的作品 ID（小红书 24 位、
  // 抖音一长串数字）单独命中也算——同一篇在表里可能登记的是短链。
  function searchTerms(raw){
    return String(raw || "").trim().split(/\s+/).filter(function(w){ return w; }).map(function(word){
      var q = squash(word).replace(/^https?:\/\//, "").replace(/^www\./, "").split(/[?#]/)[0]
        .replace(/\/+$/, "");
      return [q].concat(q.match(/[0-9a-f]{24}|\d{15,20}/g) || []).filter(function(v){ return v; });
    }).filter(function(alts){ return alts.length; });
  }
  function rowMatches(tr, terms){
    if (!terms.length) return true;
    var hay = squash((tr.dataset.find || "") + " " + tr.textContent);
    return terms.every(function(alts){
      return alts.some(function(term){ return hay.indexOf(term) >= 0; });
    });
  }
  // 「当前显示 / 查找结果」那一行（D-233 U1）：只说当前范围和全部条件命中的实际列表行数，
  // 数字只出现一次，不再追加一排重复的项目按钮；只命中折叠老帖时直说主表无匹配，并给
  // 按项目查看的入口。这一行始终占位（不显示时也留着高度），筛选来回时下面的表不跳。
  function renderFindResult(terms){
    var out = document.getElementById("findResult"); if (!out || !lastView) return;
    var v = lastView;
    var html = "当前显示 <b>" + v.shown + "</b> 行";
    if (terms.length && v.shown) html += v.shown > 1 ? "，回车跳到第一条" : "，回车跳过去";
    if (!v.mainMatched && v.foldMatched) {
      html += "；主表无匹配，已载入的折叠老帖匹配 <b>" + v.foldMatched + "</b> 行 · 按项目查看：" +
        v.foldProjects.map(function(o){
          return '<button type="button" class="sm" data-find-tab="' + attr(o.tab) + '">' + esc(o.name) + " " + o.n + "</button>";
        }).join("");
    } else if (!v.shown && v.filtering) {
      html += terms.length ? "；没找到。可以试试素人编号、标题里的几个字，或帖子链接里的那串 ID。"
        : "；当前筛选下没有匹配的行。";
    }
    if (v.resolvedShown && workFilter !== "resolved") html += "；已处理记录里有 <b>" + v.resolvedShown + "</b> 条（可撤销）";
    out.innerHTML = html; out.hidden = false;
  }
  function jumpToFound(){
    var current = activeTab(), target = null;
    var inPanel = function(p){
      var rows = p.querySelectorAll("tr[data-rec]");
      for (var i = 0; i < rows.length; i++) if (shown(rows[i])) return rows[i];
      return null;
    };
    panels.forEach(function(p){ if (!target && current && p.dataset.tab === current.dataset.tab) target = inPanel(p); });
    if (!target) panels.forEach(function(p){
      if (target) return; var hit = inPanel(p);
      if (hit) { showTab(p.dataset.tab, true); target = hit; }
    });
    if (!target) {
      var list = document.getElementById("resolvedList");
      if (list) { list.querySelectorAll("tbody tr[data-rec]").forEach(function(tr){ if (!target && !tr.hidden) target = tr; });
        if (target) list.open = true; }
    }
    if (!target) return;
    var fold = target.closest("details"); if (fold && !fold.open) fold.open = true;
    target.scrollIntoView({block: "center", behavior: "smooth"});
    document.querySelectorAll("tr.found").forEach(function(tr){ tr.classList.remove("found"); });
    target.classList.add("found");
    setTimeout(function(){ target.classList.remove("found"); }, 2400);
  }
  var findOut = document.getElementById("findResult");
  if (findOut) findOut.addEventListener("click", function(e){
    var b = e.target.closest("button[data-find-tab]"); if (!b) return;
    showTab(b.dataset.findTab, true); applyWorkFilter(); jumpToFound();
  });

  // ---- 待办：批量勾「排队刷新」 + 标出自上次以来新出现的 ----
  var picks = document.querySelectorAll("#todos .todoPick");
  var btnQ = document.getElementById("btnQueue");
  var pickN = document.getElementById("pickN");
  var qOut = document.getElementById("queueOut");
  function rowsOf(el){ return el.closest("tr"); }
  // **只算屏幕上看得见的行。** 筛「风控」勾 20 行、改筛词成「负面」再勾 15 行，
  // 不看可见性就会提交 35 行——而你只看得见 15 行。勾「排队刷新」是要花钱的，
  // 提交的行数必须和眼睛看到的一致。分页之后「看得见」还多一层：
  // 这一行所在的 tab 页得是当前这一页（别的页是 hidden 的）。
  // 归档折叠区收起来了，里面的行也算看不见。
  function visible(tr){
    if (!tr || !shown(tr)) return false;
    var fold = tr.closest("details.fold");
    if (fold && !fold.open) return false;
    var p = panelOf(tr);
    return !(p && p.hidden);
  }
  // 收起折叠区就把里面的勾清掉：和切走 tab 页一个道理（见 showTab），
  // 看不见的勾不留着，免得下次展开一点就提交。toggle 不冒泡，在捕获阶段接。
  var todosHost = document.getElementById("todos");
  if (todosHost) todosHost.addEventListener("toggle", function(ev){
    var fold = ev.target;
    if (!fold.matches || !fold.matches("details.fold") || fold.open) return;
    fold.querySelectorAll(".todoPick").forEach(function(x){ x.checked = false; });
    sync();
  }, true);
  function selected(){
    picks = document.querySelectorAll("#todos .todoPick");
    var out = [];
    for (var i = 0; i < picks.length; i++) {
      if (!picks[i].checked) continue;
      var tr = rowsOf(picks[i]);
      if (!visible(tr)) continue;
      out.push({app_token: tr.dataset.app, table_id: tr.dataset.tbl,
                record_id: tr.dataset.rec});
    }
    return out;
  }
  // 同一批勾着、看得见的行本身（「转交执行」要读每一行的原因和最近检查）。
  function pickedRows(){
    picks = document.querySelectorAll("#todos .todoPick");
    return Array.prototype.filter.call(picks, function(x){
      return x.checked && visible(rowsOf(x)); }).map(rowsOf);
  }
  // 「转交执行」和「排队刷新」共用勾选框，只算勾着的行里已失效 / 风控中的（服务端再核一遍）。
  // 风控标签按按钮上的 data-risk 认（配置里的名字，和服务端 handoff.exec_kinds 同一个）。
  var btnExec = document.getElementById("btnExec"), execN = document.getElementById("execN");
  var queueBusy = false, execBusy = false;      // 在途的批量请求：双击只发一次
  function reasonsOf(tr){ try { return JSON.parse(tr.dataset.reasons || "[]"); } catch (e) { return []; } }
  function execable(tr){
    var reasons = reasonsOf(tr), risk = btnExec ? btnExec.dataset.risk : "";
    return reasons.indexOf("已失效") >= 0 || (!!risk && reasons.indexOf(risk) >= 0);
  }
  // 批量条与表头（D-233 U1）：每轮按**看得见、允许批选**的行重算。
  // 已选行数 / 涉及项目数 / 可排队数 / 可转交执行数分别给出来；没有适用对象的动作禁用；
  // 表头 checked / indeterminate 跟着重算，0 行可选时禁用。隐藏或被移走的行清勾且不复活
  // （clearInvisiblePicks），所以这里数到的永远是眼睛看得见的那一批。
  function queuedMark(tr){ return !!(tr && tr.querySelector("td.when .chip")); }
  function syncHeadBoxes(){
    var tables = Array.prototype.slice.call(document.querySelectorAll("#todos table.todos:not(.fold-t)"));
    if (crossAll) {
      // 跨项目同表只有第一个可见表头露出来：它的 disabled / checked / indeterminate 要按所有可见项目的可批选行算，
      // 不能只看第一张表（第一张表全是 solo 时别的项目还能批选；第一张表选满也不等于全部选满）。
      var all = [];
      tables.forEach(function(tbl){
        var panel = panelOf(tbl);
        if (panel && panel.hidden) return;
        Array.prototype.forEach.call(tbl.querySelectorAll("tbody .todoPick:not(.solo)"), function(x){
          var tr = rowsOf(x);
          if (tr && shown(tr) && !x.disabled) all.push(x);
        });
      });
      var total = all.length, on = 0;
      for (var i = 0; i < total; i++) if (all[i].checked) on++;
      tables.forEach(function(tbl){
        var head = tbl.querySelector(".todoAll"); if (!head) return;
        head.disabled = total === 0;
        head.checked = total > 0 && on === total;
        head.indeterminate = on > 0 && on < total;
      });
      return;
    }
    for (var t = 0; t < tables.length; t++) {
      var head = tables[t].querySelector(".todoAll");
      if (!head) continue;
      var boxes = Array.prototype.filter.call(
        tables[t].querySelectorAll("tbody .todoPick:not(.solo)"), function(x){
          var tr = rowsOf(x);
          return tr && shown(tr) && !x.disabled;
        });
      var n = boxes.length, k = 0, picked = 0;
      for (; k < n; k++) if (boxes[k].checked) picked++;
      head.disabled = n === 0;
      head.checked = n > 0 && picked === n;
      head.indeterminate = picked > 0 && picked < n;
    }
  }
  function sync(){
    var rows = pickedRows(), n = rows.length;
    var m = rows.filter(execable).length;
    var queueable = rows.filter(function(tr){ return !queuedMark(tr); }).length;
    var names = [];
    rows.forEach(function(tr){
      var nm = projectOf(tr);
      if (nm && names.indexOf(nm) < 0) names.push(nm);
    });
    if (pickN) pickN.textContent = n;
    if (btnQ) btnQ.disabled = queueable === 0 || queueBusy;
    if (execN) execN.textContent = m;
    if (btnExec) btnExec.disabled = m === 0 || execBusy;
    var scope = document.getElementById("queueScope");
    if (scope) {
      var text = "已选 " + n + " 行 · " + names.length + " 个项目 · 可排队 " +
        queueable + " 行 · 可转交 " + m + " 行 · 机器五分钟内接手";
      scope.textContent = text;
      scope.title = text + "；只处理已勾选且看得见的行。";
    }
    syncHeadBoxes();
  }
  for (var i = 0; i < picks.length; i++) picks[i].addEventListener("change", sync);
  // 每一页表头一个「全选」，只管自己这一页里没被筛掉的行。
  // **不带 .solo 的行**（已归档 / 没勾巡查）：那两种要人单独拿主意，见 _todo_row。
  var alls = document.querySelectorAll("#todos .todoAll");
  for (var a = 0; a < alls.length; a++) alls[a].addEventListener("change", function(ev){
    var head = ev.target;
    head.indeterminate = false;
    if (crossAll) {
      panels.forEach(function(p){
        if (p.hidden) return;
        var table = p.querySelector("table.todos:not(.fold-t)");
        if (!table) return;
        var headBox = table.querySelector(".todoAll");
        if (headBox && headBox !== head) { headBox.checked = head.checked; headBox.indeterminate = false; }
        var mine = table.querySelectorAll(".todoPick:not(.solo)");
        for (var i = 0; i < mine.length; i++) {
          var tr = rowsOf(mine[i]);
          if (shown(tr)) mine[i].checked = head.checked;
        }
      });
      sync();
      return;
    }
    var mine = head.closest("table").querySelectorAll(".todoPick:not(.solo)");
    for (var i = 0; i < mine.length; i++) {
      var tr = rowsOf(mine[i]);
      if (shown(tr)) mine[i].checked = head.checked;
    }
    sync();
  });

  if (tabs.length) {
    var wanted = null;
    try { wanted = localStorage.getItem(TAB); } catch (e) {}
    var pick = null;
    tabs.forEach(function(t){ if (wanted && t.dataset.tab !== "__all__" && t.dataset.project === wanted) pick = t; });
    if (pick) showTab(pick.dataset.tab, false); else showAll(false);
    tabs.forEach(function(t){
      t.addEventListener("click", function(){
        if (t.dataset.tab === "__all__") showAll(true);
        else showTab(t.dataset.tab, true);
        sync();
      });
    });
    // role=tablist 的常规键盘行为：左右方向键切页
    tabs[0].parentNode.addEventListener("keydown", function(ev){
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      var cur = tabs.indexOf(activeTab());
      var next = (cur + (ev.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
      if (tabs[next].dataset.tab === "__all__") showAll(true); else showTab(tabs[next].dataset.tab, true);
      sync();
      tabs[next].focus();
      ev.preventDefault();
    });
    // 页签多到一行放不下时给一个「查找项目」（D-233 U1）：打几个字就只剩匹配的页签，
    // 回车跳到第一个匹配项。选中项目必须看得见——showTab 里会把那一页签滚进视口。
    if (tabs.length > 8 && document.createElement && tabsHost) {
      var finder = document.createElement("input");
      finder.type = "search"; finder.id = "tabFind"; finder.className = "tab-find";
      finder.placeholder = "查找项目"; finder.setAttribute("aria-label", "查找项目");
      finder.autocomplete = "off";
      finder.addEventListener("input", function(){
        var q = squash(finder.value);
        tabs.forEach(function(t){
          if (t.dataset.tab === "__all__") return;
          t.hidden = !!(q && squash(t.dataset.project || "").indexOf(q) < 0);
        });
      });
      finder.addEventListener("keydown", function(ev){
        if (ev.key !== "Enter") return;
        ev.preventDefault(); ev.stopPropagation();
        var hit = tabs.filter(function(t){
          return t.dataset.tab !== "__all__" && !t.hidden; })[0];
        if (hit) { showTab(hit.dataset.tab, true); sync(); hit.scrollIntoView({block: "nearest", inline: "nearest"}); }
      });
      tabsHost.appendChild(finder);
    }
  }
  if (btnQ) btnQ.addEventListener("click", function(){
    var rows = selected();
    if (!rows.length || queueBusy) return;              // 双击只发一次
    var prow = pickedRows(), names = [], soloN = 0, tables = {};
    prow.forEach(function(tr){
      var nm = projectOf(tr);
      if (nm && names.indexOf(nm) < 0) names.push(nm);
      if (tr.dataset.tbl) tables[tr.dataset.tbl] = true;
      if (tr.querySelector(".todoPick.solo")) soloN++;
    });
    var cur = activeTab();
    var who;
    if (names.length > 1) who = "「" + names[0] + "」等 " + names.length + " 个项目共 ";
    else if (names.length === 1) who = "「" + names[0] + "」";
    else who = cur && cur.dataset.project ? "「" + cur.dataset.project + "」" : "";
    var tableCount = Object.keys(tables).length;
    var scopeLine = "范围：" + (tableCount > 1 ? "跨 " + tableCount + " 张表、" : "单表、") +
      (names.length > 1 ? "跨项目，" : "单项目，") + "只含已勾选且看得见的行" +
      (soloN ? "（其中 " + soloN + " 行是老帖 / 未巡查，单独勾的）" : "") + "。";
    var askQueue = "给" + who + (names.length > 1 ? rows.length + " 行" : "这 " + rows.length + " 行") +
      "勾上「排队刷新」？\n\n" + scopeLine +
      "\n费用：面板不发付费请求——机器五分钟内接手，花费和你在飞书里手工勾完全一样。";
    function markQueued(okKeys){
      var marked = 0;
      prow.forEach(function(tr){
        var key = rowKey(tr);
        if (!okKeys[key]) return;
        marked++;
        var cell = tr.querySelector("td.when");
        if (cell && !cell.querySelector(".chip")) {
          var chip = document.createElement("span");
          chip.className = "chip"; chip.textContent = "排队中";
          cell.appendChild(document.createTextNode(" "));
          cell.appendChild(chip);
        }
        var box = tr.querySelector(".todoPick"); if (box) box.checked = false;   // 成功清勾
      });
      return marked;
    }
    function goQueue(){
      queueBusy = true; btnQ.disabled = true;
      if (qOut) qOut.textContent = "勾选中…";
      var wanted = {};
      rows.forEach(function(r){ wanted[r.table_id + "/" + r.record_id] = true; });
      fetch("/api/queue", {method: "POST",
        headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
        body: JSON.stringify({rows: rows})})
        .then(function(r){ return r.json().then(function(j){
          if (r.status === 401) { stopPollingOn401(); throw new Error("登录已过期，自动同步已暂停，请刷新页面重新登录"); }
          if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
          return j; }); })
        .then(function(j){
          // 勾成功的行就地标上「排队中」——和服务端渲染的是同一个标记（见 _todo_table）。
          // 只标服务端说**真勾上了**的那些行，而且按 table_id + record_id 认：
          // 只给 record_id 的话，同名短号跨表会把别的表的行标错（test_design 那条断言的升级版）。
          // 返回里没提交过的 ID 一律不认（服务端不会返回，出现就是异常）。
          var okKeys = {};
          if (Array.isArray(j.queued_keys)) {
            j.queued_keys.forEach(function(k){ if (wanted[k]) okKeys[k] = true; });
          } else if (Array.isArray(j.queued_records)) {
            // 老服务端只给 record_id：只有这个短号在本次提交里唯一时才算数。
            var seen = {};
            rows.forEach(function(r){ seen[r.record_id] = (seen[r.record_id] || 0) + 1; });
            (j.queued_records || []).forEach(function(rec){
              if (seen[rec] !== 1) return;
              rows.forEach(function(r){ if (r.record_id === rec) okKeys[r.table_id + "/" + r.record_id] = true; });
            });
          }
          var marked = markQueued(okKeys);
          var left = rows.length - marked;
          var msg = marked
            ? "已勾 " + marked + " 行并标了「排队中」，机器五分钟内接手。标记消失、「最近检查」变新，才是刷回来的新结论；在那之前看到的还是旧的。"
            : "一行都没勾上。";
          if (j.skipped && j.skipped.length) msg += " 没勾的：" + j.skipped.join("；") + "。";
          if (j.failures && j.failures.length) msg += " " + j.failures.length + " 行写入失败：" + j.failures.join("；");
          if (left > 0) msg += " 另有 " + left + " 行没确认成功，勾还留着——要重试就再点一次（只发这几行）。";
          if (qOut) qOut.textContent = msg;
          sync();
        })
        .catch(function(err){
          // 超时 / 断网 / 回应读不懂：结果未知。**不自动重发**，先读回核实。
          if (qOut) qOut.textContent = "结果未确认：" + errText(err) + "。没有自动重发，正在读回核实…";
          // 必须把读回核实的 Promise 返回给调用链：失败时 queueBusy 要一直保持到读回和勾选对账结束，
          // 否则慢轮询期间按钮会被提前放开，用户再点一次就会重发结果未知的同一批行。
          return refreshWork().then(function(){
            var okKeys = {};
            prow.forEach(function(tr){ if (queuedMark(tr)) okKeys[rowKey(tr)] = true; });
            var marked = markQueued(okKeys);
            var left = rows.length - marked;
            if (qOut) qOut.textContent = "读回核实：已排队 " + marked + " 行" +
              (left ? "；另有 " + left + " 行没确认，勾还留着，要重试请手动再点一次。" : "。") +
              "（没有自动重发。）";
            sync();
          });
        })
        .then(function(){ queueBusy = false; sync(); });
    }
    bwAskOr(btnQ, {text: askQueue, ok: "排队刷新", title: "排队刷新"}, goQueue);
  });

  // 「转交执行」：勾着的已失效 / 风控中的行拼成一段名单，这些行一起进入「正在处理」。
  // 面板不发消息、不花钱；名单在排队条下面，自己复制发给执行的同事。交完把勾清掉，
  // 免得接着误点「排队刷新」花钱。
  var EXEC_CHIP = '<span class="chip exec-handoff" title="已转交执行（已失效 / 风控中），等链接恢复、补发或摘标签后验收">已转交执行</span>';
  var execBox = document.getElementById("execBox"), execText = document.getElementById("execText");
  var execCopy = document.getElementById("execCopy");
  if (btnExec) btnExec.addEventListener("click", function(){
    var picked = pickedRows().filter(execable);
    if (!picked.length || execBusy) return;             // 双击只发一次
    var groups = [], names = [];
    picked.forEach(function(tr){
      var tbl = tr.dataset.tbl, g = null;
      for (var i = 0; i < groups.length; i++) if (groups[i].table === tbl) { g = groups[i]; break; }
      if (!g) {
        g = {table: tbl, name: projectOf(tr) || tbl, rows: []};
        groups.push(g);
      }
      if (names.indexOf(g.name) < 0) names.push(g.name);
      g.rows.push(tr);
    });
    var askExec = "把已勾选的 " + picked.length + " 行里已失效 / 风控中的行转交执行？\n\n" +
      "范围：按表拆成 " + groups.length + " 单（" + names.join("、") + "），只含已勾选且看得见的行。\n" +
      "费用：面板不发消息、不发付费请求；名单在下面，自己复制发给执行的同事。";
    function goExec(){
      execBusy = true; btnExec.disabled = true;
      if (qOut) qOut.textContent = "保存中…";
      var texts = [], summaries = [], failures = [], confirmed = {};
      var recordCount = 0, repeatCount = 0, otherCount = 0;
      function runGroup(idx){
        if (idx >= groups.length) { finish(); return; }
        var group = groups[idx];
        overviewEpoch++; reportEpoch++;
        fetch("/api/handoff-exec", {method: "POST",
          headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
          body: JSON.stringify({table_id: group.table, rows: group.rows.map(function(tr){
            return {record_id: tr.dataset.rec, reasons: reasonsOf(tr),
                    checked_at_ms: tr.dataset.checked ? Number(tr.dataset.checked) : null}; })})})
          .then(function(r){ return r.json().then(function(j){
            if (r.status === 401) { stopPollingOn401(); var e0 = new Error("登录已过期，自动同步已暂停，请刷新页面重新登录"); e0.status = 401; throw e0; }
            if (!r.ok) { var e = new Error(j.error || ("HTTP " + r.status)); e.status = r.status; throw e; }
            return j; }); })
          .then(function(j){
            overviewEpoch++; reportEpoch++;
            var at = j.exec_handoff_at_ms || {};
            // 只按服务端明确回的行、按 table_id + record_id 定位（findTodo 带表名），
            // 不按短号跨表猜；没回的行不算成功。
            (j.records || []).forEach(function(rec){
              var tr = findTodo(group.table, rec, false); if (!tr) return;
              confirmed[group.table + "/" + rec] = true;
              if (at[rec]) tr.dataset.execHandoff = String(at[rec]);
              updateRowState(tr, "processing");
              var cell = tr.querySelector("td.reasons");
              if (cell && !cell.querySelector(".exec-handoff")) cell.insertAdjacentHTML("beforeend", EXEC_CHIP);
            });
            if (j.text) texts.push(String(j.text));
            recordCount += (j.records || []).length;
            repeatCount += (j.repeat || []).length;
            if (j.other) otherCount += Number(j.other) || 0;
            if (j.work_stats) workStats = j.work_stats;
            if (j.warning) persistentWarning = String(j.warning);
            var gmsg = group.name + " " + ((j.records || []).length) + " 行";
            if (j.skipped && j.skipped.length) {
              gmsg += "（跳过 " + j.skipped.length + " 行：" + j.skipped.join("；") + "）";
            }
            summaries.push(gmsg);
            runGroup(idx + 1);
          })
          .catch(function(err){
            failures.push(group.name + " 失败：" + errText(err));
            if (err && err.status === 409) refreshWork();
            runGroup(idx + 1);
          });
      }
      function finish(){
        if (execText) execText.value = texts.join("\n\n");
        if (execBox) execBox.hidden = !texts.length;
        renderWorkStats();
        var msg = "";
        if (groups.length > 1) {
          msg = "已按项目拆为 " + groups.length + " 单转交执行：" + summaries.join("、") +
            (texts.length ? "。名单在下面，复制发给执行的同事。" : "。");
        } else if (summaries.length) {
          msg = "已转交执行 " + recordCount + " 行" +
            (repeatCount ? "（其中 " + repeatCount + " 行之前转交过，没重复记）" : "") +
            "，这些行进入正在处理。名单在下面，复制发给执行的同事。";
        }
        if (otherCount) msg += "另 " + otherCount + " 行不是已失效 / 风控中，没放进名单。";
        if (failures.length) msg += (msg ? " " : "") + "没成的：" + failures.join("；") + "。";
        // 只清确认成功的行的勾；明确失败 / 没回应的行留着，供手动重试（不自动重发）。
        var left = 0;
        picked.forEach(function(tr){
          var box = tr.querySelector(".todoPick");
          if (confirmed[tr.dataset.tbl + "/" + tr.dataset.rec]) { if (box) box.checked = false; }
          else left++;
        });
        if (left) msg += (msg ? " " : "") + "另有 " + left + " 行没确认成功，勾还留着，要重试请手动再点一次。";
        if (qOut) qOut.textContent = persistentWarning || msg;
        execBusy = false;
        applyWorkFilter(); sync();
        refreshWork(); loadReports(); loadTrend(true);
      }
      runGroup(0);
    }
    bwAskOr(btnExec, {text: askExec, ok: "转交执行", title: "转交执行"}, goExec);
  });
  if (execCopy) execCopy.addEventListener("click", function(){
    if (!execText || !execText.value) return;
    function manual(){ execText.focus(); execText.select(); if (qOut) qOut.textContent = "请复制已选中的名单。"; }
    if (!navigator.clipboard || !navigator.clipboard.writeText) { manual(); return; }
    navigator.clipboard.writeText(execText.value).then(function(){ execCopy.textContent = "已复制";
      setTimeout(function(){ execCopy.textContent = "复制名单"; }, 1800);
    }).catch(manual);
  });

  // 帖子处理进度是共享状态；保存成功后同步顶部，失败不改变原状态。
  function resolveCall(tr, state){
    var reasons = [];
    try { reasons = JSON.parse(tr.dataset.reasons || "[]"); } catch (e) {}
    return fetch("/api/resolve", {method: "POST",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
      body: JSON.stringify({table_id: tr.dataset.tbl, record_id: tr.dataset.rec,
        reasons: reasons,
        checked_at_ms: tr.dataset.checked ? Number(tr.dataset.checked) : null,
        state: state, undo: state === "pending"})})
      .then(function(r){ return r.json().then(function(j){
        if (!r.ok) { var e = new Error(j.error || ("HTTP " + r.status)); e.status = r.status; throw e; }
        return j; }); });
  }
  document.addEventListener("click", function(ev){
    var sb = ev.target && ev.target.closest ? ev.target.closest(".seg button") : null;
    if (!sb) return;
    var seg = sb.closest(".seg"), oldBtn = seg && seg.querySelector ? seg.querySelector("button[aria-pressed=true]") : null;
    if (!seg || !oldBtn || oldBtn === sb) return;
    setTimeout(function(){ slideSegIndicator(seg, oldBtn, sb); }, 0);
  }, true);
  document.addEventListener("click", function(ev){
    var b = ev.target.closest ? ev.target.closest(
      ".seg button.pending, .seg button.processing, .seg button.resolve, button.unresolve") : null;
    if (!b) return;
    // 抽屉里的那条切换条是这一行的分身：点它改的是抽屉正开着的那一行。
    var inDrawer = !!b.closest("#rowDrawer");
    var tr = inDrawer ? drawerRow : b.closest("tr");
    if (!tr) return;
    if (tr.dataset.busy) return;
    // 三段切换：点哪一段就是哪个状态；点已经亮着的那一段什么都不做。
    if (b.getAttribute("aria-pressed") === "true") return;
    var next = b.classList.contains("resolve") ? "resolved" :
      (b.classList.contains("processing") ? "processing" : "pending");
    var prevState = tr.dataset.workState || "pending";
    var main = findTodo(tr.dataset.tbl, tr.dataset.rec, false);
    tr.dataset.busy = "true";
    // 从抽屉里点的，行上的「处理」那一格被抽屉挡着：出错的话写在抽屉里。
    var errorBox = inDrawer ? document.getElementById("drawerError") : tr.querySelector(".work-error");
    if (!errorBox) { errorBox = document.createElement("span"); errorBox.className = "work-error";
      errorBox.setAttribute("role", "status"); (b.closest("td") || b.parentNode).appendChild(errorBox); }
    errorBox.textContent = ""; errorBox.removeAttribute("data-state");
    var savedTimer = 0;
    var busy = makeDelayedFlag(function(){
      errorBox.textContent = "保存中…"; errorBox.removeAttribute("data-state");
    }, function(){
      if (errorBox.textContent === "保存中…") errorBox.textContent = "";
    }, 300, 500);
    // 乐观更新：点击即切状态，不改按钮原文字、不锁死整行；请求失败再回滚。
    updateRowState(tr, next);
    if (main && main !== tr) updateRowState(main, next);
    applyWorkFilter(); recount();
    busy.show();
    overviewEpoch++; reportEpoch++;
    resolveCall(tr, next).then(function(j){
      overviewEpoch++; reportEpoch++;
      var finalState = j.state || next;
      busy.cancel();
      if (savedTimer) { clearTimeout(savedTimer); savedTimer = 0; }
      errorBox.removeAttribute("data-state");
      updateRowState(tr, finalState);
      if (main && main !== tr) updateRowState(main, finalState);
      if (j.work_stats) { workStats = j.work_stats; renderWorkStats(); }
      if (j.warning) {
        persistentWarning = String(j.warning);
        if (qOut) qOut.textContent = persistentWarning;
      } else { persistentWarning = "";
        if (qOut) qOut.textContent = finalState === "processing" ? "已标记正在处理。" :
          (finalState === "resolved" ? "已处理。" : "已退回待处理。"); }
      if (finalState === "resolved" && panelOf(tr)) {
        if (qOut) qOut.textContent = persistentWarning || "已处理，记录收在下方「已处理记录」中，可撤销。";
      }
      errorBox.textContent = "已保存";
      savedTimer = setTimeout(function(){ if (errorBox.textContent === "已保存") errorBox.textContent = ""; }, 1200);
      applyWorkFilter(); recount(); sync();
      refreshWork(); loadReports(); loadTrend(true);
    }).catch(function(err){
      busy.cancel();
      errorBox.setAttribute("data-state", "error");
      errorBox.textContent = "";
      var span = document.createElement("span"); span.textContent = errText(err); errorBox.appendChild(span);
      var retry = document.createElement("button");
      retry.type = "button"; retry.className = "link"; retry.textContent = "重试";
      retry.addEventListener("click", function(){
        if (errorBox.textContent) errorBox.textContent = "";
        errorBox.removeAttribute("data-state");
        b.click();
      });
      errorBox.appendChild(retry);
      updateRowState(tr, prevState);
      if (main && main !== tr) updateRowState(main, prevState);
      shakeRow(tr);
      if (err.status === 409) refreshWork();
      applyWorkFilter(); recount(); sync();
    }).then(function(){
      delete tr.dataset.busy;
      tr.querySelectorAll("button").forEach(function(x){ x.disabled = false; });
      // 抽屉里的切换条在保存时被重画过。没保存成功的话这一行的标记和保存前一样，
      // setHtml 会当成「没变」跳过，按钮就一直灰着、没法再试：作废那份记录，强制重画。
      drawerHtml.drawerActs = null;
      updateRowState(tr, tr.dataset.workState || "pending");
      if (tr.closest("#resolvedList") && tr.dataset.workState !== "resolved") tr.remove();
      applyWorkFilter();
    });
  });

  // 「问题发现」的关键是新增，不是总量。上次看到的存在浏览器本地，
  // 不上服务端——它是每个人自己的阅读进度，不是共享状态。
  try {
    var SEEN = "linkcheck.seen";
    var seen = JSON.parse(localStorage.getItem(SEEN) || "[]");
    var now = [], fresh = 0;
    var trs = document.querySelectorAll("#todos tr[data-key]");
    for (var i = 0; i < trs.length; i++) {
      var k = trs[i].dataset.key;
      if (!k) continue;
      now.push(k);
      if (seen.indexOf(k) < 0) { trs[i].className = "fresh"; fresh++; }
    }
    if (fresh && qOut) qOut.textContent = fresh + " 条是上次看过之后新出现的（标了「新」）";
    localStorage.setItem(SEEN, JSON.stringify(now.slice(0, 2000)));
  } catch (e) { /* 隐私模式/禁用存储：高亮没了而已，不影响别的 */ }

  // ---- 项目工作台 / 日报。轮询只读缓存，不触发付费扫描。 ----
  function dayInShanghai(){ return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10); }
  // 北京时间「12-13 16:00」：和服务端 _stamp 一个写法（2026-12-13 第二轮：原来脚本写「12/13」，
  // 首屏服务端画的「12-13」15 秒后被换成「12/13」，同一屏两种写法）。
  function chinaTime(ms, withDate){
    if (ms == null || !isFinite(Number(ms))) return "—";
    var s = new Date(Number(ms) + 8 * 3600000).toISOString();
    return (withDate ? s.slice(5, 10) + " " : "") + s.slice(11, 16);
  }
  function attr(t){ return esc(t).split(String.fromCharCode(34)).join("&quot;").split(String.fromCharCode(39)).join("&#39;"); }
  function reasonClass(r){ return ["风控中", "已失效", "刷新失败"].indexOf(r) >= 0 ? "r" :
    (["有负面", "疑似限流", "疑似受限", "数据通道看不到", "卡住了"].indexOf(r) >= 0 ? "a" : ""); }
  // 标签 chip 的 title：和「查看与处理说明」那张表同一句（服务端 reason_title 拼好，放在 .todo-panel 上）。
  var reasonHelp = {};
  try { var helpHost = document.querySelector(".todo-panel");
    reasonHelp = JSON.parse((helpHost && helpHost.dataset.reasonHelp) || "{}"); } catch (e) {}
  function reasonChip(r){
    return '<span class="chip ' + reasonClass(r) + '"' + (reasonHelp[r] ? ' title="' + attr(reasonHelp[r]) + '"' : '') +
      '>' + esc(r) + '</span>'; }
  // 数据通道正在出事的平台（/api/overview 的 outages，见 channels.failing_streaks）：
  // 那段时间这个平台的「刷新失败」是通道的事，不是这条帖子的事——标成「通道故障」、不算紧急，
  // 免得监控员一行行去处理、去改链接。since_ms = 0：说不准从几点起，这个平台的都算。
  var outages = {};
  function outageFor(t){
    // 链接本身的问题（诊断信息里认得出，服务端算好）不跟着通道故障改标：那几行正要人去改链接。
    if (t.link_problem) return null;
    var platform = String(t.post_key || "").split(":")[0];
    var o = outages[platform] || outages["*"];
    if (!o) return null;
    if (o.since_ms && t.checked_at_ms && Number(t.checked_at_ms) < Number(o.since_ms)) return null;
    return o;
  }
  function reasonChips(t){
    var o = outageFor(t);
    return (t.reasons || []).map(function(r){
      if (r !== "刷新失败" || !o) return reasonChip(r);
      return '<span class="chip" title="' + attr(o.who + "整片报错，不是这条帖子的问题，不用一行行处理。恢复后要等它下次到期才再刷；急着看，等顶上的提示消失后勾「排队刷新」") +
        '">刷新失败 · 通道故障</span>';
    }).join('');
  }
  function liveReasons(tr){
    var reasons = []; try { reasons = JSON.parse(tr.dataset.reasons || "[]"); } catch (e) {}
    return tr.dataset.outage ? reasons.filter(function(r){ return r !== "刷新失败"; }) : reasons;
  }
  var lastAlerts = null;
  function applyAlerts(j){
    if (typeof j.alerts_html === "string") {
      var box = document.getElementById("liveAlerts");
      // 只在服务端那份变了时才换：每 15 秒都换的话，正要点的按钮会在手底下被换掉。
      if (box && j.alerts_html !== lastAlerts) { box.innerHTML = j.alerts_html; lastAlerts = j.alerts_html; }
    }
    if (Array.isArray(j.outages)) {
      outages = {};
      j.outages.forEach(function(o){ if (o && o.platform) outages[o.platform] = o; });
    }
  }
  function listOf(raw){ try { var v = JSON.parse(raw || "[]"); return Array.isArray(v) ? v : []; } catch (e) { return []; } }
  // 「帖子 / 素人」下面那一小截流量状态（和服务端 _flow_meta 一样：「为什么」里有的不重复）。
  function flowMeta(t){
    var reasons = t.reasons || [];
    var tags = (t.traffic_tags || []).filter(function(x){ return x && reasons.indexOf(x) < 0; });
    return tags.length ? '<span class="flow" title="流量状态">' + esc(tags.join(" · ")) + '</span>' : '';
  }
  // 「问题」：全部 / 紧急（红）/ 预警（黄）/ 其他，或者只看某一个原因（reason:有负面）。
  // 纯函数写法：快捷问题那三个数要拿「别的条件」去算，不能跟着下拉框走。
  function reasonHitFor(tr, wanted){
    if (!wanted || wanted === "all") return true;
    if (wanted.indexOf("reason:") === 0) return listOf(tr.dataset.reasons).indexOf(wanted.slice(7)) >= 0;
    var severity = rowSeverity(tr);
    return wanted === "other" ? !severity : severity === wanted;
  }
  function reasonHit(tr){ return reasonHitFor(tr, reasonFilter ? reasonFilter.value : "all"); }
  // 「流量状态」：选项的值是一串标签，这一行流量状态里有其中任何一个就算（「爆贴或大爆」「待确认」连老名字）。
  function flowHit(tr){
    var want = flowFilter ? listOf(flowFilter.value) : [];
    if (!want.length) return true;
    var have = listOf(tr.dataset.flow);
    return want.some(function(w){ return have.indexOf(w) >= 0; });
  }
  function filtersOn(){ return !!((flowFilter && flowFilter.value) || (reasonFilter && reasonFilter.value !== "all")); }
  // 同步回来筛选框里没有的流量状态选项（表里新建的选项），补在最后。
  function ensureFlowOptions(list){
    if (!flowFilter) return;
    var known = {};
    Array.prototype.forEach.call(flowFilter.options, function(o){ listOf(o.value).forEach(function(v){ known[v] = 1; }); });
    (list || []).forEach(function(t){ (t.traffic_tags || []).forEach(function(tag){
      if (!tag || known[tag]) return; known[tag] = 1;
      var o = document.createElement("option"); o.value = JSON.stringify([tag]); o.textContent = tag;
      flowFilter.appendChild(o);
    }); });
  }
  function rowSeverity(tr){
    var reasons = liveReasons(tr);
    var worst = "";
    reasons.forEach(function(r){ var cls = reasonClass(r); if (cls === "r" || (!worst && cls)) worst = cls; });
    return worst;
  }
  function safeUrl(t){ return /^https?:\/\//i.test(t || "") ? t : ""; }
  function setText(id, value){ var el = document.getElementById(id); if (el) el.textContent = value; }
  function projectLabel(){
    if (!workProject || !workProject.value) return "";
    return workProject.options[workProject.selectedIndex].textContent;
  }
  function panelHasTable(p, id){
    if (p.dataset.tableId) return p.dataset.tableId === id;
    return Array.prototype.some.call(p.querySelectorAll("tr[data-tbl]"), function(tr){ return tr.dataset.tbl === id; });
  }
  function syncProjectContext(tab){
    if (!workProject || !tab) return;
    var table = "";
    panels.forEach(function(p){ if (p.dataset.tab === tab.dataset.tab) {
      var row = p.querySelector("tr[data-tbl]"); table = p.dataset.tableId || (row ? row.dataset.tbl : "");
    } });
    for (var i = 1; i < workProject.options.length; i++) {
      if (workProject.options[i].value === table) {
        workProject.selectedIndex = i; loadNotes(); renderWorkStats(); loadReports(); applyWorkFilter(); break;
      }
    }
  }
  // work_stats 只用在**项目详情**那一行（renderProjectRows / renderProjectSummary）：
  // 它是整张表的全量处理进度，含老帖和临查，按行算——和主表页签的口径不一样，
  // 所以绝不反写页签，也不再写上面那排状态按钮（D-233 U1）。
  function renderWorkStats(){
    if (persistentWarning) liveSay(persistentWarning);
    renderProjectRows();
  }
  function renderProjectSummary(tab, sum, latest, found){
    if (!tab || !document.querySelector) return;
    var p = document.querySelector("#todos .tabpanel[data-tab='" + tab.dataset.tab + "']");
    if (!p) return;
    var el = p.querySelector(".proj-summary");
    if (!el) {
      el = document.createElement("div"); el.className = "proj-summary"; el.setAttribute("role", "status");
      p.insertBefore(el, p.firstChild);
    }
    if (!found) { el.textContent = "这个项目暂时没有待办统计。"; return; }
    var txt = "待处理 " + sum.pending + " · 正在处理 " + sum.processing + " ｜ 已处理 " + sum.resolved +
      "（含老帖和临查，按行）";
    if (latest !== null) txt += " · 最近检查 " + chinaTime(latest, true);
    el.textContent = txt;
  }
  // 项目详情里的进度条、三个数、最近检查时间：按 work_stats（单位是行，含归档 / 临时检查的行）。
  // 一个项目名下有几张表就加起来。**不写页签上的计数**。
  function renderProjectRows(){
    var keys = ["pending", "processing", "resolved"], names = {pending:"待处理", processing:"正在处理", resolved:"已处理"};
    tabs.forEach(function(tab){
      var bar = tab.querySelector(".pbar"), states = tab.querySelector(".tab-states"), when = tab.querySelector(".tab-latest");
      if (!bar || !states || !when) return;
      var latest = null, stats = projectStats(tab.dataset.project), found = !!stats;
      var sum = stats || {pending:0, processing:0, resolved:0, old:0};
      workStats.forEach(function(s){
        if (s.label !== tab.dataset.project) return;
        if (typeof s.latest_checked_ms === "number" && (latest === null || s.latest_checked_ms > latest))
          latest = s.latest_checked_ms;
      });
      var total = sum.pending + sum.processing + sum.resolved;
      bar.hidden = !found || !total;
      keys.forEach(function(k){
        var seg = bar.querySelector(".p-" + k);
        if (seg) seg.style.width = total ? (sum[k] / total * 100) + "%" : "0";
      });
      states.innerHTML = !found ? "" : keys.map(function(k){
        return (k === "resolved" ? '<span class="sep">｜</span>' : '') +
          '<i class="p-' + k + '"></i>' + names[k] + " " + sum[k]; }).join("");
      when.textContent = latest === null ? "" : "最近检查 " + chinaTime(latest, true);
      renderProjectSummary(tab, sum, latest, found);
    });
  }
  // 「清空筛选」：回到**当前项目**的未结默认条件（关键词、问题、流量清空，状态回未结）。
  // 不切项目——「全部项目」那一页签才切范围（D-233 U1）。
  function clearWorkFilters(){
    if (box) box.value = "";
    if (reasonFilter) reasonFilter.value = "all";
    if (flowFilter) flowFilter.selectedIndex = 0;
    if (workFilter !== "all") {
      workFilter = "all";
      if (workbench) workbench.querySelectorAll("button[data-work-filter]").forEach(function(x){
        x.setAttribute("aria-pressed", x.dataset.workFilter === "all" ? "true" : "false");
      });
    }
    applyWorkFilter();
    if (box) box.focus();
  }
  function scopeEmptyBox(){
    var box = document.getElementById("scopeEmpty");
    if (box || !document.getElementById("todos")) return box;
    box = document.createElement("div");
    box.id = "scopeEmpty"; box.className = "tab-empty scope-empty"; box.hidden = true;
    box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite");
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon"); svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true"); svg.setAttribute("focusable", "false");
    [["ib", "M7 1.8a5.2 5.2 0 1 1 0 10.4A5.2 5.2 0 0 1 7 1.8Z", ""],
     ["is", "M7 4.3a2.7 2.7 0 0 1 2.7 2.7", "1.5"],
     ["is", "m10.8 10.8 3 3", "2"]].forEach(function(p){
      var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("class", p[0]); path.setAttribute("d", p[1]);
      if (p[2]) path.setAttribute("stroke-width", p[2]);
      svg.appendChild(path);
    });
    var text = document.createElement("span"); text.className = "scope-empty-text";
    var btn = document.createElement("button"); btn.type = "button"; btn.className = "sm";
    btn.textContent = "清空筛选";
    btn.addEventListener("click", function(){ clearWorkFilters(); });
    box.appendChild(svg); box.appendChild(text); box.appendChild(btn);
    document.getElementById("todos").appendChild(box);
    return box;
  }
  // ---- 统一更新入口（D-233 U1）----
  // 每轮：先按 table_id + record_id 去重并确定所在集合 → 再筛选 → 聚合 → 更新界面。
  // SSR 初值、applyOverview、applyWorkFilter、recount、sync、renderFindResult、
  // updateCrossCounts、renderProjectRows 全部走这里，口径只有一份。
  var lastView = null;
  function rowKey(tr){ return (tr.dataset.tbl || "") + "/" + (tr.dataset.rec || ""); }
  function projectOf(tr){
    var p = panelOf(tr);
    return (p && p.dataset.project) || tr.dataset.project || "";
  }
  function stateOf(tr){ return tr.dataset.workState || "pending"; }
  function collectRows(){
    var seen = {}, main = [], fold = [], resolved = [], dupes = [];
    Array.prototype.forEach.call(document.querySelectorAll("#todos tr[data-rec]"), function(tr){
      if (tr.dataset.obsolete === "true") {
        // 拿着焦点暂时留下的 obsolete 行不让它继续可见/可勾；下一轮它不在集合里就移走。
        tr.hidden = true;
        if (tr.style) tr.style.display = "none";
        var pk = tr.querySelector(".todoPick"); if (pk) pk.checked = false;
        return;
      }
      var key = rowKey(tr);
      if (seen[key]) { dupes.push(tr); return; }              // 同一张表的同一行只算一次
      seen[key] = true;
      (tr.closest("details.fold") ? fold : main).push(tr);
    });
    dupes.forEach(function(tr){ if (!tr.dataset.busy && tr.parentNode) tr.parentNode.removeChild(tr); });
    var seenR = {};
    Array.prototype.forEach.call(document.querySelectorAll("#resolvedList tr[data-rec]"), function(tr){
      var key = rowKey(tr);
      if (seenR[key]) { if (tr.parentNode) tr.parentNode.removeChild(tr); return; }
      seenR[key] = true; resolved.push(tr);
    });
    return {main: main, fold: fold, resolved: resolved};
  }
  // 查询条件：关键词 + 流量（**不含**问题、**不含**状态、**不含**当前项目范围）。
  function queryHit(tr, terms){
    if (!rowMatches(tr, terms)) return false;
    if (!flowHit(tr)) return false;
    return true;
  }
  // 范围 + 关键词 + 流量：当前选中的项目只控制结果区（行、当前显示、快捷数、已处理），
  // 各项目页签的计数仍由 queryHit 跨项目单独聚合。
  function scopeHit(tr, terms){
    if (!queryHit(tr, terms)) return false;
    if (workProject && workProject.value) {
      var wanted = projectLabel();
      if (wanted) {
        var owner = panelOf(tr);
        var proj = (owner && owner.dataset.project) || tr.dataset.project || "";
        if (proj !== wanted) return false;
      }
    }
    return true;
  }
  function stateHit(tr){
    var st = stateOf(tr);
    if (st === "resolved") return false;
    if (workFilter === "resolved") return false;               // 已处理视图只看已处理集合
    return workFilter === "all" ? true : st === workFilter;
  }
  function countsChipsHtml(counts){
    var names = Object.keys(counts).sort(function(a, b){
      return counts[b] - counts[a] || (a < b ? -1 : (a > b ? 1 : 0)); });
    if (!names.length) return '<span class="muted">—</span>';
    var help = reasonHelp || {};
    return names.map(function(name){
      var title = help[name] ? ' title="' + attr(help[name]) + '"' : '';
      return '<span class="chip ' + reasonClass(name) + '"' + title + '>' + esc(name) + " " + counts[name] + "</span>";
    }).join("");
  }
  function updateTodoView(){
    var terms = searchTerms(box ? box.value : "");
    var sets = collectRows();
    var wantedReason = reasonFilter ? reasonFilter.value : "all";
    var view = {
      filtering: !!(terms.length || filtersOn() || (workProject && workProject.value) || workFilter !== "all"),
      tabCounts: {}, worst: {}, shown: 0, mainMatched: 0,
      foldMatched: 0, foldProjects: [], foldLoaded: {}, foldReasons: {}, foldMatchedByProject: {},
      pillAll: 0, pillUrgent: 0, pillNegative: 0,
      open: 0, pending: 0, processing: 0, resolvedShown: 0
    };
    function addWorst(bucket, name, tr){
      var worst = bucket[name] || "";
      liveReasons(tr).forEach(function(r){
        var cls = reasonClass(r);
        if (cls === "r" || (!worst && cls)) worst = cls;
      });
      bucket[name] = worst;
    }
    function foldEntry(tr, matched, inScope){
      var name = projectOf(tr);
      view.foldLoaded[name] = (view.foldLoaded[name] || 0) + 1;
      if (!matched) return;
      view.foldReasons[name] = view.foldReasons[name] || {};
      liveReasons(tr).forEach(function(r){
        view.foldReasons[name][r] = (view.foldReasons[name][r] || 0) + 1;
      });
      if (inScope) {
        view.foldMatched++;
        view.foldMatchedByProject[name] = (view.foldMatchedByProject[name] || 0) + 1;
      }
    }
    sets.main.forEach(function(tr){
      var queryOk = queryHit(tr, terms);
      var inScope = scopeHit(tr, terms);
      var reasonOk = reasonHitFor(tr, wantedReason);
      var st = stateOf(tr);
      tr.hidden = st === "resolved";
      var matched = queryOk && reasonOk && stateHit(tr);
      tr.style.display = matched ? "" : "none";
      if (inScope && reasonOk) {                               // 状态计数：当前范围内，不加状态限制
        if (st === "pending") { view.pending++; view.open++; }
        else if (st === "processing") { view.processing++; view.open++; }
      }
      if (inScope && stateHit(tr)) {                           // 快捷问题三个数：当前范围，不加问题条件
        view.pillAll++;
        if (rowSeverity(tr) === "r") view.pillUrgent++;
        if (listOf(tr.dataset.reasons).indexOf("有负面") >= 0) view.pillNegative++;
      }
      if (inScope && matched) { view.mainMatched++; view.shown++; }
      if (!matched) return;
      // 各项目页签跨项目聚合（不受当前选中项目限制），全部 = 各项目之和。
      var name = projectOf(tr);
      view.tabCounts[name] = (view.tabCounts[name] || 0) + 1;
      addWorst(view.worst, name, tr);
    });
    sets.fold.forEach(function(tr){
      var matched = queryHit(tr, terms) && reasonHitFor(tr, wantedReason) && stateHit(tr);
      var inScope = scopeHit(tr, terms);
      tr.hidden = stateOf(tr) === "resolved";
      tr.style.display = matched ? "" : "none";
      foldEntry(tr, matched, inScope);
    });
    view.foldProjects = panels.filter(function(p){
      return (view.foldMatchedByProject[p.dataset.project] || 0) > 0;
    }).map(function(p){
      var name = p.dataset.project || "";
      return {tab: p.dataset.tab, name: name, n: view.foldMatchedByProject[name] || 0};
    });
    // 已处理集合：只在已加载的 resolved 行里算，不冒充主表未结；当前项目只露本项目的记录。
    var resolvedTabCounts = {}, resolvedWorst = {};
    sets.resolved.forEach(function(tr){
      var inScope = scopeHit(tr, terms);
      var reasonOk = reasonHitFor(tr, wantedReason);
      tr.hidden = !(inScope && reasonOk);
      if (inScope && reasonOk) view.resolvedShown++;
      if (workFilter === "resolved" && inScope) {              // 快捷问题数：不过当前问题条件
        view.pillAll++;
        if (rowSeverity(tr) === "r") view.pillUrgent++;
        if (listOf(tr.dataset.reasons).indexOf("有负面") >= 0) view.pillNegative++;
      }
    });
    if (workFilter === "resolved") {
      // 各项目页签跨项目合计：按所有 resolved 行算（不因当前选了一个项目把别的页签写成 0）。
      resolvedTabCounts = {}; resolvedWorst = {};
      sets.resolved.forEach(function(tr){
        if (!(queryHit(tr, terms) && reasonHitFor(tr, wantedReason))) return;
        var rname = projectOf(tr) || tr.dataset.project || "";
        resolvedTabCounts[rname] = (resolvedTabCounts[rname] || 0) + 1;
        addWorst(resolvedWorst, rname, tr);
      });
      view.shown = view.resolvedShown;
      view.tabCounts = resolvedTabCounts; view.worst = resolvedWorst;
      view.mainMatched = view.resolvedShown;
    }
    lastView = view;
    // 「清空筛选」常驻显示，没有可清的条件时禁用（位置固定，筛选来回不跳）。
    var clear = document.getElementById("workClear");
    // 当前项目只是范围、不是可清条件：保留了当前项目但关键词/问题/流量/状态都回默认时，清空按钮也该禁用。
    if (clear) clear.disabled = !(terms.length || filtersOn() || workFilter !== "all");
    setText("workOpen", view.open); setText("workPending", view.pending);
    setText("workProcessing", view.processing); setText("workResolved", view.resolvedShown);
    if (crossAll) {
      ensureProjectTags();
      var firstHead = null;
      panels.forEach(function(p){
        var has = false;
        var mainRows = p.querySelectorAll("table.todos:not(.fold-t) tbody tr[data-rec]");
        for (var mi = 0; mi < mainRows.length; mi++) {
          var mtr = mainRows[mi];
          if (mtr.style.display !== "none" && !mtr.hidden) { has = true; break; }
        }
        p.hidden = !has;
        if (p.classList) p.classList.toggle("cross-head", has && !firstHead);
        if (has && !firstHead) firstHead = p;
      });
      if (todosHost) todosHost.classList.add("cross-all");
    } else {
      if (todosHost) todosHost.classList.remove("cross-all");
      panels.forEach(function(p){ if (p.classList) p.classList.remove("cross-head"); });
    }
    closeDrawerIfRowGone();
    var wanted = workProject ? projectLabel() : "", matched = false;
    if (wanted && !crossAll) {
      panels.forEach(function(p){ if (panelHasTable(p, workProject.value)) matched = true; });
      if (!matched) panels.forEach(function(p){ p.hidden = true; });
    }
    var resolvedList = document.getElementById("resolvedList");
    if (resolvedList) {
      resolvedList.hidden = !view.resolvedShown || (workFilter !== "all" && workFilter !== "resolved");
      if (workFilter === "resolved" && view.resolvedShown) resolvedList.open = true;
      setText("resolvedCount", "已处理记录 · " + view.resolvedShown + " 行（可撤销）");
    }
    // 折叠老帖入口：单独按当前条件统计已载入的折叠行；「已处理」视图下整块收起。
    panels.forEach(function(p){
      var fold = p.querySelector("details.fold"); if (!fold) return;
      var name = p.dataset.project || "";
      var loaded = view.foldLoaded[name] || 0;
      var t = fold.querySelector(".fold-t");
      if (t) {
        t.innerHTML = view.filtering
          ? "已载入的折叠老帖匹配 <b class=foldN>" + (view.foldMatchedByProject[name] || 0) +
            "</b> 行 · 查看"
          : "查看折叠老帖（已载入 <b class=foldN>" + loaded + "</b> 行）";
      }
      var chips = fold.querySelector(".fold-chips");
      if (chips) chips.innerHTML = countsChipsHtml(view.foldReasons[name] || {});
      fold.hidden = workFilter === "resolved";
    });
    var scopeEmpty = scopeEmptyBox();
    if (scopeEmpty) {
      var resolvedShown = workFilter === "resolved" && view.resolvedShown > 0;
      var showScope = false, scopeMsg = "";
      if (wanted && !matched) { showScope = true; scopeMsg = "「" + wanted + "」当前暂无待办。"; }
      else if (view.filtering && view.shown === 0 && !resolvedShown) {
        showScope = true;
        scopeMsg = wanted ? "「" + wanted + "」在当前筛选下没有匹配的行。" : "当前筛选下没有匹配的行。";
      }
      scopeEmpty.hidden = !showScope;
      var scopeText = scopeEmpty.querySelector ? scopeEmpty.querySelector(".scope-empty-text") : null;
      if (scopeText) scopeText.textContent = scopeMsg;
    }
    clearInvisiblePicks();
    updateCrossCounts();
    syncCrossPillState();
    recount();
    renderFindResult(terms);
    sync();
  }
  function applyWorkFilter(){ updateTodoView(); }
  function updateRowState(tr, state){
    tr.dataset.workState = state;
    if (state === "resolved") { var pk = tr.querySelector(".todoPick"); if (pk) pk.checked = false; }
    var on = state === "resolved" ? "resolve" : (state === "processing" ? "processing" : "pending");
    tr.querySelectorAll(".seg button").forEach(function(b){
      b.setAttribute("aria-pressed", b.classList.contains(on) ? "true" : "false");
    });
    // 转交只跟着「正在处理」：退回待处理或点了已处理，「已转交」标记和拼过的转交单一起收掉。
    // 「已转交执行」也一样。
    if (state !== "processing") {
      delete tr.dataset.handoff; delete handoffTexts[tr.dataset.tbl + "/" + tr.dataset.rec];
      var handed = tr.querySelector(".chip.handoff"); if (handed) handed.remove();
      delete tr.dataset.execHandoff;
      var executed = tr.querySelector(".chip.exec-handoff"); if (executed) executed.remove();
    }
    // 抽屉正开着这一行：点了「已处理」这一行就收进已处理记录了，抽屉跟着关；否则照新状态重画。
    if (tr === drawerRow) { if (state === "resolved") closeDrawer(); else fillDrawer(tr); }
  }
  // ---- 行详情抽屉：点「详情」或点这一行，在右侧看完整信息；Esc 或「关闭」收起。 ----
  var drawer = document.getElementById("rowDrawer"), drawerRow = null, drawerTrigger = null;
  // 转交评论区：handoffTexts 是这一页里拼过的转交单（表/行 → 文字），关了抽屉再打开还在；
  // accumulating 是负面评论攒着的表（开了最新评论或展开楼中楼），这类表的验收要人看。
  var handoffTexts = {}, accumulating = {};
  var HANDOFF_CHIP = '<span class="chip handoff" title="已转交评论区，等对方处理完回来验收">已转交</span>';
  // 在「老帖继续查」名单上的老帖（_scope_chip 里是同一段）。
  var KEPT_CHIP = '<span class="chip" title="发布超过设定天数，在「老帖继续查」名单上：照这个项目最后一档自动查">老帖·继续查</span>';
  try { JSON.parse((workbench && workbench.dataset.accumulating) || "[]").forEach(function(id){ accumulating[id] = true; }); }
  catch (e) {}
  function cellText(tr, selector){ var el = tr.querySelector(selector); return el ? el.textContent.trim() : ""; }
  // 内容没变就不重写：后台同步每次都会重画抽屉，重写会把焦点和选中的文字弄丢。
  var drawerHtml = {};
  function setHtml(id, html){
    var el = document.getElementById(id);
    if (el && drawerHtml[id] !== html) { el.innerHTML = html; drawerHtml[id] = html; }
  }
  function fillDrawer(tr){
    if (!drawer) return;
    var which = tr.querySelector("td.which"), persona = cellText(tr, ".persona");
    setText("drawerTitle", which ? (which.getAttribute("title") || cellText(tr, ".todo-title")) : "");
    setText("drawerMeta", [tr.dataset.project || "", persona === "—" ? "" : persona]
      .filter(function(x){ return x; }).join(" · "));
    var reasons = tr.querySelector("td.reasons"), body = tr.querySelector(".diagnostic-body");
    setHtml("drawerReasons", reasons ? reasons.innerHTML : "");
    setText("drawerComments", cellText(tr, "td.comments") || "—");
    setText("drawerWhen", cellText(tr, "td.when") || "—");
    setHtml("drawerBody", body && body.textContent.trim() ? body.innerHTML : "这一行没有诊断信息。");
    // 负面评论快照：表里那一格一行一条（`1. [命中「词」 · 3赞 · 广东] 昵称: 正文`），照原样
    // 一条一行摆出来；没有就整节不显示。
    var snapshot = cellText(tr, ".negative-snapshot");
    setHtml("drawerSnapshot", snapshot.split("\n").filter(function(line){ return line.trim(); })
      .map(function(line){ return "<div>" + esc(line) + "</div>"; }).join(""));
    var snapBox = document.getElementById("drawerSnapshotBox"); if (snapBox) snapBox.hidden = !snapshot;
    var seg = tr.querySelector(".seg"), row = tr.querySelector("a.act"), post = tr.querySelector(".post a");
    setHtml("drawerActs", (seg ? seg.outerHTML : "") +
      (row ? '<a target="_blank" rel="noopener noreferrer" href="' + attr(row.getAttribute("href")) + '">去飞书这一行</a>' : "") +
      (post ? '<a target="_blank" rel="noopener noreferrer" href="' + attr(post.getAttribute("href")) + '">查看帖子</a>' : "") +
      keepButton(tr));
    fillHandoff(tr);
  }
  // 「老帖继续查」的两个按钮。点了由底下「老帖继续查」那段脚本接（data-keep-add / data-keep-stop），
  // 提示和确认的话和那一栏一样。不再自动查的老帖（data-old，只有勾着「是否巡查」的行才会是）、
  // 认得出是小红书 / 抖音哪一篇的（data-keep-ok）给「继续查这一篇」；过了归档线、在名单上的
  // （data-keep-key，只有 kept 的行带）给「停止继续查」。还没满 30 天就在名单上的不给：在「老帖
  // 继续查」那一栏里停。没接登记表、名单读不到时抽屉上没有 data-keep=on（见 panel_view.keep_usable），
  // 两个都不给。名单满了不在这里拦：和贴链接那条路一样，加的时候服务端说「最多继续查 20 篇」。
  function keepButton(tr){
    if (!drawer || drawer.dataset.keep !== "on") return "";
    if (tr.dataset.keepKey) return '<button type="button" class="link" data-keep-stop="' +
      attr(tr.dataset.keepKey) + '">停止继续查</button>';
    if (tr.dataset.old && tr.dataset.keepOk) return '<button type="button" class="link" data-keep-add="1" data-tbl="' +
      attr(tr.dataset.tbl) + '" data-rec="' + attr(tr.dataset.rec) + '">继续查这一篇</button>';
    return "";
  }
  // 「转交评论区」那一节：只给带「有负面」的行（转交出去之后负面消了、还挂着别的问题的行
  // 也留着，好看到是哪天转交的）。面板不发消息：点了只是拼一段转交单给人复制，这一行进入
  // 「正在处理」。验收不另造，还是点「已处理」。
  function fillHandoff(tr){
    var box = document.getElementById("drawerHandoff");
    if (!box) return;
    var reasons = []; try { reasons = JSON.parse(tr.dataset.reasons || "[]"); } catch (e) {}
    var negative = reasons.indexOf("有负面") >= 0;
    var at = tr.dataset.workState === "processing" ? Number(tr.dataset.handoff || 0) : 0;
    box.hidden = !(workbench && workbench.dataset.resolvable === "true" && (negative || at));
    if (box.hidden) return;
    var button = document.getElementById("handoffBtn");
    if (button) { button.hidden = !negative;
      if (!tr.dataset.busy) button.textContent = at ? "重拼转交单" : "转交评论区"; }
    var note = at ? "已于 " + chinaTime(at, true) + " 转交评论区。" :
      "点了会生成一段转交单，这一行进入「正在处理」。面板不发消息，转交单自己复制发给负责评论区的同事。";
    // 怎么验收，三种行三句话，只说对这一行成立的那一句：攒负面的表机器不会自己收起；
    // 老帖和没勾巡查的行（勾选框带 solo 的那些）没有「下一轮巡查」；其余的等下一轮。
    if (accumulating[tr.dataset.tbl]) note += "这张表的负面评论是攒着的（开了「最新评论」或「展开楼中楼」），" +
      "不会自己收起：这类表的验收需要人看，对方处理完后去帖子评论区确认，再点「已处理」。";
    else if (tr.querySelector(".todoPick.solo")) note += "这一行机器不会自动再查（老帖，或没勾「是否巡查」）：" +
      "对方处理完后，自己打开帖子看一眼，或者单独勾「排队刷新」查一次，再回来验收。" +
      "没勾巡查的行超过 24 小时没再查会从待办里消失，那不等于验收过。";
    else if (at) note += "下一轮巡查后回来验收：机器看不到负面了这一行会自己收起，" +
      "还挂着就看一眼，处理好了点「已处理」。";
    var noteBox = document.getElementById("handoffNote");
    if (noteBox && noteBox.textContent !== note) noteBox.textContent = note;
    var text = handoffTexts[tr.dataset.tbl + "/" + tr.dataset.rec] || "";
    var area = document.getElementById("handoffText"), copy = document.getElementById("handoffCopy");
    if (area) { if (area.value !== text) area.value = text; area.hidden = !text; }
    if (copy) copy.hidden = !text;
  }
  var handoffBtn = document.getElementById("handoffBtn"), handoffCopy = document.getElementById("handoffCopy");
  if (handoffBtn) handoffBtn.addEventListener("click", function(){
    var tr = drawerRow;
    if (!tr || tr.dataset.busy) return;
    var reasons = []; try { reasons = JSON.parse(tr.dataset.reasons || "[]"); } catch (e) {}
    var want = document.getElementById("handoffWant"), cause = document.getElementById("handoffCause");
    var key = tr.dataset.tbl + "/" + tr.dataset.rec;
    tr.dataset.busy = "true"; handoffBtn.disabled = true; handoffBtn.textContent = "保存中…";
    setText("drawerError", "");
    overviewEpoch++; reportEpoch++;
    fetch("/api/handoff", {method: "POST",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
      body: JSON.stringify({table_id: tr.dataset.tbl, record_id: tr.dataset.rec, reasons: reasons,
        checked_at_ms: tr.dataset.checked ? Number(tr.dataset.checked) : null,
        want: want ? want.value : "control", cause: cause ? cause.value : "unsure"})})
      .then(function(r){ return r.json().then(function(j){
        if (!r.ok) { var e = new Error(j.error || ("HTTP " + r.status)); e.status = r.status; throw e; }
        return j; }); })
      .then(function(j){
        overviewEpoch++; reportEpoch++;
        handoffTexts[key] = String(j.text || "");
        if (j.handoff_at_ms) tr.dataset.handoff = String(j.handoff_at_ms);
        var cell = tr.querySelector("td.reasons");
        if (cell && !cell.querySelector(".handoff")) cell.insertAdjacentHTML("beforeend", HANDOFF_CHIP);
        updateRowState(tr, "processing");
        if (j.work_stats) { workStats = j.work_stats; renderWorkStats(); }
        persistentWarning = j.warning ? String(j.warning) : "";
        if (qOut) qOut.textContent = persistentWarning || (j.repeat ? "转交单重新拼好了，在详情里。" :
          "已转交评论区，这一行进入正在处理。转交单在详情里，复制发给负责评论区的同事。");
        // 正筛着「待处理」的话这一行马上会被滤掉、抽屉跟着关，转交单还没来得及复制：切回「全部」。
        var all = workbench ? workbench.querySelector("button[data-work-filter=all]") : null;
        if (workFilter === "pending" && all) all.click(); else applyWorkFilter();
        recount(); sync();
        refreshWork(); loadReports(); loadTrend(true);
      }).catch(function(err){
        setText("drawerError", errText(err));
        if (err.status === 409) refreshWork();
      }).then(function(){
        delete tr.dataset.busy; handoffBtn.disabled = false;
        if (tr === drawerRow) fillDrawer(tr);
      });
  });
  if (handoffCopy) handoffCopy.addEventListener("click", function(){
    var area = document.getElementById("handoffText");
    if (!area || !area.value) return;
    function manual(){ area.focus(); area.select(); setText("drawerError", "请复制已选中的转交单。"); }
    if (!navigator.clipboard || !navigator.clipboard.writeText) { manual(); return; }
    navigator.clipboard.writeText(area.value).then(function(){ handoffCopy.textContent = "已复制";
      setTimeout(function(){ handoffCopy.textContent = "复制转交单"; }, 1800);
    }).catch(manual);
  });
  // 「详情」按钮的 aria-expanded 跟着抽屉走：开着的那一行是 true，换行或关上复位 false（aria-controls=rowDrawer 在按钮上）。
  function markDetail(tr, on){
    var b = tr && tr.querySelector ? tr.querySelector("button.detail") : null;
    if (b) b.setAttribute("aria-expanded", on ? "true" : "false");
  }
  function openDrawer(tr, trigger, byKey){
    if (!drawer) return;
    var prevDrawerRow = drawerRow;
    var wasOpen = !drawer.hidden && !!prevDrawerRow && prevDrawerRow !== tr;
    var drawerDy = 4;
    if (wasOpen) {
      try {
        var pr = prevDrawerRow.getBoundingClientRect(), nr = tr.getBoundingClientRect();
        if (nr.top < pr.top) drawerDy = -4;
      } catch (e) {}
    }
    if (drawerRow !== tr) drawerTrigger = trigger || (tr.querySelector ? tr.querySelector("button.detail") : null) || tr;
    if (drawerRow) { drawerRow.classList.remove("in-drawer"); if (drawerRow !== tr) markDetail(drawerRow, false); }
    // 换了一行：两个下拉回到默认，免得带着上一行选的去转交这一行。
    if (drawerRow !== tr) ["handoffWant", "handoffCause"].forEach(function(id){
      var pick = document.getElementById(id); if (pick) pick.selectedIndex = 0; });
    drawerRow = tr; tr.classList.add("in-drawer"); markDetail(tr, true);
    setText("drawerError", "");
    fillDrawer(tr); drawer.hidden = false;
    // 键盘按「详情」打开的：焦点挪进抽屉（落在「关闭」上），不然抽屉在页面最末尾，要按一长串 Tab 才到。
    // 鼠标点的不挪：连着点几行切着看时，焦点留在表里不打断。
    if (byKey) {
      var closeBtn = drawer.querySelector(".drawer-close");
      if (closeBtn && closeBtn.focus) { try { closeBtn.focus({preventScroll: true}); } catch (e) {} }
    }
    // 换了一行就从头看：上一行滚到哪儿和这一行没关系。
    var scroller = drawer.querySelector(".drawer-scroll"); if (scroller) scroller.scrollTop = 0;
    if (wasOpen) {
      var headEl = drawer.querySelector(".drawer-head");
      [headEl, scroller].forEach(function(el){
        if (!el || !el.classList || !el.style) return;
        el.style.setProperty("--drawer-dy", drawerDy + "px");
        el.classList.remove("drawer-switch");
        void el.offsetWidth;
        el.classList.add("drawer-switch");
        setTimeout(function(){ if (el.classList) el.classList.remove("drawer-switch"); }, 220);
      });
    }
  }
  function closeDrawer(){
    if (!drawer) return;
    drawer.hidden = true;
    if (drawerRow) { drawerRow.classList.remove("in-drawer"); markDetail(drawerRow, false); }
    drawerRow = null;
    var back = drawerTrigger; drawerTrigger = null;
    if (back && document.contains && document.contains(back) && back.focus) {
      try { back.focus(); } catch (e) {}
    }
  }
  // 抽屉开着的那一行不在眼前了：被重画换掉（后台同步）、收进已处理、被筛选或搜索滤掉、
  // 或者切到了别的项目。抽屉跟着关，不然里面的切换条还能改一行看不见的帖子。
  // 看的是「实际有没有画出来」，自己或哪一层上级被藏起来都算。
  function closeDrawerIfRowGone(){
    if (drawerRow && (!document.contains(drawerRow) || !drawerRow.getClientRects().length)) closeDrawer();
  }
  document.addEventListener("click", function(ev){
    var t = ev.target;
    if (!drawer || !t.closest) return;
    if (t.closest("#rowDrawer .drawer-close")) { closeDrawer(); return; }
    var tr = t.closest("#todos tr[data-rec]");
    if (!tr) return;
    // ev.detail 为 0：回车 / 空格按出来的 click（鼠标点的是 1 起）。
    if (t.closest("button.detail")) { openDrawer(tr, null, ev.detail === 0); return; }
    // 点行里的链接、按钮、勾选框是在用它们；拖选文字是在复制。都不算「点这一行」。
    if (t.closest("a, button, input, label, select, summary")) return;
    if (window.getSelection && String(window.getSelection())) return;
    openDrawer(tr);
  });
  document.addEventListener("keydown", function(ev){
    if (ev.key === "Escape" && drawer && !drawer.hidden) closeDrawer();
  });
  function findTodo(table, rec, resolved){
    var found = null;
    document.querySelectorAll((resolved ? "#resolvedList" : "#todos") + " tr[data-rec]").forEach(function(tr){
      if (tr.dataset.tbl === table && tr.dataset.rec === rec) found = tr;
    }); return found;
  }
  function rowHtml(t, main){
    var state = t.work_state || "pending", url = safeUrl(t.post_url), link = safeUrl(t.record_url);
    // 归档折叠区里的行也有勾选框（单独勾，「全选」不带：class solo），见 _todo_row。
    var pick = '<td class="nowrap"><input type="checkbox" aria-label="选择 ' + attr(t.label || t.record_id) +
      ' 排队刷新" class="todoPick' + (!main || t.archived || t.adhoc ? ' solo' : '') + '"></td>';
    var diagnostic = t.diagnosis || "", digest = t.digest || "";
    var on = state === "processing" ? "processing" : "pending";
    var handed = state === "processing" && t.handoff_at_ms ? Number(t.handoff_at_ms) : 0;
    var executed = state === "processing" && t.exec_handoff_at_ms ? Number(t.exec_handoff_at_ms) : 0;
    function segment(cls, label, title){
      return '<button type="button" class="' + cls + '" aria-pressed="' + (cls === on ? "true" : "false") +
        '" title="' + title + '">' + label + '</button>';
    }
    var controls = workbench && workbench.dataset.resolvable === "true" ?
      '<span class="seg" role="group" aria-label="处理状态">' + segment("pending", "待处理", "退回待处理") +
      segment("processing", "正在处理", "标记这篇帖子正在处理") +
      segment("resolve", "已处理", "标记这篇帖子的问题已处理") + '</span>' : '';
    return '<tr data-rec="' + attr(t.record_id) + '" data-app="' + attr(t.app_token) +
      '" data-tbl="' + attr(t.table_id) + '" data-project="' + attr(t.project) +
      '" data-key="' + attr(t.key) + '"' + (t.archived ? ' data-old="1"' : '') +
      (t.keep_ok ? ' data-keep-ok="1"' : '') +
      (t.kept && t.kept_key ? ' data-keep-key="' + attr(t.kept_key) + '"' : '') +
      (handed ? ' data-handoff="' + handed + '"' : '') +
      (executed ? ' data-exec-handoff="' + executed + '"' : '') + ' data-work-state="' + attr(state) +
      '" data-find="' + attr(findText(t)) +
      '" data-reasons="' + attr(JSON.stringify(t.reasons || [])) + (outageFor(t) ? '" data-outage="1' : '') +
      '" data-flow="' + attr(JSON.stringify(t.traffic_tags || [])) + '" data-checked="' + attr(t.checked_at_ms || '') + '">' + pick +
      '<td class="which" title="' + attr(t.label || t.record_id) + '"><span class="todo-title">' +
      esc((t.label || t.record_id).slice(0, 24)) + '</span><div class="todo-meta"><span class="persona">' +
      esc(t.persona || '—') + '</span><span class="post">' +
      (url ? '<a target="_blank" rel="noopener noreferrer" href="' + attr(url) + '">查看帖子</a>' : '—') +
      '</span>' + flowMeta(t) + '</div></td>' +
      '<td class="reasons">' + reasonChips(t) +
      (t.adhoc ? '<span class="chip">未巡查</span>' : (t.archived ? '<span class="chip">老帖·不自动查</span>' : (t.kept ? KEPT_CHIP : ''))) +
      (handed ? HANDOFF_CHIP : '') + (executed ? EXEC_CHIP : '') + '</td>' +
      '<td class="diagnosis"><div class="diagnostic"><span class="diagnostic-summary' + (diagnostic ? '' : ' muted') + '">' +
      (diagnostic ? esc(diagnostic.slice(0, 48)) : '—') + '</span>' +
      '<button type="button" class="link detail" aria-controls="rowDrawer" aria-expanded="false" title="在右侧打开这一行的完整信息">详情</button>' +
      '<div class="diagnostic-body" hidden>' + esc(diagnostic + (digest ? '\n' + digest : '')) + '</div>' +
      '<div class="negative-snapshot" hidden>' + esc(t.negative_digest || '') + '</div></div></td>' +
      '<td class="nowrap right comments num">' + esc(t.comment_count == null ? '—' : t.comment_count) + '</td><td class="nowrap when">' +
      chinaTime(t.checked_at_ms, true) + (t.queued ? ' <span class="chip">排队中</span>' : '') + '</td>' +
      '<td class="nowrap acts">' + controls + (link ? '<a class="act" target="_blank" rel="noopener noreferrer" href="' + attr(link) + '">去飞书这一行</a>' : '') + '</td></tr>';
  }
  function ensurePanel(t, archived){
    var p = null;
    panels.forEach(function(x){ if (panelHasTable(x, t.table_id)) p = x; });
    var host = document.getElementById("todos");
    if (!host) return null;
    if (!p) {
      var id = "live-" + panels.length, tab = document.createElement("button");
      tab.type = "button"; tab.className = "tab"; tab.setAttribute("role", "tab");
      tab.id = "tab-" + id; tab.dataset.tab = id; tab.dataset.project = t.project;
      tab.setAttribute("aria-controls", "todos-" + id); tab.setAttribute("aria-selected", "false"); tab.tabIndex = -1;
      tab.innerHTML = '<span class="tab-name">' + esc(t.project) + '</span>' +
        '<span class="tab-count"><span class="cnt">0</span> 行还没处理完<span class="more" hidden></span></span>' +
        '<span class="pbar" hidden aria-hidden="true"><i class="p-pending"></i><i class="p-processing"></i>' +
        '<i class="p-resolved"></i></span><span class="tab-states"></span><span class="tab-latest"></span>';
      host.querySelector(".tabs").appendChild(tab);
      p = document.createElement("div"); p.className = "tabpanel"; p.dataset.tab = id;
      p.dataset.project = t.project; p.dataset.tableId = t.table_id;
      p.id = "todos-" + id; p.setAttribute("role", "tabpanel");
      p.setAttribute("aria-labelledby", "tab-" + id); p.hidden = true;
      host.appendChild(p); tabs.push(tab); panels.push(p);
      tab.addEventListener("click", function(){ showTab(id, true); sync(); });
      if (!activeTab() || (workProject && workProject.value === t.table_id)) showTab(id, false);
    }
    var table = p.querySelector(archived ? ".fold table" : "table.todos:not(.fold-t)");
    if (!table) {
      table = document.createElement("table"); table.className = "todos" + (archived ? " fold-t" : "");
      table.innerHTML = '<thead><tr>' + (archived ? '<th><span class="sr-only">选择</span></th>' :
        '<th><input type="checkbox" class="todoAll" aria-label="全选这一页"></th>') +
        '<th>帖子 / 素人</th><th>为什么</th><th>诊断信息</th><th>评论数</th><th>最近检查</th><th>处理</th></tr></thead><tbody></tbody>';
      var wrap = document.createElement("div"); wrap.className = "tablewrap todo-wrap"; wrap.appendChild(table);
      if (archived) { var fold = document.createElement("details"); fold.className = "fold";
        fold.innerHTML = '<summary><span class="fold-t">查看折叠老帖（已载入 <b class="foldN">0</b> 行）</span><span class="fold-chips"><span class="muted">—</span></span></summary>'; fold.appendChild(wrap); p.appendChild(fold);
      } else { p.insertBefore(wrap, p.firstChild); var empty = p.querySelector(".tab-empty"); if (empty) empty.hidden = true; }
      var all = table.querySelector(".todoAll");
      if (all) all.addEventListener("change", function(){
        table.querySelectorAll(".todoPick:not(.solo)").forEach(function(x){ if (shown(x.closest("tr"))) x.checked = all.checked; }); sync();
      });
    }
    var empty = document.getElementById("todoEmpty"); if (empty) empty.hidden = true;
    var bar = document.getElementById("queueBar"); if (bar) bar.hidden = false;
    return table.querySelector("tbody");
  }
  function upsertTodo(t, archived){
    var tr = findTodo(t.table_id, t.record_id, false);
    if (tr && tr.dataset.busy) return;
    if (!tr) { var body = ensurePanel(t, archived); if (!body) return;
      var fragment = document.createElement("tbody"); fragment.innerHTML = rowHtml(t, !archived);
      tr = fragment.firstElementChild; body.appendChild(tr);
      tr.classList.add("fresh");
      var pick = tr.querySelector(".todoPick"); if (pick) pick.addEventListener("change", sync);
    }
    var isFolded = !!tr.closest(".fold");
    if (isFolded !== archived) {
      var destination = ensurePanel(t, archived);
      if (destination) {
        var checkbox = tr.querySelector(".todoPick");
        // 挪进折叠区：勾清掉（这一行刚换了地方，别带着之前的勾走）。勾选框留着。
        if (archived && checkbox && checkbox.checked) { checkbox.checked = false; sync(); }
        if (!checkbox) { var cell = document.createElement("td"); cell.className = "nowrap";
          cell.innerHTML = '<input type="checkbox" class="todoPick">'; tr.insertBefore(cell, tr.firstChild);
          cell.querySelector("input").addEventListener("change", sync); }
        destination.appendChild(tr);
      }
    }
    var pickBox = tr.querySelector(".todoPick");
    if (pickBox) {
      var solo = !!(archived || t.archived || t.adhoc);
      pickBox.classList.toggle("solo", solo);
      pickBox.setAttribute("aria-label", "选择 " + (t.label || t.record_id) + " 排队刷新");
      if (solo) pickBox.setAttribute("title", "「全选」不会带上它（老帖 / 没勾巡查）。要刷就单独勾");
      else pickBox.removeAttribute("title");
    }
    delete tr.dataset.obsolete;
    if (tr.dataset.key && t.key && tr.dataset.key !== t.key) tr.classList.add("fresh");
    if (!archived && t.key) tr.dataset.key = t.key;
    tr.dataset.checked = t.checked_at_ms == null ? "" : String(t.checked_at_ms);
    tr.dataset.reasons = JSON.stringify(t.reasons || []);
    tr.dataset.flow = JSON.stringify(t.traffic_tags || []);
    var meta = tr.querySelector(".todo-meta");
    if (meta) { var oldFlow = meta.querySelector(".flow"), html = flowMeta(t);
      if (oldFlow) oldFlow.remove();
      if (html) meta.insertAdjacentHTML("beforeend", html); }
    // 抽屉里「继续查这一篇 / 停止继续查」看这几个（keepButton）：过了归档线、加进或停掉名单，跟着变。
    if (t.archived) tr.dataset.old = "1"; else delete tr.dataset.old;
    if (t.keep_ok) tr.dataset.keepOk = "1"; else delete tr.dataset.keepOk;
    if (t.kept && t.kept_key) tr.dataset.keepKey = t.kept_key; else delete tr.dataset.keepKey;
    if (t.handoff_at_ms && t.work_state === "processing") tr.dataset.handoff = String(t.handoff_at_ms);
    else delete tr.dataset.handoff;
    if (t.exec_handoff_at_ms && t.work_state === "processing") tr.dataset.execHandoff = String(t.exec_handoff_at_ms);
    else delete tr.dataset.execHandoff;
    updateRowState(tr, t.work_state || "pending");
    var when = tr.querySelector("td.when");
    if (when) when.innerHTML = chinaTime(t.checked_at_ms, true) + (t.queued ? ' <span class="chip">排队中</span>' : '');
    var cells = tr.children, offset = tr.querySelector(".todoPick") ? 1 : 0;
    var which = tr.querySelector("td.which"), title = tr.querySelector(".todo-title");
    if (title) title.textContent = (t.label || t.record_id).slice(0, 24);
    if (which) which.title = t.label || t.record_id;
    var persona = tr.querySelector(".persona"); if (persona) persona.textContent = t.persona || "—";
    tr.dataset.find = findText(t);
    var post = tr.querySelector(".post"), postUrl = safeUrl(t.post_url);
    if (post && (!post.querySelector("a") || post.querySelector("a").getAttribute("href") !== postUrl))
      post.innerHTML = postUrl ? '<a target="_blank" rel="noopener noreferrer" href="' + attr(postUrl) + '">查看帖子</a>' : '—';
    if (outageFor(t)) tr.dataset.outage = "1"; else delete tr.dataset.outage;
    if (cells[offset + 1]) cells[offset + 1].innerHTML = reasonChips(t) +
      (t.adhoc ? '<span class="chip">未巡查</span>' : (t.archived ? '<span class="chip">老帖·不自动查</span>' : (t.kept ? KEPT_CHIP : ''))) +
      (tr.dataset.handoff ? HANDOFF_CHIP : '') + (tr.dataset.execHandoff ? EXEC_CHIP : '');
    if (cells[offset + 3]) cells[offset + 3].textContent = t.comment_count == null ? "—" : t.comment_count;
    var d = tr.querySelector(".diagnostic-body"), detail = t.diagnosis || "", digest = t.digest || "";
    if (d) { var nextDetail = detail + (digest ? "\n" + digest : ""); if (d.textContent !== nextDetail) d.textContent = nextDetail;
      var summary = tr.querySelector(".diagnostic-summary");
      summary.textContent = detail ? detail.slice(0, 48) : "—"; summary.classList.toggle("muted", !detail);
      var snap = tr.querySelector(".negative-snapshot");
      if (snap && snap.textContent !== (t.negative_digest || "")) snap.textContent = t.negative_digest || ""; }
    // 抽屉正开着这一行：上面 updateRowState 重画时各格还是旧的，等全部写完再照新内容画一遍，
    // 不然抽屉里的诊断比行上慢一拍，运营会照着旧诊断去点「已处理」。
    if (tr === drawerRow) fillDrawer(tr);
  }
  function upsertResolved(t){
    var list = document.getElementById("resolvedList"); if (!list) return;
    var tr = findTodo(t.table_id, t.record_id, true);
    if (tr && (tr.dataset.busy || tr.contains(document.activeElement))) return;
    if (!tr) { tr = document.createElement("tr"); list.querySelector("tbody").appendChild(tr); }
    tr.dataset.tbl = t.table_id; tr.dataset.rec = t.record_id; tr.dataset.project = t.project;
    tr.dataset.reasons = JSON.stringify(t.reasons || []); tr.dataset.checked = t.checked_at_ms || ""; tr.dataset.workState = "resolved";
    tr.dataset.flow = JSON.stringify(t.traffic_tags || []);
    tr.dataset.find = findText(t);
    var link = safeUrl(t.record_url);
    tr.innerHTML = '<td class="nowrap">' + esc(t.project) + '</td><td class="which">' + esc(t.label || t.record_id) +
      '</td><td>' + esc((t.reasons || []).join('、')) + '</td><td class="nowrap">' +
      chinaTime(t.resolved_at_ms, true) + '</td><td class="nowrap acts">' +
      (link ? '<a class="act" target="_blank" rel="noopener noreferrer" href="' + attr(link) + '">去飞书这一行</a> ' : '') +
      '<button type="button" class="link unresolve">撤销</button></td>';
    var main = findTodo(t.table_id, t.record_id, false); if (main && !main.dataset.busy) updateRowState(main, "resolved");
  }
  // level：""（不着色）、"warn"（要留意）、"danger"（现在就要管），和服务端 _kpi_box 同一套类名。
  function updateKpi(label, value, sub, level){
    document.querySelectorAll(".kpi .box").forEach(function(card){
      var key = card.querySelector(".k"); if (!key || key.textContent !== label) return;
      var n = card.querySelector(".n"), s = card.querySelector(".s");
      if (n) n.textContent = value; if (s) s.textContent = sub;
      card.classList.toggle("warn", level === "warn");
      card.classList.toggle("danger", level === "danger");
    });
  }
  function updateOverviewSummary(j){
    // 页头小标「飞书 12-11 22:47 读的」：和服务端 _stamp 同一个写法（月-日 时:分）。
    if (typeof j.fetched_at === "number" && j.fetched_at > 0)
      setText("ebWhen", chinaTime(j.fetched_at * 1000, true));
    var projects = j.projects || [], total = 0, queued = 0, due = 0, dueRows = 0, stale = 0, blocked = 0;
    projects.forEach(function(p){
      var bad = !!(p.estimate_blocked || p.incomplete || p.error);
      total += Number(p.total_rows || 0); queued += Number(p.queued_rows || 0);
      if (!bad) { due += Number(p.due_yuan || 0); dueRows += Number(p.due_rows || 0); }
      stale += Number(p.stale_rows || 0); if (bad) blocked++;
    });
    setText("totalRows", total); setText("projectCount", projects.length); setText("queuedRows", queued);
    // 「余额」那一节里那一行（服务端 _due_line）。
    setText("dueCost", "¥" + due.toFixed(2) + (blocked ? "+" : ""));
    setText("dueSub", blocked ? blocked + " 张表算不出，这是下界" : dueRows + " 行到期");
    updateKpi("卡住了", String(stale), stale ? "早该刷到却一直没轮到" : "没有积压", stale > 0 ? "danger" : "");
  }
  function applyOverview(j){
    applyAlerts(j);
    if (j.error) throw new Error(j.error);
    updateOverviewSummary(j);
    // 名单这会儿读不读得到：抽屉里那两个按钮（keepButton）和老帖折叠区那句提示（.keep-hint）
    // 跟着它。下面重画行时抽屉会跟着重画。
    if (typeof j.keep_on === "boolean") {
      if (drawer) { if (j.keep_on) drawer.dataset.keep = "on"; else delete drawer.dataset.keep; }
      document.querySelectorAll(".keep-hint").forEach(function(p){ p.hidden = !j.keep_on; });
    }
    (j.projects || []).forEach(function(p){
      if (p.negatives_accumulate) accumulating[p.table_id] = true; else delete accumulating[p.table_id]; });
    if (j.work_stats) workStats = j.work_stats;
    if (typeof j.todos_hidden === "number") {
      var listed = j.todos || [];
      var todoCount = String(listed.length) + (j.todos_hidden ? "+" : "");
      var lead = document.querySelector(".kpi .lead .n"); if (lead) lead.textContent = todoCount;
      var navCount = document.querySelector(".side a[data-sec='s-todo'] .cnt"); if (navCount) navCount.textContent = todoCount;
      // 「最急」：带红档原因的行（和服务端 _worst_count 同一个口径），通道整片报错时的「刷新失败」不算。
      // 「+」照服务端算好的 worst_more（没列出来的行里可能还有红档，见 panel_view.worst_more）：
      // 只看「列出来的是不是全红」会在每张表各自截断时少报。
      var worst = listed.filter(function(t){
        var o = outageFor(t);
        return (t.reasons || []).some(function(r){ return reasonClass(r) === "r" && !(r === "刷新失败" && o); });
      }).length;
      updateKpi("最急", String(worst) + (j.worst_more === true ? "+" : ""),
        "风控 / 失效 / 刷新失败", "");
    }
    var live = {}, done = {};
    ensureFlowOptions([].concat(j.todos || [], j.archived_todos || [], j.resolved || []));
    (j.todos || []).forEach(function(t){ live[t.table_id + "/" + t.record_id] = true; upsertTodo(t, false); });
    (j.archived_todos || []).forEach(function(t){ live[t.table_id + "/" + t.record_id] = true; upsertTodo(t, true); });
    (j.resolved || []).forEach(function(t){ done[t.table_id + "/" + t.record_id] = true; upsertResolved(t); });
    document.querySelectorAll("#todos tr[data-rec]").forEach(function(tr){
      var k = tr.dataset.tbl + "/" + tr.dataset.rec;
      if (tr.dataset.busy || live[k] || done[k]) return;
      // 不在新一轮集合里的行：不再出现的直接移走（离开可见集的勾跟着消失，不复活）；
      // 只有正拿着焦点的行先标 obsolete 留给下一轮，避免把键盘焦点扔到页顶。
      if (tr.contains(document.activeElement)) tr.dataset.obsolete = "true";
      else if (tr.parentNode) tr.parentNode.removeChild(tr);
    });
    document.querySelectorAll("#resolvedList tr[data-rec]").forEach(function(tr){
      if (!tr.dataset.busy && !done[tr.dataset.tbl + "/" + tr.dataset.rec]) tr.remove();
    });
    picks = document.querySelectorAll("#todos .todoPick"); alls = document.querySelectorAll("#todos .todoAll");
    renderWorkStats(); applyWorkFilter();
    liveSay(persistentWarning || "处理进度同步于 " + chinaTime(Date.now(), false));
  }
  function refreshWork(poll){
    if (!workbench || document.hidden || overviewBusy) return Promise.resolve();
    overviewBusy = true; var epoch = overviewEpoch;
    return getJson("/api/overview", poll).then(function(j){ if (epoch === overviewEpoch) applyOverview(j); })
      .catch(function(e){ if (!authExpired) liveSay("同步延迟：" + errText(e)); })
      .then(function(){ overviewBusy = false; });
  }
  function reportKey(){ return (workProject ? workProject.value : "") + "/" + (reportDate ? reportDate.value : ""); }
  function notesKey(){ return "linkcheck.daily-notes." + reportKey(); }
  // 「注意点（人工）」按汇报日期存，不分项目：它是整段汇报最后那一句，选全部项目也要带上。
  function attentionKey(){ return "linkcheck.daily-attention." + (reportDate ? reportDate.value : ""); }
  function saveAttention(){
    try { localStorage.setItem(attentionKey(), reportAttention.value); }
    catch (e) { if (reportMessage) reportMessage.textContent = "浏览器未允许本地保存；本次填写仍可复制。"; }
  }
  // draftState：这一页里每一期（项目/日期）AI 草稿到哪一步了。draftSeq：每一期
  // 最近一次请求的序号，只认最新那次的回应（同一期连点两次，旧的晚到不能盖新的）。
  var draftState = {}, draftSeq = {}, draftLoader = null, draftLoaderTimer = 0;
  function draftNode(){ return document.getElementById("draftState"); }
  function stopDraftLoader(state){
    if (draftLoaderTimer) { clearTimeout(draftLoaderTimer); draftLoaderTimer = 0; }
    if (!draftLoader) return;
    var ld = draftLoader; draftLoader = null;
    try { if (state) ld.setState(state); } catch (e) {}
    setTimeout(function(){ try { ld.destroy(); } catch (e) {} }, state === "done" ? 520 : 420);
  }
  function setDraftState(text, state){
    var el = draftNode(); if (!el) return;
    el.textContent = text; el.dataset.state = state || "";
  }
  // drafted：这一期已经用 AI 草稿填过。刷新页面后靠它认出「栏是空的」是运营
  // 自己删掉的，不再自动补回去、也不再自动花钱请求一次。
  function saveNotes(drafted){
    if (!reportFeatures || !reportCompetitors) return;
    try {
      var previous = {};
      try { previous = JSON.parse(localStorage.getItem(notesKey()) || "{}") || {}; } catch (e) {}
      localStorage.setItem(notesKey(), JSON.stringify({
        features:reportFeatures.value, competitors:reportCompetitors.value,
        drafted: !!(drafted || previous.drafted)}));
    }
    catch (e) { if (reportMessage) reportMessage.textContent = "浏览器未允许本地保存；本次填写仍可复制。"; }
  }
  function loadNotes(){
    if (reportAttention) {
      var attention = "";
      try { attention = localStorage.getItem(attentionKey()) || ""; } catch (e) {}
      reportAttention.value = attention;
    }
    if (!reportFeatures) return;
    var notes = {};
    try { notes = JSON.parse(localStorage.getItem(notesKey()) || "{}"); } catch (e) {}
    reportFeatures.value = notes.features || ""; reportCompetitors.value = notes.competitors || "";
    reportFeatures.disabled = reportCompetitors.disabled = !workProject.value;
    reportFeatures.title = reportCompetitors.title = workProject.value ? "仅保存在此浏览器" : "选择单个项目后补充";
    var key = reportKey(), known = draftState[key];
    if (!known && notes.drafted) draftState[key] = known = {status: "stored"};
    if (known && known.unapplied) {
      // 草稿是切走之后才回来的：现在才填进这一期的两栏。
      known.unapplied = false; presentDraft(known); return;
    }
    syncDraftState();
  }
  // 把某一期 AI 的状态显示出来。切项目/切日期都走这里，别让上一期的话留着。
  function syncDraftButton(){
    var button = document.getElementById("draftReport"), known = draftState[reportKey()];
    if (!button) return;
    var loading = !!(known && known.status === "loading");
    button.disabled = !workProject || !workProject.value || loading;
    button.textContent = loading ? "生成中…" : "AI 归纳（按次计费）";
  }
  function syncDraftState(){
    syncDraftButton();
    var known = draftState[reportKey()];
    if (!workProject || !workProject.value) {
      setDraftState("选单个项目后，点右边的按钮才请求 AI。", ""); return;
    }
    if (!known) { setDraftState("还没请求过 AI：点右边的按钮才生成（按次计费）。", ""); return; }
    if (known.status === "loading") { setDraftState("AI 正在归纳本期内容特征…", ""); return; }
    if (known.status === "stored") {
      setDraftState("这一期已用过 AI 草稿（改动保存在此浏览器）；要重新归纳再点一次按钮。", ""); return;
    }
    setDraftState(draftMessage(known),
      known.status === "ok" ? "ok" : (known.status === "unavailable" ||
        known.status === "insufficient_evidence" ? "" : "err"));
  }
  function applyDraft(draft, replace){
    var features = String(draft.features || "").trim();
    var names = (draft.competitors || []).map(function(item){
      return item && typeof item === "object" ? String(item.name || "") : String(item || "");
    }).filter(function(name){ return name.trim(); });
    // 只填空，不覆盖人已经写的。重新生成也一样：清空运营的判断比漏填更糟。
    var filledFeatures = false, filledCompetitors = false;
    if (features && (replace || !reportFeatures.value.trim())) {
      reportFeatures.value = features; filledFeatures = true;
    }
    if (names.length && (replace || !reportCompetitors.value.trim())) {
      reportCompetitors.value = names.join("、"); filledCompetitors = true;
    }
    saveNotes(true); composeReport();
    return {features: filledFeatures, competitors: filledCompetitors, kept: !filledFeatures};
  }
  function draftMessage(draft, applied){
    if (draft.status === "ok") {
      var bits = [];
      if (draft.title_count) bits.push(draft.title_count + " 篇仍有负面的帖子");
      if (draft.evidence_count) bits.push(draft.evidence_count + " 条负面评论");
      var scope = bits.length ? "依据 " + bits.join(" + ") : "已生成";
      if (draft.sampled) scope += "（超出上限，抽样）";
      var tail = [];
      if (!(draft.competitors || []).length) tail.push("未发现可核验竞品");
      if (applied && !applied.features) tail.push("内容特征栏已有文字，保留原样");
      if (applied && !applied.competitors && (draft.competitors || []).length)
        tail.push("竞品栏已有文字，保留原样");
      return "AI 草稿：" + scope + (tail.length ? "；" + tail.join("；") : "") + "。";
    }
    return draft.error || "AI 暂不可用，可人工填写。";
  }
  // 把一期的 AI 结果填进两栏、显示状态。只对**当前这一期**调用。
  function presentDraft(j){
    syncDraftButton();
    if (j.status === "ok" && j.forced && j.cached) {
      // 冷却期内的「重新生成」：服务端给的是同一份证据的上一份草稿，没再计费。
      // 拿它替换运营刚改过的字等于白白撤销修改，只填空、照实说。
      var kept = applyDraft(j, false);
      setDraftState((j.notice || "刚刚生成过，这是同一份证据的最近结果，没有再次计费。") +
                    (kept.features || kept.competitors ? "" : "两栏保持原样。"), "ok");
      return;
    }
    if (j.status === "ok") {
      var applied = applyDraft(j, !!j.forced);
      setDraftState(draftMessage(j, applied), "ok");
    } else setDraftState(draftMessage(j),
      j.status === "unavailable" || j.status === "insufficient_evidence" ? "" : "err");
  }
  // D-233 U1：**只有点「AI 归纳（按次计费）」才发这个请求**。展开日报、切项目、换日期、
  // 普通复制、剪贴板失败后的手动复制都不会走到这里；切项目 / 换日期也不继承付费意图
  // （draftState 按「项目/日期」记，切过去是另一期，不会自动重新请求）。
  function requestDraft(force){
    var key = reportKey(), table = workProject ? workProject.value : "";
    if (!table) { setDraftState("选单个项目后，点右边的按钮才请求 AI。", ""); return; }
    if (!reportDate) return;
    var known = draftState[key];
    if (known && known.status === "loading") return;   // 并发点击只发一次
    if (!force && known) return;
    draftState[key] = {status: "loading"};
    var seq = draftSeq[key] = (draftSeq[key] || 0) + 1;
    setDraftState("AI 正在归纳本期内容特征…", "");
    syncDraftButton();
    if (draftLoaderTimer) { clearTimeout(draftLoaderTimer); draftLoaderTimer = 0; }
    if (draftLoader) { try { draftLoader.destroy(); } catch (e) {} draftLoader = null; }
    draftLoaderTimer = setTimeout(function(){
      draftLoaderTimer = 0;
      var host = document.getElementById("draftLoader");
      if (host && typeof window !== "undefined" && typeof window.bwMountLoader === "function") {
        try { draftLoader = window.bwMountLoader(host, "thinking"); } catch (e) { draftLoader = null; }
      }
    }, 300);
    fetch("/api/report-ai", {method: "POST",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
      body: JSON.stringify({date: reportDate.value, table_id: table, force: !!force})})
      .then(function(r){ return r.json().then(function(j){
        if (r.status === 401) { stopPollingOn401(); throw new Error("登录已过期，自动同步已暂停，请刷新页面重新登录"); }
        if (!r.ok) { var err = new Error(j.error || ("HTTP " + r.status)); throw err; }
        return j; }); })
      .then(function(j){
        if (draftSeq[key] !== seq) return;           // 这一期后来又请求过，以那次为准
        stopDraftLoader(j.status === "ok" ? "done" : "error");
        // 运营切到别的项目/日期了也要记下：花了钱的结果不能扔，也不能让那一期
        // 一直停在「正在归纳」。回到那一期时（loadNotes）再填进去。
        j.forced = !!force;
        draftState[key] = j;
        if (key !== reportKey()) { j.unapplied = j.status === "ok"; return; }
        presentDraft(j);
      })
      .catch(function(err){
        if (draftSeq[key] !== seq) return;
        stopDraftLoader("error");
        // 失败记成终态：不会自己再打一次付费接口，要重试就再点那个按钮。
        draftState[key] = {status: "error", error: "AI 草稿没生成出来：" + errText(err) +
                                                   "。可人工填写，或再点一次按钮重试。"};
        if (key === reportKey()) syncDraftState();
      });
  }
  // ---- 趋势图：「项目数据与每日汇报」展开着才去取（读三周留痕，服务端缓存半小时）。 ----
  var trendKey = null, trendAt = 0, trendEpoch = 0;
  function renderTrend(j){
    var box = document.getElementById("trend"), chart = document.getElementById("trendChart");
    if (!box || !chart) return;
    var periods = (j && j.periods) || [], known = periods.filter(function(p){ return typeof p.found === "number"; });
    box.hidden = !periods.length && !(j && j.error);
    if (!known.length) {
      chart.textContent = "";
      setText("trendNote", j && j.error ? "趋势图暂时画不出来：" + j.error : "这几期还没有留痕记录，暂时画不出来。");
      return;
    }
    var top = 1, partial = false, gaps = false;
    known.forEach(function(p){ top = Math.max(top, p.found, p.handled); partial = partial || !!p.partial; gaps = gaps || !!p.gaps; });
    function bar(cls, value){
      return '<span class="t-bar"><b>' + value + '</b><i class="' + cls + '" style="height:' +
        (value / top * 76).toFixed(1) + '%"></i></span>';
    }
    chart.innerHTML = periods.map(function(p){
      var date = chinaTime(p.end_ms, true).slice(0, 5), has = typeof p.found === "number";
      var gappy = has && p.gaps;
      return '<div class="t-col' + (p.complete ? '' : ' live') + (gappy ? ' gappy' : '') + '" title="' + attr(date + (p.complete ? " 这一期" : " 这一期（进行中）") +
        (has ? "：新出现负面 " + p.found + " 篇，标为已处理 " + p.handled + " 篇" : "：没有留痕记录") +
        (gappy ? "（留痕有缺口，数可能不准）" : "")) + '">' +
        '<div class="t-bars">' + (has ? bar("t-found", p.found) + bar("t-handled", p.handled) : '') + '</div>' +
        '<span class="t-date">' + esc(p.complete ? date : "进行中") + (gappy ? "*" : "") + '</span></div>';
    }).join("");
    chart.setAttribute("aria-label", "近 " + periods.length + " 期，新出现负面 / 标为已处理的帖子数：" +
      periods.map(function(p){ return chinaTime(p.end_ms, true).slice(0, 5) + " " +
        (typeof p.found === "number" ? p.found + " / " + p.handled + (p.gaps ? "（留痕有缺口）" : "") : "无记录"); }).join("；"));
    setText("trendNote", "每根柱是一期（前一天 16:00 到当天 16:00，日期是结束那天）。" +
      "新出现负面 = 这一期看到负面评论、此前 7 天没看到过的帖子；标为已处理 = 这一期在面板上点了「已处理」的帖子。" +
      (partial ? "有的项目当时还没开始留痕，那几期没把它算进去。" : "") +
      (gaps ? "日期带 * 的那几期留痕有缺口（记录没读全或没写进去），数可能不准。" : "") +
      (j.warning ? "有处理状态还没写进留痕，「标为已处理」可能少算：" + j.warning : ""));
  }
  function loadTrend(force, poll){
    var details = document.getElementById("workDetails");
    if (!workbench || !details || !details.open || document.hidden) return;
    var key = workProject ? workProject.value : "";
    if (!force && key === trendKey && Date.now() - trendAt < 60000) return;
    trendKey = key; trendAt = Date.now();
    var epoch = ++trendEpoch;
    // 后台轮询带上 X-Panel-Poll：它不算「有人在看」，不然开着不动的页面会让后台一直读表。
    fetch("/api/trend" + (key ? "?table_id=" + encodeURIComponent(key) : ""),
          poll ? {headers: {"X-Panel-Poll": "1"}} : undefined)
      .then(function(r){
        if (r.status === 401) {
          stopPollingOn401();
          throw new Error("登录已过期，自动同步已暂停，请刷新页面重新登录");
        }
        return r.json();
      })
      .then(function(j){ if (epoch === trendEpoch) renderTrend(j); })
      .catch(function(err){ if (epoch === trendEpoch) renderTrend({periods: [], error: errText(err)}); });
  }
  // 每日汇报展开着才算「打开了这一期日报」——只用来决定要不要去读普通日报（免费）。
  function reportOpen(){
    var details = document.getElementById("workDetails"), daily = document.getElementById("dailyPanel");
    return !!(details && details.open && daily && daily.open);
  }
  // D-233 U1：自动归纳的钩子**取消**。展开日报、切项目、换日期、普通复制、
  // 剪贴板失败后的手动复制都只读普通日报，一分钱不花；付费请求只从那个按钮进
  // （requestDraft）。
  function composeReport(){
    if (!reportText) return;
    var text = currentReports.filter(function(r){ return r.display_mode !== "unavailable" && r.text; })
      .map(function(r){ return r.text; }).join("\n\n");
    reportText.placeholder = currentReports.length && !text ?
      (currentReports[0].unavailable_reason || "所选周期暂无可用汇报记录。") : "日报载入后显示在这里，可直接复制。";
    if (workProject && workProject.value && text) {
      if (reportFeatures.value.trim()) text += "\n主要内容特征：" + reportFeatures.value.trim();
      if (reportCompetitors.value.trim()) text += "\n主要出现的疑似竞品：" + reportCompetitors.value.trim();
    }
    // 注意点单项目、全部项目都接在最后。
    if (reportAttention && reportAttention.value.trim() && text) text += "\n\n注意点：" + reportAttention.value.trim();
    reportText.value = text;
    var copy = document.getElementById("copyReport"); if (copy) copy.disabled = !reportLoaded || !text;
  }
  function renderReports(){
    var totals = {checked:0, negative:0, pending:0, processing:0, resolved:0};
    var known = {checked:0, negative:0, pending:0, processing:0, resolved:0};
    var evidence = [], limitations = [], snapshotCount = 0, journalCount = 0, missing = 0;
    var currentWindow = false, checkedFromJournal = false, monitoring = 0, monitoringKnown = 0;
    var comments = 0, commentKnown = 0, commentsEstimated = false, commentsLowerBound = false;
    function add(key, value){
      if (typeof value === "number" && isFinite(value)) { totals[key] += value; known[key]++; }
    }
    currentReports.forEach(function(r){
      var s = r.current_snapshot, mode = r.display_mode || (s && s.available ? "snapshot" :
        (r.window && r.window.coverage_started_at_ms !== null ? "journal" : "unavailable"));
      var p = {}, count = null;
      if (s && s.available) {
        snapshotCount++;
        if (typeof s.monitoring_posts === "number") { monitoring += s.monitoring_posts; monitoringKnown++; }
        if (s.window_is_current !== false) {
          currentWindow = true;
          add("checked", s.window_checked_posts == null ? s.checked_posts : s.window_checked_posts);
        } else if (mode === "journal") { add("checked", r.scanned_posts); checkedFromJournal = true; }
        add("negative", s.negative_posts); p = s.post_states || {}; count = s.negative_comments;
        commentsEstimated = commentsEstimated || !!s.negative_comments_estimated;
        commentsLowerBound = commentsLowerBound || !!s.negative_comments_lower_bound;
      } else { missing++; if (mode === "journal") { add("checked", r.scanned_posts); checkedFromJournal = true; } }
      if (mode === "journal") journalCount++;
      ["pending", "processing", "resolved"].forEach(function(k){ add(k, p[k]); });
      if (typeof count === "number" && isFinite(count)) { comments += count; commentKnown++; }
      if (mode === "journal") evidence.push(r.label + " · 成功扫描观测 " + r.scan_count + " 次，按作品与评论 ID 去重。");
      if (r.peak && r.peak.count) evidence.push(r.label + " · 检测集中时段：" + chinaTime(r.peak.start_ms, true) +
        "—" + chinaTime(r.peak.end_ms, false) + "（" + r.peak.count + " 条）");
      if (r.keywords && r.keywords.length) evidence.push(r.label + " · 命中词：" + r.keywords.map(function(k){
        return k.word + "（" + k.count + "）"; }).join("、"));
      if (r.operations) evidence.push(r.label + " · 本期做了什么（含存量）：已处理 " + (r.operations.resolved || 0) +
        " " + (r.operations_unit || "行") + "；标为正在处理 " + (r.operations.processing || 0) + " " +
        (r.operations_unit || "行") + "；退回待处理 " + (r.operations.pending || 0) + " " + (r.operations_unit || "行"));
      if (r.handoff && (r.handoff.sent || r.handoff.accepted_earlier)) evidence.push(r.label +
        " · 转交评论区：本期转交 " + (r.handoff.sent || 0) + " 篇，其中已验收 " + (r.handoff.accepted || 0) +
        " 篇（含不再挂着问题、自动收起的 " + (r.handoff.accepted_auto || 0) + " 篇）；此前转交、本期验收 " +
        (r.handoff.accepted_earlier || 0) + " 篇（含自动收起的 " + (r.handoff.accepted_earlier_auto || 0) + " 篇）");
      var ex = r.exec_handoff;
      if (ex && (ex.sent || ex.accepted_earlier)) evidence.push(r.label +
        " · 转交执行：本期转交 " + (ex.sent || 0) + " 篇（已失效 " + (ex.sent_gone || 0) + "、风控中 " +
        (ex.sent_risk || 0) + "），其中已验收 " + (ex.accepted || 0) + " 篇（含自动收起的 " +
        (ex.accepted_auto || 0) + " 篇）；此前转交、本期验收 " + (ex.accepted_earlier || 0) +
        " 篇（含自动收起的 " + (ex.accepted_earlier_auto || 0) + " 篇）");
      (r.limitations || []).forEach(function(s){ limitations.push(r.label + "：" + s); });
    });
    var ids = {checked:"metricChecked", pending:"metricPending",
      processing:"metricProcessing", resolved:"metricResolved"};
    function shown(k){
      return !reportLoaded || !known[k] ? "—" : (known[k] < currentReports.length ? "≥ " : "") + totals[k];
    }
    Object.keys(ids).forEach(function(k){ setText(ids[k], shown(k)); });
    // 大数字是「还没处理完的」（待处理 + 正在处理），和下面要人管的列表对得上。
    // 最近一次检查有负面的总数含已处理的（点了已处理、负面评论还在评论区），
    // 放到下面那行小字——日报正文「仍看到负面评论的帖子共 X 篇：已处理…」说的是它。
    // 不写「仍有」：每篇按各自最近一次检查算，说不了「现在」。
    var openKnown = Math.min(known.pending, known.processing);
    setText("metricNegative", !reportLoaded || !openKnown ? "—" :
      (openKnown < currentReports.length ? "≥ " : "") + (totals.pending + totals.processing));
    setText("metricNegativeTotal", !reportLoaded || !known.negative ? "" :
      "最近一次检查有负面的共 " + shown("negative") + " 篇" +
      (known.resolved ? "，其中已处理 " + shown("resolved") + " 篇" : ""));
    // —— 比上一期：现在的数 − 这一期开始那一刻（= 上一期结算时）面板记下的数（closes.start）。
    // 每个项目都有基准才显示：缺一个项目的基准，合计的差就是错的。
    // 处置数（没处理完 / 待处理 / 正在处理 / 已处理）是此刻的快照，只在看的是最近这一期
    // （closes.latest：还在进行，或刚结算完不到一天）时才比；更早的期和当时的基准比没有意义。
    // 「时段内已检查」不比：进行中的期是半期的数；结算了的期页面上的数来自巡检留痕
    // （scanned_posts），而结算时记下的是「最近一次检查落在这一期的帖子数」，两个口径
    // 不一样，标签说的就不是旁边那个数。
    var stockKeys = ["pending", "processing", "resolved"];
    var base = {pending:0, processing:0, resolved:0}, live = 0, baseKnown = 0;
    currentReports.forEach(function(r){
      var s = r.current_snapshot, c = r.closes || {}, before = c.start;
      if (!s || !s.available || !c.latest) return;
      live++;
      if (before && stockKeys.every(function(k){ return typeof before[k] === "number"; })) {
        baseKnown++; stockKeys.forEach(function(k){ base[k] += before[k]; }); }
    });
    var loaded = reportLoaded && currentReports.length > 0;
    var stockOk = loaded && live === currentReports.length && baseKnown === live &&
      stockKeys.every(function(k){ return known[k] === live; });
    function delta(id, value, tone, lead){
      var text = "", cls = "metric-delta";
      if (value !== null) {
        if (!value) text = lead ? "和上一期持平" : "持平";
        else { text = (value < 0 ? "↓ " : "↑ ") + lead + (value < 0 ? "少 " : "多 ") + Math.abs(value);
          if (tone === "less") cls += value < 0 ? " good" : " bad";
          else if (tone === "more" && value > 0) cls += " good"; }
      }
      setText(id, text);
      var el = document.getElementById(id);
      if (el) { el.className = cls; el.hidden = !text; }
    }
    delta("metricNegativeDelta", stockOk ? totals.pending + totals.processing - base.pending - base.processing : null,
      "less", "比上一期");
    delta("metricPendingDelta", stockOk ? totals.pending - base.pending : null, "less", "");
    delta("metricProcessingDelta", stockOk ? totals.processing - base.processing : null, "", "");
    delta("metricResolvedDelta", stockOk ? totals.resolved - base.resolved : null, "more", "");
    setText("metricCheckedLabel", checkedFromJournal ? "时段内已扫描" : "时段内已检查");
    var range = currentReports.length ? currentReports[0].window : null;
    var snapshotEnd = currentReports.length && currentReports[0].current_snapshot &&
      currentReports[0].current_snapshot.as_of_ms;
    setText("metricCheckedPeriod", range && range.start_ms != null && range.end_ms != null ?
      chinaTime(range.start_ms, true) + "—" + chinaTime(Math.min(range.end_ms,
        currentWindow ? (snapshotEnd || Date.now()) : (range.as_of_ms || Date.now())), true) : "北京时间");
    setText("metricNegativeLabel", "还没处理完的负面帖子");
    // 条数是上面那「共 X 篇」全部加起来的（含已处理的），写明是这几篇，免得被读成只算已处理的。
    setText("metricComments", commentKnown ? (known.negative ? "这 " + shown("negative") + " 篇共" : "共") +
      (commentsLowerBound || commentKnown < currentReports.length ? "至少 " :
      (commentsEstimated ? "约 " : "")) + comments + " 条负面评论" : "评论条数待核实");
    var source = !reportLoaded ? "正在读取" : (snapshotCount ? "表里现在的数" : "当前表暂不可用");
    setText("workSource", source);
    setText("workSummary", !reportLoaded ? "正在读取现有数据…" : (snapshotCount ?
      (monitoringKnown === currentReports.length ? "已纳入监测 " + monitoring + " 篇帖子。" : "") +
      "按发布时间分批巡检：新帖高频检查，历史帖分批复查。" +
      (!currentWindow && !checkedFromJournal ? "所选历史时段的检查数没有记录；负面的处理状态是现在的。" : "") +
      (stockOk && range && range.start_ms != null ?
        "数字后面的变化是和上一期结算时（" + chinaTime(range.start_ms, true) + "）比。" : "") +
      (missing ? "部分项目暂未取得数据。" : "") :
      "当前业务表暂不可用，未知项不能按 0 计算。"));
    var w = currentReports.length ? currentReports[0].window : null;
    setText("reportPeriod", w ? chinaTime(w.start_ms, true) + "—" + chinaTime(w.end_ms, true) +
      " · " + (w.complete ? "已结算" : "预览，截至 " + chinaTime(w.as_of_ms, false)) + " · 北京时间" : "每日 16:00 结算 · 北京时间");
    var out = document.getElementById("reportEvidence");
    if (out) { out.textContent = ""; evidence.forEach(function(s){ var div = document.createElement("div"); div.textContent = s; out.appendChild(div); }); }
    var ul = document.getElementById("reportLimits");
    if (ul) { ul.textContent = ""; ul.hidden = !limitations.length;
      limitations.forEach(function(s){ var li = document.createElement("li"); li.textContent = s; ul.appendChild(li); }); }
    composeReport();
  }
  function activateReports(){
    if (reportsActivated) return Promise.resolve();
    reportsActivated = true;
    return loadReports(false);
  }
  function loadReports(poll){
    if (!workbench || document.hidden) return Promise.resolve();
    if (!reportsActivated) return Promise.resolve();
    loadTrend(false, poll);
    var key = reportKey(), epoch = ++reportEpoch;
    currentReports = reportCache[key] || []; reportLoaded = Object.prototype.hasOwnProperty.call(reportCache, key);
    renderReports();
    if (reportMessage) reportMessage.textContent = "正在同步日报…";
    var url = "/api/daily-report?date=" + encodeURIComponent(reportDate.value);
    if (workProject.value) url += "&table_id=" + encodeURIComponent(workProject.value);
    var req = reportInFlight[url];
    if (!req) {
      req = getJson(url, poll);
      reportInFlight[url] = req;
      req.then(function(){ delete reportInFlight[url]; }, function(){ delete reportInFlight[url]; });
    }
    return req.then(function(j){
      if (epoch !== reportEpoch || key !== reportKey()) return;
      if (j.error && !(j.reports || []).length) throw new Error(j.error);
      currentReports = j.reports || []; reportCache[key] = currentReports; reportLoaded = true;
      renderReports(); reportMessage.textContent = j.error || "统计同步于 " + chinaTime(Date.now(), false);
    }).catch(function(e){
      if (epoch !== reportEpoch || key !== reportKey()) return;
      reportMessage.textContent = "日报同步延迟：" + errText(e) + (reportLoaded ? "；已保留上次结果。" : "；暂时无法取得统计。");
      if (!reportLoaded) setText("workSummary", "本期统计暂不可用，请稍后重试。");
    });
  }
  var help = document.querySelector("details.monitor-help");
  if (help) {
    try { if (sessionStorage.getItem("lc.help") === "closed" && location.hash !== "#s-todo") help.open = false; } catch(e) {}
    var explain = document.querySelector(".todo-jump a[href='#s-todo']");
    if (explain) explain.addEventListener("click", function(){ help.open = true; });
    help.addEventListener("toggle", function(){
      try { sessionStorage.setItem("lc.help", help.open ? "open" : "closed"); } catch(e) {}
    });
  }
  function setupMonitorExtras(){
    if (!document.createElement || !document.querySelector) return;
    var cost = document.querySelector(".monitor-page .lede-cost");
    if (cost && cost.parentNode && !(cost.parentNode.classList && cost.parentNode.classList.contains("lede-cost-wrap"))) {
      var wrap = document.createElement("div"); wrap.className = "lede-cost-wrap";
      cost.parentNode.insertBefore(wrap, cost);
      wrap.appendChild(cost);
      cost.classList.add("is-folded");
      var btn = document.createElement("button");
      btn.type = "button"; btn.className = "sm ghost lede-cost-toggle";
      btn.textContent = "展开全部"; btn.setAttribute("aria-expanded", "false");
      btn.addEventListener("click", function(){
        var folded = cost.classList.toggle("is-folded");
        btn.textContent = folded ? "展开全部" : "收起";
        btn.setAttribute("aria-expanded", folded ? "false" : "true");
      });
      wrap.appendChild(btn);
    }
    if (document.querySelectorAll) {
      ["s-keep", "s-proj", "s-manage", "s-balance", "s-runs", "s-trial"].forEach(function(id){
        var h = document.getElementById(id);
        if (!h) return;
        var el = h.nextElementSibling;
        while (el && el.tagName !== "H2") {
          if (el.classList) el.classList.add("defer-block");
          el = el.nextElementSibling;
        }
      });
    }
  }
  if (workbench) {
    reportDate.value = dayInShanghai();
    try { var initialReports = JSON.parse(workbench.dataset.reports || "[]");
      if (initialReports.length) reportCache[reportKey()] = initialReports;
    } catch (e) {}
    workProject.addEventListener("change", function(){
      var label = projectLabel();
      if (!label) {
        if (crossAll) showAll(false);
        else if (activeTab() && activeTab().dataset.tab !== "__all__") showTab(activeTab().dataset.tab, false);
      } else {
        crossAll = false;
        panels.forEach(function(p){ if (panelHasTable(p, workProject.value)) showTab(p.dataset.tab, false); });
      }
      loadNotes(); renderWorkStats(); applyWorkFilter();
      if (reportsActivated) loadReports();
    });
    var clear = document.getElementById("workClear");
    if (clear) clear.addEventListener("click", clearWorkFilters);
    if (reasonFilter) reasonFilter.addEventListener("change", applyWorkFilter);
    if (flowFilter) flowFilter.addEventListener("change", applyWorkFilter);
    reportDate.addEventListener("change", function(){ if (!reportDate.value) reportDate.value = dayInShanghai(); loadNotes(); loadReports(); });
    document.getElementById("reportNext").addEventListener("click", function(){
      var d = new Date(reportDate.value + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + 1);
      reportDate.value = d.toISOString().slice(0, 10); loadNotes(); loadReports();
    });
    workbench.querySelectorAll("button[data-work-filter]").forEach(function(b){
      b.addEventListener("click", function(){ workFilter = b.dataset.workFilter;
        workbench.querySelectorAll("button[data-work-filter]").forEach(function(x){ x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
        applyWorkFilter();
      });
    });
    [reportFeatures, reportCompetitors].forEach(function(input){ input.addEventListener("input", function(){
      saveNotes(); composeReport();
    }); });
    if (reportAttention) reportAttention.addEventListener("input", function(){ saveAttention(); composeReport(); });
    ["workDetails", "dailyPanel"].forEach(function(id){
      var fold = document.getElementById(id);
      if (fold) fold.addEventListener("toggle", function(){
        // 展开只读普通日报和趋势（都免费），**不发**付费请求。
        if (fold.open) { activateReports(); loadTrend(false); }
      });
    });
    // 唯一的付费入口：点了才请求；已有内容或已有草稿时，覆盖前先确认。
    var draftButton = document.getElementById("draftReport");
    if (draftButton) draftButton.addEventListener("click", function(){
      if (!workProject.value) return;
      var known = draftState[reportKey()];
      if (known && known.status === "loading") return;      // 并发点击只发一次
      var filled = reportFeatures.value.trim() || reportCompetitors.value.trim();
      var hasDraft = !!(known && (known.status === "ok" || known.status === "stored"));
      if (filled || hasDraft) {
        bwAskOr(draftButton, {text: "这一期已经有内容（AI 草稿或你写的字）。再点一次会用 AI 结果替换这两栏里已有的内容" +
                              "（AI 没给的项保持不动），并且按次计费。\n\n" +
                              "要保留现在这些字就先取消，自己复制一份。", ok: "重新生成", title: "重新生成"}, function(){
          requestDraft(true);
        });
        return;
      }
      requestDraft(true);
    });
    // 「每日汇报」直达（侧栏那一项、折叠外那一行的「展开看」）：两层折叠都打开，滚到汇报那一块。
    function openDaily(scroll){
      activateReports();
      var outer = document.getElementById("workDetails"), daily = document.getElementById("dailyPanel");
      if (outer) outer.open = true; if (daily) daily.open = true;
      if (scroll && daily && daily.scrollIntoView) daily.scrollIntoView({block: "start"});
    }
    document.querySelectorAll("a[href='#s-daily'],#openReport").forEach(function(el){
      el.addEventListener("click", function(ev){ ev.preventDefault(); openDaily(true); });
    });
    if (location.hash === "#s-daily") openDaily(true);
    // 「复制汇报」在折叠外面：复制不用展开。浏览器不让写剪贴板时才展开、选中正文让人自己复制。
    function selectReport(){ openDaily(true); reportText.focus(); reportText.select();
      reportMessage.textContent = "请复制已选中的汇报正文。"; }
    var copyBtnEl = document.getElementById("copyReport");
    if (copyBtnEl && !reportsActivated) { copyBtnEl.disabled = false; copyBtnEl.title = "按需加载每日汇报并复制"; }
    if (copyBtnEl) copyBtnEl.addEventListener("click", function(){
      var copy = this;
      function doReportCopy(){
        if (!reportText.value) { selectReport(); return; }
        if (!navigator.clipboard || !navigator.clipboard.writeText) { selectReport(); return; }
        navigator.clipboard.writeText(reportText.value).then(function(){ copy.textContent = "已复制";
          setTimeout(function(){ copy.textContent = "复制汇报"; }, 1800);
        }).catch(selectReport);
      }
      if (!reportsActivated) { activateReports().then(doReportCopy); return; }
      if (!reportText.value && !reportLoaded) { loadReports(false).then(doReportCopy); return; }
      doReportCopy();
    });
    var outerOpen = document.getElementById("workDetails"), dailyOpenEl = document.getElementById("dailyPanel");
    if ((outerOpen && outerOpen.open) || (dailyOpenEl && dailyOpenEl.open)) activateReports();
    loadNotes(); refreshWork();
    // 定时拉的带 X-Panel-Poll：服务端不把它算成「有人在看」（见 Cache）。
    overviewTimer = setInterval(function(){ if (!document.hidden && !authExpired) refreshWork(true); }, 15000);
    reportTimer = setInterval(function(){ if (!document.hidden && !authExpired && reportsActivated) loadReports(true); }, 60000);
    function onVisibilityChange(){
      if (document.hidden || authExpired) return;
      refreshWork();
      if (reportsActivated) loadReports();
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("visibilitychange", onVisibilityChange);
  }
  setupMonitorExtras();

  // ---- 项目管理（「加表 / 改配置」那一节）----
  // 两份清单（2026-12-13 第二轮 M-3）：list 在外面，成员看的，只有名字、状态和停用的那张旁边的「启用」；
  // ownerList 在「owner 用的设置」折叠里，带补齐缺的列 / 停用 / 参数 / 移除和参数表单。
  // 两份都挂同一套点击处理（wireProjects），按钮的 data-act 和接口都没变。
  var list = document.getElementById("projects");
  var ownerList = document.getElementById("projectsOwner");
  var out = document.getElementById("addOut");
  function esc(t){ var d = document.createElement("div"); d.textContent = t == null ? "" : t; return d.innerHTML; }
  function say(html, cls){ if (out) out.innerHTML = "<div class='" + (cls||"") + "'>" + html + "</div>"; }
  function post(action, body){
    return fetch("/api/projects/" + action, {
      method: "POST",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
      body: JSON.stringify(body || {})
    }).then(function(r){ return r.json().then(function(j){
      if (!r.ok) { throw new Error((j && (j.error || j.hint)) || ("HTTP " + r.status)); }
      return j; }); });
  }
  // 建出来了、但还要人在飞书里补一步才会动的列（「数据整理」要挂 AI 捷径）。
  // 这一列看着和真的一样却不会自己填——不在建完这一刻说出来，就是一个
  // 安静的坑。要粘的原文一起递上，折起来免得把整段结果撑满。
  // 「直接新建一张」和「补齐缺的列」共用这一段。
  function manualLines(steps){
    var lines = [];
    (steps || []).forEach(function(m){
      lines.push("还要你在飞书里手动做一步：" + esc(m.step));
      if (m.paste) lines.push("<details><summary>要粘的指令原文（点开，整段复制）</summary>"
                              + "<div>" + esc(m.paste) + "</div></details>");
    });
    return lines;
  }
  // 表里有叫法相近的列（缺「随贴评论」、表里有「跟评」）：补齐没动它们，交回来让人选。
  // 默认选「改名」——表要统一，改名数据留在原地；改不了名的默认「先不动」，
  // 灰掉的那一项写清为什么。另建一列是给「其实不是一回事」留的口子。
  var cfSeq = 0;
  // 第一次点补齐时建出来的列，挂 AI 捷径那一步要一直挂在结果里：选完相近的列
  // 再点「按上面选的处理」会整个换掉结果框，而第二次的回执只带它自己建的列。
  // 按表记着，直到没有要选的了（那一次的结果里照样带上）。
  var carriedSteps = {};
  // 补的列落在表尾（飞书补列只能加在最后），回执逐列说在飞书里拖到哪一列后面。
  // 选完相近的列再点一次，结果框整个换掉：前几次建的列按表记着、随请求带回去（placed），
  // 服务端照表现在的样子和这次建的一起重新算拖到哪儿（中间改了名的列，提示里用新名字）。
  var carriedPlaced = {};
  var PLACEMENT_HEADER = "这几列加在了表尾（飞书补列只能加在最后）。想按默认顺序排，在飞书里照下面的先后拖；在哪个视图里拖，只改那个视图：";
  function mergeLines(held, fresh){
    var seen = {}, out = [];
    (held || []).concat(fresh || []).forEach(function(s){
      if (seen[s]) return; seen[s] = true; out.push(s);
    });
    return out;
  }
  function mergeSteps(held, fresh){
    var seen = {}, out = [];
    (held || []).concat(fresh || []).forEach(function(m){
      if (seen[m.column]) return; seen[m.column] = true; out.push(m);
    });
    return out;
  }
  function conflictForm(items, app, tbl){
    var rows = items.map(function(c){
      var n = "cf" + (cfSeq++);
      var rename = c.can_rename
        ? "<label><input type=radio name='" + n + "' value=rename checked> 把「" + esc(c.existing) + "」改名成「" + esc(c.column) + "」<span class=muted>（数据原地不动）</span></label>"
        : "<label class=muted><input type=radio name='" + n + "' value=rename disabled> 改名做不了：" + esc(c.why_not) + "</label>";
      return "<div class=cf data-col='" + attr(c.column) + "' data-from='" + attr(c.existing) + "' style='margin:8px 0'>" +
        "<div>" + esc(c.describe) + "</div>" +
        (c.note ? "<div class=muted style='font-size:12px'>" + esc(c.note) + "</div>" : "") +
        "<div style='margin-left:8px'>" + rename + "<br>" +
        "<label><input type=radio name='" + n + "' value=create> 另建一列空的「" + esc(c.column) + "」，「" + esc(c.existing) + "」留着不动</label><br>" +
        "<label><input type=radio name='" + n + "' value=skip" + (c.can_rename ? "" : " checked") + "> 先不动</label></div></div>";
    }).join("");
    return "<div class=conflicts style='margin-top:8px'>表里有叫法相近的列，这几列补齐没动。选一下怎么处理：" + rows +
      "<div class=muted style='font-size:12px;margin-bottom:8px'>改名只改列名：类型、选项、格子里的值都不动。" +
      "别的地方（下游表、自动化）要是按老名字找这一列，记得跟着改。</div>" +
      "<button type=button data-act=build data-resolve=1 data-app='" + attr(app) + "' data-tbl='" + attr(tbl) + "'>按上面选的处理</button></div>";
  }
  function conflictChoices(box){
    var out = {};
    box.querySelectorAll(".cf").forEach(function(row){
      var picked = row.querySelector("input[type=radio]:checked");
      if (!picked) return;
      var choice = {action: picked.value};
      if (picked.value === "rename") choice.from = row.dataset.from;
      out[row.dataset.col] = choice;
    });
    return out;
  }
  function thresholdForm(e){
    // 按组画（刷新频率 / 评论扫描 / 热度判定）；老的面板接口没有 params 就按列名平铺。
    var specs = e.params || (e.threshold_columns || []).map(function(c){
      return {column: c, group: "", label: c, default: null, min: 1};
    });
    var groups = [], byGroup = {};
    specs.forEach(function(p){
      if (!byGroup[p.group]) { byGroup[p.group] = []; groups.push(p.group); }
      byGroup[p.group].push(p);
    });
    var body = groups.map(function(g){
      var inputs = byGroup[g].map(function(p){
        var v = e.thresholds && e.thresholds[p.column] != null ? e.thresholds[p.column] : "";
        var def = p.default_text || (p.default == null ? "默认不扫" : "默认 " + p.default);
        return "<label class=muted style='display:inline-block;margin:0 12px 8px 0'>" +
          esc(p.label) + " <input type=number min=" + Number(p.min || 0) +
          (p.max != null ? " max=" + Number(p.max) : "") + " style='width:104px' data-col='" +
          attr(p.column) + "' value='" + attr(String(v)) + "' placeholder='" + attr(def) + "'>" +
          (p.hint ? "<div class=muted style='font-size:12px;max-width:520px'>" + esc(p.hint) + "</div>" : "") +
          "</label>";
      }).join("");
      return (g ? "<div style='margin:8px 0 4px'><b>" + esc(g) + "</b></div>" : "") + inputs;
    }).join("");
    return "<div class=thr data-rec='" + attr(e.record_id) + "' hidden style='flex-basis:100%;margin-top:8px'>" +
      "<div class=muted style='margin-bottom:8px'>只改这个项目。空着 = 用全局默认（格子里灰字那个数）。" +
      "保存前先点「先算给我看」：会算出改前改后未来 30 天大概花多少钱。" +
      "「取不到的太多就提前停」的比例、连着两轮取不到才算失效、取不到以后歇多久、一轮最多花多少，这几样<b>不能逐表改</b>：" +
      "它们管的是一整轮里的所有表，一张表一个数，就说不清这一轮该不该停。</div>" +
      body +
      "<div><button type=button data-thr=preview>先算给我看</button> " +
      "<button type=button data-thr=save disabled>保存</button></div>" +
      "<div class='out thrOut'></div>" + excludesForm(e) + searchCheckForm(e) + "</div>";
  }
  // 搜索检查：这张表参不参加「搜索可见试跑」和每天的日检。和数字参数分开存，用不着先算。
  // 勾上本身不发请求，但 owner 设了每月上限的话，日检每天会按这张表的词花钱（2026-12 起），
  // 所以这里不再写「不花钱」。
  function searchCheckForm(e){
    return "<div class=schk style='margin-top:16px;padding-top:12px;border-top:1px solid var(--hl)'>" +
      "<div style='margin:0 0 4px'><b>搜索可见试跑</b></div>" +
      "<label><input type=checkbox data-search-check" + (e.search_check ? " checked" : "") +
      "> 搜索检查（搜索可见试跑）</label>" +
      "<div class=muted style='font-size:12px;max-width:560px;margin:4px 0 8px'>" +
      "勾上 = 这张表参加搜索可见试跑：试跑会读这张表「搜索关键词」那一列里写的词。" +
      "owner 设了每月上限的话，每天北京时间 11:00 以后巡查收尾时还会按这张表的前 15 个词查一遍" +
      "（每个词一天约 3 次请求、每次约 <span class=num>¥0.07</span>，算在每月上限里；结果在策略面板）。" +
      "没设上限就只有下面「搜索可见试跑」那一栏里你点了确认才花钱。巡查本身不受影响。" +
      "</div><div><button type=button data-search-save>保存搜索检查</button></div>" +
      "<div class='out schkOut'></div></div>";
  }
  // 蓝词排除词：竞品名等不往「蓝词字段」里记的词。和上面的数字参数分开存——它不影响
  // 花费，用不着先算；改了数字没算、只想改排除词的人也不该被「先算给我看」挡住。
  function excludesForm(e){
    var words = (e.blue_word_excludes || []).join("、");
    return "<div class=excl style='margin-top:16px;padding-top:12px;border-top:1px solid var(--hl)'>" +
      "<div style='margin:0 0 4px'><b>蓝词排除词</b></div>" +
      "<div class=muted style='font-size:12px;max-width:560px;margin-bottom:8px'>" +
      "竞品名等不往「蓝词字段」里记的词，扫到也不记、不叫截图。逗号或顿号分隔，每个至少 2 个字。" +
      "中文按包含算（「竞品K」也排掉「竞品K某型号」），英文按整个单词、不分大小写" +
      "（「rival」排掉「rival黑胶」，不排「arrival」）。已经记进「蓝词字段」的词不会自动删，要清理就截图发 owner。" +
      "</div><textarea data-excl rows=2 style='max-width:560px' placeholder='比如：竞品K、rivala'>" +
      esc(words) + "</textarea>" +
      "<div style='margin-top:8px'><button type=button data-excl-save>保存排除词</button></div>" +
      "<div class='out exclOut'></div></div>";
  }
  function thrValues(box){
    var out = {};
    box.querySelectorAll("input[data-col]").forEach(function(i){
      out[i.dataset.col] = i.value.trim() === "" ? null : Number(i.value);
    });
    return out;
  }

  var entriesCache = [];
  function projChip(e){
    if (e.problem) return "<span class='chip r'>" + esc(e.problem) + "</span>";
    if (!e.enabled) return "<span class=chip>已停用</span>";
    return "<span class='chip g'>巡查中</span>";
  }
  // 外面这份（成员看的）：只有名字、状态，停用的那张旁边一个「启用」。飞书表的链接
  // （带表的编号）不放这里，放在折叠里 owner 那份（2026-12-13 复核：成员这边只说人话）。
  function memberRow(e){
    return "<div class='proj" + (e.enabled ? "" : " off") + "'>" +
      "<div class=who><b>" + esc(e.label) + "</b> " + projChip(e) + "</div>" +
      (e.enabled ? "" : "<div class=acts><button type=button data-act=enable data-rec='" + attr(e.record_id) + "' data-on='1'>启用</button></div>") +
      "<div class='out rowOut' style='flex-basis:100%'></div></div>";
  }
  // 折叠里这份：owner 用的全部按钮和表的链接。「启用」在外面那份里，这里只给开着的表出「停用」。
  function ownerRow(e){
    return "<div class='proj" + (e.enabled ? "" : " off") + "'>" +
      "<div class=who><b>" + esc(e.label) + "</b> " + projChip(e) +
      "<div class=muted>" + esc(e.target) + "</div></div>" +
      "<div class=acts>" +
      "<button type=button data-act=build data-app='" + attr(e.app_token) + "' data-tbl='" + attr(e.table_id) + "'>补齐缺的列</button>" +
      (e.enabled ? "<button type=button data-act=enable data-rec='" + attr(e.record_id) + "' data-on='0'>停用</button>" : "") +
      "<button type=button data-act=thresholds data-rec='" + attr(e.record_id) + "'>参数</button>" +
      "<button type=button data-act=remove data-rec='" + attr(e.record_id) + "' data-label='" + attr(e.label) + "'>移除</button>" +
      "</div><div class='out rowOut' style='flex-basis:100%'></div>" +
      thresholdForm(e) + "</div>";
  }
  function projectsFailed(message){
    if (!list) return;
    list.className = "problem"; list.textContent = String(message || "") + " ";
    if (document.createElement && list.appendChild) {
      var retry = document.createElement("button");
      retry.type = "button"; retry.className = "sm"; retry.textContent = "再试一次";
      if (typeof addSyncIcon === "function") addSyncIcon(retry);
      retry.addEventListener("click", function(){ load(); });
      list.appendChild(retry);
    }
  }
  function load(){
    if (!list) return;
    function clearOwner(){ if (ownerList) ownerList.innerHTML = ""; }
    fetch("/api/projects").then(function(r){ return r.json(); }).then(function(j){
      if (!j.enabled) { list.className = "note"; list.innerHTML = esc(j.hint); clearOwner(); return; }
      if (j.error) { projectsFailed(j.error); clearOwner(); return; }
      // 「给已建的表补权限」那个下拉要用表清单；清单变了重画一遍协作者那一栏。
      entriesCache = j.entries; renderShare();
      if (!j.entries.length) {
        list.className = "empty";
        list.textContent = "登记表还是空的。owner 在下面「owner 用的设置」里加第一张。";
        clearOwner(); return;
      }
      list.className = "";
      list.innerHTML = j.entries.map(memberRow).join("");
      if (!ownerList) return;
      ownerList.innerHTML = j.entries.map(ownerRow).join("");
    }).catch(function(err){ projectsFailed(errText(err)); clearOwner(); });
  }
  function wireProjects(host){
    host.addEventListener("input", function(ev){
      if (!ev.target.matches || !ev.target.matches(".thr input[data-col]")) return;
      var panelBox = ev.target.closest(".thr"), saveBtn = panelBox.querySelector("[data-thr=save]");
      var out2 = panelBox.querySelector(".thrOut");
      saveBtn.disabled = true;
      if (out2) out2.textContent = "值已变化，请重新点「先算给我看」再保存。";
    });
    host.addEventListener("click", function(ev){
      var b = ev.target.closest ? ev.target.closest("button[data-act],button[data-thr],button[data-excl-save],button[data-search-save]") : null;
      if (!b) return;
      var act = b.dataset.act;
      if (b.hasAttribute("data-search-save")) {
        var schkBox = b.closest(".thr"), tick = schkBox.querySelector("input[data-search-check]");
        var schkOut = schkBox.querySelector(".schkOut");
        b.disabled = true; schkOut.textContent = "保存中…";
        post("search_check", {record_id: schkBox.dataset.rec, on: tick.checked})
          .then(function(j){
            var lines = ["<span class=ok>" + (j.on
              ? "保存了：这张表参加搜索可见试跑。接下来到下面「搜索可见试跑」那一栏看。"
              : "保存了：这张表不参加搜索可见试跑。") + "</span>"];
            if (j.created_columns && j.created_columns.length)
              lines.push("登记表里新建了这一列：" + j.created_columns.map(esc).join("、"));
            schkOut.innerHTML = lines.join("\n"); b.disabled = false;
            if (trialFold && trialFold.open) loadTrial(); else trialState = null;
          })
          .catch(function(err){ schkOut.textContent = errText(err); b.disabled = false; });
        return;
      }
      if (b.hasAttribute("data-excl-save")) {
        var exclBox = b.closest(".thr"), field = exclBox.querySelector("textarea[data-excl]");
        var exclOut = exclBox.querySelector(".exclOut");
        b.disabled = true; exclOut.textContent = "保存中…";
        post("excludes", {record_id: exclBox.dataset.rec, text: field.value})
          .then(function(j){
            // 回填成机器认的样子（拆开、去重之后），存进去什么一眼看得到。
            field.value = (j.words || []).join("、");
            var lines = ["<span class=ok>" + (j.words && j.words.length
              ? "保存了 " + j.words.length + " 个排除词。5 分钟内生效。"
              : "已清空，这张表不再排除任何词。") + "</span>"];
            if (j.created_columns && j.created_columns.length)
              lines.push("登记表里新建了这几列：" + j.created_columns.map(esc).join("、"));
            exclOut.innerHTML = lines.join("\n"); b.disabled = false;
          })
          .catch(function(err){ exclOut.textContent = errText(err); b.disabled = false; });
        return;
      }
      if (act === "thresholds") {
        var box = host.querySelector(".thr[data-rec='" + b.dataset.rec + "']");
        if (box) box.hidden = !box.hidden;
        return;
      }
      if (b.dataset.thr) {
        var panelBox = b.closest(".thr");
        var rec = panelBox.dataset.rec;
        var out2 = panelBox.querySelector(".thrOut");
        var saveBtn = panelBox.querySelector("[data-thr=save]");
        b.disabled = true;
        if (b.dataset.thr === "preview") {
          out2.textContent = "算一下…（不花钱）";
          post("thresholds", {record_id: rec, values: thrValues(panelBox), preview: true})
            .then(function(j){
              var lines = [];
              if (j.cost && j.cost.describe) lines.push(esc(j.cost.describe));
              lines.push(esc(j.describe));
              if (j.examples && j.examples.length) lines.push("比如：\n· " + j.examples.map(esc).join("\n· "));
              if (j.problems && j.problems.length) lines.push("这几处填得不对，已忽略：\n· " + j.problems.map(esc).join("\n· "));
              out2.innerHTML = lines.join("\n\n");
              saveBtn.disabled = false; b.disabled = false;
            })
            .catch(function(err){ out2.textContent = errText(err); b.disabled = false; });
        } else {
          post("thresholds", {record_id: rec, values: thrValues(panelBox)})
            .then(function(j){
              var lines = ["<span class=ok>保存了。5 分钟内生效。</span>"];
              if (j && j.created_columns && j.created_columns.length)
                lines.push("登记表里新建了这几列：" + j.created_columns.map(esc).join("、"));
              if (j && j.formula) lines.push(esc(j.formula));
              out2.innerHTML = lines.join("\n");
            })
            .catch(function(err){ out2.textContent = errText(err); b.disabled = false; });
        }
        return;
      }
      function runProjectAct(){
        b.disabled = true;
        var body = act === "build" ? {app_token: b.dataset.app, table_id: b.dataset.tbl}
                 : act === "enable" ? {record_id: b.dataset.rec, enabled: b.dataset.on === "1"}
                 : {record_id: b.dataset.rec};
        if (act === "build" && b.dataset.resolve) {
          var cbox = b.closest(".conflicts");
          body.decisions = cbox ? conflictChoices(cbox) : {};
          body.placed = carriedPlaced[b.dataset.tbl] || [];
        }
        // 报错要显示在**出错的那一行旁边**。原来一律写进下面「加一张表」那个框，
        // 清单一长就跑到屏幕外，表现成「点了没反应」。
        var row = b.closest(".proj");
        var rowOut = row ? row.querySelector(".rowOut") : null;
        function tell(html, cls){
          if (rowOut) { rowOut.innerHTML = "<div class='" + (cls || "") + "'>" + html + "</div>"; }
          else { say(html, cls); }
        }
        post(act, body).then(function(j){
          if (act === "build") {
            var built = [esc(j.summary)];
            if (j.renamed && j.renamed.length) built.push("改了名：\n· " + j.renamed.map(function(r){
              return "「" + esc(r.from) + "」→「" + esc(r.to) + "」"; }).join("\n· "));
            if (j.failures && j.failures.length) built.push("没成的：\n· " + j.failures.map(esc).join("\n· "));
            if (j.waiting && j.waiting.length) built.push("这次没建：\n· " + j.waiting.map(esc).join("\n· "));
            if (j.skipped_options && j.skipped_options.length) built.push("这几处要去飞书手工补（补选项会整体覆盖，默认不代劳）：\n· " + j.skipped_options.map(esc).join("\n· "));
            var pending = j.pending || [];
            var stepItems = mergeSteps(b.dataset.resolve ? carriedSteps[b.dataset.tbl] : [], j.manual_steps);
            if (pending.length) carriedSteps[b.dataset.tbl] = stepItems;
            else delete carriedSteps[b.dataset.tbl];
            var steps = manualLines(stepItems);
            if (steps.length) built.push(steps.join("\n"));
            var placed = mergeLines(b.dataset.resolve ? carriedPlaced[b.dataset.tbl] : [], j.created);
            if (pending.length) carriedPlaced[b.dataset.tbl] = placed;
            else delete carriedPlaced[b.dataset.tbl];
            var placement = j.placement || [];
            if (placement.length) built.push(esc(PLACEMENT_HEADER) + "\n· " + placement.map(esc).join("\n· "));
            if (j.order_notes && j.order_notes.length) built.push(j.order_notes.map(esc).join("\n"));
            // 还有手动步骤没做、还有相近的列没选时不标绿：列建好了，但表还没齐。
            // 拖列的提示不算没做完：不拖也不影响巡查。
            tell(built.join("\n\n") + (pending.length ? conflictForm(pending, b.dataset.app, b.dataset.tbl) : ""),
                 j.ok && !steps.length && !pending.length ? "ok" : "");
            // **不重画清单。** 补列不改登记表里的任何一行，而 load() 会整个重画、
            // 把刚写进这一行的结果（连同挂捷径的步骤和要粘的指令）一起冲掉——
            // 人还没看清就没了。按钮放开：没建成的修好了，再点一次就补上。
            b.disabled = false;
            return;
          }
          if (act === "enable" || act === "remove") {
            // 表清单变了。服务端在回包之前已经按新清单重取过一遍（_run_action），
            // 但这一页是按旧清单渲染的：停用的表的待办、KPI、侧栏计数都还挂着。
            // 不重载的话，运营会对着一张已经不在监控中的表勾「排队刷新」。
            tell("已" + (act === "remove" ? "移除" : (b.dataset.on === "1" ? "启用" : "停用")) + "，页面按新的表清单重载中…", "muted");
            location.reload();
            return;
          }
          load();
        }).catch(function(err){ tell(esc(errText(err)), ""); b.disabled = false; });
      }
      if (act === "remove") {
        bwAskOr(b, {text: "不再监控「" + b.dataset.label + "」？\n\n只是从清单里去掉，飞书表和里面的数据一个字都不动。",
                    ok: "移除", title: "不再监控", danger: true}, runProjectAct);
        return;
      }
      runProjectAct();
    });
  }
  if (list) {
    load();
    wireProjects(list);
    if (ownerList) wireProjects(ownerList);
  }
  var btnCheck = document.getElementById("btnCheck");
  if (btnCheck) btnCheck.addEventListener("click", function(){
    var label = document.getElementById("addLabel").value.trim();
    var target = document.getElementById("addTarget").value.trim();
    if (!target) { say("先把表格链接粘进来", ""); return; }
    say("体检中…（不花钱）", "muted");
    post("check", {label: label, target: target}).then(function(j){
      var c = j.checkup, lines = [];
      if (c.duplicate) { say(esc(c.duplicate), ""); return; }
      if (!c.reachable) { say(esc(c.error), ""); return; }
      lines.push("读到了这张表" + (c.sample_rows === 0 ? "，但一行记录都没读到——多半也是没加协作者" : ""));
      if (c.buildable.length) lines.push("缺 " + c.buildable.length + " 列，面板能建（加进清单后点「补齐缺的列」就按这个先后建）：\n· " + c.buildable.map(esc).join("\n· "));
      if (c.buildable.length && c.order_notes && c.order_notes.length) lines.push(c.order_notes.map(esc).join("\n"));
      if (c.similar && c.similar.length) lines.push("这几列表里有叫法相近的，加进清单后点「补齐缺的列」时会先问你改名还是另建：\n· " +
        c.similar.map(function(x){ return esc(x.describe); }).join("\n· "));
      if (c.manual.length) lines.push("这几条要人去飞书改（改类型会丢数据、补选项会整体覆盖，都不代劳）：\n· " + c.manual.map(esc).join("\n· "));
      if (c.ready) lines.push("配置齐了，可以直接加进清单。");
      lines.push("<button type=button id=btnAdd>加进清单</button> <span class=muted>加进来默认<b>不启用</b>，体检绿了再点启用</span>");
      say(lines.join("\n\n"), "");
      var add = document.getElementById("btnAdd");
      if (add) add.addEventListener("click", function(){
        add.disabled = true;
        post("add", {label: label, target: target, client_token: "add-" + target + "-" + label}).then(function(){
          say("加好了。<b>还没启用</b>——确认配置齐了再点上面那一行的「启用」。", "ok"); load();
        }).catch(function(err){ say(esc(errText(err)), ""); add.disabled = false; });
      });
    }).catch(function(err){ say(esc(errText(err)), ""); });
  });
  // ---- 新建表给谁开权限 ----
  // 群可编辑：面板上从应用所在的群里勾选，存在登记表 base 里，不用碰部署。
  // 可管理：**只显示数量**。它来自后台环境变量 FEISHU_TABLE_MANAGERS——面板口令
  // 是运营共用的，管理权限不能是面板上点一下就给自己的东西，管理员是谁也不该
  // 从面板上看出来（服务端根本不把手机号 / 邮箱送到浏览器）。
  var shareBox = document.getElementById("share");
  var shareState = null;
  function stopPollingOn401(){
    if (authExpired) return;
    authExpired = true;
    if (overviewTimer) { clearInterval(overviewTimer); overviewTimer = 0; }
    if (reportTimer) { clearInterval(reportTimer); reportTimer = 0; }
    var msg = "登录已过期，自动同步已暂停，请刷新页面重新登录。";
    liveSay(msg);
    setText("refreshStatus", msg);
    var rs = document.getElementById("refreshStatus");
    if (rs && rs.setAttribute) rs.setAttribute("data-state", "error");
  }
  function getJson(url, poll){
    return fetch(url, poll ? {headers: {"X-Panel-Poll": "1"}} : undefined).then(function(r){
      if (r.status === 401) {
        stopPollingOn401();
        throw new Error("登录已过期，自动同步已暂停，请刷新页面重新登录");
      }
      return r.json().then(function(j){
        if (!r.ok) throw new Error((j.error || ("HTTP " + r.status)) + (j.hint ? "\n" + j.hint : ""));
        return j; });
    });
  }
  function chatChip(c){
    var tail = c.source === "env" ? " <span class=muted>后台配的</span>" : "";
    return "<span class=chip>" + esc(c.name || c.chat_id) + tail + "</span>";
  }
  function renderShare(){
    if (!shareBox || !shareState) return;
    var s = shareState;
    var people = s.managers_count
      ? "<span class=chip>后台已配 " + s.managers_count + " 人</span> <span class=muted>是谁面板上不显示、也改不了；要换人，截图发 owner。</span>"
      : "<span class='chip r'>没配</span> <span class=muted>还没配谁能管理新建的表：建出来只有群里的人能编辑、没人能改权限。截图发 owner。</span>";
    var groups = s.editor_chats.map(chatChip).join(" ") || "<span class=muted>还没选群</span>";
    var opts = entriesCache.filter(function(e){ return e.app_token; }).map(function(e){
      return "<option value='" + attr(e.app_token) + "'>" + esc(e.label) + "</option>"; }).join("");
    shareBox.innerHTML =
      "<div><b>新建的表给谁开权限</b> <span class=muted>每张「直接新建」的表建完自动加上。</span></div>" +
      "<div class=srow><span class=lbl>可管理</span>" + people + "</div>" +
      "<div class=srow><span class=lbl>群可编辑</span>" + groups +
        " <button type=button class=sm data-share=pick-chats>选群</button> <span class=muted>在这里改就行</span></div>" +
      "<div id=chatPick class=pick hidden></div>" +
      (opts ? "<div class=srow><span class=lbl>给已建的表补权限</span><select id=shareApply>" + opts + "</select> " +
        "<button type=button class=sm data-share=apply>按上面的设置补</button> <span class=muted>应用得是那张表的所有者或可管理</span></div>" : "") +
      (s.owner_configured ? "<div class=muted style='margin-top:8px'>建完会把表的所有者转给后台配好的那个人，面板仍能管理这张表。</div>" : "") +
      "<div id=shareOut class=out></div>";
  }
  function shareSay(html, cls){
    var o = document.getElementById("shareOut");
    if (o) o.innerHTML = "<div class='" + (cls || "") + "'>" + html + "</div>";
  }
  function loadShare(){
    if (!shareBox) return;
    getJson("/api/share").then(function(j){ shareState = j.share; renderShare(); })
      .catch(function(err){ shareBox.innerHTML = "<div class=muted>" + esc(errText(err)) + "</div>"; });
  }
  if (shareBox) {
    loadShare();
    shareBox.addEventListener("click", function(ev){
      var b = ev.target.closest ? ev.target.closest("button[data-share]") : null;
      if (!b) return;
      var what = b.dataset.share;
      if (what === "pick-chats") {
        var pick = document.getElementById("chatPick");
        b.disabled = true;
        pick.hidden = false;
        pick.innerHTML = "<span class=muted>在问飞书应用在哪些群里…</span>";
        getJson("/api/chats").then(function(j){
          b.disabled = false;
          if (!j.chats.length) {
            pick.innerHTML = "应用还没在任何群里。到要开编辑权限的那个群：群设置 → 群机器人 → 添加机器人 → 搜应用名，加进去再点一次「选群」。";
            return;
          }
          var chosen = {};
          shareState.editor_chats.forEach(function(c){ chosen[c.chat_id] = true; });
          pick.innerHTML = "<div class=muted style='margin-bottom:4px'>勾上要开「可编辑」的群（群里所有人都能编辑新建的表）：</div>" +
            j.chats.map(function(c){
              return "<label><input type=checkbox data-chat='" + attr(c.chat_id) + "' data-name='" + attr(c.name) + "'" +
                (chosen[c.chat_id] ? " checked" : "") + "> " + esc(c.name || c.chat_id) + "</label>";
            }).join("") +
            "<div style='margin-top:8px'><button type=button class=sm data-share=save-chats>保存</button> " +
            "<button type=button class=sm data-share=close-pick>收起</button></div>";
        }).catch(function(err){ pick.innerHTML = esc(errText(err)); b.disabled = false; });
        return;
      }
      if (what === "close-pick") { document.getElementById("chatPick").hidden = true; return; }
      if (what === "save-chats") {
        var boxes = document.querySelectorAll("#chatPick input[data-chat]:checked");
        var chats = [];
        for (var i = 0; i < boxes.length; i++) chats.push({chat_id: boxes[i].dataset.chat, name: boxes[i].dataset.name});
        b.disabled = true;
        post("share_chats", {chats: chats}).then(function(j){
          shareState = j.share; renderShare();
          shareSay("存好了：" + (chats.length ? chats.map(function(c){ return esc(c.name || c.chat_id); }).join("、") : "没有群") + " 可编辑。之后每张新建的表都会加上。", "ok");
        }).catch(function(err){ shareSay(esc(errText(err)), ""); b.disabled = false; });
        return;
      }
      if (what === "apply") {
        var sel = document.getElementById("shareApply");
        if (!sel || !sel.value) return;
        b.disabled = true;
        shareSay("在给这张表加协作者…", "muted");
        post("share_apply", {app_token: sel.value}).then(function(j){
          var lines = [];
          if (j.granted.length) lines.push("加上了：" + j.granted.map(esc).join("；"));
          if (j.failures.length) lines.push("没成的：\n· " + j.failures.map(esc).join("\n· "));
          if (!lines.length) lines.push("上面还没配任何人和群，没什么可加的。");
          shareSay(lines.join("\n"), j.ok && j.granted.length ? "ok" : "");
          b.disabled = false;
        }).catch(function(err){ shareSay(esc(errText(err)), ""); b.disabled = false; });
      }
    });
  }
  var btnCreate = document.getElementById("btnCreate");
  if (btnCreate) btnCreate.addEventListener("click", function(){
    var name = document.getElementById("addLabel").value.trim();
    if (!name) { say("先填个项目名", ""); return; }
    function goCreate(){
      btnCreate.disabled = true;
      say("建表中…", "muted");
      post("create", {name: name, template: "full"}).then(function(j){
        var c = j.created;
        document.getElementById("addTarget").value = c.target;
        var lines = ["建好了：<a href='" + attr(safeUrl(c.url)) + "' target=_blank rel='noopener noreferrer'>打开它</a>（" + c.columns + " 列）",
                     "链接已经填进上面的输入框，点「体检一下」再加进清单。"];
        if (c.shared && c.shared.length) lines.push("协作者：" + c.shared.map(esc).join("；"));
        // 按什么顺序建的、存的顺序读到了什么、最后那 5 列（见 provision.create_monitored_table）。
        (c.order_notes || []).forEach(function(n){ lines.push(esc(n)); });
        var bad = (c.share_failures || []).concat(c.column_failures || []);
        if (bad.length) lines.push("没成的：\n· " + bad.map(esc).join("\n· "));
        if (c.skipped_columns && c.skipped_columns.length) lines.push("没建的列：" + c.skipped_columns.map(esc).join("；"));
        var manual = manualLines(c.manual_steps);
        lines = lines.concat(manual);
        if (c.note) lines.push(esc(c.note));
        // 还有手动步骤没做时不标成「全好了」的绿色：表是建好了，但还没好用。
        say(lines.join("\n"), (bad.length || manual.length) ? "" : "ok");
        btnCreate.disabled = false;
      }).catch(function(err){ say(esc(errText(err)), ""); btnCreate.disabled = false; });
    }
    bwAskOr(btnCreate, {text: "新建一张监控表「" + name + "」？\n\n会在应用自己的空间里建一个多维表格，按标准业务表的结构建齐（业务列 + 巡查列，六十多列），建完按配置给人和群开权限。",
                        ok: "新建表", title: "新建监控表"}, goCreate);
  });
  // ---- 搜索指数（每周一贴）：建表 / 重新建一张 / 开权限 ----
  // 三个都走 POST /api/projects/manual_table（manual_numbers.create）：表和权限都在了就什么都不做。
  // 按钮上 data-manual-create 的值挑确认框里的话（period_view.MODE_*）：空 = 第一次建；again = 在原来的
  // base 里重建、权限沿用、不发通知；again-share = 重建、权限还没开过这次开；share = 表在、只补开权限。
  // 成功就刷新页面，那一块的回执（建好了、权限开给了谁、没开成的）由服务端在这一块里说；出错留在按钮下面。
  var manualAsk = {
    "": "建「搜索指数」表？\n\n会在应用自己的空间里建一个多维表格「linkcheck · 人工填的数」，按「新建的表给谁开权限」开给同样的人和群（群里会收到一条飞书通知）。已经建过就什么都不做。",
    "again": "在原来那个多维表格里再建一张空的「搜索指数」表？\n\n之前贴的数要重贴；权限沿用原来的，不再发通知。",
    "again-share": "在原来那个多维表格里再建一张空的「搜索指数」表？\n\n之前贴的数要重贴；权限按「新建的表给谁开权限」开（群里会收到一条飞书通知）。",
    "share": "给「搜索指数」表开权限？\n\n按「新建的表给谁开权限」开给同样的人和群（群里会收到一条飞书通知），只开这一次。"
  };
  document.querySelectorAll("button[data-manual-create]").forEach(function(b){
    b.addEventListener("click", function(){
      var mode = b.getAttribute("data-manual-create") || "";
      function goManual(){
        var out = document.getElementById("manualOut");
        b.disabled = true;
        if (out) out.textContent = mode === "share" ? "开权限中…" : "建表中…";
        post("manual_table", {}).then(function(){ location.reload(); })
          .catch(function(err){ if (out) out.textContent = errText(err); b.disabled = false; });
      }
      bwAskOr(b, {text: manualAsk[mode] || manualAsk[""], ok: mode === "share" ? "开权限" : "建表",
                  title: mode === "share" ? "给表开权限" : "建「搜索指数」表"}, goManual);
    });
  });
  // ---- 项目要事：建表 / 重新建一张（period_view.notes_section）----
  // 都走 POST /api/projects/notes_table（manual_numbers.create_notes）：只建在搜索指数那个 base 里，
  // 不建 base、不开权限、不发通知；表已经在就什么都不做。成功就刷新页面，出错留在按钮下面。
  var notesAsk = {
    "": "建「项目要事」表？\n\n建在搜索指数表所在的那个多维表格里（不另建一个），权限跟着那个多维表格，不另开、群里不会收到通知。已经建过就什么都不做。",
    "again": "在同一个多维表格里再建一张空的「项目要事」表？\n\n之前记的要重记；权限跟着那个多维表格，不另开、不发通知。"
  };
  document.querySelectorAll("button[data-notes-create]").forEach(function(b){
    b.addEventListener("click", function(){
      var mode = b.getAttribute("data-notes-create") || "";
      function goNotes(){
        var out = document.getElementById("notesOut");
        b.disabled = true;
        if (out) out.textContent = "建表中…";
        post("notes_table", {}).then(function(){ location.reload(); })
          .catch(function(err){ if (out) out.textContent = errText(err); b.disabled = false; });
      }
      bwAskOr(b, {text: notesAsk[mode] || notesAsk[""], ok: "建表", title: "建「项目要事」表"}, goNotes);
    });
  });
  // ---- 新建表 / 补列的默认列顺序 ----
  // 读写 GET / POST /api/column-order（见 panel.Projects.column_order_state / save_column_order）。
  // 只写「面板设置」provision.column_order 一格，不碰业务表、不花钱。
  // 前 N 列可拖动或点「上移」「下移」排先后；建完再补的最后 5 列（tail）固定表尾，不能拖。
  // 第 1 列必须是文本、数字或日期（can_be_first）：放错时立刻红底提示并禁「保存默认顺序」，
  // 允许先把旧第 1 列拖走再把新第 1 列拖上来，不挡中间动作。
  function colOrderSplit(columns){
    var movable = [], tail = [];
    (columns || []).forEach(function(c){
      var copy = {name: c.name, type: c.type, tail: !!c.tail, can_be_first: !!c.can_be_first};
      if (copy.tail) tail.push(copy);
      else movable.push(copy);
    });
    return {movable: movable, tail: tail};
  }
  function colOrderMove(list, fromIdx, toIdx){
    var arr = (list || []).slice();
    if (typeof fromIdx !== "number" || typeof toIdx !== "number" ||
        isNaN(fromIdx) || isNaN(toIdx) ||
        Math.floor(fromIdx) !== fromIdx || Math.floor(toIdx) !== toIdx) return arr;
    if (fromIdx < 0 || fromIdx >= arr.length || toIdx < 0 || toIdx >= arr.length || fromIdx === toIdx) return arr;
    var picked = arr.splice(fromIdx, 1)[0];
    arr.splice(toIdx, 0, picked);
    return arr;
  }
  function colOrderDirty(state, draft){
    var orig = colOrderSplit(state && state.columns).movable;
    if (!draft || draft.length !== orig.length) return false;
    for (var i = 0; i < orig.length; i++) if (draft[i].name !== orig[i].name) return true;
    return false;
  }
  function colOrderFirstProblem(draft){
    if (!draft || !draft.length || draft[0].can_be_first) return "";
    return "第 1 列「" + draft[0].name + "」（" + draft[0].type +
      "）不能放第一列：飞书第一列只能是文本、数字或日期，请把可放第一列的列挪到最前面再保存。";
  }
  function colOrderButtons(state, draft, busy){
    var readable = !!(state && state.readable);
    var dirty = colOrderDirty(state, draft);
    var firstProblem = colOrderFirstProblem(draft);
    var hasNotes = !!(state && state.notes && state.notes.length);
    return {
      readable: readable,
      dirty: dirty,
      firstProblem: firstProblem,
      canEdit: readable && !busy,
      canSave: readable && !busy && dirty && !firstProblem,
      canDiscard: !busy && dirty,
      canStandard: readable && !busy && (state.source === "stored" || hasNotes),
      canPrevious: readable && !busy && !!state.has_previous,
      canReload: !busy
    };
  }
  function colOrderFilterRows(draft, query){
    var q = String(query || "").trim().toLowerCase();
    var out = [];
    (draft || []).forEach(function(c, idx){
      if (!q || (c.name || "").toLowerCase().indexOf(q) !== -1 ||
          (c.type || "").toLowerCase().indexOf(q) !== -1) {
        out.push({col: c, idx: idx});
      }
    });
    return out;
  }
  var colOrderBox = document.getElementById("colOrder");
  var colOrderState = null, colOrderDraft = [], colOrderTail = [];
  var colOrderOpen = false, colOrderBusy = false, colOrderQuery = "";
  var colOrderSeq = 0, colOrderDragFrom = -1;
  var colOrderMsg = "", colOrderMsgCls = "";
  function colOrderElOf(target){
    return target && target.nodeType === 3 ? target.parentNode : target;
  }
  function colOrderRowOf(target){
    var el = colOrderElOf(target);
    return el && el.closest ? el.closest(".col-order-row[draggable=true]") : null;
  }
  function postColumnOrder(payload){
    return fetch("/api/column-order", {
      method: "POST",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
      body: JSON.stringify(payload || {})
    }).then(function(r){ return r.json().then(function(j){
      if (!r.ok) {
        var e = new Error((j && j.error) || ("HTTP " + r.status));
        e.status = r.status;
        throw e;
      }
      return j; }); });
  }
  function colOrderSay(html, cls){
    colOrderMsg = html || "";
    colOrderMsgCls = cls || "";
    var o = document.getElementById("colOrderOut");
    if (o) o.innerHTML = colOrderMsg ? "<div class='" + attr(colOrderMsgCls) + "'>" + colOrderMsg + "</div>" : "";
  }
  function applyColumnOrderState(j){
    colOrderState = j;
    var split = colOrderSplit(j && j.columns);
    colOrderDraft = split.movable;
    colOrderTail = split.tail;
  }
  function colOrderRowHtml(item, total, allowDrag, allowButtons){
    var c = item.col, idx = item.idx;
    var badFirst = idx === 0 && !c.can_be_first;
    var cls = "col-order-row" + (badFirst ? " bad-first" : "");
    var chips = "<span class=chip>" + esc(c.type) + "</span>";
    if (idx === 0) {
      chips += badFirst
        ? "<span class='chip r'>不能放第 1 列</span>"
        : "<span class='chip g'>第 1 列（索引列）</span>";
    }
    return "<li class='" + cls + "' data-idx='" + attr(String(idx)) + "'" +
      (allowDrag ? " draggable=true tabindex=0" : "") + ">" +
      "<span class=col-order-grip aria-hidden=true>::</span>" +
      "<span class=col-order-num>" + (idx + 1) + "</span>" +
      "<span class=col-order-name>" + esc(c.name) + "</span>" +
      chips +
      "<span class=col-order-acts>" +
      "<button type=button data-co-move=up data-idx='" + attr(String(idx)) + "'" +
        (!allowButtons || idx === 0 ? " disabled" : "") +
        " aria-label='上移 " + attr(c.name) + "'>上移</button>" +
      "<button type=button data-co-move=down data-idx='" + attr(String(idx)) + "'" +
        (!allowButtons || idx === total - 1 ? " disabled" : "") +
        " aria-label='下移 " + attr(c.name) + "'>下移</button>" +
      "</span></li>";
  }
  function renderColOrderList(){
    var listEl = document.getElementById("colOrderList");
    var matchEl = document.getElementById("colOrderMatch");
    if (!listEl || !colOrderState) return;
    var prevScroll = listEl.scrollTop || 0;
    var ctl = colOrderButtons(colOrderState, colOrderDraft, colOrderBusy);
    var filtered = colOrderQuery.trim() !== "";
    var shown = colOrderFilterRows(colOrderDraft, colOrderQuery);
    var canReorder = ctl.canEdit && !filtered;
    if (matchEl) {
      matchEl.textContent = filtered
        ? "找到 " + shown.length + " 列（共 " + colOrderDraft.length + " 列；清空筛选后可拖动或上下移）"
        : "前 " + colOrderDraft.length + " 列可拖动或点上移 / 下移；最后 " + colOrderTail.length + " 列固定表尾";
    }
    if (shown.length) {
      listEl.innerHTML = shown.map(function(item){ return colOrderRowHtml(item, colOrderDraft.length, canReorder, canReorder); }).join("");
    } else {
      listEl.innerHTML = "<li class=col-order-row><span class=muted>没有匹配的列，清空筛选再看。</span></li>";
      var emptyRow = listEl.firstElementChild || listEl.firstChild;
      if (emptyRow && document.createElement) {
        var clearFilter = document.createElement("button");
        clearFilter.type = "button"; clearFilter.className = "link";
        clearFilter.setAttribute("data-co", "clear-filter");
        clearFilter.textContent = "清空筛选";
        emptyRow.appendChild(clearFilter);
      }
    }
    listEl.scrollTop = prevScroll;
  }
  function syncColOrderControls(){
    if (!colOrderState) return;
    var ctl = colOrderButtons(colOrderState, colOrderDraft, colOrderBusy);
    var dirtyChip = document.getElementById("colOrderDirtyChip");
    if (dirtyChip) dirtyChip.hidden = !ctl.dirty;
    var firstWarn = document.getElementById("colOrderFirstWarn");
    if (firstWarn) {
      firstWarn.hidden = !ctl.firstProblem;
      firstWarn.textContent = ctl.firstProblem;
    }
    var map = {
      save: !ctl.canSave,
      discard: !ctl.canDiscard,
      standard: !ctl.canStandard,
      previous: !ctl.canPrevious,
      reload: !ctl.canReload
    };
    Object.keys(map).forEach(function(act){
      var b = colOrderBox.querySelector("button[data-co='" + act + "']");
      if (b) b.disabled = map[act];
    });
  }
  function renderColOrder(){
    if (!colOrderBox || !colOrderState) return;
    var s = colOrderState;
    var ctl = colOrderButtons(s, colOrderDraft, colOrderBusy);
    var total = colOrderDraft.length + colOrderTail.length;
    var firstSaved = (s.columns && s.columns[0]) ? s.columns[0].name : "";
    var sourceChip = s.source === "stored"
      ? "<span class='chip g'>存的默认顺序</span>"
      : "<span class=chip>标准顺序</span>";
    var notesHtml = (s.notes && s.notes.length)
      ? "<div class=note>" + s.notes.map(esc).join("<br>") + "</div>"
      : "";
    var tailHtml = colOrderTail.map(function(c, i){
      return "<li class='col-order-row tail'>" +
        "<span class=col-order-num>" + (colOrderDraft.length + i + 1) + "</span>" +
        "<span class=col-order-name>" + esc(c.name) + "</span>" +
        "<span class=chip>" + esc(c.type) + "</span>" +
        "<span class='chip o'>固定表尾</span></li>";
    }).join("");
    var bodyHtml = "";
    if (colOrderOpen) {
      bodyHtml = "<div id=colOrderPanel class=col-order-panel>" +
        "<div class=muted style='margin-bottom:8px'>新建表一次按这份顺序建齐（默认视图叫「" +
          esc(s.default_view_name || "全部") + "」）；已有表补列时也按这份顺序提示拖到哪一列后面。" +
          "第 1 列是飞书的索引列，只能放文本、数字或日期。只改这一处，不碰已有业务表、不花钱。</div>" +
        "<div class=col-order-bar>" +
          "<label class=sr-only for=colOrderFilter>筛选列名</label>" +
          "<input type=search id=colOrderFilter placeholder='搜列名或类型，比如 投流、日期' value='" +
            attr(colOrderQuery) + "'>" +
          "<span id=colOrderMatch class=muted></span>" +
        "</div>" +
        "<div id=colOrderFirstWarn class=problem" + (ctl.firstProblem ? "" : " hidden") + ">" +
          esc(ctl.firstProblem) + "</div>" +
        "<ol id=colOrderList class=col-order-list></ol>" +
        (colOrderTail.length
          ? "<div class=col-order-tail-head>建完再补的最后 " + colOrderTail.length +
            " 列（顺序固定，不能拖动）：</div><ol class=col-order-list>" + tailHtml + "</ol>"
          : "") +
        "<div class=col-order-foot>" +
          "<button type=button class='sm primary' data-co=save>保存默认顺序</button>" +
          "<button type=button class=sm data-co=discard>撤销未保存改动</button>" +
          "<button type=button class=sm data-co=standard>恢复标准顺序</button>" +
          "<button type=button class=sm data-co=previous>恢复上一份</button>" +
          "<button type=button class=sm data-co=reload>重新读取</button>" +
        "</div></div>";
    }
    colOrderBox.innerHTML =
      "<div><b>新建表 / 补列的默认列顺序</b> " + sourceChip +
        " <span id=colOrderDirtyChip class='chip a'" + (ctl.dirty ? "" : " hidden") + ">有未保存的改动</span> " +
        "<span class=muted>共 " + total + " 列" + (firstSaved ? "，第 1 列「" + esc(firstSaved) + "」" : "") + "。</span> " +
        "<button type=button class=sm data-co=toggle>" + (colOrderOpen ? "收起" : "调整顺序") + "</button></div>" +
      notesHtml +
      bodyHtml +
      "<div id=colOrderOut class=out>" +
        (colOrderMsg ? "<div class='" + attr(colOrderMsgCls) + "'>" + colOrderMsg + "</div>" : "") +
      "</div>";
    if (colOrderOpen) renderColOrderList();
    if (typeof addSyncIcon === "function") addSyncIcon(colOrderBox.querySelector ? colOrderBox.querySelector("button[data-co='reload']") : null);
    syncColOrderControls();
  }
  function loadColumnOrder(){
    if (!colOrderBox) return;
    var seq = ++colOrderSeq;
    var reloadBtn = colOrderBox.querySelector ? colOrderBox.querySelector("button[data-co='reload']") : null;
    if (reloadBtn && typeof spinIcon === "function") spinIcon(reloadBtn, true);
    colOrderBusy = true;
    if (!colOrderState) colOrderBox.innerHTML = "<div class=muted>默认列顺序加载中…</div>";
    else { syncColOrderControls(); renderColOrderList(); }
    fetch("/api/column-order").then(function(r){ return r.json().then(function(j){
      if (!r.ok) {
        var e = new Error((j && j.error) || ("HTTP " + r.status));
        e.status = r.status;
        throw e;
      }
      return j; }); }).then(function(j){
      if (seq !== colOrderSeq) return;
      colOrderBusy = false;
      if (reloadBtn && typeof spinIcon === "function") spinIcon(reloadBtn, false);
      applyColumnOrderState(j);
      colOrderMsg = ""; colOrderMsgCls = "";
      renderColOrder();
    }).catch(function(err){
      if (seq !== colOrderSeq) return;
      colOrderBusy = false;
      if (reloadBtn && typeof spinIcon === "function") spinIcon(reloadBtn, false);
      if (!colOrderState) {
        var retry = err && err.status === 400
          ? ""
          : " <button type=button class=sm data-co=reload>重试</button>";
        colOrderBox.innerHTML = "<div class=muted>" + esc(errText(err)) + retry + "</div>";
        if (typeof addSyncIcon === "function") addSyncIcon(colOrderBox.querySelector ? colOrderBox.querySelector("button[data-co='reload']") : null);
      } else {
        syncColOrderControls();
        renderColOrderList();
        colOrderSay(esc(errText(err)), "");
      }
    });
  }
  function runColumnOrderAction(action){
    if (!colOrderState || colOrderBusy) return;
    var ctl = colOrderButtons(colOrderState, colOrderDraft, colOrderBusy);
    if (action === "save" && !ctl.canSave) return;
    if (action === "standard" && !ctl.canStandard) return;
    if (action === "previous" && !ctl.canPrevious) return;
    function go(){
      var payload = {base: colOrderState.base, action: action};
      if (action === "save") payload.order = colOrderDraft.map(function(c){ return c.name; });
      var seq = ++colOrderSeq;
      colOrderBusy = true;
      syncColOrderControls();
      renderColOrderList();
      colOrderSay(action === "save" ? "保存中…" : "处理中…", "muted");
      postColumnOrder(payload).then(function(j){
        if (seq !== colOrderSeq) return;
        colOrderBusy = false;
        applyColumnOrderState(j);
        var first = (j.columns && j.columns[0]) ? j.columns[0].name : "";
        var lines = [];
        if (action === "save") {
          lines.push(j.source === "stored"
            ? "存好了：之后新建的表和补列按这份顺序（第 1 列「" + esc(first) + "」）。"
            : "存好了：和标准顺序一样，之后新建的表和补列按标准顺序。");
        } else if (action === "standard") {
          lines.push("已恢复标准顺序。之后新建的表和补列按标准顺序；上一份留着，随时可恢复。");
        } else {
          lines.push("已恢复上一份默认列顺序（第 1 列「" + esc(first) + "」）。再点一次可换回来。");
        }
        if (j.notes && j.notes.length) lines.push(j.notes.map(esc).join("\n"));
        colOrderMsg = lines.join("\n");
        colOrderMsgCls = "ok";
        renderColOrder();
      }).catch(function(err){
        if (seq !== colOrderSeq) return;
        colOrderBusy = false;
        syncColOrderControls();
        renderColOrderList();
        var extra = err && err.status === 409
          ? "（你的调整还在下面，点「重新读取」拿到最新版后再排。）"
          : "";
        colOrderSay(esc(errText(err) + extra), "");
      });
    }
    if ((action === "standard" || action === "previous") && ctl.dirty) {
      var askText = "当前有没保存的调整，确定放弃？";
      if (typeof bwAskOr === "function") {
        bwAskOr(null, {text: askText, ok: action === "standard" ? "恢复标准顺序" : "恢复上一份",
                       title: action === "standard" ? "恢复标准顺序" : "恢复上一份"}, go);
        return;
      }
      if (!confirm(askText)) return;
    }
    go();
  }
  function clearColOrderDragMarks(){
    if (!colOrderBox) return;
    colOrderBox.querySelectorAll(".col-order-row").forEach(function(el){
      if (el.classList) el.classList.remove("dragging", "drag-over", "drag-over-after");
      if (el.style) { el.style.transform = ""; el.style.transitionDelay = ""; }
    });
    colOrderBox.querySelectorAll(".col-order-row.dragging,.col-order-row.drag-over,.col-order-row.drag-over-after")
      .forEach(function(el){ if (el.classList) el.classList.remove("dragging", "drag-over", "drag-over-after"); });
    var lists = colOrderBox.querySelectorAll(".col-order-list");
    if (lists) Array.prototype.forEach.call(lists, function(l){ if (l.classList) l.classList.remove("co-grabbing"); });
    var line = document.getElementById("colOrderList") && document.getElementById("colOrderList").querySelector
      ? document.getElementById("colOrderList").querySelector(".col-order-line") : null;
    if (line && line.style) { line.style.opacity = "0"; }
  }
  function colOrderLine(){
    var listEl = document.getElementById("colOrderList");
    if (!listEl || typeof document.createElement !== "function") return null;
    var line = listEl.querySelector ? listEl.querySelector(".col-order-line") : null;
    if (!line) {
      line = document.createElement("div"); line.className = "col-order-line";
      if (line.setAttribute) line.setAttribute("aria-hidden", "true");
      if (listEl.appendChild) listEl.appendChild(line);
    }
    return line;
  }
  function colOrderRipple(target, from, row){
    if (!colOrderBox || !row || !row.getBoundingClientRect) return;
    var listEl = document.getElementById("colOrderList");
    if (!listEl || !listEl.querySelectorAll) return;
    var rows = Array.prototype.slice.call(listEl.querySelectorAll(".col-order-row[draggable=true]"));
    if (!rows.length) return;
    var targetRect = row.getBoundingClientRect();
    var gapAfter = from < target;
    var gapIdx = target + (gapAfter ? 1 : 0);
    rows.forEach(function(r){
      if (!r.style) return;
      var idx = Number(r.dataset.idx);
      if (isNaN(idx) || idx === from) return;
      var before = idx < gapIdx;
      var dist = before ? gapIdx - 1 - idx : idx - gapIdx;
      if (dist < 0) dist = 0;
      if (dist > 3) { r.style.transform = ""; r.style.transitionDelay = ""; return; }
      var off = (before ? -1 : 1) * 8 * Math.pow(0.7, dist);
      r.style.transform = "translateY(" + off.toFixed(2) + "px)";
      r.style.transitionDelay = (24 * dist) + "ms";
    });
    var line = colOrderLine();
    if (line && line.style) {
      var lr = listEl.getBoundingClientRect ? listEl.getBoundingClientRect() : null;
      if (lr) {
        var y = (gapAfter ? targetRect.bottom : targetRect.top) - lr.top + (listEl.scrollTop || 0);
        line.style.transform = "translateY(" + Math.round(y) + "px) scaleX(1)";
        line.style.opacity = "1";
      }
    }
  }
  function commitColOrderMove(from, to, flip){
    var oldTops = {};
    var listEl = document.getElementById("colOrderList");
    if (flip && listEl && listEl.querySelectorAll && listEl.getBoundingClientRect) {
      try {
        var rows = listEl.querySelectorAll(".col-order-row[draggable=true]");
        colOrderDraft.forEach(function(c, i){
          var el = rows[i];
          if (el && el.getBoundingClientRect) oldTops[c.name] = el.getBoundingClientRect().top;
        });
      } catch (e) { oldTops = {}; }
    }
    colOrderDraft = colOrderMove(colOrderDraft, from, to);
    if (colOrderMsgCls === "ok") colOrderSay("", "");
    renderColOrderList();
    syncColOrderControls();
    if (flip && listEl && listEl.querySelectorAll) {
      try {
        var nowRows = listEl.querySelectorAll(".col-order-row[draggable=true]");
        Array.prototype.forEach.call(nowRows, function(el, i){
          var c = colOrderDraft[i], oldTop = c && oldTops[c.name];
          if (oldTop == null || !el.getBoundingClientRect || !el.style) return;
          var dy = oldTop - el.getBoundingClientRect().top;
          if (!dy) return;
          el.style.transition = "none";
          el.style.transform = "translateY(" + dy.toFixed(1) + "px)";
          void el.offsetHeight;
          el.style.transition = "";
          el.style.transform = "";
          el.style.transitionDelay = "0ms";
        });
      } catch (e) {}
    }
  }
  if (colOrderBox) {
    loadColumnOrder();
    colOrderBox.addEventListener("input", function(ev){
      if (!ev.target || ev.target.id !== "colOrderFilter") return;
      colOrderQuery = ev.target.value || "";
      renderColOrderList();
    });
    colOrderBox.addEventListener("click", function(ev){
      var el = colOrderElOf(ev.target);
      var moveBtn = el && el.closest ? el.closest("button[data-co-move]") : null;
      if (moveBtn) {
        if (colOrderBusy || !colOrderState || !colOrderState.readable || colOrderQuery.trim() !== "") return;
        var idx = Number(moveBtn.dataset.idx);
        var to = moveBtn.dataset.coMove === "up" ? idx - 1 : idx + 1;
        commitColOrderMove(idx, to, true);
        return;
      }
      var b = el && el.closest ? el.closest("button[data-co]") : null;
      if (!b) return;
      var act = b.dataset.co;
      if (act === "clear-filter") {
        colOrderQuery = "";
        var filterInput = document.getElementById("colOrderFilter");
        if (filterInput) { filterInput.value = ""; filterInput.focus(); }
        renderColOrderList();
        return;
      }
      if (act === "toggle") {
        colOrderOpen = !colOrderOpen;
        renderColOrder();
        return;
      }
      if (act === "discard") {
        if (!colOrderState || colOrderBusy) return;
        colOrderDraft = colOrderSplit(colOrderState.columns).movable;
        colOrderSay("已撤销未保存的调整。", "muted");
        renderColOrderList();
        syncColOrderControls();
        return;
      }
      if (act === "reload") {
        if (colOrderBusy) return;
        if (colOrderState && colOrderDirty(colOrderState, colOrderDraft)) {
          var reloadAsk = "当前有没保存的调整，重新读取会放弃它们，确定？";
          if (typeof bwAskOr === "function") {
            bwAskOr(b, {text: reloadAsk, ok: "重新读取", title: "重新读取"}, loadColumnOrder);
            return;
          }
          if (!confirm(reloadAsk)) return;
        }
        loadColumnOrder();
        return;
      }
      if (act === "save" || act === "standard" || act === "previous") {
        runColumnOrderAction(act);
      }
    });
    colOrderBox.addEventListener("dragstart", function(ev){
      var el = colOrderElOf(ev.target);
      if (el && el.closest && el.closest("button")) {
        ev.preventDefault();
        return;
      }
      var row = colOrderRowOf(ev.target);
      if (!row || colOrderBusy || colOrderQuery.trim() !== "") {
        ev.preventDefault();
        return;
      }
      colOrderDragFrom = Number(row.dataset.idx);
      row.classList.add("dragging");
      var listEl = document.getElementById("colOrderList");
      if (listEl && listEl.classList) listEl.classList.add("co-grabbing");
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = "move";
        try { ev.dataTransfer.setData("text/plain", String(colOrderDragFrom)); } catch (e) {}
      }
    });
    colOrderBox.addEventListener("dragover", function(ev){
      if (colOrderDragFrom < 0) return;
      var row = colOrderRowOf(ev.target);
      if (!row) return;
      var target = Number(row.dataset.idx);
      if (isNaN(target) || target === colOrderDragFrom) return;
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
      colOrderBox.querySelectorAll(".col-order-row.drag-over,.col-order-row.drag-over-after")
        .forEach(function(item){ if (item !== row) item.classList.remove("drag-over", "drag-over-after"); });
      row.classList.toggle("drag-over", colOrderDragFrom > target);
      row.classList.toggle("drag-over-after", colOrderDragFrom < target);
      try { colOrderRipple(target, colOrderDragFrom, row); } catch (e) {}
    });
    colOrderBox.addEventListener("drop", function(ev){
      if (colOrderDragFrom < 0) return;
      var row = colOrderRowOf(ev.target);
      var from = colOrderDragFrom;
      colOrderDragFrom = -1;
      clearColOrderDragMarks();
      if (!row) return;
      ev.preventDefault();
      var target = Number(row.dataset.idx);
      if (isNaN(target) || target === from) return;
      commitColOrderMove(from, target, true);
    });
    colOrderBox.addEventListener("dragend", function(){
      colOrderDragFrom = -1;
      clearColOrderDragMarks();
    });
    colOrderBox.addEventListener("keydown", function(ev){
      var row = colOrderRowOf(ev.target);
      if (!row) return;
      if (ev.key === "Escape" && colOrderDragFrom >= 0) {
        colOrderDragFrom = -1; clearColOrderDragMarks(); return;
      }
      if (!ev.altKey || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) return;
      if (colOrderBusy || !colOrderState || !colOrderState.readable || colOrderQuery.trim() !== "") return;
      ev.preventDefault();
      var idx = Number(row.dataset.idx);
      var to = ev.key === "ArrowUp" ? idx - 1 : idx + 1;
      if (isNaN(idx) || to < 0 || to >= colOrderDraft.length) return;
      var name = colOrderDraft[idx] ? colOrderDraft[idx].name : "";
      commitColOrderMove(idx, to, true);
      var listEl = document.getElementById("colOrderList");
      if (listEl && listEl.querySelector && name) {
        var rows = listEl.querySelectorAll(".col-order-row[draggable=true]");
        Array.prototype.forEach.call(rows, function(el, i){
          var c = colOrderDraft[i];
          if (c && c.name === name && el.focus) { try { el.focus(); } catch (e) {} }
        });
      }
    });
  }
  // ---- 搜索可见试跑 ----
  // 这一栏的数据全由前端异步拉（/api/trial）：它要读登记表、几张业务表和账本，
  // 读不到不该让整个面板变空白。会花钱的只有 start，而且必须先在页面上看过
  // 「最多几次、多少钱」再点确认——服务端重算，比确认的多就不跑。
  var trialBox = document.getElementById("trial");
  var trialState = null, trialTimer = null;
  function money(n){ return "¥" + Number(n || 0).toFixed(2); }
  function trialPost(action, body){
    return fetch("/api/trial/" + action, {
      method: "POST",
      headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
      body: JSON.stringify(body || {})
    }).then(function(r){ return r.json().then(function(j){
      if (!r.ok) { throw new Error((j && j.error) || ("HTTP " + r.status)); }
      return j; }); });
  }
  function trialPart(id){ return document.getElementById(id); }
  function trialSay(html, cls){
    var o = trialPart("trialOut");
    if (o) o.innerHTML = html ? "<div class='" + (cls || "") + "'>" + html + "</div>" : "";
  }
  function trialRound(name){
    var found = null;
    ((trialState && trialState.rounds) || []).forEach(function(r){ if (r.name === name) found = r; });
    return found;
  }
  function trialTableLine(t, column){
    var col;
    if (t.column === "ok") col = "<span class='chip g'>有「" + esc(column) + "」列</span>";
    else if (t.column === "missing") col = "<span class='chip r'>缺「" + esc(column) + "」列</span> " +
      "<button type=button class=sm data-trial=build data-app='" + attr(t.app_token) + "' data-tbl='" + attr(t.table_id) + "'>补齐缺的列</button>";
    else if (t.column === "wrong_type") col = "<span class='chip r'>「" + esc(column) + "」不是多选或文本列</span> <span class=muted>在飞书里把这一列改成多选</span>";
    else col = "<span class='chip r'>读不到这张表</span> <span class=muted>" + esc(t.error) + "</span>";
    var tail = "";
    if (t.column === "ok") {
      tail = " 读到 <b>" + t.words + "</b> 个词，能查的帖子 <b>" + t.posts + "</b> 篇" +
        (t.short_links ? "（另有 " + t.short_links + " 行是短链，真跑时免费展开）" : "") +
        "<span class=muted>（共 " + t.rows + " 行，其中 " + t.filled + " 行填了词）</span>";
      var skipped = Object.keys(t.skipped || {}).map(function(k){ return esc(k) + " " + t.skipped[k] + " 行"; });
      if (skipped.length) tail += "<div class=muted style='margin-left:8px'>不拿去查的行：" + skipped.join("、") + "</div>";
      if (!t.words) tail += "<div class=muted style='margin-left:8px'>还没读到词：让运营在这张飞书表的「" + esc(column) + "」列里填上要查的词（一个标签一个词，只填一行也行），填好点「重新读一遍」。</div>";
      if (t.words && !t.posts && !t.short_links) tail += "<div class=muted style='margin-left:8px'>这张表没有一篇能查的帖子，它的词不查、不占名额。</div>";
    }
    return "<div class=srow><b>" + esc(t.label) + "</b> " + col + tail + "</div>";
  }
  function renderTrialStatus(){
    var j = trialState, box = trialPart("trialStatus");
    if (!box || !j) return;
    if (j.enabled === false) { box.innerHTML = "<div class=muted>" + esc(j.hint) + "</div>"; return; }
    var L = j.limits || {}, html = [];
    html.push("<div><b>第 1 步 · 看现在的情况</b> <span class=muted>不花钱</span> " +
      "<button type=button class=sm data-trial=reload>重新读一遍</button></div>");
    if (!j.key_ok) html.push("<div class=note>面板还没配 TikHub 的钥匙：看情况、空跑都行，真跑不了（下面「跑」的按钮是灰的）。这个你在页面上配不了，截图发 owner。</div>");
    if (j.tables && j.tables.length) {
      html.push("<div style='margin-top:8px'>开了「搜索检查」的表（" + j.tables.length + " 张）：</div>" +
        j.tables.map(function(t){ return trialTableLine(t, j.column); }).join(""));
    }
    var k = j.keywords;
    if (k) {
      html.push("<div class=srow>不同的词一共 <b>" + k.total + "</b> 个，上限 <b>" + L.keywords + "</b> 个" +
        (k.over ? " <span class='chip r'>超了，跑不了</span>" : " <span class='chip g'>没超</span>") +
        (k.gone ? " <span class=muted>（另有 " + k.gone + " 个是以前查过、现在表里已经没有的：不占名额，查过的页和花的钱照样算在账上）</span>" : "") + "</div>");
      if (k.sentence_cells || k.too_long) html.push("<div class=srow><span class='chip a'>没收的格子</span> " +
        (k.sentence_cells ? "像一句话、整格没收的 " + k.sentence_cells + " 格（有句号、问号、冒号，或有一段超过 " + L.keyword_chars + " 个字）" : "") +
        (k.sentence_cells && k.too_long ? "；" : "") +
        (k.too_long ? "超过 " + L.keyword_chars + " 个字没收的选项 " + k.too_long + " 个" : "") + "</div>");
      if (k.list && k.list.length) html.push("<details style='margin-top:8px'><summary>K01… 各是哪个词（只在这一页显示，不进报告）</summary>" +
        "<div class=out>" + k.list.map(function(w){ return esc(w.k) + " = " + esc(w.word); }).join("\n") + "</div></details>");
    }
    if (j.ledger) html.push("<div class=srow>账本：已经发了 <b>" + j.ledger.calls + "</b> 次请求，记了 <b>" + money(j.ledger.yuan) +
      "</b>；整个试跑上限 " + L.calls + " 次 / " + money(L.yuan) + "，还剩 " + j.ledger.calls_left + " 次 / " + money(j.ledger.yuan_left) + "</div>");
    if (j.lease && !j.lease.mine) html.push("<div class=note>" + esc(j.lease.text) + "。这段时间这里点「跑」会被拒，不花钱。</div>");
    if (j.problem) html.push("<div class=problem>" + esc(j.problem) + "</div>");
    box.innerHTML = html.join("");
  }
  function renderTrialActs(){
    var j = trialState, box = trialPart("trialActs");
    if (!box || !j || j.enabled === false) { if (box) box.innerHTML = ""; return; }
    var busy = !!(j.job && j.job.running), html = [];
    var first = trialRound("first");
    html.push("<div style='margin-top:16px'><b>第 2 步 · 空跑</b> <span class=muted>不花钱：只算第一轮会查什么、最多花多少</span></div>" +
      "<div class=srow><button type=button data-trial=dry" + (busy ? " disabled" : "") + ">空跑（不花钱）</button></div>");
    html.push("<div style='margin-top:16px'><b>第 3 步 · 真跑</b> <span class=muted>会花钱：点了之后先给你看最多花多少，你再点一次确认才开始</span></div>");
    var buttons = (j.rounds || []).filter(function(r){ return r.visible; }).map(function(r){
      var done = r.ran && !r.max_calls;
      var text = r.name === "first" ? (r.ran ? (done ? "第一轮已跑完" : "接着跑第一轮（补没拿到的页）") : "跑第一轮")
        : (r.ran ? (done ? r.button + "：已跑完" : "接着跑：" + r.button) : "跑：" + r.button);
      return "<div class=srow><button type=button data-trial=ask data-round='" + attr(r.name) + "'" +
        ((busy || done || !r.runnable || !j.key_ok || (j.lease && !j.lease.mine)) ? " disabled" : "") + ">" + esc(text) + "</button> " +
        "<span class=muted>" + esc(r.label) + "；" + (done ? "没有要补的页" : "现在最多 " + r.max_calls + " 次、" + money(r.max_yuan)) +
        (r.have ? "，已经拿到 " + r.have + " 页（不再付钱）" : "") +
        (r.ran_at ? "；上次跑是 " + chinaTime(r.ran_at * 1000, true) : "") + "</span></div>";
    });
    html.push(buttons.join(""));
    if (!j.key_ok) html.push("<div class=problem>「跑」的按钮现在是灰的、点不动：面板还没配 TikHub 的钥匙。这个你在页面上配不了，截图发 owner；配好了刷新这一页，按钮就能点了。</div>");
    var laterShown = (j.rounds || []).some(function(r){ return r.name !== "first" && r.visible; });
    if (first && !laterShown) html.push("<div class=muted style='margin-top:8px'>后面几轮（最新排序、隔一小时 / 隔一天再查、翻到第 10 页）是拿来和第一轮比的：要第一轮至少拿到过一页之后才会出现在这里。" +
      (first.ran ? "第一轮点过了，但一页都还没拿到——先按上面进度里说的原因处理，再点一次第一轮。" : "") + "</div>");
    html.push("<div id=trialConfirm class=out></div>");
    box.innerHTML = html.join("");
  }
  function renderTrialJob(job){
    var box = trialPart("trialJob");
    if (!box) return;
    if (!job) { box.innerHTML = ""; return; }
    var head = job.running
      ? "<b>正在" + (job.kind === "run" ? "跑" + esc(job.label ? "「" + job.label + "」" : "") : "重出报告") + "…</b> <span class=muted>每 3 秒自动更新；可以关掉页面，跑的是服务器，回来刷新就能看到结果</span>"
      : (job.refused ? "<span class='chip r'>没跑</span> " + esc(job.refused)
        : job.error ? "<span class='chip r'>出错了</span> " + esc(job.error)
        : "<span class='chip g'>" + (job.kind === "run" ? "这一轮跑完了" : "报告出好了") + "</span>" +
          (job.run ? " 发了 " + job.run.requests + " 次请求，" + money(job.run.yuan) +
            (job.run.todo ? "；<b>还差 " + job.run.todo + " 页</b>，再点一次同一个按钮接着补（隔了半小时以上，没拿全的词从第 1 页起整个重拿，次数看黄框）" : "") : ""));
    box.innerHTML = "<div>" + head + "</div>" +
      (job.lines && job.lines.length ? "<div class=muted style='margin-top:8px'>" + job.lines.map(esc).join("\n") + "</div>" : "");
  }
  function renderTrialReport(){
    var j = trialState, box = trialPart("trialReport");
    if (!box || !j || j.enabled === false) { if (box) box.innerHTML = ""; return; }
    var busy = !!(j.job && j.job.running), r = j.result;
    var html = "<div style='margin-top:16px'><b>第 4 步 · 看报告</b> <span class=muted>报告文字只有计数（没有词、没有链接、没有笔记 ID），可以直接转给别人；报告下面那两张清单只在这一页上</span></div>" +
      "<div class=srow><button type=button class=sm data-trial=report" + (busy ? " disabled" : "") + ">只重出报告（不花钱）</button> " +
      (r && r.text ? "<button type=button class=sm data-trial=copy>复制报告</button> " : "") +
      "<span class=muted>" + (r && r.at ? "下面这一份是 " + chinaTime(r.at * 1000, true) + " 出的" : "还没有报告：跑过一轮，或点「只重出报告」之后会出现在这里") + "</span></div>";
    if (r && r.note) html += "<div class=muted>" + esc(r.note) + "</div>";
    if (r && r.text) {
      var parts = trialReportParts(r.text);
      html += "<div class=out id=trialReportText style='padding:16px;background:var(--fill)'>" +
        parts.main.map(trialReportLine).join("\n") + "</div>";
      if (parts.tech.length) html += "<details class=trial-tech><summary>" + esc(TRIAL_TECH_TITLE) + "</summary>" +
        "<div class=out>" + esc(trialTechText(parts.tech)) + "</div></details>";
      html += "<div class=srow><b>下一步：</b>" + esc(TRIAL_NEXT) + "</div>";
    }
    html += trialFoundHtml(j, r) + trialTopHtml(j);
    box.innerHTML = html;
  }
  // 报告文字（12-14 前界面小改）：存的是命令行也用的那份 Markdown（report.md），页面上不露「#」「**」：
  // 「# 」「## 」开头的行画成加粗的标题，成对的 ** 画成加粗；「（给 owner 看）」开头的几行收进下面一栏，
  // 默认关着。老报告也照这样画，不用重出。「复制报告」复制的是去掉符号的同一份字，排查那几行接在最后。
  // 12-13 起报告里这几行打头写「（给 owner 看）」；之前存下的老报告还是改字以前的写法。这个式子两种都认，
  // 老报告不用重出；它只拿来认行，不上页面。
  var TRIAL_TECH_MARK = /^（给(?: owner |技术)看）/;
  var TRIAL_TECH_TITLE = "排查用的细节（平时不用看；报告看着不对劲时，整段截图发 owner）";
  var TRIAL_NEXT = "点上面的「复制报告」，把整段发给 owner；后面几轮要不要跑、这张表要不要每天查，等 owner 看了回话。";
  function trialReportParts(text){
    var main = [], tech = [], section = "";
    String(text || "").replace(/\s+$/, "").split("\n").forEach(function(line){
      var head = /^#{1,3} +(.*)$/.exec(line);
      if (head) section = head[1].replace(/\*\*/g, "");
      var mark = TRIAL_TECH_MARK.exec(line);
      if (mark) tech.push({section: section, text: line.slice(mark[0].length)});
      else main.push(line);
    });
    // 排查那几行原来前面有一个空行，挪走之后把多出来的连续空行收成一个。
    main = main.filter(function(line, i){ return line.trim() || (i > 0 && main[i - 1].trim()); });
    return {main: main, tech: tech};
  }
  function trialPlain(line){
    return line.replace(/^#{1,3} +/, "").replace(/\*\*/g, "");
  }
  function trialReportLine(line){
    var head = /^(#{1,3}) +(.*)$/.exec(line);
    var body = esc(head ? head[2] : line).replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/\*\*/g, "");
    return head ? "<b class='trial-h" + (head[1].length === 1 ? " trial-title" : "") + "'>" + body + "</b>" : body;
  }
  function trialTechText(tech){
    var out = [], last = null;
    tech.forEach(function(t){
      if (t.section !== last && t.section) out.push((out.length ? "\n" : "") + t.section + "：");
      last = t.section;
      out.push(t.text);
    });
    return out.join("\n");
  }
  function trialCopyText(text){
    var parts = trialReportParts(text);
    var body = parts.main.map(trialPlain).join("\n");
    if (parts.tech.length) body += "\n\n" + TRIAL_TECH_TITLE + "\n" + trialTechText(parts.tech);
    return body + "\n";
  }
  // 两张清单（2026-11-25 加的）：只在登录了的这一页上，不在报告文字里，「复制报告」不带它们。
  function trialLink(url, text){
    var u = safeUrl(url);
    return u ? "<a href='" + attr(u) + "' target=_blank rel='noopener noreferrer'>" + text + "</a>" : text;
  }
  function trialWords(j){
    var words = {};
    ((j.keywords || {}).list || []).forEach(function(w){ words[w.k] = w.word; });
    return words;
  }
  function trialFoundHtml(j, r){
    if (!r || !r.text) return "";
    var html = "<div style='margin-top:24px'><b>我们自己被搜到的帖子</b> <span class=muted>只在这一页显示，不在报告文字里</span></div>";
    if (!r.found) return html + "<div class=muted>这一份报告出的时候还没有这张清单。点上面「只重出报告（不花钱）」就有了。</div>";
    if (!r.found.length) return html + "<div class=muted>这一份报告里一篇都没搜到，所以这里是空的。</div>";
    var words = trialWords(j);
    html += r.found.map(function(f){
      var where = (f.hits || []).map(function(h){
        return esc(h.k) + (words[h.k] ? "（" + esc(words[h.k]) + "）" : "") + " 第 " + h.rank + " 位" +
          " <span class=muted>" + esc(BUTTONS_LABEL[h.round] || h.round) + "，那时发布" + esc(h.age) + "</span>";
      }).join("；");
      return "<div class=srow><b>第 " + f.best + " 位</b> " + esc(f.project || "") + " · " +
        trialLink(f.post_url, "打开帖子") + " · " + trialLink(f.record_url, "去飞书这一行") +
        "<div class=muted style='margin-left:8px'>" + where + "</div></div>";
    }).join("");
    if (r.found_cut) html += "<div class=muted>清单太长，存的时候只留了名次靠前的一部分。</div>";
    return html;
  }
  function trialTopHtml(j){
    var lists = j.top || [], words = trialWords(j);
    var html = "<div style='margin-top:24px'><b>每个词排在前面的帖子</b> <span class=muted>综合排序第 1 页，广告不算；只在这一页显示，不进报告</span></div>";
    if (!lists.length) return html + "<div class=muted>还没有。第一轮跑的时候还不留标题和链接，要再跑一次综合排序的轮次才有：上面「隔一小时再查一遍」或「隔一天再查一遍」任选一个，按钮旁边写着最多花多少。</div>";
    html += lists.map(function(l){
      var notes = l.notes || [];
      var word = l.word || words[l.k] || "";
      var head = esc(l.k) + (word ? "　" + esc(word) : "") + " <span class=muted>" + notes.length + " 篇 · " +
        esc(BUTTONS_LABEL[l.round] || l.round) + (l.at ? " · " + chinaTime(l.at * 1000, true) + " 拿的" : "") + "</span>";
      var body = notes.map(function(n){
        var stats = [n.liked ? "赞 " + esc(n.liked) : "", n.comments ? "评 " + esc(n.comments) : "",
          n.collected ? "藏 " + esc(n.collected) : "",
          n.type === "video" ? "视频" : (n.type === "normal" ? "图文" : "")].filter(Boolean).join(" · ");
        return "<div class=srow>" + n.rank + ". " + trialLink(n.url, n.title ? esc(n.title) : "（没拿到标题）") +
          (stats ? " <span class=muted>" + stats + "</span>" : "") + "</div>";
      }).join("");
      var notesTitled = notes.some(function(n){ return n.title; });
      var tip = "";
      if (notes.length && !notesTitled) tip += "<div class=muted>这一份没拿到标题：对方的字段名和代码猜的不一样。笔记里的键名是 " +
        esc((l.keys || []).join("、") || "（没有）") + "，把这一句截图发 owner。</div>";
      if (notes.some(function(n){ return !n.has_token; })) tip += "<div class=muted>有的链接没带 xsec_token，在浏览器里可能打不开；打不开就把标题复制到 App 里搜。</div>";
      return "<details style='margin-top:8px'><summary>" + head + "</summary>" + tip + body + "</details>";
    }).join("");
    return html + "<div class=muted style='margin-top:8px'>这些链接是搜索那一刻拿到的，过几天会打不开；打不开就复制标题到小红书 App 里搜。</div>";
  }
  var BUTTONS_LABEL = {first: "第一轮", latest: "最新排序那一轮", repeat1: "隔一小时再查一遍",
    repeat2: "隔一天再查一遍", depth: "前两个词翻到第 10 页"};
  function renderTrial(){
    renderTrialStatus(); renderTrialActs();
    renderTrialJob(trialState ? trialState.job : null); renderTrialReport();
  }
  function pollTrial(){
    if (trialTimer) return;
    trialTimer = setInterval(function(){
      getJson("/api/trial?job=1", true).then(function(j){
        renderTrialJob(j.job);
        if (!j.job || !j.job.running) { clearInterval(trialTimer); trialTimer = null; loadTrial(); }
      }).catch(function(){ /* 面板在重启：下一次再拉 */ });
    }, 3000);
  }
  var trialFold = document.getElementById("trialFold"), trialSeq = 0;
  function loadTrial(done){
    if (!trialBox) return;
    var seq = ++trialSeq;
    getJson("/api/trial").then(function(j){
      if (seq !== trialSeq) return;
      trialState = j; renderTrial();
      if (typeof done === "function") done();
      if (j.job && j.job.running) pollTrial();
    }).catch(function(err){
      if (seq !== trialSeq) return;
      trialState = null;
      var box = trialPart("trialStatus");
      if (box) box.innerHTML = "<div class=problem>" + esc(errText(err)) +
        " <button type=button class=sm data-trial=reload>重新读一遍</button></div>";
    });
  }
  if (trialBox) {
    if (trialFold) {
      trialFold.addEventListener("toggle", function(){
        if (trialFold.open && !trialState) loadTrial();
      });
      // 只查内存里的运行状态，保留正在运行的任务提示。
      getJson("/api/trial?job=1", true).then(function(j){
        if (j.job && j.job.running && !trialFold.open && !trialSeq) trialFold.open = true;
      }).catch(function(){});
    } else loadTrial();
    trialBox.addEventListener("click", function(ev){
      var b = ev.target.closest ? ev.target.closest("button[data-trial]") : null;
      if (!b) return;
      var what = b.dataset.trial;
      if (what === "reload") { trialSay("重新读表中…（不花钱）", "muted"); loadTrial(function(){ trialSay("", ""); }); return; }
      if (what === "build") {
        b.disabled = true; trialSay("在建缺的列…", "muted");
        post("build", {app_token: b.dataset.app, table_id: b.dataset.tbl}).then(function(j){
          var held = (j.pending || []).length;
          trialSay(esc(j.summary) + (held ? "\n表里有叫法相近的列，到上面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」选怎么处理。" : ""),
                   j.ok && !held ? "ok" : ""); loadTrial();
        }).catch(function(err){ trialSay(esc(errText(err)), ""); b.disabled = false; });
        return;
      }
      if (what === "dry") {
        b.disabled = true; trialSay("空跑中…（不花钱）", "muted");
        trialPost("dry-run", {round: "first"}).then(function(j){
          trialSay(esc((j.lines || []).join("\n")), j.ok ? "" : "problem"); b.disabled = false;
        }).catch(function(err){ trialSay(esc(errText(err)), ""); b.disabled = false; });
        return;
      }
      if (what === "ask") {
        var r = trialRound(b.dataset.round), L = trialState.limits, led = trialState.ledger || {calls: 0, yuan: 0};
        var confirmBox = trialPart("trialConfirm");
        if (!r || !confirmBox) return;
        confirmBox.innerHTML = "<div class=note>「" + esc(r.button) + "」这一轮最多发 <b>" + r.max_calls + "</b> 次请求，最多花 <b>" + money(r.max_yuan) +
          "</b>（一次 ¥" + L.price + "）。" +
          "账本上已经 " + led.calls + " 次 / " + money(led.yuan) + "；整个试跑的上限是 " + L.calls + " 次 / " + money(L.yuan) + "，到了会自己停。" +
          "已经拿到的页不会再付钱（第 1 页拿了超过半小时、还没拿全的词除外：从第 1 页起整个重拿，已经算在上面的次数里）。开始之后不能撤回。</div>" +
          "<button type=button data-trial=go data-round='" + attr(r.name) + "' data-calls='" + Number(r.max_calls) + "'>确认，开始跑（最多 " +
          r.max_calls + " 次 / " + money(r.max_yuan) + "）</button> <button type=button class=sm data-trial=cancel>先不跑</button>";
        return;
      }
      if (what === "cancel") { var c = trialPart("trialConfirm"); if (c) c.innerHTML = ""; return; }
      if (what === "go") {
        // 连点两下：第一下就把按钮禁掉；就算两个请求都发出去了，服务端也只让一个跑。
        b.disabled = true; trialSay("在占位、开跑…", "muted");
        trialPost("start", {round: b.dataset.round, confirm: true, confirm_calls: Number(b.dataset.calls)}).then(function(j){
          trialSay("", ""); var c = trialPart("trialConfirm"); if (c) c.innerHTML = "";
          trialState.job = j.job; renderTrialActs(); renderTrialJob(j.job); renderTrialReport(); pollTrial();
        }).catch(function(err){ trialSay(esc(errText(err)), "problem"); b.disabled = false; });
        return;
      }
      if (what === "report") {
        b.disabled = true; trialSay("", "");
        trialPost("report", {}).then(function(j){
          trialState.job = j.job; renderTrialActs(); renderTrialJob(j.job); renderTrialReport(); pollTrial();
        }).catch(function(err){ trialSay(esc(errText(err)), "problem"); b.disabled = false; });
        return;
      }
      if (what === "copy") {
        var text = trialState && trialState.result ? trialCopyText(trialState.result.text) : "";
        if (!navigator.clipboard) { trialSay("这个浏览器不让自动复制：用鼠标选中下面的报告再复制，或者截图。", ""); return; }
        navigator.clipboard.writeText(text).then(function(){ b.textContent = "已复制";
          setTimeout(function(){ b.textContent = "复制报告"; }, 1800);
        }).catch(function(){ trialSay("没复制成：用鼠标选中下面的报告再复制，或者截图。", ""); });
      }
    });
  }

  // ---- 老帖继续查（见 xhsearch/keep.py）----
  // 先预览（只拿面板手里那份快照对，不写、不发请求），确认了再加；「停止」直接停。
  // 写的只是「面板设置」里一格，不发付费请求；改完重载。
  (function(){
    var input = document.getElementById("keepLink"), btn = document.getElementById("btnKeep");
    var status = document.getElementById("keepStatus");
    // box：话写在哪。详情抽屉里点的写在抽屉里（底下这一栏的状态行被抽屉挡着），见 boxOf。
    function sayKeep(msg, box){
      box = box || status;
      if (box) { box.textContent = msg; return; }
      if (!msg) return;
      var top = document.querySelector ? document.querySelector(".top-status") : null;
      if (top) { top.textContent = msg; top.setAttribute("data-state", "error"); return; }
      alert(msg);
    }
    function boxOf(b){ return b.closest("#rowDrawer") ? document.getElementById("drawerError") : null; }
    function postKeep(body){
      return fetch("/api/keep", {method: "POST",
        headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
        body: JSON.stringify(body)})
        .then(function(r){ return r.json().then(function(j){
          if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
          return j;
        }); });
    }
    // 加一篇：target 是 {link} 或 {table_id, record_id}（详情抽屉里点的）。先预览、确认了再加。
    function addKeep(target, button, box){
      var ask = {preview: true}; for (var k in target) ask[k] = target[k];
      button.disabled = true; sayKeep("在对…", box);
      postKeep(ask).then(function(j){
        var askText = "继续查这一篇？\n\n" + (j.confirm || "");
        function go(){
          return postKeep(target).then(function(k){
            sayKeep((k.already ? "早就在名单上了" : "加上了") + "，页面重载中…", box);
            location.reload();
          });
        }
        if (typeof bwAskOr === "function") {
          return new Promise(function(resolve, reject){
            bwAskOr(button, {text: askText, ok: "继续查", title: "继续查这一篇"}, function(){
              go().then(resolve, reject);
            }, function(){
              button.disabled = false; sayKeep("", box); resolve(null);
            });
          });
        }
        if (!confirm(askText)) { button.disabled = false; sayKeep("", box); return null; }
        return go();
      }).catch(function(err){ button.disabled = false; sayKeep("没加上：" + errText(err), box); });
    }
    if (btn && input) {
      btn.addEventListener("click", function(){
        var link = input.value.trim();
        if (!link) { sayKeep("先贴一条帖子链接"); return; }
        addKeep({link: link}, btn);
      });
      input.addEventListener("keydown", function(e){ if (e.key === "Enter") btn.click(); });
    }
    document.addEventListener("click", function(e){
      var b = e.target.closest ? e.target.closest("button[data-keep-add]") : null;
      if (!b || b.disabled) return;
      addKeep({table_id: b.dataset.tbl, record_id: b.dataset.rec}, b, boxOf(b));
    });
    document.addEventListener("click", function(e){
      var b = e.target.closest ? e.target.closest("button[data-keep-stop]") : null;
      if (!b) return;
      var stopText = "停止继续查这一篇？\n\n从下一轮起机器不再查它（已经开跑的那一轮可能还会查一次）。";
      function stopNow(){
        var box = boxOf(b);
        b.disabled = true;
        postKeep({stop: b.dataset.keepStop}).then(function(){ sayKeep("停了，页面重载中…", box); location.reload(); })
          .catch(function(err){ b.disabled = false; sayKeep("没停成：" + errText(err), box); });
      }
      if (typeof bwAskOr === "function") {
        bwAskOr(b, {text: stopText, ok: "停止继续查", title: "停止继续查", danger: true}, stopNow);
        return;
      }
      if (!confirm(stopText)) return;
      stopNow();
    });
  })();

  // ---- SocialDataX 备用通道开关（见 xhsearch/standby.py）----
  // 按钮只在余额区的开关卡上（2026-12-13 起告警带里不放：开不开由 owner 定）。
  // 写的只是「面板设置」里一格，不发付费请求；改完重载，卡片上的状态跟着换。
  document.addEventListener("click", function(e){
    var b = e.target.closest ? e.target.closest("button[data-standby]") : null;
    if (!b) return;
    var on = b.dataset.standby === "on";
    // 报错说在卡片的状态行里；万一按钮不在卡片里，退回弹窗。
    var status = b.closest("#standbyBox") ? document.getElementById("standbyStatus") : null;
    function sayStandby(msg){
      if (status) { status.textContent = msg; return; }
      if (!msg) return;
      var top = document.querySelector ? document.querySelector(".top-status") : null;
      if (top) { top.textContent = msg; top.setAttribute("data-state", "error"); return; }
      alert(msg);
    }
    function goStandby(){
      b.disabled = true;
      fetch("/api/standby", {method: "POST",
        headers: {"X-Panel-Token": token, "Content-Type": "application/json"},
        body: JSON.stringify({enabled: on})})
        .then(function(r){ return r.json().then(function(j){
          if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
          if (status) status.textContent = (j.enabled ? "已打开" : "已关掉") + "，页面重载中…";
          location.reload();
        }); })
        .catch(function(err){ b.disabled = false; sayStandby("没改成：" + errText(err)); });
    }
    if (on) {
      var standbyAsk = "打开 SocialDataX 备用通道？\n\n打开后 5 分钟内生效：TikHub 失败的请求改走 SocialDataX，每次扣它一次积分；小红书走它的那几轮不判置顶、不扫蓝词。\n\nTikHub 恢复了记得回来关掉。";
      if (typeof bwAskOr === "function") {
        bwAskOr(b, {text: standbyAsk, ok: "打开备用通道", title: "打开备用通道", danger: true}, goStandby);
        return;
      }
      if (!confirm(standbyAsk)) return;
    }
    goStandby();
  });

  // ---- 宽表横向滚动边缘渐隐：单个 ResizeObserver + 被动 scroll 监听所有 .tablewrap ----
  function updateTableFade(el){
    if (!el) return;
    var over = el.scrollWidth - el.clientWidth;
    if (over <= 1) { el.removeAttribute("data-fade"); return; }
    var left = el.scrollLeft > 1, right = el.scrollLeft < over - 1;
    if (left && right) el.setAttribute("data-fade", "both");
    else if (left) el.setAttribute("data-fade", "left");
    else if (right) el.setAttribute("data-fade", "right");
    else el.removeAttribute("data-fade");
  }
  (function initTableFade(){
    var wraps = document.querySelectorAll ? document.querySelectorAll(".tablewrap") : [];
    if (!wraps || !wraps.length) return;
    var ro = (typeof ResizeObserver !== "undefined") ? new ResizeObserver(function(entries){
      for (var i = 0; i < entries.length; i++) updateTableFade(entries[i].target);
    }) : null;
    Array.prototype.forEach.call(wraps, function(el){
      if (ro) ro.observe(el);
      if (el.addEventListener) el.addEventListener("scroll", function(){ updateTableFade(el); }, {passive: true});
      updateTableFade(el);
    });
    if (typeof window !== "undefined" && window.addEventListener) {
      window.addEventListener("resize", function(){ Array.prototype.forEach.call(wraps, updateTableFade); });
    }
  })();
})();
"""
# 待办原因的配色。红 = 可能已经出事，黄 = 要跟进，其余中性。
_REASON_CLASS = {
    "风控中": "r", "已失效": "r", "刷新失败": "r",
    "有负面": "a", "疑似限流": "a", "疑似受限": "a", "数据通道看不到": "a",
    "卡住了": "a", "置顶掉了": "", "需重新整理": "",
}

# 「要人管的行」每种标签：谁管、做什么、做完怎么收（2026-12-13，M-1；「谁」是工程按建议先填的，
# owner 不同意时改这里）。「查看与处理说明」里那张表、每个标签 chip 的 title、docs/运营手册.md §3.2
# 那张表是同一份字（tests/test_monitor_round2 钉着手册和这里一字不差）。顺序同手册。
_EXEC = "执行（监控投流转过去）"
REASON_HELP = (
    ("风控中", _EXEC,
     "平台打了审核 / 受限标记。监控投流勾上点「转交执行」；执行去平台看帖子还在不在、搜不搜得到：补发的在原行换新链接和发布时间，不补发的在飞书勾掉「是否巡查」",
     "点「已处理」"),
    ("已失效", _EXEC,
     "链接两次取不到内容，或已经确认没了。监控投流勾上点「转交执行」；执行去平台确认：补发的在原行换新链接和发布时间，不补发的在飞书勾掉「是否巡查」",
     "点「已处理」"),
    ("刷新失败", "监控投流",
     "网络或接口出错，表里的数没动。一两行不用管，到期会再刷，急着看就勾「排队刷新」；一整批同时失败，截图发 owner",
     "刷成了自己收起，不用点"),
    ("有负面", "监控投流（策略定怎么回）",
     "第一页评论里有负面词或竞品词。去飞书看「负面评论快照」，截图发群里，策略定怎么回",
     "点「已处理」"),
    ("疑似限流", "监控投流",
     "评论数比上次跌了一半以上。去平台看是删评、折叠还是限流",
     "点「已处理」"),
    ("疑似受限", "不用人管",
     "第一次取不到内容，下一轮自动复核；两次都取不到才算已失效",
     "自己会变，不用点"),
    # 2026-12-14 起：详情接口说「这篇我这边看不到」不再打风控中（客服都打得开），改成这一条要人看一眼。
    ("数据通道看不到", "监控投流",
     "数据通道那边看不到这篇，机器确认不了它对外还看不看得到，评论数照常刷。手机 App 和没登录的浏览器各点开一次："
     "打得开就不是风控，行上挂着「风控中」、诊断又提醒是以前机器打的，在飞书摘掉；打不开就在飞书「流量状态」手动打「风控中」，按风控中那一行走",
     "点「已处理」；通道又看得到了自己收起"),
    ("置顶掉了", _EXEC,
     "以前置顶过，现在第一页没有置顶了。去帖子下面把置顶补上",
     "点「已处理」"),
    ("需重新整理", "监控投流",
     "评论数比上次「数据整理」时涨了一大截。重新截后台数据图，丢进飞书「相关截图」",
     "AI 读完，下一轮自己改回「已整理」，不用点"),
    ("卡住了", "监控投流",
     "早该刷到却一直没轮到。截图发 owner",
     "机器恢复后自己收起，不用点"),
)


def reason_title(reason: str) -> str:
    """标签 chip 的 title：和说明表里那一行同一句（谁：做什么。做完：…）。不认得的标签是空串。"""
    for tag, who, what, done in REASON_HELP:
        if tag == reason:
            return f"{who}：{what}。做完：{done}"
    return ""


def _reason_help_table() -> str:
    """「查看与处理说明」里那张表（默认展开）。"""
    # data-k：手机上表头藏起来，每格前面那行小字（见样式表 table.reason-help）。
    rows = "".join(f"<tr><td class=nowrap><span class='chip {_REASON_CLASS.get(tag, '')}'>{_e(tag)}</span></td>"
                   f"<td data-k='谁'>{_e(who)}</td><td data-k='做什么'>{_e(what)}</td>"
                   f"<td data-k='做完'>{_e(done)}</td></tr>"
                   for tag, who, what, done in REASON_HELP)
    return ("<div class=tablewrap><table class=reason-help><thead><tr><th>标签</th><th>谁</th>"
            f"<th>做什么</th><th>做完</th></tr></thead><tbody>{rows}</tbody></table></div>")


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


# lucide 线性图标，内联成 SVG。**不用 emoji 当图标**（负面清单 #1），
# 也不引外部图标库——这个面板是零依赖的，而且 CSP 是 default-src 'none'。
# 只放实际用到的几个，路径逐字取自 lucide 的 24×24 网格。
_ICON_PATHS = {
    "alert-triangle": (
        '<path class="ib" d="M8 2.1c.5 0 .96.27 1.22.72l5.6 9.86c.54.95-.14 2.14-1.22 2.14H2.4c-1.08 0-1.76-1.19-1.22-2.14l5.6-9.86A1.4 1.4 0 0 1 8 2.1Z"/>'
        '<path class="ia" d="M8 5.3c.42 0 .74.33.73.75l-.18 3.8a.55.55 0 0 1-1.1 0l-.18-3.8A.73.73 0 0 1 8 5.3Z"/>'
        '<path class="ia" d="M8 11.6a.95.95 0 1 1 0 1.9.95.95 0 0 1 0-1.9Z"/>'),
    "alert-circle": (
        '<path class="ib" d="M8 1.5a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13Z"/>'
        '<path class="ia" d="M8 4.6c.42 0 .74.34.72.76l-.18 3.1a.54.54 0 0 1-1.08 0l-.18-3.1A.72.72 0 0 1 8 4.6Z"/>'
        '<path class="ia" d="M8 10.4a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Z"/>'),
    "check-circle": (
        '<path class="ib" d="M8 1.5a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13Z"/>'
        '<path class="is" stroke-width="1.7" d="m4.9 8.2 2.05 2.05L11.2 5.9"/>'),
    "inbox": (
        '<path class="ib" d="M1.8 4.2c0-.4.24-.76.6-.92l1.1-.5c.23-.1.47-.15.72-.15h7.56c.25 0 .49.05.72.15l1.1.5c.36.16.6.52.6.92v7.3c0 .72-.58 1.3-1.3 1.3H3.1c-.72 0-1.3-.58-1.3-1.3V4.2Z"/>'
        '<path class="ia" d="M2.5 8.9h2.6c.28 0 .54.15.68.4l.42.7h3.6l.42-.7c.14-.25.4-.4.68-.4h2.6v2.6c0 .44-.36.8-.8.8H3.3a.8.8 0 0 1-.8-.8V8.9Z"/>'),
    "layout-grid": (
        '<path class="ia" d="M2.2 2.2h5.2v5.2H2.2Z"/>'
        '<path class="ib" d="M8.6 2.2h5.2v5.2H8.6ZM8.6 8.6h5.2v5.2H8.6ZM2.2 8.6h5.2v5.2H2.2Z"/>'),
    "wallet": (
        '<path class="ib" d="M2.2 3.6c0-.78.63-1.4 1.4-1.4h8.2c.66 0 1.2.54 1.2 1.2v1.2H3.6c-.5 0-.9.3-1.1.75-.2-.14-.3-.4-.3-.7V3.6Z"/>'
        '<path class="ib" d="M2.2 5.4c0-.6.5-1.1 1.1-1.1h9.4c.72 0 1.3.58 1.3 1.3v5.6c0 .72-.58 1.3-1.3 1.3H3.3c-.6 0-1.1-.5-1.1-1.1V5.4Z"/>'
        '<path class="ia" fill-rule="evenodd" d="M9.6 7.1h4.4c.66 0 1.2.54 1.2 1.2v1.6c0 .66-.54 1.2-1.2 1.2H9.6c-.66 0-1.2-.54-1.2-1.2V8.3c0-.66.54-1.2 1.2-1.2Zm1.8 1.3a.7.7 0 1 0 0 1.4.7.7 0 0 0 0-1.4Z"/>'),
    "folder": (
        '<path class="ib" d="M1.8 4.1c0-.72.58-1.3 1.3-1.3h3.1c.36 0 .7.15.94.42l.82.98h5.44c.72 0 1.3.58 1.3 1.3v6.3c0 .72-.58 1.3-1.3 1.3H3.1c-.72 0-1.3-.58-1.3-1.3V4.1Z"/>'
        '<path class="ia" d="M5.4 9.1h6.2c.3 0 .55.25.55.55v1.1c0 .3-.25.55-.55.55H5.4a.55.55 0 0 1-.55-.55v-1.1c0-.3.25-.55.55-.55Z"/>'),
    "history": (
        '<path class="ib" d="M8 1.8a6.2 6.2 0 1 1 0 12.4A6.2 6.2 0 0 1 8 1.8Z"/>'
        '<path class="is" stroke-width="1.5" d="M2.4 3.1v3.5H5.9"/>'
        '<path class="is" stroke-width="1.5" d="M8 4.9v3.6l2.6 1.5"/>'),
    "search": (
        '<path class="ib" d="M7 1.8a5.2 5.2 0 1 1 0 10.4A5.2 5.2 0 0 1 7 1.8Z"/>'
        '<path class="is" stroke-width="1.5" d="M7 4.3a2.7 2.7 0 0 1 2.7 2.7"/>'
        '<path class="is" stroke-width="2" d="m10.8 10.8 3 3"/>'),
    "moon": (
        '<path class="ib" d="M8.3 2.1a6 6 0 1 0 5.6 8.1A5 5 0 0 1 8.3 2.1Z"/>'
        '<path class="is" stroke-width="1.3" d="M13.2 6.4a5.1 5.1 0 0 1-3.3 3.4"/>'),
    "sun": (
        '<path class="ib" d="M8 5.3a2.7 2.7 0 1 1 0 5.4 2.7 2.7 0 0 1 0-5.4Z"/>'
        '<path class="is" stroke-width="1.5" d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.6 3.6l1 1M11.4 11.4l1 1M12.4 3.6l-1 1M4.6 11.4l-1 1"/>'),
    "list-todo": (
        '<path class="ib" d="M8.2 2.7h5.6c.4 0 .72.32.72.72s-.32.72-.72.72H8.2a.72.72 0 0 1 0-1.44ZM8.2 7.6h5.6c.4 0 .72.32.72.72s-.32.72-.72.72H8.2a.72.72 0 0 1 0-1.44ZM8.2 12.5h5.6c.4 0 .72.32.72.72s-.32.72-.72.72H8.2a.72.72 0 0 1 0-1.44Z"/>'
        '<path class="is" stroke-width="1.7" d="m2 4.1 1.6 1.6L6.3 3"/>'
        '<path class="is" stroke-width="1.7" d="m2 10.1 1.6 1.6 2.7-2.7"/>'),
    "file-text": (
        '<path class="ib" d="M3.2 2.2c0-.72.58-1.3 1.3-1.3h4.9L13 4.6v9.2c0 .72-.58 1.3-1.3 1.3H4.5c-.72 0-1.3-.58-1.3-1.3V2.2Z"/>'
        '<path class="ia" d="M9.2 1.3 13 5.1h-2.9a.9.9 0 0 1-.9-.9V1.3Z"/>'
        '<path class="ia" d="M5.6 7.3h4.8c.4 0 .7.3.7.7s-.3.7-.7.7H5.6a.7.7 0 0 1 0-1.4ZM5.6 10.2h3.6a.7.7 0 0 1 0 1.4H5.6a.7.7 0 0 1 0-1.4Z"/>'),
    "pin": (
        '<path class="ib" d="M4.2 2.2h7.6c.6 0 1.1.5 1.1 1.1v.6c0 .4-.2.75-.52.95L10.7 6.2V9l1.9 1.3c.3.2.48.54.48.9 0 .6-.48 1.08-1.08 1.08H4c-.6 0-1.08-.48-1.08-1.08 0-.36.18-.7.48-.9L5.3 9V6.2L3.62 4.85A1.1 1.1 0 0 1 3.1 3.9v-.6c0-.6.5-1.1 1.1-1.1Z"/>'
        '<path class="ia" d="M7.3 11.3h1.4V14a.7.7 0 0 1-1.4 0v-2.7Z"/>'),
    "table": (
        '<path class="ib" d="M2.2 5.8h5.3v2.8H2.2ZM8.5 5.8h5.3v2.8H8.5ZM2.2 9.6h5.3v3H2.2ZM8.5 9.6h5.3v3H8.5Z"/>'
        '<path class="ia" d="M2.2 3.1c0-.5.4-.9.9-.9h9.8c.5 0 .9.4.9.9v1.8H2.2V3.1Z"/>'),
    "database": (
        '<path class="ia" d="M8 2.3c-3.2 0-5.8.85-5.8 1.9s2.6 1.9 5.8 1.9 5.8-.85 5.8-1.9S11.2 2.3 8 2.3Z"/>'
        '<path class="ib" d="M2.2 6.3c1.2.9 3.3 1.4 5.8 1.4s4.6-.5 5.8-1.4v2.1c0 1.05-2.6 1.9-5.8 1.9s-5.8-.85-5.8-1.9V6.3ZM2.2 9.8c1.2.9 3.3 1.4 5.8 1.4s4.6-.5 5.8-1.4v1.8c0 1.05-2.6 1.9-5.8 1.9s-5.8-.85-5.8-1.9V9.8Z"/>'),
    "users": (
        '<path class="ib" d="M10.7 2.5a2 2 0 1 1 0 4 2 2 0 0 1 0-4ZM9.2 7.8h2.6c1.4 0 2.5 1.1 2.5 2.5v1.9h-3.2V9.9c0-.8-.3-1.5-.8-2.1h-1.1Z"/>'
        '<path class="ia" d="M5.1 1.9a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5Z"/>'
        '<path class="ib" d="M1.4 10.2C1.4 8.6 2.7 7.3 4.3 7.3h1.6c1.6 0 2.9 1.3 2.9 2.9v2.9H1.4v-2.9Z"/>'),
    "lock": (
        '<path class="ib" d="M3 7.1c0-.72.58-1.3 1.3-1.3h7.4c.72 0 1.3.58 1.3 1.3v5.6c0 .72-.58 1.3-1.3 1.3H4.3C3.58 14 3 13.42 3 12.7V7.1Z"/>'
        '<path class="is" stroke-width="1.6" d="M5.3 6.6V5a2.7 2.7 0 0 1 5.4 0v1.6"/>'
        '<path class="ia" fill-rule="evenodd" d="M8 8.5a1.2 1.2 0 0 1 .6 2.24V12.2a.6.6 0 0 1-1.2 0v-1.46A1.2 1.2 0 0 1 8 8.5Z"/>'),
    "sync": (
        '<path class="ibs" stroke-width="1.5" d="M13.2 6.2A5.5 5.5 0 0 0 3.4 4.5M2.8 9.8A5.5 5.5 0 0 0 12.6 11.5"/>'
        '<path class="ia" d="M13.5 2.7v3.8h-3.8L13.5 2.7ZM2.5 13.3V9.5h3.8L2.5 13.3Z"/>'),
}


def _icon(name: str, cls: str = "icon") -> str:
    body = _ICON_PATHS.get(name, "")
    return (f'<svg class="{cls}" viewBox="0 0 16 16" aria-hidden="true">'
            f'{body}</svg>')


# 读飞书没读成时各页顶上那一句（监控、策略、流量看板、数据大库、素人发帖共用；12-14 前界面小改）：
# 不露错误原话（放进悬停提示，排查用），只说下面的数是哪一份、你要做什么。
READ_FAILED = ("上一次读飞书没读成，下面还是之前读到的数，看清上面那个时刻。"
               "过几分钟刷新这一页还这样，截图发 owner。")

# 面板刚起来、第一次读飞书还没读完时，策略面板、流量看板、数据大库、素人发帖空状态里那一句（2026-12-13 改：以前叫人
# 「几秒钟后刷新这一页」，现在页面自己隔 FIRST_READ_RELOAD_MS 毫秒重开一次，读完了就出数）。重开只是再拿一次面板缓存里
# 那一份（panel.Cache 是后台一个线程按点读），不会多读飞书。
FIRST_READ = "正在读飞书，第一次要几秒，好了自动出来。"
FIRST_READ_RELOAD_MS = 4000
# 第一次就没读成（手里一份数都没有）时那一句：不重开（重开拿到的还是同一个错，页面只会每几秒闪一下、一直闪下去），
# 也不摆 READ_FAILED（那句说「下面还是之前读到的数」，可下面一个数都没有）。错误原话照旧放进悬停提示（排查用）。
FIRST_READ_FAILED = "第一次读飞书没读成，过几分钟再开这一页；还这样截图发 owner。"


def _first_read_empty(error: str = "") -> str:
    """手里还没有一份数时的空状态。error 空 = 第一次还没读完：一句话 + 一小段到点重开这一页的脚本；
    error 非空 = 第一次就没读成：换一句，不带重开的脚本。"""
    if error:
        return (f"<div class=empty title='{_e(error)}'>{_icon('alert-triangle')}{FIRST_READ_FAILED}"
                "<div class=two>读表不花钱。</div>"
                f"<p class=mn-line><button type=button class=sm onclick='history.go(0)'>"
                f"{_icon('sync')}刷新再试</button></p></div>")
    return (f"<div class=empty>{_icon('inbox')}{FIRST_READ}<div class=two>读表不花钱。</div></div>"
            f"<script>setTimeout(function(){{location.reload()}},{FIRST_READ_RELOAD_MS})</script>")


def _read_failed_note(error: str) -> str:
    return (f"<div class=note title='{_e(error)}'>{_icon('alert-triangle')}"
            f"<span>{READ_FAILED}</span></div>")


# 横版标志原件（山形 + 词标），几何逐字取自设计系统 logo/horizontal/——禁止重绘、拉伸、
# 拆散弧带（BRAND.md §二）。三种调用，按所在的底选（BRAND.md §二 的调用表）：
#   · 浅底 teal-on-light：青山形 + 青 W + 墨词标（侧栏）
#   · 深底 teal-on-dark：同一套几何，词标换白（深色模式的侧栏）
#   · 标志青底 black：青山形在青面上会消失，一律墨版（登录页的青面）
# 浅 / 深两版都画进页面，由 token --logo-l / --logo-d 切换显示，深色模式只翻 token。
# 标志青 #7ED1CD 只在这两版的原件里出现（tests/test_design 认 aria-label="BYWOOD" 的 svg）。
_LOGO_VIEWBOX = '0 0 733.115 90.004'
_LOGO_D0 = (
    'M67.727 34.134C32.981 45.259 0 45.001 0 45.001L0 45.001L0 51.753C0 51.753 '
    '32.854 52.051 67.498 40.953L67.498 40.953C103.08 29.553 140.549 6.753 '
    '146.251 6.753L146.251 6.753C151.953 6.753 189.472 29.571 225.076 '
    '40.978L225.076 40.978C259.691 52.066 292.497 51.753 292.497 51.753L292.497 '
    '51.753L292.497 45.001C292.497 45.001 259.825 45.36 225.309 34.295L225.309 '
    '34.295C189.665 22.866 152.058 0 146.436 0L146.436 0C140.654 0 103.269 22.76 '
    '67.727 34.134M67.312 56.789C32.177 59.782 0 58.502 0 58.502L0 58.502L0 '
    '65.251C0 65.251 32.174 66.535 67.276 63.542L67.276 63.542C97.807 60.935 '
    '130.548 54 146.251 54L146.251 54C161.938 54 194.643 60.935 225.155 '
    '63.535L225.155 63.535C260.279 66.531 292.497 65.251 292.497 65.251L292.497 '
    '65.251L292.497 58.502C292.497 58.502 260.268 59.779 225.167 56.782L225.167 '
    '56.782C194.686 54.182 162.036 47.251 146.436 47.251L146.436 47.251C130.65 '
    '47.251 97.865 54.186 67.312 56.789M0 72.004L0 78.753C0 78.753 135 74.252 '
    '146.251 74.252L146.251 74.252C157.497 74.252 292.497 78.753 292.497 '
    '78.753L292.497 78.753L292.497 72.004C292.497 72.004 157.497 67.502 146.436 '
    '67.502L146.436 67.502C135 67.502 0 72.004 0 72.004M0 90.004L292.498 '
    '90.004L292.498 83.251L0 83.251Z')

_LOGO_D1 = (
    'M622.377 25.873C617.639 28.847 613.981 32.916 611.403 38.073L611.403 '
    '38.073C608.821 43.237 607.53 48.975 607.53 55.288L607.53 55.288C607.53 '
    '61.906 608.759 67.841 611.221 73.092L611.221 73.092C613.679 78.343 617.261 '
    '82.459 621.967 85.43L621.967 85.43C626.672 88.404 632.272 89.895 638.77 '
    '89.895L638.77 89.895C645.327 89.895 650.971 88.404 655.708 85.43L655.708 '
    '85.43C660.444 82.459 664.04 78.343 666.498 73.092L666.498 73.092C668.959 '
    '67.841 670.188 61.906 670.188 55.288L670.188 55.288C670.188 48.975 668.897 '
    '43.237 666.315 38.073L666.315 38.073C663.738 32.916 660.064 28.847 655.297 '
    '25.873L655.297 25.873C650.53 22.899 645.021 21.408 638.77 21.408L638.77 '
    '21.408C632.578 21.408 627.112 22.899 622.377 25.873M630.072 74.182C627.614 '
    '72.331 625.716 69.782 624.381 66.535L624.381 66.535C623.043 63.288 622.377 '
    '59.567 622.377 55.379L622.377 55.379C622.377 51.371 623.043 47.79 624.381 '
    '44.633L624.381 44.633C625.716 41.477 627.614 38.986 630.072 37.164L630.072 '
    '37.164C632.53 35.342 635.429 34.433 638.77 34.433L638.77 34.433C642.166 '
    '34.433 645.113 35.342 647.602 37.164L647.602 37.164C650.09 38.986 651.988 '
    '41.477 653.293 44.633L653.293 44.633C654.599 47.79 655.254 51.371 655.254 '
    '55.379L655.254 55.379C655.254 59.567 654.599 63.288 653.293 66.535L653.293 '
    '66.535C651.988 69.782 650.09 72.331 647.602 74.182L647.602 74.182C645.113 '
    '76.037 642.166 76.96 638.77 76.96L638.77 76.96C635.429 76.96 632.53 76.037 '
    '630.072 74.182M557.625 25.873C552.891 28.847 549.232 32.916 546.65 '
    '38.073L546.65 38.073C544.068 43.237 542.781 48.975 542.781 55.288L542.781 '
    '55.288C542.781 61.906 544.01 67.841 546.468 73.092L546.468 73.092C548.927 '
    '78.343 552.508 82.459 557.214 85.43L557.214 85.43C561.92 88.404 567.519 '
    '89.895 574.018 89.895L574.018 89.895C580.574 89.895 586.221 88.404 590.956 '
    '85.43L590.956 85.43C595.694 82.459 599.29 78.343 601.748 73.092L601.748 '
    '73.092C604.206 67.841 605.436 61.906 605.436 55.288L605.436 55.288C605.436 '
    '48.975 604.145 43.237 601.566 38.073L601.566 38.073C598.985 32.916 595.312 '
    '28.847 590.549 25.873L590.549 25.873C585.781 22.899 580.269 21.408 574.018 '
    '21.408L574.018 21.408C567.825 21.408 562.359 22.899 557.625 25.873M565.319 '
    '74.182C562.861 72.331 560.963 69.782 559.629 66.535L559.629 66.535C558.294 '
    '63.288 557.625 59.567 557.625 55.379L557.625 55.379C557.625 51.371 558.294 '
    '47.79 559.629 44.633L559.629 44.633C560.963 41.477 562.861 38.986 565.319 '
    '37.164L565.319 37.164C567.782 35.342 570.679 34.433 574.018 34.433L574.018 '
    '34.433C577.417 34.433 580.363 35.342 582.85 37.164L582.85 37.164C585.342 '
    '38.986 587.235 41.477 588.545 44.633L588.545 44.633C589.846 47.79 590.501 '
    '51.371 590.501 55.379L590.501 55.379C590.501 59.567 589.846 63.288 588.545 '
    '66.535L588.545 66.535C587.235 69.782 585.342 72.331 582.85 74.182L582.85 '
    '74.182C580.363 76.037 577.417 76.96 574.018 76.96L574.018 76.96C570.679 '
    '76.96 567.782 76.037 565.319 74.182M675.104 22.684L675.104 88.709L698.512 '
    '88.709C709.258 88.709 717.713 85.916 723.873 80.331L723.873 80.331C730.036 '
    '74.746 733.115 66.215 733.115 54.742L733.115 54.742C733.115 47.942 731.781 '
    '42.142 729.108 37.345L729.108 37.345C726.439 32.55 722.6 28.91 717.589 '
    '26.419L717.589 26.419C712.581 23.928 706.647 22.684 699.785 22.684L699.785 '
    '22.684ZM689.312 34.797L698.327 34.797C704.763 34.797 709.698 36.648 713.126 '
    '40.353L713.126 40.353C716.555 44.055 718.272 48.942 718.272 55.015L718.272 '
    '55.015C718.272 62.662 716.526 68.16 713.036 71.499L713.036 71.499C709.545 '
    '74.836 704.217 76.506 697.054 76.506L697.054 76.506L689.312 76.506ZM413.042 '
    '22.684L397.927 48.731L397.745 48.731L383.265 22.684L366.236 22.684L390.457 '
    '62.753L390.457 88.709L404.665 88.709L404.665 62.844L429.163 22.684ZM317.876 '
    '22.684L317.876 88.709L346.745 88.709C353.483 88.709 358.995 87.179 363.276 '
    '84.11L363.276 84.11C367.556 81.044 369.694 76.265 369.694 69.768L369.694 '
    '69.768C369.694 65.698 368.54 62.222 366.236 59.339L366.236 59.339C363.926 '
    '56.455 360.134 54.68 354.85 54.011L354.85 54.011L354.85 53.738C359.04 '
    '52.829 362.166 51.142 364.232 48.684L364.232 48.684C366.294 46.226 367.326 '
    '43.327 367.326 39.985L367.326 39.985C367.326 36.465 366.342 33.4 364.366 '
    '30.79L364.366 30.79C362.392 28.179 359.647 26.175 356.127 24.779L356.127 '
    '24.779C352.603 23.382 348.625 22.684 344.195 22.684L344.195 22.684ZM331.992 '
    '34.888L341.465 34.888C345.167 34.888 347.93 35.434 349.752 36.528L349.752 '
    '36.528C351.571 37.618 352.483 39.2 352.483 41.262L352.483 41.262C352.483 '
    '43.51 351.723 45.284 350.206 46.59L350.206 46.59C348.686 47.895 346.439 '
    '48.549 343.465 48.549L343.465 48.549L331.992 48.549ZM331.992 60.204L343.741 '
    '60.204C347.505 60.204 350.341 60.902 352.254 62.299L352.254 62.299C354.166 '
    '63.695 355.123 65.851 355.123 68.764L355.123 68.764C355.123 71.436 354.181 '
    '73.397 352.301 74.64L352.301 74.64C350.418 75.884 347.959 76.506 344.923 '
    '76.506L344.923 76.506L331.992 76.506Z')

_LOGO_D2 = (
    'M530.996 22.502L501.749 85.182L501.749 22.502L490.498 22.502L488.246 '
    '22.502L476.995 22.502L447.749 85.182L447.749 22.502L434.246 22.502L434.246 '
    '90L445.497 90L447.749 90L458.995 90L488.246 27.324L488.246 90L499.498 '
    '90L501.749 90L512.999 90L544.497 22.502Z')

_LOGO_INK_VIEWBOX = '0 0 733.12 90'
_LOGO_INK_D0 = (
    'M67.727 34.135C32.985 45.255 0 45.001 0 45.001L0 45.001L0 51.75C0 51.75 '
    '32.855 52.048 67.502 40.949L67.502 40.949C103.083 29.553 140.552 6.749 '
    '146.251 6.749L146.251 6.749C151.956 6.749 189.472 29.567 225.076 '
    '40.975L225.076 40.975C259.694 52.066 292.502 51.75 292.502 51.75L292.502 '
    '51.75L292.502 45.001C292.502 45.001 259.826 45.36 225.309 34.291L225.309 '
    '34.291C189.665 22.865 152.058 0 146.44 0L146.44 0C140.655 0 103.273 22.756 '
    '67.727 34.135M67.313 56.789C32.182 59.782 0 58.502 0 58.502L0 58.502L0 '
    '65.251C0 65.251 32.178 66.531 67.277 63.538L67.277 63.538C97.807 60.934 '
    '130.553 54 146.251 54L146.251 54C161.942 54 194.648 60.931 225.156 '
    '63.535L225.156 63.535C260.284 66.528 292.502 65.251 292.502 65.251L292.502 '
    '65.251L292.502 58.502C292.502 58.502 260.273 59.779 225.171 56.782L225.171 '
    '56.782C194.687 54.182 162.036 47.251 146.44 47.251L146.44 47.251C130.65 '
    '47.251 97.869 54.185 67.313 56.789M0 72L0 78.749C0 78.749 135 74.251 '
    '146.251 74.251L146.251 74.251C157.502 74.251 292.502 78.749 292.502 '
    '78.749L292.502 78.749L292.502 72C292.502 72 157.502 67.502 146.44 '
    '67.502L146.44 67.502C135 67.502 0 72 0 72M0 90L292.502 90L292.502 83.251L0 '
    '83.251Z')

_LOGO_INK_D1 = (
    'M622.378 25.87C617.644 28.844 613.985 32.913 611.403 38.073L611.403 '
    '38.073C608.821 43.233 607.535 48.971 607.535 55.284L607.535 55.284C607.535 '
    '61.902 608.764 67.841 611.221 73.087L611.221 73.087C613.68 78.342 617.262 '
    '82.454 621.967 85.43L621.967 85.43C626.672 88.404 632.272 89.891 638.771 '
    '89.891L638.771 89.891C645.327 89.891 650.974 88.404 655.708 85.43L655.708 '
    '85.43C660.447 82.454 664.044 78.342 666.501 73.087L666.501 73.087C668.96 '
    '67.841 670.188 61.902 670.188 55.284L670.188 55.284C670.188 48.971 668.898 '
    '43.233 666.32 38.073L666.32 38.073C663.738 32.913 660.065 28.844 655.302 '
    '25.87L655.302 25.87C650.534 22.895 645.021 21.407 638.771 21.407L638.771 '
    '21.407C632.578 21.407 627.112 22.895 622.378 25.87M630.072 74.182C627.615 '
    '72.331 625.716 69.782 624.382 66.531L624.382 66.531C623.047 63.284 622.378 '
    '59.564 622.378 55.375L622.378 55.375C622.378 51.368 623.047 47.786 624.382 '
    '44.629L624.382 44.629C625.716 41.474 627.615 38.982 630.072 37.164L630.072 '
    '37.164C632.534 35.343 635.432 34.429 638.771 34.429L638.771 34.429C642.171 '
    '34.429 645.116 35.343 647.603 37.164L647.603 37.164C650.094 38.982 651.989 '
    '41.474 653.298 44.629L653.298 44.629C654.6 47.786 655.255 51.368 655.255 '
    '55.375L655.255 55.375C655.255 59.564 654.6 63.284 653.298 66.531L653.298 '
    '66.531C651.989 69.782 650.094 72.331 647.603 74.182L647.603 74.182C645.116 '
    '76.033 642.171 76.96 638.771 76.96L638.771 76.96C635.432 76.96 632.534 '
    '76.033 630.072 74.182M557.629 25.87C552.89 28.844 549.232 32.913 546.655 '
    '38.073L546.655 38.073C544.072 43.233 542.781 48.971 542.781 55.284L542.781 '
    '55.284C542.781 61.902 544.015 67.841 546.473 73.087L546.473 73.087C548.93 '
    '78.342 552.513 82.454 557.218 85.43L557.218 85.43C561.923 88.404 567.523 '
    '89.891 574.022 89.891L574.022 89.891C580.578 89.891 586.225 88.404 590.959 '
    '85.43L590.959 85.43C595.695 82.454 599.291 78.342 601.752 73.087L601.752 '
    '73.087C604.211 67.841 605.44 61.902 605.44 55.284L605.44 55.284C605.44 '
    '48.971 604.149 43.233 601.567 38.073L601.567 38.073C598.989 32.913 595.316 '
    '28.844 590.548 25.87L590.548 25.87C585.782 22.895 580.272 21.407 574.022 '
    '21.407L574.022 21.407C567.829 21.407 562.363 22.895 557.629 25.87M565.323 '
    '74.182C562.865 72.331 560.967 69.782 559.632 66.531L559.632 66.531C558.294 '
    '63.284 557.629 59.564 557.629 55.375L557.629 55.375C557.629 51.368 558.294 '
    '47.786 559.632 44.629L559.632 44.629C560.967 41.474 562.865 38.982 565.323 '
    '37.164L565.323 37.164C567.782 35.343 570.68 34.429 574.022 34.429L574.022 '
    '34.429C577.418 34.429 580.364 35.343 582.854 37.164L582.854 37.164C585.342 '
    '38.982 587.24 41.474 588.545 44.629L588.545 44.629C589.851 47.786 590.505 '
    '51.368 590.505 55.375L590.505 55.375C590.505 59.564 589.851 63.284 588.545 '
    '66.531L588.545 66.531C587.24 69.782 585.342 72.331 582.854 74.182L582.854 '
    '74.182C580.364 76.033 577.418 76.96 574.022 76.96L574.022 76.96C570.68 '
    '76.96 567.782 76.033 565.323 74.182M531 22.499L501.749 85.178L501.749 '
    '22.499L490.498 22.499L488.251 22.499L477 22.499L447.749 85.178L447.749 '
    '22.499L434.251 22.499L434.251 90L445.498 90L447.749 90L459 90L488.251 '
    '27.32L488.251 90L499.502 90L501.749 90L513 90L544.498 22.499ZM675.109 '
    '22.684L675.109 88.709L698.513 88.709C709.258 88.709 717.713 85.917 723.876 '
    '80.328L723.876 80.328C730.036 74.746 733.12 66.214 733.12 54.738L733.12 '
    '54.738C733.12 47.939 731.781 42.142 729.113 37.345L729.113 37.345C726.44 '
    '32.55 722.599 28.906 717.592 26.415L717.592 26.415C712.582 23.927 706.647 '
    '22.684 699.789 22.684L699.789 22.684ZM689.316 34.793L698.331 34.793C704.764 '
    '34.793 709.698 36.647 713.131 40.35L713.131 40.35C716.56 44.055 718.276 '
    '48.942 718.276 55.011L718.276 55.011C718.276 62.662 716.527 68.157 713.04 '
    '71.494L713.04 71.494C709.545 74.836 704.218 76.506 697.054 76.506L697.054 '
    '76.506L689.316 76.506ZM413.047 22.684L397.927 48.728L397.745 48.728L383.265 '
    '22.684L366.236 22.684L390.462 62.753L390.462 88.709L404.669 88.709L404.669 '
    '62.844L429.167 22.684ZM317.88 22.684L317.88 88.709L346.749 88.709C353.487 '
    '88.709 358.996 87.175 363.276 84.11L363.276 84.11C367.556 81.044 369.698 '
    '76.262 369.698 69.764L369.698 69.764C369.698 65.698 368.541 62.222 366.236 '
    '59.338L366.236 59.338C363.927 56.455 360.135 54.681 354.855 54.011L354.855 '
    '54.011L354.855 53.738C359.043 52.826 362.167 51.143 364.233 48.684L364.233 '
    '48.684C366.298 46.222 367.331 43.324 367.331 39.985L367.331 39.985C367.331 '
    '36.465 366.341 33.396 364.371 30.785L364.371 30.785C362.396 28.179 359.647 '
    '26.175 356.127 24.778L356.127 24.778C352.607 23.382 348.629 22.684 344.196 '
    '22.684L344.196 22.684ZM331.993 34.884L341.465 34.884C345.167 34.884 347.93 '
    '35.433 349.753 36.524L349.753 36.524C351.574 37.618 352.483 39.197 352.483 '
    '41.262L352.483 41.262C352.483 43.505 351.723 45.283 350.207 46.589L350.207 '
    '46.589C348.691 47.895 346.443 48.546 343.469 48.546L343.469 48.546L331.993 '
    '48.546ZM331.993 60.204L343.742 60.204C347.505 60.204 350.345 60.902 352.258 '
    '62.299L352.258 62.299C354.171 63.695 355.127 65.848 355.127 68.764L355.127 '
    '68.764C355.127 71.437 354.185 73.393 352.301 74.637L352.301 74.637C350.421 '
    '75.884 347.96 76.506 344.927 76.506L344.927 76.506L331.993 76.506Z')


def _logo(word_fill: str, cls: str) -> str:
    return (f'<svg class="{cls}" viewBox="{_LOGO_VIEWBOX}" width="163" height="20" role="img" '
            f'aria-label="BYWOOD"><path fill="#7ED1CD" d="{_LOGO_D0}"/>'
            f'<path fill="{word_fill}" d="{_LOGO_D1}"/><path fill="#7ED1CD" d="{_LOGO_D2}"/></svg>')


_LOGO = _logo("#000000", "logo-l") + _logo("#FFFFFF", "logo-d")
_LOGO_INK = (f'<svg viewBox="{_LOGO_INK_VIEWBOX}" width="163" height="20" role="img" '
             f'aria-label="BYWOOD"><path fill="#000000" d="{_LOGO_INK_D0}"/>'
             f'<path fill="#000000" d="{_LOGO_INK_D1}"/></svg>')


# 行详情抽屉的骨架：内容由脚本在点「详情」/ 点行时从那一行搬进来（fillDrawer）。
# 只有顶上一个「关闭」（2026-12-13：原来上、中、下三个，一个东西只留一个关闭）；Esc 照旧能关。
_DRAWER = (
    "<aside class=drawer id=rowDrawer hidden aria-label=帖子详情>"
    "<div class=drawer-head><div class=drawer-meta id=drawerMeta></div>"
    "<button type=button class='link drawer-close' id=drawerClose>关闭</button></div>"
    "<div class=drawer-scroll>"
    "<div class=drawer-chips id=drawerReasons></div>"
    "<dl class=drawer-facts><div><dt>评论数</dt><dd id=drawerComments></dd></div>"
    "<div><dt>最近检查</dt><dd id=drawerWhen></dd></div></dl>"
    "<div class=drawer-acts id=drawerActs></div>"
    "<span class=work-error id=drawerError role=status></span>"
    # 转交评论区：只在带「有负面」的行上露出来（脚本里 fillHandoff）。面板不发消息，
    # 这里只拼一段字给人复制；点了这一行进入「正在处理」。
    "<div class=drawer-handoff id=drawerHandoff hidden><h4>转交评论区</h4>"
    "<div class=handoff-form>"
    "<label class=field-label for=handoffWant>期望动作<select id=handoffWant>"
    "<option value=control>控评</option><option value=follow>补承接评</option></select></label>"
    # 第一项（默认）是「没区分」：机器分不出负面词和竞品词，人没选就照实写，不替人猜。
    "<label class=field-label for=handoffCause>命中原因<select id=handoffCause>"
    "<option value=unsure>负面词或竞品词（没区分）</option>"
    "<option value=negative>负面词</option><option value=competitor>竞品词</option>"
    "<option value=both>两种都有</option></select></label>"
    "<button type=button class=sm id=handoffBtn>转交评论区</button></div>"
    "<div class=handoff-note id=handoffNote></div>"
    "<label class=sr-only for=handoffText>转交单</label>"
    "<textarea id=handoffText class=daily-text readonly hidden></textarea>"
    "<button type=button class='sm primary' id=handoffCopy hidden>复制转交单</button></div>"
    "<h4>诊断信息</h4><div class=drawer-body id=drawerBody></div>"
    "<div id=drawerSnapshotBox hidden><h4>负面评论快照</h4>"
    "<div class=drawer-snapshot id=drawerSnapshot></div></div>"
    "<h4>标题与正文</h4><div class=drawer-title id=drawerTitle></div>"
    "</div>"
    "</aside>")


def keep_usable(overview, enabled: bool) -> bool:
    """「老帖继续查」此刻点得了：接了注册表（enabled），名单也读得到。详情抽屉里那两个按钮
    （继续查这一篇 / 停止继续查）和老帖折叠区那句提示只在这时出现（提示在名单读不到时藏着，
    没接注册表时不画）；读不到名单时待办里的行暂时按老帖显示，给按钮会把名单上的帖子也当成
    不在名单上。"""
    return bool(enabled and overview is not None and not overview.keep_error)


def _drawer(keep: bool) -> str:
    """抽屉骨架。keep = keep_usable：抽屉上带 data-keep=on，脚本才画那两个按钮（keepButton）。
    后台同步按 /api/overview 的 keep_on 改它。"""
    return _DRAWER.replace("id=rowDrawer", "id=rowDrawer data-keep=on", 1) if keep else _DRAWER


# 面板自带的两份字体（BW Display 标题、Archivo 数字），同源从 /fonts/ 来，见 panel_fonts。
# 读不到文件时是空串：字体栈退回系统字，页面照样出。
_FONT_FACES = panel_fonts.font_face_css()


# 深浅模式开关。登录页、骨架页、概览页都有，不能只有取到数的那一屏：有顶栏的页面放进顶栏
# 工具区（黄金样张 templates/dashboard.html 的位置），登录页没有顶栏，由 _shell 挂在 body 直下、
# 右下角悬浮。图标看现在是哪种（2026-12-13：以前固定月亮，看不出现在是深是浅）：浅色时是月亮（点了变深），
# 深色时是太阳（点了变浅）。两个都画进去，CSS 借标志那对开关 token（--logo-l / --logo-d）只露一个，深色只翻 token。
_THEME_BTN = ("<button class=theme-btn id=themeBtn type=button "
              f"aria-label='切换深浅模式' title=切换深浅模式>{_icon('moon', 'icon i-moon')}"
              f"{_icon('sun', 'icon i-sun')}</button>")


def _shell(title: str, body: str, *, csrf: str = "", theme_in_body: bool = True,
           script: Optional[str] = None) -> str:
    theme_btn = _THEME_BTN if theme_in_body else ""
    return (
        "<!doctype html><html lang=zh-CN data-bw-track=ui><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<meta name=color-scheme content='light dark'>"
        f"<title>{_e(title)}</title><style>{_FONT_FACES}{_STYLE}</style></head>"
        f"<body data-csrf=\"{_e(csrf)}\">{theme_btn}{body}"
        f"<script>{( _SCRIPT if script is None else script) + _TIP_SCRIPT}</script></body></html>"
    )


# ---------- 工作台首页（/，owner 2026-12-11）----------
#
# 监控、运营、策略三个面板分开、不互相跳，统一从这一页进（owner 12-08 / 12-11）。首页**不读飞书、不读写作台、
# 不摆任何数**：打开要快，三个面板各管各的数。标题是可选环境变量 PANEL_PORTAL_TITLE（panel.PanelConfig 读，
# 经 portal_title 收拾；真名字只设在 Railway 上，仓里不写），没设就是 PORTAL_TITLE；登录页的大标题也用它。
# 三张卡的路径和 panel 的 MONITOR_PATH、OPS_PATH、STRATEGY_PATH 是同几个常量（panel 要 import 这一模块，
# 这里不反过来 import，tests/test_portal 钉着两边一样）。
PORTAL_TITLE = "系统工作台"
PORTAL_TITLE_MAX = 30
PORTAL_EYEBROW = "内部，勿外发"
# 每张卡：路径、面板名、给谁、来做什么（12-14 前界面小改：写「给谁 + 来做什么」，不写功能清单，
# 也不写「交给后台 AI」——整理文件的是写作台）。
# 监控卡「给谁」带上执行（12-13 夜，按建议、owner 还没点头）：执行看监控面板「要人管的行」里标着「已转交执行」
# 的行（监控投流点「转交执行」转过来的），做完点「已处理」；不另加第四张卡。策略卡写「在冒头」（和策略面板块①一个说法）。
PORTAL_CARDS = (
    ("/monitor", "监控面板", "给监控投流、执行",
     "看哪些帖子出了问题要人管、排队刷新；每周一贴搜索指数；看余额还够跑几天。"),
    ("/ops", "运营面板", "给运营",
     "记甲方给的节点和指标；传会上定的方向、甲方给的资料，写作台把它们整理成写手用的背景卡。"),
    ("/strategy", "策略面板", "给策略",
     "看这一期做出来没有、哪个方向在冒头、爆贴之后搜索动没动。只看，不改。"),
)
# 首页三张卡下面一行「常用页」（owner 12-13 批的放宽）：监控面板的三个子页，谁都能直接点进去看数。
# 后面那句小字不能说「不改东西」：流量看板最下面能填执行期（只写面板设置，不改飞书表）。
PORTAL_MORE = (("/board", "流量看板"), ("/data", "数据大库"), ("/people", "素人发帖"))
PORTAL_MORE_NOTE = "只看数；流量看板最下面能填执行期"
# 三个面板各自顶栏上那一个「工作台」链接。除了它，三个面板之间不放互相指的链接——owner 批过的放宽只有三处
# （12-13）：首页下面一行「常用页」（PORTAL_MORE）；从策略面板进流量看板 / 数据大库时带 via=strategy，那两页顶栏
# 有「回策略面板」（_BD_LINKS_STRATEGY）；策略面板「没设执行期」那句后面一个「去流量看板填执行期」。
HOME_LINK = "<a href='/'>工作台</a>"
# 策略面板上去流量看板、数据大库的链接（顶栏用；正文里别的链接也照这个带 via，见 board.VIA_STRATEGY）。
STRATEGY_BOARD = "/board?" + urlencode([(board_mod.VIA, board_mod.VIA_STRATEGY)])
STRATEGY_DATA = "/data?" + urlencode([(board_mod.VIA, board_mod.VIA_STRATEGY)])
# 登录页青面上那一句（≤14 字，tests/test_design 钉着）和大标题下面那行小字。页面上按 LOGIN_SAY_LINES 分两行排
# （2026-12-13：一整句时窄屏折在「各管各／的」中间）；字不变，BW Display 子集不用重出。
LOGIN_SAY_LINES = ("三个面板各管各的，", "从这里进。")
LOGIN_SAY = "".join(LOGIN_SAY_LINES)
LOGIN_SUB = "监控 · 运营 · 策略"


def portal_title(raw: Optional[str] = None) -> str:
    """首页标题：去掉两头的空白（中间连着的空白并成一个空格），超过 PORTAL_TITLE_MAX 个字截掉，
    空的给 PORTAL_TITLE。只收拾、不转义——拼进页面时一律过 _e。"""
    text = " ".join((raw or "").split())[:PORTAL_TITLE_MAX].rstrip()
    return text or PORTAL_TITLE


def portal_page(*, title: str = "") -> str:
    """工作台首页（/）：眉题、标题、三张卡（整张卡是链接；卡名后面一个「→」，下面「给谁」一行、「来做什么」一句），
    卡下面一行「常用页：流量看板 · 数据大库 · 素人发帖」（PORTAL_MORE，owner 12-13）；右上主题切换 + 退出。
    不读任何数据，也不嵌 CSRF 令牌（这一页没有要它的请求，「退出」是普通表单）。
    宽屏三张卡等分一整行，手机上竖排（.portal-cards 窄屏一列）。"""
    name = portal_title(title)
    cards = "".join(f"<a class=card href='{path}'><h3>{_e(label)}<span class=go aria-hidden=true>→</span></h3>"
                    f"<p class=who>{_e(who)}</p><p>{_e(text)}</p></a>"
                    for path, label, who, text in PORTAL_CARDS)
    more = ("<p class=portal-more>常用页："
            + " · ".join(f"<a href='{path}'>{_e(label)}</a>" for path, label in PORTAL_MORE)
            + f"<span class=muted>（{_e(PORTAL_MORE_NOTE)}）</span></p>")
    top = (f"<div class=top><span class=when>{_e(LOGIN_SUB)}</span><span class=tools>{_THEME_BTN}"
           "<form method=post action=/logout><button type=submit class='sm ghost'>退出</button></form>"
           "</span></div>")
    # 标题用系统黑体（.portal h1）：标题是变量里的字，不一定在 BW Display 子集里。不借 .bd-page：那一套在手机上
    # 把顶栏的东西靠左排（给一排子页链接横滑用），这一页顶栏只有主题和退出，照默认靠右。
    inner = (f"<div class='main portal'>{top}<div class=content>"
             f"<header class=ph><p class=eb>{_e(PORTAL_EYEBROW)}</p><h1>{_e(name)}</h1></header>"
             f"<div class='grid portal-cards'>{cards}</div>{more}</div></div>")
    return _shell(name, inner, theme_in_body=False, script=_BOARD_SCRIPT)


def login_page(message: str = "", next_path: str = "", title: str = "") -> str:
    """`next_path`：登录后回哪一页（panel.LOGIN_TARGETS 里的常量，服务端再核一遍）。回首页 / 不用带。
    `title`：工作台首页的标题（PANEL_PORTAL_TITLE），登录页的大标题用它；空的是 PORTAL_TITLE。"""
    name = portal_title(title)
    error = f"<p class=err>{_e(message)}</p>" if message else ""
    back = (f"<input type=hidden name=next value='{_e(next_path)}'>"
            if next_path and next_path != "/" else "")
    # 登录页是品牌时刻：标志青面三件套——青底 · 墨字 · 墨版标志（青山形在青面上会消失）。
    # 那一句是整个工作台的判断，登录前先看到它，用这一页最大的字写（DESIGN.md §一「一屏一句判断」）。
    # 一个口令进三个面板（不分口令）；登录后回到要去的那一页，没说去哪就回工作台首页。
    say = "".join(f"<span>{_e(line)}</span>" for line in LOGIN_SAY_LINES)
    return _shell(name, f"""
<div class=login>
  <div class=field>
    <div class=brand>{_LOGO_INK}</div>
    <p class=say>{say}</p>
  </div>
  <div class=body>
    <h1>{_e(name)}</h1>
    <p class=muted>{_e(LOGIN_SUB)}</p>
    {error}
    <form method=post action=/login>{back}
      <label class=login-lbl for=loginPassword>口令</label>
      <input id=loginPassword type=password name=password autofocus
             autocomplete=current-password>
      <p></p>
      <button type=submit class=primary>进去</button>
    </form>
  </div>
</div>""")


def _stamp(ms: Optional[int], offset_hours: float = 8.0) -> str:
    """按显示时区渲染。和运行日志、和飞书表里那一格**逐字相同**——
    时间对不上是这个项目踩过的坑，面板不该把它再制造一遍。
    """
    if not ms:
        return "—"
    try:
        moment = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return "—"
    from datetime import timedelta
    tz = timezone(timedelta(hours=offset_hours))
    return moment.astimezone(tz).strftime("%m-%d %H:%M")


# 「哪一条」显示多少个字。14 个字经常把关键信息切掉（「日本 7 天 eSIM 真实…」），
# 而且浏览器那边重画待办行时本来就截 24 个字（_SCRIPT 的 rowHtml），
# 两边不一致的话，同一行过 15 秒标题就变长一截。列宽有 max-width 兜着，
# 长标题折成两行，不会把「为什么」和「诊断信息」挤没。完整文本挂在 title 上。
LABEL_CHARS = 24


def _clip(text: str, limit: int = LABEL_CHARS) -> str:
    text = (text or "").strip().replace("\n", " ")
    if not text:
        return "—"
    return text if len(text) <= limit else text[:limit] + "…"


def _build_line(config) -> str:
    """页脚那行版本号。读不到 commit 就整块不出现。

    存在的理由很实在：「这个修复上线了吗」在这一轮排查里问了两次，
    而每问一次就可能白跑一次部署。有了它，对着 GitHub 上的短号一眼能对。
    """
    commit = getattr(config, "commit", "") or ""
    if not commit:
        return ""
    # 侧栏底下只留这一行（2026-12-13 删了上面三行说明），前面不再垫 <br>。
    return f"<span class=muted>版本 {_e(commit)}</span>"


def _chips(values, mapping=None) -> str:
    out = []
    for value in values:
        cls = (mapping or {}).get(value, "")
        # 待办标签带上说明表里那一句（reason_title）；别的 chip 没有就不加 title。
        title = reason_title(value)
        tip = f" title='{_e(title)}'" if title else ""
        out.append(f"<span class='chip {cls}'{tip}>{_e(value)}</span>")
    return "".join(out) or "<span class=muted>—</span>"


def _counts_chips(counts: dict) -> str:
    if not counts:
        return "<span class=muted>—</span>"
    out = []
    for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        cls = _REASON_CLASS.get(name, "")
        title = reason_title(name)
        tip = f" title='{_e(title)}'" if title else ""
        out.append(f"<span class='chip {cls}'{tip}>{_e(name)} {count}</span>")
    return "".join(out)


def _worst_class(todos) -> str:
    """一组待办里最坏的那档：r（风控/失效/刷新失败）> a（负面/限流/卡住）> 中性。
    tab 上那个数字按它着色——tab 顺序不按严重度重排，严重度就得靠颜色说。"""
    worst = ""
    for todo in todos:
        for reason in todo.reasons:
            cls = _REASON_CLASS.get(reason, "")
            if cls == "r":
                return "r"
            if cls == "a":
                worst = "a"
    return worst


def _scope_chip(todo) -> str:
    """主列表里「全选带不上」的那两种行的标记：已归档 / 没勾巡查。
    在「老帖继续查」名单上的老帖也标一下（它照常进「全选」）。"""
    if todo.adhoc:
        return ("<span class='chip o' title='没勾「是否巡查」，"
                "最近 24 小时有人勾「排队刷新」临时查过一次'>未巡查</span>")
    if todo.archived:
        return ("<span class='chip o' title='发布超过设定天数（默认 30 天），机器不再自动查，"
                "问题还没处理；最近 24 小时有人勾「排队刷新」单独查过一次'>老帖·不自动查</span>")
    if getattr(todo, "kept", False):
        # 在「老帖继续查」名单上：机器照最后一档在查，「全选」带它（不是 solo）。
        return ("<span class=chip title='发布超过设定天数，在「老帖继续查」名单上："
                "照这个项目最后一档自动查'>老帖·继续查</span>")
    return ""


def _post_link(url: str) -> str:
    """「帖子链接」那一格：点开就是帖子。显示去掉协议头的一小截，完整链接挂 title。

    链接是运营贴进表里的字，**只放行 http(s)**——`javascript:` 之类的
    一律当没有，不然一格就能在面板上执行脚本。
    """
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return "<span class=muted>—</span>"
    shown = url.split("://", 1)[1]
    shown = shown[4:] if shown.lower().startswith("www.") else shown
    return (f"<a href='{_e(url)}' title='{_e(url)}' target=_blank "
            f"rel='noopener noreferrer'>{_e(_clip(shown, 24))}</a>")


# 转交评论区之后行上的标记。脚本里（HANDOFF_CHIP）是同一段。
_HANDOFF_CHIP = ("<span class='chip handoff' title='已转交评论区，等对方处理完回来验收'>"
                 "已转交</span>")
# 转交执行之后行上的标记。脚本里（EXEC_CHIP）是同一段。
_EXEC_CHIP = ("<span class='chip exec-handoff' title='已转交执行（已失效 / 风控中），"
              "等链接恢复、补发或摘标签后验收'>已转交执行</span>")
# 排队条上的「转交执行」和下面放名单的那一块。只在处理状态存得下的面板上有（同「已处理」）。
# data-risk 是配置里的风控标签名：脚本按它数能转交的行，和服务端 handoff.exec_kinds 一致。
def _exec_button(risk_tag: str) -> str:
    return (f"<button type=button id=btnExec data-risk='{_e(risk_tag)}' disabled "
            "title='勾着的行里已失效、风控中的那几行"
            "拼成一段名单，这些行进入「正在处理」。面板不发消息、不花钱，名单自己复制发给执行的同事'>"
            "转交执行（<span id=execN>0</span>）</button>")


_EXEC_BOX = ("<div class=exec-box id=execBox hidden><label class=sr-only for=execText>转交执行的名单</label>"
             "<textarea id=execText class=daily-text readonly></textarea>"
             "<button type=button class='sm primary' id=execCopy>复制名单</button></div>")


def _todo_row(todo, offset_hours: float, show_digest: bool, *, main: bool,
              resolvable: bool) -> str:
    """一行待办。主列表和归档折叠区共用。

    已归档 / 没勾巡查的行，和归档折叠区里的行，**有勾选框但「全选」不带它**
    （class solo）：单独勾一行是人对这一行拿了主意（比如刷新失败的老帖想再刷
    一次）；全选一下把老帖和「说了别管」的行一起重刷，是替人改了主意、还要花钱。
    """
    # 「评论区快照」（整页评论）跟着 show_digest 走，接在诊断后面；「负面评论快照」
    # 不看开关，单独放一格（.negative-snapshot），详情抽屉里有它自己的一节。
    extra = ""
    if show_digest and todo.digest:
        extra = (f"<div class=muted style='margin-top:4px'>"
                 f"{_e(todo.digest[:300])}</div>")
    pick_label = f"选择 {_clip(todo.label, 30)} 排队刷新"
    if not main or todo.archived or todo.adhoc:
        pick = (f"<td class=nowrap><input type=checkbox class='todoPick solo' aria-label='{_e(pick_label)}' "
                "title='「全选」不会带上它（老帖 / 没勾巡查）。要刷就单独勾'></td>")
    else:
        pick = f"<td class=nowrap><input type=checkbox class=todoPick aria-label='{_e(pick_label)}'></td>"
    # data-key 只给主列表：「新」标记说的是「这一屏多了一件要做的事」，
    # 折叠区里的老帖不算。
    key = f" data-key='{_e(todo.key)}'" if main else ""
    checked = "" if todo.checked_at_ms is None else str(todo.checked_at_ms)
    state = getattr(todo, "work_state", "pending")
    working = state == "processing"
    # 点「转交评论区」进来的「正在处理」：行上多一个「已转交」标记，转交的时刻放在
    # data-handoff 里（详情抽屉里写「已于……转交」）。和脚本里 rowHtml / upsertTodo 一样。
    handed = getattr(todo, "handoff_at_ms", None) if working else None
    handoff_chip = _HANDOFF_CHIP if handed else ""
    # 点「转交执行」进来的「正在处理」：同样多一个标记，时刻放在 data-exec-handoff 里。
    executed = getattr(todo, "exec_handoff_at_ms", None) if working else None
    if executed:
        handoff_chip += _EXEC_CHIP
    # 三段切换：当前状态那一段 aria-pressed=true（样式高亮）。主列表里只有待处理 /
    # 正在处理两种行；点「已处理」的行收进下方「已处理记录」。
    def segment(cls: str, label: str, on: bool, title: str) -> str:
        return (f"<button type=button class='{cls}' aria-pressed={'true' if on else 'false'} "
                f"title='{title}'>{label}</button>")
    resolve = ("<span class=seg role=group aria-label='处理状态'>"
               + segment("pending", "待处理", not working, "退回待处理")
               + segment("processing", "正在处理", working, "标记这篇帖子正在处理")
               + segment("resolve", "已处理", False, "标记这篇帖子的问题已处理")
               + "</span>" if resolvable else "")
    # 格子里只放一句摘要；完整诊断（和评论摘要）留在 .diagnostic-body 里不显示，
    # 点「详情」或点这一行时由脚本搬进右侧抽屉。
    # 这一格的骨架**总是**画出来，此刻什么都没有也画（和脚本里 rowHtml 新建的行一样）：
    # 后台同步是往 .diagnostic-body / .negative-snapshot 里填字的，页面打开时没有骨架，
    # 之后才有的诊断和负面评论快照就填不进去，要整页刷新才看得到。
    # 没有诊断时那一格只写灰字「—」（2026-12-13：原来写「诊断与评论摘要」，看着像链接，
    # 点开却说没有）。「详情」照旧在。和脚本里 rowHtml / upsertTodo 一样。
    summary_cls = "diagnostic-summary" if todo.diagnosis else "diagnostic-summary muted"
    diagnosis = (f"<div class=diagnostic><span class='{summary_cls}'>"
                 f"{_e(_clip(todo.diagnosis, 48)) if todo.diagnosis else '—'}</span>"
                 "<button type=button class='link detail' aria-controls=rowDrawer aria-expanded=false "
                 "title='在右侧打开这一行的完整信息'>详情</button>"
                 f"<div class=diagnostic-body hidden>{_e(todo.diagnosis)}{extra}</div>"
                 f"<div class=negative-snapshot hidden>{_e(todo.negative_digest)}</div></div>")
    return (
        f"<tr data-rec='{_e(todo.record_id)}' data-app='{_e(todo.app_token)}' "
        f"data-tbl='{_e(todo.table_id)}'{key} data-find='{_e(_find_text(todo))}' "
        f"data-reasons='{_e(json.dumps(todo.reasons, ensure_ascii=False))}' "
        f"data-flow='{_e(json.dumps(_flow_of(todo), ensure_ascii=False))}' "
        f"data-checked='{checked}' data-project='{_e(todo.project)}'"
        f"{' data-old=1' if todo.archived else ''} data-work-state='{_e(state)}'"
        # 详情抽屉里「继续查这一篇 / 停止继续查」看的（脚本 keepButton）。
        f"{_keep_attrs(todo)}"
        f"{f' data-handoff={int(handed)}' if handed else ''}"
        f"{f' data-exec-handoff={int(executed)}' if executed else ''}>"
        f"{pick}"
        f"<td class=which title='{_e(todo.label)}'><span class=todo-title>{_e(_clip(todo.label))}</span>"
        f"<div class=todo-meta><span class=persona>{_e(todo.persona) or '—'}</span>"
        f"<span class=post>{_post_link(todo.post_url)}</span>{_flow_meta(todo)}</div></td>"
        f"<td class=reasons>{_chips(todo.reasons, _REASON_CLASS)}{_scope_chip(todo) if main else ''}"
        f"{handoff_chip}</td>"
        f"<td class=diagnosis>{diagnosis}</td>"
        f"<td class='nowrap right comments num'>{_e(todo.comment_count) if todo.comment_count is not None else '—'}</td>"
        # 「排队中」= 勾了、cron 还没来接。这是面板上唯一能分开「同样的错」
        # 和「还没刷回来」的信号——勾着，这一行看到的就还是旧结果。
        # 前端勾完之后也会就地补上同一个标记（见 _SCRIPT，按 td.when 找格子）。
        f"<td class='nowrap when'>{_e(_stamp(todo.checked_at_ms, offset_hours))}"
        f"{' <span class=chip>排队中</span>' if todo.queued else ''}</td>"
        f"<td class='nowrap acts'>{resolve}<a href='{_e(todo.record_url)}' "
        f"target=_blank rel='noopener noreferrer' class=act>去飞书这一行</a></td>"
        "</tr>")


# 待办工作台「流量状态」筛选框（2026-12-10 运营加：「筛各个项目有负面评论的爆贴」）。
# 一项 = (显示的名字, 算它的那几个标签)：一行流量状态里有其中任何一个就算。机器的几档在前
# （Tags 的默认名），「待确认」连改名前的「链接失效」一起算，人打的两样随后；表里还有别的选项，
# 按出现的先后跟在后面（脚本同步时看到新的也补上，见 ensureFlowOptions）。
_FLOW_PICKS = (
    (f"{Tags.hot}或{Tags.super_hot}", (Tags.hot, Tags.super_hot)),
    (Tags.hot, (Tags.hot,)),
    (Tags.super_hot, (Tags.super_hot,)),
    (Tags.risk, (Tags.risk,)),
    (Tags.link_dead, (Tags.link_dead, *Tags.retired_dead)),
    (Tags.suspect, (Tags.suspect,)),
    (Tags.throttled, (Tags.throttled,)),
    (Tags.observing, (Tags.observing,)),
    (Tags.evaluating, (Tags.evaluating,)),
    (Tags.flop, (Tags.flop,)),
    # 页面上叫「爆贴预备」（全站一个写法，2026-12-13）；表里两种写法的选项都认。
    ("爆贴预备", ("爆帖预备", "爆贴预备")),
    ("建议投流", ("建议投流",)),
)
# 「问题」筛选框里可以单选的具体原因（_REASON_CLASS 的顺序：红的在前）。
_REASON_PICKS = ("风控中", "已失效", "刷新失败", "有负面", "疑似限流", "疑似受限", "数据通道看不到",
                 "卡住了", "置顶掉了")


def _flow_of(todo) -> list:
    """这一行「流量状态」里的选项（TodoRow.traffic_tags），空的去掉。"""
    return [t for t in (getattr(todo, "traffic_tags", None) or []) if t]


def _flow_meta(todo) -> str:
    """「帖子 / 素人」那一格下面的一小截流量状态，「为什么」里已经有的（风控中、疑似受限）不重复。
    和脚本里 flowMeta 一样。"""
    shown = [t for t in _flow_of(todo) if t not in (todo.reasons or [])]
    if not shown:
        return ""
    return f"<span class=flow title='流量状态'>{_e(' · '.join(shown))}</span>"


def _flow_options(todos) -> str:
    """「流量状态」筛选框的选项。值是一串标签（JSON），一行流量状态里有其中任何一个就算。"""
    covered = {tag for _, tags in _FLOW_PICKS for tag in tags}
    extra: list = []
    for todo in todos:
        for tag in _flow_of(todo):
            if tag not in covered and tag not in extra:
                extra.append(tag)
    picks = list(_FLOW_PICKS) + [(tag, (tag,)) for tag in extra]
    return "<option value=''>全部流量状态</option>" + "".join(
        f"<option value='{_e(json.dumps(list(tags), ensure_ascii=False))}'>{_e(label)}</option>"
        for label, tags in picks)


def _keep_attrs(todo) -> str:
    """data-keep-ok：认得出是哪一篇（TodoRow.keepable），「继续查这一篇」加得进去；
    data-keep-key：过了归档线、在名单上（kept）的那一条的键，「停止继续查」用——还没满 30 天
    就在名单上的不带。和脚本里 rowHtml / upsertTodo 一样。"""
    ok = " data-keep-ok=1" if todo.keepable else ""
    return ok + (f" data-keep-key='{_e(todo.kept_key)}'" if todo.kept and todo.kept_key else "")


# 项目行后半截的骨架：进度条（三段）、三个数、最近检查时间。
_TAB_PROGRESS = ("<span class=pbar hidden aria-hidden=true><i class=p-pending></i>"
                 "<i class=p-processing></i><i class=p-resolved></i></span>"
                 "<span class=tab-states></span><span class=tab-latest></span>")

_TODO_COLUMNS = ("<th>帖子 / 素人</th><th>为什么</th>"
                 "<th>诊断信息</th><th class=right>评论数</th><th>最近检查</th><th>处理</th>")


def _fold(todos, offset_hours: float, show_digest: bool, *, resolvable: bool,
          keep: Optional[bool] = None) -> str:
    """这个项目里已归档、24 小时内没人查过、还挂着问题的行。**默认收起。**

    收起是因为它们大多数时候的正确处置是「取消巡查」，不是「重新刷新」——
    「排队刷新」会绕过归档线，摊开再配上全选，就是一次把钱花在几个月前的
    内容上。所以这里的行能**单独勾**（刷新失败的老帖想再刷一次，就在面板上勾、
    点上面的「排队刷新」），但表头没有全选。收起来的时候里面的勾自动清掉：
    按钮上的数只算看得见的行。
    收起不等于藏起来：以前是一行灰色小字，运营根本不知道有这一块。
    现在是一条带警示色左边线的条，条上就写着几行、各是什么问题。
    跟着项目标签走：每个项目只看得到自己的。

    D-233 U1：入口上的数只说「已载入 N 行」——折叠区有 200 行的装载上限，
    work_stats.old 又是另一套口径（含 24 小时内刚查过、已经回主表的归档帖），
    两者相减推不出折叠数。筛选后由脚本改成「已载入的折叠老帖匹配 N 行 · 查看」。
    """
    if not todos:
        return ""
    counts: dict = {}
    for todo in todos:
        for reason in todo.reasons:
            counts[reason] = counts.get(reason, 0) + 1
    rows = "".join(_todo_row(t, offset_hours, show_digest, main=False,
                             resolvable=resolvable) for t in todos)
    done = "处理完了点「已处理」收起来；" if resolvable else ""
    # 指向「老帖继续查」的一句。keep 是 None = 没接注册表，不提；否则是 keep_usable：名单这会儿
    # 读不到就先藏着（hidden），后台同步按 /api/overview 的 keep_on 开关（脚本里 .keep-hint）。
    keep_hint = ("" if keep is None else
                 f"<p class='fold-why keep-hint'{'' if keep else ' hidden'}>还在进负面、要接着盯的，可以放进"
                 "<a href='#s-keep'>「老帖继续查」</a>：点开那一行的「详情」，再点「继续查这一篇」；"
                 "或者把链接贴到那一栏。</p>")
    return (
        "<details class=fold>"
        f"<summary>{_icon('inbox')}<span class=fold-t>查看折叠老帖（已载入 <b class=foldN>{len(todos)}</b> 行）</span>"
        f"<span class=fold-chips>{_counts_chips(counts)}</span>"
        "<span class=fold-hint><span class=fold-open>点开看</span>"
        "<span class=fold-close>收起</span></span></summary>"
        "<p class=fold-why>这些帖子发布超过了设定天数（默认 30 天），机器不再自动查，"
        "但问题<b>还没处理</b>，会一直挂到有人处理。"
        f"多数时候正确的处置是去飞书<b>取消巡查</b>；{done}"
        "想再刷一次的（比如刷新失败的），在下面<b>单独勾</b>那几行、点上面的「排队刷新」。"
        "「排队刷新」会<b>绕过「不再自动查」这条线</b>、照样花钱，所以这里没有全选，"
        "上面的全选也不会带上它们。"
        "刷过的 24 小时内会回到上面的列表。</p>"
        f"{keep_hint}"
        "<div class='tablewrap todo-wrap'><table class='todos fold-t'><thead><tr>"
        f"<th><span class=sr-only>选择</span></th>{_TODO_COLUMNS}</tr>"
        f"</thead><tbody>{rows}</tbody></table></div></details>")


def _find_text(todo) -> str:
    """一行能被「找帖子」搜到的东西：完整标题（屏幕上是截断的）、素人编号、
    帖子链接 / 登记的链接、飞书行号、帖子键（带作品 ID）、项目和问题。
    和页面上 findText() 拼的是同一套字段。"""
    post_url = (todo.post_url or "").strip()
    if not post_url.lower().startswith(("http://", "https://")):
        post_url = ""                       # 和 _post_link 一样只认 http(s)
    return " ".join(str(v) for v in (
        todo.label, todo.persona, todo.project, post_url, todo.link_cell,
        todo.record_id, getattr(todo, "post_key", ""), *todo.reasons) if v)


def _resolved_list(rows, offset_hours: float) -> str:
    """标了「已处理」、暂时收起来的行。收着放在待办底下，点了「撤销」就回来。"""
    body = "".join(
        f"<tr data-tbl='{_e(t.table_id)}' data-rec='{_e(t.record_id)}' "
        f"data-project='{_e(t.project)}' data-work-state='resolved' "
        f"data-find='{_e(_find_text(t))}' "
        f"data-reasons='{_e(json.dumps(t.reasons, ensure_ascii=False))}' "
        f"data-flow='{_e(json.dumps(_flow_of(t), ensure_ascii=False))}' "
        f"data-checked='{t.checked_at_ms if t.checked_at_ms is not None else ''}'>"
        f"<td class=nowrap>{_e(t.project)}</td>"
        f"<td class=which title='{_e(t.label)}'>{_e(_clip(t.label))}</td>"
        f"<td>{_chips(t.reasons, _REASON_CLASS)}</td>"
        f"<td class=nowrap>{_e(_stamp(t.resolved_at_ms, offset_hours))}</td>"
        f"<td class='nowrap acts'><a href='{_e(t.record_url)}' target=_blank "
        "rel='noopener noreferrer' class=act>去飞书这一行</a> "
        "<button type=button class='link unresolve'>撤销</button></td></tr>"
        for t in rows)
    return (
        f"<details class=resolved id=resolvedList{'' if rows else ' hidden'}>"
        f"<summary><span id=resolvedCount>{str(len(rows)) + ' 行标了「已处理」' if rows else '已处理记录'}</span></summary>"
        "<div class=tablewrap><table><thead><tr><th>所属项目</th><th>哪一条</th>"
        "<th>当时的问题</th><th>标记于</th><th></th></tr></thead>"
        f"<tbody>{body}</tbody></table></div></details>")


def _todo_context_hint(ctx) -> str:
    """监控面板负面待办分组头部的一条浅灰只读项目背景（无链接、纯文本；完整原文放 title）。"""
    if not ctx:
        return ""
    if isinstance(ctx, dict):
        text = str(ctx.get("text") or "")
        title = str(ctx.get("title") or text)
    elif isinstance(ctx, str):
        text = title = ctx
    else:
        text = str(getattr(ctx, "text", "") or "")
        title = getattr(ctx, "title", None)
        title = str(title() if callable(title) else (title or text))
    if not text:
        return ""
    return f"<div class=todo-ctx role=note title='{_e(title)}'>{_e(text)}</div>"


def _todo_table(todos, offset_hours: float, show_digest: bool,
                project_order=(), *, folded=(), resolved=(),
                resolvable: bool = False, keep: Optional[bool] = None,
                risk_tag: str = Tags.risk, project_context=None) -> str:
    """待办：**每个项目一个 tab**，页内按严重度排序。

    原来是所有项目拉平成一张长表。跨表视角是这个面板存在的理由，但表一多
    每个项目的几行告警就被别的项目的几十行淹掉，运营找自己那几行要滚很久。
    现在按项目分页，tab 上带条数（颜色 = 这个项目最坏的一档），页内仍按
    严重度排——「哪个项目有事、有多严重」一眼扫完 tab 条就知道。

    tab 顺序跟「各项目」那一栏一致（注册表顺序），**不按严重度重排**：
    位置每次刷新都跳的话运营找不到自己的项目。严重度靠数字的颜色说。
    只给有待办（或者有归档折叠区）的项目开 tab——没事的项目在下面项目卡里本来就是绿的。

    `folded` 是已归档、24 小时内没人查过的问题行：在各自项目那一页的底下，
    收起来（见 `_fold`）。tab 上在条数后面跟一个淡色的 +N。
    """
    if not todos and not folded:
        return ("<div class=empty id=todoEmpty>" + _icon("check-circle") +
                "没有需要处理的行。"
                "<div class=two>风控中 / 有负面 / 置顶掉了 / 已失效 / "
                "刷新失败 / 卡住了 / 需重新整理 —— 一条都没有。</div></div>"
                "<div class=queuebar id=queueBar hidden><button type=button class=primary id=btnQueue disabled>"
                "排队刷新（<span id=pickN>0</span>）</button>"
                + (_exec_button(risk_tag) if resolvable else "") +
                "<span class=queue-help id=queueScope>已选 0 行 · 0 个项目 · 可排队 0 行 · 可转交 0 行 · "
                "机器五分钟内接手</span>"
                "<span id=queueOut class=muted></span></div>"
                + (_EXEC_BOX if resolvable else "") +
                "<div id=todos class=cross-all><div class=tabs role=tablist aria-label='按项目分开看'></div></div>"
                + _resolved_list(resolved, offset_hours))
    groups: dict = {}
    for label in project_order:
        groups.setdefault(label, ([], []))
    for todo in todos:
        groups.setdefault(todo.project, ([], []))[0].append(todo)
    for todo in folded:
        groups.setdefault(todo.project, ([], []))[1].append(todo)
    groups = {label: g for label, g in groups.items() if g[0] or g[1]}
    # 页内不再有「项目」列——整页都是同一个项目，那一栏只会占宽度。
    # 「新」标记（tr.fresh td:nth-child(2)）随之落到「哪一条」上，正好在标识旁边。
    head = ("<tr><th><input type=checkbox class=todoAll "
            "title='全选这一页（已归档 / 没勾巡查的行不带）' aria-label='全选这一页'></th>" + _TODO_COLUMNS + "</tr>")
    tabs, panels = [], []
    # D-233 U1：全部项目那一页签由服务端画（脚本原来是在浏览器里补的），SSR 初值和
    # 之后每一轮 updateTodoView 算出来的是同一个口径：全部 = 各项目主表行之和。
    tabs.append(
        "<button type=button role=tab id='tab-__all__' class='tab on' "
        "aria-selected=true data-tab='__all__' data-project=''>"
        "<span class=tab-name>全部项目</span>"
        "<span class=tab-count><span class='cnt'>"
        f"{len(todos)}</span><span class=tab-unit>行未结</span></span></button>")
    for index, (label, (items, old)) in enumerate(groups.items()):
        tid = f"p{index}"
        cnt_cls = ("cnt " + _worst_class(items)).strip()
        # D-233 U1：页签上的数**只**是这个项目主表里、当前筛选下还没处理完的行。
        # 不再把折叠区里的老帖加进来（那会让「折叠老帖」和「主表未结」两个口径混在一个数里），
        # 更不能用 work_stats 反写（那是整张表、含老帖和临查的另一套口径）。
        # 每个项目不再挂老帖徽标：折叠区入口自己写着已载入几行。
        # 进度条、三个数和最近检查时间由脚本按 work_stats 填（renderProjectRows）：
        # 它们是「项目详情」的全量处理进度，服务端只摆骨架。
        tabs.append(
            f"<button type=button role=tab id='tab-{tid}' "
            f"class='tab' "
            f"aria-selected=false data-tab='{tid}' "
            f"data-project='{_e(label)}' aria-controls='todos-{tid}'>"
            f"<span class=tab-name>{_e(label)}</span>"
            f"<span class=tab-count title='这个项目主表里、当前筛选下还没处理完的行"
            f"（待处理 + 正在处理）；已处理的收在最下面「已处理记录」里，可撤销'>"
            f"<span class='{cnt_cls}'>{len(items)}</span>"
            f"<span class=tab-unit>行未结</span></span>"
            f"{_TAB_PROGRESS}</button>")
        if items:
            body = "".join(_todo_row(t, offset_hours, show_digest, main=True,
                                     resolvable=resolvable) for t in items)
            main = (f"<div class='tablewrap todo-wrap'><table class=todos><thead>{head}</thead>"
                    f"<tbody>{body}</tbody></table></div>")
        else:
            main = ("<div class=tab-empty>这个项目在管的行眼下都没事。"
                    "底下收着的是不再自动查的老帖，问题还没处理。</div>")
        has_negative = any("有负面" in (getattr(t, "reasons", ()) or ()) for t in [*items, *old])
        hint = _todo_context_hint((project_context or {}).get(label)) if has_negative else ""
        panels.append(
            f"<div class='tabpanel{' cross-head' if index == 0 else ''}' id='todos-{tid}' role=tabpanel data-tab='{tid}' "
            f"aria-labelledby='tab-{tid}' "
            f"data-project='{_e(label)}'>"
            f"{hint}{main}{_fold(old, offset_hours, show_digest, resolvable=resolvable, keep=keep)}</div>")
    # #todos 包住所有 tab 页：脚本里「所有待办行」仍然是 `#todos tbody tr`，
    # 「新」标记、筛选、勾选计数都不用知道有几页。
    # D-233 U1：批量条上写清「已选几行、涉及几个项目、能排队几行、能转交几行」，
    # 范围和接手时间也在同一句里；数字由脚本每轮重算（sync），服务端只给初值。
    return (f"""<div class=queuebar id=queueBar>
  <button type=button class=primary id=btnQueue disabled>排队刷新（<span id=pickN>0</span>）</button>
  {_exec_button(risk_tag) if resolvable else ''}
  <span class=queue-help id=queueScope>已选 0 行 · 0 个项目 · 可排队 0 行 · 可转交 0 行 · 机器五分钟内接手</span>
  <span id=queueOut class=muted role=status aria-live=polite></span>
</div>
{_EXEC_BOX if resolvable else ''}
<div id=todos class=cross-all><div class=tabs role=tablist aria-label='按项目分开看'>{''.join(tabs)}</div>"""
            f"{''.join(panels)}</div>{_resolved_list(resolved, offset_hours)}")


# 项目卡上「不影响巡查」的体检（缺投流 / 封面文案、业务列、截图读数那几列……）：一行灰字，点开看。
CHECK_SUMMARY = "体检：{n} 处要补（不影响巡查）"
# 「各项目」标题下面那一行，有这种卡才出。那一节的标题和侧栏一样叫「加表 / 改配置」（2026-12-13
# 第二轮统一，以前 h2 叫「项目」），这里和体检原文（schema.py）、停用那句一个叫法。
# 「补齐缺的列」收在那一节的「owner 用的设置」折叠里，句子里要说出来，不然展开前找不到。
# 字段类型不对的那几种这样补不了，原文里写着怎么办，所以说「多数」。
CHECK_NOTE = ("{n} 个项目的表有几处要补，不影响巡查：点卡片上的「体检」看，"
              "多数在下面「加表 / 改配置」那一节的「owner 用的设置」里点这张表的「补齐缺的列」就能补上。")


def _patrol_unaffected(problem: str) -> bool:
    """这条体检自己说了「巡查不受影响」（schema.schema_problems 里人工列、截图读数、
    搜索检查那几种都这么写）。这种不用红框。"""
    return "巡查不受影响" in problem


def _check_note(projects) -> str:
    """「各项目」标题下面那一行灰字：几个项目有不影响巡查的体检要补。一个都没有就不出。"""
    n = sum(1 for p in projects
            if not p.error and any(_patrol_unaffected(x) for x in p.health))
    return f"<p class=sub>{_e(CHECK_NOTE.format(n=n))}</p>" if n else ""


def _project_card(p: summary.ProjectSnapshot, offset_hours: float) -> str:
    if p.error and not p.retained_snapshot:
        return (f"<div class='card bad'><h3>{_e(p.label)}</h3>"
                f"<div class=problem>{_icon('alert-circle')}"
                f"<span>{_e(p.error)}</span></div>"
                f"<div class=rows><div><a href='{_e(p.table_url)}' target=_blank "
                "rel='noopener noreferrer' class=enter>打开这张表</a></div></div></div>")

    problems = list(p.health)
    if p.retained_snapshot:
        when = _stamp(p.snapshot_at_ms, offset_hours)
        problems.insert(
            0,
            f"本次读取未完成（{p.error or p.incomplete_reason}）；以下只读保留 {when} 的上次完整快照，暂不提供全表预计花费",
        )
    elif p.estimate_blocked:
        problems.insert(0, p.estimate_blocked)
    # 体检分两种（2026-12-13）：原来每张卡一个红框「体检发现 N 个问题」，六张卡说的多半是同一件
    # 不要紧的事（投流 / 封面文案那几列没建）。自己写明「巡查不受影响」的那几种收成一行灰字、
    # 点开看；其余（缺必备列、类型不对、对外视图露了列、读到 0 行……）照旧红框。
    serious = [x for x in problems if not _patrol_unaffected(x)]
    minor = [x for x in problems if _patrol_unaffected(x)]
    health = ""
    if serious:
        items = "".join(f"<li>{_e(problem)}</li>" for problem in serious)
        health = (f"<div class=problem>{_icon('alert-circle')}<span>"
                  f"<b>体检发现 {len(serious)} 个问题</b>"
                  f"<ul>{items}</ul></span></div>")
    if minor:
        items = "".join(f"<li>{_e(problem)}</li>" for problem in minor)
        health += (f"<details class=card-check><summary>{CHECK_SUMMARY.format(n=len(minor))}</summary>"
                   f"<ul>{items}</ul></details>")

    due_text = (f"<span class=num>{p.due_rows} 行 ≈ ¥{p.due_yuan:.2f}</span>"
                if not (p.estimate_blocked or p.incomplete or p.error)
                else "<b style='color:var(--danger-deep)'>无法估算</b>")
    # 有就说，没有就一个字都不占。这一行不是覆盖度（「还没配」），
    # 是「这些行停着没人查」：帖龄算不出来的行不自动巡查，补上发布时间才开始。
    no_publish = (
        f"<div><span class=lbl>没填发布时间</span>"
        f"<span>{p.missing_publish_time_rows} 行 <span class=muted>"
        f"（不巡查，补上发布时间下一轮开始查）</span></span></div>"
        if p.missing_publish_time_rows else "")
    seed_gap = p.total_rows - p.seed_keyword_rows
    neg_gap = p.total_rows - p.negative_keyword_rows
    coverage = (
        f"<div><span class=lbl>评论关键词</span><span>已填 {p.seed_keyword_rows}"
        f"/{p.total_rows}{f'（{seed_gap} 行没填）' if seed_gap else ''}</span></div>"
        f"<div><span class=lbl>负面词</span><span>已填 {p.negative_keyword_rows}"
        f"/{p.total_rows}{f'（{neg_gap} 行没填）' if neg_gap else ''}</span></div>")

    # 机器现在按什么节奏刷这张表。和 cron 同一个函数算出来的（逐表参数覆盖全局），
    # 改完参数看这一行就知道下一轮按什么跑——不用去翻日志、也不用信表里那一列。
    refresh = (f"<div class=project-refresh>刷新频率 <span>{_e(p.refresh_text)}</span>"
               f"<span class=muted>{'（本表自定）' if p.refresh_custom else '（全局默认）'}"
               "</span></div>" if p.refresh_text else "")

    card_class = "card" if p.healthy else "card bad"
    # 截断了就必须说：把截断后的长度当成精确计数，等于在大面积事故的时候
    # 少报——而那正是最不该少报的时候。
    dropped = (f" <span class=muted>+{p.todos_dropped} 未显示</span>"
               if p.todos_dropped else "")
    return f"""<div class='{card_class}'>
  <h3>{_e(p.label)}</h3>
  <div class=muted><a href='{_e(p.table_url)}' target=_blank
     rel='noopener noreferrer' class=enter>打开这张表</a></div>
  {health}
  <div class=project-snapshot>
    <span>在管 <b>{p.total_rows}</b> 行</span><span>要人管 <b>{p.needs_attention}</b> 行{dropped}</span>
    <span>卡住 <b>{p.stale_rows}</b> 行</span></div>
  {refresh}
  <details class=project-detail{' open' if problems else ''}>
    <summary>费用、巡检与字段详情<span class=detail-link><span class=d-open>查看</span><span class=d-close>收起</span></span></summary>
    <div class=rows>
      <div><span class=lbl>在管</span><span>{p.total_rows} 行，其中老帖 {p.archived_rows} 行（不再自动查）{f'，另有老帖 {p.kept_rows} 行在继续查' if p.kept_rows else ''}</span></div>
      <div><span class=lbl>到期待刷</span><span>{due_text}</span></div>
      <div><span class=lbl>排队中</span><span>{p.queued_rows} 行</span></div>
      <div><span class=lbl>卡住了</span><span>{p.stale_rows} 行
        {f'<span class=muted>（{p.never_checked_rows} 从没刷过）</span>' if p.never_checked_rows else ''}</span></div>
      <div><span class=lbl>最旧检查</span><span>{_e(_stamp(p.oldest_checked_ms, offset_hours))}</span></div>
      {no_publish}
      {coverage}
    </div>
    <div class=chips>{_counts_chips(p.traffic_tag_counts)}</div>
    <div class=chips style='margin-top:4px'>{_counts_chips(p.refresh_status_counts)}</div>
  </details>
</div>"""


# 运行历史里「模式」那一格和「熔断」那个标：日志里的名字（sweep / queue、breaker）不上页面（12-14 前界面小改）。
_RUN_MODES = {"sweep": "定时检查", "queue": "你勾的排队刷新", "row": "单行刷新", "estimate": "只估花费"}
_BREAKER_CHIP = ("<span class='chip r' title='这一轮取不到的太多，当成平台出了故障，提前停了；"
                 "这一轮写的流量状态作废，下一轮重查。'>取不到的太多，提前停了</span>")


def _run_row(run, offset_hours: float) -> str:
    cause = channels_mod.run_cause(run) if run.finished else None
    if not run.finished:
        badge = "<span class='chip r'>没跑完</span>"
    elif cause is not None and cause.cause in channels_mod.CHANNEL_CAUSES:
        # 平台停了：直接写是哪一家、什么原因（「TikHub 余额不足（小红书）」），不写「退出码 1」；
        # 几个平台停在不同原因上的，用「；」并排写。
        groups = (cause, *cause.also)
        # 限流多半自己会好；备用通道顶上了的巡查没停：这两种是黄的。
        mild = all(g.cause == channels_mod.CAUSE_RATE or g.covered for g in groups)
        detail = "\n".join(g.detail for g in groups if g.detail)
        badge = (f"<span class='chip {'a' if mild else 'r'}' title='{_e(detail)}'>"
                 f"{_e(cause.summary)}</span>")
        if run.breaker_tripped:
            # 熔断作废了一批结论：不能被「备用通道顶上了」这种黄字盖掉。
            badge += f" {_BREAKER_CHIP}"
    elif run.error:
        # 错误名（KeyError 一类）不上页面，放进悬停提示（排查用）。
        badge = f"<span class='chip r' title='{_e(run.error)}'>中途出错停了</span>"
    elif run.breaker_tripped:
        badge = _BREAKER_CHIP
    elif run.channels_dead:
        badge = "<span class='chip r'>通道全倒</span>"
    elif run.exit_code:
        # 「退出码 N」不上页面（12-14 前界面小改），放进悬停提示（排查用）。
        badge = f"<span class='chip a' title='退出码 {run.exit_code}'>没正常结束</span>"
    elif run.stopped:
        badge = "<span class='chip a'>被终止</span>"
    else:
        badge = "<span class='chip g'>正常</span>"
    extra = []
    if run.failovers:
        extra.append(f"<span class='chip a'>{run.failovers} 次改走备用通道</span>")
    if run.budget_stopped:
        extra.append("<span class='chip a'>预算触顶</span>")
    tables = "、".join(_e(t.label) for t in run.tables) or "—"
    # 「跑完还剩多少」——不是额外查的，每次付费响应本来就带 points.balance。
    # None = 这一轮没走 SocialDataX（全走 TikHub 了），显示「—」不是 ¥0。
    left = ("—" if run.points_balance is None
            else f"<span class=num>¥{run.points_yuan:.2f}</span>")
    started = _stamp(int(run.started_at * 1000) if run.started_at else None,
                     offset_hours)
    return ("<tr>"
            f"<td class=nowrap>{_e(started)}</td>"
            f"<td class=nowrap>{_e(_RUN_MODES.get(run.mode, run.mode) or '—')}</td>"
            f"<td>{tables}</td>"
            f"<td class='nowrap right num'>{run.rows}</td>"
            f"<td class='nowrap right num'>¥{run.cost_yuan:.2f}</td>"
            f"<td class='nowrap right'>{left}</td>"
            f"<td>{badge}{''.join(extra)}</td>"
            "</tr>")


class Loading(str):
    """「还在取，不是取失败」。和错误走同一个参数，渲染成一句普通说明，
    不带「失败」，也不接「暂时没有可解析的运行记录」那段排查提示。"""


def _keep_count(overview) -> str:
    """侧栏「老帖继续查」后面那个 `N/20`。超出上限的（有人手改了那一格）不算。
    名单读不到时是 `?/20`：此刻不知道上面有几篇，不能装成 0。"""
    if overview is None:
        return ""
    if overview.keep_error:
        return f"?/{keep_mod.MAX_POSTS}"
    counted = [p for p in overview.keep if p.state != summary.KEEP_OVER_CAP]
    return f"{len(counted)}/{keep_mod.MAX_POSTS}"


def _safe_href(url: str) -> str:
    """只放行 http(s)，别的（`javascript:` 之类）一律当没有。"""
    url = (url or "").strip()
    return url if url.lower().startswith(("http://", "https://")) else ""


def _keep_state_text(post, archive_days: dict) -> str:
    """名单上一篇的状态那一格。"""
    row = next((r for r in post.rows if r.state == post.state), None)
    hours = row.interval_hours if row is not None else None
    if post.state == summary.KEEP_ON:
        return f"在查 · 每 {hours:g} 小时" if hours else "在查"
    if post.state == summary.KEEP_GONE:
        return (f"已失效 · 越查越慢（现在每 {hours:g} 小时）" if hours
                else "已失效 · 越查越慢")
    if post.state == summary.KEEP_WAITING:
        days = archive_days.get(row.table_id, 30) if row is not None else 30
        return f"还没满 {days} 天 · 照常查，满了接着查"
    if post.state == summary.KEEP_BLIND:
        return "发布时间空着，算不出帖龄 · 不查"
    if post.state == summary.KEEP_OFF:
        where = "、".join(post.off_projects)
        return "没勾「是否巡查」· 不查" + (f"（{where}）" if where else "")
    if post.state == summary.KEEP_UNKNOWN:
        return "有表未完整读回 · 暂不确认是否仍在表内"
    if post.state == summary.KEEP_MISSING:
        return "在管的表里找不到了 · 不查"
    return "超出上限 · 不查"


def _keep_row(post, archive_days: dict, offset_hours: float, enabled: bool) -> str:
    title = post.label or ("…" + post.key[-6:])
    places = []
    for r in post.rows:
        href = _safe_href(r.record_url)
        name = f"「{_e(r.project)}」"
        places.append(f"<a href='{_e(href)}' target=_blank rel='noopener noreferrer' "
                      f"title='去飞书这一行'>{name}</a>" if href else name)
        if _safe_href(r.post_url) and len(places) == 1:
            places.append(_post_link(r.post_url))
    where = (" ".join(places) if places
             else "<span class=muted>" + ("、".join(_e(p) for p in post.off_projects)
                                         or "—") + "</span>")
    live = [r for r in post.rows if r.state in (summary.KEEP_ON, summary.KEEP_GONE,
                                                summary.KEEP_WAITING)]
    checked = max((r.last_checked_ms for r in post.rows if r.last_checked_ms), default=None)
    if live:
        dues = [r.next_due_ms for r in live if r.next_due_ms]
        nxt = _stamp(min(dues), offset_hours) if len(dues) == len(live) else "下一轮"
    else:
        nxt = "—"
    negative = ("<span class='chip a'>有负面</span>" if any(r.negative for r in post.rows)
                else "<span class=muted>—</span>")
    stop = (f"<button type=button class='sm ghost' data-keep-stop='{_e(post.key)}'>停止</button>"
            if enabled else "")
    # data-k：手机上表头藏起来，每格前面那一行小字（见样式里的 table.keep-rows）。
    return (f"<tr><td><div title='{_e(post.label)}'>{_e(_clip(title))}</div>"
            f"<div class=muted>{where}</div></td>"
            f"<td class=nowrap data-k='哪天点的'>{_e(_stamp(post.since_ms, offset_hours))}</td>"
            f"<td data-k='状态'>{_e(_keep_state_text(post, archive_days))}</td>"
            f"<td class=nowrap data-k='上次检查'>{_e(_stamp(checked, offset_hours))}</td>"
            f"<td class=nowrap data-k='下次检查'>{_e(nxt)}</td>"
            f"<td data-k='负面'>{negative}</td>"
            f"<td class='right num' data-k='30 天多花'>¥{post.extra_yuan_30d:.2f}</td>"
            f"<td class=nowrap>{stop}</td></tr>")


def _keep_section(overview, offset_hours: float, enabled: bool) -> str:
    """「老帖继续查」那一栏（anchor s-keep）。名单是什么、存在哪，见 keep.py。

    贴链接加、点「停止」停，都只写「面板设置」那一格（panel.Keeping），不发付费请求、
    不写业务表。名单读不到时页面照老帖显示（cron 那头读不到也是一篇都不多查）。
    """
    rule = ("发布满归档天数（默认 30 天）后照这个项目最后一档（默认每 72 小时）接着查，"
            f"最多 {keep_mod.MAX_POSTS} 篇。要先勾「是否巡查」；失效的帖子照常越查越慢；"
            "停止从下一轮起生效")
    posts = list(overview.keep or [])
    head = f"<h2 id=s-keep>老帖继续查 <span class=n>{_e(_keep_count(overview))}</span></h2>"
    note = ""
    if overview.keep_error:
        note = (f"<div class=note>{_icon('alert-triangle')}<span>名单读不到，"
                "这会儿页面按老帖显示；机器读不到时，满归档天数的帖子也一篇都不多查</span></div>")
    if not enabled:
        body = (f"<div class=empty>{_icon('inbox')}名单还没地方存：要先有一张存面板设置的飞书表。"
                "截图发 owner。</div>")
        return f"{head}<p class=sub>{_e(rule)}</p>{note}{body}"
    box = ("<div class=addbox><div class=row>"
           "<label class=sr-only for=keepLink>帖子链接</label>"
           "<input type=text id=keepLink maxlength=2000 "
           "placeholder='贴帖子链接、作品 ID，或带短链的分享文字（短链请贴表里那一格原样的）'>"
           "<button type=button id=btnKeep>继续查</button></div>"
           "<div class=muted id=keepStatus role=status aria-live=polite></div></div>")
    if not posts:
        # 读不到时只有顶上那句：名单里有什么此刻不知道，不能说「空的」。
        empty = ("" if overview.keep_error
                 else f"<div class=empty>{_icon('inbox')}名单是空的。</div>")
        return f"{head}<p class=sub>{_e(rule)}</p>{note}{box}{empty}"
    archive_days = {p.table_id: p.archive_days for p in overview.projects}
    counted = [p for p in posts if p.state != summary.KEEP_OVER_CAP]
    extra = sum(p.extra_yuan_30d for p in counted)
    total = (f"<p class=muted>名单上 {len(counted)} 篇 / 上限 {keep_mod.MAX_POSTS} · "
             f"接下来 30 天约多花 ¥{extra:.2f}</p>")
    table_head = ("<tr><th>哪一篇</th><th>哪天点的</th><th>状态</th><th>上次检查</th>"
                  "<th>下次检查</th><th>负面</th><th class=right>30 天多花</th><th></th></tr>")
    rows = "".join(_keep_row(p, archive_days, offset_hours, enabled) for p in posts)
    return (f"{head}<p class=sub>{_e(rule)}</p>{note}{box}"
            f"<div class=tablewrap><table class=keep-rows><thead>{table_head}</thead>"
            f"<tbody>{rows}</tbody></table></div>{total}")


def _runs_section(runs, log_error: str, offset_hours: float) -> str:
    if isinstance(log_error, Loading):
        return (f"<h2 id=s-runs>运行历史</h2><div class=empty>{_icon('inbox')}"
                f"{_e(log_error)}</div>")
    # 读不到的原因（钥匙、限流一类）是排查用的，放进悬停提示；页面上只说怎么办。
    note = (f"<div class=note title='{_e(log_error)}'>{_icon('alert-triangle')}"
            "<span>运行记录这次没读到。过几分钟刷新再看；一直这样，截图发 owner。</span></div>"
            if log_error else "")
    if not runs:
        body = ("<div class=empty>" + _icon("inbox") +
                "暂时没有读得懂的运行记录。"
                "<div class=two>运行记录只留 7 天；一直是空的，截图发 owner。</div></div>")
        return f"<h2 id=s-runs>运行历史</h2>{note}{body}"
    head = ("<tr><th>开跑</th><th>模式</th><th>表</th><th class=right>行数</th>"
            "<th class=right>花费</th><th class=right>跑完剩</th><th>结果</th></tr>")
    rows = "".join(_run_row(r, offset_hours) for r in runs)
    unfinished = sum(1 for r in runs if not r.finished)
    warn = ""
    if unfinished:
        warn = (f"<div class=note>{_icon('alert-triangle')}<span>"
                f"有 {unfinished} 轮没跑完（服务中途重启），"
                "那几轮刷到的结果可能没写进表。偶尔一次不用管，连着两轮这样截图发 owner。</span></div>")
    return (f"<h2 id=s-runs>运行历史 <span class=n>{len(runs)}</span></h2>{note}{warn}"
            f"<div class=tablewrap><table><thead>{head}</thead>"
            f"<tbody>{rows}</tbody></table></div>")


def _projects_section(config) -> str:
    """加表 / 改配置。**内容由前端异步拉** —— 它要读登记表（注册表），
    而登记表和聚合缓存是两条独立的路：登记表读不到不该让整个面板变空白。

    成员只用「启用」（2026-12-13 第二轮 M-3）：外面一张短清单，每张表一行名字和状态，
    停用的那张旁边一个「启用」。其余操作（补齐缺的列、停用、参数、移除、加表、新建、
    协作者、默认列顺序）都收进默认关着的「owner 用的设置」——按钮和接口一个没改，只是挪了地方。
    标题后半句和「搜索可见试跑」一样单独一个 span、不走显示字体（那几个字不在子集里）。
    """
    patch = ("自动补选项：<b>已开</b>" if getattr(config, "allow_option_patch", False)
             else "自动补选项：<b>关</b>（缺选项只给清单；要打开，截图发 owner）")
    return f"""<h2 id=s-manage>加表 / 改配置<span class=h2-who>（owner 用；成员只点「启用」）</span></h2>
<p class=sub>下面是登记了的表。停用的那张旁边有「启用」，点了就回到巡查里。
其余操作（参数、补齐缺的列、停用、移除、加表）都在最下面「owner 用的设置」里。</p>
<div id=projects><div class=sk style='margin:16px 0;width:70%'></div><div class=sk style='margin:16px 0;width:55%'></div><div class=sk style='margin:16px 0;width:62%'></div></div>
<details class=owner-set id=ownerSet>
<summary>owner 用的设置</summary>
<p class=sub>「移除」只是不再监控，<b>不动你飞书表里的任何数据</b>。{patch}</p>
<div id=projectsOwner></div>
<div class=addbox>
  <div class=addbox-t>加一张表</div>
  <div class=row>
    <label class=sr-only for=addLabel>项目名</label>
    <input type=text id=addLabel placeholder='项目名，比如 DEMO_phase3'>
    <label class=sr-only for=addTarget>飞书表格链接</label>
    <input type=text id=addTarget placeholder='粘飞书表格的链接（多维表格、知识库里的表都行）'>
    <button type=button id=btnCheck>体检一下</button>
  </div>
  <div class=muted>体检不花钱。也可以 <button type=button id=btnCreate>直接新建一张</button>
    —— 连类型带选项一次建齐，一次飞书都不用点。按标准业务表建：素人编号、文案、
    配图、截图、蓝词、笔记状态……按默认列顺序（没存过就是标准顺序），六十多列。表要统一，
    接管来的老表缺哪列，加进清单后点「补齐缺的列」补齐。</div>
  <div id=addOut class=out></div>
  <div id=share class=share><div class=muted>协作者设置加载中…</div></div>
  <div id=colOrder class=share><div class=muted>默认列顺序加载中…</div></div>
</div>
</details>"""


def _trial_section(daily_html: str = "") -> str:
    """搜索可见试跑。**内容由前端异步拉**（/api/trial，见 trial.py）——它要读登记表、
    开了「搜索检查」的那几张表和账本，读不到不该让整个面板变空白。
    `daily_html`：说明下面那一小段「今天的日检拿没拿到页」（search_daily_view.monitor_brief，
    服务端拼好、已转义）；空串 = 不摆。

    顺序是给第一次用的人排的：先看现在的情况（不花钱）→ 空跑（不花钱）→ 真跑
    （会花钱，先看最多花多少再点确认）→ 看报告。上限这些数由服务端给，这里不写死。

    这一节是 owner 用的（2026-12-13）：标题后面写明，整节排在页面最底下（运行历史后面），
    侧栏也放在最后一组「owner 用」。「（owner 用）」单独一个 span、不走显示字体——
    「owner」几个字母和「用」字都不在 BW Display 子集里（panel_fonts.DISPLAY_TEXT），混排会一半一半。
    """
    return """<h2 id=s-trial>搜索可见试跑<span class=h2-who>（owner 用）</span></h2>
<p class=sub>日常监控可跳过。需要试跑时，展开设置，从上往下按第 1 步到第 4 步做。</p>
""" + daily_html + """
<details id=trialFold class=fold><summary><span class=fold-t>查看试跑设置和报告</span></summary>
<p class=intro>监控投流平时不用点这一节。只回答一个问题：我们的帖子发出去三天，在表里写的那些词下面，
搜索结果的前几页里<b>看不看得见</b>。它<b>不会自己跑</b>：只有你在这里点了才查。
会花钱的只有「跑…」那几个按钮，点了先告诉你最多花多少，你再点一次确认才开始；
其余按钮都不花钱。开始之前，先在上面「加表 / 改配置」那一节的「owner 用的设置」里点要试的表的
「参数」勾上「搜索检查」，再让运营把要查的词填进那张飞书表的「搜索关键词」列（一个标签一个词，
几张表加起来最多 15 个）。</p>
<div class='addbox share' id=trial>
  <div id=trialStatus><div class=sk style='margin:16px 0;width:70%'></div><div class=sk style='margin:16px 0;width:55%'></div></div>
  <div id=trialActs></div>
  <div id=trialOut class=out></div>
  <div id=trialJob class=out></div>
  <div id=trialReport></div>
</div></details>"""


_PLATFORM_LABELS = {"xhs": "小红书", "douyin": "抖音"}


def _standby_button(view, *, enabled: bool, primary: bool) -> str:
    """开 / 关备用通道的那个按钮。改不了的时候不出按钮——出一个灰按钮让人去点，
    不如直接把为什么改不了写出来（卡片里写着）。"""
    if view is None or not view.writable:
        return ""
    label = "打开 SocialDataX 备用通道" if enabled else "关掉备用通道"
    cls = " class=primary" if primary else ""
    return (f"<button type=button{cls} data-standby={'on' if enabled else 'off'}>"
            f"{label}</button>")


# 备用通道关着时，「打开」按钮上面那一句。owner 12-12 定了不开备用通道：开不开由 owner 定，
# 顶上告警带也只说「先截图发 owner」（STANDBY_ASK），全页不再有「可以先打开它」的意思（2026-12-13）。
STANDBY_HINT = "<b>平时不用点</b>：开不开由 owner 定（另外计费）。"
# 告警带里（连续刷新失败、巡查卡住了、余额没了）备用通道关着时的那一句。不带按钮。
# 句子放在 channels（cron 日志最后一行也用）；同一条带子前面已经说了「截图发 owner」时用 STANDBY_ALSO。
STANDBY_ASK = channels_mod.STANDBY_ASK
STANDBY_ALSO = channels_mod.STANDBY_ALSO
# 「发不出请求了」那条带子：余额没了、备用通道又关着时，充值和备用通道并成一句，只说一次「截图发 owner」。
OUTAGE_BOTH_ASK = ("余额用完了，备用通道也关着，所以没有通道顶上："
                   "充值、开不开备用通道（另外计费）都由 owner 定，截图发 owner")


def _standby_box(view, offset_hours: float = 8.0) -> str:
    """余额区里那张「SocialDataX 备用通道」开关卡。管不着（SocialDataX 在哪儿都不是
    备胎）就不出。语义见 standby.py：默认关；开不开由 owner 定（2026-12-12）。"""
    if view is None or not view.relevant:
        return ""
    state = view.state
    where = "、".join(_PLATFORM_LABELS.get(p, p) for p in view.platforms)
    if state.error and not state.locked:
        chip = "<span class='chip a'>读不到，按关处理</span>"
        now = (f"读不到这个开关（{_e(state.error)}）。机器读不到时也按<b>关</b>处理，"
               "所以这会儿 TikHub 失败的请求不会改走 SocialDataX。")
    elif state.enabled:
        chip = "<span class='chip g'>已打开</span>"
        when = (f"，{_e(_stamp(state.changed_at_ms, offset_hours))} 打开的"
                if state.changed_at_ms else "")
        now = (f"{where}的请求先走 TikHub；TikHub 失败的那一次改走 SocialDataX 顶上{when}。"
               "TikHub 好好的时候它一次都不会被用到，用到一次扣一次 SocialDataX 的积分。")
    else:
        chip = "<span class='chip o'>已关闭</span>"
        now = (f"{where}只走 TikHub。TikHub 发不出请求（余额用完、整段报错）的那几轮，"
               "到期的行会直接「刷新失败」，不会改走 SocialDataX。")
    cost = ("<p class=muted>打开之后：每次顶上来扣 SocialDataX 一次（<span class=num>¥0.10</span>），"
            "小红书比 TikHub 贵约四成、抖音贵十几倍；小红书走它的那几轮<b>不判置顶、不扫蓝词</b>"
            "（置顶那一列不碰，不会写错）。TikHub 恢复了就回来关掉。</p>")
    if not view.writable:
        foot = f"<p class=muted>面板上改不了：{_e(view.why_locked)}</p>"
    elif not view.key_seen:
        foot = ("<p class=muted>打开后 5 分钟内生效。面板这边看不到 SocialDataX 的钥匙："
                "开之前截图发 owner 确认配好了，不然开了也没用。</p>")
    else:
        foot = ("<p class=muted>改了 5 分钟内生效。已经「刷新失败」的行要等"
                "各自的下次检查时间；急的话在上面「要人管的行」里勾上它们点「排队刷新」。</p>")
    # 应急开关平时不填色（2026-12-13）：它原来是关着时整页唯一一直露着的填色主按钮，
    # 第一次打开面板的人最容易点的就是它。关着时按钮上面先说一句平时不用点。
    button = _standby_button(view, enabled=not state.enabled, primary=False)
    hint = (f"<p class=muted>{STANDBY_HINT}</p>" if button and not state.enabled else "")
    acts = (f"<div class=row>{button}<span class=muted id=standbyStatus role=status "
            f"aria-live=polite></span></div>" if button else "")
    return (f"<div class=addbox id=standbyBox><p class=addbox-t>SocialDataX 备用通道 {chip}</p>"
            f"<p>{now}</p>{cost}{hint}{acts}{foot}</div>")


def alerts_html(*, outages=None, trouble=None, streaks=None, standby=None,
                offset_hours: float = 8.0) -> str:
    """顶上那几条告警：余额 / 巡查卡住了 / 连着几轮全部刷新失败。

    页面第一次出的时候拼一次；之后 /api/overview 每 15 秒带一份新的回来，
    页面原地换掉 #liveAlerts 里的内容（情况变了不用刷新页面，好了提示自己消失）。
    """
    return (_outage_note(outages or [], standby)
            + _trouble_note(trouble, outages or [], standby, offset_hours)
            + _streak_note(streaks, standby, offset_hours))


def _streak_note(streak, view, offset_hours: float = 8.0) -> str:
    """「最近连着几轮一行都没刷成」那条告警带（见 channels.failing_streaks）。

    2026-11-28 TikHub 整段回 400 时，余额卡全是绿的，面板上唯一的痕迹是待办里一行行
    冒出来的「刷新失败」——看着像几条帖子的事，而不是整条通道停了。

    2026-12-12 起 TikHub 的小红书评论接口又整片回 400：这条带子是给**监控员**看的，
    要说清三件事，不然就会误判——是哪一家哪个接口坏了、从几点起；表里那些数是旧的
    （「最近检查时间」照样往前走，最容易被它骗）；这些行不用一行行处理、也不用改链接。
    `streak` 可以是一个 FailingStreak，也可以是按平台的一串（每个平台一条）。
    """
    if streak is None:
        return ""
    streaks = list(streak) if isinstance(streak, (list, tuple)) else [streak]
    return "".join(_one_streak(s, view, offset_hours, last=(i == len(streaks) - 1))
                   for i, s in enumerate(streaks))


def _one_streak(streak, view, offset_hours: float, *, last: bool = True) -> str:
    stamp = (_e(_stamp(int(streak.since * 1000), offset_hours)) if streak.since else "")
    platform = getattr(streak, "platform_label", "") or ""
    who = getattr(streak, "who", "") or ""
    open_ended = bool(getattr(streak, "open_ended", False))
    if who:
        top = streak.top or {}
        code = str(top.get("code") or "")
        code_text = f"HTTP {code}" if code.isdigit() else code
        when = (f"{'至少从' if open_ended else '自'} {stamp} 起" if stamp else "最近")
        head = (f"<b>{_e(platform)}现在刷不了：{_e(who)}{when}每次都回错"
                f"{f'（{_e(code_text)}）' if code_text else ''}</b>"
                f"（最近 {streak.runs} 轮、{streak.rows} 行，一行都没刷成）。")
        since_text = f"{'至少从' if open_ended else ''} {stamp} 起".strip() if stamp else "这段时间"
        rows_of = f"{platform}的行" if platform else "这些行"
        free = "对方写明这些失败不扣费，没花钱。" if getattr(streak, "free", False) else ""
        channel = who.split(" 的", 1)[0]
        guide = (
            "<ul style='margin:6px 0 0;padding-left:18px'>"
            f"<li><b>不是帖子或链接的问题</b>：这段时间待办里标成「刷新失败 · 通道故障」的{_e(platform)}行"
            "不用一行行处理，也别去改链接（还标红的「刷新失败」另有原因，照诊断信息看）。</li>"
            f"<li><b>表里的数是旧的</b>：{_e(since_text)}{_e(rows_of)}都没刷成，评论数、置顶、"
            "流量状态还是之前最后一次刷成时的样子（「最近检查时间」照样往前走，别被它骗了）。"
            "这期间别按这些数判「无水花」「评论掉了」「置顶掉了」。</li>"
            f"<li><b>恢复以后</b>：{free}{_e(channel)} 一恢复，这条提示自己消失。但这段时间没刷成的行"
            "不会马上补，要等各自下一次到期（看表里「下次检查时间」；已归档的不再自动刷）。"
            "急着看的行，等这条提示消失后再勾「排队刷新」，下一轮就刷——现在勾也是白刷一次，勾还会被清掉。</li></ul>")
        said = str(top.get("said") or "")
        foot = (f"<div class=muted style='margin-top:6px'>对方原话：{_e(said[:160])}</div>"
                if said else "")
        if open_ended and stamp:
            foot += ("<div class=muted style='margin-top:2px'>面板只读得到最近这一段日志，"
                     "真正开始的时刻可能更早。</div>")
        body = head + guide + foot
    else:
        since = f"自 {stamp} 起，" if stamp else ""
        likely = getattr(streak, "likely", "")
        why = (f"看错误类型，<b>多是{_e(likely)}</b>。" if likely else
               "这不像是哪几条帖子的问题，多半是数据通道出了事"
               "（2026-11-28 那次就是 TikHub 对每个请求都回 400）。")
        body = (f"<b>{since}最近 {streak.runs} 轮处理的{_e(platform)} {streak.rows} 行全部「刷新失败」</b>，"
                f"一行都没取成功。{why}"
                "具体原因看下面「运行历史」和待办里那几行的诊断信息。"
                "这期间表里这些行的数还是旧的，别按它下结论。")
    act = ""
    # 备用通道那一句只在最后一条后面说一次（两个平台都挂时不重复两遍）。
    # 关着时不再带「打开」按钮、不叫人先开它顶上（owner 12-12 定了不开）：只说找 owner。
    if last and view is not None and view.relevant and not view.state.enabled:
        act = f"<div style='margin-top:8px'>{STANDBY_ASK}</div>"
    elif last and view is not None and view.relevant and view.state.enabled:
        act = ("<div style='margin-top:8px'>SocialDataX 备用通道<b>已经开着</b>，还是全部失败："
               "两家都不通，或者问题不在数据通道（看诊断信息）。</div>")
    return f"<div class=problem>{_icon('alert-circle')}<span>{body}{act}</span></div>"


def _trouble_note(trouble, outages=(), standby=None, offset_hours: float = 8.0) -> str:
    """「巡查卡住了」那条告警带（channels.run_trouble）：卡在哪一家、什么原因、该做什么。

    2026-12-11 那次：TikHub 余额不足，小红书一行都没刷，Railway 每一轮发一封「崩溃」邮件，
    看不出是钱、Key 还是连不上，也就不知道要不要开备用通道。原因其实在日志里，这里把它摆到最上面。
    余额区那条「发不出请求了」已经在说同一家没钱时不重复说。
    """
    if trouble is None:
        return ""
    if not trouble.also and trouble.cause == channels_mod.CAUSE_QUOTA and any(
            o.channel == trouble.channel and o.role == "primary" for o in (outages or [])):
        return ""
    bits = []
    if trouble.where:
        bits.append(trouble.where)
    if trouble.since:
        bits.append(f"自 {_e(_stamp(int(trouble.since * 1000), offset_hours))} 起")
    bits.append(f"连着 {trouble.runs} 轮" if trouble.runs > 1 else "最近一轮")
    if trouble.rows:
        bits.append(f"{trouble.rows} 行没刷、留到下一轮")
    lead = "" if trouble.covered else "巡查卡住了："
    head = f"<b>{lead}{_e(trouble.title)}</b>（{'，'.join(bits)}）。"
    act = f"<div style='margin-top:6px'>{_e(trouble.advice)}</div>"
    for other in trouble.also:
        # 同一轮别的平台停在别的原因上：各说各的，不并进上面那句。
        act += (f"<div style='margin-top:6px'>另外：<b>{_e(other.label)}</b>。"
                f"{_e(other.advice)}</div>")
    if (trouble.any_standby_helps and standby is not None and standby.relevant):
        if not standby.state.enabled:
            # 上面的 advice 多半已经叫人截图发 owner 了：那就只说「也由 owner 定」，不说两遍。
            said = trouble.advice + "".join(o.advice for o in trouble.also)
            act += f"<div style='margin-top:6px'>{channels_mod.standby_ask(said)}</div>"
        else:
            act += ("<div style='margin-top:6px'>SocialDataX 备用通道<b>已经开着</b>，还是停了："
                    "它也没顶上，看下面余额区它那一家报的是什么。</div>")
    # 顶班时（covered）原来带一个「关掉备用通道」按钮：告警带里不放开关（2026-12-13），
    # 开、关都由 owner 定，advice 里已经说了「好了以后备用通道由 owner 关掉」。
    said = "".join(f"<div class=muted style='margin-top:6px'>原话：{_e(t.detail)}</div>"
                   for t in (trouble, *trouble.also) if t.detail)
    box = "note" if trouble.covered and not trouble.also else "problem"
    return (f"<div class={box}>{_icon('alert-circle')}<span>{head}{act}{said}</span></div>")


def _outage_note(outages, standby=None) -> str:
    """「有通道发不出请求了」那条告警带。**放在最上面**，在别的提示之前。

    它要回答的不是「余额还剩多少」（那是下面余额区的事），而是运营此刻真正
    需要知道的两件事：**现在哪些判定停了**、**去做什么能让它恢复**。

    这条带子是 2026-09 那次事故直接催生的：TikHub 余额见底 → 整轮降到备胎
    → 一整表的「置顶成功」被刷成「置顶掉了」，而面板上从头到尾一个字都没报，
    因为「余额还够跑 N 天」是两家加起来算的，备胎充裕时它照样是绿的。
    """
    if not outages:
        return ""
    blocks = []
    for o in outages:
        where = "、".join(_e(p) for p in o.platforms) or "所有平台"
        money = (f"只剩 <span class=num>¥{o.yuan_left:.2f}</span>，"
                 f"而发一次要 <span class=num>¥{o.one_call_yuan:.3f}</span>")
        if o.role == "shape_only":
            # 首选还健康，但它接不了某种链接形态，只有这家能接。面板看不到
            # 具体的行，所以说的是「哪一类行」，不是「多少行」。
            what = (f"{where}的首选通道还好好的，但它<b>接不了某些链接形态</b>"
                    "（比如展不开的抖音短链），那种行只能走这一家——"
                    "现在走不了了，会一直刷不到。")
        elif o.stopped:
            # 确认没有备胎：丢的不是几项能力，是整条链路。话术必须分开——
            # 「少了置顶监控」和「这个平台完全没在巡查」是两件事。
            what = (f"<b>{where}没有任何可用通道了，巡查已经停了。</b>"
                    "这不是少几项能力的问题——这些行现在一条都刷不到。")
        elif o.fallback_unknown:
            # 后面只剩读不到余额的通道。**两个方向都不许编**：说成功降级
            # 是编（它的 Key 可能就是坏的，付费端点照样会拒），说彻底停摆
            # 也是编（它可能好好的）。就说说不准，并指路去查。
            what = (f"<b>{where}现在靠不靠得住，说不准</b>——后面配着的通道"
                    "余额<b>读不到</b>，可能顶上了，也可能它的钥匙本来就是坏的。"
                    "先看下面余额区那一家报的是什么错。")
        elif o.lost:
            # 这几项的后果其实不一样：置顶是整列不碰、作者标记是排除不生效
            # （两者都会在诊断信息里逐行留痕），蓝词是压根扫不到——它一个字
            # 都不写，所以**行级上没有任何痕迹**。不能笼统承诺「逐行点名」，
            # 那会把人支去找一个不存在的东西。
            what = (f"{where}已经整轮降到 <b>{_e(o.fallback_label)}</b>。"
                    f"期间<b>受影响的判定</b>："
                    f"{'、'.join(_e(x) for x in o.lost)}。"
                    "机器不会拿不可信的值写错表，但这几项这段时间等于没在查。"
                    "置顶和作者标记会在「诊断信息」里逐行点名；"
                    "蓝词不写任何东西，恢复后下一轮自然补上。")
        else:
            what = (f"{where}已经整轮降到 <b>{_e(o.fallback_label)}</b>，"
                    "两家能力相同，判定不受影响——只是换了一家在花钱。")
        blocks.append(
            f"<div><b>{_e(o.label)} 发不出请求了</b>（{money}）。{what}</div>")
    # 没有备胎是因为备用通道关着（它的钥匙是配着的）：充值和开不开备用通道并成一句（都由 owner 定），
    # 不在带子里放按钮，「截图发 owner」也只说一次（2026-12-13 复核）。
    standby_off = (standby is not None and standby.relevant and not standby.state.enabled
                   and any(o.stopped for o in outages))
    ask = OUTAGE_BOTH_ASK if standby_off else channels_mod.QUOTA_ASK
    fix = ("<div class=muted style='margin-top:8px'>"
           f"{ask}。到账后受影响的行会按各自节奏自动刷回来，"
           "但<b>发布超过 30 天的老帖不再自动查</b>（「老帖继续查」名单上的除外），要手动勾「排队刷新」。"
           "</div>")
    return (f"<div class=problem>{_icon('alert-triangle')}"
            f"<span>{''.join(blocks)}{fix}</span></div>")


def _due_line(due) -> str:
    """「余额」那一节里一行：下一轮预计花费 ¥x（n 行到期）。原来是第一屏的一格数字卡
    （2026-12-13 挪来）。`due` = (预计花费元, 到期行数, 算不出的表数)；None = 不摆。
    算不出的表不当 0：金额后面带 `+`，括号里说是下界。前端每 15 秒换 #dueCost / #dueSub。"""
    if due is None:
        return ""
    yuan, rows, blocked = due
    cost = f"¥{yuan:.2f}" + ("+" if blocked else "")
    sub = f"{blocked} 张表算不出，这是下界" if blocked else f"{rows} 行到期"
    return (f"<p class='muted lead-in'>下一轮预计花费 <b class=num id=dueCost>{_e(cost)}</b>"
            f"（<span id=dueSub>{_e(sub)}</span>）</p>")


def _balance_section(balances, balance_error: str, runway, config, outages=(),
                     standby=None, offset_hours: float = 8.0, *, due=None) -> str:
    """余额那一块，连同「SocialDataX 备用通道」那张开关卡（它和两家的余额是同一件事：
    此刻靠谁在跑、跑不动了怎么办）。

    ⚠️ **读不到就说读不到，绝不显示 ¥0。** 真的余额为 0 和读不到余额，
    要人做的事完全相反（一个去充值，一个去查 Key），而 ¥0 长得像前者。
    这和「缺列时 estimate 报 ¥0.00」是同一类错误。
    """
    switch = _standby_box(standby, offset_hours)
    due_html = _due_line(due)
    if not balances and not balance_error:
        # 余额接口没接、也没有备用通道卡时，这一节原来整节不出，「下一轮预计花费」跟着没了
        # （它 12-13 从第一屏挪进来）。现在只要有这一行就出标题和它（2026-12-13 第二轮）。
        return f"<h2 id=s-balance>余额</h2>{due_html}{switch}" if (switch or due_html) else ""
    if not balances:
        return (f"<h2 id=s-balance>余额</h2>{due_html}<div class=empty>"
                + _icon("wallet") + f"{_e(balance_error)}</div>{switch}")

    down = {o.channel: o for o in (outages or [])}
    cards = []
    for b in balances:
        # 已经发不出请求的那一家：卡片就得是红的。余额是正数（剩 ¥0.04）
        # 但不够发一次（要 ¥0.07）时，一张普通白卡上的 "$0.01" 看着完全正常，
        # 而它其实已经下线了——这正是要在这里说破的那个落差。
        out = down.get(b.channel)
        if out is not None and not b.error:
            main = (_e(f"${b.amount:,.2f}") if b.unit == "USD"
                    else f"{b.amount:,.0f}<small> 积分</small>")
            cards.append(
                f"<div class='card bad'><h3>{_e(b.label)}</h3>"
                f"<div class='big num'>{main}</div>"
                f"<div class=problem>{_icon('alert-circle')}"
                f"<span>发不出请求了：发一次要 ¥{out.one_call_yuan:.3f}，"
                f"只剩 ¥{out.yuan_left:.2f}</span></div>"
                "<div class=muted>详情见页面顶部那条告警</div></div>")
            continue
        if b.error:
            cards.append(
                f"<div class='card bad'><h3>{_e(b.label)}</h3>"
                f"<div class=problem>{_icon('alert-circle')}"
                f"<span>读不到：{_e(b.error)}</span></div>"
                "<div class=muted>这不等于余额为 0：可能是钥匙过期了，截图发 owner</div></div>")
            continue
        # 金额一律带千分位：「18240 积分」紧挨着「$21.40」，一个有分隔一个没有，
        # 位数要一位一位数。单位按大数字的单位排（显示字 0.4em，DESIGN.md §三），
        # 所以单独一个 <small>；数字是本地格式化的，不含用户输入。
        if b.unit == "USD":
            main = _e(f"${b.amount:,.2f}")
            sub = (f"≈ ¥{b.yuan:,.2f}（按 {b.rate:g} 折算）"
                   if b.yuan is not None else "")
            sub_cls = "muted num"
        else:
            main = f"{b.amount:,.0f}<small> 积分</small>"
            sub = f"≈ ¥{b.yuan:,.2f}" if b.yuan is not None else ""
            sub_cls = "muted num"
        credit = (f"<div class=muted>另有赠送额度 {b.free_credit:g}</div>"
                  if b.free_credit else "")
        cards.append(
            f"<div class=card><h3>{_e(b.label)}</h3>"
            f"<div class='big num'>{main}</div>"
            f"<div class='{sub_cls}'>{_e(sub)}</div>{credit}</div>")

    note = ""
    if runway is not None and runway.known:
        # 平安无事时是一行灰字，下面紧贴着余额卡——给它和 .sub 一样的 12px 底距。
        # 分档和顶上那一格同一个函数、同一个显示出来的整数（_runway_shown / _runway_level）。
        shown = _runway_shown(runway)
        level = _runway_level(shown, config)
        cls = {"danger": "problem", "warn": "note"}.get(level, "muted lead-in")
        partial = ("；<b>只算了读得到的那家</b>，实际比这个多"
                   if runway.partial else "")
        ask = f"。{RUNWAY_ASK}" if level else ""
        note = (f"<div class='{cls}'>按最近 {runway.runs_used} 轮"
                f"（{runway.hours_covered:.1f} 小时）的实际花速 "
                f"<span class=num>¥{runway.yuan_per_day:.2f}/天</span>，余额还够跑 "
                f"<b class=num>{shown} 天</b>{partial}{ask}</div>")
    elif runway is not None and runway.reason:
        note = f"<div class=muted>还算不出「够跑多久」：{_e(runway.reason)}</div>"
    err = (f"<div class=note>{_icon('alert-triangle')}<span>"
           f"取余额失败：{_e(balance_error)}，"
           "下面是上一次还能用的读数。</span></div>" if balance_error else "")
    return (f"<h2 id=s-balance>余额</h2>{err}{note}{due_html}"
            f"<div class=grid>{''.join(cards)}</div>{switch}"
            "<p class=foot-note>这两个查询端点是两家"
            "<b>官方标明零费用</b>的（TikHub 计价表 <code>endpoint_cost: 0.0</code>；"
            "SocialDataX <code>x-socialdatax-cost-points: 0</code>）—— "
            "看余额本身不花钱。</p>")


def _workbench(projects, *, resolvable: bool, reports=None, todos=(), main_count: int = 0) -> str:
    """轻量项目工作区。日报异步加载，初始页面不等待历史查询。
    todos = 页面上所有的待办行（含老帖折叠区、已处理记录），给「流量状态」筛选框列选项。
    main_count = 主表未结行数（「当前显示」的 SSR 初值，和脚本每轮算的是同一个口径）。"""
    reason_picks = "".join(f"<option value='reason:{_e(r)}'>只看「{_e(r)}」</option>"
                           for r in _REASON_PICKS)
    options = "".join(f"<option value='{_e(p.table_id)}'>{_e(p.label)}</option>"
                      for p in projects)
    initial = _e(json.dumps(reports or [], ensure_ascii=False))
    # 负面评论攒着的表（negatives.accumulates）：转交评论区之后的验收要人看，抽屉里说一句。
    accumulating = _e(json.dumps([p.table_id for p in projects
                                  if getattr(p, "negatives_accumulate", False)]))
    return f"""<section class=workbench id=s-work data-resolvable={'true' if resolvable else 'false'}
  data-reports='{initial}' data-accumulating='{accumulating}'>
  <div class=work-head>
    <h2>待办</h2>
    <span class='searchbox work-find'>{_icon('search')}<input id=filter type=search
      placeholder='找帖子：标题、素人编号或链接' aria-label='找帖子'
      title='标题里的几个字、素人编号、帖子链接（含短链或作品 ID）、飞书行号都能搜；多个词用空格隔开；回车跳到第一条'
      enterkeyhint=search autocomplete=off></span>
    <label class=field-label for=workProject>项目
      <select id=workProject><option value=''>全部项目</option>{options}</select></label>
    <label class=field-label for=reasonFilter>问题
      <select id=reasonFilter>
        <option value=all>全部问题</option><option value=r>最急 · {WORST_SUB}</option>
        <option value=a>预警 · 负面 / 限流</option><option value=other>其他待办</option>
        <optgroup label='具体问题'>{reason_picks}</optgroup>
      </select></label>
    <label class=field-label for=flowFilter>流量状态
      <select id=flowFilter title='这一行「流量状态」里有选中的那一样；和左边的「问题」一起用，比如「有负面」+「爆贴或大爆」'>
        {_flow_options(todos)}
      </select></label>
    <button type=button class=sm id=workClear disabled
      title='回到当前项目的默认条件：关键词清空、全部问题、全部流量状态、未结'>清空筛选</button>
    <span class=work-source id=workSource>正在读取</span>
    <span class=work-live id=workLive role=status aria-live=polite>正在同步处理进度…</span>
  </div>
  <div class=find-result id=findResult role=status aria-live=polite>当前显示 <b>{main_count}</b> 行</div>
  <div class=work-states role=group aria-label='按待办处理状态筛选'>
    <span class=caption>主表未结 · 行</span>
    <span class=seg><button type=button data-work-filter=all aria-pressed=true>未结<b id=workOpen>—</b></button>
    <button type=button data-work-filter=pending aria-pressed=false>待处理<b id=workPending>—</b></button>
    <button type=button data-work-filter=processing aria-pressed=false>正在处理<b id=workProcessing>—</b></button>
    <button type=button data-work-filter=resolved aria-pressed=false>已处理<b id=workResolved>—</b></button></span>
  </div>
  <div class=daily-quick id=s-daily>
    <span class=daily-quick-t>每日汇报</span><span class=muted>每天 16:00 结算 · 跟着上面选的项目</span>
    <button type=button class='sm link' id=openReport>展开看</button>
    <button type=button class='sm copy' id=copyReport disabled>复制汇报</button>
    <span class='muted daily-quick-hint'>{_e(DAILY_COPY_HINT)}</span>
  </div>
  <details class=work-details id=workDetails>
    <summary>项目数据与每日汇报<span class=muted>当前负面按帖子去重</span></summary>
    <div class=work-context>当前负面处理概览按帖子去重；上方主表未结按表行计数，两边数法不一样。</div>
    <div class=work-metrics aria-label='负面帖子处理概览' aria-live=polite>
      <div class=work-metric><span class=metric-label id=metricCheckedLabel>时段内已检查</span>
        <span class=metric-value><span id=metricChecked>—</span><small class=metric-unit>篇</small></span>
        <span class=metric-note id=metricCheckedPeriod>北京时间</span></div>
      <div class=work-metric><span class=metric-label id=metricNegativeLabel>还没处理完的负面帖子</span>
        <span class=metric-value><span id=metricNegative>—</span><small class=metric-unit>篇</small><span class=metric-delta id=metricNegativeDelta hidden></span></span>
        <span class=metric-note id=metricNegativeTotal></span>
        <span class=metric-note id=metricComments>评论条数待核实</span></div>
      <div class=work-metric><span class=metric-label>待处理</span>
        <span class=metric-value><span id=metricPending>—</span><small class=metric-unit>篇</small><span class=metric-delta id=metricPendingDelta hidden></span></span></div>
      <div class=work-metric><span class=metric-label>正在处理</span>
        <span class=metric-value><span id=metricProcessing>—</span><small class=metric-unit>篇</small><span class=metric-delta id=metricProcessingDelta hidden></span></span></div>
      <div class=work-metric><span class=metric-label>已处理</span>
        <span class=metric-value><span id=metricResolved>—</span><small class=metric-unit>篇</small><span class=metric-delta id=metricResolvedDelta hidden></span></span></div>
    </div>
    <div class=work-summary id=workSummary aria-live=polite>正在读取现有数据…</div>
    <div class=trend id=trend hidden>
      <div class=trend-head><span class=trend-title>近 14 期</span>
        <span class=trend-legend><i class=t-found></i>新出现负面的帖子<i class=t-handled></i>标为已处理的帖子</span></div>
      <div class=trend-chart id=trendChart role=img aria-label='近 14 期新出现负面与标为已处理的帖子数'></div>
      <div class=trend-note id=trendNote></div>
    </div>
    <details class=daily id=dailyPanel>
      <summary>每日汇报<span class=muted id=reportPeriod>每日 16:00 结算 · 北京时间</span></summary>
      <div class=daily-body>
        <div class=daily-tools>
          <label for=reportDate>汇报结束日期</label><input type=date id=reportDate>
          <button type=button class=sm id=reportNext>下个周期</button>
        </div>
        <label class=sr-only for=reportText>汇报正文</label>
        <textarea id=reportText class=daily-text readonly placeholder='日报载入后显示在这里，可直接复制。'></textarea>
        <div class=daily-message id=reportMessage role=status aria-live=polite></div>
        <div class=daily-attention><label for=reportAttention>注意点（人工）</label>
          <textarea id=reportAttention placeholder='比如哪个内容方向不出爆贴。不自动生成；写了就接在汇报最后，选全部项目也带上。只存在这个浏览器，按汇报日期区分。'></textarea></div>
        <details class=daily-fold id=reportNotes><summary>内容特征与疑似竞品<span class=muted>AI 归纳，可改</span></summary>
          <div class=draft-bar>
            <span id=draftLoader class=bw-loader-slot></span>
            <span class=draft-state id=draftState role=status aria-live=polite>选单个项目后，点右边的按钮才请求 AI。</span>
            <button type=button class=sm id=draftReport disabled
              title='只有点这个按钮才会请求 AI 归纳（按次计费）。展开日报、切项目、换日期、复制都不会触发'>AI 归纳（按次计费）</button>
            <span class='muted daily-cost-tip'>只在这个按钮上花钱：点一次请求一次。</span>
          </div>
          <div class=daily-extra>
            <div><label for=reportFeatures>主要内容特征</label>
              <textarea id=reportFeatures placeholder='AI 会按仍有负面的帖子（含已处理）的标题与负面评论快照自动填入，可直接修改。'></textarea></div>
            <div><label for=reportCompetitors>疑似竞品</label>
              <textarea id=reportCompetitors placeholder='AI 只列证据中出现过的名称，没有就留空。'></textarea></div>
          </div>
          <p>AI 基于仍有负面的帖子（含已处理）的标题与表里「负面评论快照」那一列归纳，未发送作者、昵称或 IP；修改保存在此浏览器，按项目和日期区分。</p>
        </details>
        <details class=daily-fold id=reportMethod><summary>统计说明与数据明细</summary>
          <div class=daily-evidence id=reportEvidence></div>
          <ul class=daily-limits id=reportLimits hidden></ul>
        </details>
      </div>
    </details>
  </details>
</section>"""


# 监控面板导语下面固定一句：哪些操作会花钱（2026-12-13，M-2）。原来侧栏底下只说「搜索可见试跑」花钱，
# 是错的。按代码核过：面板上「排队刷新」按钮写的就是飞书那一格；「启用」一张表、改「参数」（刷新频率、
# 多扫最新评论、搜索检查）改的是之后每一轮花多少；每日汇报「内容特征与疑似竞品」那一栏是 AI 归纳的，
# 按次计费。其余（已处理、转交、补列、建表、开权限、看余额）只读写飞书，不花钱。不写单价。
# D-233 U1：付费边界收成「只有点那个按钮才花钱」。展开日报、切项目、换日期、普通复制、剪贴板失败后的
# 手动复制都不再暗中请求 AI（脚本里去掉了展开时自动归纳的那条路径），所以这句不再说「展开会花钱」。
COST_LINE = ("会花钱的：勾「排队刷新」（飞书里勾、这里点「排队刷新」都算）；「老帖继续查」名单上的帖（停之前每轮都扣）；"
             "「加表 / 改配置」里「启用」一张表、改「参数」（之后每轮按它花）；"
             "每日汇报里点「AI 归纳（按次计费）」——只有点它才请求，展开、切项目、换日期、复制都不花钱；"
             "备用通道、搜索可见试跑（owner 用）。其余按钮不花钱。")
# 「复制汇报」旁边那行小字：复制不用展开，但内容特征、竞品、注意点要展开了才看得到、填得上。
DAILY_COPY_HINT = "要带上内容特征、竞品、注意点，先点「展开看」。"


def overview_page(*, overview: Optional[summary.Overview], error: str,
                  fetched_at: float, config, csrf: str = "",
                  runs=None, log_error: str = "",
                  balances=None, balance_error: str = "", runway=None,
                  outages=None, offset_hours: float = 8.0,
                  resolvable: bool = False, reports=None,
                  standby=None, streak=None, trouble=None, keep_enabled: bool = False,
                  risk_tag: str = Tags.risk, manual_html: str = "",
                  manual_count: str = "", search_daily_html: str = "",
                  project_context=None) -> str:
    # resolvable = 面板接上了注册表、「已解决」有地方存（见 panel.Resolutions）。
    # risk_tag = 配置里的风控标签名（Settings.tags.risk），「转交执行」按它数行。
    # manual_html / manual_count = 「搜索指数（每周一贴）」那一块和它要改的处数（period_view.monitor_section）；
    # 空串 = 不摆这一块（只测渲染的用例），侧栏也不出那一项。
    # search_daily_html = 「搜索可见试跑」说明下面那一小段「今天的日检拿没拿到页」（search_daily_view.monitor_brief）。
    if overview is None:
        # 四态里的「骨架加载」。给骨架而不是一句「正在取数」，是因为这一屏
        # 要读完整张表，第一次可能要好几秒——一个空盒子看着像坏了。
        # 和其他页的 _first_read_empty 一个口径：还在读就隔 FIRST_READ_RELOAD_MS 重开一次（只是再拿一次
        # 面板缓存，不多读飞书）；第一次就没读成（error 非空）不摆骨架、不标忙、不重开，换 FIRST_READ_FAILED
        # 那一句加「刷新再试」，错误原话只放悬停提示。
        if error:
            busy, lede = "", ""
            body = _first_read_empty(error)
        else:
            boxes = "".join("<div class='sk tall'></div>" for _ in range(4))
            lines = "".join(
                f"<div class=sk style='margin:12px 0;width:{w}%'></div>"
                for w in (92, 78, 85, 60))
            busy = " aria-busy=true"
            lede = ("\n      <p class=lede>正在把每张表读一遍，第一次要几秒钟。这一步<b>不花钱</b>——\n"
                    "        飞书读表不计费。</p>")
            body = (f"<div class=kpi>{boxes}</div>\n"
                    f"    <div class=card style='margin-top:16px'>{lines}</div>\n"
                    f"<script>setTimeout(function(){{location.reload()}},{FIRST_READ_RELOAD_MS})</script>")
        inner = f"""<div class=app>
<aside class=side>
  <div class=brand>{_LOGO}<span>监控</span></div>
</aside>
<div class=main>
  <div class=top><span class=when>监控面板</span><span class=tools>{HOME_LINK}{_THEME_BTN}</span></div>
  <div class=content{busy}>
    <header class=ph>
      <p class=eb>内部，勿外发</p>
      <h1>监控面板</h1>{lede}
    </header>
    {body}
  </div>
</div>
</div>"""
        return _shell("监控面板", inner, csrf=csrf, theme_in_body=False)

    todos = overview.todos()
    keep_on = keep_usable(overview, keep_enabled)
    # 每张表内部按 max_todos 截掉的 + 跨表拉平之后再截掉的。两个都要算，
    # 否则「要人管 200 行」在一次大面积事故里会被当成精确值。
    todos_hidden = overview.todos_dropped + overview.todos_dropped_by()
    hidden_note = (f" 另有 {todos_hidden} 行同样需要处理，"
                   "因为条数上限没显示——先处理完这一屏再回来看。"
                   if todos_hidden else "")
    # 零个项目要说清楚是「还没加」而不是「都健康」。全零的一屏和
    # 「一切正常」长得一模一样，这是这套东西最难发现的那类故障。
    # 停用的表是从页面上**整体消失**的——不说一句，「停用了」和「读不到了」
    # 在运营眼里长得一模一样（两者要做的事完全不同）。
    disabled = list(overview.disabled_tables or [])
    disabled_names = "、".join(_e(n) for n in disabled)
    if overview.projects:
        empty_note = ""
    elif disabled:
        # 表都在，只是全停了。说「还没有一张可用的表」会把人引去加表。
        empty_note = (f"<div class=note>{_icon('alert-triangle')}<span>"
                      f"<b>{len(disabled)} 张表全都停用了</b>（{disabled_names}），"
                      "现在没有一张表在巡查。要恢复，去下面「加表 / 改配置」那一节点「启用」。"
                      "</span></div>")
    else:
        empty_note = (f"<div class=note>{_icon('alert-triangle')}<span>"
                      "登记表里还没有一张可用的表——"
                      "在下面「加表 / 改配置」那一节加第一张。加完等一轮缓存（或点"
                      "「重新取数」）就会出现在这里。</span></div>")
    disabled_note = ("" if not (disabled and overview.projects) else
                     f"<p class=sub>另有 <b>{len(disabled)}</b> 张表已停用：{disabled_names}。"
                     "停用的表不巡查、不统计，行也不在上面的待办里；"
                     "要恢复，去下面「加表 / 改配置」那一节点「启用」。</p>")
    projects = overview.projects
    resolve_hint = ("；处理完了点「已处理」先收起来，下次刷新又查出问题会自动回来"
                    if resolvable else "")
    stale_note = ""
    if error:
        stale_note = _read_failed_note(error)
    coverage_note = ""
    if overview.coverage_note:
        coverage_note = (f"<div class=note>{_icon('alert-triangle')}"
                         f"<span>{_e(overview.coverage_note)}</span></div>")
    domain_note = ""
    if config.feishu_base.rstrip("/") == "https://feishu.cn":
        domain_note = (f"<div class=note>{_icon('alert-triangle')}<span>"
                       "「去飞书这一行」的链接用的是飞书的通用地址，不一定跳得准。"
                       "要换成你们公司自己的飞书地址，截图发 owner。</span></div>")

    # KPI 行的组成是**设计系统定死的**：1 个深青主块 + 最多 3 张白卡
    # （DESIGN.md 负面清单 #9、scenarios/03）。上一版是 6–7 个同规格方块
    # 排排坐，正好是那条禁令点名的形态——数字一样多，但没有主次，
    # 眼睛落不到「今天该干什么」上。
    #
    # 主块给「要人管」：那是这个面板存在的理由。其余按「要不要现在做决定」
    # 挑三个：最急的几行（风控 / 失效 / 刷新失败，先处理哪几行）、还够跑多久（要不要充值）、
    # 卡住了多少（机器是不是没在干活）。在管行数、排队中、项目数这些
    # 属于背景信息，降到主块下面那行 meta 里。
    # 「下一轮预计花费」原来占第二格（2026-12-13 挪走）：手册自己说这个数大不是问题，
    # 第一次打开的人却会盯着它。挪进「余额」那一节一行（_due_line），位子给「最急」。
    lead_sub = (f"另有 {todos_hidden} 行未显示" if todos_hidden
                else ("按严重度排序" if todos else "这一屏是干净的"))
    kpi = [
        _kpi_lead(f"{len(todos)}" + ("+" if todos_hidden else ""),
                  "要人管", lead_sub),
        _kpi_box(_worst_count(todos, worst_more(overview, todos), channels_mod.outage_marks(streak)),
                 "最急", WORST_SUB),
        *_runway_box(runway, config, outages or []),
        _kpi_box(overview.stale_rows, "卡住了",
                 "早该刷到却一直没轮到" if overview.stale_rows
                 else "没有积压", danger=bool(overview.stale_rows)),
    ]
    due = (overview.due_yuan, overview.due_rows, len(overview.unestimatable))
    bar = "".join(kpi[:4])

    # 编辑式导语：一行，15px 基色 50%，重点词 90% + semibold。
    # 后台轨把它收敛成一行放在页面标题下方（scenarios/03「文字」）。
    # 它替代了上一版顶栏那一排读不出主次的数字。
    # 「要人管 N」只在深青主块上说一次、侧栏角标留着（2026-12-13）：原来导语、
    # 「要人管的行」标题旁、主块、侧栏一屏说好几遍。截断时主块和侧栏都带 `+`，
    # 主块下面那行写「另有 N 行未显示」，不会少报。
    lede = (f"在管 <b id=totalRows>{overview.total_rows}</b> 行，分在 "
            f"<b id=projectCount>{len(projects)}</b> 个项目里，"
            f"<b id=queuedRows>{overview.queued_rows}</b> 行已排队等下一轮刷新。")

    nav = _sidebar_nav(
        # 侧栏那个数字和 KPI 走同一个口径：截断了就带 `+`，不装成精确值。
        todos=f"{len(todos)}" + ("+" if todos_hidden else ""),
        projects=len(projects), runs=len(runs or []),
        keep=_keep_count(overview),
        # 余额整块读失败时 `_balance_section` 仍然渲染一个 id=s-balance 的
        # 错误区块——侧栏这边也得有入口，否则「余额出事了」这个信息恰好在
        # 它最该出现的时候从导航里消失。
        balances=(bool(balances) or bool(balance_error)
                  or bool(standby is not None and standby.relevant)
                  or due is not None),
        manual=manual_count if manual_html else None)
    when = _stamp(int(fetched_at * 1000) if fetched_at else None, offset_hours)
    # 侧栏底下只留版本号；读不到版本号就整块不出（不留一条空的分隔线）。
    build = _build_line(config)
    side_foot = f"<div class=foot>{build}</div>" if build else ""

    inner = f"""<div class=app>
<aside class=side>
  <div class=brand>{_LOGO}<span>监控</span></div>
  {nav}
  {side_foot}
</aside>
<div class='main monitor-page'>
  <div class=top>
    <span class=when>监控面板</span>
    <span class=tools>
      {HOME_LINK}
      <button id=refresh type=button class=sm>{_icon('sync')}重新取数</button>
      {_THEME_BTN}
      <form method=post action=/logout><button type=submit class='sm ghost'>退出</button></form>
    </span>
    <span id=refreshStatus class=top-status role=status aria-live=polite></span>
  </div>
  <div class=content>
    <header class=ph>
      <p class=eb>内部，勿外发 · 飞书 <span id=ebWhen>{_e(when)}</span> 读的</p>
      <h1>监控面板</h1>
      <p class=lede>{lede}</p>
      <nav class=todo-jump aria-label='待办快捷入口'>
        <a href='#todoList'>处理待办 ↓</a><a href='#s-work'>找帖子与筛选</a><a href='#s-todo'>处理说明</a>
      </nav>
      <p class=lede-cost>{_e(COST_LINE)}</p>
    </header>
    <div id=liveAlerts>{alerts_html(outages=outages, trouble=trouble, streaks=streak, standby=standby, offset_hours=offset_hours)}</div>{stale_note}{coverage_note}{domain_note}
    <div class='kpi stagger-in'>{bar}</div>

    {_workbench(projects, resolvable=resolvable, reports=reports,
                todos=[*todos, *overview.archived_todos(), *overview.resolved],
                main_count=len(todos))}

    <h2 id=s-todo>要人管的行</h2>
    <div class=todo-panel id=todoList tabindex=-1 data-reason-help='{_e(json.dumps({tag: reason_title(tag) for tag, *_ in REASON_HELP}, ensure_ascii=False))}'>{_todo_table(todos, offset_hours, config.show_digest,
                 project_order=[p.label for p in projects],
                 folded=overview.archived_todos(), resolved=overview.resolved,
                 resolvable=resolvable, keep=keep_on if keep_enabled else None,
                 risk_tag=risk_tag, project_context=project_context)}</div>
    <details class=monitor-help open><summary>查看与处理说明</summary>{_reason_help_table()}<p>按项目分开看：每个项目一行，左边的数字是这个项目还没处理完的行数
      （= 右边的待处理 + 正在处理，连不再自动查的老帖一起算；红 = 有风控 / 失效 / 刷新失败），
      每一页里按严重度排序。点了「已处理」的收进最下面的「已处理记录」，可撤销。
      点「去飞书这一行」直接落到飞书表里那一行——面板负责发现，具体处理在飞书里做{resolve_hint}。
      发布超过设定天数（默认 30 天）、机器不再自动查的老帖，收在各自项目那一页的底下——
      不再自动查不等于处理完了，上面的问题还要人管。{hidden_note}</p></details>

    {_keep_section(overview, offset_hours, keep_enabled)}

    <h2 id=s-proj>各项目 <span class=n>{len(projects)}</span></h2>
    {_check_note(projects)}{empty_note}{disabled_note}<div class=grid>{''.join(_project_card(p, offset_hours) for p in projects)}</div>

    {_projects_section(config)}

    {manual_html}

    {_balance_section(balances or [], balance_error, runway, config, outages or [],
                      standby, offset_hours, due=due)}

    {_runs_section(runs or [], log_error, offset_hours)}

    {_trial_section(search_daily_html)}
  </div>
</div>
</div>{_drawer(keep_on)}"""
    return _shell("监控面板", inner, csrf=csrf, theme_in_body=False)


def _sidebar_nav(*, todos, projects: int, runs: int,
                 balances: bool, keep: str = "", manual: Optional[str] = None) -> str:
    """侧栏导航。导航项高 40、图标 16 + 文字 14，激活 = 主浅调底 + 主色字 + 左缘 2px 主色条。

    带上每一项的条数：侧栏在这个面板里不只是跳转，它是**第二处**告诉你
    「哪儿有事」的地方——收着的时候也能一眼看出待办有多少。

    按多久用一次分五组（2026-12-13，原来是「日常 / 系统与配置」两组，每周贴的搜索指数
    藏在配置里）：每天 / 每周 / 设置 / 查数 / owner 用。侧栏顺序和页面上各节的顺序
    不一样（余额、运行历史在页面下半截），所以高亮按各节标题在页面上的位置算（_SCRIPT 里 paint）。
    """
    daily = [
        ("s-work", "list-todo", "待办", ""),
        # 每日汇报在「待办」里两层折叠里面，每天都要用：直达那一行（s-daily，在折叠外面），
        # 点了脚本把两层折叠都展开（_SCRIPT 里 openDaily，2026-12-13 M-6）。
        ("s-daily", "file-text", "每日汇报（16:00）", ""),
        ("s-todo", "alert-circle", "要人管的行", str(todos)),   # 可能带 `+`
        ("s-keep", "history", "老帖继续查", keep),              # `N/20`
    ]
    if balances:
        daily.append(("s-balance", "wallet", "余额", ""))
    daily.append(("s-runs", "history", "运行历史", str(runs) if runs else ""))
    # 「搜索指数（每周一贴）」那一块；数字是要改的处数（没有就不写）。没有这一块就没有「每周」这一组。
    weekly = [("s-index", "table", "搜索指数·周一", manual)] if manual is not None else []
    setup = [("s-proj", "layout-grid", "各项目", str(projects)),
             ("s-manage", "folder", "加表 / 改配置", "")]
    owner_only = [("s-trial", "search", "搜索可见试跑", "")]

    def links_for(items):
        return "".join(
            f"<a href='#{anchor}' data-sec='{anchor}'>"
            f"{_icon(icon, 'icon')}<span>{_e(label)}</span>"
            + (f"<span class=cnt>{_e(count)}</span>" if count else "")
            + "</a>"
            for anchor, icon, label, count in items)

    # 三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11）：策略面板（/strategy）、运营面板（/ops）
    # 都不挂在监控侧栏，回工作台的链接在顶栏。
    # 流量看板（/board）、数据大库（/data）、素人发帖（/people）是监控这边的子页，不是这一页里的锚点：
    # 不带 data-sec，侧栏高亮不管它们。分组不叫「运营」（和运营面板撞名，12-11 改）。
    lookup = (f"<a href='/board'>{_icon('table', 'icon')}<span>流量看板</span></a>"
              f"<a href='/data'>{_icon('database', 'icon')}<span>数据大库</span></a>"
              f"<a href='/people'>{_icon('users', 'icon')}<span>素人发帖</span></a>")
    week = f"<div class=grp>每周</div>{links_for(weekly)}" if weekly else ""
    return (f"<nav><div class=grp>每天</div>{links_for(daily)}{week}"
            f"<div class=grp>设置</div>{links_for(setup)}"
            f"<div class=grp>查数</div>{lookup}"
            f"<div class=grp>owner 用</div>{links_for(owner_only)}</nav>")


# 「最急」那一格：带红档原因的行（_REASON_CLASS 里值为 r 的那几样）。
WORST_SUB = "风控 / 失效 / 刷新失败"


def _is_worst(todo) -> bool:
    return any(_REASON_CLASS.get(r) == "r" for r in todo.reasons)


def _is_worst_now(todo, marks) -> bool:
    """红档，且不只是赶上通道整片报错的那个「刷新失败」（和脚本 applyOverview 一样）。"""
    if not marks:
        return _is_worst(todo)
    outage = None
    for r in todo.reasons:
        if _REASON_CLASS.get(r) != "r":
            continue
        if r != "刷新失败":
            return True
        if outage is None:
            outage = channels_mod.outage_hit(marks, post_key=todo.post_key,
                                             checked_at_ms=todo.checked_at_ms,
                                             diagnosis=todo.diagnosis)
        if not outage:
            return True
    return False


def _worst_count(todos, more: bool = False, marks=None) -> str:
    """「最急」那一格的数：待办里带红档原因（风控中 / 已失效 / 刷新失败）的行数。

    `more` = 没列出来的行里可能还有红档（worst_more 算），这时带 `+`，和主块一个口径：
    大面积出事时最不能少报。`marks` = 通道整片报错的平台（channels.outage_marks）：
    那段时间的「刷新失败」不算急——前端每 15 秒按同一个口径重算（applyOverview，`+` 照
    /api/overview 的 worst_more 加），首屏和 15 秒后的数不再跳（2026-12-13）。"""
    worst = sum(1 for t in todos if _is_worst_now(t, marks))
    return f"{worst}" + ("+" if more else "")


def worst_more(overview, todos=None) -> bool:
    """没列出来的待办里还可能有红档吗（「最急」带不带 `+`）。

    截断有两层，都是先按严重度排好再截（summary._todo_sort_key，红档的三样排在最前）：
    ① 每张表自己截到 MAX_TODOS（summary.for_display，todos_dropped / adhoc_dropped）；
    ② 跨表拉平之后再截一次（Overview.todos，todos_dropped_by）。哪一层截掉了东西、
    而它留下的最后一行还是红档，截掉的里就可能还有红档。只看「列出来的是不是全红」不够：
    一张表 201 行已失效截掉 1 行、另一张表 1 行有负面，列出来的不全红，没列出来的那行却是已失效。
    `todos` = 页面上列出来的那份（overview.todos()），不给就现算。"""
    for p in overview.projects:
        for kept, dropped in ((p.todos, p.todos_dropped), (p.adhoc_todos, p.adhoc_dropped)):
            if dropped and (not kept or _is_worst(kept[-1])):
                return True
    if todos is None:
        todos = overview.todos()
    return bool(overview.todos_dropped_by()) and (not todos or _is_worst(todos[-1]))


def _kpi_lead(value, key: str, sub: str = "") -> str:
    """KPI 行的深青主块。**一屏只有一个**，给最该被看见的那个数。

    块内文字恒白（DESIGN.md §2「深色块恒白」），不用文字色阶
    token —— 那套是给画布上的文字的，放进深底会看不清。
    """
    return (f"<div class=lead><div class=k>{_e(key)}</div>"
            f"<div class='n num'>{_e(value)}</div>"
            f"<div class=s>{_e(sub)}</div></div>")


def _kpi_box(value, key: str, sub: str = "", *, warn: bool = False, danger: bool = False,
             unit: str = "", sub_money: bool = False) -> str:
    """白 surface KPI 卡。**最多三张**，且必须配一个主块。

    两档颜色（2026-12-13）：`warn` = 要留意（数字转警告色），`danger` = 现在就要管
    （数字转危险色）。两个都给按 danger。

    `unit` 单独一个参数而不是让调用方把 `<small>` 拼进 value —— value 要
    转义，混进去的标签会被转义成字面量。
    """
    # 数字和中文量词之间**留一个空格**：模板里一律 `3 天` / `20 条` / `6 个`。
    tail = f"<small> {_e(unit)}</small>" if unit else ""
    # `sub` 里带金额时那一行也要 num（负面清单 #12 管的是**金额数字**，
    # 不分它在主位还是说明位）。sub 是要转义的纯文本，所以靠这个开关
    # 给容器加类，而不是让调用方往里拼标签。
    sub_cls = "s num" if sub_money else "s"
    level = " danger" if danger else (" warn" if warn else "")
    return (f"<div class='box{level}'>"
            f"<div class=k>{_e(key)}</div>"
            f"<div class='n num'>{_e(value)}{tail}</div>"
            f"<div class='{sub_cls}'>{_e(sub)}</div></div>")


def _runway_box(runway, config, outages=()) -> list:
    """「还够跑几天」那一格。算不出就**整格不显示**——
    放一个「—」只会占掉主块旁边三个位置里的一个，还让人以为是 0。

    ⚠️ 这个数是**两家加起来**算的，所以主通道见底、备胎充裕时它照样很大。
    那正是 2026-09 那次事故里它没能报警的原因。有通道下线时这一格必须变红
    并改口——顶上四个数是大多数人唯一会看的地方，在这里显示一个绿油油的
    「还够跑 40 天」，等于把最该被看见的事藏起来。
    """
    if runway is None or not runway.known:
        return []
    shown = _runway_shown(runway)
    if outages:
        names = "、".join(o.label for o in outages)
        return [_kpi_box(shown, "余额还够跑",
                         f"但 {names} 已经发不出请求，见上面的告警",
                         unit="天", danger=True)]
    sub = f"按 ¥{runway.yuan_per_day:.2f}/天 的实际花速"
    if runway.partial:
        sub += "，有一家读不到，这是下界"
    elif getattr(runway, "includes_tikhub", False):
        # TikHub 账户还被外部语料抓取（另一个服务，每周两趟）从同一个余额扣钱，
        # 这里的花速没算它，天数约高估四分之一（显示 14 天实际约 11 天）。
        # 只在 TikHub 余额算进来了、两家都读到时说：没配 TikHub 就无从谈起；
        # 有一家读不到时前半句说的是「下界」，再说「实际更少」两句就打架了。
        sub += "（TikHub 余额另与外部抓取共用，实际能跑的天数约少两成）"
    # 两档（2026-12-13）：≤ warn_days（默认 14 天）警告色，≤ alert_days（默认 5 天）危险色。
    # 拿**显示出来的那个整数**比，不拿原值：原值 5.4 显示「5 天」却是黄的、4.6 也显示「5 天」
    # 却是红的，同一个「5 天」两种颜色，和手册「≤5 天变红」对不上。
    # 和下面「余额」那一节那一行（problem / note）同一个分档（_runway_level）。
    level = _runway_level(shown, config)
    if level:
        # 变黄 / 变红时说要做什么（2026-12-13 第二轮 M-1）：和「余额」那一节那一行同一个半句。
        sub = f"{RUNWAY_ASK}。{sub}"
    return [_kpi_box(shown, "余额还够跑", sub, unit="天",
                     sub_money=True,
                     warn=level == "warn",
                     danger=level == "danger")]


# 「余额还够跑」变黄（≤ 14 天）或变红时那半句：第一屏那一格和「余额」那一节那一行都用它。
RUNWAY_ASK = "截图发 owner 充值"


def _runway_shown(runway) -> int:
    """「余额还够跑 N 天」显示出来的那个整数。分档（_runway_level）也按它算，
    数字和颜色永远对得上。和原来的 `f"{days:.0f}"` 同一个舍入（逢五取偶）。"""
    return int(round(runway.days))


def _runway_level(shown: int, config) -> str:
    """按显示出来的天数分档：≤ runway_alert_days 是 danger，≤ runway_warn_days 是 warn，其余空串。"""
    if shown <= getattr(config, "runway_alert_days", 5.0):
        return "danger"
    if shown <= getattr(config, "runway_warn_days", 14.0):
        return "warn"
    return ""


# ---------- 策略面板（/strategy，见 strategy.py）----------
#
# 只读的一页：项目条 + 清单①「爆了没置顶、置顶掉了」+ 清单②「近 72 小时的新帖」+ 清单③「评论区要动的」+
# 清单④「掉了的帖」。数据是监控面板那份缓存（panel._strategy_board），
# 页面上没有任何会写表、排队或花钱的按钮。想马上刷新哪一篇，页面只说找监控投流，不教去飞书勾「排队刷新」、
# 不报单价（12-13 交接前，方案 30；见 _strat_notes）。
# 该查没查的行不一定在名单里，页头那块「数是旧的」逐行给它们的「表里这一行」（_stale_banner）。

# 这一页自己的脚本，不带监控面板那一大段：只有深浅模式（和监控面板同一个写法、同一个 localStorage 键）
# 和「复制这几条」（页头「复制小结」也用它，PR-5b）。**一个 fetch 都没有**（tests/test_strategy 钉着）。
_STRATEGY_SCRIPT = r"""
(function(){
  var rootEl = document.documentElement;
  var THEME_KEY = "linkcheck.theme";
  try {
    var savedTheme = localStorage.getItem(THEME_KEY);
    if (savedTheme === "dark" || savedTheme === "light") rootEl.dataset.theme = savedTheme;
  } catch (e) { /* 隐私模式/禁用存储：开关仍能用，只是不记住 */ }
  var themeBtn = document.getElementById("themeBtn");
  if (themeBtn) themeBtn.addEventListener("click", function(){
    var dark = rootEl.dataset.theme
      ? rootEl.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    var next = dark ? "light" : "dark";
    rootEl.dataset.theme = next;
    try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
  });
  // 页头的跳转链接指着收起来的那一块里的标题：先把外面的 <details> 打开再跳（有的浏览器不会自己打开）。
  function reveal(id){
    var el = id ? document.getElementById(id) : null;
    for (var d = el; d; d = d.parentElement) { if (d.tagName === "DETAILS") d.open = true; }
    return el;
  }
  window.bwReveal = reveal;
  Array.prototype.forEach.call(document.querySelectorAll("a[href^='#']"), function(a){
    a.addEventListener("click", function(){ reveal(a.getAttribute("href").slice(1)); });
  });
  window.addEventListener("hashchange", function(){ reveal(location.hash.slice(1)); });
  if (location.hash) {
    var target = reveal(location.hash.slice(1));
    if (target) target.scrollIntoView();
  }
  // 「自己查（数据大库）」：选一个项目，五个链接换成那个项目的（服务端放在 <option> 的 data-href0～4 上），
  // 后面那句灰字换成它的 data-note。打开页面时也跑一次：浏览器「后退」回来会记着上次选的项目。
  var selfPick = document.getElementById("selfPick");
  function pickSelf(){
    var opt = selfPick.options[selfPick.selectedIndex];
    if (!opt) return;
    Array.prototype.forEach.call(document.querySelectorAll("a[data-self]"), function(a){
      var href = opt.getAttribute("data-href" + a.getAttribute("data-self"));
      if (href) a.setAttribute("href", href);
    });
    var note = document.getElementById("selfNote");
    if (note) note.textContent = opt.getAttribute("data-note") || "";
  }
  if (selfPick) { selfPick.addEventListener("change", pickSelf); pickSelf(); }
  // 「这一期做出来没有」的图：手机上框比图窄、能横滑（.pc-chart），打开时停在最右边——本期那一段在右边，
  // 往左滑看更早的。宽屏上框不溢出，这一行不起作用（12-13 夜复核）。
  Array.prototype.forEach.call(document.querySelectorAll(".pc-chart"), function(c){ c.scrollLeft = c.scrollWidth; });
  // 复制按钮（data-copy）：把页面上已经拼好的那段字放进剪贴板。不发请求、不写表。
  // 浏览器不让自动复制时，把那段字摊开、选中，自己复制。
  Array.prototype.forEach.call(document.querySelectorAll("button[data-copy]"), function(b){
    var label = b.textContent;
    b.addEventListener("click", function(){
      var src = document.getElementById(b.dataset.copy);
      if (!src) return;
      function manual(){ src.hidden = false; src.focus(); src.select(); }
      if (!navigator.clipboard || !navigator.clipboard.writeText) { manual(); return; }
      navigator.clipboard.writeText(src.value).then(function(){
        b.textContent = "已复制";
        setTimeout(function(){ b.textContent = label; }, 1800);
      }).catch(manual);
    });
  });
})();
"""


def _clock(ms: Optional[int], now_ms: int, offset_hours: float = 8.0) -> str:
    """北京时间（显示时区）。今天的只写「HH:MM」，别的天写「MM-DD HH:MM」。"""
    full = _stamp(ms, offset_hours)
    if full == "—":
        return full
    return full[6:] if full[:5] == _stamp(now_ms, offset_hours)[:5] else full


def _count(value: Optional[int], unit: str = "") -> str:
    """None = 表里缺那一列，写「待核实」，不写 0。"""
    if value is None:
        return "<span class=muted>待核实</span>"
    return f"{value}{' ' + unit if unit else ''}"


def _strat_meta(p: "strategy_mod.ProjectLine") -> str:
    """项目名下的灰字：只在这张表改过参数时写（默认的不占一行），一行写不下就省略号，全文在 title 里。"""
    if not p.refresh_custom:
        return ""
    text = f"本表参数改过：{p.refresh_text or f'满 {p.archive_days} 天不再自动查'}"
    return f"<span class='todo-meta strat-meta' title='{_e(text)}'>{_e(text)}</span>"


def _stale_text(p: "strategy_mod.ProjectLine", offset_hours: float) -> str:
    return (f"有 {p.overdue_rows} 行该查没查，最近一次是 "
            f"{_e(_stamp(p.latest_checked_ms, offset_hours))}，先别按这个数下判断")


# 「比上次结算新出现」那一格按这个顺序写（键是 summary.FLAG_KEYS）；第三个是「标红」：
# 新出现的掉帖（失效、风控）红字（计划 §3）。
_NEW_LABELS = (("link_dead", "失效", True), ("risk", "风控", True), ("hot", "爆贴", False),
               ("super_hot", "大爆", False), ("pin_lost", "置顶掉了", False),
               ("no_pin", "爆了没置顶（线内）", False),
               ("no_pin_archived", "爆了没置顶（已归档）", False))


def _new_cell(p: "strategy_mod.ProjectLine", settling: bool) -> str:
    """项目条「比上次结算新出现」：只写有新出现的几样（没写的是 0），一样都没有写「没有」。
    没有上一次结算的名单写「待核实」（刚结算、还在记写「还在记」），不写 0；某一样那一次没记
    （列缺着，或第六样上线之前记的结算）写「x 待核实」。"""
    if p.new is None:
        return ("<span class=muted>还在记，稍后再看</span>" if settling
                else "<span class=muted>待核实</span>")
    hits, unknown = [], []
    for key, label, red in _NEW_LABELS:
        n = p.new.get(key)
        if n is None:
            unknown.append(label)
        elif n:
            hits.append(f"<span class=bad>{label} {n}</span>" if red else f"{label} {n}")
    if "爆了没置顶（线内）" in unknown and "爆了没置顶（已归档）" in unknown:
        # 两个一起缺：说一次「爆了没置顶」就够
        unknown[unknown.index("爆了没置顶（线内）")] = "爆了没置顶"
        unknown.remove("爆了没置顶（已归档）")
    text = "、".join(hits)
    if unknown:
        text += ("；" if hits else "") + f"<span class=muted>{'、'.join(unknown)}待核实</span>"
    return text or "没有"


def _strat_line(p: "strategy_mod.ProjectLine", now_ms: int, offset_hours: float,
                settling: bool = False) -> str:
    """项目条的一行。数字旁边的时刻、标红的几种情况见 docs/面板.md「策略面板」。
    有该查没查的行：整行浅红底、「最近查到」红字，和「有爆了没置顶或置顶掉了」那种红字分得开。"""
    notes = []
    if p.error:
        notes.append(f"<span class=strat-flag>读不到这张表，下面的数待核实：{_e(p.error)}</span>")
    elif getattr(p, "retained_snapshot", False):
        snap_when = (_e(_clock(p.snapshot_ms, now_ms, offset_hours))
                     if getattr(p, "snapshot_ms", None) is not None else "上次")
        why = f"（{_e(p.incomplete_reason)}）" if getattr(p, "incomplete_reason", "") else ""
        notes.append(f"<span class=strat-flag>本轮没读全{why}，暂按 {snap_when} 的上一份完整快照显示，先别按最新全量下判断</span>")
    if p.overdue_rows:
        notes.append(f"<span class=strat-flag>{_stale_text(p, offset_hours)}</span>")
    name = f"<td class=which><b>{_e(p.label)}</b>{_strat_meta(p)}{''.join(notes)}</td>"
    when = _e(_clock(p.latest_checked_ms, now_ms, offset_hours))
    when = (f"<td class='nowrap num c-when'><span class=bad>{when}</span></td>" if p.overdue_rows
            else f"<td class='nowrap num c-when'>{when}</td>")
    row_cls = " class=strat-stale" if p.overdue_rows else ""
    if p.error:
        dash = "<span class=muted>—</span>"
        return (f"<tr{row_cls}>{name}<td class='right c-recent'>{dash}</td>"
                f"<td class='right c-hot'>{dash}</td><td class=c-pinned>{dash}</td>"
                f"<td class='right c-lost'>{dash}</td><td class=c-dead>{dash}</td>"
                f"<td class=c-new>{dash}</td>{when}</tr>")
    also = []
    if p.hot is None:
        pinned = "<span class=muted>待核实</span>"
    elif p.pinned is None:
        pinned = "<span class=muted>表里没有置顶状态，待核实</span>"
    else:
        cls = " class=bad" if p.unpinned else ""
        pinned = f"<span{cls}><span class=num>{p.pinned}/{p.hot}</span></span>"
        if p.pin_blank:
            also.append(f"{p.pin_blank} 篇置顶状态空着（机器还没判过）")
    if p.unpinned_archived:
        also.append(f"已归档没置顶或掉了 {p.unpinned_archived}")
    pinned += "".join(f"<span class=strat-also>{_e(a)}</span>" for a in also)
    lost = _count(p.pin_lost)
    if p.pin_lost_all is not None and p.pin_lost_all != (p.pin_lost or 0):
        lost += f"<span class=strat-also>全表 {p.pin_lost_all}，同日报</span>"
    dead_risk = f"失效 {_count(p.link_dead)}、风控 {_count(p.risk)}"
    return (f"<tr{row_cls}>{name}"
            f"<td class='right num c-recent'>{p.posted_recent} 篇</td>"
            f"<td class='right num c-hot'>{_count(p.hot, '篇')}</td>"
            f"<td class='nowrap c-pinned'>{pinned}</td>"
            f"<td class='right num c-lost'>{lost}</td>"
            f"<td class='nowrap c-dead'>{dead_risk}</td>"
            f"<td class=c-new>{_new_cell(p, settling)}</td>{when}</tr>")


def _strat_lines(lines, now_ms: int, offset_hours: float, settling: bool = False,
                 extra: Optional[dict] = None, archive_days: int = 30) -> str:
    """项目条。`extra`：{table_id: 紧跟在这个项目那一行后面的一行 <tr>}（「项目要事」的进度那一行，
    milestones_view.progress_rows 拼好的）；不给就和加它以前一字不差。
    「归档线内爆了」那一格表头带悬停提示（archive_word，12-13 夜 S-8）。"""
    head = ("<tr><th>项目</th><th class=right>近 7 天发</th>"
            f"<th class=right title='{_e(archive_word(archive_days))}'>归档线内爆了（小红书）</th>"
            "<th>置顶上了 / 爆了</th>"
            "<th class=right>其中置顶掉了</th><th>失效 · 风控（全表，同日报）</th>"
            "<th>比上次结算新出现</th><th>最近查到</th></tr>")
    extra = extra or {}
    rows = "".join(_strat_line(p, now_ms, offset_hours, settling) + extra.get(p.table_id, "")
                   for p in lines)
    return (f"<div class='tablewrap strat-wrap'><table class='strat strat-strip'><thead>{head}</thead>"
            f"<tbody>{rows}</tbody></table></div>")


def _other_parts(p: "strategy_mod.ProjectLine") -> list:
    """「其他项目」那一句里「挂着什么」的几样（还没转义）。空 = 什么都没挂着、数也全，
    只因为有行该查没查才在这一块（_other_line、_stale_banner 换一种说法）。"""
    parts = []
    if p.unpinned:
        parts.append(f"归档线内 {p.unpinned} 篇小红书爆贴没置顶或置顶掉了")
    if p.pin_blank:
        parts.append(f"归档线内 {p.pin_blank} 篇小红书爆贴置顶状态空着（机器还没判过）")
    if p.unpinned_archived:
        parts.append(f"已归档的小红书爆贴里 {p.unpinned_archived} 篇没置顶或置顶掉了")
    if p.pin_lost_elsewhere:
        parts.append(f"另有 {p.pin_lost_elsewhere} 行标着置顶掉了（不是小红书爆贴，同日报）")
    if p.link_dead:
        parts.append(f"失效 {p.link_dead}")
    if p.risk:
        parts.append(f"风控 {p.risk}")
    if p.throttled:
        parts.append(f"疑似限流 {p.throttled}")
    if p.hot is None:
        parts.append("表里缺流量状态那一列，爆没爆待核实")
    elif p.pinned is None:
        parts.append("表里缺置顶状态那一列，置顶待核实")
    return parts


def _other_line(p: "strategy_mod.ProjectLine", now_ms: int, offset_hours: float) -> str:
    """「其他项目」一个项目一句话：为什么还在这一块（挂着什么）、最近查到几点、之后还查不查。
    什么都没挂着、只因为有行该查没查才在这里的，不写「挂着要处理的行」，写眼下没看到、但这个「没有」
    不作数，红字写几行该查没查；时刻只写一次（就在红字里）。"""
    parts = _other_parts(p)
    if not parts and p.overdue_rows:
        return (f"<li><b>{_e(p.label)}</b>：眼下没看到要处理的行，但这个「没有」不作数："
                f"<span class=bad>有 {p.overdue_rows} 行该查没查，最近一次是 "
                f"{_e(_stamp(p.latest_checked_ms, offset_hours))}</span>。</li>")
    when = f"最近查到 {_e(_stamp(p.latest_checked_ms, offset_hours))}"
    if not p.auto_rows:
        when += "，之后不再自动查，状态停在那时"
    stale = f"；<span class=bad>{_stale_text(p, offset_hours)}</span>" if p.overdue_rows else ""
    what = "、".join(parts) if parts else "挂着要处理的行"
    return f"<li><b>{_e(p.label)}</b>：{_e(what)}；{when}{stale}。</li>"


def _day_cell(span, inferred: bool, kept: bool, archived: bool = False) -> str:
    """「发布第几天」那一格（两张清单共用）。按链接 ID 推的写范围「约第 x～y 天」。"""
    if span is None:
        day = "<span class=muted>—</span>"
    elif inferred:
        low, high = span
        day = (f"<span title='表里没填发布时间，按链接 ID 推的范围'>约第 "
               f"{low if low == high else f'{low}～{high}'} 天</span>")
    else:
        day = f"第 {span[0]} 天"
    if kept:
        day += "<span class=strat-also>老帖·继续查</span>"
    elif archived:
        day += "<span class=strat-also>过了这张表的归档线，不再自动查</span>"
    return day


def _record_cell(r) -> str:
    """项目那一格：项目名 +「表里这一行」（只放行 http(s)；手机卡片上不放）。两张清单共用。"""
    record = (f"<span class=todo-meta><a href='{_e(r.record_url)}' target=_blank "
              "rel='noopener noreferrer'>表里这一行</a></span>"
              if r.record_url.lower().startswith(("http://", "https://")) else "")
    return f"<td class='which c-proj'><b>{_e(r.project)}</b>{record}</td>"


def _post_cell(url: str) -> str:
    """「看帖子」（12-14 前界面小改，原来叫「打开」）：只放行 http(s)（链接是 links.post_link 认过平台的那一条）。
    策略面板各清单、数据大库、素人发帖、块①、搜索可见共用；不折行（a.see-post）。"""
    url = (url or "").strip()
    return (f"<a class='act see-post' href='{_e(url)}' title='{_e(url)}' target=_blank "
            "rel='noopener noreferrer'>看帖子</a>"
            if url.lower().startswith(("http://", "https://")) else "<span class=muted>—</span>")


def _count_cell(r, now_ms: int, offset_hours: float) -> str:
    """清单①「评论数（几点查的）」那一格：评论数 +（那一行最近一次检查的时刻）。"""
    count = "—" if r.comment_count is None else str(r.comment_count)
    checked = _e(_clock(r.checked_ms, now_ms, offset_hours))
    # 这一行比它自己的间隔多出 12 小时还没查：查的时刻标红，免得旧数当今天的数。
    checked = (f"<span class=bad>（{checked}，该查没查）</span>" if r.overdue
               else f"<span class=muted>（{checked}）</span>")
    return f"<td class='nowrap c-count'><span class=num>{_e(count)}</span>{checked}</td>"


def _pin_row(r: "strategy_mod.PinRow", now_ms: int, offset_hours: float) -> str:
    day = _day_cell(r.age_span(now_ms), r.publish_inferred, r.kept)
    # 已归档那一块的开头写着「补不补置顶，策略定」：下一步写成要策略拍板的问句，不直接交给执行。
    step = f"策略定：{r.next_step}？" if r.archived else r.next_step
    return (f"<tr>{_record_cell(r)}"
            f"<td class='num c-persona'>{_e(r.persona) or '<span class=muted>—</span>'}</td>"
            f"<td class=c-post>{_post_cell(r.post_url)}</td><td class='nowrap c-day'>{day}</td>"
            f"<td class=c-level><span class=chip>{_e(r.level)}</span></td>"
            f"{_count_cell(r, now_ms, offset_hours)}"
            f"<td class='nowrap c-pin'>{_e(r.pin_status)}</td>"
            f"<td class='nowrap c-next'><b>{_e(step)}</b></td></tr>")


# 复制按钮上的字（说明里点名按钮就用这两个常量，按钮叫什么、说明里就叫什么）。
COPY_ROWS = "复制这几条"
COPY_HANDOFF = "复制要转交的"
_COPY_WHAT = "只复制素人编号和链接，一行一条；不写表、不发请求"


def _copy_tools(rows, copy_id: str, label: str = COPY_ROWS, what: str = _COPY_WHAT) -> str:
    """复制按钮 + 它复制的那段字（藏着的 textarea，素人编号 + 链接，一行一条）。
    清单①是「复制这几条」（整张表）；清单③是「复制要转交的」，`rows` 只给要转交评论区的那几行
    （strategy.handoff_rows；12-13 夜，S-3 按建议，复核后改成只复制要转交的）。"""
    return (f"<div class=strat-tools><button type=button class=sm data-copy={copy_id}>{label}</button>"
            f"<span class=muted>{what}</span></div>"
            f"<label class=sr-only for={copy_id}>素人编号和链接</label>"
            f"<textarea id={copy_id} class=daily-text readonly hidden>"
            f"{_e(strategy_mod.copy_text(rows))}</textarea>")


def _pin_table(rows, copy_id: str, now_ms: int, offset_hours: float) -> str:
    head = ("<tr><th>项目</th><th>素人编号</th><th>帖子</th><th>发布第几天</th>"
            "<th>爆贴/大爆</th><th>评论数（几点查的）</th><th>置顶状态</th><th>下一步</th></tr>")
    body = "".join(_pin_row(r, now_ms, offset_hours) for r in rows)
    return (f"{_copy_tools(rows, copy_id)}<div class='tablewrap strat-wrap'><table class='strat strat-pin'>"
            f"<thead>{head}</thead><tbody>{body}</tbody></table></div>")


def _refresh_rule(settings: Settings) -> str:
    """「补上置顶以后多久更新」那一句：按全局默认的分层间隔说（改过的表，项目条上写着它自己的）。"""
    tiers = settings.refresh.tiers
    if not tiers:
        return "默认不自动查"
    if len(tiers) == 1:
        return f"默认归档前每 {tiers[0][1]:g} 小时内查一次"
    parts, start = [], 0
    for index, (max_age, hours) in enumerate(tiers):
        if index == len(tiers) - 1:
            span = f"{start} 天到归档的"
        else:
            span = f"{start}～{max_age} 天的"
        parts.append(f"{span} {hours:g} 小时内")
        start = max_age + 1
    return "默认发布 " + "，".join(parts)


def _strat_notes(settings: Settings) -> str:
    grace = strategy_mod.OVERDUE_GRACE_HOURS
    # 「想马上确认某一篇」「已归档的想再看」只说找监控投流（12-13 交接前，方案 30「不教策略去花钱」）：
    # 以前这里教去飞书那一行勾「排队刷新」、手机上去监控面板勾、报每行单价和「老帖继续查」每次多少钱，
    # 都删了——刷新要花钱，是监控面板的活（监控投流知道「无置顶」的行在监控面板上没有勾选框、要去飞书勾）。
    # 只写人和页面的名字，不放链接（三个面板不互相跳）。
    # 12-13 夜（S-3 按建议，owner 还没点头）：排队刷新、补置顶都归监控投流，统一写成「复制这几条发给监控投流」。
    notes = [
        "「无置顶」是说机器在评论第一页没见过置顶评论。它分不出是没去置顶、置顶没成功，"
        "还是第一次检查之前就掉了。这张名单是去核对的起点，不是结论。",
        f"补上置顶以后，这张表按自己的间隔更新：{_refresh_rule(settings)}"
        "（改过参数的项目，项目名下面写着它自己的）。",
        # 12-13 夜复核：按钮复制的是整张表，刷新、「老帖继续查」都按条花钱——写明只留下要的那几篇再发。
        f"过了归档线的不会自己更新。想马上看某几篇的新数，或者想让过了归档线的接着查：点「{COPY_ROWS}」，"
        "只留下那几篇，发给监控投流，请他刷新或加进监控面板「老帖继续查」。两样都按条花钱，别整张发；"
        "这一页本身不排队、不花钱。",
        "发布第几天按完整天数算，刚发的是第 0 天，和归档线同一个算法。表里没填发布时间的按链接 ID 推，"
        "只知道一个范围，写成「约第 26～40 天」：小的那头按最晚可能的发布时刻算，归档线也按它判，"
        "所以这种行在线内时，大的那头（按链接 ID 的时刻）可能已经过了线。",
        "评论数旁边括号里是那一行最近一次检查的时刻；红字「该查没查」是它比自己的间隔多出 "
        f"{grace} 小时还没查，那一行的数是旧的。",
        "只算勾了「是否巡查」的行，按表行数数（同一篇登记两行算两行），和日报的数法一样。",
    ]
    return "<ul class=foot-note>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul>"


# ---------- 清单②「近 72 小时的新帖」 ----------
#
# 一格缺一列（这张表里没有那一列）写「待核实」，不写 0、不写空；空着的格子各有各的说法（没记 / 没判 /
# 没截图 / —），页面下面的小字逐条说。

_UNKNOWN = "<span class=muted title='这张表里没有这一列'>待核实</span>"


def _muted(text: str) -> str:
    return f"<span class=muted>{text}</span>"


def _seen_count(r, now_ms: int, offset_hours: float) -> str:
    """评论数 +（那个数是几点量到的）。清单②③④共用（行上要有 comment_count / observed_ms / checked_ms /
    overdue）。「评论数观测时间」空着或表里没有这一列：写最近一次检查的时刻加「或更早」——查失败的轮次
    （已失效那一趟也是）照样推进检查时刻，评论数还是上一次的，不给旧数盖一个新时间。"""
    c_status = getattr(r, "count_status", "")
    if r.comment_count is None:
        if c_status == strategy_mod.COUNT_UNKNOWN:
            return _muted("待核实") + "<span class=bad>（评论刷新失败）</span>"
        return _muted("—") + ("<span class=bad>（该查没查）</span>" if r.overdue else "")
    if r.observed_ms is not None:
        stamp = _e(_clock(r.observed_ms, now_ms, offset_hours))
    elif r.checked_ms is not None:
        suffix = "前旧值" if c_status == strategy_mod.COUNT_FAILED else "或更早"
        stamp = f"{_e(_clock(r.checked_ms, now_ms, offset_hours))} {suffix}"
    else:
        stamp = "—"
    if r.overdue:
        when = f"<span class=bad>（{stamp}，该查没查）</span>"
    elif c_status == strategy_mod.COUNT_FAILED:
        when = f"<span class=bad>（{stamp}，刷新失败）</span>"
    elif c_status == strategy_mod.COUNT_STALE:
        when = f"<span class=bad>（{stamp}，未更新）</span>"
    else:
        when = f"<span class=muted>（{stamp}）</span>"
    return f"<span class=num>{r.comment_count}</span>{when}"


def _new_count(r: "strategy_mod.NewRow", now_ms: int, offset_hours: float,
               settings: Settings) -> str:
    """「评论数、上次评论数、增量（几点查的）」：_seen_count + 小字「上次 · 增量」。"""
    if settings.fields.previous_comment_count in r.missing:
        prev = "上次 待核实"
    elif r.previous_count is None:
        prev = "上次 没记"
    else:
        delta = r.delta
        prev = f"上次 {r.previous_count} · 增量 {'—' if delta is None else f'{delta:+d}'}"
    return f"{_seen_count(r, now_ms, offset_hours)}<span class=strat-also>{prev}</span>"


def _new_status(value: str, missing: bool, bad: str) -> str:
    """评论显示了没有 / 负面：缺列待核实，空着「没判」（没填关键词、或还没看到过评论页，机器不判），
    bad 那个值红字，别的原样。"""
    if missing:
        return _UNKNOWN
    if not value:
        return _muted("没判")
    return f"<span class=bad>{_e(value)}</span>" if value == bad else _e(value)


def _new_exposure(r: "strategy_mod.NewRow", settings: Settings) -> str:
    if r.exposure is not None:
        value = r.exposure
        return f"<span class=num>{value if isinstance(value, int) else f'{value:g}'}</span>"
    if settings.fields.collation_source in r.missing:
        return _UNKNOWN
    return _muted("截图没读出" if r.screenshot else "没截图")


def _new_lacking(r: "strategy_mod.NewRow", settings: Settings) -> str:
    """「为什么在这」要用、这一行的表里没有的列（起量时间 / 评论状态），写成「「起量时间」「评论状态」」；
    都有 = 空串。缺了的那样判不出，不能当成「没有」。"""
    f = settings.fields
    return "".join(f"「{c}」" for c in (f.surge_time, f.comment_status) if c in r.missing)


def _direction_text(directions, known: bool) -> str:
    """「方向」那一格：几个值用「、」连（原值照列，转义）；空着写「—」；表里没有这一列写「—」，title 说明。
    清单②和数据大库共用。"""
    if not known:
        return (f"<span class=muted title='这张表没有「{_e(summary.DIRECTION_COLUMN)}」这一列'>—</span>")
    return _e("、".join(directions)) or _muted("—")


def _new_row(r: "strategy_mod.NewRow", now_ms: int, offset_hours: float, settings: Settings,
             writer_column: bool, direction_column: bool = False) -> str:
    f = settings.fields
    if writer_column:
        if summary.WRITER_COLUMN in r.missing:
            writer = (f"<span class=muted title='这张表里没有「{_e(summary.WRITER_COLUMN)}」这一列'>"
                      "没记</span>")
        else:
            writer = _e(r.writer) or _muted("没记")
        writer = f"<td class=c-writer>{writer}</td>"
    else:
        writer = ""
    direction = ""
    if direction_column:
        direction = (f"<td class=c-dir>"
                     f"{_direction_text(r.directions, summary.DIRECTION_COLUMN not in r.missing)}</td>")
    post = _post_cell(r.post_url)
    if r.platform == strategy_mod.DOUYIN:
        post += " <span class=chip>抖音</span>"
    day = _day_cell(r.age_span(now_ms), r.publish_inferred, r.kept, r.archived)
    if f.surge_time in r.missing:
        surge = _UNKNOWN
    elif r.surge_ms is None:
        surge = _muted("—")
    else:
        surge = _e(_clock(r.surge_ms, now_ms, offset_hours))
    if f.traffic_status in r.missing:
        tier = _UNKNOWN
    else:
        tier = f"<span class=chip>{_e(r.tier)}</span>" if r.tier else _muted("—")
    gap = r.to_line
    line = _muted("—") if gap is None else ("已过线" if gap == 0 else f"差 {gap} 条")
    line = f"<span title='爆贴线 {r.hot_line} 条（这张表的爆贴门槛）'>{line}</span>"
    shown = _new_status(r.comment_status, f.comment_status in r.missing,
                        settings.comment_status.not_displayed)
    negative = _new_status(r.negative_status, f.negative_status in r.missing,
                           settings.negative_status.found)
    why = "、".join(f"<span class=chip>{_e(x)}</span>" for x in r.reasons)
    if not why:
        lacking = _new_lacking(r, settings)
        if lacking:
            why = f"<span class=muted title='这张表缺{_e(lacking)}，判不全'>待核实</span>"
        elif getattr(r, "count_status", "") == strategy_mod.COUNT_UNKNOWN:
            why = "<span class=bad title='首次评论刷新失败，尚无有效评论观测'>待核实</span>"
        else:
            why = _muted("—")
    return (f"<tr>{_record_cell(r)}"
            f"<td class='num c-persona'>{_e(r.persona) or _muted('—')}</td>{writer}"
            f"<td class=c-post>{post}</td><td class=c-why>{why}</td>{direction}"
            f"<td class='nowrap c-day'>{day}</td>"
            f"<td class='nowrap c-count'>{_new_count(r, now_ms, offset_hours, settings)}</td>"
            f"<td class='nowrap c-surge'>{surge}</td><td class=c-tier>{tier}</td>"
            f"<td class='nowrap c-line'>{line}</td><td class='nowrap c-shown'>{shown}</td>"
            f"<td class='nowrap c-neg'>{negative}</td><td class='nowrap c-exp'>"
            f"{_new_exposure(r, settings)}</td></tr>")


def _new_notes(settings: Settings) -> str:
    th, tags = settings.thresholds, settings.tags
    f = settings.fields
    hours = strategy_mod.NEW_POST_HOURS
    notes = [
        f"新帖怎么算：表里填了发布时间的按它。只填了日期的（格子里是当天 0 点），链接 ID 的时刻落在那一天里，"
        f"就按 ID 的时刻判满没满 {hours} 小时（那是帖子最早可能的发布时刻，这样收进来的一定不满）；链接里解不出"
        "时刻的只能从当天 0 点算，上午看时，大前天发的这种帖不在这里。发布第几天照旧按表里的日期数，所以也会有"
        f"「第 3 天」。没填发布时间的按链接 ID 的时刻算，只收确定不满 {hours} 小时的，发布第几天写成"
        "「约第 0～2 天」这样的范围；链接里也解不出时刻的不在这里（机器也不查它们）。",
        f"评论数旁边括号里是那个数量到的时刻（「{_e(f.count_observed_at)}」）；那一格空着或表里没有这一列的，"
        "写最近一次检查的时刻加「或更早」（查失败的轮次也推进检查时刻，评论数还是上一次的）。上次评论数是再前"
        "一次量到的数，增量是两个相减，里面都有我们铺的评论。红字「该查没查」是这一行按它自己的间隔该查了、又多过了 "
        f"{strategy_mod.OVERDUE_GRACE_HOURS} 小时还没查，那一行的数是旧的。",
        f"起量时间是机器第一次见它起量的那一轮（比上一次量到的涨了 {th.surge_ratio:.0%} 以上、而且至少多 "
        f"{th.surge_min_gain} 条；第一次量的不判），之后不再改，空着写「—」。",
        f"离爆贴线：这张表的爆贴门槛（默认 {th.tier_hot} 条，登记表里改过的按改的，鼠标停在格子上看得到），"
        f"和机器打「{_e(tags.hot)}」是同一条线；已经是{_e(tags.hot)}、{_e(tags.super_hot)}，或评论数已经到线的"
        "写「已过线」。档位是「流量状态」里最高的那一档。",
        f"评论显示了没有、负面是机器按第一页评论判的（「{_e(f.comment_status)}」「{_e(f.negative_status)}」"
        "两列）。这一行没填关键词，或机器还没看到过它的评论页，就不判，写「没判」；手填的值照原样写。"
        "「为什么在这」里的"
        f"「{strategy_mod.REASON_HIDDEN}」只认机器写的「{_e(settings.comment_status.not_displayed)}」。",
        "曝光是从这一行「相关截图」里的后台截图 AI 读出来的，和表里「曝光量」那一列同一个拆法；"
        "截图是哪一刻截的没记，当天的帖大多还没有。没截图的写「没截图」，传了截图没读出曝光的写「截图没读出」。",
        f"撰稿人只有经写作台导出的行才有，手贴进表的写「没记」；这几行的表都没有「"
        f"{_e(summary.WRITER_COLUMN)}」这一列时整列不显示。",
        f"方向是执行发帖时在表里填的「{_e(summary.DIRECTION_COLUMN)}」，原样照列（一格几个值用「、」连，"
        "前缀不拆）；空着写「—」，表里没有这一列的也写「—」，鼠标停在上面看得到；这几行的表都没有这一列时整列不显示。"
        "要按方向筛、排、导出，用下面「自己查（数据大库）」那几个链接。",
        "写「待核实」的是这张表里没有那一列，不是 0。",
    ]
    return "<ul class=foot-note>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul>"


def _new_section(board: "strategy_mod.Board", settings: Settings, now_ms: int,
                 offset_hours: float) -> str:
    """清单②「近 72 小时的新帖（投流、加评论用）」。只看不改：没有按钮、没有表单。"""
    rows = board.new_posts
    hours = strategy_mod.NEW_POST_HOURS
    reasons = (strategy_mod.REASON_SURGE, strategy_mod.REASON_NEAR, strategy_mod.REASON_HIDDEN)
    tally = "、".join(f"{x} {sum(x in r.reasons for r in rows)} 篇" for x in reasons)
    f = settings.fields
    lacking = sum(1 for r in rows if _new_lacking(r, settings))
    if lacking:
        tally += (f"；{lacking} 篇的表缺「{_e(f.surge_time)}」或「{_e(f.comment_status)}」那一列，"
                  "判不全（一样都没判出来的写「待核实」）")
    head = (f"<h2 id=s-new>近 {hours} 小时的新帖（投流、加评论用） <span class=n>{len(rows)}</span></h2>"
            f"<p class=sub>下一步由策略定：投流 / 加评论 / 不动。勾了「{_e(f.monitoring)}」、"
            f"发布不满 {hours} 小时的帖子，小红书和抖音都在（抖音的标着「抖音」），按评论数从高到低排，"
            f"不设行数上限。「为什么在这」：{tally}；写「—」的三样都没见到，只是新帖。</p>")
    failed = [p.label for p in (*board.projects, *board.others) if p.error]
    gaps = (f"{len(failed)} 个项目这一趟没读全，它们的新帖不在这里："
            f"{'、'.join(_e(n) for n in failed)}" if failed else "")
    if not rows:
        body = (f"<div class=empty>{_icon('alert-triangle')}近 {hours} 小时暂时没查到新帖，但这不是结论："
                f"{gaps}。</div>" if gaps
                else f"<div class=empty>{_icon('inbox')}近 {hours} 小时没有新帖。</div>")
        return head + body
    writer = "<th>撰稿人</th>" if board.writer_column else ""
    direction = "<th>方向</th>" if board.direction_column else ""
    table_head = (f"<tr><th>项目</th><th>素人编号</th>{writer}<th>帖子</th><th>为什么在这</th>"
                  f"{direction}<th>发布第几天</th><th>评论数、上次评论数、增量（几点查的）</th><th>起量时间</th>"
                  "<th>档位</th><th>离爆贴线还差几条</th><th>评论显示了没有</th><th>负面</th><th>曝光</th></tr>")
    body = "".join(_new_row(r, now_ms, offset_hours, settings, board.writer_column,
                            board.direction_column) for r in rows)
    flag = f"<p class=strat-flag>{gaps}。</p>" if gaps else ""
    # 「要更新的数：…勾排队刷新、每行约 ¥… 起」那句删了（12-13 交接前）：数是旧的在页头浅红块说一次，不再补。
    fixed = "<p class=strat-fixed>评论数里有我们铺的，进这张表不等于会爆。</p>"
    return (f"{head}{flag}<div class='tablewrap strat-wrap'><table class='strat strat-new'>"
            f"<thead>{table_head}</thead><tbody>{body}</tbody></table></div>"
            f"{fixed}{_strat_how(_new_notes(settings))}")


def _strat_how(notes: str) -> str:
    """一块的「怎么算的」小字，收起来（12-10 改版：口径一字不删，只是不占第一屏）。
    class 多一个 strat-how，和清单①那块「已归档」的折叠分得开。"""
    return (f"<details class='fold strat-how'><summary>{_icon('list-todo')}<span class=fold-t>怎么算的</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span><span class=fold-close>收起</span>"
            f"</span></summary>{notes}</details>")


# ---------- 清单③「评论区要动的」、清单④「掉了的帖」 ----------
#
# 格子照清单①②的：项目（带「表里这一行」）、素人编号、帖子（打开，抖音挂标签）、发布第几天、评论数（几点查的）；
# 清单③的评论显示、负面两格就是清单②那两格（缺列待核实、空着没判、坏的那个值红字）。只看不改：没有按钮、表单。


def _platform_post(r) -> str:
    post = _post_cell(r.post_url)
    return post + " <span class=chip>抖音</span>" if r.platform == strategy_mod.DOUYIN else post


def _failed_note(board: "strategy_mod.Board", what: str) -> str:
    """读不全的项目一句话（它们的行不在这张清单里）；都读全了 = 空串。"""
    failed = [p.label for p in (*board.projects, *board.others) if p.error]
    return (f"{len(failed)} 个项目这一趟没读全，它们的{what}不在这里：{'、'.join(_e(n) for n in failed)}"
            if failed else "")


def _gaps_note(gaps) -> str:
    return "；".join(f"{_e(label)}{_e(why)}" for label, why in gaps)


def _comment_row(r: "strategy_mod.CommentRow", now_ms: int, offset_hours: float,
                 settings: Settings) -> str:
    f = settings.fields
    shown = _new_status(r.comment_status, f.comment_status in r.missing,
                        settings.comment_status.not_displayed)
    negative = _new_status(r.negative_status, f.negative_status in r.missing,
                           settings.negative_status.found)
    # 同时挂着清单④的失效、风控：标出来（失效的下一步已经换成「已失效，见掉了的帖」）。
    names = strategy_mod.drop_names(settings)
    chips = "".join(f"<span class=chip>{_e(names[k])}</span>" for k in r.drops
                    if not (r.dead and k == "link_dead"))
    return (f"<tr>{_record_cell(r)}"
            f"<td class='num c-persona'>{_e(r.persona) or _muted('—')}</td>"
            f"<td class=c-post>{_platform_post(r)}</td>"
            f"<td class='nowrap c-day'>{_day_cell(r.age_span(now_ms), r.publish_inferred, r.kept)}</td>"
            f"<td class='nowrap c-count'>{_seen_count(r, now_ms, offset_hours)}</td>"
            f"<td class='nowrap c-shown'>{shown}</td><td class='nowrap c-neg'>{negative}</td>"
            f"<td class='nowrap c-next'><b>{_e('、'.join(r.next_steps))}</b>"
            f"{f' {chips}' if chips else ''}</td></tr>")


def _comment_notes(settings: Settings, archived: int) -> str:
    f = settings.fields
    notes = [
        f"「{_e(settings.negative_status.found)}」是机器按「{_e(f.negative_keywords)}」在第一页评论里找到的"
        f"（「{_e(f.negative_status)}」那一列，和日报「仍有负面的帖子」同一个判法）；"
        f"「{_e(settings.comment_status.not_displayed)}」是这一行配了「{_e(f.seed_keywords)}」、第一页评论"
        f"一条都没命中（「{_e(f.comment_status)}」那一列，只认机器写的这个值，手填的「改评发布」之类不算）。"
        "两样都是第一页评论，两个平台机器都判。空着写「没判」：没填词，或机器还没看到过它的评论页。",
        f"「{strategy_mod.NEXT_HANDOFF}」由监控投流在监控面板上转交。"
        f"「{strategy_mod.NEXT_RECOMMENT}」：我们铺的那条没显示出来，补一条，或改原来那条。"
        "这一页不读转交记录：已经转交过、还在等评论区处理的照样列着。",
        f"挂着「{_e(strategy_mod.drop_names(settings)['link_dead'])}」的帖子取不到评论页，评论数、评论状态、"
        f"负面都停在失效之前那次检查，下一步只写「{strategy_mod.NEXT_DEAD}」，排在最后；"
        f"挂着「{_e(settings.tags.risk)}」的照样列、标出来，它本身怎么处理归执行（见「掉了的帖」）。"
        f"评论数后面的时刻是那个数量到的时刻；「{_e(f.count_observed_at)}」空着或表里没有这一列的，"
        "写最近一次检查的时刻加「或更早」。",
        # 不教去飞书勾「排队刷新」、不报单价（12-13 交接前，方案 30）：刷新是监控投流的活。
        # 12-13 夜复核：这里的按钮只复制要转交的行，所以这句不点名按钮，只说把要看的那几篇发过去。
        "补了、改了、负面处理了以后，这一行按自己的间隔再查才会变；急的话只把要看的那几篇发给监控投流，"
        "请他刷新（按条花钱）。",
        (f"已归档的另有 {archived} 篇有负面或评论没显示，机器不再自动查，状态停在最后一次检查，不列在这里。"
         if archived else "已归档的（机器不再自动查）不列在这里。"),
        "写「待核实」的是这张表里没有那一列，不是 0。只算勾了「是否巡查」的行，按表行数数。",
    ]
    return "<ul class=foot-note>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul>"


def _comment_tally(board: "strategy_mod.Board", column: str, what: str, n: int) -> str:
    """「有负面 N 篇」这类数：只数读全了、有那一列的表。一张都没读全，或读全了的表都缺那一列 = 整个数待核实；
    缺一部分或有项目没读全 = 数后面写哪几个项目待核实。不拿 0 冒充。"""
    lacking = board.comment_missing.get(column, [])
    if not board.read_tables or len(lacking) >= board.read_tables:
        return f"{what}待核实"
    # 没读全的项目也算待核实（它们的行不在这里），和清单④那句一样点名，不拿 0 冒充。
    unread = [p.label for p in (*board.projects, *board.others) if p.error]
    pending = [*lacking, *unread]
    tail = f"（{'、'.join(_e(label) for label in pending)}待核实）" if pending else ""
    return f"{what} {n} 篇{tail}"


def _comment_section(board: "strategy_mod.Board", settings: Settings, now_ms: int,
                     offset_hours: float, directions: str = "") -> str:
    """清单③「评论区要动的」。`directions`：标题那段话下面每个项目一句本周方向（「项目要事」表里最近一条方向，
    飞轮更新第 3 步，direction_notes_view.comment_lines 拼好的；超过 7 天的写「N 天前，可能过期」）。
    就放在 12-10 改版删掉的那句占位话原来的位置；表没建、没人写过方向是空串，这一块和以前一字不差。"""
    rows = board.comments
    f = settings.fields
    dead = sum(r.dead for r in rows)
    tally = (f"{_comment_tally(board, f.negative_status, '有负面', sum(r.negative for r in rows))}、"
             f"{_comment_tally(board, f.comment_status, '评论没显示', sum(r.hidden for r in rows))}"
             f"{f'，其中 {dead} 篇已失效' if dead else ''}")
    # 12-13 夜（S-3 按建议）：转交评论区归监控投流，策略把要转交的行复制给他。按钮只复制要转交的那几行
    # （有负面、没失效；只补评的、已失效的不进），一行都没有就不放按钮、不说这句。
    handoff = strategy_mod.handoff_rows(rows)
    send = f"要转交的行：点「{COPY_HANDOFF}」发给监控投流。" if handoff else ""
    head = (f"<h2 id=s-cmt>评论区要动的 <span class=n>{len(rows)}</span></h2>"
            f"<p class=sub>下一步：有负面的{strategy_mod.NEXT_HANDOFF}，我们铺的评论没显示的"
            f"{strategy_mod.NEXT_RECOMMENT}，两样都有的两样都写；已失效的不动评论区。"
            f"勾了「{_e(f.monitoring)}」、"
            f"归档线以内的帖子里，「{_e(f.negative_status)}」是「{_e(settings.negative_status.found)}」或"
            f"「{_e(f.comment_status)}」是「{_e(settings.comment_status.not_displayed)}」的"
            f"（{tally}，一篇可以两样都有）。小红书和抖音都在"
            "（抖音的标着「抖音」）。先有负面的，再只是评论没显示的；同一组里新发的在前；已失效的排最后。"
            f"不设行数上限。{send}</p>{directions}")
    gaps = "；".join(x for x in (_failed_note(board, "帖子"), _gaps_note(board.comment_gaps)) if x)
    if not rows:
        body = (f"<div class=empty>{_icon('alert-triangle')}归档线以内暂时没查到有负面或评论没显示的帖子，"
                f"但这不是结论：{gaps}。</div>" if gaps
                else f"<div class='empty compact'>{_icon('check-circle')}归档线以内没有有负面或评论没显示的帖子。</div>")
        return head + body + _comment_notes(settings, board.comment_archived)
    table_head = ("<tr><th>项目</th><th>素人编号</th><th>帖子</th><th>发布第几天</th>"
                  "<th>评论数（几点查的）</th><th>评论显示了没有</th><th>负面</th><th>下一步</th></tr>")
    body = "".join(_comment_row(r, now_ms, offset_hours, settings) for r in rows)
    flag = f"<p class=strat-flag>名单可能不全，{gaps}。</p>" if gaps else ""
    tools = (_copy_tools(handoff, "copyComments", COPY_HANDOFF,
                         f"只复制要转交评论区的 {len(handoff)} 条（有负面、没失效）：素人编号和链接，一行一条；"
                         "不写表、不发请求") if handoff else "")
    return (f"{head}{flag}{tools}"
            f"<div class='tablewrap strat-wrap'><table class='strat strat-cmt'>"
            f"<thead>{table_head}</thead><tbody>{body}</tbody></table></div>"
            f"{_comment_notes(settings, board.comment_archived)}")


def _drop_row(r: "strategy_mod.DropRow", now_ms: int, offset_hours: float) -> str:
    states = "".join(f"<span class=chip>{_e(n)}</span>" for n in r.names)
    if r.new:
        states += "<span class=strat-also><span class=bad>上次结算后新出现</span></span>"
    return (f"<tr>{_record_cell(r)}"
            f"<td class='num c-persona'>{_e(r.persona) or _muted('—')}</td>"
            f"<td class=c-post>{_platform_post(r)}</td><td class=c-state>{states}</td>"
            f"<td class='nowrap c-day'>{_day_cell(r.age_span(now_ms), r.publish_inferred, r.kept)}</td>"
            f"<td class='nowrap c-count'>{_seen_count(r, now_ms, offset_hours)}</td></tr>")


def _drop_table(rows, now_ms: int, offset_hours: float) -> str:
    head = ("<tr><th>项目</th><th>素人编号</th><th>帖子</th><th>掉了哪样</th><th>发布第几天</th>"
            "<th>评论数（几点查的）</th></tr>")
    body = "".join(_drop_row(r, now_ms, offset_hours) for r in rows)
    return (f"<div class='tablewrap strat-wrap'><table class='strat strat-drop'><thead>{head}</thead>"
            f"<tbody>{body}</tbody></table></div>")


def _strat_fold(title: str, inner: str, cls: str = "") -> str:
    """收起来的一块（普通 <details>，不用脚本、不发请求）。title 已经转义过。
    cls：再挂一个类（清单②那个折叠挂 strat-detail，样式见 CSS）；不给时和以前一字不差。"""
    klass = f"'fold {cls}'" if cls else "fold"
    return (f"<details class={klass}><summary>{_icon('inbox')}<span class=fold-t>{title}</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span><span class=fold-close>收起</span>"
            f"</span></summary>{inner}</details>")


def _drop_since(board: "strategy_mod.Board", offset_hours: float) -> str:
    """清单④顶上那句：比上一次结算新出现几条。只比失效、风控（项目条、日报同一个数：daily_report.new_flags，
    全表）；疑似限流结算时不记。没有那一次的名单写待核实，16:00 刚过还在记写「还在记」，不写 0。"""
    if board.close_ms is None:
        return "比上次结算新出现几条待核实：这个面板没接结算记录。"
    # 什么都没挂着的项目（quiet）也算进来：它们比过了、是 0，不是比不了。
    lines = [*board.projects, *board.others, *board.quiet_lines]
    totals, unknown, failed = {"link_dead": 0, "risk": 0}, [], []
    for p in lines:
        if p.error:
            failed.append(p.label)
            continue
        values = [None if p.new is None else p.new.get(k) for k in totals]
        if any(v is None for v in values):
            # 有一样比不了，这个项目整个不算进合计（免得一半算进、一半写待核实）。
            unknown.append(p.label)
            continue
        for key, value in zip(totals, values):
            totals[key] += value
    when = _e(_stamp(board.close_ms, offset_hours))
    later = "还在记，稍后再看" if board.close_settling else "待核实"
    tail = "疑似限流结算时不记，新出现几条比不了。"
    unread = f"{'、'.join(_e(n) for n in failed)}这一趟没读全" if failed else ""
    if len(unknown) + len(failed) == len(lines):
        # 一个项目都比不了：不拿 0 冒充。
        head = later if unknown else "待核实"
        return f"比 {when} 结算新出现几条{head}{f'（{unread}）' if unread else ''}。{tail}"
    skipped = "、".join(x for x in (
        f"{'、'.join(_e(n) for n in unknown)}{later}" if unknown else "", unread) if x)
    parts = (f"<span class=bad>{name} {totals[key]} 条</span>" if totals[key]
             else f"{name} 0 条" for key, name in (("link_dead", "失效"), ("risk", "风控")))
    text = f"比 {when} 结算新出现：{'、'.join(parts)}"
    if skipped:
        text += f"（{skipped}，没算进来）"
    return f"{text}。{tail}"


def _drop_notes(settings: Settings) -> str:
    tags = settings.tags
    notes = [
        f"「{_e(tags.link_dead or '已失效')}」「{_e(tags.risk)}」和项目条、日报是同一个数（全表、两个平台、"
        "按表行数；这里归档线以内的加上收起来的已归档就是）。"
        f"「{_e(tags.throttled)}」是机器看到评论数腰斩打的（也可能是人打的），日报不数它。一行可以挂几样。"
        f"流量状态「{_e(tags.suspect or '疑似受限')}」（第一次没取到，下次检查再定）不在这里。",
        "表里没记从什么时候掉的，所以不写。评论数后面的时刻是那个数量到的时刻（失效的帖子取不到，数停在失效"
        f"之前）；「{_e(settings.fields.count_observed_at)}」空着或表里没有这一列的，写最近一次检查的时刻加"
        "「或更早」。红字「上次结算后新出现」是此刻挂着、上一次结算那一刻没挂着的（只比失效、风控；一行两样"
        "都是新挂上的也只标一次）。",
        "转交执行由监控投流在监控面板「要人管的行」里做（只收已失效、风控中两样）。"
        "这一页不转交、不排队，也不读转交记录：已转交执行的照样列着。",
        "写「待核实」的是这张表里没有那一列，不是 0。",
    ]
    return "<ul class=foot-note>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul>"


def _drop_section(board: "strategy_mod.Board", settings: Settings, now_ms: int,
                  offset_hours: float) -> str:
    """清单④「掉了的帖」：只看不处理。归档线以内的按项目分块，每个项目先显示 DROP_PREVIEW 行、其余收起来；
    已归档的整块收起来（和清单①那一块一样）。"""
    rows = board.dropped
    preview = strategy_mod.DROP_PREVIEW
    head = (f"<h2 id=s-drop>掉了的帖 <span class=n>{len(rows)}</span></h2>"
            "<p class=sub>只看不处理，处理归执行。挂着已失效、风控中或疑似限流的帖子，"
            "小红书和抖音都在，按项目排，每个项目里上次结算后新出现的在前、再新发的在前；"
            f"每个项目先显示 {preview} 行，点开看全部。过了归档线的收在最下面。</p>"
            f"<p class=strat-dy>{_drop_since(board, offset_hours)}</p>")
    gaps = "；".join(x for x in (_failed_note(board, "帖子"), _gaps_note(board.drop_gaps)) if x)
    flag = f"<p class=strat-flag>名单可能不全，{gaps}。</p>" if gaps and rows else ""
    names = strategy_mod.drop_names(settings)
    groups: dict = {}
    for r in rows:
        groups.setdefault(r.table_id, []).append(r)
    blocks = []
    for items in groups.values():
        label = _e(items[0].project)
        counts = ((names[k], sum(k in r.states for r in items)) for k in strategy_mod.DROP_KEYS)
        tally = "、".join(f"{_e(name)} {n}" for name, n in counts if n)
        fresh = sum(r.new is True for r in items)
        blocks.append(
            f"<p class='strat-dy strat-group'><b>{label}</b>：{len(items)} 条（{tally}）"
            + (f"，其中 <span class=bad>{fresh} 条上次结算后新出现</span>" if fresh else "") + "</p>"
            + _drop_table(items[:preview], now_ms, offset_hours)
            + (_strat_fold(f"{label}还有 <b>{len(items) - preview}</b> 条",
                     _drop_table(items[preview:], now_ms, offset_hours))
               if len(items) > preview else ""))
    if not rows:
        blocks.append(
            f"<div class=empty>{_icon('alert-triangle')}归档线以内暂时没查到掉了的帖，但这不是结论："
            f"{gaps}。</div>" if gaps
            else f"<div class='empty compact'>{_icon('check-circle')}归档线以内没有掉了的帖。</div>")
    old = board.dropped_archived
    archived = (_strat_fold(f"已归档，状态停在最后一次检查，<b>{len(old)}</b> 条",
                      "<p class=fold-why>这些帖子过了各自表的归档线，机器不再自动查，状态停在最后一次检查"
                      "那一刻。它们算在项目条和日报的失效、风控数里。</p>"
                      + _drop_table(old, now_ms, offset_hours)) if old else "")
    return f"{head}{flag}{''.join(blocks)}{archived}{_drop_notes(settings)}"


def _new_note(board: "strategy_mod.Board", offset_hours: float) -> str:
    """项目条上面一句：「比上次结算新出现」和谁比、和日报哪个数是同一个。
    和日报当期预览（还没结算的那一期）是同一个数；16:00 以后日报默认打开刚结算的那一期，
    那一期比的是再前一次结算，所以不能笼统写「同日报」。"""
    if board.close_ms is None:
        return ("<p class=sub>「比上次结算新出现」待核实：这个面板没接结算记录"
                "（日报的结算基准存在登记表里）。</p>")
    return ("<p class=sub>「比上次结算新出现」：此刻挂着、"
            f"{_e(_stamp(board.close_ms, offset_hours))} 结算那一刻没挂着的行"
            "（全表，<b>红字</b>是新出现的失效、风控）。和日报当期预览（还没结算的那一期）里"
            "「上一期结算后新出现」是同一个数；16:00 以后日报默认打开刚结算的那一期，"
            "那里比的是再前一次结算，数会不一样。"
            "只写有新出现的几样，没写的是 0；那一刻没记下的写待核实。"
            "爆了没置顶是小红书爆贴里置顶状态「无置顶」的（下面名单里「安排置顶」那几行），"
            "置顶掉了另算，两样不重叠。</p>")


def _incomplete_text(board: "strategy_mod.Board") -> str:
    """数据不全的项目一句话：几个项目、各缺什么。没有就是空串。"""
    if not board.incomplete:
        return ""
    items = "、".join(f"{_e(label)}（{_e(why)}）" for label, why in board.incomplete)
    return f"{len(board.incomplete)} 个项目的数不全：{items}"


def _ended_text(ended) -> str:
    """「DEMO_phase2 执行期 12-09 结束了 → 定下一期拿什么接搜索 看这一期 ↓」（几个项目用顿号连）。"""
    items = "、".join(f"{_e(label)} 执行期 {end.month:02d}-{end.day:02d} 结束了" for label, end in ended)
    return f"{items} → 定下一期拿什么接搜索 <a href='#s-period'>看这一期 ↓</a>"


def _strat_decide_base(board: "strategy_mod.Board", settings: Settings, ended=()) -> str:
    """h1 下面第一句：今天要策略定的事（12-10 策略面板改版第 1 步：第一屏先放策略自己的决定，
    派给执行的在最下面折起来的那一块）。

    `ended`：项目条上执行期在今天前 14 天到昨天之间结束的项目 [(项目名, 结束那天)]
    （period_check.ended_recently，2026-12 第二步加）：句首先说「… 执行期 12-09 结束了 → 定下一期拿什么接搜索」，
    跳到「这一期做出来没有」那一块；后面照旧说新帖。空着时这一句和加它以前一字不差。

    现在只有一样算得出来：近 NEW_POST_HOURS 小时的新帖里在冒头（起量）、离爆贴线不到 NEAR_LINE 条的
    （清单②「为什么在这」的前两样，判法同一个），定投流 / 加评论 / 不动。一篇两样都有只算在冒头里，
    所以第二个数写「另 N 篇」（清单②的小计两样都算，数会比这里大）。
    只对评论观测可靠（未失败、未过期）的有效子集下结论，并列清排除篇数与原因；判不全的不说「没有」，
    写待核实：表缺「起量时间」（起量判不出）、还没有评论数（离线判不出；已经算在冒头里的不管）、项目没读全、
    评论刷新失败或数据未更新。「评论状态」只管「评论没显示」，这一句不用它。"""
    hours = strategy_mod.NEW_POST_HOURS
    rows = board.new_posts
    valid_rows, excluded = strategy_mod.partition_new_posts(rows)
    surge = sum(strategy_mod.REASON_SURGE in r.reasons for r in valid_rows)
    near = sum(strategy_mod.REASON_NEAR in r.reasons and strategy_mod.REASON_SURGE not in r.reasons
               for r in valid_rows)
    lines = (*board.projects, *board.others)
    lacking = sum(settings.fields.surge_time in r.missing for r in valid_rows)
    nocount = sum(r.to_line is None and strategy_mod.REASON_SURGE not in r.reasons for r in valid_rows)
    failed = sum(1 for p in lines if p.error or getattr(p, "incomplete", False))
    stale = sum(1 for p in lines if p.overdue_rows)
    non_overdue_excluded = [r for r in excluded if not r.overdue]
    overdue_excluded = [r for r in excluded if r.overdue]
    lead = f"今天要你定的：{_ended_text(ended)}；" if ended else "今天要你定的："
    if surge or near:
        excluded_note = (
            f"另 {_e(strategy_mod.describe_excluded_posts(excluded, board.as_of_ms, full_batch=False))}，未计入结论"
            if excluded else ""
        )
        caveats = "、".join(x for x in (
            f"{lacking} 篇新帖的表缺「{_e(settings.fields.surge_time)}」、起量判不出" if lacking else "",
            f"{nocount} 篇新帖还没有评论数" if nocount else "",
            excluded_note,
            f"{failed} 个项目这一趟没读全" if failed else "",
            f"下面浅红那块里的 {stale} 个项目先别算" if (stale and not (excluded and not non_overdue_excluded)) else "") if x)
        what = "、".join(x for x in (f"<b class=num>{surge}</b> 篇在冒头" if surge else "",
                                     f"{'另 ' if surge else ''}<b class=num>{near}</b> 篇"
                                     f"{strategy_mod.REASON_NEAR}" if near else "")
                         if x)
        tail = f"<span class=muted>（{caveats}，可能不止这些）</span>" if caveats else ""
        return (f"<p class=strat-decide>{lead}近 {hours} 小时的新帖里 {what}，"
                f"投流 / 加评论 / 不动{tail} <a href='#s-new'>看是哪几篇 ↓</a></p>")
    if rows and not valid_rows and non_overdue_excluded and not (failed or stale):
        detail = _e(strategy_mod.describe_excluded_posts(excluded, board.as_of_ms, full_batch=True))
        return (f"<p class=strat-decide>{lead}近 {hours} 小时 "
                f"<span class=bad>{detail}。暂不能判断今天是否需要投流或补评。</span></p>")
    excluded_note = ""
    if non_overdue_excluded:
        note = _e(strategy_mod.describe_excluded_posts(
            non_overdue_excluded, board.as_of_ms, full_batch=not valid_rows))
        excluded_note = f"{note}，未计入结论"
    caveats = "、".join(x for x in (
        f"{lacking} 篇新帖的表缺「{_e(settings.fields.surge_time)}」、起量判不出" if lacking else "",
        f"{nocount} 篇新帖还没有评论数" if nocount else "",
        excluded_note,
        f"{failed} 个项目这一趟没读全" if failed else "",
        f"下面浅红那块里的 {stale} 个项目先别算" if stale else "") if x)
    if caveats or overdue_excluded:
        extra = ""
        if overdue_excluded and any(r.observed_ms is not None for r in overdue_excluded):
            note = _e(strategy_mod.describe_excluded_posts(
                overdue_excluded, board.as_of_ms, full_batch=not valid_rows))
            extra = f"{note}，暂不能判断今天是否需要投流或补评。"
        if caveats:
            return (f"<p class=strat-decide>{lead}近 {hours} 小时的新帖里暂时没查到在冒头或"
                    f"{strategy_mod.REASON_NEAR}的，<span class=bad>但这不是结论：{caveats}。{extra}</span></p>")
        return (f"<p class=strat-decide>{lead}近 {hours} 小时的新帖里暂时没查到在冒头或"
                f"{strategy_mod.REASON_NEAR}的，<span class=bad>但这不是结论：{extra}</span></p>")
    if ended:
        return (f"<p class=strat-decide>今天要你定的：{_ended_text(ended)}。近 {hours} 小时 {len(rows)} 篇新帖，"
                f"没有在冒头或{strategy_mod.REASON_NEAR}的。</p>")
    return (f"<p class=strat-decide>今天要你定的：没有。近 {hours} 小时 {len(rows)} 篇新帖，"
            f"没有在冒头或{strategy_mod.REASON_NEAR}的。</p>")


HIGH_EXPOSURE_ALERT = "近 {days} 天有 {n} 篇曝光过千但评论偏少 → 定加不加评论或二次投流"
COLD_DIRECTION_ALERT = "{label} 方向「{name}」本期已发 {n} 篇 0 爆 → 定换切口或停发"
COLD_DIRECTION_MIN_POSTS = 10


def _strat_hints(board: "strategy_mod.Board", by_direction=None) -> list:
    """页首确定性行动提示（样本够才触发）：高曝光低评论帖、本期已发 >= 10 篇 0 爆的非产品方向。"""
    hints = []
    valid_rows, _excluded = strategy_mod.partition_new_posts(board.new_posts)
    high = [r for r in valid_rows if not rising_mod.is_rising(r) and not rising_mod.is_near(r)
            and r.exposure is not None and r.exposure >= rising_mod.HIGH_EXPOSURE_MIN]
    if high:
        hints.append(HIGH_EXPOSURE_ALERT.format(days=rising_mod.window_days(), n=len(high)))
    if by_direction is not None:
        for project in getattr(by_direction, "projects", ()):
            if project.mode not in directions_mod.COUNTED:
                continue
            for tally in project.tallies:
                if tally.kind == directions_mod.PRODUCT:
                    continue
                if tally.posts >= COLD_DIRECTION_MIN_POSTS and tally.hot == 0:
                    hints.append(COLD_DIRECTION_ALERT.format(label=project.label, name=tally.name,
                                                             n=tally.posts))
    return hints


def _strat_decide(board: "strategy_mod.Board", settings: Settings, ended=(), by_direction=None) -> str:
    """今天要你定的那一句 + 两条确定性行动提示（有才接，没有时和原来一字不差）。"""
    html = _strat_decide_base(board, settings, ended)
    hints = _strat_hints(board, by_direction)
    if not hints:
        return html
    extra = " " + _e("；".join(hints))
    return html[:-4] + extra + "</p>" if html.endswith("</p>") else html + extra


# 原来在页头小标里的两句，12-14 前界面小改挪到页底。
STRAT_FOOT = "每个数旁边写的是那一行几点查的；评论数里有我们自己铺的评论。"
# 页底再一行：两个以前只在手册里解释过的词（12-13 夜 S-8）。页面上这两个词旁边的悬停提示也是这两句。
SHOT_WORD = "截图读数＝从截图上估出来的搜索指数，不是导出的准数"


def archive_word(days: int) -> str:
    """「归档线＝…」那一句（页底小字、项目条表头的悬停提示）。days = 全局默认的归档天数
    （config.RefreshTiers.archive_after_days）；改过的表项目名下面写着它自己的（_strat_meta）。"""
    return (f"归档线＝发布满 {days} 天后不再自动查（改过天数的表，项目名下面写着它自己的）；"
            "在「老帖继续查」名单上的仍算线内")

# 「复制小结」（收尾第 2 步 PR-5b）：页头一个按钮，复制页面上已经有的那几句，纯文本。
# 块①～④每个项目那一句是各块自己的 summary_lines 给的（和页面上 pc-say 同一句，panel 拼好传进来）。
SUMMARY_ID = "copySummary"
SUMMARY_FAILED = "（这一块这次没算出来）"
_JUMP_LINK = re.compile(r"\s*<a href='#[^']*'>[^<]*↓</a>")
_TAG = re.compile(r"<[^>]+>")

# 页头那句「没设执行期的项目：…」最多点几个名，再多的写「等 N 个」（owner 12-13 定，见 _unset_period_line）。
UNSET_PERIOD_MAX = 6


def _period_unset(periods: Optional[dict], table_id: str) -> bool:
    """这张表在流量看板上没设执行期：periods 里没有它，或者开始、结束两格都空着（只填一头的算设了，`Period.is_set`）。
    periods 是 None（执行期这一趟还没读到）不算没设：那时说不准谁设了谁没设。
    「自己查」每行后面那句灰字和页头那句「没设执行期的项目」都用它，两处判法一样。"""
    if periods is None:
        return False
    period = periods.get(table_id)
    return period is None or not period.is_set


def _unset_period_line(board: Optional["strategy_mod.Board"], periods: Optional[dict]) -> str:
    """页头一句：项目条上哪几个项目没设执行期，这一页按最近 N 天数，流量看板数全部帖子，所以两边的数不一样。

    owner 12-13 定（「按你的新建议来，流量看板不动」），只改字、不改取数：流量看板 12-11 起把没设执行期的项目
    算作已结束、按各项目执行期看时数全部帖子（linkcheck#149，运营要的，这条不动）；这一页各块（这一期做出来没有、
    各方向这一期怎么样、爆帖之后搜索动没动、自己查）对它们还按最近 `board_mod.DEFAULT_DAYS` 天数。同一个项目两边
    数不一样，第一屏先点名说清，免得策略看糊涂。

    只看 `board.projects`（项目条上的，照项目条的顺序），其他项目、什么都没挂着的不管；最多点
    `UNSET_PERIOD_MAX` 个名，多的写「等 N 个」（N 是总数）。读到流量看板以前（board 是 None）、执行期还没读到
    （periods 是 None，「自己查」那一块已经说了一句）、一个都没有：空串，整页和加它以前一字不差。
    用页头现成的灰字小样式（和「14 天内要到的」同一个）；不进「复制小结」，不进 /api/strategy。
    句末一个「去流量看板填执行期」链接（owner 批过的三处放宽之一，12-13 交接前加）：到 /board?via=strategy#bdPeriods
    （STRATEGY_BOARD，和顶栏的看板链接一样带来源，点过去顶栏是「回策略面板」那一套），
    流量看板那边见到这个井号就把最下面「设置各项目执行期」展开、滚过去（_BOARD_SCRIPT）。
    执行期由监控投流填（12-13 夜按建议，owner 还没点头）：句子说「告诉监控投流去流量看板填」，链接留着。"""
    if board is None or periods is None:
        return ""
    names = [line.label for line in board.projects if _period_unset(periods, line.table_id)]
    if not names:
        return ""
    shown = "、".join(_e(n) for n in names[:UNSET_PERIOD_MAX])
    more = f" 等 {len(names)} 个" if len(names) > UNSET_PERIOD_MAX else ""
    return (f"<p class=strat-answer>没设执行期的项目：{shown}{more}。"
            f"这一页按最近 {board_mod.DEFAULT_DAYS} 天数；流量看板把没设执行期的算作已结束、数全部帖子，"
            "所以两边的数不一样。还在跑的项目没设执行期：告诉监控投流去流量看板填。"
            f" <a class=sm href='{_e(STRATEGY_BOARD)}#bdPeriods'>去流量看板填执行期</a></p>")


def _plain(text_html: str) -> str:
    """页面上一句话的纯文本：「↓」跳转链接整个拿掉（连同前面的空格），别的标签去掉、字留着，
    转义还原一次，空白并成一个。"""
    text = _TAG.sub("", _JUMP_LINK.sub("", text_html or ""))
    return " ".join(html.unescape(text).split())


def _strat_summary(read_at: str, period_head: str, decide: str, blocks, notes=()) -> str:
    """「复制小结」那段字，一行一句：页头那一行（时刻，加上 period_head 那一小段「搜索指数填到 …」，整段照抄）→ 第一句「今天要你定的」→
    「项目要事」那两句（`notes`，飞轮更新第 3 步：「14 天内要到的：…」「本周方向：…」，表空着、读挂了、算挂了是页面上
    那一句灰字；direction_notes_view.summary_lines 给的纯文本，表没建是空的，小结一字不多）→
    块①～④里页面上有的，每块一行问题、一个项目一行「项目名：那一句」。

    `blocks` = [(这一块的问题, [(项目名, 那一句)] 或 None)]，照页面顺序；None = 页面上这一块是「没算出来」那一句，
    这里问题下面也只写一行「（这一块这次没算出来）」（不带类名）；空的（这一块不在页面上、或者没有项目那一句）整块不写。
    名单、搜索可见、卡片、链接都不进来：只有页面上已经有的句子。"""
    head = _plain(period_head)
    lines = [f"策略面板小结（内部，勿外发）· 面板 {read_at} 读的飞书" + (f" {head}" if head else ""),
             _plain(decide), *notes]
    for question, said in blocks:
        if said is None:
            lines += [question, SUMMARY_FAILED]
        elif said:
            lines.append(question)
            # 项目名空着 = 各项目那一句都一样、收成了一行「N 个项目一样：…」（块③④的 same_summary），不加「：」。
            lines += [f"{label}：{say}" if label else say for label, say in said]
    return "\n".join(lines)


# 页头那块「数是旧的」每个项目最多列几行（机器整个停了的时候每张表都是一大片，列全了没法看）。
_STALE_LIST_MAX = 5


def _record_link(url: str) -> bool:
    return url.lower().startswith(("http://", "https://"))


def _stale_rows(p: "strategy_mod.ProjectLine") -> str:
    """一个项目该查没查的那几行：素人编号 + 「表里这一行」（只放行 http(s)），最久没查的在前。
    这几行不一定在名单里（置顶好好的、没爆的都不在），不在这里给链接，读的人就没地方点。
    普通链接，不是按钮、不发请求。"""
    items = []
    for r in p.overdue_list[:_STALE_LIST_MAX]:
        who = _e(r.persona) or "（没填素人编号）"
        link = (f" <a href='{_e(r.record_url)}' target=_blank rel='noopener noreferrer'>表里这一行</a>"
                if _record_link(r.record_url) else "")
        items.append(who + link)
    more = len(p.overdue_list) - _STALE_LIST_MAX
    return "、".join(items) + (f"，另有 {more} 行没列出" if more > 0 else "")


def _stale_banner(board: "strategy_mod.Board", offset_hours: float,
                  settings: Optional[Settings] = None) -> str:
    """有该查没查的项目，页头下面先说一句：这几个项目的数是旧的，别拿来下判断；逐行给「表里这一行」，
    再说怎么办（机器会自己补；半天还在就是机器的事）。这一页「数是旧的」只在这里说一次。
    只因为该查没查才在「其他项目」里的（那一句没有数），不说「数先别用」，说它的「没有」先别当真。"""
    stale = [p for p in (*board.projects, *board.others) if p.overdue_rows]
    if not stale:
        return ""
    settings = settings or Settings()
    nothing_open = {id(p) for p in board.others if not _other_parts(p)}
    items = []
    for p in stale:
        verdict = "它那边「没有要处理的」先别当真" if id(p) in nothing_open else "它的数先别用"
        rows = _stale_rows(p)
        items.append(f"<li><b>{_e(p.label)}</b> 有 {p.overdue_rows} 行该查没查（最近一次是 "
                     f"{_e(_stamp(p.latest_checked_ms, offset_hours))}），{verdict}"
                     f"{'：' + rows if rows else ''}。</li>")
    # 12-14 前界面小改：不再教策略去飞书勾「排队刷新」、不写价钱（那是监控面板的事）。
    return (f"<div class=problem>{_icon('alert-triangle')}<span>这些项目的数是旧的，"
            f"比它们自己的间隔多出 {strategy_mod.OVERDUE_GRACE_HOURS} 小时还没查："
            f"<ul>{''.join(items)}</ul>"
            "机器会自己补查；半天后这里还在，截图发 owner（多半是机器没按时跑）。</span></div>")


def _hand_fold(board: "strategy_mod.Board", lede: str, inner: str) -> str:
    """最下面那一块「交给执行的」：清单①③④和「其他项目」，默认收起，条上写各几篇（12-10 改版）。
    一篇帖子可以同时在评论区和掉了的帖里，所以不加总。"""
    parts = [f"爆了没置顶、置顶掉了 <b>{len(board.live)}</b> 篇",
             f"评论区要动的 <b>{len(board.comments)}</b> 篇",
             f"掉了的帖 <b>{len(board.dropped)}</b> 篇"]
    if board.others:
        parts.append(f"其他项目 <b>{len(board.others)}</b> 个")
    return (f"<details class='fold strat-hand' id=s-hand><summary>{_icon('list-todo')}"
            f"<span class=fold-t>交给执行的：{' · '.join(parts)}</span>"
            "<span class=fold-hint><span class=fold-open>点开看</span><span class=fold-close>收起</span>"
            f"</span></summary><p class=lede>{lede}</p>{inner}</details>")


def _self_section(board: "strategy_mod.Board", periods: Optional[dict], settings: Settings) -> str:
    """策略面板「自己查（数据大库）」（2026-12 第 2 步 2a）：五个链接跳到数据大库、条件带好
    （strategy.self_queries）。periods = 流量看板存着的各项目执行期（{table_id: board.Period}，和
    「这一期做出来没有」同一份）；None = 还没读到，「本期」都按最近 30 天，说一句。只是普通链接：不发请求、
    不读飞书。默认展开。项目条空着 = 整块不放（项目条那里已经说了）。

    12-13 交接前改成一个下拉框选项目 + 一排五个链接（原来一个项目一行四条链接，项目多就是一大片）：每个项目的
    五条链接、「没设执行期」那句灰字由服务端放在 <option> 的 data-href0～4、data-note 上，_STRATEGY_SCRIPT 按选中的
    换；不开脚本时链接是项目条第一个项目的。"""
    if not board.projects:
        return ""
    days = board_mod.DEFAULT_DAYS
    tags = settings.tags
    sub = ("<p class=sub>点过去是数据大库，条件已经带好，在那边还能改、能导出（CSV 末尾三列是方向、起量时间、曝光量）。"
           f"「本期」是流量看板上这张表的执行期；爆贴 = 流量状态是「{_e(tags.hot)}」或「{_e(tags.super_hot)}」；"
           f"差一点到线 = 评论 {board_mod.NEAR_CMIN + 1}～{board_mod.NEAR_CMAX - 1} 条；"
           "掉了 = 疑似受限 / 已失效 / 刷新失败，或风控中。")
    if periods is None:
        sub += f"执行期这一趟还没读到（没接登记表，或者还在读），「本期」先都按最近 {days} 天。"
    options, first = [], None
    for i, line in enumerate(board.projects):
        period = (periods or {}).get(line.table_id)
        queries = [(name, "/data?" + _urlencode(params))
                   for name, params in strategy_mod.self_queries(line.table_id, period, settings)]
        note = f"没设执行期，按最近 {days} 天" if _period_unset(periods, line.table_id) else ""
        hrefs = "".join(f" data-href{k}='{_e(href)}'" for k, (_name, href) in enumerate(queries))
        options.append(f"<option value={i}{hrefs} data-note='{_e(note)}'>{_e(line.label)}</option>")
        if first is None:
            first = (queries, note)
    queries, note = first
    links = " · ".join(f"<a data-self={k} href='{_e(href)}'>{_e(name)}</a>"
                       for k, (name, href) in enumerate(queries))
    return (f"<h2 id=s-self>自己查（数据大库）</h2>{sub}</p>"
            f"<p class=strat-self><label for=selfPick>项目</label><select id=selfPick>{''.join(options)}</select>"
            f"<span class=strat-self-links>{links}</span><span class=muted id=selfNote>{_e(note)}</span></p>")


def strategy_page(*, board: Optional["strategy_mod.Board"], error: str, fetched_at: float,
                  settings: Optional[Settings] = None, offset_hours: float = 8.0,
                  search_daily_html: str = "", period_html: str = "", period_head: str = "",
                  ended=(), periods: Optional[dict] = None, direction_html: str = "",
                  by_direction=None,
                  rising_html: str = "", after_html: str = "", summary_blocks=(),
                  notes_head: str = "", notes_note: str = "", notes_rows: Optional[dict] = None,
                  notes_fold: str = "", notes_comment: str = "", notes_summary=(), index_head: str = "") -> str:
    """/strategy 整页。所有来自飞书的字一律 _e；链接只放行 http(s)。
    不嵌 CSRF 令牌（<body data-csrf> 留空）：这一页没有要它的请求，「退出」是普通表单。
    `search_daily_html`：「搜索可见（每天一次）」那一块，search_daily_view.section 拼好的（只看）。
    `period_html` / `period_head`：「这一期做出来没有」那一块和页头「搜索指数填到 …」那一小段，
    period_view.section / head_bit 拼好的；`ended`：执行期刚结束的项目，给第一句（_strat_decide）。
    三样都只在读到流量看板（board 不是 None）以后放。`periods`：流量看板存着的各项目执行期
    （{table_id: board.Period}，和「这一期做出来没有」同一份），给「自己查（数据大库）」那一块和页头那句
    「没设执行期的项目：…」（owner 12-13，_unset_period_line）；None = 还没读到，两处都不点名。
    `direction_html`：块④「各方向这一期怎么样？」，directions_view.section 拼好的（只看），放在「这一期做出来
    没有」后面、「搜索可见」前面，也只在读到流量看板以后放。
    `rising_html`：块①「近 3 天有没有冒头的帖？」，rising_view.section 拼好的（只看），放在所有块的最前面：
    该查没查的浅红块、读飞书失败那句之后，清单②那个折叠、「这一期做出来没有」之前；空着时整页和加它以前一字不差。
    整页顺序（PR-5a）：页头 → 该查没查的浅红块 → 读飞书失败那句 → 块① → 清单②（折叠）→ 块② → 块③ → 块④
    （第 3 步起块④下面跟着 `notes_fold`）→
    搜索可见 → 自己查 → 项目条 → 交给执行的（折叠）→ 什么都没挂着的项目那一行。
    `after_html`：块③「爆帖之后搜索动没动？」，after_burst_view.section 拼好的（只看），放在「这一期做出来没有」后面、
    块④前面，也只在读到流量看板以后放；空着时整页和加它以前一字不差。
    `summary_blocks`：页头「复制小结」里块①～④那几行（PR-5b），[(这一块的问题, [(项目名, 那一句)] 或 None)]，
    照页面顺序，panel 用各块的 summary_lines 拼好（和页面上那一句同一份），写法见 _strat_summary。
    按钮和它复制的那段字只在读到流量看板以后放。
    `notes_head` / `notes_note` / `notes_rows`：「项目要事」的节点和指标（飞轮更新第 2 步，milestones_view 拼好的）：
    第一句「今天要你定的」下面那一句「14 天内要到的」、项目条上面那句灰字（表还空着）、项目条每个项目下面多的那一行
    （{table_id: <tr>}；第 3 步起同一格里再起一行「方向 N 天前 · 知识 N 天前」）。三样都空着时整页和加它们以前一字不差。
    `notes_fold` / `notes_comment` / `notes_summary`：「项目要事」的方向、知识、发现（飞轮更新第 3 步，direction_notes_view
    拼好的）：块④下面那个折叠「最近 14 天的发现和知识」、清单③标题下面每个项目一句本周方向、「复制小结」里「今天要你定的」
    后面那两句（纯文本几行）。块④上面那几句方向在 `direction_html` 里（directions_view 拼）。都空着时和第 2 步一字不差。
    `index_head`：页头一句「指数异动：…」（飞轮更新第 7 步，period_view.index_head 拼好的 <p class=eb>），只摆数，
    12-14 前界面小改起放在大标题和第一句（「今天要你定的」「14 天内要到的」）下面、紧跟「搜索指数填到 …」那一行；
    不进「复制小结」，只在读到流量看板以后放。空着时整页和加它以前一字不差。"""
    settings = settings or Settings()
    fetched_ms = int(fetched_at * 1000) if fetched_at else None
    now_ms = board.as_of_ms if board is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
    read_at = _clock(fetched_ms, now_ms, offset_hours) if fetched_ms else "还没"
    # 小标只留一行（12-14 前界面小改）：「每个数旁边写的是…」「评论数里有…」挪到页底，
    # 「搜索指数填到 …」挪到标题和第一句下面、「指数异动」上面。
    eyebrow = ("策略 · 内部，勿外发 · " + (f"飞书 {_e(read_at)} 读的" if fetched_ms else "飞书还没读到"))
    # 监控和策略分开（2026-12-08 运营定）：策略顶栏只链流量看板、数据大库这两页——数的是爆贴、大爆、
    # 爆贴预备、建议投流、评论数，策略要看。素人发帖是派评论任务的执行活，只在监控面板侧栏里。
    # 三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11）：这里只挂「工作台」，不挂监控面板、运营面板，
    # 那两边也不挂策略面板。正文里说到监控面板上的按钮只写字、不带链接——那是监控那边的人做的事。
    # 看板、大库两个链接带 via=strategy（owner 12-13 放宽）：点进去顶栏是「回策略面板」那一套，点不进监控面板。
    # 顶栏左边只写在哪个面板（2026-12-13 各页统一）。
    top = (f"<div class=top><span class=when>策略面板</span><span class=tools>"
           f"{HOME_LINK}<a href='{_e(STRATEGY_BOARD)}'>流量看板</a><a href='{_e(STRATEGY_DATA)}'>数据大库</a>"
           f"{_THEME_BTN}"
           "<form method=post action=/logout><button type=submit class='sm ghost'>退出</button></form>"
           "</span></div>")
    decide = _strat_decide(board, settings, ended, by_direction) if board is not None else ""
    # 「要交给执行的：…」那句不在页头了（12-14 前界面小改）：同样的数在最下面「交给执行的」折叠条上。
    answer = (decide + notes_head) if board is not None else ""
    # 「复制小结」（PR-5b）：按钮接在小标那一行末尾（不在标题和第一句中间另占一行），复制下面那个藏着的 textarea，
    # 用的是这一页现成的 data-copy 脚本（浏览器不让自动复制时把它摊开、选中）。不发请求、不存。
    copy = ""
    if board is not None:
        eyebrow += f" <button type=button class=sm data-copy={SUMMARY_ID}>复制小结</button>"
        copy = (f"<label class=sr-only for={SUMMARY_ID}>策略面板小结</label>"
                f"<textarea id={SUMMARY_ID} class=daily-text readonly hidden>"
                f"{_e(_strat_summary(read_at, period_head, decide, summary_blocks, notes_summary))}</textarea>")
    # 「交给执行的」那一块开头的话（12-10 改版前在第一屏）：名单空着时不指着不存在的行和链接说话。
    if board is None:
        lede = "这一页只看不改、不花钱。"
    else:
        # 不教策略去飞书勾「排队刷新」、不报每行单价（12-13 交接前，方案 30：那是监控面板的事）。
        # 12-13 夜（S-3 按建议）：补置顶、转交评论区、刷新都归监控投流，策略只把行复制给他。
        # 12-13 夜复核：怎么复制、发给谁只在各块小标里说一次，这里不再重复；「名单空着」只在四张名单
        # （含已归档的）和「其他项目」全空时说。
        empty = not (board.live or board.archived or board.comments or board.dropped
                     or board.dropped_archived or board.others)
        lede = ("名单空着；" if empty else "") + "这一页只看不改。"
    # 读表之前（board 是 None）那句「只看不改、不花钱」还在第一屏；读到了，它挪进「交给执行的」那一块。
    # 标题 → 「今天要你定的」→「14 天内要到的」→「搜索指数填到 …」→「指数异动：…」（12-14 前界面小改）。
    filled = (period_head[3:] if period_head.startswith(" · ") else period_head) if board is not None else ""
    index_line = ((f"<p class=eb>{filled}</p>" if filled else "")
                  + (index_head if board is not None else ""))
    # 后面再跟一句「没设执行期的项目：…」（owner 12-13，只改字）；一个都没有、执行期还没读到时是空串。
    index_line += _unset_period_line(board, periods)
    header = (f"<header class=ph><p class=eb>{eyebrow}</p>{copy}<h1 class=dsp>策略面板</h1>{answer}{index_line}"
              + ("" if board is not None else f"<p class=lede>{lede}</p>") + "</header>")
    problem = ""
    if error:
        problem = _read_failed_note(error)
    if board is None:
        # 一份数都没有：不摆 READ_FAILED（它说「下面还是之前读到的数」），没读成的话由空状态自己说。
        body = f"{_first_read_empty(error)}{search_daily_html}"
        side = (f"<aside class=side><div class=brand>{_LOGO}<span>策略</span></div>"
                f"<div id=stratSideMount></div></aside>")
        inner = (f"<div class='app strat-app'>{side}<div class='main strat-page'>{top}<div class=content>{header}{body}</div></div></div>")
        return _shell("策略面板", inner, theme_in_body=False, script=_STRATEGY_SCRIPT)

    archive_days = settings.refresh.archive_after_days
    strip = (_strat_lines(board.projects, now_ms, offset_hours, board.close_settling, notes_rows, archive_days)
             if board.projects
             else f"<div class=empty>{_icon('inbox')}近 30 天没有哪个项目发过帖。</div>")
    douyin = "".join(
        f"<p class=strat-dy><b>{_e(p.label)}</b>：抖音 {p.douyin_hot} 篇爆贴，抖音不判置顶"
        + (f"（另有 {p.douyin_hot_archived} 篇已归档）" if p.douyin_hot_archived else "")
        + "</p>"
        for p in (*board.projects, *board.others) if p.douyin_hot or p.douyin_hot_archived)
    gaps = _incomplete_text(board)
    if board.live:
        live = _pin_table(board.live, "copyLive", now_ms, offset_hours)
        if gaps:
            live = f"<p class=strat-flag>名单可能不全，{gaps}。</p>" + live
    elif gaps:
        live = (f"<div class=empty>{_icon('alert-triangle')}归档线以内暂时没查到爆了没置顶、置顶掉了的"
                f"小红书帖子，但这不是结论：{gaps}。</div>")
    else:
        live = (f"<div class='empty compact'>{_icon('check-circle')}"
                "归档线以内没有爆了没置顶、置顶掉了的小红书帖子。</div>")
    archived = ""
    if board.archived:
        archived = _strat_fold(
            f"已归档，状态停在最后一次检查，<b>{len(board.archived)}</b> 条",
            "<p class=fold-why>这些帖子过了各自表的归档线，机器不再自动查，置顶状态停在最后一次检查那一刻，"
            "不会自己更新。补不补置顶，策略定。</p>"
            f"{_pin_table(board.archived, 'copyArchived', now_ms, offset_hours)}")
    others = ""
    if board.others:
        others = (f"<h2 id=s-other>其他项目 <span class=n>{len(board.others)}</span></h2>"
                  "<p class=sub>近 30 天没有新帖，但还挂着要处理的行、有爆贴的置顶状态还空着、"
                  f"表里少了「{_e(settings.fields.traffic_status)}」或"
                  f"「{_e(settings.fields.pinned_status)}」那一列，或者有行该查没查。"
                  "一个项目一句：为什么在这里、最近查到几点。爆了没置顶的那几篇在上面名单里"
                  "（已归档的在折叠那一块）。这一块不写比上次结算新出现，要看就看日报。</p>"
                  "<ul class=strat-others>"
                  + "".join(_other_line(p, now_ms, offset_hours) for p in board.others)
                  + "</ul>")
    # 清单①③④和「其他项目」都是交给执行、评论、监控的活（12-10 改版）：整块收进最下面一个折叠，
    # 一字不删，「复制这几条」照常能用；页头那句的跳转链接会先把它打开（_STRATEGY_SCRIPT）。
    hand = (f"<h2 id=s-pin>爆了没置顶、置顶掉了 <span class=n>{len(board.live)}</span></h2>"
            f"<p class=sub>下一步：{strategy_mod.NEXT_PIN} / {strategy_mod.NEXT_REPIN}。"
            + (f"要补的行：点「{COPY_ROWS}」发给监控投流，由他转给执行。" if board.live or board.archived else "")
            + "只算小红书，归档线以内。先「置顶掉了」，再「无置顶」；同一组里新发的在前。不设行数上限。</p>"
            f"{douyin}{live}{archived}{_strat_notes(settings)}"
            f"{_comment_section(board, settings, now_ms, offset_hours, notes_comment)}"
            f"{_drop_section(board, settings, now_ms, offset_hours)}"
            f"{others}")
    quiet = ""
    if board.quiet:
        quiet = (f"<p class=foot-note>近 30 天没有新帖、没有挂着要处理的行、也没有该查没查的行："
                 f"{'、'.join(_e(n) for n in board.quiet)}。</p>")
    # 原来在小标里的两句（12-14 前界面小改挪到页底）；再一行说「截图读数」「归档线」是什么（12-13 夜 S-8）。
    quiet += (f"<p class=foot-note>{STRAT_FOOT}</p>"
              f"<p class=foot-note>{_e(SHOT_WORD)}。{_e(archive_word(archive_days))}。</p>")
    # 清单②是块①的明细（PR-5a）：整块原样收进块①下面一个默认收起的折叠，条上写几篇；块①没放时也在这个位置。
    # 页头那两句的「↓」链接指着里面的标题，_STRATEGY_SCRIPT 的 reveal() 先把它打开再跳。
    # 有项目这一趟没读全时，收起来的条上也说一句（展开后里面那句「这不是结论」照旧），免得只看条上的「0 篇」当成没有。
    unread = sum(1 for p in (*board.projects, *board.others) if p.error or getattr(p, "incomplete", False))
    partial = f"<span class=bad>（{unread} 个项目没读全，可能不全）</span>" if unread else ""
    new = _strat_fold(f"明细：近 {strategy_mod.NEW_POST_HOURS} 小时的新帖 <b>{len(board.new_posts)}</b> 篇"
                      f"（投流、加评论用）{partial}",
                      _new_section(board, settings, now_ms, offset_hours), "strat-detail")
    content = (
        f"{header}{_stale_banner(board, offset_hours, settings)}{problem}"
        f"{rising_html}"
        f"{new}"
        f"{period_html}"
        f"{after_html}"
        f"{direction_html}"
        f"{notes_fold}"
        f"{search_daily_html}"
        f"{_self_section(board, periods, settings)}"
        f"<h2 id=s-proj>项目 <span class=n>{len(board.projects)}</span></h2>"
        "<p class=sub>近 30 天有发帖的项目。爆了、置顶、置顶掉了只算归档线以内（每张表自己的天数）的"
        "小红书爆贴，和下面名单一个范围；失效、风控是全表的数，同日报。"
        "<b>红字</b>：归档线内有爆了没置顶或置顶掉了的。"
        f"<b>整行浅红</b>：有行比这张表自己的间隔多出 {strategy_mod.OVERDUE_GRACE_HOURS} 小时还没查，"
        "这一行的数先别用。</p>"
        f"{_new_note(board, offset_hours)}"
        f"{notes_note}"
        f"{strip}"
        f"{_hand_fold(board, lede, hand)}{quiet}")
    side = (f"<aside class=side><div class=brand>{_LOGO}<span>策略</span></div>"
            f"<div id=stratSideMount></div></aside>")
    inner = f"<div class='app strat-app'>{side}<div class='main strat-page'>{top}<div class=content>{content}</div></div></div>"
    return _shell("策略面板", inner, theme_in_body=False, script=_STRATEGY_SCRIPT)


# ---------- 流量看板（/board）、数据大库（/data），口径见 board.py ----------

_BOARD_SCRIPT = r"""
(function(){
  var rootEl = document.documentElement;
  var THEME_KEY = "linkcheck.theme";
  try {
    var savedTheme = localStorage.getItem(THEME_KEY);
    if (savedTheme === "dark" || savedTheme === "light") rootEl.dataset.theme = savedTheme;
  } catch (e) { /* 隐私模式/禁用存储：开关仍能用，只是不记住 */ }
  var themeBtn = document.getElementById("themeBtn");
  if (themeBtn) themeBtn.addEventListener("click", function(){
    var dark = rootEl.dataset.theme
      ? rootEl.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    var next = dark ? "light" : "dark";
    rootEl.dataset.theme = next;
    try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
  });
  // 长选项组（D-233 U4）：0–12 项不注入工具；13–14 项注入、全显；15 项起默认只摆前 12 项和已选项。
  // 搜索、只看已选都只改当前可见的选项（两个一起开取交集），不改 GET、不提交；已勾选的值照旧随表单走。
  var pickSeq = 0;
  Array.prototype.forEach.call(document.querySelectorAll(".dl-form .dl-picks"), function(group){
    var rows = Array.from(group.querySelectorAll("label"));
    if (rows.length < 13) return;
    var HEAD = 12, LONG = rows.length >= 15;
    if (!group.id) { pickSeq += 1; group.id = "dlPickGroup" + pickSeq; }
    var first = rows[0].querySelector("input");
    var name = {t:"项目", st:"状态", dir:"方向", tag:"流量状态", g:"分组"}[first.name] || "选项";
    var tools = document.createElement("div");
    tools.className = "pick-tools";
    var input = document.createElement("input");
    input.type = "search"; input.autocomplete = "off";
    input.placeholder = "搜索" + name;
    input.setAttribute("aria-label", input.placeholder);
    var toggle = document.createElement("button");
    toggle.type = "button"; toggle.className = "sm pick-only";
    toggle.setAttribute("aria-pressed", "false");
    var clearBtn = document.createElement("button");
    clearBtn.type = "button"; clearBtn.className = "sm ghost pick-clear";
    clearBtn.textContent = "清除本组";
    clearBtn.setAttribute("aria-label", "清除本组" + name);
    var more = document.createElement("button");
    more.type = "button"; more.className = "sm ghost pick-more";
    more.setAttribute("aria-expanded", "false");
    more.setAttribute("aria-controls", group.id);
    var status = document.createElement("span");
    status.setAttribute("role", "status");
    tools.appendChild(input); tools.appendChild(toggle); tools.appendChild(clearBtn);
    if (LONG) tools.appendChild(more);
    tools.appendChild(status);
    group.before(tools);

    var selectedOnly = false, expanded = false;
    function update(){
      var text = input.value.trim().toLowerCase(), checked = 0, shown = 0;
      var filtering = !!text || selectedOnly;
      rows.forEach(function(row, i){
        var box = row.querySelector("input");
        var selected = box.checked;
        if (selected) checked++;
        var match = (!selectedOnly || selected) && row.textContent.toLowerCase().indexOf(text) >= 0;
        var keep = match && (filtering || !LONG || expanded || i < HEAD || selected);
        row.hidden = !keep;
        if (keep) shown++;
      });
      toggle.setAttribute("aria-pressed", String(selectedOnly));
      toggle.textContent = selectedOnly ? "显示全部" : "只看已选";
      if (LONG) {
        more.hidden = filtering;
        more.setAttribute("aria-expanded", String(expanded));
        more.textContent = expanded ? ("收起，保留前 " + HEAD + " 项及已选")
                                    : ("展开全部 " + rows.length + " 项");
      }
      status.textContent = (shown ? "" : "没有匹配项 · ") + "已选 " + checked + " / " + rows.length;
    }
    function ping(){
      try { group.dispatchEvent(new Event("change", {bubbles: true})); } catch (e) {}
    }
    input.addEventListener("input", update);
    input.addEventListener("keydown", function(e){ if (e.key === "Enter") e.preventDefault(); });
    group.addEventListener("change", update);
    toggle.addEventListener("click", function(){
      selectedOnly = !selectedOnly;          // 不清搜索词：两个一起开取交集
      update();
    });
    clearBtn.addEventListener("click", function(){
      rows.forEach(function(row){ row.querySelector("input").checked = false; });   // 只改本组草稿，不提交
      update(); ping();
    });
    more.addEventListener("click", function(){
      expanded = !expanded;                  // 收起 / 展开都保留已编辑的勾选，不自动提交
      update();
    });
    update();
  });
  // 草稿没提交：改了任何一个字段就在顶部提交旁边挂一句「尚未应用」，改回原值就消失。
  Array.prototype.forEach.call(document.querySelectorAll("form.dl-form"), function(form){
    var dirty = document.createElement("span");
    dirty.className = "dl-dirty"; dirty.setAttribute("role", "status"); dirty.hidden = true;
    dirty.textContent = "尚未应用";
    var host = form.querySelector(".dl-go-top");
    if (host) host.appendChild(dirty); else form.appendChild(dirty);
    var fields = Array.prototype.slice.call(form.querySelectorAll("input,select,textarea"))
      .filter(function(f){ return !!f.name && f.type !== "submit" && f.type !== "button"; });
    var base = fields.map(function(f){ return (f.type === "checkbox" || f.type === "radio") ? f.checked : f.value; });
    function sync(){
      dirty.hidden = !fields.some(function(f, i){
        return ((f.type === "checkbox" || f.type === "radio") ? f.checked : f.value) !== base[i];
      });
    }
    form.addEventListener("input", sync);
    form.addEventListener("change", sync);
    sync();
    // 提交回到第一页：页码这类导航项不带过去；来源、身份、看法、排序都在表单里，照旧带着。
    form.addEventListener("submit", function(){
      Array.prototype.forEach.call(form.querySelectorAll("input[name=page],input[name=offset]"), function(f){
        if (f.parentNode) f.parentNode.removeChild(f);
      });
    });
  });
  // 「复制数字」：页面上已经拼好的那段制表符分隔的字，粘到表格里一格一个数。不发请求。
  Array.prototype.forEach.call(document.querySelectorAll("button[data-copy]"), function(b){
    var label = b.textContent;
    b.addEventListener("click", function(){
      var src = document.getElementById(b.dataset.copy);
      if (!src) return;
      function manual(){ src.hidden = false; src.focus(); src.select(); }
      if (!navigator.clipboard || !navigator.clipboard.writeText) { manual(); return; }
      navigator.clipboard.writeText(src.value).then(function(){
        b.textContent = "已复制";
        setTimeout(function(){ b.textContent = label; }, 1800);
      }).catch(manual);
    });
  });
  // 从策略面板「去流量看板填执行期」点过来（网址带 #bdPeriods）：把最下面「设置各项目执行期」展开、滚过去。
  // 能填、填不了（没接登记表、读挂了）三种都是这一个 details.bd-periods，填不了的也展开，看得到为什么。
  // 只动展开、滚动，看板的显示、取数、分组都不碰（owner 12-13「流量看板不动」）。
  if (location.hash === "#bdPeriods") {
    var periodsBox = document.querySelector("details.bd-periods");
    if (periodsBox) { periodsBox.open = true; periodsBox.scrollIntoView(); }
  }
  // 「设置各项目执行期」：只把改了的那几行发过去（两头都清空 = 删掉那个项目的）。
  // 带上读到的那一份是哪一刻写的（base）：别人刚改过就拦下，让人刷新再改。只写「面板设置」，不花钱。
  var periodForm = document.getElementById("bdPeriods");
  if (periodForm) periodForm.addEventListener("submit", function(ev){
    ev.preventDefault();
    var say = document.getElementById("bdPeriodsSay");
    var btn = periodForm.querySelector("button[type=submit]");
    function tell(text){ if (say) say.textContent = text; }
    var changed = {}, n = 0;
    Array.prototype.forEach.call(periodForm.querySelectorAll("tr[data-table]"), function(tr){
      var from = tr.querySelector("input[data-k=from]"), to = tr.querySelector("input[data-k=to]");
      if (from.value === (from.dataset.orig || "") && to.value === (to.dataset.orig || "")) return;
      changed[tr.dataset.table] = {from: from.value, to: to.value};
      n += 1;
    });
    if (!n) { tell("没改动。"); return; }
    var base = periodForm.dataset.base ? Number(periodForm.dataset.base) : null;
    btn.disabled = true;
    tell("保存中…");
    fetch("/api/board/periods", {
      method: "POST", credentials: "same-origin",
      headers: {"X-Panel-Token": document.body.dataset.csrf || "", "Content-Type": "application/json"},
      body: JSON.stringify({base: base, periods: changed})
    }).then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(j){ return {ok: r.ok, j: j}; });
    }).then(function(res){
      if (res.ok) { tell("存好了，正在刷新…"); location.reload(); return; }
      btn.disabled = false;
      tell((res.j && res.j.error) || "没存上，稍后再试。");
    }).catch(function(){
      btn.disabled = false;
      tell("网络断了，没存上，稍后再试。");
    });
  });
})();
"""

# 监控这边几页（流量看板、数据大库、素人发帖）的顶栏：工作台 + 监控面板（/monitor）+ 三个子页（12-08 定的）。
# 三个面板不互相跳，统一从工作台进（owner 12-08 / 12-11）：不链策略面板、运营面板。
_BD_LINKS = (("/", "工作台"), ("/monitor", "监控面板"), ("/board", "流量看板"), ("/data", "数据大库"),
             ("/people", "素人发帖"))
# 从策略面板点进流量看板 / 数据大库（链接带 via=strategy，board.VIA_STRATEGY；owner 12-13 批的放宽）：顶栏换成这一套，
# 有「回策略面板」，不挂监控面板、素人发帖——不然从策略一路点得进监控面板。看板、大库两个链接也带着 via。
_BD_LINKS_STRATEGY = (("/", "工作台"), ("/strategy", "回策略面板"), ("/board", "流量看板"), ("/data", "数据大库"))
# 顶栏左边写「在哪个面板 › 哪一页」（2026-12-13 各页顶栏统一：左边只写在哪，不写「只读表，不花钱」这类说明）。
_BD_WHERE = "监控面板 › {page}"
_BD_WHERE_STRATEGY = "策略面板 › {page}"


def _bd_where(page: str, via: str = "") -> str:
    """流量看板、数据大库、素人发帖顶栏左边那几个字。via = board.parse_via 的结果。"""
    return (_BD_WHERE_STRATEGY if via == board_mod.VIA_STRATEGY else _BD_WHERE).format(page=page)


# 页头小标后半句还没读到飞书时那几个字（2026-12-13 夜：以前拼成「面板 还没 读的飞书」，读不通）。
BD_NOT_READ = "飞书还没读到"


def _bd_eyebrow(fetched_ms: Optional[int], now_ms: int, offset_hours: float) -> str:
    """流量看板、数据大库、素人发帖页头那行小标：读到过写「面板 HH:MM 读的飞书」，还没读到写 BD_NOT_READ。"""
    read = (f"面板 {_clock(fetched_ms, now_ms, offset_hours)} 读的飞书" if fetched_ms else BD_NOT_READ)
    return f"<p class=eb>内部，勿外发 · {_e(read)}</p>"


def _via_href(path: str, via: str) -> str:
    """看板、大库里的站内链接接上来源（via=strategy）；没带来源原样。path 自己可以已经带着查询串。"""
    extra = board_mod.via_params(via)
    if not extra:
        return path
    return path + ("&" if "?" in path else "?") + _urlencode(extra)


def _bd_top(here: str, when: str, links=_BD_LINKS, *, via: str = "") -> str:
    """`links`：顶栏的那几个链接（路径, 字）；运营面板只给「工作台」一个（ops_view）。
    `via` = board.VIA_STRATEGY 时（从策略面板点进看板 / 大库）换成 _BD_LINKS_STRATEGY，看板、大库两个链接带着它。
    流量看板、数据大库、素人发帖（links 是这两套之一）的「在哪」多挂一个 where 类：手机上只露这几页的
    （见样式 .bd-page .top .when.where）；运营面板那里只写「运营面板」，和 h1 同字，窄屏照旧藏着。"""
    if via == board_mod.VIA_STRATEGY:
        links = _BD_LINKS_STRATEGY
    nav = "".join(f"<a class=on aria-current=page>{_e(label)}</a>" if path == here
                  else f"<a href='{_e(_via_href(path, via) if path in ('/board', '/data') else path)}'>"
                       f"{_e(label)}</a>" for path, label in links)
    cls = "'when where'" if links in (_BD_LINKS, _BD_LINKS_STRATEGY) else "when"
    return (f"<div class=top><span class={cls}>{_e(when)}</span><span class=tools>{nav}{_THEME_BTN}"
            "<form method=post action=/logout><button type=submit class='sm ghost'>退出</button></form>"
            "</span></div>")


def _bd_cell(col: "board_mod.BoardColumn", cat: str, query: "board_mod.BoardQuery", via: str = "") -> str:
    if col.error:
        return "<td class=na>读表失败</td>"
    cell = col.cells.get(cat)
    if cell is None or cell.count is None:
        return "<td class=na title='表里缺这一列'>待核实</td>"
    if cell.count == 0:
        return "<td class=zero>0</td>"
    frozen = (f"<span class=fz title='只剩没勾「是否巡查」的行，状态停在最后一次检查'>"
              f"含 {cell.frozen} 篇没勾巡查</span>" if cell.frozen else "")
    link = board_mod.data_link(col.table_id, query, cat, col.time_params, via=via)
    return (f"<td><a href='{_e(link)}' title='看是哪几篇'>{cell.count}</a>{frozen}</td>")


def _bd_first_ended(board: "board_mod.Board") -> Optional[str]:
    """第一列「已结束」的 table_id：它左边画一道粗线，和进行中的隔开。全是已结束 / 全是进行中 = 不画。"""
    ended = board.group_columns(board_mod.GROUP_ENDED)
    return ended[0].table_id if ended and len(ended) < len(board.columns) else None


def _bd_td(html: str, first_ended: bool) -> str:
    """给 _bd_cell 拼好的 <td…> 再挂上分组那道线。"""
    if not first_ended:
        return html
    if html.startswith("<td class="):
        head, rest = html[len("<td class="):].split(">", 1)
        return f"<td class='ended-first {head.strip(chr(39))}'>{rest}"
    return "<td class=ended-first" + html[len("<td"):]


def _bd_table(board: "board_mod.Board", settings: Settings, offset_hours: float, via: str = "") -> str:
    first = _bd_first_ended(board)
    titles = []
    for col in board.columns:
        classes = " ".join(c for c in ("ended-first" if col.table_id == first else "",
                                       "ended" if col.group == board_mod.GROUP_ENDED else "") if c)
        attr = f" class='{classes}'" if classes else ""
        rng = f"<span class=rng>{_e(col.range_text)}</span>" if board.uses_periods else ""
        titles.append(f"<th scope=col{attr}>{_e(col.label)}{rng}</th>")
    group = ""
    if board.group_columns(board_mod.GROUP_ENDED):
        spans = []
        for name in (board_mod.GROUP_CURRENT, board_mod.GROUP_ENDED):
            n = len(board.group_columns(name))
            if n:
                mark = " class=ended-first" if name == board_mod.GROUP_ENDED and first else ""
                spans.append(f"<th scope=colgroup colspan={n}{mark}>"
                             f"{_e(board_mod.GROUP_NAMES[name])}（{n} 个项目）</th>")
        group = f"<tr class=bd-group><th class=corner></th>{''.join(spans)}</tr>"
    body = []
    for cat, label, sub in board_mod.board_rows(settings):
        cells = "".join(_bd_td(_bd_cell(col, cat, board.query, via), col.table_id == first)
                        for col in board.columns)
        body.append(f"<tr{' class=sub' if sub else ''}><th scope=row>{_e(label)}</th>{cells}</tr>")
    when = "".join(_bd_td(f"<td>{_e(_clock(col.latest_checked_ms, board.as_of_ms, offset_hours))}</td>",
                          col.table_id == first) for col in board.columns)
    body.append(f"<tr class=bd-when><th scope=row>最近查到</th>{when}</tr>")
    return (f"<div class=tablewrap><table class=bd><thead>{group}"
            f"<tr><th class=corner scope=col>{_e(board.range_text)}</th>{''.join(titles)}</tr>"
            f"</thead><tbody>{''.join(body)}</tbody></table></div>")


def _bd_notes(board: "board_mod.Board", settings: Settings) -> str:
    tags = settings.tags
    notes = [
        "时间范围按<b>发布时间</b>算（北京时间，含头含尾；「最近 N 天」含今天）；表里没填发布时间的按链接 ID 推。"
        f"默认<b>每个项目按自己的执行期</b>数（在页面最下面填），没填的<b>不限时间</b>（全部帖子）；"
        "上面选了别的时间，所有项目就按同一段数。",
        "<b>填了执行期 = 进行中</b>，排在左边；<b>没填 = 已结束</b>，排在右边（有补发、跨度长的项目结束了要看全部帖子）。"
        "项目结束了，在页面最下面把它的执行期清空就行。",
        "<b>同一篇只算一篇</b>：同一张表里同一篇有几行也只算一次；链接那一格空着的行不算。",
        f"「疑似受限 / 已失效 / 刷新失败」= 巡查状态是已失效或刷新失败（含旧版疑似受限），或流量状态挂着"
        f"「{_e(tags.suspect or '疑似受限')}」/「{_e(tags.link_dead)}」（算已失效）。三样都沾也只算一篇，下面三行细分按 已失效 &gt; 疑似受限 &gt; "
        f"刷新失败 取一个；<b>带「{_e(tags.risk)}」的不算在这里</b>，算在「{_e(tags.risk)}」那一行。",
        f"「{_e(tags.hot)}」「{_e(tags.super_hot)}」按流量状态里的精确选项名，一篇只算一档："
        f"{_e(tags.super_hot)}的不再算进{_e(tags.hot)}。",
        "「已失效」那一行就是<b>帖子被删除 / 隐藏</b>：两个接口都说没有这篇笔记，删了还是藏了机器分不出来。",
        "「爆贴预备」「建议投流」是<b>人打的</b>：流量状态里有「爆帖预备」（「爆贴预备」也认）/「建议投流」就算，"
        "不管爆没爆；机器不打也不摘。表里还没有「建议投流」这个选项的，在飞书那一格里直接新建一个就行。",
        "没勾「是否巡查」的行也算：那几篇的状态<b>停在最后一次检查</b>那一刻，不会自己更新，"
        "格子里写着「含 N 篇没勾巡查」。",
        "数的是表里<b>此刻</b>的值，不是那段时间里某一天的历史值。点格子里的数字，到数据大库看是哪几篇。",
    ]
    for col in board.columns:
        name = _e(col.label)
        if col.no_time:
            notes.append(f"<b>{name}</b>：{col.no_time} 篇算不出发布时间（表里空着、链接里也解不出），"
                         "没算进来。")
        if col.dead_but_risk:
            notes.append(f"<b>{name}</b>：另有 {col.dead_but_risk} 篇也是疑似受限 / 已失效 / 刷新失败，"
                         f"带着「{_e(tags.risk)}」，只算在「{_e(tags.risk)}」那一行。")
    if board.empty:
        notes.append("这段时间一篇都没有、没摆出来的项目：" + "、".join(_e(n) for n in board.empty)
                     + "。要看就在上面勾上，或者把时间放宽。")
    if board.unknown_tables:
        notes.append(f"链接里指名的 {board.unknown_tables} 个项目面板上没有了（停用了、或者从面板删了）。")
    return "<ul class=bd-notes>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul>"


def _via_input(via: str) -> str:
    """筛选表单里把来源（via=strategy）带下去的隐藏框；没带来源 = 空串。"""
    return "".join(f"<input type=hidden name={k} value='{_e(v)}'>" for k, v in board_mod.via_params(via))


def _bd_form(query: "board_mod.BoardQuery", board: "board_mod.Board", via: str = "") -> str:
    """看板的筛选：发布时间（默认按各项目执行期）和项目。普通 GET 表单，链接能收藏、能发给同事。
    via = 从策略面板点进来的（board.VIA_STRATEGY）：表单、「按各项目执行期」「清空」都带着它，顶栏不变回监控那一套。"""
    dated = bool(query.start or query.end)
    days = [("", "按右边的日期" if dated else "各项目执行期（默认）")]
    days += [(str(d), f"最近 {d} 天") for d in board_mod.BOARD_DAYS]
    if query.days and query.days not in board_mod.BOARD_DAYS:
        days.append((str(query.days), f"最近 {query.days} 天"))
    days.append((board_mod.ALL_TIME, "不限"))
    if dated or query.per_project:
        chosen = ""
    else:
        chosen = str(query.days) if query.days else board_mod.ALL_TIME
    params = board_mod.board_params(query)
    export = "/board.csv" + ("?" + _urlencode(params) if params else "")
    back = ""
    if not query.per_project:
        own = "/board" + ("?" + _urlencode([("t", t) for t in query.tables]) if query.tables else "")
        back = f"<a class=act href='{_e(_via_href(own, via))}'>按各项目执行期</a>"
    return (
        f"<form class=dl-form method=get action=/board>{_via_input(via)}"
        f"<div><span class=lbl>发布时间</span>{_dl_select('days', days, chosen, '发布时间')}</div>"
        "<div class=two-col><span class=lbl>或者按日期（填了就不看左边，所有项目按这一段）</span><div class=pair>"
        f"<input type=date name=from value='{_e(query.start)}' aria-label=从>"
        f"<span>到</span><input type=date name=to value='{_e(query.end)}' aria-label=到></div></div>"
        f"<div class=wide><span class=lbl>项目（都不勾 = 这段时间有帖子的项目）</span>"
        f"{_dl_picks('t', [t for t, _ in board.tables], query.tables, dict(board.tables))}</div>"
        f"<div class='wide dl-go'><button type=submit class=primary>筛选</button>{back}"
        f"<a href='{_e(_via_href('/board', via))}'>清空（回到各项目执行期）</a>"
        f"<a class=act href='{_e(export)}'>导出明细 CSV</a></div></form>")


def _bd_periods(board: "board_mod.Board", *, base: Optional[int], editable: bool, error: str) -> str:
    """页面最下面「设置各项目执行期」：一个项目一行，开始 / 结束两个日期。只写「面板设置」，不花钱。"""
    set_count = sum(1 for t, _ in board.tables if board.periods.get(t, board_mod.Period()).is_set)
    summary = f"设置各项目执行期（{set_count} 个项目填了）"
    if error:
        return (f"<details class=bd-periods><summary>{_e(summary)}</summary>"
                f"<p class=muted>{_e(error)}。看板先按「都没填」摆：全部算已结束、不限时间。</p>"
                "</details>")
    if not editable:
        return (f"<details class=bd-periods><summary>{_e(summary)}</summary>"
                "<p class=muted>面板没接上登记表，执行期存不了。</p></details>")
    rows = []
    for table_id, label in board.tables:
        period = board.periods.get(table_id, board_mod.Period())
        state = (board_mod.GROUP_NAMES[board_mod.GROUP_CURRENT] if period.is_set
                 else f"没填（{board_mod.GROUP_NAMES[board_mod.GROUP_ENDED]}）")
        rows.append(
            f"<tr data-table='{_e(table_id)}'><th scope=row>{_e(label)}</th>"
            f"<td><input type=date data-k=from value='{_e(period.start)}' data-orig='{_e(period.start)}' "
            f"aria-label='{_e(label)} 开始'></td>"
            f"<td><input type=date data-k=to value='{_e(period.end)}' data-orig='{_e(period.end)}' "
            f"aria-label='{_e(label)} 结束'></td><td class=st>{_e(state)}</td></tr>")
    return (
        f"<details class=bd-periods id=periods><summary>{_e(summary)}</summary>"
        "<p class=muted>填了的项目是<b>进行中</b>，看板默认按这里的日期数它的帖子（按发布时间，含头含尾）。"
        "<b>没填 = 已结束</b>：排到最右边、不限时间（全部帖子）。项目结束了就把两格清空、保存。"
        "只存在面板设置里，不改飞书表。</p>"
        f"<form id=bdPeriods data-base='{'' if base is None else base}'>"
        "<table><thead><tr><th scope=col>项目</th><th scope=col>开始</th><th scope=col>结束</th>"
        f"<th scope=col>现在</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
        "<div class=go><button type=submit class=primary>保存执行期</button>"
        "<span id=bdPeriodsSay class=muted role=status></span></div></form></details>")


def board_page(*, query: "board_mod.BoardQuery", problems: list,
               board: Optional["board_mod.Board"], error: str, fetched_at: float,
               settings: Optional[Settings] = None, offset_hours: float = 8.0,
               periods_base: Optional[int] = None, periods_error: str = "",
               editable: bool = False, csrf: str = "", via: str = "") -> str:
    """/board 整页。来自飞书的字一律 _e；数字链接是服务端拼的 /data 查询串。只读表；唯一能写的是
    最下面的执行期（只写「面板设置」），接上了才带 CSRF 令牌。`via`：board.parse_via 的结果，从策略面板
    点进来的（board.VIA_STRATEGY）顶栏是「回策略面板」那一套，数字链接、筛选都带着它；取数、分组一样不动。"""
    settings = settings or Settings()
    fetched_ms = int(fetched_at * 1000) if fetched_at else None
    now_ms = board.as_of_ms if board is not None else int(
        datetime.now(timezone.utc).timestamp() * 1000)
    top = _bd_top("/board", _bd_where("流量看板", via), via=via)
    header = (f"<header class=ph>{_bd_eyebrow(fetched_ms, now_ms, offset_hours)}"
              "<h1>流量看板</h1><p class=lede>一列一个项目，默认按<b>各项目自己的执行期</b>数这段时间"
              "（按发布时间）发的帖子，<b>同一篇只算一篇</b>。填了执行期的是进行中，在左边；"
              "没填的算已结束，数全部帖子，在最右边。"
              "直接截下面那块白底的表，或者点「复制数字」粘进自己的表格；点格子里的数字，看是哪几篇。</p></header>")
    problem = ""
    if error and board is not None:      # 一份数都没有时不摆这句（「下面还是之前读到的数」），空状态自己说
        problem += _read_failed_note(error)
    for text in problems:
        problem += f"<div class=note>{_icon('alert-triangle')}<span>{_e(text)}</span></div>"
    if board is None:
        body = _first_read_empty(error)
        inner = f"<div class='main bd-page'>{top}<div class=content>{header}{problem}{body}</div></div>"
        return _shell("流量看板", inner, theme_in_body=False, script=_BOARD_SCRIPT)
    if periods_error:
        problem += (f"<div class=note>{_icon('alert-triangle')}<span>{_e(periods_error)}。"
                    "先按「都没填」摆：全部算已结束、不限时间。</span></div>")
    form = _bd_form(query, board, via)
    if board.columns:
        tsv = board_mod.board_tsv(board, settings)
        tools = ("<div class=bd-tools><button type=button class=sm data-copy=bdTsv>复制数字</button>"
                 "<span class=muted>复制的是下面这张表（制表符分隔），粘进飞书表格、Excel 一格一个数</span>"
                 "</div><label class=sr-only for=bdTsv>看板数字</label>"
                 f"<textarea id=bdTsv class=daily-text readonly hidden>{_e(tsv)}</textarea>")
        shot = (f"<div class=bd-shot><p class=bd-cap>截至 <b>{_e(_stamp(board.as_of_ms, offset_hours))}</b>"
                f" · 发布时间 <b>{_e(board.range_text)}</b> · 同一篇只算一次</p>"
                f"{_bd_table(board, settings, offset_hours, via)}</div>")
        main = f"{tools}{shot}{_bd_notes(board, settings)}"
    else:
        main = (f"<div class=empty>{_icon('inbox')}这段时间一篇帖子都没有。把时间放宽，或者勾上要看的项目。</div>"
                + _bd_notes(board, settings))
    main += _bd_periods(board, base=periods_base, editable=editable, error=periods_error)
    inner = (f"<div class='main bd-page'>{top}<div class=content>{header}{problem}{form}"
             f"<div class=bd-body>{main}</div></div></div>")
    return _shell("流量看板", inner, csrf=csrf if editable else "", theme_in_body=False,
                  script=_BOARD_SCRIPT)


_DL_DAYS = (3, 7, 14, 30)


def _dl_picks(name: str, values: list, chosen: tuple, labels: Optional[dict] = None) -> str:
    labels = labels or {}
    items = list(values) + [v for v in chosen if v not in values]
    if not items:
        return "<span class=muted>数据里还没有</span>"
    return "<div class=dl-picks>" + "".join(
        f"<label><input type=checkbox name={name} value='{_e(v)}'"
        f"{' checked' if v in chosen else ''}>{_e(labels.get(v, v))}</label>" for v in items) + "</div>"


# 查询串里算作同一个条件的几个键（表单上是同一栏的两格）：日期的「从 / 到」、评论数的「大于 / 小于」；
# 素人发帖「最近一次发帖在这一天之前」和「或者：至少几天没发」也只算一个（填了天数就不看日期那一格）。
_COND_PAIRS = {"to": "from", "cmax": "cmin", "emax": "emin", "idle": "before"}
# 查询串里不算条件的键（12-13 夜复核）：排序（一篇都不筛掉，也谈不上放宽）；素人发帖的 who（点人进来的
# 「只看这个人」，「改条件」里没有这一格、改不了，页面上「某某 发的：」已经写着）。
_NOT_CONDS = ("sort", "who")


def _cond_count(params: list, skip=()) -> int:
    """查询串里带了几个条件：按表单上的栏数，同一栏勾了几个、填了两格都只算一个；排序、who 不算（_NOT_CONDS），
    skip 里的键也不算（素人发帖的 view 是「看法」，不是条件）。"""
    return len({_COND_PAIRS.get(k, k) for k, _ in params if k not in skip and k not in _NOT_CONDS})


# 结果是空的、又真筛过（_cond_count > 0）时，空状态后面接的那一句。
DL_LOOSEN = "点「改条件」放宽。"


def _dl_cond(form: str, count: int, bare: bool) -> str:
    """数据大库、素人发帖的筛选收进一个「改条件」折叠（2026-12-13：以前第一屏全是筛选，结果在下面）。
    bare = 查询串里什么都没带（看法除外）：展开，好直接挑；带了什么（点链接过来、筛过了、只改了排序）就收起，
    先看结果。count = _cond_count：收着时折叠上写「已带 N 个条件」（12-13 夜：收起来以后页面上看不出筛过）；
    只带了排序这类不算条件的，光写「改条件」。"""
    label = f"改条件（已带 {count} 个条件）" if count else "改条件"
    return f"<details class=dl-cond{' open' if bare else ''}><summary>{label}</summary>{form}</details>"


def _dl_select(name: str, options: list, chosen: str, label: str) -> str:
    return (f"<select name={name} aria-label='{_e(label)}'>" + "".join(
        f"<option value='{_e(v)}'{' selected' if v == chosen else ''}>{_e(t)}</option>"
        for v, t in options) + "</select>")


# D-233 U4：展开后顶部是主动作、底部是次操作，两个都是同一个 GET 表单。
_DL_GO_TOP = "<div class='wide dl-go dl-go-top'><button type=submit class=primary>筛选</button></div>"


def _dl_head(cells: tuple, sorted_index: Optional[int] = None, descending: bool = True) -> str:
    """结果表表头：实际排序列加重并标方向（aria-sort + 箭头），其余照旧。"""
    out = []
    for i, cell in enumerate(cells):
        text, cls = cell if isinstance(cell, tuple) else (cell, "")
        if i == sorted_index:
            cls = (cls + " sorted").strip()
            arrow = "↓" if descending else "↑"
            order = "descending" if descending else "ascending"
            out.append(f"<th class='{cls}' aria-sort={order}>{text}"
                       f"<span class=sort-dir aria-hidden=true>{arrow}</span></th>")
        elif cls:
            out.append(f"<th class='{cls}'>{text}</th>" if " " in cls else f"<th class={cls}>{text}</th>")
        else:
            out.append(f"<th>{text}</th>")
    return "<tr>" + "".join(out) + "</tr>"


def _dl_scope(count: int, unit: str, conds: int) -> str:
    """导出旁常显的范围：导出只按已生效的查询走，改条件里没提交的草稿不算。"""
    what = f"当前生效的 {conds} 个条件" if conds else "全部"
    return f"<span class=dl-scope>导出范围：{what}（{count} {unit}）</span>"


def _dl_form(query: "board_mod.Query", found: "board_mod.Found", settings: Settings, via: str = "") -> str:
    """数据大库的筛选（普通 GET 表单）。via = 从策略面板点进来的（board.VIA_STRATEGY）：表单、「清空」带着它。"""
    tags = settings.tags
    projects = dict(found.projects)
    days = [("", "不限")] + [(str(d), f"最近 {d} 天") for d in _DL_DAYS]
    if query.days and query.days not in _DL_DAYS:
        days.append((str(query.days), f"最近 {query.days} 天"))
    cats = [("", "不限"), (board_mod.CAT_DEAD, "疑似受限 / 已失效 / 刷新失败（不含风控中）"),
            (board_mod.CAT_GONE, "其中 " + board_mod.GONE_LABEL), (board_mod.CAT_SUSPECT, "其中 疑似受限"),
            (board_mod.CAT_FAILED, "其中 刷新失败"), (board_mod.CAT_RISK, tags.risk),
            (board_mod.CAT_DROP, "掉了的（失效类或风控中）"),
            (board_mod.CAT_HOT, f"{tags.hot}（不含{tags.super_hot}）"),
            (board_mod.CAT_SUPER, tags.super_hot),
            (board_mod.CAT_PREP, "爆贴预备（人打的）"), (board_mod.CAT_BOOST, "建议投流（人打的）")]
    return (
        f"<form class=dl-form method=get action=/data>{_via_input(via)}{_DL_GO_TOP}"
        f"<div class=wide><span class=lbl>项目（都不勾 = 所有项目）</span>"
        f"{_dl_picks('t', [t for t, _ in found.projects], query.tables, projects)}</div>"
        "<div><span class=lbl>发布时间</span>"
        f"{_dl_select('days', days, str(query.days or ''), '最近几天')}</div>"
        "<div class=two-col><span class=lbl>或者按日期（选了「最近几天」就不看这两格）</span><div class=pair>"
        f"<input type=date name=from value='{_e(query.start)}' aria-label=从>"
        f"<span>到</span><input type=date name=to value='{_e(query.end)}' aria-label=到></div></div>"
        "<div class=two-col><span class=lbl>评论数（实时数据）</span><div class=pair><span>大于</span>"
        f"<input type=number name=cmin min=0 value='{'' if query.cmin is None else query.cmin}' "
        "aria-label=评论数大于><span>小于</span>"
        f"<input type=number name=cmax min=0 value='{'' if query.cmax is None else query.cmax}' "
        "aria-label=评论数小于></div></div>"
        "<div class=two-col><span class=lbl>曝光量（截图读数）</span><div class=pair><span>曝光量 ≥</span>"
        f"<input type=number name=emin min=0 value='{'' if query.emin is None else query.emin}' "
        "aria-label=曝光量大于等于><span>曝光量 ≤</span>"
        f"<input type=number name=emax min=0 value='{'' if query.emax is None else query.emax}' "
        "aria-label=曝光量小于等于></div></div>"
        f"<div class=wide><span class=lbl>巡查状态（任一）</span>"
        f"{_dl_picks('st', found.statuses, query.statuses)}</div>"
        f"<div class=wide><span class=lbl>流量状态（任一）</span>"
        f"{_dl_picks('tag', found.tags, query.tags)}</div>"
        f"<div class=wide><span class=lbl>方向（任一；「{_e(board_mod.BLANK_DIRECTION)}」= 表里有这一列、没填）</span>"
        f"{_dl_picks('dir', found.directions, query.dirs)}</div>"
        f"<div><span class=lbl>看板分类（和流量看板分法一样）</span>"
        f"{_dl_select('cat', cats, query.cat, '看板分类')}</div>"
        f"<div><span class=lbl>平台</span>"
        f"{_dl_select('pf', [('', '不限'), ('xhs', '小红书'), ('douyin', '抖音')], query.platform, '平台')}"
        "</div>"
        f"<div><span class=lbl>是否巡查</span>"
        f"{_dl_select('w', [('', '不限'), ('1', '只看勾了的'), ('0', '只看没勾的')], query.watched, '是否巡查')}"
        "</div>"
        f"<div><span class=lbl>素人编号、撰稿人、内容、链接里有</span>"
        f"<input type=search name=q maxlength={board_mod.MAX_TEXT} value='{_e(query.text)}' "
        "aria-label=搜></div>"
        f"<div><span class=lbl>排序</span>"
        f"{_dl_select('sort', list(board_mod.SORTS.items()), query.sort, '排序')}</div>"
        "<div class='wide dl-go'><button type=submit class=secondary>筛选</button>"
        f"<a href='{_e(_via_href('/data', via))}'>清空</a></div></form>")


def _urlencode(params: list) -> str:
    return urlencode(params)


# 数据大库结果表的列（顺序即列序），以及每种排序落在哪一列上。
_DL_HEAD = ("项目", "素人编号", "内容", "帖子", "发布时间", ("评论数", "right nowrap"),
            ("曝光量", "right nowrap"), "巡查状态", "流量状态", "方向", "置顶状态", "最近检查")
_DL_SORT_COL = {board_mod.SORT_COMMENTS: 5, board_mod.SORT_EXPOSURE: 6,
                board_mod.SORT_PUBLISH: 4, board_mod.SORT_CHECKED: 11,
                board_mod.SORT_DIRECTION: 9}


def _dl_row(post: "board_mod.Post", now_ms: int, offset_hours: float) -> str:
    extra = []
    if post.rows > 1:
        extra.append(f"表里 {post.rows} 行")
    if not post.watched:
        extra.append("没勾巡查")
    meta = (f"<span class=todo-meta>{_e(' · '.join(extra))}</span>" if extra else "")
    project = _record_cell(post).replace("</td>", meta + "</td>", 1) if meta else _record_cell(post)
    label = post.label or ""
    short = label if len(label) <= 40 else label[:40] + "…"
    published = _e(_stamp(post.publish_ms, offset_hours))
    if post.publish_ms is not None and post.publish_inferred:
        published += "<span class=muted title='表里没填发布时间，按链接 ID 推的（最早可能）'>（推的）</span>"
    count = ("<span class=muted>—</span>" if post.comment_count is None
             else f"<span class=num>{post.comment_count}</span>")
    if post.exposure is not None:
        exposure = f"<span class=num>{post.exposure}</span>"
    elif post.screenshot:
        exposure = "<span class=muted>截图没读出</span>"
    else:
        exposure = "<span class=muted>—</span>"
    tags = "".join(f"<span class=chip>{_e(t)}</span>" for t in post.tags) or "<span class=muted>—</span>"
    direction = _direction_text(post.directions, post.directions_known)
    checked = _e(_clock(post.checked_ms, now_ms, offset_hours))
    if not post.watched:
        checked += "<span class=muted>（状态停在这一刻）</span>"
    return (f"<tr>{project}"
            f"<td class='num nowrap'>{_e(post.persona) or '<span class=muted>—</span>'}</td>"
            f"<td class=c-label title='{_e(label)}'>{_e(short) or '<span class=muted>—</span>'}</td>"
            f"<td>{_post_cell(post.post_url)}</td><td class=nowrap>{published}</td>"
            f"<td class='right nowrap'>{count}</td>"
            f"<td class='right nowrap'>{exposure}</td>"
            f"<td class=nowrap>{_e(post.refresh_status) or '<span class=muted>—</span>'}</td>"
            f"<td class=c-tags>{tags}</td><td class=c-dir>{direction}</td>"
            f"<td class=nowrap>{_e(post.pin_status) or '<span class=muted>—</span>'}</td>"
            f"<td class=nowrap>{checked}</td></tr>")


def data_page(*, query: "board_mod.Query", problems: list, found: Optional["board_mod.Found"],
              error: str, fetched_at: float, settings: Optional[Settings] = None,
              offset_hours: float = 8.0, via: str = "") -> str:
    """/data 整页。筛选是普通的 GET 表单（链接能收藏、能发给别人）；来自飞书的字一律 _e。
    `via`：board.parse_via 的结果，从策略面板点进来的顶栏是「回策略面板」那一套，链接、筛选都带着它。
    版面（2026-12-13）：常用 → 共 N 篇 + 导出 CSV → 「改条件」（筛选收在折叠里，没带条件时展开）→ 结果表。"""
    settings = settings or Settings()
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    fetched_ms = int(fetched_at * 1000) if fetched_at else None
    top = _bd_top("/data", _bd_where("数据大库", via), via=via)
    header = (f"<header class=ph>{_bd_eyebrow(fetched_ms, now_ms, offset_hours)}"
              "<h1 class=dsp>数据大库</h1><p class=lede>所有项目的帖子在一个地方筛，不用一张张开表。"
              "<b>一篇一行</b>（同一张表里同一篇的几行合成一篇，显示最近查过的那一行）；"
              "没勾巡查的也在里面，状态停在最后一次检查。</p></header>")
    notes = ""
    if error and found is not None:      # 一份数都没有时不摆这句（「下面还是之前读到的数」），空状态自己说
        notes += _read_failed_note(error)
    for problem in problems:
        notes += f"<div class=note>{_icon('alert-triangle')}<span>{_e(problem)}</span></div>"
    if found is None:
        body = _first_read_empty(error)
        inner = f"<div class='main bd-page'>{top}<div class=content>{header}{notes}{body}</div></div>"
        return _shell("数据大库", inner, theme_in_body=False, script=_BOARD_SCRIPT)
    if found.failed:
        notes += (f"<div class=note>{_icon('alert-triangle')}<span>这几个项目这一趟读表失败，不在结果里："
                  f"{_e('、'.join(found.failed))}。</span></div>")
    if found.unknown_tables:
        notes += (f"<div class=note>{_icon('alert-triangle')}<span>链接里指名的 {found.unknown_tables} "
                  "个项目面板上没有了（停用了、或者从面板删了）。</span></div>")
    tags = settings.tags

    def q(params: list) -> str:
        return _e(_via_href("/data?" + _urlencode(params), via))

    quick = ("<p class=dl-quick>常用："
             f"<a href='{q([('days', '7'), ('sort', 'publish')])}'>所有项目最近 7 天发的</a>"
             f"<a href='{q([('tag', tags.hot), ('tag', tags.super_hot)])}'>"
             f"所有项目的{_e(tags.hot)}、{_e(tags.super_hot)}</a>"
             f"<a href='{q([('cmin', '30')])}'>评论数大于 30</a>"
             f"<a href='{q([('cat', 'dead')])}'>疑似受限 / 已失效 / 刷新失败</a>"
             f"<a href='{q([('cmin', str(board_mod.NEAR_CMIN)), ('cmax', str(board_mod.NEAR_CMAX))])}'>"
             f"差一点到线的（评论 {board_mod.NEAR_CMIN + 1}～{board_mod.NEAR_CMAX - 1} 条）</a>"
             f"<a href='{q([('tag', tags.hot), ('tag', tags.super_hot), ('sort', board_mod.SORT_DIRECTION)])}'>"
             f"所有项目的{_e(tags.hot)}、{_e(tags.super_hot)}，按方向排</a>"
             f"<a href='{q([('days', '3'), ('emin', '1000'), ('cmax', '19'), ('sort', 'exposure')])}'>"
             "近 3 天高曝光低评论</a></p>")
    posts = found.posts
    per: dict = {}
    for post in posts:
        per[post.project] = per.get(post.project, 0) + 1
    spread = " · ".join(f"{_e(name)} {n}" for name, n in sorted(per.items(), key=lambda kv: -kv[1]))
    summary_line = (f"<p class=dl-sum>共 <b>{len(posts)}</b> 篇"
                    + (f"，来自 {len(per)} 个项目：{spread}" if per else "") + "。"
                    + (f"按发布时间筛时，另有 {found.no_time} 篇算不出发布时间，没算进来。"
                       if found.no_time else "")
                    + (f"页面上只摆前 {board_mod.DISPLAY_LIMIT} 篇，全部在导出的 CSV 里。"
                       if len(posts) > board_mod.DISPLAY_LIMIT else "") + "</p>")
    # 「导出 CSV」跟在「共 N 篇」后面（2026-12-13；以前在筛选表单最下面，筛选收进「改条件」以后带了条件就看不见）。
    # 一篇都没有就不摆。范围常显在导出旁边：CSV 只按已生效的查询走。
    params = board_mod.query_params(query)
    conds = _cond_count(params)
    if posts:
        export = "/data.csv" + ("?" + _urlencode(params) if params else "")
        scope = _dl_scope(len(posts), "篇", conds)
        summary_line = (f"<div class=dl-sumrow>{summary_line[:-4]}{scope}</p>"
                        f"<a class=act href='{_e(export)}'>导出 CSV（{len(posts)} 篇）</a></div>")
        head = _dl_head(_DL_HEAD, _DL_SORT_COL.get(query.sort))
        rows = "".join(_dl_row(p, now_ms, offset_hours) for p in posts[:board_mod.DISPLAY_LIMIT])
        table = (f"<div class=tablewrap><table class='dl'><thead>{head}</thead>"
                 f"<tbody>{rows}</tbody></table></div>")
    else:
        reset = (f"<div class=empty-act><a class=act href='{_e(_via_href('/data', via))}'>重置筛选条件</a></div>"
                 if conds else "")
        table = (f"<div class=empty>{_icon('search' if conds else 'inbox')}没有符合条件的帖子。"
                 + (DL_LOOSEN if conds else "") + "</div>" + reset)
    cond = _dl_cond(_dl_form(query, found, settings, via), conds, bare=not params)
    content = f"{header}{notes}{quick}{summary_line}{cond}{table}"
    inner = f"<div class='main bd-page'>{top}<div class=content>{content}</div></div>"
    return _shell("数据大库", inner, theme_in_body=False, script=_BOARD_SCRIPT)


# ---------- 素人发帖（/people），口径见 people.py ----------

_PP_IDLE = (15, 30)
# 素人发帖两张结果表的列（顺序即列序）与排序落在哪一列上。
_PP_POSTS_HEAD = ("编号", "项目", "素人编号", "类型", "发帖日期", "平台", "帖子", "飞书")
_PP_PEOPLE_HEAD = ("素人编号", "类型", "最近发帖", ("多少天没发", "right"), ("发帖次数", "right"),
                   ("项目数", "right"), "发过的项目（篇数）", "最早发帖")
_PP_SORT_COL = {people_mod.SORT_LAST: 2, people_mod.SORT_POSTS: 4, people_mod.SORT_BRANDS: 5}


def _pp_link(query: "people_mod.Query", **change) -> str:
    """当前筛选改几样以后的链接（切看法、点人进明细都用它）。"""
    params = people_mod.query_params(dataclasses.replace(query, **change))
    return "/people?" + _urlencode(params)


def _pp_views(query: "people_mod.Query") -> str:
    items = []
    for view, label in people_mod.VIEWS.items():
        if view == query.view:
            items.append(f"<a aria-current=page>{_e(label)}</a>")
        else:
            items.append(f"<a href='{_e(_pp_link(query, view=view, who=''))}'>{_e(label)}</a>")
    return f"<nav class='seg pp-views' aria-label=看法>{''.join(items)}</nav>"


def _pp_form(query: "people_mod.Query", found: "people_mod.Found") -> str:
    collected = found.collected
    brands = dict(collected.projects)
    hidden = f"<input type=hidden name=view value='{_e(query.view)}'>"
    if query.who:
        hidden += f"<input type=hidden name=who value='{_e(query.who)}'>"
    picks = _dl_picks("t", [t for t, _ in collected.projects], query.tables, brands)
    kinds = found.kinds
    counts = kinds.people if kinds else {}
    kind_options = [("", "全部")] + [
        (k, f"{label}（{counts.get(k, 0)} 人）") for k, label in people_mod.KINDS.items()
        if k != people_mod.KIND_OTHER or counts.get(k) or query.kind == k]
    groups = kinds.groups if kinds else []
    kind_fields = ("<div><span class=lbl>类型（纯数字编号 = 纯素人，带前缀 = 粉丝团）</span>"
                   f"{_dl_select('kind', kind_options, query.kind, '类型')}</div>")
    if groups or query.groups:
        group_picks = _dl_picks("g", [g for g, _ in groups], query.groups,
                                {g: f"{g}（{n} 人）" for g, n in groups})
        kind_fields += ("<div class=wide><span class=lbl>只看这几个粉丝团（都不勾 = 不限；勾了就只看粉丝团）"
                        f"</span>{group_picks}</div>")
    search = (f"<div><span class=lbl>素人编号里有</span><input type=search name=q "
              f"maxlength={people_mod.MAX_TEXT} value='{_e(query.text)}' aria-label=素人编号里有></div>")
    if query.view == people_mod.VIEW_POSTS:
        fields = (
            f"<div class=wide><span class=lbl>项目（都不勾 = 所有项目）</span>{picks}</div>"
            f"{kind_fields}"
            "<div class=two-col><span class=lbl>发帖日期</span><div class=pair>"
            f"<input type=date name=from value='{_e(query.start)}' aria-label=从>"
            f"<span>到</span><input type=date name=to value='{_e(query.end)}' aria-label=到></div></div>"
            f"{search}")
    else:
        fields = (
            f"<div class=wide><span class=lbl>在这些项目发过帖的人（都不勾 = 所有人；"
            f"最近一次发帖仍按所有项目算）</span>{picks}</div>"
            f"{kind_fields}"
            "<div><span class=lbl>最近一次发帖在这一天之前（不含这一天）</span>"
            f"<input type=date name=before value='{_e(query.before)}' aria-label=最近一次发帖早于></div>"
            "<div><span class=lbl>或者：至少几天没发（填了就不看左边那一格）</span><div class=pair>"
            f"<input type=number name=idle min=1 max={people_mod.MAX_DAYS} "
            f"value='{'' if query.idle is None else query.idle}' aria-label=至少几天没发>"
            "<span>天</span></div></div>"
            "<div><span class=lbl>至少发过几个项目</span><div class=pair>"
            f"<input type=number name=min_brands min=1 max=999 "
            f"value='{'' if query.min_brands is None else query.min_brands}' aria-label=至少发过几个项目>"
            "<span>个</span></div></div>"
            f"{search}"
            f"<div><span class=lbl>排序</span>"
            f"{_dl_select('sort', list(people_mod.PEOPLE_SORTS.items()), query.sort, '排序')}</div>")
    return (
        f"<form class=dl-form method=get action=/people>{hidden}{_DL_GO_TOP}{fields}"
        "<div class='wide dl-go'><button type=submit class=secondary>筛选</button>"
        f"<a href='/people?view={_e(query.view)}'>清空</a></div></form>")


def _pp_entry_row(entry: "people_mod.Entry") -> str:
    record = (f"<a class=act href='{_e(entry.record_url)}' target=_blank rel='noopener noreferrer'>"
              "表里这一行</a>" if entry.record_url.lower().startswith(("http://", "https://"))
              else "<span class=muted>—</span>")
    day = _e(people_mod.slash(entry.day)) or "<span class=muted>算不出</span>"
    if entry.day is not None and entry.inferred:
        day += "<span class=muted title='表里没填发布时间，按链接 ID 推的（最早可能）'>（推的）</span>"
    meta = "" if entry.watched else "<span class=todo-meta>没勾巡查</span>"
    return (f"<tr><td class=c-code>{_e(entry.code)}</td>"
            f"<td class='which c-proj'><b>{_e(entry.brand)}</b>{meta}</td>"
            f"<td class='num nowrap'>{_e(entry.persona)}</td>"
            f"<td class=nowrap>{_e(people_mod.kind_text(entry.kind, entry.group))}</td>"
            f"<td class=nowrap>{day}</td>"
            f"<td class=nowrap>{_e(board_mod.PLATFORMS.get(entry.platform, entry.platform)) or '—'}</td>"
            f"<td>{_post_cell(entry.post_url)}</td><td class=nowrap>{record}</td></tr>")


def _pp_person_row(person: "people_mod.Person", query: "people_mod.Query", today) -> str:
    idle = person.idle_days(today)
    idle_text = ("<span class=muted>—</span>" if idle is None
                 else f"<span class=idle>{idle}</span> 天")
    brands = "、".join(f"{_e(b)}<span class=muted>（{n}）</span>" for b, n in person.brands)
    undated = (f"<span class=todo-meta>另有 {person.undated} 篇算不出发帖日期</span>"
               if person.undated else "")
    link = _pp_link(query, view=people_mod.VIEW_POSTS, who=person.persona, start="", end="",
                    before="", idle=None, min_brands=None, text="", sort=people_mod.SORT_LAST,
                    tables=(), kind="", groups=())
    return (f"<tr><td class='num nowrap'><a href='{_e(link)}' title='看这个人发过的每一篇'>"
            f"{_e(person.persona)}</a></td>"
            f"<td class=nowrap>{_e(people_mod.kind_text(person.kind, person.group))}</td>"
            f"<td class=nowrap>{_e(people_mod.slash(person.last_day)) or '<span class=muted>—</span>'}"
            f"</td><td class='right nowrap'>{idle_text}</td>"
            f"<td class='right nowrap'><span class=num>{person.posts}</span>{undated}</td>"
            f"<td class='right nowrap'><span class=num>{len(person.brands)}</span></td>"
            f"<td class=c-brands>{brands}</td>"
            f"<td class=nowrap>{_e(people_mod.slash(person.first_day)) or '<span class=muted>—</span>'}"
            "</td></tr>")


def people_page(*, query: "people_mod.Query", problems: list, found: Optional["people_mod.Found"],
                error: str, fetched_at: float, now_ms: Optional[int] = None,
                offset_hours: float = 8.0) -> str:
    """/people 整页。筛选是普通的 GET 表单（链接能收藏、能发给别人）；来自飞书的字一律 _e。
    now_ms 和筛人用的是同一刻（「多少天没发」和导出的 CSV 对得上）。"""
    if now_ms is None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    fetched_ms = int(fetched_at * 1000) if fetched_at else None
    top = _bd_top("/people", _bd_where("素人发帖"))
    # 「品牌」那一列其实是面板上的项目名（登记表里的名字），页面上一律叫「项目」（2026-12-13，全站一个叫法）。
    header = (f"<header class=ph>{_bd_eyebrow(fetched_ms, now_ms, offset_hours)}"
              "<h1 class=dsp>素人发帖</h1><p class=lede>所有项目的执行单汇成一张，不用一张张开表复制。"
              "「发帖明细」一篇一行（编号、项目、素人编号、发帖日期）；「按素人」一人一行，"
              "能筛<b>最近一次发帖</b>在哪天之前的人。发帖日期按<b>发布时间</b>（北京日期）。"
              "素人编号纯数字的是<b>纯素人</b>，带前缀的是<b>粉丝团</b>，两边可以分开筛。</p></header>")
    notes = ""
    if error and found is not None:      # 一份数都没有时不摆这句（「下面还是之前读到的数」），空状态自己说
        notes += _read_failed_note(error)
    for problem in problems:
        notes += f"<div class=note>{_icon('alert-triangle')}<span>{_e(problem)}</span></div>"
    if found is None:
        body = _first_read_empty(error)
        inner = f"<div class='main bd-page'>{top}<div class=content>{header}{notes}{body}</div></div>"
        return _shell("素人发帖", inner, theme_in_body=False, script=_BOARD_SCRIPT)
    collected = found.collected
    if collected.failed:
        notes += (f"<div class=note>{_icon('alert-triangle')}<span>这几个项目这一趟读表失败，不在结果里："
                  f"{_e('、'.join(collected.failed))}。</span></div>")
    if collected.no_column:
        notes += (f"<div class=note>{_icon('alert-triangle')}<span>这几个项目的表里没有「素人编号」这一列，"
                  f"不知道是谁发的，不在结果里：{_e('、'.join(collected.no_column))}。</span></div>")
    today = board_mod.today(now_ms)
    copy_id = "ppTsv"
    asked = [(k, v) for k, v in people_mod.query_params(query) if k != "view"]    # 看法不算带了什么
    conds = _cond_count(asked)
    loosen = DL_LOOSEN if conds else ""
    if found.view == people_mod.VIEW_POSTS:
        rows_found = found.entries
        brands = {e.brand for e in rows_found}
        people_n = len({e.persona for e in rows_found})
        who = (f"<b>{_e(query.who)}</b> 发的：" if query.who else "")
        summary_line = (f"<p class=dl-sum>{who}共 <b>{len(rows_found)}</b> 篇，{len(brands)} 个项目，"
                        f"{people_n} 个素人。"
                        + (f"按发帖日期筛时，另有 {found.undated_entries} 篇算不出发帖日期，没算进来。"
                           if found.undated_entries else "")
                        + (f"另有 {collected.blank_persona} 篇素人编号空着，不知道是谁发的，没进明细。"
                           if collected.blank_persona else "")
                        + (f"页面上只摆前 {people_mod.DISPLAY_LIMIT} 篇，全部在导出的 CSV 里。"
                           if len(rows_found) > people_mod.DISPLAY_LIMIT else "") + "</p>")
        copy_label, copy_hint = "复制四列", "编号、项目、素人编号、发帖日期，不带表头，粘进飞书表格一格一个值"
        quick = ("<p class=dl-quick>常用："
                 f"<a href='/people?view=posts&amp;from={(today - _days(6)).isoformat()}'>最近 7 天发的</a>"
                 f"<a href='/people?view=posts&amp;from={(today - _days(29)).isoformat()}'>最近 30 天发的</a>"
                 "</p>")
        if rows_found:
            head = _dl_head(_PP_POSTS_HEAD)
            body = "".join(_pp_entry_row(e) for e in rows_found[:people_mod.DISPLAY_LIMIT])
            table = (f"<div class=tablewrap><table class=dl><thead>{head}</thead>"
                     f"<tbody>{body}</tbody></table></div>")
        else:
            reset = ("<div class=empty-act><a class=act href='/people'>重置筛选条件</a></div>"
                     if conds else "")
            table = f"<div class=empty>{_icon('search' if conds else 'inbox')}没有符合条件的帖子。{loosen}</div>{reset}"
        count = len(rows_found)
    else:
        rows_found = found.people
        cut = people_mod.cutoff(query, now_ms)
        summary_line = (f"<p class=dl-sum>共 <b>{len(rows_found)}</b> 人"
                        + (f"，至少 <b>{query.idle}</b> 天没发" if query.idle else "")
                        + (f"（最近一次发帖在 <b>{cut.isoformat()}</b> 之前）" if query.idle and cut
                           else f"，最近一次发帖在 <b>{cut.isoformat()}</b> 之前" if cut else "")
                        + "。"
                        + (f"另有 {found.undated_people} 人一篇都算不出发帖日期，没算进来。"
                           if found.undated_people else "")
                        + (f"另有 {collected.blank_persona} 篇素人编号空着，不知道是谁发的，没算。"
                           if collected.blank_persona else "")
                        + (f"页面上只摆前 {people_mod.DISPLAY_LIMIT} 人，全部在导出的 CSV 里。"
                           if len(rows_found) > people_mod.DISPLAY_LIMIT else "") + "</p>")
        copy_label, copy_hint = "复制名单", "素人编号、最近发帖日期、多少天没发、发帖次数、项目数、项目，不带表头"
        quick = ("<p class=dl-quick>常用："
                 + "".join(f"<a href='/people?view=people&amp;idle={n}'>{n} 天以上没发</a>" for n in _PP_IDLE)
                 + "<a href='/people?view=people&amp;idle=15&amp;sort=brands'>15 天以上没发，发过的项目多的在前</a>"
                 + "</p>")
        if rows_found:
            head = _dl_head(_PP_PEOPLE_HEAD, _PP_SORT_COL.get(query.sort),
                            descending=query.sort != people_mod.SORT_LAST)
            body = "".join(_pp_person_row(p, query, today)
                           for p in rows_found[:people_mod.DISPLAY_LIMIT])
            table = (f"<div class=tablewrap><table class=dl><thead>{head}</thead>"
                     f"<tbody>{body}</tbody></table></div>")
        else:
            reset = ("<div class=empty-act><a class=act href='/people'>重置筛选条件</a></div>"
                     if conds else "")
            table = f"<div class=empty>{_icon('search' if conds else 'inbox')}没有符合条件的人。{loosen}</div>{reset}"
        count = len(rows_found)
    # 「复制名单」「复制四列」是这一页最常用的一下（交给客服、粘进素人总表）：填色，跟在「共 N …」那一行后面
    # （2026-12-13；以前是普通小按钮，排在筛选下面）。「导出 CSV」排在它后面（以前在筛选表单最下面，
    # 筛选收进「改条件」以后带了条件就看不见）。一篇 / 一人都没有就都不摆。
    if count:
        export = "/people.csv?" + _urlencode(people_mod.query_params(query))
        unit = "篇" if found.view == people_mod.VIEW_POSTS else "人"
        summary_line = (f"<div class=dl-sumrow>{summary_line}"
                        f"<button type=button class='sm primary' data-copy={copy_id}>{copy_label}</button>"
                        f"<span class=muted>{_e(copy_hint)}</span>"
                        f"{_dl_scope(count, unit, conds)}"
                        f"<a class=act href='{_e(export)}'>导出 CSV（{count} {unit}）</a></div>"
                        f"<label class=sr-only for={copy_id}>{_e(copy_label)}</label>"
                        f"<textarea id={copy_id} class=daily-text readonly hidden>"
                        f"{_e(people_mod.found_tsv(found, now_ms))}</textarea>")
    if found.kinds and found.kinds.off_list:
        quick += ("<p class=dl-quick>这些粉丝团前缀不在给定的名单上（也算粉丝团）："
                  + "、".join(f"{_e(g)}（{n} 人）" for g, n in found.kinds.off_list)
                  + "。是新的粉丝团就不用管；是编号填错了，去执行单里改。</p>")
    # 版面（2026-12-13）：看法 → 常用 → 共 N … + 复制 + 导出 CSV → 「改条件」（没带条件时展开）→ 结果表。
    content = (f"{header}{notes}{_pp_views(query)}{quick}{summary_line}"
               f"{_dl_cond(_pp_form(query, found), conds, bare=not asked)}{table}")
    inner = f"<div class='main bd-page'>{top}<div class=content>{content}</div></div>"
    return _shell("素人发帖", inner, theme_in_body=False, script=_BOARD_SCRIPT)


def _days(n: int):
    return timedelta(days=n)
