const TAG = "uninus-water-dashboard";
const DOMAIN = "uninus_water_control";
const ATTRIBUTE = "uninus_water_dashboard";
const MANUAL = "uninus_water_manual";
const AUTO = "uninus_water_auto";
const PREVIEW = "uninus_water_thresholds";
const PREVIEW_KEYS = ["version", "zone_id", "tank_id", "kind"];

const PREVIEW_TYPES = new Map([
  ["refill_preview", { domain: /^sensor\.[a-z0-9_]+$/,
    states: ["refill_threshold", "between_thresholds", "stop_threshold", "unavailable"] }],
  ["low_level_alarm", { domain: /^binary_sensor\.[a-z0-9_]+$/,
    states: ["on", "off", "unavailable"] }],
]);
PREVIEW_TYPES.set("high_level_alarm", PREVIEW_TYPES.get("low_level_alarm"));
const ROLES = ["refill", "alarm"];
const MAX_RUNTIME_SECONDS = { refill: 10800, alarm: 21600 };
const ACTIONS = ["start", "stop", "reset"];
const PHASES = ["idle", "starting", "running", "stopping", "fault", "unknown"];
const FEEDBACK = ["on", "off", "unknown"];
const OPTIONS_PATH = "/config/integrations/integration/uninus_water_control";
const OUTPUT = { refill: "補水輸出", alarm: "告警輸出" };
const ACTION_LABEL = { start: "開始", stop: "停止", reset: "解除故障鎖定" };
const ALARM_RESET_LABEL = "清除警報故障";
const PHASE_LABEL = { idle: "待命", starting: "啟動中", running: "運轉中", stopping: "停止中", fault: "故障", unknown: "回報中斷" };
const REPORT = { on: "開", off: "關", unknown: "未知" };
const FAULT_TEXT = {
  restart_required: "請重新啟動 Home Assistant 以恢復控制",
  output_binding_changed: "輸出綁定已變更", source_invalid: "水位來源無效",
  output_unknown: "輸出回報未知", unexpected_off: "非預期關閉", unexpected_on: "非預期開啟",
  on_unconfirmed: "未確認開啟", off_unconfirmed: "未確認關閉", runtime_limit: "已達運轉上限",
  command_failed: "輸出請求失敗", command_interrupted: "輸出請求中斷", start_guard_changed: "啟動條件已變更",
};
const REFILL_LABEL = {
  refill_threshold: "↓ 達補水低門檻", between_thresholds: "水位在補水門檻內", stop_threshold: "↑ 達補水高門檻",
  unavailable: "補水預覽無法取得",
};
const chipRefillText = ([low, high]) => `${low} – ${high} m`;
// Card-side ceiling for refill AND alarm thresholds (user decision: upper limit 3 m).
// Backend number entities keep their own 0-5.0 range; out-of-range saved values are
// represented clamped at the scale edge while chips show the exact model value.
const REFILL_MAX_M = 3;
const MAX_DELAY_SECONDS = 2147483647;
// Legacy wide-range delay slots were inert; only in-range whole values show.
const clampDelay = (value) => Number.isInteger(value) && value >= 0 && value <= MAX_DELAY_SECONDS ? value : 0;
const REFILL_MARKERS = [
  { kind: "low", key: "show_refill_low_marker", caption: "低補水", label: "顯示補水低門檻" },
  { kind: "high", key: "show_refill_high_marker", caption: "高補水", label: "顯示補水高門檻" },
];
const refillValueText = (value) => {
  const twoDecimals = value.toFixed(2);
  return `${Number(twoDecimals) === value ? twoDecimals : value} m`;
};
function refillRangeMax(cap) {
  // Chromium serializes native range values to 15 significant digits. Truncate
  // only the UI endpoint so rounding cannot make it exceed the physical cap.
  const [mantissa, exponent] = cap.toExponential().split("e");
  return Number(`${mantissa.slice(0, 16)}e${exponent}`);
}
const ALARM_FIELDS = [
  { level: "alarm_lower_m", flag: "low_alarm_enabled", direction: "低", sign: "<" },
  { level: "high_alarm_upper_m", flag: "high_alarm_enabled", direction: "高", sign: ">" },
];
const alarmPatchFields = ({ alarm, high_alarm, low_alarm_enabled, high_alarm_enabled }) => ({
  alarm_lower_m: alarm?.[0] ?? null,
  high_alarm_upper_m: high_alarm?.[0] ?? null,
  alarm_delay_seconds: clampDelay(alarm?.[1] ?? high_alarm?.[1]),
  low_alarm_enabled: low_alarm_enabled ?? !!alarm,
  high_alarm_enabled: high_alarm_enabled ?? !!high_alarm,
});
const alarmPreviewLabel = (direction, state, rule) => `${direction}液位告警${state === "on" ? "中" : state === "off" ? "未觸發" :
  state === "unavailable" || rule ? "預覽無法取得" : "未設定"}`;
const scaleText = (max) => `水位量程：0–${max} m`;
const NO_SCALE = "未設定水位量程";
const UNAVAILABLE = "液位讀值不可用";


// 操作履歷（路線圖項目 4 v2）：history_get 軌跡的顯示標籤與篩選分類。
const OPERATION_LABEL = {
  manual_start: "手動開始", manual_stop: "手動停止",
  auto_arm: "自動開啟", auto_disarm: "自動關閉",
  engine_start: "引擎啟動", engine_stop: "引擎停止",
  fault: "故障", fault_cleared: "故障解除",
  source_unavailable: "來源失效", source_recovered: "來源恢復",
};
const OPERATION_CATEGORY = {
  manual_start: "manual", manual_stop: "manual",
  auto_arm: "auto", auto_disarm: "auto", engine_start: "auto", engine_stop: "auto",
  fault: "fault", fault_cleared: "fault",
  source_unavailable: "source", source_recovered: "source",
};
const HISTORY_FILTERS = [["all", "全部"], ["manual", "手動"], ["auto", "自動"], ["fault", "故障"], ["source", "來源"]];
const RESULT_LABEL = { ok: "成功", error: "失敗" };
// 記錄的 reason 可能是故障碼（FAULT_TEXT）或 WS 錯誤碼。
const HISTORY_REASON = { auto_not_configured: "自動輸出未設定", ...FAULT_TEXT };
const HISTORY_LIMIT = 50;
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

function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function element(tag, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  return node;
}

function displayFrom(entity, state) {
  if (state.entity_id !== entity) return {};
  const wire = state.attributes?.uninus_water_display;
  const high = state.attributes?.uninus_water_high_alarm;
  const flags = state.attributes?.uninus_water_alarm_enabled;
  const enabled = Object.fromEntries(ALARM_FIELDS.flatMap(({ flag }) =>
    typeof flags?.[flag] === "boolean" ? [[flag, flags[flag]]] : []));
  const highAlarm = high && typeof high === "object" && !Array.isArray(high) && high.version === 1 &&
    Object.keys(high).length === 2 && Object.hasOwn(high, "version") && Object.hasOwn(high, "high_alarm") &&
    validReadPair("high_alarm", high.high_alarm) ? high.high_alarm ?? undefined : undefined;
  if (!wire || typeof wire !== "object" || Array.isArray(wire) || wire.version !== 1 ||
      Object.keys(wire).some((key) => !["version", "scale_max_m", "refill", "alarm"].includes(key))) return { highAlarm, ...enabled };
  return {
    scale: Number.isFinite(wire.scale_max_m) && wire.scale_max_m > 0 ? wire.scale_max_m : undefined,
    refill: validReadPair("refill", wire.refill) ? wire.refill ?? undefined : undefined,
    alarm: validReadPair("alarm", wire.alarm) ? wire.alarm ?? undefined : undefined,
    highAlarm,
    ...enabled,
  };
}


// Home Assistant DistanceConverter units, expressed as exact decimal factors.
const METRE_FACTORS = new Map([
  ["m", [1n, 0]], ["cm", [1n, -2]], ["mm", [1n, -3]], ["km", [1n, 3]],
  ["in", [254n, -4]], ["ft", [3048n, -4]], ["yd", [9144n, -4]],
  ["mi", [1609344n, -3]], ["nmi", [1852n, 0]],
]);

function metreSample(raw, [factor, shift]) {
  const [mantissa, power = "0"] = raw.toLowerCase().split("e");
  const negative = mantissa.startsWith("-");
  const unsigned = mantissa.replace(/^[+-]/, "");
  const fraction = unsigned.split(".")[1]?.length ?? 0;
  let digits = (BigInt(unsigned.replace(".", "")) * factor).toString();
  if (digits === "0") return negative ? "-0" : "0";
  let exponent = Number(power) - fraction + shift;
  const trimmed = digits.replace(/0+$/, "");
  exponent += digits.length - trimmed.length;
  digits = trimmed;
  const point = digits.length + exponent;
  // Avoid expanding extreme exponents into unbounded DOM text.
  const sample = point > 21 || point <= -6 ? `${digits[0]}${digits.length > 1 ? `.${digits.slice(1)}` : ""}e${point - 1}` :
    point <= 0 ? `0.${"0".repeat(-point)}${digits}` : point >= digits.length ? `${digits}${"0".repeat(point - digits.length)}` :
      `${digits.slice(0, point)}.${digits.slice(point)}`;
  return negative ? `-${sample}` : sample;
}

function depthFrom(state) {
  const raw = state.state;
  const unit = state.attributes?.unit_of_measurement;
  if (!METRE_FACTORS.has(unit) || typeof raw !== "string" ||
      !/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw) || !Number.isFinite(Number(raw))) return undefined;
  const sample = unit === "m" ? raw : metreSample(raw, METRE_FACTORS.get(unit));
  const value = Number(sample);
  if (!Number.isFinite(value)) return undefined;
  // Do not round away a converted decimal sample across a policy boundary.
  const shortDepth = /^[+-]?\d+(?:\.\d{1,2})?$/.test(sample) && Math.abs(value) < 1e21;
  return { shown: shortDepth ? value.toFixed(2) : sample, value };
}

function updateGauge(slot, depth, display, running, config) {
  const max = display?.scale;
  const measurable = max !== undefined && !!depth;
  slot.vessel.hidden = !measurable;
  text(slot.range, max === undefined ? NO_SCALE : scaleText(max));
  const outside = measurable && (depth.value < 0 || depth.value > max);
  slot.rangeMessage.hidden = !outside;
  text(slot.rangeMessage, outside ? "超出顯示量程" : "");
  const refill = display?.refill;
  const descriptions = [];
  for (const [index, { kind, key, caption, line, connector, label }] of slot.markers.entries()) {
    const value = refill?.[index];
    const shown = measurable && config[key] !== false && value !== undefined && value >= 0 && value <= max;
    line.hidden = connector.hidden = label.hidden = !shown;
    if (shown) {
      // Only the badge is displaced to avoid overlap; the line stays calibrated.
      slot.vessel.style.setProperty(`--${kind}-mark`, `${value / max * 100}%`);
      const fixed = value.toFixed(2);
      // Keep even legacy large bounds legible in the narrow gauge; the title
      // and meter description still report the exact value in metres.
      const badge = value < 1e21 && fixed.length <= 6 ? fixed : value.toExponential(1).replace("e+", "e");
      label.dataset.valueLength = badge.length;
      text(label, `${kind === "low" ? "下" : "上"} ${badge}`);
      label.title = `${caption} ${value} m`;
      descriptions.push(label.title);
    }
  }
  slot.vessel.toggleAttribute("data-both-markers", descriptions.length === 2);
  if (descriptions.length) slot.vessel.setAttribute("aria-description", descriptions.join("，"));
  else slot.vessel.removeAttribute("aria-description");
  // Color: full >= refill high, alert < refill low, else normal (cyan).
  const value = measurable ? depth.value : undefined;
  const full = measurable && refill && value >= refill[1];
  const alert = measurable && refill && value < refill[0];
  slot.water.classList.toggle("full", full);
  slot.water.classList.toggle("alert", alert);
  slot.water.classList.toggle("running", running && !alert);
  slot.vessel.classList.toggle("alert", alert);
  slot.vessel.classList.toggle("running", running && !alert);
  slot.host.classList.toggle("refilling", running);
  if (measurable) {
    const value = Math.min(max, Math.max(0, depth.value));
    slot.vessel.setAttribute("aria-valuemax", max);
    slot.vessel.setAttribute("aria-valuenow", value);
    slot.vessel.setAttribute("aria-label", scaleText(max));
    slot.vessel.style.setProperty("--level", `${value / max * 100}%`);
    slot.water.style.height = `${value / max * 100}%`;
    // A near-empty vessel hides the floating surface ellipse (.vessel.dry).
    slot.vessel.classList.toggle("dry", value <= 0.01);
  }
}

function relationText(depth, display, refill, alarm) {
  if (!depth) return UNAVAILABLE;
  // A threshold comparison is not an enabled alarm or a physical output report.
  if (display.alarm && display.low_alarm_enabled !== false && depth.value <= display.alarm[0]) {
    return depth.value < display.alarm[0] ? "↓ 低於告警門檻" : "達告警低門檻（未觸發）";
  }
  if (display.refill && refill === "stop_threshold" && depth.value > display.refill[1]) return "↑ 高於補水門檻";
  if (display.refill && refill === "refill_threshold" && depth.value < display.refill[0]) return "↓ 低於補水門檻";
  if (refill && refill !== "unavailable") return REFILL_LABEL[refill];
  if (alarm === "on") return "低液位告警中";
  return display.refill || refill ? REFILL_LABEL.unavailable : "補水門檻未設定";
}

function validStatus(state, status) {
  return state === status.phase && PHASES.includes(status.phase) &&
    ["on", "off"].includes(status.requested) && FEEDBACK.includes(status.actual) &&
    typeof status.pending_on === "boolean" && typeof status.pending_off === "boolean" &&
    (status.fault === null || (typeof status.fault === "string" && /^[a-z_]{1,48}$/.test(status.fault))) &&
    Number.isInteger(status.max_runtime_seconds) && status.max_runtime_seconds >= 1 &&
    status.max_runtime_seconds <= MAX_RUNTIME_SECONDS[status.role] && typeof status.can_start === "boolean";
}

function manualFrom(states) {
  const byTank = new Map();
  for (const [id, state] of Object.entries(states)) {
    const m = state?.attributes?.[MANUAL];
    if (!validInventoryId(m?.tank_id) ||
        !ROLES.includes(m.role) || !(m.action === "status" || ACTIONS.includes(m.action))) continue;
    if (!byTank.has(m.tank_id)) byTank.set(m.tank_id, new Map());
    const roles = byTank.get(m.tank_id);
    if (!roles.has(m.role)) roles.set(m.role, new Map());
    const actions = roles.get(m.role);
    // A malformed claimant of the same slot is still a collision, not authority.
    if (actions.has(m.action)) {
      actions.set(m.action, null);
      continue;
    }
    const domain = m.action === "status" ? /^sensor\.[a-z0-9_]+$/ : /^button\.[a-z0-9_]+$/;
    const identity = m.version === 1 && id === state.entity_id && domain.test(id);
    if (m.action === "status") {
      const status = validStatus(state.state, m) ? m : null;
      actions.set(m.action, identity && (status || state.state === "unavailable") ? { id, status } : null);
    } else {
      const available = state.state === "unknown" || (typeof state.state === "string" &&
        /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(state.state) &&
        Number.isFinite(Date.parse(state.state)));
      actions.set(m.action, identity && available ? id : null);
    }
  }
  return byTank;
}

// Zone-entry installs carry ULID entry/subentry IDs; legacy installs carry
// 32-hex. Both are stable registry identities for zone/tank slots.
const INVENTORY_ID = /^(?:[0-9a-f]{32}|[0-9A-HJKMNP-TV-Z]{26})$/;

function validInventoryId(id) {
  return typeof id === "string" && INVENTORY_ID.test(id);
}

// One card shows one zone entry on a multi-entry install: the zone entry's
// zone ID IS its entry ID, so the configured entry_id scopes every list.
function scopedZones(states, config) {
  const zones = zonesFrom(states);
  return config?.entry_id ? zones.filter((zone) => zone.id === config.entry_id) : zones;
}

const previewKey = (zone, tank) => `${zone}:${tank}`;

function previewsFrom(states) {
  const bySlot = new Map();
  for (const [id, state] of Object.entries(states)) {
    const wire = state?.attributes?.[PREVIEW];
    if (!wire || typeof wire !== "object" || Array.isArray(wire)) continue;
    const { zone_id, tank_id, kind } = wire;
    const type = PREVIEW_TYPES.get(kind);
    if (!type || !validInventoryId(zone_id) || !validInventoryId(tank_id)) continue;
    const key = previewKey(zone_id, tank_id);
    if (!bySlot.has(key)) bySlot.set(key, new Map());
    const kinds = bySlot.get(key);
    // Once a row claims the same slot, reject ambiguity even if one row is malformed.
    if (kinds.has(kind)) {
      kinds.set(kind, null);
      continue;
    }
    const valid = Object.keys(wire).length === PREVIEW_KEYS.length &&
      PREVIEW_KEYS.every((key) => Object.hasOwn(wire, key)) && wire.version === 1 &&
      id === state.entity_id && type.domain.test(id) && type.states.includes(state.state);
    kinds.set(kind, valid ? id : null);
  }
  return bySlot;
}

const byIndex = (a, b) => a.index - b.index;

// Configured display order (card config tank_order): listed tanks keep their list
// position; unlisted tanks fall back to the stable topology index order behind them.
const orderFirst = (list) => (a, b) => {
  const pa = list.indexOf(a.id);
  const pb = list.indexOf(b.id);
  if (pa === -1 && pb === -1) return 0;
  if (pa === -1) return 1;
  if (pb === -1) return -1;
  return pa - pb;
};
const sortedByOrder = (tanks, order) => (order?.length ? tanks.slice().sort(orderFirst(order)) : tanks.slice());

function validSlot(slot) {
  return validInventoryId(slot?.id) &&
    typeof slot.name === "string" && Number.isSafeInteger(slot.index) && slot.index >= 0;
}

function duplicates(items, key) {
  const seen = new Set();
  const repeated = new Set();
  for (const item of items) {
    if (seen.has(item[key])) repeated.add(item[key]);
    else seen.add(item[key]);
  }
  return repeated;
}

function zonesFrom(states) {
  const zones = new Map();
  const tanks = [];
  for (const [entity, state] of Object.entries(states)) {
    const metadata = state?.attributes?.[ATTRIBUTE];
    if (metadata?.version !== 1 || !/^sensor\.[a-z0-9_]+$/.test(entity)) continue;
    const { zone, tank } = metadata;
    if (!validSlot(zone) || !validSlot(tank)) continue;
    if (!zones.has(zone.id)) {
      zones.set(zone.id, { id: zone.id, name: zone.name, index: zone.index, tanks: [] });
    }
    const group = zones.get(zone.id);
    if (group.name !== zone.name || group.index !== zone.index) group.conflicted = true;
    const item = { id: tank.id, name: tank.name, index: tank.index, entity };
    group.tanks.push(item);
    tanks.push(item);
  }
  // Missing indices are normal for a permission-filtered state map. The
  // index is an ordering hint, not an identity: one zone entry means one
  // zone, so every entry's zone carries index 0 — equal indices across
  // different zone ids are legitimate, and excluding them would blank out
  // every multi-entry dashboard. Real identity conflicts stay covered by
  // `conflicted` (same zone id, different slot) and the tank checks below.
  const groups = [...zones.values()].filter((zone) => !zone.conflicted);
  const duplicateTankIds = duplicates(tanks, "id");
  return groups.filter((zone) => {
    const duplicateTankSlots = duplicates(zone.tanks, "index");
    zone.tanks = zone.tanks.filter((tank) =>
      !duplicateTankIds.has(tank.id) && !duplicateTankSlots.has(tank.index)).sort(byIndex);
    return zone.tanks.length > 0;
  }).sort(byIndex);
}

// Keep the focused subtree connected even when its list index changes.
function arrange(parent, children, focused) {
  const pivot = focused ? children.findIndex((child) => child.contains(focused)) : -1;
  let next = null;
  if (pivot !== -1) {
    next = children[pivot];
    let previous = next;
    for (const child of children.slice(pivot + 1)) {
      if (previous.nextSibling !== child) parent.insertBefore(child, previous.nextSibling);
      previous = child;
    }
  }
  for (let index = (pivot === -1 ? children.length : pivot) - 1; index >= 0; index--) {
    const child = children[index];
    if (child.parentNode !== parent || child.nextSibling !== next) parent.insertBefore(child, next);
    next = child;
  }
}

function button(className) {
  const node = element("button", className);
  node.type = "button";
  return node;
}

// ── Native Home Assistant components ────────────────────────────────────────
// The editor is rendered inside HA's Lovelace editor, where the real ha-*
// components are registered and used. Outside that context (frontend tests,
// sandbox previews) the same markup is rendered as semantic fallbacks with
// identical roles/labels, so both environments stay accessible and correct.
const syncSwitch = (sw, checked) => {
  if (sw.tagName === "HA-SWITCH") {
    if (sw.checked !== checked) sw.checked = checked;
    return;
  }
  sw.setAttribute("aria-checked", String(checked));
  sw.classList.toggle("on", checked);
};
const nativeSwitch = (labelText) => {
  if (customElements.get("ha-switch")) {
    const sw = element("ha-switch");
    sw.setAttribute("aria-label", labelText);
    if ("accessibleLabel" in sw) sw.accessibleLabel = labelText;
    return sw;
  }
  const sw = element("button", "switch-fallback");
  sw.type = "button";
  sw.setAttribute("role", "switch");
  sw.setAttribute("aria-label", labelText);
  return sw;
};
const wireSwitch = (sw, onChange) => {
  if (sw.tagName === "HA-SWITCH") {
    // Both MWC and Web Awesome have committed the host's boolean on change.
    sw.addEventListener("change", () => {
      if (typeof sw.checked === "boolean") onChange(sw.checked);
    });
    return;
  }
  sw.addEventListener("click", () => {
    const on = !sw.classList.contains("on");
    onChange(on);
  });
};
const nativeSegmented = (options, selected, onChange, ariaLabel) => {
  const group = element("div", "segmented");
  group.setAttribute("role", "radiogroup");
  group.setAttribute("aria-label", ariaLabel);
  for (const [value, caption] of options) {
    const btn = element("button");
    btn.type = "button";
    btn.setAttribute("role", "radio");
    btn.setAttribute("aria-checked", String(value === selected));
    btn.dataset.value = value;
    text(btn, caption);
    btn.addEventListener("click", () => {
      const currently = group.querySelector("[role=radio][aria-checked=true]");
      if (currently === btn) return;
      group.querySelectorAll("[role=radio]").forEach((r) => r.setAttribute("aria-checked", String(r === btn)));
      onChange(value);
    });
    group.append(btn);
  }
  return group;
};

const accordionHeader = (labelText, badgeText, badgeClass) => {
  const head = element("button");
  head.type = "button";
  head.className = "acc-head";
  head.setAttribute("aria-expanded", "false");
  const chev = element("span", "chev");
  chev.setAttribute("aria-hidden", "true");
  text(chev, "▸");
  head.append(chev);
  const title = element("span", "title"); text(title, labelText);
  head.append(title);
  if (badgeText) {
    const badge = element("span", badgeClass ? `count ${badgeClass}` : "count");
    text(badge, badgeText);
    head.append(badge);
  }
  return head;
};
const setPanelState = (accordion, open) => {
  accordion.classList.toggle("open", open);
  const head = accordion.querySelector(".acc-head");
  if (head) head.setAttribute("aria-expanded", String(open));
};
const wireAccordion = (accordion, onToggle) => {
  const head = accordion.querySelector(".acc-head");
  head.addEventListener("click", () => {
    const open = !accordion.classList.contains("open");
    setPanelState(accordion, open);
    onToggle?.(open);
  });
};

function moreInfo(node, entityId) {
  if (!entityId) return;
  node.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
}

function zoneReport(reports) {
  const on = reports.filter((report) => report === "on").length;
  const incomplete = reports.filter((report) => report !== "on" && report !== "off").length;
  if (!incomplete) return on ? `${on} 桶告警輸出開啟` : "告警輸出皆關";
  if (reports.every((report) => report === undefined)) return "無告警輸出回報";
  return on ? `${on} 桶告警輸出開啟 · ${incomplete} 桶未確認` : `告警輸出 ${incomplete} 桶未確認`;
}

const manualSlot = ({ tankId, role }) => `${tankId}:${role}`;
const stopObservation = (binding) => binding?.status && binding.buttons.stop
  ? `${binding.statusId}:${binding.buttons.stop}` : undefined;
const settledOff = (status) => status && (status.phase === "idle" || status.phase === "fault") &&
  status.requested === "off" && status.actual === "off" && !status.pending_on && !status.pending_off;
const autoFrom = (value) => typeof value?.enabled === "boolean" ? value : undefined;
const autoPolicyFrom = (attrs) => {
  const refill = attrs?.uninus_water_auto_refill_enabled;
  const alarm = attrs?.uninus_water_auto_alarm_enabled;
  return typeof refill === "boolean" && typeof alarm === "boolean" ? { refill, alarm } : undefined;
};
const autoUnconfirmed = (mode) => mode && Object.hasOwn(mode, "mode_confirmed") && mode.mode_confirmed !== true;
const AUTO_REPORT = { ...REPORT, ...PHASE_LABEL, ...FAULT_TEXT, disabled: "停用", not_configured: "未設定",
  off_unconfirmed: "未確認關閉", rearm_required: "需要重新啟用" };
const autoReport = (value) => typeof value === "string" && Object.hasOwn(AUTO_REPORT, value) ? AUTO_REPORT[value] : "未知";
const AUTO_ERRORS = new Map([
  ["auto_binding_invalid", "請檢查水位來源與輸出綁定。"],
  ["auto_not_configured", "請先設定至少一種輸出及其門檻。"],
  ["auto_enabled", "已有自動控制使用該輸出，請先停用並確認關閉。"],
  ["auto_manual_active", "請先結束手動操作並清除故障。"],
  ["auto_off_unconfirmed", "輸出尚未確認關閉。"],
]);

const MEMBER_LABEL = { source_unavailable: "水位來源不可用", inactive: "未參與自動告警",
  rearm_required: "需要重新啟用", demanding: "要求告警", normal: "正常" };
const memberLabel = (value) => Object.hasOwn(MEMBER_LABEL, value) ? MEMBER_LABEL[value] : "狀態未確認";
const tankLabel = (id, labels) => labels.get(id) ?? `未命名水桶（${id}）`;
const groupOutput = (group) => `共用輸出回報：${group.off_unconfirmed ?
  group.actual === "on" ? "開（未確認關閉）" : "未確認關閉" :
  group.actual === "on" ? "開" : group.actual === "off" ? "關" : "未確認"}`;
const groupSources = (group, labels) => `觸發桶：${group.demanding.map((id) => tankLabel(id, labels)).join("、") || "無"}`;
const groupUncertain = (group) => group.off_unconfirmed !== false || !["on", "off"].includes(group.actual) ||
  group.actual !== group.requested || !["idle", "running", "fault"].includes(group.phase) ||
  (group.phase === "fault" && !group.fault) ||
  group.commissioned !== true || typeof group.armed !== "boolean" ||
  (group.armed && !!group.demanding.length && group.actual !== "on") ||
  Object.values(group.members).some((value) => ["source_unavailable", "rearm_required"].includes(value) ||
    !Object.hasOwn(MEMBER_LABEL, value));

function readAlarmGroup(value) {
  if (!matchesId(value?.id, SETTINGS_ID) || typeof value.name !== "string" ||
      (value.binding_version !== null && !matchesId(value.binding_version, SETTINGS_ID)) ||
      !value.members || typeof value.members !== "object" || Array.isArray(value.members) ||
      !Object.keys(value.members).every((id) => matchesId(id, SETTINGS_ID)) ||
      !Array.isArray(value.demanding) || !value.demanding.every((id) => Object.hasOwn(value.members, id))) return;
  return value;
}

function projectedAlarmGroups(tanks, states) {
  const groups = new Map();
  for (const { id, entity } of tanks) {
    const state = states[entity];
    const group = readAlarmGroup(state?.attributes?.[AUTO]?.alarm_group);
    if (!group || !Object.hasOwn(group.members, id)) continue;
    // Prefer the most recently updated member during a sensor event batch.
    const updated = state.last_updated ?? "";
    if (!groups.has(group.id) || updated >= groups.get(group.id).updated) groups.set(group.id, { group, updated });
  }
  return new Map([...groups].map(([id, { group }]) => [id, group]));
}

const groupBinding = (group) => JSON.stringify([group.id, group.binding_version, Object.keys(group.members).sort()]);
const groupSettledOff = (group) => group.actual === "off" && group.requested === "off" &&
  group.off_unconfirmed === false && !group.pending_on && !group.pending_off;
const groupWriteConfirmed = (group, expected, action, tankId) => group && groupBinding(group) === groupBinding(expected) &&
  (action === "arm" ? group.armed === true : action === "disarm" ? group.armed === false :
    action === "reset" ? group.armed === false && !group.fault && groupSettledOff(group) :
      ["normal", "demanding"].includes(group.members[tankId]));

function readAutoDto(value) {
  if (!Array.isArray(value?.tanks)) throw settingsError("invalid_readback");
  const tanks = new Map();
  for (const row of value.tanks) {
    if (!matchesId(row?.id, SETTINGS_ID) || tanks.has(row.id) || !autoFrom(row) ||
        typeof row.refill_status !== "string" || typeof row.alarm_status !== "string" ||
        (Object.hasOwn(row, "mode_confirmed") && typeof row.mode_confirmed !== "boolean")) {
      throw settingsError("invalid_readback");
    }
    tanks.set(row.id, row);
  }
  const groups = new Map();
  const addGroup = (value) => {
    const group = readAlarmGroup(value);
    if (!group) throw settingsError("invalid_readback");
    if (!groups.has(group.id)) groups.set(group.id, group);
  };
  if (Object.hasOwn(value, "alarm_groups")) {
    if (!Array.isArray(value.alarm_groups)) throw settingsError("invalid_readback");
    for (const group of value.alarm_groups) addGroup(group);
  } else {
    for (const row of tanks.values()) if (row.alarm_group) addGroup(row.alarm_group);
  }
  return { tanks, groups };
}

class UninusWaterDashboard extends HTMLElement {
  #hass;
  #configured = false;
  #preview;
  #editMode;
  #config;

  #layout;
  #notice;
  #scaleHint;

  #global;
  #groupProjections = new Map();
  #globalAlarmCount = 0;
  #globalRunningCount = 0;
  #shell;
  #zones = new Map();
  #panels = new Map();
  #flights = new Map();
  #startInterlocks = new Map();
  #authority;
  #sessionEpoch = 0;
  #zoneOwner;
  #zoneFlights = new Map();
  #zoneRetries = new Map();
  #zoneRetryTimers = new Map();
  #gaugeDrag = null;
  #autoOwner;
  #autoFlight;
  #settingsAuthority = new SettingsAuthority((denied) => {
    this.#clearZoneSettings(denied);
    this.#autoOwner = undefined;
    this.#render();
  });


  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    const style = element("style");
    style.textContent = STYLE;
    this.#shell = element("div", "shell");
    this.#shell.lang = "zh-Hant";
    const head = element("header", "pagehead");
    const brand = element("p", "brand");
    text(brand, "UNiNUS / WATER CONTROL");
    const globalPill = element("span", "global-pill");
    globalPill.dataset.state = "normal";
    globalPill.hidden = true;
    head.append(brand, globalPill);
    this.#shell.append(head);
    this.#layout = element("div", "zones");
    this.#notice = element("div", "notice");
    this.#notice.setAttribute("role", "status");
    this.#scaleHint = element("div", "notice scale-hint");
    this.#scaleHint.setAttribute("role", "status");
    this.#scaleHint.hidden = true;
    this.#shell.append(this.#notice, this.#scaleHint, this.#layout);

    this.#global = globalPill;
    root.append(style, this.#shell);
  }

  static getStubConfig() {
    return { type: `custom:${TAG}`, display_mode: "thin" };
  }

  static getConfigElement() {
    return document.createElement(EDITOR_TAG);
  }

  set preview(value) {
    if (this.#preview === value) return;
    this.#preview = value;
    this.#hostModeChanged();
  }

  get preview() { return this.#preview; }

  set editMode(value) {
    if (this.#editMode === value) return;
    this.#editMode = value;
    this.#hostModeChanged();
  }

  get editMode() { return this.#editMode; }

  #operationView() {
    // hui-card supplies both flags, after hass on initial load and in sequence
    // on updates. Unknown/partially supplied flags never authorize equipment.
    return this.#preview === false && this.#editMode === false;

  }

  #hostModeChanged() {
    if (!this.#operationView()) {
      this.#clearPanelFeedback();
    }
    this.#render();
  }

  getGridOptions() {
    return { columns: "full", rows: "auto", min_columns: 3 };
  }

  getCardSize() {
    return Math.max(1, Math.ceil(this.offsetHeight / 50));
  }

  setConfig(config) {
    const next = displayConfig(config);
    const detailsChanged = this.#config?.show_details !== next.show_details;
    if (this.#config && !sameJson(scopeKey(this.#config), scopeKey(next))) {
      this.#clearZoneSettings();
      this.#autoOwner = undefined;
    }
    this.#config = next;
    this.dataset.mode = next.display_mode;
    this.#shell.dataset.mode = next.display_mode;
    this.#configured = true;
    if (detailsChanged) for (const zone of this.#zones.values()) for (const slot of zone.tiles.values()) {
      slot.host.querySelector('.diagnostics').hidden = !next.show_details;
      slot.pill.setAttribute("aria-expanded", String(next.show_details));
    }
    this.#render();
  }

  set hass(value) {
    const authority = [value?.user?.id, value?.user?.is_admin, value?.user?.is_active,
      value?.connection, value?.connected, value?.callService];
    if (!this.#authority || authority.some((part, index) => part !== this.#authority[index])) {
      this.#authority = authority;
      this.#clearPanelFeedback();
    }
    this.#hass = value;
    this.#settingsAuthority.observe(value, this.isConnected);
    const owner = this.#zoneTransport();
    if (this.#zoneOwner && owner.some((part, index) => part !== this.#zoneOwner[index])) this.#clearZoneSettings();
    this.#zoneOwner = owner;
    this.#render();
  }

  connectedCallback() {
    this.#settingsAuthority.connect();
    this.#render();
  }

  disconnectedCallback() {
    this.#autoOwner = undefined;
    this.#settingsAuthority.disconnect();
    for (const timer of this.#zoneRetryTimers.values()) clearTimeout(timer);
    this.#zoneRetryTimers.clear();
    this.#clearPanelFeedback();
  }

  #clearPanelFeedback() {
    this.#sessionEpoch++;
    this.#clearZoneSettings();
    for (const roles of this.#panels.values()) {
      for (const panel of roles.values()) {
        panel.feedback = undefined;
        panel.rejected = false;
        panel.startWait = undefined;
      }
    }
  }



  #binding(panel, tank, actions) {
    if (!this.isConnected || !this.#hass?.states) return;
    if (!tank) {
      if (this.#panels.get(panel.tankId)?.get(panel.role) !== panel) return;
      const states = this.#hass.states;
      tank = zonesFrom(states).flatMap((zone) => zone.tanks).find(({ id }) => id === panel.tankId);
      if (!tank) return;
      actions = manualFrom(states).get(tank.id)?.get(panel.role);
    }
    if (panel.role === "alarm" && this.#hass.states[tank.entity]?.attributes?.[AUTO]?.alarm_group) return;
    const identity = actions?.get("status");
    if (!identity) return;
    const buttons = Object.fromEntries(ACTIONS.map((action) => [action, actions.get(action) ?? null]));
    const { status, id } = identity;
    const key = JSON.stringify([tank.entity, tank.name, id, status?.max_runtime_seconds, ...Object.values(buttons)]);
    const statusKey = status && JSON.stringify([status.phase, status.requested, status.actual,
      status.pending_on, status.pending_off, status.fault, status.can_start]);
    return { buttons, status, statusId: id, statusKey, tank, key };
  }

  #busy(panel, action, target) {
    // Entity IDs can change while a native request is unresolved. Keep the
    // logical operation locked as well, without sharing the Start lock with Stop.
    return this.#flights.has(target) || [...this.#flights.values()].some((flight) =>
      flight.tankId === panel.tankId && flight.role === panel.role && flight.action === action);
  }

  #allowed(panel, binding, action) {
    const { buttons, status } = binding;
    if ((panel.role === "alarm" && action !== "reset") ||
        !this.#operationView() || typeof this.#hass.callService !== "function" || this.#hass.connected === false ||
        this.#hass.user?.is_active === false ||
        !buttons[action] || this.#busy(panel, action, buttons[action])) return false;
    // Stop is never gated on the status of ON or on a Start transport flight.
    if (action === "stop") return true;
    if (this.#autoBlocksManual(panel, binding.tank.entity)) return false;
    if (!status) return false;
    const off = status.requested === "off" && status.actual === "off" && !status.pending_on &&
      !status.pending_off && !this.#busy(panel, "stop", buttons.stop) && !this.#busy(panel, "start", buttons.start);
    if (!off) return false;
    // The v1 projection does not expose binding/source health for reset;
    // the native button checks those remaining preconditions in Core.
    if (action === "reset") return status.phase === "fault" && status.fault !== null && status.fault !== "restart_required";
    return status.phase === "idle" && status.fault === null && status.can_start && !!buttons.stop &&
      !this.#busy(panel, "reset", buttons.reset) && !this.#startInterlocks.has(manualSlot(panel));
  }

  #autoProjection(entity) {
    return autoFrom(this.#hass?.states?.[entity]?.attributes?.[AUTO]);
  }

  // Operation targets resolve their entry through zone metadata: a zone
  // entry's zone ID is its entry ID. Unscoped, so hidden zones still resolve.
  #zoneIdForTank(tankId) {
    for (const zone of zonesFrom(this.#hass?.states ?? {})) {
      if (zone.tanks.some((tank) => tank.id === tankId)) return zone.id;
    }
    return null;
  }

  #autoBlocksManual({ tankId, role }, entity) {
    const owner = this.#autoOwner;
    const saved = owner?.rows?.get(tankId);
    const attrs = this.#hass?.states?.[entity]?.attributes;
    const projected = autoFrom(attrs?.[AUTO]);
    if (this.#autoFlight?.id === tankId || owner?.errors.has(tankId) ||
        autoUnconfirmed(saved) || autoUnconfirmed(projected) || (Object.hasOwn(attrs ?? {}, AUTO) && !projected)) return true;
    if (!saved?.enabled && !projected?.enabled) return false;
    // Core can leave this role manual while the tank is in Auto. Only a
    // confirmed native Auto report can prove exclusion; a narrowing policy
    // can already be false while the previous lease is still closing.
    return projected?.enabled !== true || projected.mode_confirmed !== true || saved?.enabled === false ||
      autoPolicyFrom(attrs)?.[role] !== false || projected[`${role}_status`] !== "not_configured";
  }

  #syncAutoOwner(tanks) {
    const hass = this.#hass;
    if (!tanks.length || !this.#operationView() || !this.#zoneAuthorized()) {
      this.#autoOwner = undefined;
      return;
    }
    const key = [hass.user.id, ...this.#zoneTransport(), JSON.stringify(tanks.map(({ id, entity }) => [id, entity]).sort()),
      JSON.stringify([...this.#groupProjections.values()].map(groupBinding).sort())];
    if (!this.#autoOwner || key.some((value, index) => value !== this.#autoOwner.key[index])) {
      this.#autoOwner = { key, errors: new Map(), groupErrors: new Map(), groupOverrides: new Map() };
    }
    const owner = this.#autoOwner;
    const projected = tanks.map(({ entity }) => {
      const mode = this.#autoProjection(entity);
      return mode ? [mode.enabled, mode.mode_confirmed] : null;
    });
    const signature = JSON.stringify(projected);
    if (!this.#autoFlight && !owner.error && !owner.errors.size && projected.some((value) => value !== null) &&
        signature !== owner.projection) {
      owner.projection = signature;
      void this.#requestAuto(owner);
    }
  }

  async #requestAuto(owner, id, enabled, groupWrite) {
    const current = () => this.isConnected && this.#autoOwner === owner && this.#operationView() && this.#zoneAuthorized();
    if (!owner || !current() || this.#autoFlight) return;
    this.#autoFlight = { owner, id, groupWrite };
    const { group, action, tankId } = groupWrite ?? {};
    // Keep an uncertain write interlocked until the explicit read succeeds.
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      // A group can live on an entry outside the card's display scope: a farm
      // entry owns cross-zone groups and owns no tanks. Fold the loaded owner
      // rows of the shown groups into the read so routing and readback see them.
      const groupOwners = new Set([...this.#groupProjections.values()]
        .map((group) => group.owner_entry_id)
        .filter((entryId) => matchesId(entryId, ENTRY_ID)));
      const rows = await loadedEntryRows(callWS, this.#config.entry_id ?? null, groupOwners);
      if (!current()) return;
      // A write targets the entry that owns its target: a group action goes to
      // the group's OWNER (a farm entry for cross-zone groups); a tank action
      // goes to the tank's home zone, and a group without a published owner
      // falls back to the acting member (or the first member). The entry must
      // have been seen by the last full read, or the scope drifted under the card.
      const targetTankId = id ?? tankId ?? (group ? Object.keys(group.members)[0] : null);
      let entry;
      if (group && matchesId(group.owner_entry_id, ENTRY_ID)) {
        entry = group.owner_entry_id;
        if (!rows.some((row) => row.entry_id === entry)) throw settingsError("entry_not_loaded");
      } else if (targetTankId) {
        const zoneId = this.#zoneIdForTank(targetTankId);
        if (!zoneId) throw settingsError("entry_not_loaded");
        entry = entryForZoneId(rows, zoneId);
      }
      if (entry && !owner.entries?.has(entry)) throw settingsError("scope_changed");
      const projected = this.#groupProjections;
      if (id) {
        const { tanks: result } = readAutoDto(await callWS({ type: `${DOMAIN}/auto/set`, entry_id: entry, tank_id: id, enabled }));
        if (!current()) return;
        if (result.get(id)?.enabled !== enabled || result.get(id)?.mode_confirmed === false) throw settingsError("readback_required");
      }
      if (group) {
        const result = readAutoDto(await callWS({ type: `${DOMAIN}/alarm_group/set`, entry_id: entry, group_id: group.id,
          binding_version: group.binding_version, action, ...(action === "rearm_member" ? { tank_id: tankId } : {}) }));
        if (!current()) return;
        if (!groupWriteConfirmed(result.groups.get(group.id), group, action, tankId)) throw settingsError("readback_required");
      }
      const mergedTanks = new Map();
      const mergedGroups = new Map();
      for (const row of rows) {
        const dto = readAutoDto(await callWS({ type: `${DOMAIN}/auto/get`, entry_id: row.entry_id }));
        if (!current()) return;
        for (const [key, value] of dto.tanks) mergedTanks.set(key, value);
        for (const [key, value] of dto.groups) if (!mergedGroups.has(key)) mergedGroups.set(key, value);
      }
      if (id && (mergedTanks.get(id)?.enabled !== enabled || mergedTanks.get(id)?.mode_confirmed === false)) throw settingsError("readback_required");
      if (group && !groupWriteConfirmed(mergedGroups.get(group.id), group, action, tankId)) throw settingsError("readback_required");
      owner.rows = mergedTanks;
      owner.groups = mergedGroups;
      owner.entries = new Set(rows.map((row) => row.entry_id));
      owner.groupOverrides = new Map([...mergedGroups].map(([gid, value]) => [gid, { value, baseline: projected.get(gid) }]));
      owner.error = undefined;
      if (!id && !group) {
        owner.errors.clear();
        owner.groupErrors.clear();
      }
    } catch (error) {
      if (current()) {
        const message = id ? `無法確認自動模式；請重新讀取。${AUTO_ERRORS.get(error?.code) ?? ""}` :
          settingsMessage(error, "無法讀取自動模式；請重試。");
        if (group) owner.groupErrors.set(group.id, `無法確認告警群組；請重新讀取。${AUTO_ERRORS.get(error?.code) ?? ""}`);
        else if (id) owner.errors.set(id, message);
        else owner.error = message;
      }
    } finally {
      this.#autoFlight = undefined;
      this.#render();
    }
  }

  #autoView(slot, tank, refillBinding, alarmBinding, shared) {
    const owner = this.#autoOwner;
    const saved = owner?.rows?.get(tank.id);
    const projection = this.#autoProjection(tank.entity);
    const mode = saved ?? projection;
    const unconfirmed = !!(autoUnconfirmed(saved) || autoUnconfirmed(projection));
    const pending = this.#autoFlight;
    const denied = this.#settingsAuthority.denied && this.#operationView() && this.#hass?.user?.is_admin === true;
    const error = owner?.errors.get(tank.id) ?? owner?.error ?? (denied ? "無法讀取自動模式：管理員權限未獲確認。" : undefined);
    const policy = autoPolicyFrom(this.#hass?.states?.[tank.entity]?.attributes);
    // On enable, only these outputs can be acquired by Core. Without a
    // confirmed Manual projection and both policy flags, retain both locks.
    const manualPolicy = projection?.enabled === false && projection.mode_confirmed === true ? policy : undefined;
    const manualBusy = [["refill", refillBinding], ["alarm", alarmBinding]].some(([role, binding]) =>
      manualPolicy?.[role] !== false && ((binding && (!settledOff(binding.status) || binding.status.fault)) ||
        [...this.#flights.values()].some((flight) => flight.tankId === tank.id && flight.role === role) ||
        this.#startInterlocks.has(manualSlot({ tankId: tank.id, role }))));
    const canChange = !!saved && !pending && (!error || saved.enabled || unconfirmed) &&
      (unconfirmed || saved.enabled || !manualBusy);
    const { autoMode, dip, autoStatus, autoFeedback, autoReload } = slot;
    autoMode.hidden = !owner && !mode && !denied;
    dip.hidden = !mode;
    dip.disabled = !canChange;
    dip.setAttribute("aria-label", `${tank.name} · DIP 自動控制`);
    dip.setAttribute("aria-checked", String(!unconfirmed && mode?.enabled === true));
    text(slot.dipLabel, unconfirmed ? "未確認" : mode?.enabled ? "自動" : "手動");
    dip.setAttribute("aria-busy", String(pending?.id === tank.id));
    autoReload.hidden = !owner || (!!saved && !error && !unconfirmed);
    autoReload.disabled = !!pending;
    // Policy is per tank, not the zone's alarm thresholds or its live relay state.
    // During a mode transition never borrow policy from a different native mode.
    slot.policy.hidden = unconfirmed || mode?.enabled !== true;
    text(slot.policy, slot.policy.hidden ? "" : !projection?.enabled || !policy ? "輸出策略未知" :
      policy.refill ? (policy.alarm ? "補水＋告警" : "僅補水") : (policy.alarm ? "僅告警" : "僅監測"));
    const status = projection?.enabled === mode?.enabled ? projection ?? saved : saved;
    const alarmStatus = shared ? `共用告警成員：${memberLabel(shared.members[tank.id])}` : `自動告警：${autoReport(status?.alarm_status)}`;
    text(autoStatus, unconfirmed ? "自動模式未確認" : !mode ? "自動模式未知" : mode.enabled
      ? `自動補水：${autoReport(status?.refill_status)} · ${alarmStatus}` : "純手動");
    text(autoFeedback, pending && !pending.groupWrite && (pending.owner === owner && (!pending.id || pending.id === tank.id))
      ? pending.id ? "正在儲存自動模式…" : "正在讀取自動模式…"
      : error ?? (owner?.rows && !saved ? "無法取得此桶的自動設定。" : saved && !saved.enabled && manualBusy
        ? "請先結束手動操作，再啟用自動模式。" : ""));
    slot.toggleAuto = () => {
      if (!canChange) return;
      const enable = !unconfirmed && !saved.enabled;
      void this.#requestAuto(owner, tank.id, enable);
      this.#render();
    };
    slot.reloadAuto = () => {
      if (autoReload.hidden || autoReload.disabled) return;
      void this.#requestAuto(owner);
      this.#render();
    };
    // 停止告警 — manual mode + alarm active only. A shared member disarms its
    // group (every member stops together); a standalone tank stops its own alarm
    // output. Gating on confirmed manual mode keeps Core from re-driving it after.
    const manualMode = !unconfirmed && mode?.enabled === false;
    const groupOn = !!(shared && (shared.actual === "on" || shared.pending_on === true));
    const tankAlarmOn = !!(alarmBinding && (alarmBinding.status?.actual === "on" ||
      alarmBinding.status?.pending_on === true || alarmBinding.status?.phase === "running"));
    const canStopAlarm = manualMode && (shared ? groupOn : tankAlarmOn);
    slot.stopAlarm.hidden = !canStopAlarm;
    slot.stopAlarm.disabled = canStopAlarm && !!pending;
    slot.stopAlarmAction = canStopAlarm ? () => {
      if (slot.stopAlarm.disabled) return;
      if (shared) {
        void this.#requestAuto(owner, undefined, undefined, { group: shared, action: "disarm", tankId: tank.id });
      } else if (alarmBinding?.buttons?.stop) {
        void this.#hass.callService("button", "press", {}, { entity_id: alarmBinding.buttons.stop });
        this.#render();
      }
    } : undefined;
    return !unconfirmed && mode?.enabled ? status : undefined;
  }

  #observeStart(panel, binding) {
    if (!this.#operationView()) return;
    const slot = manualSlot(panel);
    const interlock = this.#startInterlocks.get(slot);
    if (!interlock) return;
    const { status, statusId } = binding ?? {};
    // Neither a stale/absent report nor a policy-only eligibility update proves
    // that a Start was observed or that the controller has since closed it.
    if (!status || statusId !== interlock.statusId || interlock.epoch !== this.#sessionEpoch ||
        this.#hass.connected === false || this.#hass.user?.is_active === false) {
      interlock.sawActivity = false;
      return;
    }
    if (status.requested === "on" || status.actual === "on" || status.pending_on || status.pending_off ||
        status.phase === "stopping") interlock.sawActivity = true;
    if (interlock.settled && interlock.sawActivity && settledOff(status)) this.#startInterlocks.delete(slot);
  }

  async #press(panel, action) {
    if (panel.role === "alarm" && panel.details.closest(".diagnostics")?.hidden !== false) return;
    const binding = this.#binding(panel);
    if (!binding || binding.key !== panel.key || !this.#allowed(panel, binding, action)) return;
    const target = binding.buttons[action];
    const flight = { tankId: panel.tankId, role: panel.role, action };
    const slot = manualSlot(panel);
    const epoch = this.#sessionEpoch;
    if (action === "start") {
      // Admission may already have happened even if the response is rejected.
      // Own the safety interlock by tank/role, not by the rendered panel or entity name.
      this.#startInterlocks.set(slot, { flight, statusId: binding.statusId, epoch, settled: false, sawActivity: false });
      panel.startWait = { status: binding.statusKey, flight };
    }
    const interlock = this.#startInterlocks.get(slot);
    const stopOwner = panel.stopOwner;
    // A Stop sent before the Start reply settles must not clear uncertainty on
    // an unchanged OFF report: it may have reached Core before that Start.
    const canResolveWithStop = action === "stop" && interlock?.settled && stopOwner;
    this.#flights.set(target, flight);
    panel.feedback = flight;
    panel.rejected = false;
    try {
      const call = this.#hass.callService("button", "press", {}, { entity_id: target });
      this.#render();
      await call;
      if (canResolveWithStop && epoch === this.#sessionEpoch && this.#hass.connected !== false &&
          this.#hass.user?.is_active !== false && panel.stopOwner === stopOwner &&
          this.#startInterlocks.get(slot) === interlock) {
        const current = this.#binding(panel);
        if (current?.buttons.stop === target && stopObservation(current) === stopOwner.key && settledOff(current.status)) {
          this.#startInterlocks.delete(slot);
        }
      }
    } catch {
      if (panel.startWait?.flight === flight) panel.startWait = undefined;
      if (panel.feedback === flight) panel.rejected = true;
    } finally {
      if (action === "start" && this.#startInterlocks.get(slot) === interlock) interlock.settled = true;
      this.#flights.delete(target);
      if (panel.feedback === flight) panel.feedback = undefined;
      this.#render();
    }
  }

  // --- Zone-shared threshold editing (card primary edit surface) ---
  #clearZoneSettings(denied = false) {
    for (const { thresholds } of this.#zones.values()) {
      this.#resetZoneSettings(thresholds, denied);
      this.#renderZoneThresholdsControls(thresholds);
    }
  }

  #resetZoneSettings(state, denied = false) {
    state.epoch++;
    state.saved = state.draft = null;
    state.blocked = false;
    if (!denied) state.details.open = false;
    text(state.notice, denied && state.details.open ? SETTINGS_MESSAGES.unauthorized : "");
    this.#applyZoneValues(state);
  }

  #zoneCurrent(state, epoch) {
    return state.epoch === epoch && state.details.open && this.isConnected && this.#zoneAuthorized() &&
      this.#operationView() && this.#zones.get(state.zoneId)?.thresholds === state;
  }

  #zoneTransport() {
    const h = this.#hass;
    return [h?.connection, h?.connection?.connected, h?.connected, h?.callWS];
  }

  #zoneRequestOwner(state) {
    const { epoch } = state;
    const key = () => [this.#hass?.user?.id, this.#hass?.user?.is_admin, this.#hass?.user?.is_active, ...this.#zoneTransport()];
    const original = key();
    return () => {
      const current = key();
      return this.#zoneCurrent(state, epoch) && original.every((part, i) => part === current[i]);
    };
  }

  #zoneAuthorized() {
    const hass = this.#hass;
    return authorizedEditor([hass?.user?.id, hass?.user?.is_admin, hass?.user?.is_active])
      && readyTransport(this.#zoneTransport()) && this.#settingsAuthority.allowed;
  }

  #ensureDraft(state) {
    if (!state.draft) state.draft = {};
    return state.draft;
  }

  // Both groups share one range gate (2026-12-25 decision): the alarm gauge's
  // maximum follows the refill gauge's — min(zone's strictest tank scale,
  // REFILL_MAX_M). With no tank scale set it falls back to REFILL_MAX_M so the
  // alarms stay editable exactly as before.
  #gaugeMax(state, group) {
    const { cap } = this.#zoneScale(state);
    return refillRangeMax(cap ?? REFILL_MAX_M);
  }

  // Native-range semantics the gauges keep: an on-grid endpoint quantizes to
  // the 0.05 m step; an off-grid cap stays continuous (the old "any" rule).
  #gaugeOnGrid(max) {
    return Math.round(max * 20) / 20 === max;
  }

  #gaugeQuantize(value) {
    return Math.round(Math.round(value / 0.05) * 0.05 * 100) / 100;
  }

  #gaugePct(value, max) {
    return Number.isFinite(value) && max ? Math.max(0, Math.min(100, value / max * 100)) : 0;
  }

  #gaugeChipValue(value) {
    const two = value.toFixed(2);
    return Number(two) === value ? two : String(value);
  }

  #gaugeValue(state, group, side) {
    if (group === "refill") {
      const values = this.#zoneRefillValues(state);
      return values ? values[side === "lo" ? 0 : 1] : null;
    }
    const level = side === "lo" ? "alarm_lower_m" : "high_alarm_upper_m";
    return this.#zoneAlarmValues(state)[level] ?? null;
  }

  #setGaugeDisabled(grip, disabled) {
    grip.setAttribute("aria-disabled", disabled ? "true" : "false");
    grip.setAttribute("tabindex", disabled ? "-1" : "0");
    grip.classList.toggle("draggable", !disabled);
  }

  #setGaugeDraft(state, group, side, raw) {
    if (!this.#zoneEditing(state)) return;
    const max = this.#gaugeMax(state, group);
    let value = this.#gaugeOnGrid(max) ? this.#gaugeQuantize(raw) : raw;
    value = Math.max(0, Math.min(max, value));
    const draft = this.#ensureDraft(state);
    if (group === "refill") {
      const values = this.#zoneRefillValues(state);
      const index = side === "lo" ? 0 : 1;
      const other = values ? values[1 - index] : null;
      // Structural clamp: crossed bounds stay unreachable through gestures.
      if (index === 0 && Number.isFinite(other)) value = Math.min(value, other);
      else if (index === 1 && Number.isFinite(other)) value = Math.max(value, other);
      draft.refill ??= values ? [...values] : [0, 0];
      draft.refill[index] = value;
    } else {
      const level = side === "lo" ? "alarm_lower_m" : "high_alarm_upper_m";
      const otherLevel = side === "lo" ? "high_alarm_upper_m" : "alarm_lower_m";
      const other = this.#zoneAlarmValues(state)[otherLevel];
      if (side === "lo" && Number.isFinite(other)) value = Math.min(value, other);
      else if (side === "hi" && Number.isFinite(other)) value = Math.max(value, other);
      draft[level] = value;
    }
    this.#renderZoneThresholdsControls(state);
  }

  #attachGaugeGestures(state, group, side, grip, chip, band) {
    grip.addEventListener("pointerdown", (event) => {
      if (!this.#zoneEditing(state) || grip.getAttribute("aria-disabled") === "true") return;
      event.preventDefault();
      this.#gaugeDrag = { grip, chip, band, group, side };
      try { grip.setPointerCapture(event.pointerId); } catch { /* synthetic pointer */ }
      grip.focus({ preventScroll: true });
      chip.classList.add("live");
      this.#dragGaugeTo(state, event);
    });
    grip.addEventListener("pointermove", (event) => {
      if (this.#gaugeDrag?.grip !== grip) return;
      event.preventDefault();
      this.#dragGaugeTo(state, event);
    });
    const end = (event) => {
      if (this.#gaugeDrag?.grip !== grip) return;
      chip.classList.remove("live");
      try { grip.releasePointerCapture(event.pointerId); } catch { /* already released */ }
      this.#gaugeDrag = null;
    };
    grip.addEventListener("pointerup", end);
    grip.addEventListener("pointercancel", end);
    grip.addEventListener("keydown", (event) => this.#keyGauge(state, group, side, grip, event));
  }

  #dragGaugeTo(state, event) {
    const drag = this.#gaugeDrag;
    if (!drag) return;
    if (!drag.grip.isConnected) { this.#gaugeDrag = null; return; }
    const rect = drag.band.getBoundingClientRect();
    if (!rect.width) return;
    const max = this.#gaugeMax(state, drag.group);
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    this.#setGaugeDraft(state, drag.group, drag.side, ratio * max);
  }

  #keyGauge(state, group, side, grip, event) {
    if (!this.#zoneEditing(state) || grip.getAttribute("aria-disabled") === "true") return;
    const max = this.#gaugeMax(state, group);
    const current = this.#gaugeValue(state, group, side);
    const base = Number.isFinite(current) ? current : 0;
    let next = null;
    if (event.key === "ArrowRight" || event.key === "ArrowUp") next = base + 0.05;
    else if (event.key === "ArrowLeft" || event.key === "ArrowDown") next = base - 0.05;
    else if (event.key === "PageUp") next = base + 0.5;
    else if (event.key === "PageDown") next = base - 0.5;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = max;
    else return;
    event.preventDefault();
    this.#setGaugeDraft(state, group, side, next);
  }

  #zoneRefillValues(state) {
    return state.draft?.refill ?? (state.saved ? state.saved.refill : state.live?.refill);
  }

  #zoneAlarmValues(state) {
    const baseline = state.saved ?? alarmPatchFields({ ...state.live, high_alarm: state.live?.highAlarm });
    const values = { ...baseline, ...state.draft };
    for (const { level, flag } of ALARM_FIELDS) {
      if (!Object.hasOwn(state.draft ?? {}, flag)) values[flag] = values[level] !== null && (baseline[level] === null || baseline[flag]);
    }
    return values;
  }

  #zoneChanges(state) {
    const changes = { ...state.draft };
    for (const { level, flag } of ALARM_FIELDS) {
      const threshold = Object.hasOwn(changes, level) ? changes[level] : state.saved?.[level];
      const implicit = threshold != null && (state.saved?.[level] === null || state.saved?.[flag]);
      if (changes[flag] === implicit && changes[flag] === state.saved?.[flag]) delete changes[flag];
    }
    return Object.fromEntries(Object.entries(changes).filter(([key, value]) =>
      ALARM_FIELDS.some(({ flag }) => flag === key) || !sameJson(value, state.saved?.[key])));
  }

  #zoneDraftIsDirty(state) {
    return !!state.saved && Object.keys(this.#zoneChanges(state)).length > 0;
  }


  #syncZoneThresholds(state) {
    const refillShow = this.#zoneRefillValues(state);
    const alarms = this.#zoneAlarmValues(state);
    text(state.chipRefillValue, refillShow ? chipRefillText(refillShow) : "未設定");
    text(state.summaryLabel, this.#zoneDraftIsDirty(state) ? "共用門檻（草稿）" : "共用門檻");
    this.#paintZoneGauge(state, "refill", {
      lo: Number.isFinite(refillShow?.[0]) ? refillShow[0] : null,
      hi: Number.isFinite(refillShow?.[1]) ? refillShow[1] : null,
    }, null);
    this.#paintZoneGauge(state, "alarm", null, {
      lo: alarms["alarm_lower_m"] ?? null, hi: alarms["high_alarm_upper_m"] ?? null,
      loOn: !!alarms["low_alarm_enabled"], hiOn: !!alarms["high_alarm_enabled"],
    });
    for (const { checkbox, chip, chipOff, level, flag, sign } of state.alarms) {
      const value = alarms[level];
      text(chip, value === null ? "未設定" : `${sign} ${value} m`);
      chipOff.hidden = value === null || alarms[flag] || (!state.saved && typeof state.live?.[flag] !== "boolean");
      checkbox.indeterminate = !state.saved && value !== null && typeof state.live?.[flag] !== "boolean";
      checkbox.checked = !!state.saved && alarms[flag];
    }
    const changes = this.#zoneChanges(state);
    const alarmKeys = new Set(["alarm_lower_m", "high_alarm_upper_m", "low_alarm_enabled", "high_alarm_enabled", "alarm_delay_seconds"]);
    state.refillPill.hidden = !Object.keys(changes).some((key) => key === "refill" || key === "refill_delay_seconds");
    state.alarmPill.hidden = !Object.keys(changes).some((key) => alarmKeys.has(key));
  }

  #paintZoneGauge(state, group, refill, alarm) {
    const gauge = group === "refill" ? state.refillGauge : state.alarmGauge;
    const max = this.#gaugeMax(state, group);
    text(gauge.edgeMax, `${max}m`);
    const values = group === "refill" ? refill : alarm;
    const loPct = this.#gaugePct(values.lo, max);
    const hiPct = this.#gaugePct(values.hi, max);
    const danger = "color-mix(in srgb,var(--band-danger) var(--band-a),transparent)";
    const middle = group === "refill"
      ? "color-mix(in srgb,var(--band-hold) var(--band-a2),transparent)"
      : "color-mix(in srgb,var(--band-safe) var(--band-a),transparent)";
    gauge.band.style.background = `linear-gradient(90deg,${danger} 0%,${danger} ${loPct}%,` +
      `${middle} ${loPct}%,${middle} ${hiPct}%,${danger} ${hiPct}%,${danger} 100%)`;
    const equal = Number.isFinite(values.lo) && Number.isFinite(values.hi) && values.lo === values.hi;
    for (const side of ["lo", "hi"]) {
      const value = values[side];
      const enabled = group === "alarm" ? (side === "lo" ? values.loOn : values.hiOn) : true;
      const pct = this.#gaugePct(value, max);
      const grip = gauge.grips[side];
      grip.style.left = `${pct}%`;
      grip.setAttribute("aria-valuemax", String(max));
      grip.setAttribute("aria-valuenow", String(Number.isFinite(value) ? value : 0));
      grip.setAttribute("aria-valuetext", value === null ? "未設定" : `${this.#gaugeChipValue(value)} m`);
      grip.classList.toggle("unset", group === "alarm" && value === null);
      grip.classList.toggle("off", group === "alarm" && value !== null && !enabled);
      const chip = gauge.chips[side];
      chip.style.setProperty("--chip-shift", pct < 12 ? "0%" : pct > 88 ? "-100%" : "-50%");
      chip.style.left = equal ? `calc(${pct}% ${side === "lo" ? "-" : "+"} 34px)` : `${pct}%`;
      chip.classList.toggle("unset", group === "alarm" && value === null);
      chip.classList.toggle("off", group === "alarm" && value !== null && !enabled);
      if (group === "refill") {
        text(chip, value === null ? "—" : `${this.#gaugeChipValue(value)} ${side === "lo" ? "下限" : "上限"}`);
      } else {
        text(chip, value === null ? "未設定"
          : enabled ? `${this.#gaugeChipValue(value)} ${side === "lo" ? "低" : "高"}`
          : `${this.#gaugeChipValue(value)} 停用`);
      }
    }
  }

  #applyZoneValues(state) {
    const saved = state.saved;
    state.refillDelay.input.value = String(saved?.refill_delay_seconds ?? 0);
    state.alarmDelay.input.value = String(saved?.alarm_delay_seconds ?? 0);
    this.#syncZoneThresholds(state);
  }

  #zoneEditing(state) {
    return !!state.saved && !this.#zoneFlights.has(state.zoneId) && this.#zoneCurrent(state, state.epoch);
  }

  #renderZoneThresholdsControls(state) {
    const editing = this.#zoneEditing(state);
    const alarms = this.#zoneAlarmValues(state);
    const { complete: scaled } = this.#zoneScale(state);
    const refillDisabled = !editing || !scaled;
    for (const grip of state.refillGauge.gripList) this.#setGaugeDisabled(grip, refillDisabled);
    for (const { grip, checkbox, clear, level } of state.alarms) {
      this.#setGaugeDisabled(grip, !editing);
      checkbox.disabled = !editing;
      clear.disabled = !editing || alarms[level] === null;
    }
    // Delay inputs follow their policy: refill needs a calibrated scale, the
    // alarm delay needs at least one configured threshold (a delay edit
    // without a pair is a legitimate backend no-op).
    const alarmConfigured = alarms["alarm_lower_m"] !== null || alarms["high_alarm_upper_m"] !== null;
    state.refillDelay.input.disabled = refillDisabled;
    state.alarmDelay.input.disabled = !editing || !alarmConfigured;
    const validation = this.#zoneValidation(state);
    state.save.disabled = !editing || state.blocked || !this.#zoneDraftIsDirty(state) || !!validation;
    state.cancel.disabled = !editing || !this.#zoneDraftIsDirty(state);
    text(state.validation, editing ? validation : "");
    this.#syncZoneThresholds(state);
  }

  #zoneValidation(state) {
    const alarms = this.#zoneAlarmValues(state);
    const changes = this.#zoneChanges(state);
    if (changes.refill) {
      const { cap, complete } = this.#zoneScale(state);
      if (!complete) {
        return "此區仍有水桶未設定水位量程；請先在卡片編輯器「每桶量程」設定並套用，才能調整補水門檻。";
      }
      if (changes.refill.some((value) => value < 0 || value > cap)) {
        return `依水位量程限制，補水門檻必須在 0–${cap} m 之間。`;
      }
    }
    const missing = ALARM_FIELDS.find(({ level, flag }) => alarms[flag] && alarms[level] === null);
    if (missing) return `請先設定${missing.direction}液位告警門檻。`;
    const valid = Object.entries(changes).every(([key, value]) => {
      if (key === "refill") return validWriteRefill(value);
      if (key === "refill_delay_seconds" || key === "alarm_delay_seconds") {
        return Number.isInteger(value) && value >= 0 && value <= MAX_DELAY_SECONDS;
      }
      if (ALARM_FIELDS.some(({ flag }) => key === flag)) return typeof value === "boolean";
      return value === null || (Number.isFinite(value) && value >= 0 && value <= REFILL_MAX_M);
    });
    return valid ? "" : "請輸入有效的下限與上限。";
  }

  #zoneScale(state) {
    const zone = zonesFrom(this.#hass?.states ?? {}).find((entry) => entry.id === state.zoneId);
    if (!zone || !zone.tanks.length) return { cap: null, complete: false };
    let cap = null;
    let complete = true;
    for (const tank of zone.tanks) {
      const scale = displayFrom(tank.entity, this.#hass?.states?.[tank.entity])?.scale;
      if (scale === undefined) { complete = false; continue; }
      cap = cap === null ? scale : Math.min(cap, scale);
    }
    const scaled = complete && cap !== null;
    return { cap: scaled ? Math.min(cap, REFILL_MAX_M) : null, complete: scaled };
  }

  async #loadZoneThresholds(state) {
    const current = this.#zoneRequestOwner(state);
    if (!current()) {
      if (state.details.open) text(state.notice, this.#settingsAuthority.denied ? SETTINGS_MESSAGES.unauthorized :
        "只有管理員可以在一般檢視中調整門檻。");
      return;
    }
    if (state.saved) return;
    if (this.#zoneFlights.has(state.zoneId)) {
      text(state.notice, "前一次要求尚未結束；結束後請重新展開。");
      return;
    }
    this.#zoneFlights.set(state.zoneId, state);
    text(state.notice, "正在讀取…");
    this.#renderZoneThresholdsControls(state);
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      const rows = await loadedEntryRows(callWS, this.#config.entry_id ?? null);
      if (!current()) return;
      const entry = entryForZoneId(rows, state.zoneId);
      if (!current()) return;
      const dto = await getSettings(callWS, entry);
      if (!current()) return;
      const savedZone = dto.zones.find((z) => z.id === state.zoneId);
      if (!savedZone) throw settingsError("entry_not_loaded");
      state.saved = { entry, revision: dto.revision, source_snapshot: dto.source_snapshot,
        refill: savedZone.refill, refill_delay_seconds: savedZone.refill_delay_seconds, ...alarmPatchFields(savedZone) };
      this.#zoneRetries.delete(state.zoneId);
      text(state.notice, "");
      this.#applyZoneValues(state);
    } catch (error) {
      if (current()) {
        text(state.notice, settingsMessage(error, "無法讀取共用設定；請重新展開。"));
        this.#scheduleZoneReload(state);
      }
    } finally {
      this.#finishZoneFlight(state);
    }
  }

  #finishZoneFlight(state) {
    this.#zoneFlights.delete(state.zoneId);
    const current = this.#zones.get(state.zoneId)?.thresholds;
    if (current) this.#renderZoneThresholdsControls(current);
  }

  #scheduleZoneReload(state) {
    // Settings can become readable after a topology handoff or Core restart;
    // retry on a timer instead of leaving the thresholds locked forever.
    if (this.#zoneRetries.get(state.zoneId, 0) >= 6) return;
    this.#zoneRetries.set(state.zoneId, (this.#zoneRetries.get(state.zoneId) ?? 0) + 1);
    if (this.#zoneRetryTimers.has(state.zoneId)) clearTimeout(this.#zoneRetryTimers.get(state.zoneId));
    const interval = (typeof window !== "undefined" && Number(window.UNINUS_ZONE_RETRY_MS)) || 10_000;
    this.#zoneRetryTimers.set(state.zoneId, setTimeout(() => {
      this.#zoneRetryTimers.delete(state.zoneId);
      const current = this.#zoneRequestOwner(state);
      if (this.isConnected && !state.saved && !this.#zoneFlights.has(state.zoneId) && current()) {
        void this.#loadZoneThresholds(state);
      }
    }, interval));
  }

  async #saveZoneThresholds(state) {
    if (!this.#zoneEditing(state) || state.blocked || !this.#zoneDraftIsDirty(state) || this.#zoneValidation(state)) return;
    const saved = state.saved;
    const changes = this.#zoneChanges(state);
    const alarms = this.#zoneAlarmValues(state);
    const current = this.#zoneRequestOwner(state);
    this.#zoneFlights.set(state.zoneId, state);
    text(state.notice, "正在套用並讀回共用門檻…");
    this.#renderZoneThresholdsControls(state);
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      const rows = await loadedEntryRows(callWS, this.#config.entry_id ?? null);
      if (!current()) return;
      const entry = entryForZoneId(rows, state.zoneId);
      if (!current()) return;
      if (entry !== saved.entry) throw settingsError("scope_changed");
      const readback = await applySettings(callWS, entry, saved, { zones: [{ id: state.zoneId, ...changes }] }, current);
      if (!current()) return;
      const readZone = readback.zones.find((z) => z.id === state.zoneId);
      const actualAlarms = readZone && alarmPatchFields(readZone);
      if (!readZone || readback.source_snapshot !== saved.source_snapshot ||
          (Object.hasOwn(changes, "refill") && !sameJson(readZone.refill, changes.refill)) ||
          (Object.hasOwn(changes, "refill_delay_seconds") && readZone.refill_delay_seconds !== changes.refill_delay_seconds) ||
          (Object.hasOwn(changes, "alarm_delay_seconds") && !!(readZone.alarm || readZone.high_alarm) &&
           actualAlarms.alarm_delay_seconds !== changes.alarm_delay_seconds) ||
          !ALARM_FIELDS.every(({ level, flag }) => alarms[level] === actualAlarms[level] && alarms[flag] === actualAlarms[flag])) {
        throw settingsError("readback_required");
      }
      state.saved = { entry, revision: readback.revision, source_snapshot: readback.source_snapshot,
        refill: readZone.refill, refill_delay_seconds: readZone.refill_delay_seconds, ...actualAlarms };
      state.draft = null;
      text(state.notice, "已儲存並重新讀回確認。");
      this.#applyZoneValues(state);
    } catch (error) {
      if (current()) {
        if (["scope_changed", "entry_not_loaded", "ambiguous_entry"].includes(error?.code)) {
          state.saved = state.draft = null;
          this.#applyZoneValues(state);
        }
        state.blocked = true;
        text(state.notice, settingsMessage(error, "無法確認是否已套用；請重新展開並核對。"));
      }
    } finally {
      this.#finishZoneFlight(state);
    }
  }

  #zoneCancelDraft(state) {
    state.draft = null;
    if (!state.blocked) text(state.notice, "");
    this.#applyZoneValues(state);
    this.#renderZoneThresholdsControls(state);
  }

  #createZoneThresholds(zone, section, grid) {
    const details = element("details", "zone-thresholds");
    const summary = element("summary");
    summary.setAttribute("aria-label", "共用門檻，展開或收折");
    const summaryLabel = element("span", "summary-label");
    text(summaryLabel, "共用門檻");
    const chipRefill = element("span", "chip");
    const chipRefillKey = element("span", "chip-k");
    text(chipRefillKey, "補水");
    const chipRefillValue = element("span");
    chipRefill.append(chipRefillKey, chipRefillValue);
    const chipAlarm = element("span", "chip");
    const chipAlarmKey = element("span", "chip-k");
    text(chipAlarmKey, "低告警");
    const chipAlarmValue = element("span");
    chipAlarm.append(chipAlarmKey, chipAlarmValue);
    const caret = element("span", "caret");
    caret.setAttribute("aria-hidden", "true");
    text(caret, "▾");
    const chipHighAlarm = element("span", "chip");
    const chipHighAlarmKey = element("span", "chip-k");
    text(chipHighAlarmKey, "高告警");
    const chipHighAlarmValue = element("span");
    chipHighAlarm.append(chipHighAlarmKey, chipHighAlarmValue);
    summary.append(summaryLabel, chipRefill, chipAlarm, chipHighAlarm, caret);
    const panel = element("div", "zone-thresholds-panel");
    const makeGauge = (group, sides) => {
      const wrap = element("div", "gauge-wrap");
      wrap.dataset.gauge = group;
      const band = element("div", "gauge");
      band.setAttribute("aria-hidden", "true");
      wrap.append(band);
      const chips = {};
      for (const { side } of sides) {
        const chip = element("span", "gchip");
        chip.dataset.chip = `${group}:${side}`;
        chip.setAttribute("aria-hidden", "true");
        text(chip, "—");
        wrap.append(chip);
        chips[side] = chip;
      }
      const grips = {};
      for (const { side, label } of sides) {
        const grip = element("div", "grip");
        grip.dataset.grip = `${group}:${side}`;
        grip.setAttribute("role", "slider");
        grip.setAttribute("tabindex", "-1");
        grip.setAttribute("aria-disabled", "true");
        grip.setAttribute("aria-label", `${zone.name} · ${label}`);
        grip.setAttribute("aria-valuemin", "0");
        grip.setAttribute("aria-valuemax", "0");
        grip.setAttribute("aria-valuenow", "0");
        grip.setAttribute("aria-orientation", "horizontal");
        wrap.append(grip);
        grips[side] = grip;
      }
      const edgeMin = element("span", "g-edge");
      text(edgeMin, "0");
      const edgeMax = element("span", "g-edge max");
      wrap.append(edgeMin, edgeMax);
      return { wrap, band, chips, grips, gripList: [grips.lo, grips.hi], edgeMax, sides };
    };
    const legendRow = (items) => {
      const row = element("p", "zone-legend");
      const caption = element("span");
      text(caption, "色帶：");
      row.append(caption);
      for (const [dot, label] of items) {
        const marker = element("i", dot);
        marker.setAttribute("aria-hidden", "true");
        const span = element("span");
        text(span, label);
        row.append(marker, span);
      }
      return row;
    };
    const makeGroup = (name, title, gauge, legend) => {
      const section = element("section", "tg-group");
      section.dataset.group = name;
      const heading = element("h3");
      text(heading, title);
      const pill = element("span", "dirty-pill");
      text(pill, "未儲存");
      pill.hidden = true;
      heading.append(pill);
      section.append(heading, gauge.wrap, legend);
      return { section, pill };
    };
    const refillGauge = makeGauge("refill", [
      { side: "lo", label: "補水下限" }, { side: "hi", label: "補水上限" }]);
    const alarmGauge = makeGauge("alarm", [
      { side: "lo", label: "低告警門檻" }, { side: "hi", label: "高告警門檻" }]);
    const refillGroup = makeGroup("refill", "補水門檻（m）", refillGauge,
      legendRow([["zr", "低於下限·需補水"], ["za", "帶內·維持"], ["zr", "高於上限·過補"]]));
    const alarmGroup = makeGroup("alarm", "告警門檻（m）", alarmGauge,
      legendRow([["zr", "低於低告警"], ["zg", "安全區間"], ["zr", "高於高告警"]]));
    const makeDelay = (key, label) => {
      const input = element("input");
      input.type = "number";
      input.min = "0";
      input.step = "1";
      input.id = `zt-${zone.id}-${key}`;
      input.setAttribute("aria-label", `${zone.name} · ${label}`);
      const row = element("div", "zone-thresholds-row");
      const labelEl = element("label");
      labelEl.htmlFor = input.id;
      text(labelEl, label);
      const output = element("output");
      output.htmlFor = input.id;
      text(output, "秒");
      row.append(labelEl, input, output);
      return { input, output, row };
    };
    const refillDelay = makeDelay("refill-delay", "補水延遲");
    refillGroup.section.append(refillDelay.row);
    const alarmSides = element("div", "alarm-sides");
    const alarms = ALARM_FIELDS.map((fields, index) => {
      const { direction, level, flag } = fields;
      const side = index === 0 ? "lo" : "hi";
      const label = element("label", "zone-alarm-enable");
      const checkbox = element("input");
      checkbox.type = "checkbox";
      const caption = element("span");
      text(caption, `啟用${direction}液位告警`);
      label.append(checkbox, caption);
      const clear = element("button");
      clear.type = "button";
      clear.setAttribute("aria-label", `清除${direction}告警門檻`);
      text(clear, "清除");
      const holder = element("span", "alarm-side");
      holder.append(label, clear);
      alarmSides.append(holder);
      const chip = index === 0 ? chipAlarmValue : chipHighAlarmValue;
      const chipOff = element("span", "chip-k");
      text(chipOff, "停用");
      chip.parentNode.append(chipOff);
      return { ...fields, checkbox, caption, side, grip: alarmGauge.grips[side], gaugeChip: alarmGauge.chips[side], chip, chipOff, clear };
    });
    const alarmDelay = makeDelay("alarm-delay", "告警延遲");
    alarmGroup.section.append(alarmSides, alarmDelay.row);
    const help = element("p", "zone-thresholds-help");
    text(help, "每區共用；儲存後重新讀回。高、低液位告警各自啟用，停用時保留門檻；延遲 0 為立即，違規須持續超過延遲秒數才觸發告警或自動補水。");
    const actions = element("div", "zone-thresholds-actions");
    const notice = element("span", "zone-thresholds-notice");
    notice.setAttribute("role", "status");
    const cancel = element("button");
    cancel.type = "button";
    text(cancel, "取消修改");
    const save = element("button", "save");
    save.type = "button";
    text(save, "儲存共用門檻");
    actions.append(notice, cancel, save);
    const validation = element("p", "zone-thresholds-help");
    validation.setAttribute("role", "status");
    panel.append(refillGroup.section, alarmGroup.section, help, validation, actions);
    details.append(summary, panel);
    section.insertBefore(details, grid);

    const state = {
      zoneId: zone.id,
      details, summaryLabel, chipRefillValue, alarms, refillDelay, alarmDelay,
      refillGauge, alarmGauge, refillPill: refillGroup.pill, alarmPill: alarmGroup.pill,
      notice, validation, cancel, save,
      epoch: 0, inventory: zoneInventoryKey(zone),
      saved: null, draft: null,
    };

    for (const [group, gauge] of [["refill", refillGauge], ["alarm", alarmGauge]]) {
      for (const { side } of gauge.sides) {
        this.#attachGaugeGestures(state, group, side, gauge.grips[side], gauge.chips[side], gauge.band);
      }
    }
    for (const { grip, clear, level, flag } of alarms) {
      clear.addEventListener("click", () => {
        if (!this.#zoneEditing(state) || clear.disabled) return;
        const draft = this.#ensureDraft(state);
        draft[level] = null;
        delete draft[flag];
        if (this.shadowRoot.activeElement === clear) grip.focus({ preventScroll: true });
        this.#renderZoneThresholdsControls(state);
      });
    }
    for (const { checkbox, flag } of alarms) checkbox.addEventListener("change", () => {
      if (!this.#zoneEditing(state) || checkbox.disabled) return;
      this.#ensureDraft(state)[flag] = checkbox.checked;
      this.#renderZoneThresholdsControls(state);
    });
    for (const [control, field] of [[refillDelay, "refill_delay_seconds"], [alarmDelay, "alarm_delay_seconds"]]) {
      control.input.addEventListener("input", () => {
        if (!this.#zoneEditing(state) || control.input.disabled) return;
        this.#ensureDraft(state)[field] = control.input.valueAsNumber;
        this.#renderZoneThresholdsControls(state);
      });
    }
    cancel.addEventListener("click", () => this.#zoneCancelDraft(state));
    save.addEventListener("click", () => void this.#saveZoneThresholds(state));
    details.addEventListener("toggle", () => {
      if (details.open) void this.#loadZoneThresholds(state);
      else this.#resetZoneSettings(state);
      this.#renderZoneThresholdsControls(state);
    });
    return state;
  }

  #newPanel(tankId, role, slot) {
    const host = element("div", "action-slot");
    host.dataset.manualRole = role;
    const output = element("strong");
    const details = element("section");
    details.dataset.controlDetails = role;
    const phase = element("span");
    const statusRow = element("div", "manual-status-row");
    if (role === "alarm") statusRow.append(phase);
    const requested = element("div");
    const timing = element("div");
    const message = element("div", "manual-message");
    message.setAttribute("role", "status");
    const panel = { tankId, role, host, output, details, phase, requested, timing, message,
      tankHost: slot.host, readout: slot.readout, detailsToggle: slot.pill };
    // Alarms remain display-only except for a contextual fault reset.
    panel.buttons = Object.fromEntries((role === "refill" ? ACTIONS : ["reset"]).map((action) => {
      const control = button(`btn-${action}`);
      control.dataset.action = action;
      control.addEventListener("click", () => void this.#press(panel, action));
      if (action === "reset") {
        text(control, role === "alarm" ? ALARM_RESET_LABEL : ACTION_LABEL.reset);
        statusRow.append(control);
      } else {
        // The icon is selected from two static SVG fragments, never entity data.
        const icon = action === "start" ? '<path d="m8 5 11 7-11 7Z"/>' : '<rect x="6" y="6" width="12" height="12" rx="1"/>';
        control.innerHTML = `<svg class="action-icon" aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icon}</svg>`;
        const label = element("span");
        text(label, ACTION_LABEL[action]);
        control.append(label);
        host.append(control);
      }
      return [action, control];
    }));
    if (role === "refill") {
      panel.pending = element("div", "manual-pending");
      panel.fault = element("div", "manual-fault");
      host.append(panel.pending, panel.fault, message);
    }
    if (role !== "refill") details.append(output);
    details.append(statusRow);
    if (role === "alarm") details.append(message);
    if (role === "refill") details.append(timing);
    else details.append(requested, timing);
    return panel;
  }

  #updatePanel(panel, binding) {
    const { status } = binding ?? {};
    if (panel.key !== binding?.key) {
      panel.key = binding?.key;
      panel.feedback = undefined;
      panel.rejected = false;
      panel.startWait = undefined;
    }
    const stopKey = stopObservation(binding);
    if (panel.stopOwner?.key !== stopKey) panel.stopOwner = stopKey ? { key: stopKey } : undefined;
    if (panel.startWait && status && panel.startWait.status !== binding.statusKey) panel.startWait = undefined;
    this.#observeStart(panel, binding);
    const { role } = panel;
    const buttons = panel.buttons;
    const focused = this.shadowRoot.activeElement;
    const active = status?.actual === "on" || status?.actual === "unknown" || status?.requested === "on" ||
      status?.pending_on || status?.pending_off || ["starting", "running", "stopping", "fault", "unknown"].includes(status?.phase);
    const reason = !this.#operationView() ? "編輯預覽不能操作設備" :
      !binding ? "未提供受控按鈕（尚未啟用或無法讀取）" : !status ? "無法取得控制狀態" : "目前不可操作";
    if (role === "refill") {
      const { stop } = buttons;
      const startBusy = this.#busy(panel, "start", binding?.buttons.start);
      const stopBusy = this.#busy(panel, "stop", binding?.buttons.stop);
      const stopping = !!binding && (active || !status || startBusy || stopBusy || this.#startInterlocks.has(manualSlot(panel)));
      const actionAllowed = (action) => !!binding && this.#allowed(panel, binding, action);
      for (const action of ACTIONS) {
        const control = buttons[action];
        let disabled = !actionAllowed(action);
        if (action === "start") disabled = disabled || stopping;
        if (action === "stop") disabled = disabled || !stopping;
        if (action === "reset") disabled = disabled || !status?.fault;
        if (control.disabled !== disabled) control.disabled = disabled;
        control.title = disabled ? reason : "";
        control.hidden = action === "reset" && (status?.phase !== "fault" || !status.fault || !binding?.buttons.reset);
      }
      if (Object.values(buttons).includes(focused) && (focused.disabled || focused.hidden)) {
        // Never land on Start as a side effect of a focused Stop or Reset retiring.
        (stopping && !stop.disabled ? stop : panel.readout).focus({ preventScroll: true });
      }
      const pendingList = [status?.pending_on && "開", status?.pending_off && "關"].filter(Boolean);
      text(panel.pending, pendingList.length ? `待處理：${pendingList.join("／")}` : "");
      text(panel.fault, status?.fault ? `故障：${Object.hasOwn(FAULT_TEXT, status.fault) ? FAULT_TEXT[status.fault] : "未知"}` : "");
      text(panel.message, panel.feedback ? panel.feedback.action === "stop" ? "正在送出停止請求…" : "正在送出按鈕請求…" :
        panel.rejected ? "未確認按鈕請求。" : panel.startWait ? "等待狀態更新…" : "");
    } else {
      const { reset } = buttons;
      reset.hidden = status?.phase !== "fault" || !status.fault || status.fault === "restart_required" || !binding?.buttons.reset;
      const disabled = reset.hidden || !this.#allowed(panel, binding, "reset");
      if (reset.disabled !== disabled) reset.disabled = disabled;
      reset.title = disabled ? reason : "";
      if (focused === reset && disabled) panel.detailsToggle.focus({ preventScroll: true });
      if (reset.hidden) panel.rejected = false;
      text(panel.message, panel.feedback ? "正在送出警報故障清除請求…" :
        panel.rejected ? "未確認警報故障已清除。" : "");
    }
    const actual = binding ? REPORT[status?.actual ?? "unknown"] : "未提供";
    text(panel.output, `${OUTPUT[role]}：${actual}`);
    text(panel.phase, `狀態：${status ? PHASE_LABEL[status.phase] : reason}`);
    text(panel.requested, `要求：${REPORT[status?.requested ?? "unknown"]}`);
    text(panel.timing, status ? `運轉上限：${status.max_runtime_seconds} 秒` : "運轉上限：未知");

    return status;
  }

  #newTank(tank) {
    const host = element("article", "tank");
    host.dataset.tankId = tank.id;
    const header = element("header", "flex tank-top");
    const dropicon = element("span", "dropicon");
    dropicon.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#08B4EE" d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></svg>';
    const titleBlock = element("div", "tank-title");
    const title = element("h3");
    const policy = element("span", "dim auto-policy");
    titleBlock.append(title, policy);
    const pill = button("pill diagnostics-toggle");
    header.append(dropicon, titleBlock, pill);
    const measurement = element("div", "readout");
    const readout = button("level");
    const vessel = element("span", "vessel");
    vessel.setAttribute("role", "meter");
    vessel.setAttribute("aria-valuemin", "0");
    // Glass-cylinder gauge (proposal B). Layer order inside the vessel:
    // vclip (cylinder clip) holds water and its surface; sheen, rim and the
    // pour stream sit above the clip; threshold markers are appended after.
    // `.ripple` stays the surface element so its animation contract holds.
    const vclip = element("span", "vclip");
    const water = element("span", "water");
    const ripple = element("span", "ripple");
    ripple.append(element("span", "vortex"), element("span", "sr"), element("span", "sr s2"));
    water.append(element("span", "bub b1"), element("span", "bub b2"), ripple);
    vclip.append(water);
    vessel.append(vclip, element("span", "sheen"), element("span", "stream"), element("span", "rim"));
    const markers = REFILL_MARKERS.map(({ kind, key, caption }) => {
      const line = element("span", `vessel-marker ${kind}`);
      line.setAttribute("aria-hidden", "true");
      const connector = element("span", `marker-connector ${kind}`);
      connector.setAttribute("aria-hidden", "true");
      const label = element("span", `marker-label ${kind}`);
      label.setAttribute("aria-hidden", "true");
      vessel.append(line, connector, label);
      return { kind, key, caption, line, connector, label };
    });
    const reading = element("span", "reading");
    const value = element("span", "value");
    const unit = element("small");
    text(unit, " m");
    const relation = element("span", "dim relation");
    reading.append(value, unit, relation);
    readout.append(reading);
    measurement.append(vessel, readout);
    const rangeMessage = element("p", "dim range-warning");
    const shared = element("div", "tank-alarm-group");
    const sharedTitle = element("p");
    const sharedMember = element("p");
    const sharedOutput = element("p");
    const sharedSources = element("p");
    shared.append(sharedTitle, sharedMember, sharedOutput, sharedSources);
    const commands = element("div", "commands");
    const stopAlarm = button("btn-stop-alarm");
    text(stopAlarm, "停止告警");
    stopAlarm.hidden = true;
    const autoMode = element("div", "auto-mode");
    const dip = button("mode-switch");
    dip.setAttribute("role", "switch");
    const dipLabel = element("span", "mode-label");
    const track = element("span", "switch-track");
    track.setAttribute("aria-hidden", "true");
    dip.append(dipLabel, track);
    const autoReload = button();
    text(autoReload, "讀取自動設定");
    const autoStatus = element("span", "dim");
    const autoFeedback = element("span", "dim");
    autoFeedback.setAttribute("role", "status");
    autoMode.append(dip);
    header.append(autoMode);
    const diagnostics = element("div", "diagnostics");
    diagnostics.id = `details-${tank.id}`;
    diagnostics.hidden = true;
    pill.title = "詳細狀態";
    pill.setAttribute("aria-controls", diagnostics.id);
    pill.setAttribute("aria-expanded", "false");
    pill.addEventListener("click", () => {
      diagnostics.hidden = !diagnostics.hidden;
      pill.setAttribute("aria-expanded", String(!diagnostics.hidden));
    });
    const range = element("p", "dim");
    const previewRows = new Map([...PREVIEW_TYPES.keys()].filter((kind) => kind !== "refill_preview").map((kind) => {
      const node = button();
      node.addEventListener("click", () => moreInfo(node, node.dataset.entity));
      return [kind, node];
    }));
    host.append(header, measurement, rangeMessage, commands, diagnostics);
    diagnostics.hidden = !this.#config.show_details;
    pill.setAttribute("aria-expanded", String(!diagnostics.hidden));
    const slot = { host, title, policy, pill, readout, vessel, water, markers, value, unit, relation,
      range, rangeMessage, shared, sharedTitle, sharedMember, sharedOutput, sharedSources,
      previewRows, autoMode, dip, dipLabel, autoReload, autoStatus, autoFeedback, stopAlarm };
    dip.addEventListener("click", () => slot.toggleAuto());
    stopAlarm.addEventListener("click", () => slot.stopAlarmAction?.());
    autoReload.addEventListener("click", () => slot.reloadAuto());
    readout.addEventListener("click", () => moreInfo(readout, slot.entity));
    const roles = new Map();
    for (const role of ROLES) roles.set(role, this.#newPanel(tank.id, role, slot));
    slot.roles = roles;
    commands.append(roles.get("refill").host, stopAlarm);
    diagnostics.append(range, autoStatus, autoFeedback, autoReload, ...previewRows.values(), shared, ...[...roles.values()].map(({ details }) => details));
    return slot;
  }

  #displayZones(states) {
    const config = this.#config;
    return scopedZones(states, config).filter(zone => !config.zone_ids.length || config.zone_ids.includes(zone.id)).map(zone => ({
      ...zone,
      tanks: sortedByOrder(zone.tanks.filter(tank => !config.tank_ids.length || config.tank_ids.includes(tank.id)), config.tank_order),
    })).filter(zone => zone.tanks.length);
  }

  async #loadGroupLabels(owner) {
    // An absent HA level entity does not remove the tank from tenant settings.
    // Only the existing admin settings channel may fill in such labels.
    owner.groupLabels = new Map();
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      for (const entry of owner.entries ?? []) {
        const { zones } = await getSettings(callWS, entry);
        if (this.#autoOwner !== owner) return;
        for (const { tanks } of zones) {
          for (const { id, name } of tanks) owner.groupLabels.set(id, name);
        }
      }
      this.#render();
    } catch { /* Keep the stable ID fallback; label lookup must not gate equipment. */ }
  }

  #render() {
    if (!this.isConnected || !this.#configured) return;
    const states = this.#hass?.states;
    this.#shell.toggleAttribute("data-dark", this.#hass?.themes?.darkMode === true);
    const allZones = scopedZones(states ?? {}, this.#config);
    const zones = this.#displayZones(states ?? {});
    const allTanks = allZones.flatMap((zone) => zone.tanks);
    const visibleTanks = zones.flatMap((zone) => zone.tanks);
    const visible = new Set(visibleTanks.map(({ id }) => id));
    const inScope = (group) => Object.keys(group.members).some((tankId) => visible.has(tankId));
    this.#groupProjections = projectedAlarmGroups(allTanks, states ?? {});
    for (const [id, group] of this.#groupProjections) if (!inScope(group)) this.#groupProjections.delete(id);
    this.#syncAutoOwner(visibleTanks);
    this.#globalAlarmCount = 0;
    this.#globalRunningCount = 0;
    const scopeHidden = allZones.some((zone) => zone.tanks.length) && zones.length === 0;
    this.#notice.hidden = zones.length > 0;
    text(this.#notice, states ? (scopeHidden
      ? "目前顯示範圍未包含任何水桶；請在卡片編輯器調整顯示範圍。"
      : "沒有可顯示的水桶。") : "正在載入總覽卡片…");
    const unscaled = zones.flatMap((zone) => zone.tanks)
      .map((tank) => displayFrom(tank.entity, states[tank.entity]))
      .filter((display) => display?.scale === undefined).length;
    this.#scaleHint.hidden = !(zones.length && unscaled);
    text(this.#scaleHint, unscaled
      ? `${unscaled} 桶尚未設定水位量程；請在卡片編輯器的「每桶量程」設定並套用後，水位與共用門檻才會顯示及生效。`
      : "");
    const labels = new Map(allTanks.map(({ id, name }) => [id, name]));
    // Member labels read the FULL (unscoped) state map — a scoped card still
    // needs the other zones' tank names for farm group projections.
    for (const zone of zonesFrom(states ?? {})) {
      for (const tank of zone.tanks) if (!labels.has(tank.id)) labels.set(tank.id, tank.name);
    }
    const groups = new Map(this.#groupProjections);
    const overrides = this.#autoOwner?.groupOverrides;
    const projectedMembers = new Set([...groups.values()].flatMap(({ members }) => Object.keys(members)));
    for (const [id, { baseline, value }] of overrides ?? []) {
      const projection = groups.get(id);
      // Verified RPC feedback bridges the projection lag, but never replaces a
      // newer sensor change or a different member binding.
      if (!sameJson(projection, baseline)) overrides.delete(id);
      else if (inScope(value) && (projection ? groupBinding(projection) === groupBinding(value) :
        !Object.keys(value.members).some((tankId) => projectedMembers.has(tankId)))) groups.set(id, value);
    }
    const disconnected = this.#hass?.connected === false || this.#hass?.connection?.connected === false;
    const unreadable = new Set(allTanks.filter(({ entity }) => {
      const depth = depthFrom(states[entity]);
      return !depth || depth.value < 0;
    }).map(({ id }) => id));
    for (const [id, group] of groups) {
      const missing = Object.keys(group.members).filter((tankId) => unreadable.has(tankId));
      // A level update can arrive before the controller republishes its member
      // snapshot. Do not show it as healthy in the meantime or infer output OFF.
      if (disconnected || missing.length) groups.set(id, { ...group, actual: disconnected ? "unknown" : group.actual,
        members: { ...group.members, ...Object.fromEntries(missing.map((tankId) => [tankId, "source_unavailable"])) } });
    }
    const owner = this.#autoOwner;
    if (owner?.entries?.size && !owner.groupLabels && [...groups.values()].some(({ members }) =>
      Object.keys(members).some((id) => !labels.has(id)))) void this.#loadGroupLabels(owner);
    for (const [id, name] of owner?.groupLabels ?? []) if (!labels.has(id)) labels.set(id, name);
    this.#updateCards(zones, states ?? {}, groups, labels);
  }

  #updateCards(zones, states, groups, labels) {
    let faultCount = 0;
    let unknownCount = 0;
    const focused = this.shadowRoot.activeElement;
    const manual = manualFrom(states);
    const previews = previewsFrom(states);
    const displays = new Map(zones.flatMap((zone) => zone.tanks.map(({ id, entity }) => [id, displayFrom(entity, states[entity])])));
    const nextPanels = new Map();
    const nextZones = new Map();
    const byMember = new Map([...groups.values()].flatMap((group) => Object.keys(group.members).map((id) => [id, group])));
    for (const zone of zones) {
      let current = this.#zones.get(zone.id);
      if (!current) {
        const section = element("section", "zone");
        section.dataset.zoneId = zone.id;
        const head = element("header", "zone-head flex");
        const group = element("div");
        const heading = element("h2");
        const count = element("p", "dim");
        const pill = element("span", "pill");
        const grid = element("div", "tanks");
        group.append(heading, count);
        head.append(group, pill);
        section.append(head, grid);
        current = { section, heading, count, pill, grid, tiles: new Map() };
        current.thresholds = this.#createZoneThresholds(zone, section, grid);
      }
      const zoneKey = zoneInventoryKey(zone);
      if (current.thresholds.inventory !== zoneKey) {
        this.#resetZoneSettings(current.thresholds);
        current.thresholds.inventory = zoneKey;
      }
      for (const gauge of [current.thresholds.refillGauge, current.thresholds.alarmGauge]) {
        for (const { side, label } of gauge.sides) {
          gauge.grips[side].setAttribute("aria-label", `${zone.name} · ${label}`);
        }
      }
      for (const { checkbox, caption } of current.thresholds.alarms) checkbox.setAttribute("aria-label", `${zone.name} · ${caption.textContent}`);
      text(current.heading, zone.name);
      text(current.count, `${zone.tanks.length} 桶 · 水位單位 m`);
      const nextTiles = new Map();
      const reports = [];
      for (const tank of zone.tanks) {
        const slot = current.tiles.get(tank.id) ?? this.#newTank(tank);
        slot.entity = tank.entity;
        nextTiles.set(tank.id, slot);
        nextPanels.set(tank.id, slot.roles);
        const state = states[tank.entity];
        const display = displays.get(tank.id);
        const depth = depthFrom(state);
        const available = previews.get(previewKey(zone.id, tank.id));
        const band = states[available?.get("refill_preview")]?.state;
        const low = display.low_alarm_enabled === false ? undefined : states[available?.get("low_level_alarm")]?.state;
        const high = display.high_alarm_enabled === false ? undefined : states[available?.get("high_level_alarm")]?.state;
        const byRole = manual.get(tank.id);
        const shared = byMember.get(tank.id);
        slot.shared.hidden = !shared;
        if (shared) {
          text(slot.sharedTitle, `共用告警：${shared.name}`);
          text(slot.sharedMember, `本桶${memberLabel(shared.members[tank.id])}`);
          text(slot.sharedOutput, groupOutput(shared));
          text(slot.sharedSources, groupSources(shared, labels));
        }
        // A group member's per-tank alarm output is owned by the group (the
        // alarm_switch binding is exclusive per tank), so the redundant
        // alarm-output block is hidden; the projection above carries the status.
        slot.roles.get("alarm").details.hidden = !!shared;
        // The demanding member's vessel pulses red while it drives the output.
        slot.vessel.classList.toggle("group-trigger",
          Array.isArray(shared?.demanding) && shared.demanding.includes(tank.id));
        const refillBinding = this.#binding(slot.roles.get("refill"), tank, byRole?.get("refill"));
        const alarmBinding = shared ? undefined : this.#binding(slot.roles.get("alarm"), tank, byRole?.get("alarm"));
        const refill = this.#updatePanel(slot.roles.get("refill"), refillBinding);
        const auto = this.#autoView(slot, tank, refillBinding, alarmBinding, shared);
        const refillPanel = slot.roles.get("refill");
        const bound = refillPanel.key !== undefined;
        const autoRefill = auto?.refill_status;
        const manualPill = refill ? refill.phase === "running" && refill.actual === "on" ? "補水中" :
          refill.phase === "idle" && refill.actual === "unknown" ? "輸出未知" :
            refill.phase === "idle" && refillPanel.startWait ? "等候回報" : PHASE_LABEL[refill.phase] :
          bound ? "回報未知" : "未提供";
        // Automatic-only bindings have no manual entity, but can still report
        // confirmed OFF, an in-flight command, or a fault. An unowned role may
        // still have genuine manual feedback, so preserve that fallback.
        let pill = !autoRefill || autoRefill === "not_configured" || autoRefill === "disabled" ? manualPill :
          autoRefill === "on" ? "補水中" : autoRefill === "off" ? "待命" : autoReport(autoRefill);
        const running = pill === "補水中";
        text(slot.title, tank.name);
        text(slot.value, depth?.shown ?? "—");
        slot.unit.hidden = !depth;
        slot.readout.setAttribute("aria-label", `${tank.name} · ${depth ? `${depth.shown} m` : UNAVAILABLE}`);
        slot.readout.title = "開啟水位詳細資訊";
        updateGauge(slot, depth, display, running, this.#config);
        const relationText_ = high === "on" && depth ? "高液位告警中" : relationText(depth, display, band, low);
        slot.relation.textContent = relationText_;
        slot.relation.dataset.tone = relationText_.includes("未觸發") ? "limit" : /告警|↓ 達|↓ 低/.test(relationText_) ? "alarm"
          : /門檻/.test(relationText_) ? "limit" : "unknown";
        const alarmOn = low === "on";
        slot.host.toggleAttribute("data-low-level-active", alarmOn);
        slot.host.toggleAttribute("data-high-level-active", high === "on");
        if (alarmOn || high === "on") this.#globalAlarmCount += 1;
        for (const [kind, control] of slot.previewRows) {
          const flag = kind === "low_level_alarm" ? "low_alarm_enabled" : kind === "high_level_alarm" ? "high_alarm_enabled" : undefined;
          const alarmDisabled = flag && display[flag] === false;
          const entity = alarmDisabled ? undefined : available?.get(kind);
          const isRefill = kind === "refill_preview";
          const label = isRefill ? REFILL_LABEL[band] ?? (display.refill ? REFILL_LABEL.unavailable : "補水門檻未設定") :
            kind === "low_level_alarm" ? (alarmDisabled && display.alarm ? "低液位告警已停用" : alarmPreviewLabel("低", low, display.alarm)) :
              (alarmDisabled && display.highAlarm ? "高液位告警已停用" : alarmPreviewLabel("高", high, display.highAlarm));
          text(control, label);
          if (entity) {
            control.dataset.entity = entity;
            control.dataset.previewKind = kind;
          } else {
            delete control.dataset.entity;
            delete control.dataset.previewKind;
            if (this.shadowRoot.activeElement === control) slot.readout.focus({ preventScroll: true });
          }
          control.disabled = !entity;
          control.hidden = kind === "high_level_alarm" && !entity && !display.highAlarm;
        }
        const alarmPanel = slot.roles.get("alarm");
        const alarm = this.#updatePanel(alarmPanel, alarmBinding);
        const hasFault = !!(refill?.fault || alarm?.fault);
        const hasUnknown = refill?.phase === "unknown" || alarm?.phase === "unknown";
        if (hasFault) faultCount += 1;
        else if (hasUnknown) unknownCount += 1;
        if (alarm?.fault && !refill?.fault && pill !== "補水中") pill = "故障";
        else if (alarm?.phase === "unknown" && (pill === "待命" || pill === "未提供")) pill = "回報中斷";
        if (auto) {
          for (const [role, panel] of [["refill", refillPanel], ["alarm", alarmPanel]]) {
            if (shared && role === "alarm") continue;
            const reported = auto[`${role}_status`];
            text(panel.output, `${OUTPUT[role]}：${autoReport(reported)}`);
          }
        }
        const autoAlarm = auto?.alarm_status;
        if (!shared) reports.push(autoAlarm === "on" || autoAlarm === "off" ? autoAlarm :
          autoAlarm && autoAlarm !== "not_configured" ? "unknown" : alarmBinding ? alarm?.actual ?? "unknown" : undefined);
        text(slot.pill, pill);
        if (pill === "補水中") this.#globalRunningCount += 1;
        slot.pill.setAttribute("aria-label", `${pill}：詳細狀態`);
        slot.pill.classList.toggle("good", pill === "補水中");
        slot.pill.classList.toggle("high", hasFault);
        slot.pill.classList.toggle("wait", !!(refillPanel.startWait || refill?.pending_on || refill?.pending_off));
      }
      text(current.pill, reports.length ? zoneReport(reports) : "");
      current.pill.classList.toggle("high", reports.includes("on"));
      for (const [id, slot] of current.tiles) if (!nextTiles.has(id)) slot.host.remove();
      arrange(current.grid, [...nextTiles.values()].map((slot) => slot.host), this.shadowRoot.activeElement ?? focused);
      current.tiles = nextTiles;
      nextZones.set(zone.id, current);
    }
    for (const [id, zone] of this.#zones) if (!nextZones.has(id)) {
      this.#resetZoneSettings(zone.thresholds);
      zone.section.remove();
    }
    arrange(this.#layout, [...nextZones.values()].map((zone) => zone.section), this.shadowRoot.activeElement ?? focused);
    this.#zones = nextZones;
    this.#panels = nextPanels;
    for (const interlock of this.#startInterlocks.values()) {
      const { tankId, role } = interlock.flight;
      if (!nextPanels.get(tankId)?.has(role)) interlock.sawActivity = false;
    }

    const global = this.#global;
    if (global) {
      const alarmCount = this.#globalAlarmCount ?? 0;
      const runningCount = this.#globalRunningCount ?? 0;
      if (alarmCount > 0 || faultCount > 0 || unknownCount > 0) {
        text(global, [alarmCount && `告警中 ${alarmCount} 桶`, faultCount && `故障鎖定 ${faultCount} 桶`,
          unknownCount && `回報中斷 ${unknownCount} 桶`].filter(Boolean).join(" · "));
        global.dataset.state = "alarm";
      } else if (runningCount > 0) {
        text(global, `運轉中 ${runningCount} 桶`);
        global.dataset.state = "running";
      } else {
        text(global, "全部正常");
        global.dataset.state = "normal";
      }
      global.hidden = !zones.length;
    }
    for (const [, current] of nextZones) {
      if (!current.thresholds) continue;
      const zone = zones.find((z) => z.id === current.thresholds.zoneId);
      if (zone) {
        const first = displays.get(zone.tanks[0]?.id);
        const highAlarm = first?.highAlarm;
        current.thresholds.live = first ? { ...first,
          highAlarm: zone.tanks.every(({ id }) => sameJson(highAlarm, displays.get(id)?.highAlarm)) ? highAlarm : undefined } : undefined;
      }
      this.#renderZoneThresholdsControls(current.thresholds);
    }

  }
}

const EDITOR_TAG = `${TAG}-editor`;
// Entry IDs are ULIDs on current Core and 32-hex on older installs; zone and
// tank slots follow the same dual form (a zone entry's IDs are its entry and
// subentry IDs). Client-side validation only — the backend stays the gate.
const ENTRY_ID = /^(?:[0-9A-HJKMNP-TV-Z]{26}|[0-9a-f]{32})$/;
const SETTINGS_ID = ENTRY_ID;
const REVISION = /^[0-9a-f]{64}$/;
const matchesId = (value, pattern) => typeof value === "string" && pattern.test(value) && value.trim() === value;
const validScale = (value) => value === null || (Number.isFinite(value) && value > 0);


function validReadPair(kind, value) {
  return value === null || (Array.isArray(value) && value.length === 2 &&
    Number.isFinite(value[0]) && Number.isFinite(value[1]) &&
    (kind !== "high_alarm" || writableNumber(value[0])) &&
    (kind === "refill" ? value[0] < value[1] : Number.isInteger(value[1]) && value[1] >= 0));
}

function validWriteRefill(value) {
  return validReadPair("refill", value) && (value === null || value.every(writableNumber));
}

// Core and the browser may round an unsafe integer before they can validate it.
const writableNumber = (value) => Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;

function settingsError(code) { return Object.assign(new Error(code), { code }); }

function readSettingsDto(value, entry) {
  const bad = () => { throw settingsError("invalid_readback"); };
  if (value?.version !== 1 || value.entry_id !== entry || !matchesId(value.revision, REVISION) ||
      !matchesId(value.source_snapshot, REVISION) || !Array.isArray(value.zones)) bad();
  const zonesSeen = new Set();
  const tanksSeen = new Set();
  const label = (name) => typeof name === "string" && name.trim();
  const zones = value.zones.map((zone) => {
    if (!matchesId(zone?.id, SETTINGS_ID) || zonesSeen.has(zone.id) || !label(zone.name) || !Array.isArray(zone.tanks)) bad();
    zonesSeen.add(zone.id);
    const { refill, alarm } = zone;
    const high_alarm = Object.hasOwn(zone, "high_alarm") ? zone.high_alarm : null;
    if (!validReadPair("refill", refill) || !validReadPair("alarm", alarm) || !validReadPair("high_alarm", high_alarm)) bad();
    const refill_delay_seconds = zone.refill_delay_seconds ?? 0;
    if (!Number.isInteger(refill_delay_seconds) || refill_delay_seconds < 0 || refill_delay_seconds > MAX_DELAY_SECONDS) bad();
    const tanks = zone.tanks.map((tank) => {
      if (!matchesId(tank?.id, SETTINGS_ID) || tanksSeen.has(tank.id) || !label(tank.name) || !validScale(tank.scale_max_m)) bad();
      tanksSeen.add(tank.id);
      return { id: tank.id, name: tank.name, scale_max_m: tank.scale_max_m };
    });
    for (const { flag } of ALARM_FIELDS) if (Object.hasOwn(zone, flag) && typeof zone[flag] !== "boolean") bad();
    return { id: zone.id, name: zone.name, refill, alarm, high_alarm, refill_delay_seconds, ...alarmPatchFields({ ...zone, high_alarm }), tanks };
  });
  return { revision: value.revision, source_snapshot: value.source_snapshot, zones };
}

const sameJson = (a, b) => JSON.stringify(a) === JSON.stringify(b);

const stableConfigKey = (config) => JSON.stringify({ ...config, zone_ids: scopeKey(config)[0], tank_ids: scopeKey(config)[1] },
  (_key, value) => value && typeof value === "object" && !Array.isArray(value) ?
    Object.fromEntries(Object.keys(value).sort().map((key) => [key, value[key]])) : value);
const scopeKey = (config) => [config.zone_ids.slice().sort(), config.tank_ids.slice().sort()];
const zoneInventoryKey = (zone) => JSON.stringify(zone.tanks.map(({ id, entity }) => [id, entity]).sort());

async function discoverSettingsEntry(callWS, preferred) {
  const rows = await callWS({ type: "config_entries/get", domain: DOMAIN });
  if (!Array.isArray(rows) || rows.some((row) => row?.domain !== DOMAIN || !matchesId(row.entry_id, ENTRY_ID))) {
    throw settingsError("entry_not_loaded");
  }
  if (preferred) {
    // A scoped card names its zone entry; a missing or unloaded pick is an
    // error the settings panel surfaces, never a silent fall back.
    const row = rows.find((item) => item.entry_id === preferred);
    if (!row || row.state !== "loaded") throw settingsError("entry_not_loaded");
    return row.entry_id;
  }
  if (rows.length > 1) throw settingsError("ambiguous_entry");
  if (!rows.length || rows[0].state !== "loaded") throw settingsError("entry_not_loaded");
  return rows[0].entry_id;
}

// Every operation resolves its entry from the loaded-entry rows once: a
// scoped card keeps its own entry, an unscoped card sees every loaded entry.
// extraEntryIds fold owner entries outside the display scope into the read:
// a farm entry owns cross-zone groups and owns no tanks, so a scoped card
// would otherwise never see the entry its group actions must target.
async function loadedEntryRows(callWS, scopedEntryId, extraEntryIds) {
  const rows = await callWS({ type: "config_entries/get", domain: DOMAIN });
  if (!Array.isArray(rows) || rows.some((row) => row?.domain !== DOMAIN || !matchesId(row.entry_id, ENTRY_ID))) {
    throw settingsError("entry_not_loaded");
  }
  const loaded = rows.filter((row) => row.state === "loaded" &&
    (!scopedEntryId || row.entry_id === scopedEntryId || extraEntryIds?.has(row.entry_id)));
  if (!loaded.length) throw settingsError("entry_not_loaded");
  return loaded;
}

// A zone entry's zone ID IS its entry ID. Legacy-format zone IDs are not
// entry IDs and fall back to single-entry discovery; an install with more
// than one legacy entry stays ambiguous instead of guessing a target.
function entryForZoneId(rows, zoneId) {
  const direct = rows.find((row) => row.entry_id === zoneId);
  if (direct) return direct.entry_id;
  if (rows.length > 1) throw settingsError("ambiguous_entry");
  return rows[0].entry_id;
}

async function getSettings(callWS, entry) {
  return readSettingsDto(await callWS({ type: `${DOMAIN}/config_get`, version: 1, entry_id: entry }), entry);
}

async function applySettings(callWS, entry, baseline, changes, current) {
  const result = await callWS({ type: `${DOMAIN}/config_save`, version: 1, entry_id: entry,
    if_revision: baseline.revision, if_source_snapshot: baseline.source_snapshot, changes });
  if (!current()) return;
  const saved = readSettingsDto(result, entry);
  const readback = await getSettings(callWS, entry);
  if (!current()) return;
  if (saved.revision === baseline.revision || !sameJson(saved, readback)) throw settingsError("readback_required");
  return readback;
}

const EDITOR_CSS = `
  :host { display:block; min-width:0; width:100%; }
  .settings { container:water-editor / inline-size; color:var(--primary-text-color,#143047); font-size:14px; line-height:1.45; }
  *, *::after, *::before { box-sizing:border-box; }
  p { margin:0; overflow-wrap:anywhere; }
  .dim,.note { color:var(--secondary-text-color,#5b7286); font-size:12px; line-height:1.5; }
  .note { margin:10px 2px; }
  .editor-section { min-width:0; margin-bottom:14px; }
  .editor-tabs { display:flex; flex-wrap:wrap; gap:0; border-bottom:1px solid var(--divider-color,#cddce7); margin:0 0 10px; }
  .editor-tabs button { flex:1 0 auto; appearance:none; background:transparent; border:none; border-bottom:2px solid transparent; padding:7px 4px 6px; color:var(--secondary-text-color,#5b7286); font-weight:600; }
  .editor-tabs button:hover:not([aria-selected=true]) { color:var(--primary-text-color,#143047); }
  .editor-tabs button[aria-selected=true] { border-bottom-color:var(--primary-color,#075f92); color:var(--primary-text-color,#143047); }
  .editor-tabs button:focus-visible { outline:2px solid var(--primary-color,#075f92); outline-offset:-2px; border-radius:4px; }
  .scale-zone { border:1px solid var(--divider-color,#cddce7); border-radius:10px; padding:2px 12px 8px; margin-bottom:9px; min-width:0; }
  .entry-select, .history-select { width:100%; padding:7px 8px; border:1px solid var(--divider-color,#cddce7); border-radius:8px; background:var(--card-background-color,#fff); color:var(--primary-text-color,#143047); font:inherit; }
  .scale-zone legend { font-size:12px; font-weight:700; color:var(--secondary-text-color,#5b7286); letter-spacing:.02em; padding:0 4px; }
  .scale-row { display:flex; align-items:center; gap:8px; padding:5px 0; }
  .scale-row .name { flex:1; min-width:0; overflow-wrap:anywhere; font-size:13px; }
  .scale-row input { flex:none; width:104px; }
  .scale-unit { flex:none; width:1.2em; text-align:center; font-size:12px; color:var(--secondary-text-color,#5b7286); opacity:.75; }
  .clear-btn { flex:none; width:24px; height:24px; padding:0; border:none; border-radius:50%; background:var(--secondary-background-color,#f1f5f8); color:var(--secondary-text-color,#5b7286); cursor:pointer; font-size:12px; line-height:1; display:inline-flex; align-items:center; justify-content:center; }
  .clear-btn:hover { color:var(--primary-text-color,#143047); background:var(--divider-color,#e8eef3); }
  .clear-btn[hidden] { display:inline-flex !important; visibility:hidden; }
  .scale-actions { display:flex; flex-wrap:wrap; gap:6px; margin-top:10px; justify-content:flex-end; }
  .scale-actions button { color:inherit; }
  .scale-actions button.apply { background:var(--primary-color,#075f92); border-color:var(--primary-color,#075f92); color:var(--text-primary-color,#fff); }
  .scale-status { min-height:1.45em; margin-top:6px; text-align:right; }
  .row { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:11px 0; border-top:1px solid #edf2f6; }
  .row:first-of-type { border-top:none; }
  .row .lbl { font-size:13px; font-weight:650; }
  .row .hint { font-size:12px; color:var(--secondary-text-color,#5b7286); margin-top:2px; line-height:1.45; }
  .switch-fallback, ha-switch { flex:none; }
  .switch-fallback { width:44px; height:24px; border-radius:999px; background:#cbd5df; border:none; position:relative; cursor:pointer; padding:0; }
  .switch-fallback.on, .switch-fallback[aria-checked=true] { background:var(--primary-color,#03a9f4); }
  .switch-fallback::after { content:""; position:absolute; top:3px; left:3px; width:18px; height:18px; border-radius:50%; background:#fff; transition:transform .15s; box-shadow:0 1px 3px rgba(0,0,0,.3); }
  .switch-fallback.on::after, .switch-fallback[aria-checked=true]::after { transform:translateX(20px); }
  .segmented { display:inline-flex; background:var(--secondary-background-color,#e8edf2); border-radius:10px; padding:3px; gap:3px; }
  .segmented button[role=radio] { appearance:none; border:none; background:transparent; cursor:pointer; font:inherit; font-size:12px; color:var(--secondary-text-color,#5b7286); padding:5px 12px; border-radius:8px; font-weight:600; white-space:nowrap; }
  .segmented button[aria-checked=true] { background:var(--primary-soft,color-mix(in srgb, var(--primary-color,#03a9f4) 16%, var(--card-background-color,#fff))); color:var(--primary-color,#075f92); }
  .accordion { border:1px solid var(--divider-color,#dce5ec); border-radius:14px; background:var(--card-background-color,#fff); margin-bottom:10px; overflow:hidden; }
  .accordion .acc-head { display:flex; align-items:center; gap:9px; width:100%; padding:11px 12px; background:transparent; border:none; cursor:pointer; font:inherit; text-align:left; color:inherit; }
  .accordion .chev { color:#4e6b7f; opacity:.8; transition:transform .18s; font-size:13px; font-weight:700; line-height:1; }
  .accordion.open .chev { transform:rotate(90deg); }
  .accordion .title { font-weight:650; font-size:13.5px; }
  .accordion .count { margin-left:auto; font-size:11px; color:var(--secondary-text-color,#5b7286); background:var(--secondary-background-color,#f1f5f8); padding:2px 8px; border-radius:999px; white-space:nowrap; }
  .accordion .count.all { background:#e3f3e5; color:#1e7a34; }
  .accordion .acc-body { display:none; border-top:1px solid #edf2f6; padding:4px 12px 10px; }
  .accordion.open .acc-body { display:block; }
  .zone-check { display:flex; align-items:center; gap:9px; padding:8px 0 6px; font-size:12.5px; font-weight:600; }
  .tank-list { margin-left:13px; border-left:2px solid #edf2f6; padding-left:11px; }
  .tank-list.dimmed { opacity:.55; }
  .chk-row { display:flex; align-items:center; gap:10px; padding:6px 0; font-size:13px; }
  .chk-row + .chk-row { border-top:1px dashed #eef3f7; }
  .tank-name { overflow-wrap:anywhere; }
  .chk-label { display:flex; align-items:center; gap:10px; flex:1; min-width:0; }
  .row-moves { display:flex; gap:4px; flex:none; }
  .move-btn { appearance:none; width:26px; height:26px; padding:0; border:1px solid #dde7ee; border-radius:8px; background:var(--card-background-color,#fff); color:var(--secondary-text-color,#5b7286); cursor:pointer; font:inherit; font-size:13px; line-height:1; }
  .move-btn:hover:not(:disabled) { color:var(--primary-color,#075f92); border-color:var(--primary-color,#075f92); }
  .move-btn:disabled { opacity:.35; cursor:default; }
  .move-btn:focus-visible { outline:2px solid var(--primary-color,#075f92); outline-offset:1px; }
  .order-reset { appearance:none; margin-top:10px; padding:6px 12px; border:1px solid #dde7ee; border-radius:8px; background:transparent; color:var(--secondary-text-color,#5b7286); cursor:pointer; font:inherit; font-size:12px; font-weight:600; }
  .order-reset:hover:not(:disabled) { color:var(--primary-color,#075f92); border-color:var(--primary-color,#075f92); }
  .order-reset:disabled { opacity:.4; cursor:default; }
  .order-reset:focus-visible { outline:2px solid var(--primary-color,#075f92); outline-offset:1px; }
  .empty-state { padding:10px 0 6px; font-size:12px; color:var(--secondary-text-color,#5b7286); opacity:.8; }
  input[type=checkbox] { width:18px; height:18px; accent-color:var(--primary-color,#075f92); cursor:pointer; flex:none; margin:0; }
  .inv-help { margin:0 0 12px; }
  .inv-zone { border-top:1px dashed #e8eef3; padding:10px 0 12px; }
  .inv-zone:first-of-type { border-top:none; padding-top:2px; }
  .inv-zone-head { font-size:12px; font-weight:700; color:var(--secondary-text-color,#33546d); letter-spacing:.02em; margin-bottom:6px; }
  .inv-zone-head .inv-count { font-weight:400; color:var(--secondary-text-color,#5b7286); }
  .inv-table { width:100%; border-collapse:collapse; table-layout:fixed; }
  .inv-table col.c-name { width:32%; }
  .inv-table col.c-st { width:22%; }
  .inv-table th { text-align:left; font-size:11px; font-weight:600; color:var(--secondary-text-color,#5b7286); opacity:.75; padding:0 8px 4px 0; letter-spacing:.02em; }
  .inv-table td { padding:5px 8px 5px 0; border-top:1px solid #edf2f6; font-size:12.5px; color:var(--secondary-text-color,#5b7286); vertical-align:top; }
  .inv-table tr:first-child td { border-top:none; }
  .inv-table td.name { font-weight:650; font-size:13px; color:var(--primary-text-color,#143047); overflow-wrap:anywhere; }
  .cell { display:inline-flex; align-items:center; gap:6px; white-space:nowrap; }
  .dot { width:7px; height:7px; border-radius:50%; background:#c3d0da; flex:none; }
  .dot.ok { background:#1e7a34; }
  .inv-summary { font-size:12px; color:var(--secondary-text-color,#5b7286); opacity:.75; margin-top:5px; }
  .options-link { display:inline-flex; align-items:center; margin:12px 0 0; padding:4px 2px; font-weight:600; font-size:12.5px; color:var(--secondary-text-color,#5b7286); text-decoration:none; }
  .options-link:hover { color:var(--primary-color,#075f92); text-decoration:underline; }
  input { font:inherit; color:inherit; min-width:0; width:100%; border:1px solid var(--divider-color,#cddce7); border-radius:8px; background:var(--primary-background-color,#fff); padding:8px 9px; }
  input:focus-visible { outline:2px solid var(--primary-color,#03a9f4); outline-offset:1px; border-color:var(--primary-color,#03a9f4); }
  button { cursor:pointer; font:inherit; font-size:13px; font-weight:600; padding:9px 13px; border-radius:10px; background:var(--secondary-background-color,#f1f5f8); color:var(--ink,#143047); border:1px solid var(--divider-color,#cddce7); }
  button:hover:not(:disabled) { border-color:var(--primary-color,#03a9f4); }
  button:disabled { cursor:not-allowed; opacity:.55; }
  @container water-editor (max-width:520px) {
    .segmented { width:100%; }
    .segmented button[role=radio] { flex:1; }
    .scale-row input { width:88px; }
  }
  .history-toolbar { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin:10px 0 8px; }
  .history-filter { appearance:none; flex:none; width:auto; font-size:12px; font-weight:600; padding:4px 11px; border-radius:999px; border:1px solid var(--divider-color,#cddce7); background:var(--secondary-background-color,#f1f5f8); color:var(--secondary-text-color,#5b7286); }
  .history-filter[aria-pressed="true"] { background:var(--primary-color,#075f92); border-color:var(--primary-color,#075f92); color:#fff; }
  .history-refresh { margin-left:auto; flex:none; width:auto; font-size:12px; padding:4px 11px; }
  .zone-history-list { display:grid; gap:4px; max-height:320px; overflow-y:auto; }
  .zone-history-row { display:grid; grid-template-columns:62px 72px minmax(0,1fr) 40px 64px; align-items:baseline; gap:4px 8px; font-size:12.5px; padding:6px 8px; border-radius:8px; background:var(--secondary-background-color,#f1f5f8); border:1px solid var(--divider-color,#e8eef3); }
  .zone-history-row.error { background:color-mix(in srgb, var(--error-color,#b3261e) 7%, var(--card-background-color,#fff)); border-color:color-mix(in srgb, var(--error-color,#b3261e) 30%, transparent); }
  .zone-history-row .hist-time { color:var(--secondary-text-color,#5b7286); font-variant-numeric:tabular-nums; white-space:nowrap; }
  .zone-history-row .hist-op { font-weight:700; color:var(--primary-text-color,#143047); white-space:nowrap; }
  .zone-history-row .hist-tank { color:var(--secondary-text-color,#5b7286); overflow-wrap:anywhere; }
  .zone-history-row .hist-result { font-weight:700; color:#1e7a34; white-space:nowrap; }
  .zone-history-row .hist-result.bad { color:var(--error-color,#b3261e); }
  .zone-history-row .hist-actor { color:var(--secondary-text-color,#5b7286); text-align:right; overflow-wrap:anywhere; }
  .zone-history-row .hist-reason { grid-column:1 / -1; font-size:11.5px; color:var(--secondary-text-color,#5b7286); overflow-wrap:anywhere; }
  .zone-history-row.error .hist-reason { color:var(--error-color,#b3261e); }
  .zone-history-empty { padding:10px 0 6px; font-size:12px; color:var(--secondary-text-color,#5b7286); opacity:.8; }
  .history-notice { min-height:1.45em; margin-top:6px; color:var(--secondary-text-color,#5b7286); font-size:12px; }
  /* 共用告警分頁（本體面板移入）：沿用編輯器既有面板語彙，compact 呈現。 */
  .group-toolbar { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin:10px 0 8px; }
  .group-refresh { margin-left:auto; flex:none; width:auto; font-size:12px; padding:4px 11px; }
  .group-list { display:grid; gap:8px; min-width:0; }
  .alarm-group { border:1px solid var(--divider-color,#cddce7); border-radius:12px; padding:10px 12px;
    display:grid; gap:6px; min-width:0; overflow-wrap:anywhere; }
  .alarm-group h2 { margin:0; font-size:14px; font-weight:700; color:var(--primary-text-color,#143047); }
  .alarm-group p { margin:0; font-size:12.5px; line-height:1.5; overflow-wrap:anywhere; }
  .alarm-group .group-fault { color:var(--error-color,#b3261e); font-weight:700; }
  .alarm-group-actions, .alarm-group-member { display:flex; align-items:center; flex-wrap:wrap; gap:6px; }
  .alarm-group button { font-size:12px; font-weight:600; padding:5px 11px; min-height:32px; white-space:normal; max-width:100%; }
  .alarm-group-member p { flex:1; min-width:0; }
  .group-notice { min-height:1.45em; margin-top:6px; color:var(--secondary-text-color,#5b7286); font-size:12px; }
  .editor-tabs .tab-badge { margin-left:5px; padding:1px 7px; border-radius:999px;
    background:var(--error-color,#b3261e); color:#fff; font-size:10.5px; font-weight:700; }
  [hidden] { display:none !important; }
`;

const SETTINGS_MESSAGES = {
  ambiguous_entry: "找到多筆補水整合；此操作請先在「設備清單」選擇一個區域。每桶量程可直接跨區設定，不受影響。",
  entry_not_loaded: "找不到已載入的補水整合；若已選擇區域，請確認該區域整合已載入。",
  scope_changed: "補水整合範圍已變更，請重新讀取設定。",
  unauthorized: "只有整合管理員可以讀取及套用設定。",
  stale_revision: "設定已被變更；請重新讀取並核對後再修改。本次草稿未套用。",
  auto_enabled: "請先將受影響水桶切回手動，並確認輸出已關閉，再修改綁定或移除水桶。",
  stale_source: "水桶來源已變更；請重新讀取並核對後再修改。本次草稿未套用。",
  readback_required: "無法確認是否已套用；請重新讀取並核對，不要重送草稿。",
  invalid_readback: "無法驗證整合回傳的設定；請重新讀取並核對。",
  settings_unavailable: "無法安全讀取整合設定；請由管理員檢查整合或備份。",
  topology_restart_required: "Topology 移轉等待新的 Home Assistant 程序。請重啟一次 Core 完成移轉；完成前卡片設定保持鎖定。",
  topology_not_enrolled: "此整合尚未完成 Topology 移轉。請先由整合設定執行移轉，完成後即可調整設定。",
  topology_recovery_required: "Topology 需要恢復。請先使用獨立裝置斷路，並還原對應的備份。",
};

const settingsMessage = (error, fallback) => Object.hasOwn(SETTINGS_MESSAGES, error?.code) ? SETTINGS_MESSAGES[error.code] : fallback;

function authorizedEditor([id, admin, active]) {
  // Native current_user need not expose is_active; Core rechecks the principal.
  return typeof id === "string" && !!id && admin === true && active !== false;
}

function readyTransport([connection, socketReady, connected, callWS]) {
  return !!connection && socketReady !== false && connected === true && typeof callWS === "function";
}

// Share authority, never DTOs or drafts. Different callWS wrappers on the
// same authenticated connection still belong to the same Settings session.
const settingsSessions = new WeakMap();

class SettingsAuthority {
  #session;
  #generation;
  #invalidate;

  constructor(invalidate) { this.#invalidate = invalidate; }

  observe(hass, mounted) {
    this.disconnect();
    const connection = hass?.connection;
    const id = hass?.user?.id;
    this.#session = undefined;
    if (!connection || !["object", "function"].includes(typeof connection) || typeof id !== "string" || !id) return;
    let sessions = settingsSessions.get(connection);
    if (!sessions) settingsSessions.set(connection, sessions = new Map());
    const authority = [hass.user.is_admin === true, hass.user.is_active !== false,
      connection.connected !== false && hass.connected === true];
    let session = sessions.get(id);
    if (!session) {
      session = { authority, generation: 0, denied: false, listeners: new Set() };
      sessions.set(id, session);
    } else if (authority.some((value, index) => value !== session.authority[index])) {
      session.authority = authority;
      session.generation++;
      session.denied = false;
      for (const invalidate of session.listeners) invalidate(false);
    }
    this.#session = session;
    this.#generation = session.generation;
    if (mounted) this.connect();
  }

  connect() { this.#session?.listeners.add(this.#invalidate); }
  disconnect() { this.#session?.listeners.delete(this.#invalidate); }
  get denied() { return this.#session?.denied === true; }
  get allowed() { return !!this.#session && this.#session.generation === this.#generation && !this.denied; }

  transport(hass) {
    const session = this.#session;
    const generation = this.#generation;
    const callWS = hass.callWS.bind(hass);
    return async (message) => {
      try {
        return await callWS(message);
      } catch (error) {
        // A closed panel can still carry a real denial for its peers, but an
        // obsolete authenticated connection generation cannot revoke a new one.
        if (error?.code === "unauthorized" && session.generation === generation && !session.denied) {
          session.denied = true;
          for (const invalidate of session.listeners) invalidate(true);
        }
        throw error;
      }
    };
  }
}

function displayConfig(config) {
  if (config?.type !== `custom:${TAG}`) throw new Error(`Expected custom:${TAG}`);
  for (const key of ["zone_ids", "tank_ids", "tank_order"]) {
    if (config[key] !== undefined && (!Array.isArray(config[key]) || !config[key].every(validInventoryId))) {
      throw new Error(`Invalid ${key}`);
    }
  }
  if (config.entry_id !== undefined && config.entry_id !== null && !matchesId(config.entry_id, ENTRY_ID)) {
    throw new Error("Invalid entry_id");
  }
  for (const key of ["show_details", ...REFILL_MARKERS.map(({ key }) => key)]) {
    if (config[key] !== undefined && typeof config[key] !== "boolean") throw new Error(`Invalid ${key}`);
  }
  return { ...config, entry_id: config.entry_id ?? null,
    zone_ids: [...new Set(config.zone_ids ?? [])], tank_ids: [...new Set(config.tank_ids ?? [])],
    tank_order: [...new Set(config.tank_order ?? [])],
    show_details: config.show_details ?? false,
    display_mode: config.display_mode === "dense" ? "dense" : "thin" };
}

class UninusWaterDashboardEditor extends HTMLElement {
  #hass;
  #config;
  #panes = new Map();
  #tabs = new Map();
  #selected = "display";
  #signature;
  #configKey;
  #displaySwitches = new Map();
  #displayMode;
  #scaleHassReady = false;
  #scaleOwner;
  #scaleEpoch = 0;
  #scaleFlight;
  #scaleBaseline;
  #scaleRows = new Map();
  #scaleBlocked = false;
  #settingsAuthority = new SettingsAuthority(() => { this.#purgeScales(); this.#purgeGroups(); });
  #scaleNotice;
  #scaleList;
  #scaleApply;
  #scaleReload;
  #openZones = new Map();
  #historyEntries = [];
  #historyEntryId = null;
  #historyRecords = null;
  #historyTanks = [];
  #historyFilter = "all";
  #historyLoading = false;
  #historyEpoch = 0;
  #historyFilterButtons = [];
  #historySelect;
  #historySelectWrap;
  #historyList;
  #historyNotice;
  #groupTabBadge;
  #groupRefresh;
  #groupList;
  #groupEmpty;
  #groupNotice;
  #groupState;
  #groupPanels = new Map();
  #groupLabels;
  #groupEpoch = 0;
  #groupsLoading = false;
  #groupFlight;

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    const css = element("style");
    css.textContent = EDITOR_CSS;
    const shell = element("div", "settings editor-content");
    shell.lang = "zh-Hant";
    const tablist = element("div", "editor-tabs");
    tablist.setAttribute("role", "tablist");
    tablist.setAttribute("aria-label", "補水控制卡片設定");
    shell.append(tablist);
    const tabs = [["display", "顯示"], ["scope", "顯示範圍"], ["scales", "每桶量程"], ["inventory", "設備清單"],
      ["history", "操作履歷"], ["groups", "共用告警"]];
    for (const [id, caption] of tabs) {
      const tab = button();
      text(tab, caption);
      tab.id = `editor-tab-${id}`;
      tab.setAttribute("role", "tab");
      if (id === "groups") {
        // 需確認群組數徽章：設定頁内仍可一眼看出待確認（本體不再保留徽章）。
        this.#groupTabBadge = element("span", "tab-badge");
        this.#groupTabBadge.hidden = true;
        tab.append(this.#groupTabBadge);
      }
      const pane = element("div", `${id}-pane`);
      pane.id = `editor-pane-${id}`;
      pane.tabIndex = 0;
      pane.setAttribute("role", "tabpanel");
      pane.setAttribute("aria-labelledby", tab.id);
      tab.setAttribute("aria-controls", pane.id);
      tab.addEventListener("click", () => this.#selectTab(id));
      tab.addEventListener("keydown", (event) => {
        const i = tabs.findIndex(([key]) => key === id);
        const n = tabs.length;
        const destination = { ArrowRight: (i + 1) % n, ArrowLeft: (i + n - 1) % n, Home: 0, End: n - 1 }[event.key];
        if (!Number.isInteger(destination)) return;
        event.preventDefault();
        const next = tabs[destination][0];
        this.#selectTab(next);
        this.#tabs.get(next).focus();
      });
      this.#tabs.set(id, tab);
      this.#panes.set(id, pane);
      tablist.append(tab);
      shell.append(pane);
    }
    this.#initScalePane();
    this.#initHistoryPane();
    this.#initGroupPane();
    this.#selectTab("display");
    root.append(css, shell);
  }

  setConfig(config) {
    const next = displayConfig(config);
    const scopeChanged = this.#config && (this.#config.entry_id !== next.entry_id ||
      !sameJson(scopeKey(this.#config), scopeKey(next)));
    this.#config = next;
    this.#configKey = stableConfigKey(this.#config);
    if (scopeChanged) {
      this.#purgeGroups();
      if (this.#selected === "groups") void this.#loadGroups();
    }
    this.#refreshScaleOwner();
    this.#render();
  }

  set hass(value) {
    this.#hass = value;
    this.#scaleHassReady = true;
    this.#settingsAuthority.observe(value, this.isConnected);
    this.#refreshScaleOwner();
    this.#render();
  }

  connectedCallback() {
    this.#settingsAuthority.connect();
    this.#refreshScaleOwner();
    this.#render();
  }

  disconnectedCallback() {
    this.#settingsAuthority.disconnect();
    this.#scaleHassReady = false;
    this.#selectTab("display");
  }

  #selectTab(id) {
    const old = this.#selected;
    this.#selected = id;
    for (const [key, tab] of this.#tabs) {
      const selected = key === id;
      tab.tabIndex = selected ? 0 : -1;
      tab.setAttribute("aria-selected", String(selected));
      this.#panes.get(key).hidden = !selected;
    }
    if (old === "scales" && id !== old) this.#purgeScales();
    if (id === "scales" && old !== id) void this.#loadScales();
    if (old === "history" && id !== old) this.#purgeHistory();
    if (id === "history" && old !== id) void this.#loadHistory();
    if (old === "groups" && id !== old) this.#purgeGroups();
    if (id === "groups" && old !== id) void this.#loadGroups();
  }

  #initHistoryPane() {
    const pane = this.#panes.get("history");
    const description = element("p", "note");
    description.append("該區最新 50 筆操作記錄：手動指令、自動開關、引擎啟停、故障與來源變化。唯讀查詢，不影響任何設定。");
    this.#historySelectWrap = element("div", "editor-section");
    this.#historySelect = element("select", "history-select");
    this.#historySelect.setAttribute("aria-label", "選擇區域");
    this.#historySelectWrap.append(this.#historySelect);
    this.#historySelectWrap.hidden = true;
    this.#historySelect.addEventListener("change", () => {
      this.#historyEntryId = this.#historySelect.value || null;
      void this.#loadHistory();
    });
    const toolbar = element("div", "history-toolbar");
    for (const [key, label] of HISTORY_FILTERS) {
      const button = element("button", "history-filter");
      button.type = "button";
      button.setAttribute("aria-pressed", String(key === "all"));
      text(button, label);
      button.addEventListener("click", () => {
        this.#historyFilter = key;
        for (const [other, otherButton] of this.#historyFilterButtons) {
          otherButton.setAttribute("aria-pressed", String(other === key));
        }
        this.#renderHistory();
      });
      this.#historyFilterButtons.push([key, button]);
      toolbar.append(button);
    }
    const refresh = element("button", "history-refresh");
    refresh.type = "button";
    text(refresh, "重新整理");
    refresh.addEventListener("click", () => void this.#loadHistory());
    toolbar.append(refresh);
    this.#historyList = element("div", "zone-history-list");
    this.#historyNotice = element("p", "history-notice");
    this.#historyNotice.setAttribute("role", "status");
    pane.append(description, this.#historySelectWrap, toolbar, this.#historyList, this.#historyNotice);
  }

  #purgeHistory() {
    this.#historyEpoch += 1;
    this.#historyEntries = [];
    this.#historyEntryId = null;
    this.#historyRecords = null;
    this.#historyTanks = [];
    this.#historyFilter = "all";
    this.#historyLoading = false;
    this.#historySelect.replaceChildren();
    this.#historySelectWrap.hidden = true;
    text(this.#historyNotice, "");
    for (const [key, button] of this.#historyFilterButtons) button.setAttribute("aria-pressed", String(key === "all"));
    this.#historyList.replaceChildren();
  }

  // The history tab follows the card's scope, like the scale tab: a scoped
  // card shows its own entry; an unscoped card picks among loaded entries.
  // Fetch is driven by tab activation and refresh, never by the hass/config
  // setters — those re-fire on every state change and rebuilding inside them
  // would drop focus and discard in-flight inspection state.
  async #loadHistory() {
    if (this.#historyLoading) return;
    this.#historyLoading = true;
    const epoch = ++this.#historyEpoch;
    const current = () => epoch === this.#historyEpoch;
    text(this.#historyNotice, "");
    this.#historyRecords = null;
    this.#renderHistory();
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      const rows = await loadedEntryRows(callWS, this.#config?.entry_id ?? null);
      if (!current()) return;
      this.#historyEntries = rows;
      this.#historySelect.replaceChildren();
      for (const row of rows) {
        const option = document.createElement("option");
        option.value = row.entry_id;
        option.textContent = row.title || row.entry_id;
        this.#historySelect.append(option);
      }
      this.#historySelectWrap.hidden = rows.length <= 1;
      if (!rows.some((row) => row.entry_id === this.#historyEntryId)) this.#historyEntryId = rows[0].entry_id;
      this.#historySelect.value = this.#historyEntryId;
      const [dto, hist] = await Promise.all([
        getSettings(callWS, this.#historyEntryId),
        callWS({ type: `${DOMAIN}/history_get`, entry_id: this.#historyEntryId, limit: HISTORY_LIMIT }),
      ]);
      if (!current()) return;
      this.#historyTanks = (dto?.zones ?? []).flatMap((zone) => zone.tanks ?? []);
      this.#historyRecords = Array.isArray(hist?.records) ? hist.records : [];
    } catch (error) {
      if (!current()) return;
      text(this.#historyNotice, settingsMessage(error, "無法載入操作履歷；請重試。"));
    } finally {
      if (current()) {
        this.#historyLoading = false;
        this.#renderHistory();
      }
    }
  }

  #renderHistory() {
    renderHistoryList({
      list: this.#historyList,
      loading: this.#historyLoading,
      records: this.#historyRecords,
      filter: this.#historyFilter,
      zone: { tanks: this.#historyTanks },
    });
  }

  // ── 共用告警分頁（卡片本體面板移入）────────────────────────────────────
  // 內容與操作語義同原本體面板：擁有者路由、fail-closed（entry_not_loaded／
  // scope_changed）、每次操作後重新讀回確認（不 optimistic）。抓取時序照操作
  // 履歷分頁：切到分頁時抓取、操作後重取、附手動重新整理入口。

  #initGroupPane() {
    const pane = this.#panes.get("groups");
    const description = element("p", "note");
    description.append("共用告警群組的成員、狀態與操作；操作後會重新讀回確認。");
    const toolbar = element("div", "group-toolbar");
    this.#groupRefresh = button("group-refresh");
    text(this.#groupRefresh, "重新整理");
    this.#groupRefresh.addEventListener("click", () => void this.#loadGroups());
    toolbar.append(this.#groupRefresh);
    this.#groupList = element("div", "group-list");
    this.#groupList.hidden = true;
    this.#groupEmpty = element("p", "empty-state");
    text(this.#groupEmpty, "尚無共用告警群組。");
    this.#groupEmpty.hidden = true;
    this.#groupNotice = element("p", "group-notice");
    this.#groupNotice.setAttribute("role", "status");
    pane.append(description, toolbar, this.#groupList, this.#groupEmpty, this.#groupNotice);
  }

  #groupAuthorized() {
    const h = this.#hass;
    return this.isConnected && !!this.#config &&
      authorizedEditor([h?.user?.id, h?.user?.is_admin, h?.user?.is_active]) &&
      readyTransport([h?.connection, h?.connection?.connected, h?.connected, h?.callWS]) &&
      this.#settingsAuthority.allowed;
  }

  // Operation targets resolve their entry through zone metadata: a zone
  // entry's zone ID is its entry ID. Unscoped, so hidden zones still resolve.
  #zoneIdForTank(tankId) {
    for (const zone of zonesFrom(this.#hass?.states ?? {})) {
      if (zone.tanks.some((tank) => tank.id === tankId)) return zone.id;
    }
    return null;
  }

  // The old card-body panel's view: sensor projections, verified-read overlay
  // and disconnected/member-unreadable degradation; multi-zone (farm) groups
  // label members "zone/tank" so same-name tanks stay distinct.
  #groupView() {
    const states = this.#hass?.states ?? {};
    const config = this.#config;
    const allZones = scopedZones(states, config);
    const allTanks = allZones.flatMap((zone) => zone.tanks);
    const visible = new Set(allZones
      .filter((zone) => !config.zone_ids.length || config.zone_ids.includes(zone.id))
      .flatMap((zone) => zone.tanks)
      .filter((tank) => !config.tank_ids.length || config.tank_ids.includes(tank.id))
      .map(({ id }) => id));
    const inScope = (group) => Object.keys(group.members).some((tankId) => visible.has(tankId));
    const groups = projectedAlarmGroups(allTanks, states);
    for (const [id, group] of groups) if (!inScope(group)) groups.delete(id);
    // Raw sensor projections, captured before the verified-read overlay: the
    // override baseline must mirror the card's #groupProjections snapshot.
    const projected = new Map(groups);
    const labels = new Map(allTanks.map(({ id, name }) => [id, name]));
    const zoneNames = new Map();
    for (const zone of zonesFrom(states)) {
      for (const tank of zone.tanks) {
        zoneNames.set(tank.id, zone.name);
        if (!labels.has(tank.id)) labels.set(tank.id, tank.name);
      }
    }
    for (const [id, name] of this.#groupLabels ?? []) if (!labels.has(id)) labels.set(id, name);
    const state = this.#groupAuthorized() ? this.#groupState : undefined;
    const overrides = state?.overrides;
    const projectedMembers = new Set([...groups.values()].flatMap(({ members }) => Object.keys(members)));
    for (const [id, { baseline, value }] of overrides ?? []) {
      const projection = groups.get(id);
      // Verified RPC feedback bridges the projection lag, but never replaces a
      // newer sensor change or a different member binding.
      if (!sameJson(projection, baseline)) overrides.delete(id);
      else if (inScope(value) && (projection ? groupBinding(projection) === groupBinding(value) :
        !Object.keys(value.members).some((tankId) => projectedMembers.has(tankId)))) groups.set(id, value);
    }
    const disconnected = this.#hass?.connected === false || this.#hass?.connection?.connected === false;
    const unreadable = new Set(allTanks.filter(({ entity }) => {
      const depth = depthFrom(states[entity]);
      return !depth || depth.value < 0;
    }).map(({ id }) => id));
    for (const [id, group] of groups) {
      const missing = Object.keys(group.members).filter((tankId) => unreadable.has(tankId));
      // A level update can arrive before the controller republishes its member
      // snapshot. Do not show it as healthy in the meantime or infer output OFF.
      if (disconnected || missing.length) groups.set(id, { ...group,
        actual: disconnected ? "unknown" : group.actual,
        members: { ...group.members, ...Object.fromEntries(missing.map((tankId) => [tankId, "source_unavailable"])) } });
    }
    return { groups, labels, zoneNames, state, projected };
  }

  #syncGroupBadge(view) {
    const badge = this.#groupTabBadge;
    if (!badge) return;
    const count = [...view.groups.values()].filter((group) =>
      groupUncertain(group) || view.state?.errors?.has(group.id)).length;
    text(badge, count ? ` ${count}` : "");
    badge.hidden = !count;
  }

  #syncGroupControls() {
    if (!this.#groupRefresh) return;
    this.#groupRefresh.disabled = !this.#groupAuthorized() || this.#groupsLoading || !!this.#groupFlight;
  }

  #purgeGroups() {
    this.#groupEpoch += 1;
    this.#groupState = undefined;
    this.#groupFlight = undefined;
    this.#groupLabels = undefined;
    this.#groupsLoading = false;
    for (const panel of this.#groupPanels.values()) panel.host.remove();
    this.#groupPanels.clear();
    if (!this.#groupList) return;
    this.#groupList.hidden = true;
    this.#groupEmpty.hidden = true;
    text(this.#groupNotice, "");
    this.#syncGroupControls();
  }

  async #loadGroups() {
    if (this.#groupsLoading) return;
    if (!this.#groupAuthorized()) {
      this.#groupState = undefined;
      this.#renderGroups();
      return;
    }
    this.#groupsLoading = true;
    this.#syncGroupControls();
    const epoch = ++this.#groupEpoch;
    const current = () => epoch === this.#groupEpoch && this.#groupAuthorized();
    const state = this.#groupState ??=
      { groups: new Map(), overrides: new Map(), errors: new Map(), error: undefined, entries: undefined };
    text(this.#groupNotice, "");
    this.#renderGroups();
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      const view = this.#groupView();
      // A group can live on an entry outside the card's display scope: a farm
      // entry owns cross-zone groups. Fold the loaded owner rows into the read
      // set so routing and readback see them.
      const groupOwners = new Set([...view.groups.values()].map((group) => group.owner_entry_id)
        .filter((entryId) => matchesId(entryId, ENTRY_ID)));
      const rows = await loadedEntryRows(callWS, this.#config?.entry_id ?? null, groupOwners);
      if (!current()) return;
      const confirmed = new Map();
      for (const row of rows) {
        const dto = readAutoDto(await callWS({ type: `${DOMAIN}/auto/get`, entry_id: row.entry_id }));
        if (!current()) return;
        for (const [id, value] of dto.groups) if (!confirmed.has(id)) confirmed.set(id, value);
      }
      if (!current()) return;
      state.groups = confirmed;
      state.entries = new Set(rows.map((row) => row.entry_id));
      state.error = undefined;
      state.errors.clear();
      state.overrides = new Map([...confirmed].map(([id, value]) => [id, { value, baseline: view.projected.get(id) }]));
      this.#renderGroups();
    } catch (error) {
      if (current()) {
        state.error = settingsMessage(error, "無法讀取共用告警群組；請重試。");
        text(this.#groupNotice, state.error);
        this.#renderGroups();
      }
    } finally {
      if (epoch === this.#groupEpoch) this.#groupsLoading = false;
      this.#syncGroupControls();
      // Re-render after the busy flag clears: the in-try render still saw the
      // load as busy and left the action buttons disabled.
      this.#renderGroups();
    }
  }

  async #submitGroupAction(group, action, tankId) {
    const state = this.#groupState;
    if (!state || this.#groupFlight || this.#groupsLoading || !this.#groupAuthorized() ||
        this.#selected !== "groups") return;
    const flight = { group, action, tankId, state };
    this.#groupFlight = flight;
    const current = () => this.#groupFlight === flight && this.#groupState === state &&
      this.#selected === "groups" && this.#groupAuthorized();
    this.#syncGroupControls();
    this.#renderGroups();
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      const view = this.#groupView();
      const groupOwners = new Set([...view.groups.values()].map((member) => member.owner_entry_id)
        .filter((entryId) => matchesId(entryId, ENTRY_ID)));
      const rows = await loadedEntryRows(callWS, this.#config?.entry_id ?? null, groupOwners);
      if (!current()) return;
      // A write targets the entry that owns its target: a group action goes to
      // the group's OWNER (a farm entry for cross-zone groups); a group without
      // a published owner falls back to the acting member (or the first member).
      // The entry must have been seen by the last full read, or the scope
      // drifted under the tab.
      const targetTankId = tankId ?? Object.keys(group.members)[0] ?? null;
      let entry;
      if (matchesId(group.owner_entry_id, ENTRY_ID)) {
        entry = group.owner_entry_id;
        if (!rows.some((row) => row.entry_id === entry)) throw settingsError("entry_not_loaded");
      } else if (targetTankId) {
        const zoneId = this.#zoneIdForTank(targetTankId);
        if (!zoneId) throw settingsError("entry_not_loaded");
        entry = entryForZoneId(rows, zoneId);
      }
      if (entry && !state.entries?.has(entry)) throw settingsError("scope_changed");
      const result = readAutoDto(await callWS({ type: `${DOMAIN}/alarm_group/set`, entry_id: entry,
        group_id: group.id, binding_version: group.binding_version, action,
        ...(action === "rearm_member" ? { tank_id: tankId } : {}) }));
      if (!current()) return;
      if (!groupWriteConfirmed(result.groups.get(group.id), group, action, tankId)) throw settingsError("readback_required");
      const merged = new Map();
      for (const row of rows) {
        const dto = readAutoDto(await callWS({ type: `${DOMAIN}/auto/get`, entry_id: row.entry_id }));
        if (!current()) return;
        for (const [id, value] of dto.groups) if (!merged.has(id)) merged.set(id, value);
      }
      if (!current()) return;
      if (!groupWriteConfirmed(merged.get(group.id), group, action, tankId)) throw settingsError("readback_required");
      state.groups = merged;
      state.entries = new Set(rows.map((row) => row.entry_id));
      state.error = undefined;
      state.errors.delete(group.id);
      state.overrides = new Map([...merged].map(([id, value]) => [id, { value, baseline: view.projected.get(id) }]));
    } catch (error) {
      if (current()) {
        state.errors.set(group.id, `無法確認告警群組；請重新讀取。${AUTO_ERRORS.get(error?.code) ?? ""}`);
      }
    } finally {
      if (this.#groupFlight === flight) this.#groupFlight = undefined;
      this.#syncGroupControls();
      this.#renderGroups();
    }
  }

  #renderGroups(view = this.#groupView()) {
    if (this.#selected !== "groups") return;
    const { groups, labels, zoneNames, state } = view;
    // Action/load-driven renders have no host push behind them; keep the tab
    // badge in sync here too (the #render path syncs it for other tabs).
    this.#syncGroupBadge(view);
    const pending = this.#groupFlight;
    const busy = this.#groupsLoading || !!pending;
    const next = new Map();
    for (const [id, group] of groups) {
      let panel = this.#groupPanels.get(id);
      if (!panel) {
        const host = element("section", "alarm-group");
        const title = element("h2");
        const status = element("p");
        const output = element("p");
        const fault = element("p", "group-fault");
        const sources = element("p");
        const members = element("div");
        const actions = element("div", "alarm-group-actions");
        const feedback = element("p");
        feedback.setAttribute("role", "status");
        const controls = new Map(Object.entries({ arm: "啟用", disarm: "停用", reset: "復歸", reload: "重新讀取告警群組" })
          .map(([action, label]) => {
            const node = button();
            text(node, label);
            node.addEventListener("click", () => panel.submit(action));
            actions.append(node);
            return [action, node];
          }));
        host.append(title, status, output, fault, sources, members, actions, feedback);
        panel = { host, title, status, output, fault, sources, members, actions, feedback, controls, rows: new Map() };
      }
      next.set(id, panel);
      // Members of a multi-zone (farm) group read "zone/tank" so same-name
      // tanks in different zones stay distinct inside this panel; a zone's
      // own group keeps the plain tank name (zero display change).
      const memberZones = new Set(Object.keys(group.members)
        .map((tankId) => zoneNames.get(tankId)).filter((name) => !!name));
      const memberLabels = memberZones.size > 1
        ? new Map(Object.keys(group.members).map((tankId) => [tankId, zoneNames.has(tankId)
          ? `${zoneNames.get(tankId)}/${tankLabel(tankId, labels)}` : tankLabel(tankId, labels)]))
        : labels;
      const title = `共用告警：${group.name}`;
      panel.host.setAttribute("aria-label", title);
      text(panel.title, title);
      const phase = Object.hasOwn(PHASE_LABEL, group.phase) ? PHASE_LABEL[group.phase] : "狀態未確認";
      const armed = group.armed === true ? "已啟用" : group.armed === false ? "已停用" : "啟用狀態未確認";
      const request = ["on", "off"].includes(group.requested) ? REPORT[group.requested] : "未確認";
      text(panel.status, `${armed} · ${group.commissioned === true ? "" : "輸出綁定失效 · "}${phase} · 輸出請求：${request}`);
      text(panel.output, groupOutput(group));
      panel.fault.hidden = !group.fault;
      text(panel.fault, group.fault ? `故障：${Object.hasOwn(FAULT_TEXT, group.fault) ? FAULT_TEXT[group.fault] : "未知"}` : "");
      text(panel.sources, groupSources(group, memberLabels));

      const confirmed = state?.groups?.get(id);
      const error = state?.errors?.get(id) ?? state?.error;
      const canChange = !!confirmed && !!group.binding_version &&
        groupBinding(confirmed) === groupBinding(group) && !busy && !error;
      const available = group.commissioned === true;
      const allowed = (action, tankId) => {
        if (action === "reload") return !!state && !busy;
        if (!canChange) return false;
        if (action === "disarm") return group.armed === true;
        if (!available) return false;
        if (action === "reset") return !!group.fault && groupSettledOff(group) && group.phase === "fault";
        if (action === "arm") return group.armed === false && !group.fault && groupSettledOff(group) && group.phase === "idle";
        return !group.fault && group.off_unconfirmed === false && ["on", "off"].includes(group.actual) &&
          group.members[tankId] === "rearm_required";
      };
      panel.submit = (submitted, rearmTankId) => {
        if (!allowed(submitted, rearmTankId)) return;
        if (submitted === "reload") { void this.#loadGroups(); return; }
        void this.#submitGroupAction(group, submitted, rearmTankId);
      };
      panel.actions.hidden = !state;
      for (const [action, control] of panel.controls) {
        control.hidden = action === "arm" ? group.armed !== false : action === "disarm" ? group.armed !== true :
          action === "reset" ? !group.fault : !error && !!confirmed;
        control.disabled = !allowed(action);
      }
      const feedback = pending?.group.id === id ? "正在更新告警群組…" : state?.errors?.get(id) ?? "";
      text(panel.feedback, feedback);
      panel.feedback.hidden = !feedback;

      const rows = new Map();
      for (const [tankId, value] of Object.entries(group.members)) {
        let row = panel.rows.get(tankId);
        if (!row) {
          const host = element("div", "alarm-group-member");
          const status = element("p");
          const rearm = button();
          rearm.addEventListener("click", () => panel.submit("rearm_member", tankId));
          host.append(status, rearm);
          row = { host, status, rearm };
        }
        const name = tankLabel(tankId, memberLabels);
        text(row.status, `${name}：${memberLabel(value)}`);
        text(row.rearm, `重新啟用成員：${name}`);
        row.rearm.hidden = !state || value !== "rearm_required";
        row.rearm.disabled = !allowed("rearm_member", tankId);
        rows.set(tankId, row);
      }
      for (const [tankId, row] of panel.rows) if (!rows.has(tankId)) row.host.remove();
      arrange(panel.members, [...rows.values()].map(({ host }) => host), this.shadowRoot.activeElement);
      panel.rows = rows;
    }
    for (const [id, panel] of this.#groupPanels) if (!next.has(id)) panel.host.remove();
    arrange(this.#groupList, [...next.values()].map(({ host }) => host), this.shadowRoot.activeElement);
    this.#groupPanels = next;
    this.#groupList.hidden = !next.size;
    this.#groupEmpty.hidden = next.size > 0;
    this.#syncGroupControls();
    // An absent HA level entity does not remove the tank from tenant settings.
    // Only the existing admin settings channel may fill in such labels.
    if (state?.entries?.size && !this.#groupLabels && [...groups.values()].some(({ members }) =>
      Object.keys(members).some((tankId) => !labels.has(tankId)))) void this.#loadGroupLabels();
  }

  async #loadGroupLabels() {
    const state = this.#groupState;
    if (!state?.entries?.size || this.#groupLabels) return;
    this.#groupLabels = new Map();
    const labels = this.#groupLabels;
    const epoch = this.#groupEpoch;
    try {
      const callWS = this.#settingsAuthority.transport(this.#hass);
      for (const entry of state.entries) {
        const { zones } = await getSettings(callWS, entry);
        if (epoch !== this.#groupEpoch || this.#groupState !== state) return;
        for (const { tanks } of zones) {
          for (const { id, name } of tanks) labels.set(id, name);
        }
      }
      this.#renderGroups();
    } catch { /* Keep the stable ID fallback; label lookup must not gate equipment. */ }
  }

  #initScalePane() {
    const pane = this.#panes.get("scales");
    const description = element("p", "note");
    description.append("留空即清除該桶的量程。");
    description.append(document.createElement("br"));
    description.append("套用會立即生效並影響所有卡片，與上方「儲存」分開。");
    this.#scaleList = element("div");
    this.#scaleNotice = element("p", "dim scale-status");
    this.#scaleNotice.setAttribute("role", "status");
    const actions = element("div", "scale-actions");
    this.#scaleReload = button();
    text(this.#scaleReload, "重新讀取量程");
    this.#scaleReload.addEventListener("click", () => void this.#loadScales());
    this.#scaleApply = button("apply");
    text(this.#scaleApply, "套用量程");
    this.#scaleApply.addEventListener("click", () => void this.#saveScales());
    actions.append(this.#scaleReload, this.#scaleApply);
    pane.append(description, this.#scaleList, actions, this.#scaleNotice);
  }

  #captureScaleOwner() {
    const h = this.#hass;
    const authority = [h?.user?.id, h?.user?.is_admin, h?.user?.is_active];
    const transport = [h?.connection, h?.connection?.connected, this.#scaleHassReady && h?.connected, h?.callWS];
    const inventory = JSON.stringify(scopedZones(h?.states ?? {}, this.#config).map((z) => [z.id, zoneInventoryKey(z)]).sort());
    return { authority, transport, key: [...authority, ...transport, this.#configKey, inventory] };
  }

  #scaleAuthorized(owner) {
    return this.isConnected && this.#selected === "scales" && !!this.#config &&
      authorizedEditor(owner.authority) && readyTransport(owner.transport) && this.#settingsAuthority.allowed;
  }

  #refreshScaleOwner() {
    const owner = this.#captureScaleOwner();
    if (this.#scaleOwner && owner.key.some((part, i) => part !== this.#scaleOwner.key[i])) this.#purgeScales();
    this.#scaleOwner = owner;
    this.#syncScaleControls(owner);
  }

  #purgeScales() {
    ++this.#scaleEpoch;
    this.#scaleBaseline = undefined;
    this.#scaleBlocked = false;
    for (const { input, clear } of this.#scaleRows.values()) { input.value = ""; clear.hidden = true; }
    this.#scaleRows.clear();
    this.#scaleList.replaceChildren();
    text(this.#scaleNotice, "");
    this.#syncScaleControls();
  }

  #scaleCurrent(flight) {
    const owner = this.#captureScaleOwner();
    return this.#scaleFlight === flight && flight.epoch === this.#scaleEpoch && this.#scaleAuthorized(owner) &&
      flight.key.every((part, i) => part === owner.key[i]);
  }

  #startScaleFlight() {
    this.#refreshScaleOwner();
    if (!this.#scaleAuthorized(this.#scaleOwner) || this.#scaleFlight) return;
    const flight = { key: this.#scaleOwner.key, epoch: this.#scaleEpoch, callWS: this.#settingsAuthority.transport(this.#hass) };
    this.#scaleFlight = flight;
    return flight;
  }

  #finishScaleFlight(flight) {
    if (this.#scaleFlight !== flight) return;
    this.#scaleFlight = undefined;
    this.#refreshScaleOwner();
  }

  #scaleChanges() {
    const changes = [];
    for (const [id, { input, value, entry }] of this.#scaleRows) {
      const next = input.value === "" && !input.validity.badInput ? null : input.valueAsNumber;
      if (next === value) continue;
      if (next !== null && (!validScale(next) || !writableNumber(next))) return null;
      changes.push({ id, scale_max_m: next, entry });
    }
    return changes;
  }

  #syncScaleControls(owner = this.#captureScaleOwner()) {
    const authorized = this.#scaleAuthorized(owner);
    const idle = authorized && !this.#scaleFlight;
    const editable = idle && this.#scaleBaseline && !this.#scaleBlocked;
    this.#scaleReload.disabled = !idle;
    this.#scaleApply.disabled = !editable || !this.#scaleChanges()?.length;
    for (const { input, clear } of this.#scaleRows.values()) { input.disabled = !editable; clear.hidden = input.value === ""; }
    if (this.#selected !== "scales") return;
    if (!authorized) text(this.#scaleNotice, !this.#settingsAuthority.denied && authorizedEditor(owner.authority) ?
      "連線後才可讀取及套用量程。" : SETTINGS_MESSAGES.unauthorized);
    else if (!this.#scaleFlight && !this.#scaleBaseline && !this.#scaleNotice.textContent) {
      text(this.#scaleNotice, "請重新讀取量程。");
    }
  }

  #showScaleRows(loaded) {
    this.#scaleBaseline = new Map(loaded.map(({ entry, dto }) => [entry, { ...dto }]));
    this.#scaleBlocked = false;
    this.#scaleRows.clear();
    const sections = [];
    for (const { entry, dto } of loaded) {
      for (const zone of dto.zones) {
        const group = element("fieldset", "scale-zone");
        group.dataset.zoneId = zone.id;
        const legend = element("legend");
        text(legend, zone.name);
        group.append(legend);
        for (const tank of zone.tanks) {
          const row = element("label", "scale-row");
          const name = element("span", "name");
          text(name, tank.name);
          const input = element("input");
          input.type = "number";
          input.step = "any";
          input.min = "0";
          input.autocomplete = "off";
          input.placeholder = "未設定";
          input.dataset.tankId = tank.id;
          input.setAttribute("aria-label", `${zone.name} · ${tank.name} 水位顯示量程上限（m）`);
          input.value = tank.scale_max_m === null ? "" : String(tank.scale_max_m);
          input.addEventListener("input", () => {
            if (this.#scaleRows.get(tank.id)?.input !== input || input.disabled) return;
            this.#syncScaleControls();
            text(this.#scaleNotice, this.#scaleChanges() === null ? "請輸入大於 0 的有效量程，或留空。" : "");
          });
          const clear = button();
          clear.type = "button";
          clear.className = "clear-btn";
          clear.hidden = tank.scale_max_m === null;
          clear.setAttribute("aria-label", `清除 ${tank.name} 量程`);
          text(clear, "×");
          clear.addEventListener("click", () => {
            if (this.#scaleRows.get(tank.id)?.input !== input || input.disabled) return;
            input.value = "";
            this.#syncScaleControls();
            text(this.#scaleNotice, this.#scaleChanges() === null ? "請輸入大於 0 的有效量程，或留空。" : "");
          });
          const unit = element("span", "scale-unit");
          text(unit, "m");
          row.append(name, input, clear, unit);
          group.append(row);
          this.#scaleRows.set(tank.id, { input, clear, value: tank.scale_max_m, entry });
        }
        sections.push(group);
      }
    }
    this.#scaleList.replaceChildren(...sections);
    this.#syncScaleControls();
  }

  async #loadScales() {
    this.#refreshScaleOwner();
    if (!this.#scaleAuthorized(this.#scaleOwner) || this.#scaleFlight) return;
    this.#purgeScales();
    const flight = this.#startScaleFlight();
    if (!flight) return;
    text(this.#scaleNotice, "正在讀取量程…");
    this.#syncScaleControls();
    try {
      const loaded = await this.#collectScaleEntries(flight);
      if (!loaded || !this.#scaleCurrent(flight)) return;
      this.#showScaleRows(loaded);
      text(this.#scaleNotice, this.#scaleRows.size ? "" : "沒有可設定量程的水桶。");
    } catch (error) {
      if (this.#scaleCurrent(flight)) text(this.#scaleNotice, settingsMessage(error, "無法讀取量程；請重新讀取。"));
    } finally {
      this.#finishScaleFlight(flight);
    }
  }

  // The scale tab follows the card's scope: a scoped card edits its own zone
  // entry; an unscoped card that shows every zone edits every loaded entry.
  async #collectScaleEntries(flight) {
    const rows = await flight.callWS({ type: "config_entries/get", domain: DOMAIN });
    if (!Array.isArray(rows) || rows.some((row) => row?.domain !== DOMAIN || !matchesId(row.entry_id, ENTRY_ID))) {
      throw settingsError("entry_not_loaded");
    }
    const scoped = this.#config.entry_id ?? null;
    const wanted = scoped
      ? rows.filter((row) => row.entry_id === scoped && row.state === "loaded")
      : rows.filter((row) => row.state === "loaded");
    if (!wanted.length) throw settingsError("entry_not_loaded");
    const loaded = [];
    for (const row of wanted) {
      const dto = await getSettings(flight.callWS, row.entry_id);
      if (!this.#scaleCurrent(flight)) return undefined;
      loaded.push({ entry: row.entry_id, dto });
    }
    return loaded;
  }

  async #saveScales() {
    this.#refreshScaleOwner();
    const tanks = this.#scaleChanges();
    if (!this.#scaleBaseline || this.#scaleBlocked || !tanks?.length) return;
    const flight = this.#startScaleFlight();
    if (!flight) return;
    const current = () => this.#scaleCurrent(flight);
    text(this.#scaleNotice, "正在套用量程並重新讀回…");
    this.#syncScaleControls();
    const applied = [];
    try {
      // Validate every target entry before the first write: a scope change
      // held at discovery must abort with nothing applied, and an entry
      // unloaded since load must fail closed instead of half-writing.
      const rows = await flight.callWS({ type: "config_entries/get", domain: DOMAIN });
      if (!current()) return;
      if (!Array.isArray(rows) || rows.some((row) => row?.domain !== DOMAIN || !matchesId(row.entry_id, ENTRY_ID))) {
        throw settingsError("entry_not_loaded");
      }
      for (const row of tanks) {
        const match = rows.find((item) => item.entry_id === row.entry);
        if (!match || match.state !== "loaded") throw settingsError("entry_not_loaded");
      }
      const byEntry = new Map();
      for (const row of tanks) {
        if (!this.#scaleBaseline.has(row.entry)) throw settingsError("scope_changed");
        const list = byEntry.get(row.entry) ?? [];
        list.push(row);
        byEntry.set(row.entry, list);
      }
      for (const [entry, entryChanges] of byEntry) {
        const baseline = this.#scaleBaseline.get(entry);
        const payload = { tanks: entryChanges.map(({ id, scale_max_m }) => ({ id, scale_max_m })) };
        const readback = await applySettings(flight.callWS, entry, baseline, payload, current);
        if (!current()) return;
        const expected = new Map(entryChanges.map((row) => [row.id, row.scale_max_m]));
        const zones = baseline.zones.map((zone) => ({ ...zone, tanks: zone.tanks.map((row) =>
          expected.has(row.id) ? { ...row, scale_max_m: expected.get(row.id) } : row) }));
        if (!sameJson(zones, readback.zones) || readback.source_snapshot !== baseline.source_snapshot) {
          throw settingsError("readback_required");
        }
        applied.push(entry);
      }
      const loaded = await this.#collectScaleEntries(flight);
      if (!loaded || !current()) return;
      this.#showScaleRows(loaded);
      text(this.#scaleNotice, "已套用並重新讀回確認。");
    } catch (error) {
      if (!current()) return;
      if (["scope_changed", "entry_not_loaded", "ambiguous_entry"].includes(error?.code)) this.#purgeScales();
      this.#scaleBlocked = true;
      text(this.#scaleNotice, (applied.length ? "部分量程已套用；" : "") +
        settingsMessage(error, "無法確認量程是否已套用；請重新讀取並核對。"));
    } finally {
      this.#finishScaleFlight(flight);
    }
  }

  #change(key, value) {
    this.#config = { ...this.#config, [key]: value };
    this.#configKey = stableConfigKey(this.#config);
    this.#refreshScaleOwner();
    this.#render();
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: structuredClone(this.#config) }, bubbles: true, composed: true }));
  }

  #render() {
    if (!this.#config) return;
    // The shared-alarm tab badge is live on every host push; the pane itself
    // re-renders from the latest projections while its tab is selected.
    const groupView = this.#groupView();
    this.#syncGroupBadge(groupView);
    if (this.#selected === "groups") this.#renderGroups(groupView);
    const states = this.#hass?.states ?? {};
    const zones = scopedZones(states, this.#config);
    // The scope list and inventory follow the same configured tank order as the card.
    for (const zone of zones) zone.tanks = sortedByOrder(zone.tanks, this.#config.tank_order);
    const manual = manualFrom(states);
    const inventoryState = zones.flatMap((zone) => zone.tanks.map((tank) => !!depthFrom(states[tank.entity])));
    const entries = this.#entryRows();
    const signature = JSON.stringify([zones, [...manual].map(([id, roles]) => [id, [...roles].map(([role, actions]) =>
      [role, !!actions.get("status")])]), inventoryState, this.#configKey, this.#hass?.user?.is_admin,
    entries === null ? null : entries.map((row) => row.entry_id)]);
    if (signature === this.#signature) return;
    this.#signature = signature;
    this.#renderDisplay(zones, states, manual);
  }

  #entryRows() {
    // The picker reads the frontend's client-side entry cache, never the WS
    // transport: the display editor stays free of private reads by contract.
    // A host without the cache (or a single-entry install) hides the picker.
    const entries = this.#hass?.config?.entries;
    if (!entries || typeof entries !== "object" || Array.isArray(entries)) return null;
    return Object.entries(entries)
      .filter(([, row]) => row?.domain === DOMAIN)
      .map(([entry_id, row]) => ({ entry_id, title: typeof row?.title === "string" ? row.title : "" }));
  }

  #initDisplayOptions() {
    const displayCard = element("section", "editor-section");
    const switchRow = (key, label, defaultChecked) => {
      const row = element("div", "row");
      const caption = element("p", "lbl");
      text(caption, label);
      const control = nativeSwitch(label);
      this.#displaySwitches.set(key, { control, defaultChecked });
      wireSwitch(control, (checked) => {
        if (this.isConnected && checked !== (this.#config[key] ?? defaultChecked)) this.#change(key, checked);
      });
      row.append(caption, control);
      return row;
    };
    const modeRow = element("div", "row");
    const modeLabels = element("div");
    const modeLabel = element("p", "lbl");
    text(modeLabel, "顯示模式");
    const modeHint = element("p", "hint");
    text(modeHint, "只影響本卡片的呈現，不改整合設定或任何控制；門檻標記顯示於細型卡片的水位表。");
    modeLabels.append(modeLabel, modeHint);
    modeRow.append(modeLabels);
    this.#displayMode = nativeSegmented([
      ["thin", "細型卡片"],
      ["dense", "濃縮面板"],
    ], this.#config.display_mode, (mode) => this.#change("display_mode", mode), "卡片顯示模式");
    modeRow.append(this.#displayMode);
    displayCard.append(switchRow("show_details", "顯示詳細狀態", false), modeRow);
    for (const { key, label } of REFILL_MARKERS) {
      displayCard.append(switchRow(key, label, true));
    }
    this.#panes.get("display").append(displayCard);
  }

  #renderDisplay(zones, states, manual) {
    const focus = this.shadowRoot.activeElement;
    const focusKey = focus?.dataset.editorFocus;
    // A native switch may render its focus target asynchronously. Keep it
    // mounted through edits and HA config echoes; never refocus a new switch.
    if (!this.#displayMode) this.#initDisplayOptions();
    for (const [key, { control, defaultChecked }] of this.#displaySwitches) {
      syncSwitch(control, this.#config[key] ?? defaultChecked);
    }
    for (const choice of this.#displayMode.children) {
      choice.setAttribute("aria-checked", String(choice.dataset.value === this.#config.display_mode));
    }

    const note = element("p", "note");
    note.append("未選區域或水桶代表顯示全部。");
    note.append(document.createElement("br"));
    note.append("顯示範圍用上方「儲存」保存；各區共用門檻請在卡片上調整。");

    const rangeCard = element("section", "editor-section");
    rangeCard.append(note);
    if (zones.length === 0) {
      const empty = element("p", "empty-state");
      text(empty, "目前無可讀水桶。");
      rangeCard.append(empty);
    }
    for (const [zi, zone] of zones.entries()) {
      const zonesSelected = this.#config.zone_ids.length > 0;
      const zoneSelected = this.#config.zone_ids.includes(zone.id);
      const tankCount = zone.tanks.length;
      const tankSel = zone.tanks.filter((tank) => this.#config.tank_ids.includes(tank.id)).length;
      const badgeClass = zoneSelected ? "all" : "";
      const badge = !zonesSelected ? "全部顯示" : !zoneSelected ? "已隱藏" :
        `已顯示 ${tankSel === 0 || tankSel === tankCount ? tankCount : tankSel}／${tankCount} 桶`;
      const accordion = element("section", "accordion zone-accordion");
      accordion.dataset.zoneId = zone.id;
      const head = accordionHeader(zone.name, badge, badgeClass);
      head.dataset.editorFocus = `group:${zone.id}`;
      const body = element("div", "acc-body");
      const zoneCheck = element("label", "zone-check");
      const zoneBox = element("input");
      zoneBox.type = "checkbox";
      zoneBox.checked = zoneSelected;
      zoneBox.indeterminate = zoneSelected && tankSel > 0 && tankSel < tankCount;
      zoneBox.setAttribute("aria-label", zone.name);
      zoneBox.dataset.editorFocus = `zone:${zone.id}`;
      zoneBox.addEventListener("change", () => {
        const ids = this.#config.zone_ids.filter(id => id !== zone.id);
        if (zoneBox.checked) ids.push(zone.id);
        this.#change("zone_ids", ids);
      });
      const zoneLabel = element("span", "zone-state");
      text(zoneLabel, zoneSelected ?
        (tankSel === 0 ? "顯示整區" : tankSel === tankCount ? "顯示全部桶" : "已顯示部分桶") : "顯示此區");
      zoneCheck.append(zoneBox, zoneLabel);
      body.append(zoneCheck);
      const list = element("div", zoneSelected ? "tank-list" : "tank-list dimmed");
      for (const [pos, tank] of zone.tanks.entries()) {
        const row = element("div", "chk-row");
        const label = element("label", "chk-label");
        const box = element("input");
        box.type = "checkbox";
        box.setAttribute("aria-label", `${zone.name} · ${tank.name}`);
        box.checked = this.#config.tank_ids.includes(tank.id);
        box.dataset.editorFocus = `tank:${tank.id}`;
        box.addEventListener("change", () => {
          const ids = this.#config.tank_ids.filter(id => id !== tank.id);
          if (box.checked) ids.push(tank.id);
          this.#change("tank_ids", ids);
        });
        const rowName = element("span", "tank-name");
        text(rowName, tank.name);
        label.append(box, rowName);
        const moves = element("div", "row-moves");
        moves.append(
          this.#moveButton("↑", `將『${zone.name} · ${tank.name}』上移`, pos === 0,
            () => this.#moveTank(zone.id, tank.id, -1), `tank:${tank.id}:up`),
          this.#moveButton("↓", `將『${zone.name} · ${tank.name}』下移`, pos === zone.tanks.length - 1,
            () => this.#moveTank(zone.id, tank.id, 1), `tank:${tank.id}:down`),
        );
        row.append(label, moves);
        list.append(row);
      }
      body.append(list);
      accordion.append(head, body);
      const open = this.#openZones.get(zone.id) ?? (zi === 0);
      setPanelState(accordion, open);
      wireAccordion(accordion, (state) => this.#openZones.set(zone.id, state));
      rangeCard.append(accordion);
    }
    for (const id of this.#config.zone_ids.filter(id => !zones.some(zone => zone.id === id))) {
      const offline = element("p", "hint-line");
      text(offline, `目前無法讀取 · ${id}`);
      rangeCard.append(offline);
    }
    const reset = button("order-reset");
    text(reset, "重設為預設順序");
    reset.disabled = !this.#config.tank_order.length;
    reset.dataset.editorFocus = "order:reset";
    reset.addEventListener("click", () => this.#change("tank_order", []));
    rangeCard.append(reset);
    const inventoryCard = this.#renderInventory(zones, states, manual);

    const picker = this.#renderEntryPicker(this.#entryRows());
    this.#panes.get("scope").replaceChildren(...(picker ? [picker] : []), rangeCard);
    this.#panes.get("inventory").replaceChildren(inventoryCard);
    if (focusKey) {
      const replacement = [...this.#panes.get(this.#selected).querySelectorAll("[data-editor-focus]")]
        .find((node) => node.dataset.editorFocus === focusKey);
      // A move button may be disabled after the rebuild (zone edge); never focus a dead control.
      if (replacement && !replacement.disabled) replacement.focus({ preventScroll: true });
      else this.#tabs.get(this.#selected).focus({ preventScroll: true });
    }
  }

  #moveButton(glyph, aria, disabled, onClick, focusKey) {
    const btn = button("move-btn");
    text(btn, glyph);
    btn.setAttribute("aria-label", aria);
    btn.disabled = disabled;
    btn.dataset.editorFocus = focusKey;
    btn.addEventListener("click", onClick);
    return btn;
  }

  #renderEntryPicker(rows) {
    // Only a multi-entry install needs an explicit pick; a single entry stays
    // on auto-discovery and a host without the entry cache hides the picker.
    if (!Array.isArray(rows) || rows.length < 2) return null;
    const card = element("section", "editor-section");
    const label = element("p", "lbl");
    text(label, "顯示區域");
    const hint = element("p", "hint");
    text(hint, "多區安裝：每張卡片顯示一個區域；共用門檻與量程的讀取及套用也只影響所選區域。");
    const select = element("select", "entry-select");
    const placeholder = element("option");
    placeholder.value = "";
    text(placeholder, "請選擇區域…");
    select.append(placeholder);
    for (const row of rows) {
      const option = element("option");
      option.value = row.entry_id;
      text(option, typeof row.title === "string" && row.title.trim() ? row.title : row.entry_id);
      if (row.entry_id === this.#config.entry_id) option.selected = true;
      select.append(option);
    }
    select.setAttribute("aria-label", "顯示區域");
    select.dataset.editorFocus = "entry:select";
    select.addEventListener("change", () => this.#change("entry_id", select.value || null));
    card.append(label, hint, select);
    return card;
  }

  // Canonical rebuild: the order list is each zone's tanks concatenated in display
  // order. A move swaps inside one zone's segment only, so tanks never cross zones.
  #moveTank(zoneId, tankId, delta) {
    const zones = scopedZones(this.#hass?.states ?? {}, this.#config);
    const order = this.#config.tank_order;
    const idsOf = (zone) => sortedByOrder(zone.tanks, order).map((tank) => tank.id);
    const target = zones.find((zone) => zone.id === zoneId);
    if (!target) return;
    const segment = idsOf(target);
    const from = segment.indexOf(tankId);
    const to = from + delta;
    if (from === -1 || to < 0 || to >= segment.length) return;
    [segment[from], segment[to]] = [segment[to], segment[from]];
    const next = [];
    for (const zone of zones) next.push(...(zone.id === zoneId ? segment : idsOf(zone)));
    this.#change("tank_order", next);
  }

  #renderInventory(zones, states, manual) {
    const card = element("section", "editor-section");
    const help = element("p", "dim inv-help");
    text(help, "此處列出可讀取的水桶與手動控制。若要新增、改名或變更綁定，在整合的「設定」選單選擇對應的區域或水桶操作。");
    card.append(help);
    const statusCell = (ok, label) => {
      const cell = element("td");
      const mark = element("span", "cell");
      const dot = element("span", ok ? "dot ok" : "dot");
      mark.append(dot, " ", label);
      cell.append(mark);
      return cell;
    };
    for (const zone of zones) {
      const zoneSection = element("section", "inv-zone");
      zoneSection.dataset.zoneId = zone.id;
      const zoneHead = element("p", "inv-zone-head");
      zoneHead.append(zone.name, " ");
      const count = element("span", "inv-count");
      text(count, `· ${zone.tanks.length} 桶`);
      zoneHead.append(count);
      zoneSection.append(zoneHead);
      const table = element("table", "inv-table");
      const colgroup = document.createElement("colgroup");
      colgroup.append(element("col", "c-name"), element("col", "c-st"), element("col", "c-st"), element("col"));
      const headRow = document.createElement("tr");
      for (const caption of ["桶", "水位感測", "補水輸出", "告警輸出"]) {
        const th = document.createElement("th");
        text(th, caption);
        headRow.append(th);
      }
      table.append(colgroup, headRow);
      const tbody = document.createElement("tbody");
      const anyControlled = zone.tanks.some((tank) => ROLES.some((role) => manual.get(tank.id)?.get(role)?.get("status")));
      for (const tank of zone.tanks) {
        const row = element("tr", "inv-tank");
        const name = element("td", "name");
        text(name, tank.name);
        row.append(name);
        row.append(statusCell(!!depthFrom(states[tank.entity]), depthFrom(states[tank.entity]) ? "有讀值" : "無可用讀值"));
        for (const role of ROLES) {
          const controlled = !!manual.get(tank.id)?.get(role)?.get("status");
          row.append(statusCell(controlled, controlled ? "受控" : "未提供"));
        }
        tbody.append(row);
      }
      table.append(tbody);
      zoneSection.append(table);
      if (!anyControlled) {
        const summary = element("p", "inv-summary");
        text(summary, "此區未提供手動控制按鈕。");
        zoneSection.append(summary);
      }
      card.append(zoneSection);
    }
    const link = element("a", "options-link");
    link.href = OPTIONS_PATH;
    link.hidden = this.#hass?.user?.is_admin !== true;
    const arrow = element("span");
    arrow.setAttribute("aria-hidden", "true");
    text(arrow, " →");
    link.append("前往整合設定：區域與水桶", arrow);
    card.append(link);
    return card;
  }
}

if (!customElements.get(EDITOR_TAG)) customElements.define(EDITOR_TAG, UninusWaterDashboardEditor);
if (!customElements.get(TAG)) customElements.define(TAG, UninusWaterDashboard);
const picker = window.customCards ??= [];
if (!picker.some((card) => card.type === TAG)) {
  picker.push({
    type: TAG,
    name: "補水控制",
    description: "按區顯示水位、門檻預覽與已啟用的手動控制。",
    preview: true,
  });
}
// 操作履歷面板（路線圖項目 4 v2）：把 history_get 回來的每 entry 軌跡
// 渲染成可篩選清單。純 DOM builder 放這裡，卡片類別只負責生命週期與
// 抓取（04_card.js 的 #createZoneHistory／#loadZoneHistory）。

const pad2 = (value) => String(value).padStart(2, "0");

function formatHistoryTime(timestamp) {
  if (!timestamp) return "—";
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "—";
  const time = `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  // Same-day entries show only the clock; older ones carry the date so the
  // trail stays readable across days.
  return date.toDateString() === new Date().toDateString()
    ? time
    : `${date.getMonth() + 1}-${date.getDate()} ${time}`;
}

function historyCategory(operation) {
  return OPERATION_CATEGORY[operation] ?? "other";
}

function filterHistoryRecords(records, filter) {
  if (!filter || filter === "all") return [...records];
  return records.filter((record) => historyCategory(record?.operation) === filter);
}

function historyActorLabel(actor) {
  if (!actor) return { text: "系統", title: "" };
  return { text: String(actor).slice(0, 8), title: String(actor) };
}

function historyReasonText(reason) {
  if (!reason) return "";
  return Object.hasOwn(HISTORY_REASON, reason) ? HISTORY_REASON[reason] : String(reason);
}

function buildHistoryRow(record, labels) {
  const row = element("div", "zone-history-row");
  const error = record?.result === "error";
  if (error) row.classList.add("error");
  const time = element("span", "hist-time");
  text(time, formatHistoryTime(record?.timestamp));
  const op = element("span", "hist-op");
  text(op, Object.hasOwn(OPERATION_LABEL, record?.operation)
    ? OPERATION_LABEL[record.operation]
    : record?.operation || "操作");
  const tank = element("span", "hist-tank");
  text(tank, record?.tank_id ? labels.get(record.tank_id) ?? "（已移除）" : "區");
  const result = element("span", "hist-result");
  text(result, RESULT_LABEL[record?.result] ?? record?.result ?? "");
  if (error) result.classList.add("bad");
  const actor = historyActorLabel(record?.actor);
  const who = element("span", "hist-actor");
  text(who, actor.text);
  if (actor.title) who.title = actor.title;
  row.append(time, op, tank, result, who);
  const reason = historyReasonText(record?.reason);
  if (reason) {
    const why = element("span", "hist-reason");
    text(why, reason);
    row.append(why);
  }
  return row;
}

function renderHistoryList(state) {
  const list = state.list;
  list.replaceChildren();
  if (state.loading) {
    const loading = element("p", "zone-history-empty");
    text(loading, "載入中…");
    list.append(loading);
    return;
  }
  // A failed load leaves records null; the notice carries the message.
  if (state.records === null) return;
  const records = filterHistoryRecords(state.records, state.filter);
  if (!records.length) {
    const empty = element("p", "zone-history-empty");
    text(empty, state.records.length ? "此篩選條件無記錄" : "尚無操作記錄");
    list.append(empty);
    return;
  }
  const labels = new Map((state.zone?.tanks ?? []).map(({ id, name }) => [id, name]));
  for (const record of records) list.append(buildHistoryRow(record, labels));
}