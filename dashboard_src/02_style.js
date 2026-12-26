// Layout and palette from the approved proposal's product area (not its demo host).
const STYLE = `
  :host { display:block; min-width:0; }
  .shell {
    container: water-console / inline-size; padding:14px; border-radius:16px;
    border:1px solid var(--line);
    box-shadow:0 14px 35px rgba(20,40,55,.16);
    --bg:#F4F6FA; --card:#FFFFFF; --ink:#202735; --muted:#8591A6; --muted-line:#6b7a8d;
    --line:#DCE3EF; --panel:#EDF1F7; --panel-line:#E6EBF3;
    --accent:#00AEEF; --cyan-bg:#DDF6FD; --good:#086352; --good-bg:#D9F4ED;
    --high:#FF3038; --high-bg:#F4DCDD; --high-border:#FF7078; --low:#175a92;
    --neutral:#5F6E82; --neutral-bg:#EDF1F7; --wait:#b45309; --wait-bg:#fbeed9;
    background:var(--bg); color:var(--ink); font:14px/1.45 system-ui,'Microsoft JhengHei',sans-serif;
  }
  .shell[data-dark] {
    box-shadow:0 14px 35px rgba(0,0,0,.45);
    --bg:#17232e; --card:#243442; --ink:#e3eff9; --muted:#b5c7d8; --muted-line:#a3b7c9;
    --line:#496173; --panel:#233648; --panel-line:#39566e;
    --accent:#15638d; --cyan-bg:#25435c; --good:#b3efdc; --good-bg:#274c47;
    --high:#ffd1ca; --high-bg:#623635; --high-border:#8c4a4a; --low:#c3deff;
    --neutral:#d2e3f0; --neutral-bg:#354859; --wait:#ffe0aa; --wait-bg:#574127;
  }
  /* Threshold gauge bands: light derives straight from --high/--wait/--good; dark
     uses darker shades of the same hues so bands stay readable on the dark card. */
  .shell { --band-danger:var(--high); --band-hold:var(--wait); --band-safe:var(--good); --band-a:58%; --band-a2:64%; }
  .shell[data-dark] { --band-danger:#b3564e; --band-hold:#c2913c; --band-safe:#3e9668; --band-a:62%; --band-a2:68%; }
  *, *::before, *::after { box-sizing:border-box; }
  [hidden] { display:none !important; }
  .tank .tank-top { display:grid; grid-template-columns:auto minmax(0,1fr) auto; grid-template-rows:auto auto; gap:0 8px; align-items:center; }
  .tank-top .dropicon { grid-column:1; grid-row:1; }
  .tank-top .tank-title { grid-column:2; grid-row:1 / span 2; align-self:start; padding-top:3px; }
  .tank-top .auto-mode { grid-column:3; grid-row:1; justify-self:end; }
  .tank-top .diagnostics-toggle { grid-column:3; grid-row:2; justify-self:end; margin-top:-3px; }
  .tank-top .mode-switch { display:flex; align-items:center; justify-content:flex-end; gap:6px; min-width:64px; min-height:44px; padding:0 0 0 5px; font-size:11px; color:var(--muted-line); margin-left:auto; border:0; border-radius:0; background:transparent; box-shadow:none; white-space:nowrap; }
  .tank-top .mode-switch[aria-checked=true] { color:var(--good); }
  .tank-top .mode-switch[aria-busy=true] .switch-track,.tank-top .mode-switch:disabled { opacity:.6; }
  .tank-top .switch-track { width:30px; height:18px; border-radius:12px; background:var(--line); position:relative; flex:none; transition:background .15s ease; }
  .tank-top .switch-track::after { content:''; position:absolute; top:3px; left:3px; width:12px; height:12px; border-radius:50%; background:var(--muted-line); transition:transform .15s ease,background .15s ease; }
  .tank-top .mode-switch[aria-checked=true] .switch-track { background:#155f55; }
  .tank-top .mode-switch[aria-checked=true] .switch-track::after { transform:translateX(12px); background:#fff; }
  .shell[data-dark] .tank-top .mode-switch[aria-checked=true] .switch-track { background:#f4cf5a; }
  .shell[data-dark] .tank-top .mode-switch[aria-checked=true] .switch-track::after { background:#10171b; }
  @media (prefers-reduced-motion:reduce) { .tank-top .switch-track,.tank-top .switch-track::after { transition:none; } }
  h2,h3,p { margin:0; }
  h2 { font-size:16px; font-weight:750; }
  h3 { font-size:14.5px; font-weight:750; letter-spacing:-.005em; }
  button {
    font:inherit; color:var(--ink); min-width:0; min-height:40px; padding:5px 10px;
    background:var(--card); border:1px solid var(--line); border-radius:10px;
    font-weight:700; cursor:pointer;
  }
  button:not(:disabled):hover { border-color:var(--accent); }
  button:disabled { cursor:not-allowed; color:#8fa0b0; background:#F0F4F8; border:1px solid #E2E8EF; }
  :focus-visible { outline:2px solid var(--accent); outline-offset:2px; border-radius:4px; }
  .flex,.readout { display:flex; align-items:center; gap:8px; justify-content:space-between; flex-wrap:wrap; }
  .pagehead { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:4px 10px; margin-bottom:4px; }
  .pagehead .brand { font-size:10px; font-weight:800; letter-spacing:.18em; color:var(--cyan-deep); text-transform:uppercase; }
  .dim { color:var(--muted); font-size:12px; letter-spacing:0; }
  .pill { font-size:11px; line-height:1.3; font-weight:700; padding:3px 10px; border-radius:999px;
    background:var(--neutral-bg); color:var(--neutral); overflow-wrap:anywhere; white-space:nowrap; }
  .pill.good { background:var(--good-bg); color:var(--good); }
  .pill.high { background:var(--high-bg); color:var(--high); }
  .pill.wait { background:var(--wait-bg); color:var(--wait); }
  .notice { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:9px 12px; margin-bottom:10px; }
  .scale-hint { border-color:var(--warning-color,#b26a00); }
  .zones { display:grid; gap:18px; align-items:start; }
  .zone { display:block; min-width:0; }
  .zone-head { margin:2px 2px 10px; gap:10px; }
  .zone-head h2 { color:var(--ink); font-size:23px; line-height:1.2; font-weight:800; letter-spacing:-.01em; overflow-wrap:anywhere; }
  .zone-head .dim { color:var(--muted); margin-top:3px; }
  .tanks { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr)); gap:12px; }
  .tank {
    background:var(--card); border:1px solid var(--line); border-radius:15px; padding:13px 14px 14px; min-width:0;
    box-shadow:0 1px 3px rgba(20,40,55,.06),0 8px 24px rgba(20,40,55,.035);
  }
  .tank .flex { gap:9px; }
  .tank-title { min-width:0; }
  h2,h3,.diagnostics { overflow-wrap:anywhere; }
  .readout { justify-content:flex-start; flex-wrap:nowrap; gap:12px; margin:5px 0 10px; }
  .level {
    flex:1; display:block; min-width:0; text-align:start; padding:0;
    min-height:44px; border:0; border-radius:5px; background:transparent; cursor:pointer;
  }
  .level:hover .value { text-decoration:underline; }
  /* 方案 B glass cylinder: vessel keeps the shipped 70×88 (62×66) footprint.
     Layering: vclip (cylinder clip) > water (caustics/stripes pseudo-elements,
     bubbles, ripple = perspective surface with vortex/splash rings) < sheen
     reflection < rim < pour stream < threshold markers. The .ripple class
     keeps its name and animation contract (frontend tests key off it). */
  .vessel { --level:0%;
    position:relative; display:block; width:70px; height:88px; flex:none;
    border:1.6px solid #86a9af; border-radius:50%/9px;
    background:linear-gradient(180deg,#f8fcfc,#edf4f5);
    box-shadow:0 4px 10px rgba(30,60,70,.14),inset 0 1px 3px rgba(255,255,255,.65); }
  .vclip { position:absolute; inset:0; border-radius:inherit; overflow:hidden; z-index:1; }
  .water { --vt:#4abec6; --vm:#20a9b7; --vd:#0c768b;
    position:absolute; left:0; right:0; bottom:0;
    background:linear-gradient(180deg,var(--vt),var(--vm) 42%,var(--vd));
    transition:height .7s cubic-bezier(.2,.7,.25,1); }
  .water.full { --vt:#2bc793; --vm:#10ae7a; --vd:#087955; }
  .water.alert { --vt:#f8878a; --vm:#ee6166; --vd:#b53642; }
  .water::before { content:''; position:absolute; inset:0; mix-blend-mode:screen; opacity:.45;
    background:radial-gradient(circle 10px at 34% 42%,rgba(255,255,255,.34),transparent 66%),
               radial-gradient(circle 8px at 68% 66%,rgba(255,255,255,.26),transparent 66%),
               radial-gradient(circle 13px at 50% 88%,rgba(255,255,255,.2),transparent 66%);
    animation:caustic-drift 7s ease-in-out infinite alternate; }
  @keyframes caustic-drift { to { transform:translate(3px,-4px) scale(1.05); } }
  .water::after { content:''; position:absolute; inset:0; opacity:0; transition:opacity .3s;
    background:repeating-linear-gradient(180deg,transparent 0 9px,rgba(255,255,255,.15) 9px 12px); }
  .water.running::after { opacity:1; animation:flow-rise .75s linear infinite; }
  @keyframes flow-rise { to { background-position:0 -24px; } }
  .bub { position:absolute; left:26%; bottom:2%; width:3.6px; height:3.6px; border-radius:50%; opacity:0;
    background:radial-gradient(circle at 35% 35%,rgba(255,255,255,.95),rgba(255,255,255,.3) 65%,transparent 75%);
    animation:bub-rise 2.6s linear infinite; animation-play-state:paused; }
  .bub.b2 { left:60%; width:4.6px; height:4.6px; animation-duration:3.3s; animation-delay:-1.4s; }
  .water.running .bub { animation-play-state:running; }
  @keyframes bub-rise {
    0% { bottom:2%; transform:translateX(0); opacity:0; }
    12% { opacity:.9; }
    50% { transform:translateX(3px); }
    88% { opacity:.5; }
    100% { bottom:94%; transform:translateX(-2px); opacity:0; } }
  .ripple { position:absolute; left:0; right:0; top:-6px; height:12px; border-radius:50%; z-index:1;
    background:radial-gradient(ellipse at 50% 38%,#c9f4f1,var(--vt) 74%);
    box-shadow:inset 0 -2px 3px rgba(0,0,0,.22),0 1px 0 rgba(255,255,255,.45);
    animation:surface-sheen 3s ease-in-out infinite alternate;
    transition:opacity .3s; }
  .water.full .ripple { background:radial-gradient(ellipse at 50% 38%,#d9f9e8,var(--vt) 74%); }
  .water.alert .ripple { background:radial-gradient(ellipse at 50% 38%,#ffe3e2,var(--vt) 74%); }
  /* Shared-alarm trigger: the demanding member's vessel pulses red while this
     tank drives the group output (per-tank alarm bindings are exclusive). */
  .vessel.group-trigger { animation:group-trigger-pulse 1.2s ease-in-out infinite; }
  .vessel.group-trigger .water { --vt:#f8878a; --vm:#ee6166; --vd:#b53642; }
  .vessel.group-trigger .water .ripple { background:radial-gradient(ellipse at 50% 38%,#ffe3e2,var(--vt) 74%); }
  @keyframes group-trigger-pulse {
    0%,100% { box-shadow:0 4px 10px rgba(30,60,70,.14),inset 0 1px 3px rgba(255,255,255,.65),0 0 0 0 rgba(238,97,102,0); }
    50% { box-shadow:0 4px 10px rgba(30,60,70,.14),inset 0 1px 3px rgba(255,255,255,.65),0 0 16px 2px rgba(238,97,102,.75); } }
  @keyframes surface-sheen { to { transform:scaleX(1.02); filter:brightness(1.07); } }
  .vortex { position:absolute; left:50%; top:50%; width:38px; height:10px; margin:-5px 0 0 -19px; border-radius:50%;
    background:conic-gradient(from 0deg,rgba(255,255,255,0) 0 35deg,rgba(255,255,255,.6) 65deg,rgba(255,255,255,0) 110deg 175deg,rgba(255,255,255,.5) 205deg,rgba(255,255,255,0) 250deg 360deg);
    -webkit-mask:radial-gradient(ellipse 62% 62% at 50% 50%,#000 32%,transparent 78%);
    mask:radial-gradient(ellipse 62% 62% at 50% 50%,#000 32%,transparent 78%);
    animation:vortex-spin 1.15s linear infinite; opacity:0; transition:opacity .3s; }
  .water.running .vortex { opacity:1; }
  @keyframes vortex-spin { to { transform:rotate(360deg); } }
  .sr { position:absolute; left:50%; top:50%; width:9px; height:3.4px; margin:-1.7px 0 0 -4.5px; border-radius:50%;
    border:1.3px solid rgba(255,255,255,.9); opacity:0; }
  .water.running .sr { animation:sr-ping .9s ease-out infinite; }
  .water.running .sr.s2 { animation-delay:.45s; }
  @keyframes sr-ping { 0% { transform:scale(.4); opacity:.95; } 100% { transform:scale(2.6); opacity:0; } }
  .sheen { position:absolute; inset:0; border-radius:inherit; z-index:3; pointer-events:none;
    background:linear-gradient(90deg,rgba(255,255,255,.5) 2%,rgba(255,255,255,.06) 16%,transparent 40%,transparent 62%,rgba(255,255,255,.05) 84%,rgba(255,255,255,.42) 98%); }
  .sheen::after { content:''; position:absolute; top:9%; bottom:12%; left:11%; width:1.8px; border-radius:2px; background:rgba(255,255,255,.65); }
  /* Rim/surface stay inside the padding box: the native verifier asserts
     .vessel scrollWidth <= clientWidth + 1 (no horizontal overflow). */
  .rim { position:absolute; left:0; right:0; top:-6.5px; height:14px; border-radius:50%; z-index:4; pointer-events:none;
    border:1.6px solid #86a9af;
    background:linear-gradient(180deg,rgba(255,255,255,.62),rgba(255,255,255,.1) 55%,rgba(140,180,188,.22));
    transition:box-shadow .3s,border-color .3s; }
  .vessel.running .rim { border-color:#5fc8ec; box-shadow:0 0 9px rgba(0,174,239,.65); }
  .stream { position:absolute; top:5px; left:50%; margin-left:-1.7px; width:3.4px; z-index:5; overflow:hidden;
    border-radius:0 0 2px 2px; opacity:0; transition:opacity .25s;
    background:linear-gradient(180deg,#bfeefc,#39b6e8);
    height:calc(100% - var(--level) + 3px); max-height:calc(100% - 6px); }
  .vessel.running .stream { opacity:.95; }
  .stream::after { content:''; position:absolute; inset:0;
    background:repeating-linear-gradient(180deg,transparent 0 3px,rgba(255,255,255,.75) 3px 5px,transparent 5px 8px);
    animation:stream-flow .4s linear infinite; }
  @keyframes stream-flow { to { background-position:0 8px; } }
  /* An empty vessel must not show a floating surface ellipse. */
  .vessel.dry .ripple { opacity:0; }
  .vessel {
    --tick-start:6px; --stem-x:13px;
    --low-tick:clamp(1px, var(--low-mark), 100% - 1px);
    --high-tick:clamp(1px, var(--high-mark), 100% - 1px);
    --low-badge:clamp(9px, var(--low-mark), 100% - 9px);
    --high-badge-min:9px;
  }
  .vessel[data-both-markers] {
    --low-badge:clamp(9px, min(var(--low-mark), (var(--low-mark) + var(--high-mark)) / 2 - 9px), 100% - 27px);
    --high-badge-min:calc(var(--low-badge) + 18px);
  }
  .vessel .low { --ink:#a32938; --tick:var(--low-tick); --badge:var(--low-badge); }
  .vessel .high { --ink:#086352; --tick:var(--high-tick); --badge:clamp(var(--high-badge-min), var(--high-mark), 100% - 9px); }
  .vessel-marker { position:absolute; left:var(--tick-start); width:calc(var(--stem-x) - var(--tick-start) + 1px);
    height:2px; z-index:6; color:var(--ink); border-top:2px solid; bottom:calc(var(--tick) - 1px); pointer-events:none; }
  .marker-connector { position:absolute; inset:0; z-index:6; pointer-events:none; }
  .marker-connector::before,.marker-connector::after { content:''; position:absolute; left:var(--stem-x); background:var(--ink); }
  .marker-connector::before { width:1px; bottom:min(var(--tick), var(--badge));
    height:calc(max(var(--tick), var(--badge)) - min(var(--tick), var(--badge)) + 1px); }
  .marker-connector::after { right:50%; height:1px; bottom:var(--badge); }
  .marker-label { position:absolute; left:50%; z-index:7; transform:translate(-50%,50%);
    font:700 11px/16px system-ui,sans-serif; font-variant-numeric:tabular-nums; color:white; padding:0 4px;
    border-radius:4px; white-space:nowrap; max-width:100%; box-sizing:border-box;
    bottom:var(--badge); background:var(--ink); }
  /* Longer values need room for wide fallback glyphs in the 58px mobile track.
     Keep the 16px line box so badge and connector placement stay calibrated. */
  .marker-label[data-value-length="6"] { font-size:10px; }
  .marker-label[data-value-length="7"] { font-size:9px; }
  .vessel.alert { border-color:var(--high-border); animation:vessel-throb 1.35s ease-in-out infinite; }
  @keyframes vessel-throb { 0%,100% { box-shadow:0 0 0 0 rgba(255,48,56,0); } 50% { box-shadow:0 0 0 1px rgba(255,48,56,.55),0 0 14px rgba(255,48,56,.35); } }
  .tank.refilling .dropicon { animation:drop-pulse 1.6s ease-in-out infinite, rise-flash .9s ease-out 1; }
  @keyframes drop-pulse { 0%,100% { transform:scale(1); opacity:1; } 50% { transform:scale(.88); opacity:.8; } }
  @keyframes rise-flash { 0% { box-shadow:0 0 0 0 rgba(8,180,238,.55); } 100% { box-shadow:0 0 0 12px rgba(8,180,238,0); } }
  /* Running-state selectors are listed explicitly on purpose: .water.running::after
     and .water.running .sr outrank the plain .water::after / .sr forms, so without
     them the flow stripes and splash rings survive reduced-motion during refill. */
  @media (prefers-reduced-motion: reduce) { .water, .ripple, .water::before, .water::after, .water.running::after, .water.running .sr, .bub, .vortex, .sr, .stream, .stream::after, .rim, .sheen, .vessel.alert, .tank.refilling .dropicon { animation:none; transition:none; } }
  .reading { min-width:0; font-size:29px; font-weight:800; letter-spacing:-.045em; line-height:1.05; }
  .value { overflow-wrap:anywhere; }
  .reading small { font-size:12.5px; letter-spacing:0; font-weight:700; color:var(--muted); margin-left:3px; }
  .relation { display:block; font-weight:600; letter-spacing:0; margin-top:5px; overflow-wrap:anywhere; font-size:12px; color:#5F6E82; }
  .relation[data-tone="alarm"] { color:var(--high); font-weight:800; }
  .relation[data-tone="limit"] { color:var(--low); }
  .relation[data-tone="unknown"] { color:var(--wait); }
  .tank[data-low-level-active], .tank[data-high-level-active] { border-color:var(--high-border);
    box-shadow:0 0 0 1px rgba(255,112,120,.35),0 10px 28px rgba(20,40,55,.05); }
  .dropicon { width:34px; height:34px; border-radius:50%; display:grid; place-items:center; flex:none;
    background:var(--cyan-bg); color:#08B4EE; }
  .dropicon svg { width:17px; height:21px; }
  .dropicon svg path { stroke:#202735; stroke-width:1.4; stroke-linejoin:round; fill:#08B4EE; }
  .global-pill { font-size:.82rem; font-weight:750; padding:5px 12px; border-radius:999px; white-space:nowrap;
    background:var(--good-bg); color:var(--good); margin-left:auto; }
  .global-pill[data-state="alarm"] { background:var(--high-bg); color:var(--high); }
  .tank-alarm-group { display:grid; gap:6px; min-width:0; overflow-wrap:anywhere; }
  .tank-alarm-group p { margin:0; }
  .tank-alarm-group { font-size:.8rem; }
  .global-pill[data-state="running"] { background:var(--cyan-bg); color:#0097d8; }
  .zone-thresholds { margin:0 2px 10px; border:1px solid var(--line); border-radius:12px; background:#FAFCFE; overflow:hidden; }
  .zone-thresholds > summary { display:flex; align-items:center; gap:8px; flex-wrap:wrap; list-style:none; cursor:pointer; padding:9px 12px; user-select:none; }
  .zone-thresholds > summary::-webkit-details-marker { display:none; }
  .zone-thresholds > summary:focus-visible { outline:2px solid var(--accent); outline-offset:2px; border-radius:12px; }
  .zone-thresholds > summary .summary-label { font-size:10.5px; font-weight:750; letter-spacing:.06em; color:#8a94a6; text-transform:uppercase; }
  .chip { font-size:11.5px; font-weight:650; color:#3c4a5c; background:var(--panel); border:1px solid var(--panel-border); border-radius:999px; padding:3px 11px; white-space:nowrap; }
  .chip .chip-k { color:#6b7a8d; font-weight:650; margin-right:5px; }
  .zone-thresholds > summary .caret { margin-left:auto; transition:transform .18s ease; color:var(--muted); flex:none; }
  .zone-thresholds[open] > summary .caret { transform:rotate(180deg); }
  .zone-thresholds-panel { padding:4px 12px 13px; border-top:1px solid var(--panel-border); }
  .zone-thresholds-sliders { display:grid; gap:2px; }
  .zone-thresholds-row { display:grid; grid-template-columns:86px minmax(0,1fr) 74px; align-items:center; gap:10px; margin:8px 0; }
  .zone-thresholds-row.clearable { grid-template-columns:86px minmax(0,1fr) 55px auto; }
  .zone-alarm-enable { display:flex; align-items:center; gap:6px; min-height:32px; }
  .zone-thresholds-row label { font-size:12px; color:var(--muted-line); font-weight:650; white-space:nowrap; }
  .zone-thresholds-row input[type=range] { padding:0; min-height:30px; accent-color:var(--accent); width:100%; border:0; background:transparent; cursor:pointer; }
  .zone-thresholds-row input[type=number] { width:100%; min-width:0; padding:5px 8px; border:1px solid var(--line); border-radius:8px; background:#fff; color:inherit; font:inherit; }
  .zone-thresholds-row input[type=number]:disabled { background:#f2f5f8; color:var(--muted); cursor:default; }
  .zone-thresholds-row output { font-size:13px; font-weight:750; color:var(--ink); font-variant-numeric:tabular-nums; text-align:right; overflow-wrap:anywhere; }
  .zone-thresholds-help { font-size:11px; color:var(--muted); margin:6px 2px 0; line-height:1.5; }
  .zone-thresholds-actions { display:flex; align-items:center; justify-content:flex-end; gap:8px; margin-top:11px; flex-wrap:wrap; }
  .zone-thresholds-notice { font-size:11px; color:var(--muted); margin-right:auto; line-height:1.4; }
  .zone-thresholds-actions button, .zone-thresholds-row button { min-height:32px; font-size:12px; font-weight:700; padding:5px 13px; border-radius:8px; border:1px solid var(--line); background:#fff; cursor:pointer; color:var(--ink); }
  .zone-thresholds-row button { padding-inline:6px; }
  .zone-thresholds-actions button.save { background:var(--accent); border-color:var(--accent); color:#fff; }
  .zone-thresholds-actions button:disabled, .zone-thresholds-row button:disabled { opacity:.5; cursor:not-allowed; }
  /* Threshold gauges (port of the approved fan/shade gauge component, restyled
     against the existing palette; grips are div role=slider, never buttons). */
  .tg-group { margin:10px 0 4px; }
  .tg-group h3 { display:flex; align-items:center; gap:6px; font-size:13px; margin:0 0 2px; color:var(--ink); }
  .dirty-pill { font-size:10px; font-weight:700; color:var(--accent); border:1px solid var(--accent); border-radius:999px; padding:0 7px; }
  .shell[data-dark] .dirty-pill { color:#7fd4f7; border-color:#7fd4f7; }
  .gauge-wrap { position:relative; height:56px; margin:6px 2px 2px; user-select:none; -webkit-user-select:none; touch-action:none; }
  .gauge { position:absolute; left:0; right:0; top:24px; height:10px; border-radius:5px; box-shadow:inset 0 1px 2px rgba(0,0,0,.25); background:color-mix(in srgb, var(--ink) 8%, transparent); }
  .gchip { position:absolute; top:0; transform:translateX(var(--chip-shift,-50%)); font-size:11px; font-weight:700; white-space:nowrap; padding:1px 8px; border-radius:999px; background:var(--card); box-shadow:0 1px 3px rgba(0,0,0,.25); pointer-events:none; z-index:4; border:1px solid var(--panel-line); transition:transform .18s cubic-bezier(.34,1.5,.64,1),box-shadow .18s; font-variant-numeric:tabular-nums; color:var(--band-danger); }
  .gchip.off,.gchip.unset { color:var(--muted); }
  .gchip.live { transform:translateX(var(--chip-shift,-50%)) scale(1.18); font-weight:800; box-shadow:0 3px 12px color-mix(in srgb, var(--band-danger) 45%, transparent); }
  .grip { position:absolute; top:7px; width:28px; height:44px; margin-left:-14px; z-index:3; touch-action:none; background:transparent; border:0; box-shadow:none; padding:0; }
  .grip:before { content:""; position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); width:8px; height:32px; border-radius:4px; border:1.5px solid #fff; box-shadow:0 1px 4px rgba(0,0,0,.45); background:var(--band-danger); }
  .grip:after { content:""; position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); width:2px; height:12px; border-radius:1px; background:rgba(255,255,255,.85); pointer-events:none; }
  .grip.draggable { cursor:grab; }
  .grip.draggable:active { cursor:grabbing; }
  .grip.draggable:active:before { filter:brightness(1.12); }
  .grip:focus-visible:before { outline:2px solid var(--accent); outline-offset:2px; }
  .grip.off:before,.grip.unset:before { background:var(--neutral); opacity:.55; }
  .grip.off:after,.grip.unset:after { opacity:.5; }
  .g-edge { position:absolute; top:40px; left:0; font-size:10px; color:var(--muted); font-variant-numeric:tabular-nums; }
  .g-edge.max { left:auto; right:0; }
  .zone-legend { font-size:11px; color:var(--muted); margin:2px 2px 0; line-height:1.9; }
  .zone-legend i { display:inline-block; width:9px; height:9px; border-radius:3px; margin:0 4px 0 10px; vertical-align:-1px; }
  .zone-legend i:first-of-type { margin-left:0; }
  .zone-legend i.zr { background:var(--band-danger); }
  .zone-legend i.za { background:var(--band-hold); }
  .zone-legend i.zg { background:var(--band-safe); }
  .alarm-sides { display:flex; gap:10px; flex-wrap:wrap; margin:6px 2px 0; }
  .alarm-side { display:flex; align-items:center; gap:6px; border:1px solid var(--line); border-radius:8px; padding:4px 8px; background:var(--panel); }
  .alarm-side .zone-alarm-enable { min-height:26px; font-size:12px; color:var(--muted-line); cursor:pointer; }
  .alarm-side button { min-height:26px; font-size:11.5px; font-weight:700; padding:2px 8px; border-radius:6px; border:1px solid var(--line); background:var(--card); color:var(--ink); cursor:pointer; }
  .alarm-side button:disabled { opacity:.5; cursor:not-allowed; }
  .commands { display:grid; }
  .action-slot { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
  .action-slot .btn-start,.action-slot .btn-stop { display:inline-flex; align-items:center; justify-content:center; gap:6px; white-space:nowrap; }
  .action-slot .action-icon { width:16px; height:16px; flex:0 0 16px; vertical-align:middle; }
  .diagnostics .manual-status-row { display:flex; align-items:center; gap:6px 10px; flex-wrap:wrap; }
  .diagnostics .manual-status-row .btn-reset { width:auto; min-height:32px; padding:3px 9px; }
  .manual-pending,.manual-fault,.manual-message { grid-column:1 / -1; margin-top:6px; }
  .btn-start { background:linear-gradient(180deg,#00AEEF,#0097d8); color:#fff; border:1px solid #00AEEF;
    box-shadow:0 1px 2px rgba(0,140,190,.35); font-weight:750; }
  .btn-stop { background:#FCF4F4; color:#FF969C; border:1px solid #FFC5C9; }
  .btn-reset { background:#ffffff; color:#9297A1; border:1px solid #EDF0F5; box-shadow:inset 0 0 0 1px #eceff4; }
  .commands .btn-start:disabled { background:#dfe6ee; color:#9aa7b6; border-color:#d5dde6; box-shadow:none; }
  .commands .btn-stop:disabled { background:#f7f2f2; color:#cdbfc0; border-color:#eee3e3; }
  .commands .btn-stop-alarm { min-height:34px; background:#FCF4F4; color:#E0757B; border:1px solid #FFC5C9; font-weight:700; }
  .commands .btn-stop-alarm:disabled { background:#f7f2f2; color:#cdbfc0; border-color:#eee3e3; }
  .manual-status-row .btn-reset:disabled { color:#c2c9d2; background:#fbfbfc; box-shadow:none; border-color:#ecedf2; }
  .diagnostics-toggle { min-height:0; border:0; background:transparent; padding:2px 9px; font-size:11px; font-weight:650;
    color:#667085; background:var(--neutral-bg); border-radius:999px; }
  .diagnostics-toggle::after { content:'▾' / ''; margin-inline-start:4px; }
  .diagnostics-toggle[aria-expanded=true]::after { content:'▴' / ''; }
  .diagnostics-toggle:hover { text-decoration:underline; }
  .diagnostics { display:grid; gap:4px; margin-top:8px; font-size:12px; border-top:1px dashed var(--panel-line); padding-top:8px; }
  .diagnostics button { width:100%; text-align:start; padding:4px 6px; min-height:0; border-radius:7px; border:1px solid var(--line); font-size:.86em; font-weight:600; }
  .manual-fault,.range-warning { color:var(--high); font-weight:700; }
  .manual-message:empty,.manual-fault:empty,.manual-pending:empty { display:none; }

  /* Dense mode: compact, high-scannability layout (card-local, never touches config). */
  .shell[data-mode="dense"] { padding:11px 11px 13px; border-radius:14px; }
  .shell[data-mode="dense"] .zones { gap:13px; }
  .shell[data-mode="dense"] .tanks { grid-template-columns:1fr; gap:7px; }
  .shell[data-mode="dense"] .tank { border-radius:12px; padding:10px 11px; box-shadow:none; }
  .shell[data-mode="dense"] .tank .flex { gap:6px; }
  .shell[data-mode="dense"] .level { min-height:0; }
  .shell[data-mode="dense"] .vessel { display:none; }
  .shell[data-mode="dense"] .reading { font-size:18px; }
  .shell[data-mode="dense"] .readout { margin:3px 0 6px; gap:8px; }
  .shell[data-mode="dense"] .relation { font-size:.72rem; margin-top:3px; }
  .shell[data-mode="dense"] .zone-thresholds { margin-bottom:6px; }
  .shell[data-mode="dense"] .action-slot { gap:5px; }
  .shell[data-mode="dense"] .commands button { min-height:32px; font-size:.72rem; }
  .shell[data-mode="dense"] .dropicon { display:none; }
  .shell[data-mode="dense"] .pill { font-size:.68rem; padding:2px 9px; }
  .shell[data-mode="dense"] .global-pill { font-size:.68rem; padding:2px 9px; }
  .shell[data-mode="dense"] .zone-head { margin:1px 2px 7px; }
  .shell[data-mode="dense"] .zone-head h2 { font-size:17px; }
  .shell[data-mode="dense"] .zone-head .dim { font-size:11px; }
  .shell[data-mode="dense"] .diagnostics { margin-top:5px; padding-top:5px; }

  @container water-console (max-width:370px) {
    .zone-head h2 { font-size:17px; }
  }
  @container water-console (max-width:480px) {
    button { font-size:13px; }
    .vessel { width:62px; height:66px; }
    .rim { top:-6px; height:12px; }
    .ripple { top:-5px; height:10px; }
    .vortex { width:32px; height:9px; margin:-4.5px 0 0 -16px; }
    .sr { width:8px; height:3px; margin:-1.5px 0 0 -4px; }
    .marker-label { padding-inline:2px; }
    .reading { font-size:22px; }
    .zone-thresholds-panel { padding:3px 10px 11px; }
    .tank .pill { font-size:10px; }
    .tank h3 { font-size:13px; }
    .tank .flex { justify-content:flex-start; }
  }
`;

