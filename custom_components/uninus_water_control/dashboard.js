const TAG = "uninus-water-dashboard";
const DOMAIN = "uninus_water_control";
const ATTRIBUTE = "uninus_water_dashboard";
const MANUAL = "uninus_water_manual";
const PREVIEW = "uninus_water_thresholds";
const PREVIEW_KEYS = ["version", "zone_id", "tank_id", "kind"];

const PREVIEW_TYPES = new Map([
  ["refill_preview", { domain: /^sensor\.[a-z0-9_]+$/,
    states: ["refill_threshold", "between_thresholds", "stop_threshold", "unavailable"] }],
  ["low_level_alarm", { domain: /^binary_sensor\.[a-z0-9_]+$/,
    states: ["on", "off", "unavailable"] }],
]);
const ROLES = ["refill", "alarm"];
const ACTIONS = ["start", "stop", "reset"];
const PHASES = ["idle", "starting", "running", "stopping", "fault", "unknown"];
const FEEDBACK = ["on", "off", "unknown"];
const OPTIONS_PATH = "/config/integrations/integration/uninus_water_control";
const OUTPUT = { refill: "補水輸出", alarm: "告警輸出" };
// 補水 role keeps the two-button control surface (Start/Stop/Reset); 告警 role
// is display-only (its state is read on the output line and in details).
const ACTION_LABEL = {
  refill: { start: "開始", stop: "停止", reset: "重置" },
  alarm: { start: "開始", stop: "停止", reset: "重置" },
};
const PHASE_LABEL = { idle: "待命", starting: "啟動中", running: "運轉中", stopping: "停止中", fault: "故障", unknown: "未知" };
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
const refillText = ([low, high]) => `補水門檻　${low}／${high} m`;
const alarmText = ([low, seconds]) => `低液位告警　≤ ${low} m · ${seconds} 秒`;
const chipRefillText = ([low, high]) => `${low} – ${high} m`;
const chipAlarmText = ([low, seconds]) => `≤ ${low} m · ${seconds} 秒`;
const scaleText = (max) => `水位量程：0–${max} m`;
const NO_SCALE = "未設定水位量程";
const UNAVAILABLE = "液位讀值不可用";

// Layout and palette from the approved proposal's product area (not its demo host).
const STYLE = `
  :host { display:block; min-width:0; }
  .shell {
    container: water-console / inline-size; padding:14px; border-radius:16px;
    border:1px solid var(--line);
    box-shadow:0 14px 35px rgba(20,40,55,.16);
    --bg:#F4F6FA; --card:#FFFFFF; --tint:#F6F9FC; --ink:#202735; --muted:#8591A6; --muted-line:#6b7a8d;
    --line:#DCE3EF; --panel:#EDF1F7; --panel-line:#E6EBF3;
    --accent:#00AEEF; --accent-deep:#0097d8; --cyan-bg:#DDF6FD; --good:#086352; --good-bg:#D9F4ED;
    --high:#FF3038; --high-bg:#F4DCDD; --high-border:#FF7078; --low:#175a92; --low-bg:#e3f0fa;
    --neutral:#5F6E82; --neutral-bg:#EDF1F7; --wait:#b45309; --wait-bg:#fbeed9;
    background:var(--bg); color:var(--ink); font:14px/1.45 system-ui,'Microsoft JhengHei',sans-serif;
  }
  .shell[data-dark] {
    box-shadow:0 14px 35px rgba(0,0,0,.45);
    --bg:#17232e; --card:#243442; --tint:#1d2b38; --ink:#e3eff9; --muted:#b5c7d8; --muted-line:#a3b7c9;
    --line:#496173; --panel:#233648; --panel-line:#39566e;
    --accent:#15638d; --accent-deep:#0d4770; --cyan-bg:#25435c; --good:#b3efdc; --good-bg:#274c47;
    --high:#ffd1ca; --high-bg:#623635; --high-border:#8c4a4a; --low:#c3deff; --low-bg:#294563;
    --neutral:#d2e3f0; --neutral-bg:#354859; --wait:#ffe0aa; --wait-bg:#574127;
  }
  *, *::before, *::after { box-sizing:border-box; }
  [hidden] { display:none !important; }
  h1,h2,h3,p { margin:0; }
  h1 { font-size:25px; line-height:1.17; font-weight:800; letter-spacing:-.01em; }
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
  .pagehead { display:flex; align-items:flex-start; justify-content:space-between; gap:10px; margin-bottom:12px; letter-spacing:-.005em; }
  .pagehead .brand { margin:0 0 5px; font-size:10px; font-weight:800; letter-spacing:.18em; color:var(--cyan-deep); text-transform:uppercase; }
  .pagehead h1 { font-size:23px; line-height:1.2; font-weight:800; letter-spacing:-.01em; }
  .pagehead .sub { font-size:12px; color:var(--muted); margin-top:4px; }
  .dim { color:var(--muted); font-size:12px; letter-spacing:0; }
  .pill { font-size:11px; line-height:1.3; font-weight:700; padding:3px 10px; border-radius:999px;
    background:var(--neutral-bg); color:var(--neutral); overflow-wrap:anywhere; white-space:nowrap; }
  .pill.good { background:var(--good-bg); color:var(--good); }
  .pill.high { background:var(--high-bg); color:var(--high); }
  .pill.wait { background:var(--wait-bg); color:var(--wait); }
  .notice { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:9px 12px; margin-bottom:10px; }
  .zones { display:grid; gap:18px; align-items:start; }
  .zone { display:block; min-width:0; }
  .zone-head { margin:2px 2px 10px; gap:10px; }
  .zone-head h2 { color:var(--ink); font-size:16.5px; }
  .zone-head .dim { color:var(--muted); margin-top:3px; }
  .tanks { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr)); gap:12px; }
  .tank {
    background:var(--card); border:1px solid var(--line); border-radius:15px; padding:13px 14px 14px; min-width:0;
    box-shadow:0 1px 3px rgba(20,40,55,.06),0 8px 24px rgba(20,40,55,.035);
  }
  .tank .flex { gap:9px; }
  .tank-title { min-width:0; }
  .tank-zone { display:block; font-size:11px; color:var(--muted); margin-top:1px; }
  h2,h3,.diagnostics,.manual-dialog { overflow-wrap:anywhere; }
  .readout { justify-content:flex-start; flex-wrap:nowrap; align-items:center; gap:12px; margin:5px 0 10px; }
  .level {
    flex:1; display:block; min-width:0; text-align:start; padding:0;
    min-height:44px; border:0; border-radius:5px; background:transparent; cursor:pointer;
  }
  .level:hover .value { text-decoration:underline; }
  .vessel { position:relative; display:grid; align-items:end; overflow:hidden; width:47px; height:88px; flex:none;
    border:1px solid var(--panel-line); border-radius:8px; background:var(--panel); }
  .vessel::after { content:''; position:absolute; inset:0;
    background:repeating-linear-gradient(0deg, transparent 0 13px, rgba(255,255,255,.55) 13px 14px); pointer-events:none; }
  .water { position:relative; width:100%; background:linear-gradient(180deg,#08B4EE,#0988D8); transition:height .7s cubic-bezier(.2,.7,.25,1), background .35s; overflow:hidden; }
  .water.full { background:linear-gradient(180deg,#16C181,#089E66); }
  .water.alert { background:linear-gradient(180deg,#FF6C70,#E52329); }
  .water.running::before { content:''; position:absolute; top:0; bottom:0; width:46%; z-index:2;
    background:linear-gradient(90deg,transparent,rgba(255,255,255,.42),transparent); animation:water-shimmer 1.6s linear infinite; }
  .water.running::after { content:''; position:absolute; inset:0; z-index:1;
    background-image:radial-gradient(circle 2.5px at 30% 70%,rgba(255,255,255,.75) 0 2.5px,transparent 3px),
                     radial-gradient(circle 1.8px at 65% 55%,rgba(255,255,255,.65) 0 1.8px,transparent 2.2px),
                     radial-gradient(circle 2.2px at 45% 35%,rgba(255,255,255,.6) 0 2.2px,transparent 2.6px);
    background-size:36px 28px,30px 24px,42px 32px; animation:water-bubbles 2.4s linear infinite; }
  @keyframes water-shimmer { from { transform:translateX(-110%); } to { transform:translateX(110%); } }
  @keyframes water-bubbles { from { background-position:0 0,0 0,0 0; } to { background-position:0 -28px,0 -24px,0 -32px; } }
  .vessel-marker { position:absolute; left:0; right:0; height:0; z-index:4; border-top:2px dashed #fff;
    box-shadow:0 0 0 1px rgba(20,40,55,.18); pointer-events:none; }
  .vessel-marker .marker-flag { position:absolute; left:0; transform:translateY(-50%); font-size:7px; font-weight:800; color:#fff;
    padding:1px 3px; border-radius:4px; line-height:1.15; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:100%; background:#FF3038; }
  .vessel.alert { border-color:var(--high-border); animation:vessel-throb 1.35s ease-in-out infinite; }
  @keyframes vessel-throb { 0%,100% { box-shadow:0 0 0 0 rgba(255,48,56,0); } 50% { box-shadow:0 0 0 1px rgba(255,48,56,.55),0 0 14px rgba(255,48,56,.35); } }
  .tank.refilling .dropicon { animation:drop-pulse 1.6s ease-in-out infinite, rise-flash .9s ease-out 1; }
  @keyframes drop-pulse { 0%,100% { transform:scale(1); opacity:1; } 50% { transform:scale(.88); opacity:.8; } }
  @keyframes rise-flash { 0% { box-shadow:0 0 0 0 rgba(8,180,238,.55); } 100% { box-shadow:0 0 0 12px rgba(8,180,238,0); } }
  @media (prefers-reduced-motion: reduce) { .water, .water.running::before, .water.running::after, .vessel.alert, .tank.refilling .dropicon { animation:none; transition:none; } }
  .reading { min-width:0; font-size:29px; font-weight:800; letter-spacing:-.045em; line-height:1.05; }
  .value { overflow-wrap:anywhere; }
  .reading small { font-size:12.5px; letter-spacing:0; font-weight:700; color:var(--muted); margin-left:3px; }
  .relation { display:block; font-weight:600; letter-spacing:0; margin-top:5px; overflow-wrap:anywhere; font-size:12px; color:#5F6E82; }
  .relation[data-tone="alarm"] { color:var(--high); font-weight:800; }
  .relation[data-tone="limit"] { color:var(--low); }
  .relation[data-tone="unknown"] { color:var(--wait); }
  .tank[data-low-level-active] { border-color:var(--high-border);
    box-shadow:0 0 0 1px rgba(255,112,120,.35),0 10px 28px rgba(20,40,55,.05); }
  .dropicon { width:34px; height:34px; border-radius:50%; display:grid; place-items:center; flex:none;
    background:var(--cyan-bg); color:#08B4EE; }
  .dropicon svg { width:17px; height:21px; }
  .dropicon svg path { stroke:#202735; stroke-width:1.4; stroke-linejoin:round; fill:#08B4EE; }
  .tank .flex { align-items:center; }
  .global-pill { font-size:.82rem; font-weight:750; padding:5px 12px; border-radius:999px; white-space:nowrap;
    background:var(--good-bg); color:var(--good); margin-left:auto; }
  .global-pill[data-state="alarm"] { background:var(--high-bg); color:var(--high); }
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
  .zone-thresholds-row label { font-size:12px; color:var(--muted-line); font-weight:650; white-space:nowrap; }
  .zone-thresholds-row input[type=range] { padding:0; min-height:30px; accent-color:var(--accent); width:100%; border:0; background:transparent; cursor:pointer; }
  .zone-thresholds-row output { font-size:13px; font-weight:750; color:var(--ink); font-variant-numeric:tabular-nums; text-align:right; white-space:nowrap; }
  .zone-thresholds-help { font-size:11px; color:var(--muted); margin:6px 2px 0; line-height:1.5; }
  .zone-thresholds-actions { display:flex; align-items:center; justify-content:flex-end; gap:8px; margin-top:11px; flex-wrap:wrap; }
  .zone-thresholds-notice { font-size:11px; color:var(--muted); margin-right:auto; line-height:1.4; }
  .zone-thresholds-actions button { min-height:32px; font-size:12px; font-weight:700; padding:5px 13px; border-radius:8px; border:1px solid var(--line); background:#fff; cursor:pointer; color:var(--ink); }
  .zone-thresholds-actions button.save { background:var(--accent); border-color:var(--accent); color:#fff; }
  .zone-thresholds-actions button:disabled { opacity:.5; cursor:not-allowed; }
  .zone-thresholds-scales { margin-top:12px; padding-top:10px; border-top:1px dashed var(--panel-border); }
  .zone-thresholds-scales h3 { font-size:11.5px; font-weight:700; color:var(--muted-line); letter-spacing:.05em; text-transform:uppercase; margin:0 0 6px 2px; }
  .zone-thresholds-scale-row { display:grid; grid-template-columns:minmax(0,1fr) 86px 12px; align-items:center; gap:9px; margin:5px 0; }
  .zone-thresholds-scale-row span { min-width:0; overflow-wrap:anywhere; font-size:12.5px; font-weight:650; color:var(--ink); }
  .zone-thresholds-scale-row input { width:100%; font:inherit; font-size:13px; padding:5px 8px; text-align:right; border:1px solid var(--line); border-radius:8px; background:#fff; color:var(--ink); }
  .zone-thresholds-scale-row input:focus-visible { outline:2px solid var(--accent); outline-offset:1px; border-color:var(--accent); }
  .zone-thresholds-scale-row em { font-size:12px; color:var(--muted); font-style:normal; text-align:left; }
  .zone-thresholds.hidden { display:none !important; }

  .info { display:grid; align-content:start; line-height:1.30; font-size:11.5px; margin-bottom:10px; gap:2px; color:var(--muted); }
  .info span { overflow-wrap:anywhere; }
  .commands { display:grid; }
  .action-slot { display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px; }
  .manual-pending,.manual-fault,.manual-message { grid-column:1 / -1; margin-top:6px; }
  .btn-start { background:linear-gradient(180deg,#00AEEF,#0097d8); color:#fff; border:1px solid #00AEEF;
    box-shadow:0 1px 2px rgba(0,140,190,.35); font-weight:750; }
  .btn-stop { background:#FCF4F4; color:#FF969C; border:1px solid #FFC5C9; }
  .btn-reset { background:#ffffff; color:#9297A1; border:1px solid #EDF0F5; box-shadow:inset 0 0 0 1px #eceff4; }
  .commands .btn-start:disabled { background:#dfe6ee; color:#9aa7b6; border-color:#d5dde6; box-shadow:none; }
  .commands .btn-stop:disabled { background:#f7f2f2; color:#cdbfc0; border-color:#eee3e3; }
  .commands .btn-reset:disabled { color:#c2c9d2; background:#fbfbfc; box-shadow:none; border-color:#ecedf2; }
  .diagnostics-toggle { min-height:0; border:0; background:transparent; padding:2px 9px; font-size:11px; font-weight:650;
    color:#667085; background:var(--neutral-bg); border-radius:999px; }
  .diagnostics-toggle::after { content:'▾' / ''; margin-inline-start:4px; }
  .diagnostics-toggle[aria-expanded=true]::after { content:'▴' / ''; }
  .diagnostics-toggle:hover { text-decoration:underline; }
  .diagnostics { display:grid; gap:4px; margin-top:8px; font-size:12px; border-top:1px dashed var(--panel-line); padding-top:8px; }
  .diagnostics button { width:100%; text-align:start; padding:4px 6px; min-height:0; border-radius:7px; border:1px solid var(--line); font-size:.86em; font-weight:600; }
  .manual-fault,.range-warning { color:var(--high); font-weight:700; }
  .manual-message:empty,.manual-fault:empty,.manual-pending:empty { display:none; }
  .manual-dialog {
    position:static; width:100%; max-width:none; margin:8px 0 0; padding:9px;
    border:1px solid var(--line); border-radius:10px; background:var(--card); color:var(--ink);
  }
  .manual-dialog p { margin:4px 0; }
  .manual-dialog-actions { display:flex; flex-wrap:wrap; justify-content:end; gap:6px; margin-top:2px; }
  /* Dense mode: compact, high-scannability layout (card-local, never touches config). */
  .shell[data-mode="dense"] { padding:11px 11px 13px; border-radius:14px; }
  .shell[data-mode="dense"] .zones { gap:13px; }
  .shell[data-mode="dense"] .zone { display:block; }
  .shell[data-mode="dense"] .tanks { grid-template-columns:1fr; gap:7px; }
  .shell[data-mode="dense"] .tank { border-radius:12px; padding:10px 11px; box-shadow:none; }
  .shell[data-mode="dense"] .tank .flex { gap:6px; }
  .shell[data-mode="dense"] .tank-zone { display:none; }
  .shell[data-mode="dense"] .level { min-height:0; }
  .shell[data-mode="dense"] .vessel { display:none; }
  .shell[data-mode="dense"] .reading { font-size:18px; }
  .shell[data-mode="dense"] .readout { margin:3px 0 6px; gap:8px; }
  .shell[data-mode="dense"] .relation { font-size:.72rem; margin-top:3px; }
  .shell[data-mode="dense"] .info { display:none; }
  .shell[data-mode="dense"] .zone-thresholds { margin-bottom:6px; }
  .shell[data-mode="dense"] .action-slot { gap:5px; }
  .shell[data-mode="dense"] .commands button { min-height:32px; font-size:.72rem; }
  .shell[data-mode="dense"] .dropicon { display:none; }
  .shell[data-mode="dense"] .pill { font-size:.68rem; padding:2px 9px; }
  .shell[data-mode="dense"] .global-pill { font-size:.68rem; padding:2px 9px; }
  .shell[data-mode="dense"] .zone-head { margin:1px 2px 7px; }
  .shell[data-mode="dense"] .zone-head h2 { font-size:14px; }
  .shell[data-mode="dense"] .zone-head .dim { font-size:11px; }
  .shell[data-mode="dense"] .readout { align-items:center; }
  .shell[data-mode="dense"] .diagnostics { margin-top:5px; padding-top:5px; }

  @container water-console (max-width:480px) {
    button { font-size:13px; }
    .vessel { width:32px; height:66px; }
    .reading { font-size:22px; }
    .zone-thresholds-panel { padding:3px 10px 11px; }
    .tank .pill { font-size:10px; }
    .tank h3 { font-size:13px; }
    .tank .flex { justify-content:flex-start; }
    .commands { gap:6px; }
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
  const wire = state.attributes?.uninus_water_display;
  if (state.entity_id !== entity || !wire || typeof wire !== "object" || Array.isArray(wire) || wire.version !== 1 ||
      Object.keys(wire).some((key) => !["version", "scale_max_m", "refill", "alarm"].includes(key))) return {};
  const validPair = (pair) => Array.isArray(pair) && pair.length === 2 &&
    Number.isFinite(pair[0]) && Number.isFinite(pair[1]);
  return {
    scale: Number.isFinite(wire.scale_max_m) && wire.scale_max_m > 0 ? wire.scale_max_m : undefined,
    refill: validPair(wire.refill) && wire.refill[0] < wire.refill[1] ? wire.refill : undefined,
    alarm: validPair(wire.alarm) && Number.isInteger(wire.alarm[1]) && wire.alarm[1] >= 1 ? wire.alarm : undefined,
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

function updateGauge(slot, depth, display, running) {
  const max = display?.scale;
  const measurable = max !== undefined && !!depth;
  slot.vessel.hidden = !measurable;
  text(slot.range, max === undefined ? NO_SCALE : scaleText(max));
  const outside = measurable && (depth.value < 0 || depth.value > max);
  slot.rangeMessage.hidden = !outside;
  text(slot.rangeMessage, outside ? "超出顯示量程" : "");
  // Threshold marker (refill low) + water color/state classes.
  const refill = display?.refill;
  let markerShown = false;
  if (measurable && refill) {
    const lowPct = (refill[0] / max) * 100;
    if (refill[0] < max) {
      markerShown = true;
      slot.marker.style.display = "block";
      slot.marker.style.bottom = `${Math.min(100, Math.max(0, lowPct))}%`;
      slot.markerFlag.textContent = `${refill[0].toFixed(2).replace(/\.00$/, "")} m`;
    }
  }
  slot.marker.hidden = !markerShown;
  // Color: full >= refill high, alert < refill low, else normal (cyan).
  const value = measurable ? depth.value : undefined;
  const full = measurable && refill && value >= refill[1];
  const alert = measurable && refill && value < refill[0];
  slot.water.classList.toggle("full", full);
  slot.water.classList.toggle("alert", alert);
  slot.water.classList.toggle("running", running && !alert);
  slot.vessel.classList.toggle("alert", alert);
  slot.host.classList.toggle("refilling", running);
  if (measurable) {
    const value = Math.min(max, Math.max(0, depth.value));
    slot.vessel.setAttribute("aria-valuemax", max);
    slot.vessel.setAttribute("aria-valuenow", value);
    slot.vessel.setAttribute("aria-label", scaleText(max));
    slot.water.style.height = `${value / max * 100}%`;
  }
}

function relationText(depth, display, refill, alarm) {
  if (!depth) return UNAVAILABLE;
  // The comparison and delayed preview are separate: a low reading does not
  // imply time-qualified alarm activity or that any physical output is ON.
  if (display.alarm && depth.value <= display.alarm[0]) {
    return depth.value < display.alarm[0] ? "↓ 低於告警門檻" : "↓ 達告警低門檻";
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
    status.max_runtime_seconds <= 300 && typeof status.can_start === "boolean";
}

function manualFrom(states) {
  const byTank = new Map();
  for (const [id, state] of Object.entries(states)) {
    const m = state?.attributes?.[MANUAL];
    if (typeof m?.tank_id !== "string" || !/^[0-9a-f]{32}$/.test(m.tank_id) ||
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

function validInventoryId(id) {
  return typeof id === "string" && /^[0-9a-f]{32}$/.test(id);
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
  // Missing indices are normal for a permission-filtered state map; collisions are not.
  const groups = [...zones.values()].filter((zone) => !zone.conflicted);
  const duplicateZoneSlots = duplicates(groups, "index");
  const duplicateTankIds = duplicates(tanks, "id");
  return groups.filter((zone) => !duplicateZoneSlots.has(zone.index)).filter((zone) => {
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
const nativeCard = () => {
  if (customElements.get("ha-card")) return element("ha-card");
  return element("section", "card");
};
const nativeSwitch = (checked, labelText) => {
  if (customElements.get("ha-switch")) {
    const sw = element("ha-switch");
    sw.setAttribute("aria-label", labelText);
    sw.checked = !!checked;
    return sw;
  }
  const sw = element("button", "switch-fallback");
  sw.type = "button";
  sw.setAttribute("role", "switch");
  sw.setAttribute("aria-label", labelText);
  sw.setAttribute("aria-checked", String(!!checked));
  sw.classList.toggle("on", !!checked);
  return sw;
};
const wireSwitch = (sw, onChange) => {
  if (sw.tagName === "HA-SWITCH") {
    sw.addEventListener("change", () => onChange(sw.checked));
    return;
  }
  sw.addEventListener("click", () => {
    const on = !sw.classList.contains("on");
    sw.classList.toggle("on", on);
    sw.setAttribute("aria-checked", String(on));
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
const nativeButton = (labelText, variant = "") => {
  const el = element(customElements.get("ha-button") ? "ha-button" : "button");
  if (el.tagName === "HA-BUTTON") {
    if (variant === "plain") el.setAttribute("appearance", "plain");
    else if (variant === "danger") el.setAttribute("variant", "danger");
  } else if (variant === "primary") {
    el.classList.add("primary");
  } else if (variant === "plain") {
    el.classList.add("ghost");
  }
  el.type = "button";
  text(el, labelText);
  return el;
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

class UninusWaterDashboard extends HTMLElement {
  #hass;
  #configured = false;
  #preview;
  #editMode;
  #config;

  #layout;
  #notice;
  #overview;
  #global;
  #globalAlarmCount = 0;
  #globalRunningCount = 0;
  #shell;
  #zones = new Map();
  #panels = new Map();
  #flights = new Map();
  #startInterlocks = new Map();
  #authority;
  #sessionEpoch = 0;
  #confirmation;
  #dialog;

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    const style = element("style");
    style.textContent = STYLE;
    this.#shell = element("div", "shell");
    this.#shell.lang = "zh-Hant";
    const head = element("header", "pagehead");
    const heading = element("div");
    const brand = element("p", "brand");
    text(brand, "UNiNUS / WATER CONTROL");
    const title = element("h1");
    const count = element("p", "sub");
    text(title, "補水控制");
    heading.append(brand, title, count);
    const globalPill = element("span", "global-pill");
    globalPill.dataset.state = "normal";
    globalPill.hidden = true;
    head.append(heading, globalPill);
    this.#shell.append(head);
    this.#layout = element("div", "zones");
    this.#notice = element("div", "notice");
    this.#notice.setAttribute("role", "status");
    this.#shell.append(this.#notice, this.#layout);
    this.#overview = { count };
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
      this.#closeConfirmation();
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
      this.#closeConfirmation();
      this.#clearPanelFeedback();
    }
    this.#hass = value;
    this.#render();
  }

  connectedCallback() {
    this.#render();
  }

  disconnectedCallback() {
    this.#closeConfirmation();
    this.#clearPanelFeedback();
  }

  #clearPanelFeedback() {
    this.#sessionEpoch++;
    for (const roles of this.#panels.values()) {
      for (const panel of roles.values()) {
        panel.feedback = undefined;
        panel.rejected = false;
        panel.startWait = undefined;
      }
    }
  }

  #closeConfirmation(after = "start") {
    const pending = this.#confirmation;
    const node = this.#dialog?.node;
    this.#confirmation = undefined;
    const restoreFocus = pending && node?.contains(this.shadowRoot.activeElement);
    if (node?.open) node.close();
    if (this.#dialog) text(this.#dialog.summary, "");
    node?.remove();
    if (!pending) return;
    if (restoreFocus && pending.panel.host.isConnected) {
      const preferred = pending.panel.buttons[after];
      const fallback = pending.panel.buttons.stop;
      const focus = [preferred, fallback, pending.panel.buttons.start].find((button) => !button.disabled && !button.hidden);
      (focus ?? pending.panel.readout).focus();
    }
  }

  #openConfirmation(panel) {
    const binding = this.#binding(panel);
    if (!binding || binding.key !== panel.key || !this.#allowed(panel, binding, "start")) return;
    this.#closeConfirmation();
    if (!this.#dialog) {
      const node = document.createElement("dialog");
      const title = document.createElement("strong");
      const summary = document.createElement("p");
      const warning = document.createElement("p");
      const actions = document.createElement("div");
      const cancel = document.createElement("button");
      const confirm = document.createElement("button");
      cancel.type = confirm.type = "button";
      node.className = "manual-dialog";
      title.id = "manual-confirm-title";
      node.setAttribute("aria-labelledby", title.id);
      actions.className = "manual-dialog-actions";
      cancel.autofocus = true;
      actions.append(cancel, confirm);
      node.append(title, summary, warning, actions);
      cancel.addEventListener("click", () => this.#closeConfirmation());
      node.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        this.#closeConfirmation();
      });
      confirm.addEventListener("click", () => {
        const confirmation = this.#confirmation;
        if (!confirmation || !node.open) return;
        this.#closeConfirmation("stop");
        void this.#press(confirmation.panel, "start", confirmation.key);
      });
      this.#dialog = { node, title, summary, warning, cancel, confirm };
    }
    this.#confirmation = { panel, key: binding.key };
    this.#refreshConfirmation(binding);
    // Modeless: this confirmation must never block either role's Stop button.
    panel.tankHost.append(this.#dialog.node);
    this.#dialog.node.show();
    this.#dialog.cancel.focus();
  }

  #refreshConfirmation(binding) {
    const pending = this.#confirmation;
    if (!pending) return;
    if (!binding || binding.key !== pending.key || !this.#allowed(pending.panel, binding, "start")) {
      this.#closeConfirmation();
      return;
    }

    const { title, summary, warning, cancel, confirm } = this.#dialog;
    text(title, ACTION_LABEL[pending.panel.role].start);
    text(summary, `${binding.tank.name} · 運轉上限：${binding.status.max_runtime_seconds} 秒`);
    text(warning, "確認安全後才開始。系統回報不代表實體裝置已動作。");
    text(cancel, "取消");
    text(confirm, "確認開始");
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
    if (!this.#operationView() || typeof this.#hass.callService !== "function" || this.#hass.connected === false ||
        this.#hass.user?.is_active === false ||
        !buttons[action] || this.#busy(panel, action, buttons[action])) return false;
    // Stop is never gated on the status of ON or on a Start transport flight.
    if (action === "stop") return true;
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

  async #press(panel, action, confirmKey) {
    const binding = this.#binding(panel);
    if (!binding || binding.key !== panel.key || (action === "start" && binding.key !== confirmKey) ||
        !this.#allowed(panel, binding, action)) return;
    if (action === "stop") this.#closeConfirmation();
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
  #zoneTokenMatches(epoch) {
    return epoch === this.#sessionEpoch;
  }

  #zoneAuthorized() {
    const hass = this.#hass;
    return authorizedEditor([hass?.user?.id, hass?.user?.is_admin, hass?.user?.is_active])
      && readyTransport([hass?.connection, hass?.connection?.connected, hass?.connected, hass?.callWS]);
  }

  #discoverZoneEntry(callWS, epoch) {
    return callWS({ type: "config_entries/get", domain: DOMAIN }).then((rows) => {
      if (epoch !== this.#sessionEpoch) throw settingsError("scope_changed");
      if (!Array.isArray(rows) || rows.some((row) => row?.domain !== DOMAIN || !matchesId(row.entry_id, ENTRY_ID))) {
        throw settingsError("entry_not_loaded");
      }
      if (rows.length > 1) throw settingsError("ambiguous_entry");
      if (!rows.length || rows[0].state !== "loaded") throw settingsError("entry_not_loaded");
      return rows[0].entry_id;
    });
  }

  #readZoneSettings(callWS, epoch, entry) {
    return callWS({ type: `${DOMAIN}/config_get`, version: 1, entry_id: entry }).then((value) => {
      if (epoch !== this.#sessionEpoch) throw settingsError("scope_changed");
      return readSettingsDto(value, entry);
    });
  }

  #ensureDraft(state) {
    if (!state.draft) state.draft = { refill: undefined, alarm: undefined, scales: {} };
    return state.draft;
  }

  #readScaleInput(input) {
    if (input.value === "") return null;
    const v = Number(input.value);
    return Number.isFinite(v) && v > 0 ? v : NaN;
  }

  #updateRefillDraft(state, kind) {
    const draft = this.#ensureDraft(state);
    if (draft.refill === undefined) {
      const live = state.live?.refill ?? state.saved?.refill;
      draft.refill = live ? [live[0], live[1]] : [parseFloat(state.sliders[0].input.value), parseFloat(state.sliders[1].input.value)];
    }
    if (kind === "min") draft.refill[0] = parseFloat(state.sliders[0].input.value);
    else draft.refill[1] = parseFloat(state.sliders[1].input.value);
  }

  #updateAlarmDraft(state, kind) {
    const draft = this.#ensureDraft(state);
    if (draft.alarm === undefined) {
      const live = state.live?.alarm ?? state.saved?.alarm;
      draft.alarm = live ? [live[0], live[1]] : [0, 1];
    }
    if (kind === "min") draft.alarm[0] = parseFloat(state.sliders[2].input.value);
    else draft.alarm[1] = Math.max(1, Math.round(parseFloat(state.sliders[3].input.value)));
  }

  #zoneDraftIsDirty(state) {
    const saved = state.saved, draft = state.draft;
    if (!saved || !draft) return false;
    if (draft.refill !== undefined && !sameJson(draft.refill, saved.refill)) return true;
    if (draft.alarm !== undefined && !sameJson(draft.alarm, saved.alarm)) return true;
    for (const [id, value] of Object.entries(draft.scales)) {
      if (saved.scales[id] !== value) return true;
    }
    return false;
  }

  #zoneDraftIsValid(state, draft) {
    if (draft.refill !== undefined && !validPair("refill", draft.refill)) return false;
    if (draft.alarm !== undefined && !validPair("alarm", draft.alarm)) return false;
    for (const value of Object.values(draft.scales)) {
      if (Number.isNaN(value)) return false;
      if (value !== null && !writableNumber(value)) return false;
    }
    return true;
  }

  #syncZoneThresholds(state) {
    const saved = state.saved, draft = state.draft;
    const refillShow = draft?.refill ?? state.live?.refill ?? saved?.refill;
    const alarmShow = draft?.alarm ?? state.live?.alarm ?? saved?.alarm;
    text(state.chipRefillValue, refillShow ? chipRefillText(refillShow) : "未設定");
    text(state.chipAlarmValue, alarmShow ? chipAlarmText(alarmShow) : "未設定");
    text(state.summaryLabel, this.#zoneDraftIsDirty(state) ? "共用門檻（草稿）" : "共用門檻");
    if (refillShow) {
      state.sliders[0].output.textContent = `${refillShow[0].toFixed(2)} m`;
      state.sliders[1].output.textContent = `${refillShow[1].toFixed(2)} m`;
    } else {
      state.sliders[0].output.textContent = "— m";
      state.sliders[1].output.textContent = "— m";
    }
    if (alarmShow) {
      state.sliders[2].output.textContent = `${alarmShow[0].toFixed(2)} m`;
      state.sliders[3].output.textContent = `${Math.round(alarmShow[1])} s`;
    } else {
      state.sliders[2].output.textContent = "— m";
      state.sliders[3].output.textContent = "— s";
    }
  }

  #applyZoneValues(state, force) {
    if (state.draft && !force) return;
    const saved = state.saved;
    if (!saved) return;
    state.sliders[0].input.value = String(saved.refill ? saved.refill[0] : 0);
    state.sliders[1].input.value = String(saved.refill ? saved.refill[1] : 0);
    state.sliders[2].input.value = String(saved.alarm ? saved.alarm[0] : 0);
    state.sliders[3].input.value = String(saved.alarm ? saved.alarm[1] : 1);
    for (const row of state.scales) {
      const value = saved.scales[row.tankId];
      row.input.value = value === null || value === undefined ? "" : String(value);
    }
    this.#syncZoneThresholds(state);
  }

  #zoneEditing(state, draft) {
    return !state.saving && this.#zoneAuthorized() && this.#operationView() && !!state.saved;
  }

  #zoneSaveEnabled(state) {
    if (!state.saved || !state.draft || state.saving) return false;
    if (!this.#zoneAuthorized() || !this.#operationView()) return false;
    return this.#zoneDraftIsDirty(state) && this.#zoneDraftIsValid(state, state.draft);
  }

  #renderZoneThresholdsControls(state) {
    const editing = this.#zoneEditing(state, state.draft);
    for (const s of state.sliders) s.input.disabled = !editing;
    for (const row of state.scales) row.input.disabled = !editing;
    const enabled = this.#zoneSaveEnabled(state);
    state.save.disabled = !enabled;
    state.cancel.disabled = !enabled;
    const draft = state.draft;
    if (editing && draft && !this.#zoneDraftIsValid(state, draft)) {
      state.notice.textContent = "請輸入有效的下限/上限與正整數延遲。";
    } else if (!draft && !state.saving && state.notice.textContent === "請輸入有效的下限/上限與正整數延遲。") {
      state.notice.textContent = state.loadError ?? "";
    } else if (!editing && !state.saved && !state.saving && !state.loadError) {
      state.notice.textContent = "無法讀取共用設定。";
    }
    this.#syncZoneThresholds(state);
  }

  async #loadZoneThresholds(state) {
    if (state.loading || state.saved) return;
    if (!this.#zoneAuthorized() || !this.#operationView()) {
      text(state.notice, "只有管理員可以調整門檻。");
      this.#renderZoneThresholdsControls(state);
      return;
    }
    state.loading = true;
    text(state.notice, "正在讀取…");
    this.#renderZoneThresholdsControls(state);
    const epoch = this.#sessionEpoch;
    try {
      const hass = this.#hass;
      const callWS = hass.callWS.bind(hass);
      const entry = await this.#discoverZoneEntry(callWS, epoch);
      if (!this.#zoneTokenMatches(epoch)) return;
      const dto = await this.#readZoneSettings(callWS, epoch, entry);
      if (!this.#zoneTokenMatches(epoch)) return;
      const savedZone = dto.zones.find((z) => z.id === state.zoneId);
      if (!savedZone) throw settingsError("entry_not_loaded");
      state.loadError = undefined;
      state.saved = {
        revision: dto.revision,
        source_snapshot: dto.source_snapshot,
        entry_id: dto.entry_id,
        refill: savedZone.refill,
        alarm: savedZone.alarm,
        scales: Object.fromEntries(savedZone.tanks.map((t) => [t.id, t.scale_max_m])),
      };
      text(state.notice, "");
      this.#applyZoneValues(state, true);
    } catch (error) {
      const code = error?.code;
      state.loadError = code && SETTINGS_MESSAGES[code] ? SETTINGS_MESSAGES[code] : "無法讀取共用設定；請重新讀取。";
      text(state.notice, state.loadError);
      state.saved = null;
      this.#applyZoneValues(state, true);
    } finally {
      state.loading = false;
      this.#renderZoneThresholdsControls(state);
    }
  }

  async #saveZoneThresholds(state) {
    if (state.saving || !state.draft || !this.#zoneAuthorized() || !this.#operationView()) return;
    const draft = state.draft;
    const saved = state.saved;
    if (!saved) return;
    if (!this.#zoneDraftIsValid(state, draft) || !this.#zoneDraftIsDirty(state)) {
      this.#renderZoneThresholdsControls(state);
      return;
    }
    state.saving = true;
    text(state.notice, "正在套用並讀回共用門檻…");
    this.#renderZoneThresholdsControls(state);
    const epoch = this.#sessionEpoch;
    try {
      const hass = this.#hass;
      const callWS = hass.callWS.bind(hass);
      const entry = await this.#discoverZoneEntry(callWS, epoch);
      if (!this.#zoneTokenMatches(epoch)) return;
      const changes = {};
      const zoneChanges = {};
      if (draft.refill !== undefined) zoneChanges.refill = draft.refill;
      if (draft.alarm !== undefined) zoneChanges.alarm = draft.alarm;
      if (Object.keys(zoneChanges).length) changes.zones = [{ id: state.zoneId, ...zoneChanges }];
      const tankRows = [];
      for (const [tankId, value] of Object.entries(draft.scales)) {
        tankRows.push({ id: tankId, scale_max_m: value });
      }
      if (tankRows.length) changes.tanks = tankRows;
      if (!changes.zones && !changes.tanks) {
        text(state.notice, "沒有變更。");
        this.#renderZoneThresholdsControls(state);
        return;
      }
      const result = await callWS({ type: `${DOMAIN}/config_save`, version: 1, entry_id: entry,
        if_revision: saved.revision, if_source_snapshot: saved.source_snapshot, changes });
      if (!this.#zoneTokenMatches(epoch)) return;
      const savedDto = readSettingsDto(result, entry);
      const savedZone = savedDto.zones.find((z) => z.id === state.zoneId);
      const readback = await this.#readZoneSettings(callWS, epoch, entry);
      if (!this.#zoneTokenMatches(epoch)) return;
      const readZone = readback.zones.find((z) => z.id === state.zoneId);
      if (!savedZone || !readZone || savedDto.revision === saved.revision ||
          !sameJson(savedZone.refill, readZone.refill) || !sameJson(savedZone.alarm, readZone.alarm) ||
          !sameJson(savedZone.tanks, readZone.tanks)) {
        throw settingsError("readback_required");
      }
      state.saved = {
        revision: savedDto.revision,
        source_snapshot: savedDto.source_snapshot,
        entry_id: savedDto.entry_id,
        refill: savedZone.refill,
        alarm: savedZone.alarm,
        scales: Object.fromEntries(savedZone.tanks.map((t) => [t.id, t.scale_max_m])),
      };
      state.draft = null;
      text(state.notice, "已儲存並重新讀回確認。");
      this.#applyZoneValues(state, true);
    } catch (error) {
      const code = error?.code;
      text(state.notice, code && SETTINGS_MESSAGES[code] ? SETTINGS_MESSAGES[code] : "無法確認是否已套用；請重新讀取並核對。");
      this.#renderZoneThresholdsControls(state);
    } finally {
      state.saving = false;
      this.#renderZoneThresholdsControls(state);
    }
  }

  #zoneCancelDraft(state) {
    state.draft = null;
    text(state.notice, "")
    this.#applyZoneValues(state, true);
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
    summary.append(summaryLabel, chipRefill, chipAlarm, caret);
    const panel = element("div", "zone-thresholds-panel");
    const sliders = element("div", "zone-thresholds-sliders");
    const makeSlider = (key, label, min, max, step) => {
      const input = element("input");
      input.type = "range";
      input.min = String(min);
      input.max = String(max);
      input.step = String(step);
      input.id = `zt-${zone.id}-${key}`;
      input.setAttribute("aria-label", `${zone.name} · ${label}`);
      const row = element("div", "zone-thresholds-row");
      const labelEl = element("label");
      labelEl.htmlFor = input.id;
      text(labelEl, label);
      const output = element("output");
      output.htmlFor = input.id;
      row.append(labelEl, input, output);
      sliders.append(row);
      return { input, output };
    };
    const refillMin = makeSlider("refill-min", "補水下限", 0, 5, 0.05);
    const refillMax = makeSlider("refill-max", "補水上限", 0, 5, 0.05);
    const alarmMin = makeSlider("alarm-min", "低告警門檻", 0, 1.5, 0.05);
    const alarmDelay = makeSlider("alarm-delay", "延遲", 1, 60, 1);
    const scalesSec = element("div", "zone-thresholds-scales");
    const scalesTitle = element("h3");
    text(scalesTitle, "顯示量程（每桶）");
    scalesSec.append(scalesTitle);
    const scales = [];
    const onDraftChanged = (event) => {
      const target = event?.target;
      if (!target) return;
      const sliders = state.sliders;
      if (target === sliders[0].input) this.#updateRefillDraft(state, "min");
      else if (target === sliders[1].input) this.#updateRefillDraft(state, "max");
      else if (target === sliders[2].input) this.#updateAlarmDraft(state, "min");
      else if (target === sliders[3].input) this.#updateAlarmDraft(state, "delay");
      else if (target.dataset?.tankId) {
        const draft = this.#ensureDraft(state);
        draft.scales[target.dataset.tankId] = this.#readScaleInput(target);
      }
      this.#renderZoneThresholdsControls(state);
    };
    const mkScaleRow = (tank) => {
      const row = element("div", "zone-thresholds-scale-row");
      const name = element("span");
      text(name, tank.name);
      const input = element("input");
      input.type = "number";
      input.step = "any";
      input.min = "0";
      input.autocomplete = "off";
      input.placeholder = "未設定";
      input.setAttribute("aria-label", `${tank.name} 水位顯示量程上限（m）`);
      input.dataset.tankId = tank.id;
      const unit = element("em");
      text(unit, "m");
      row.append(name, input, unit);
      input.addEventListener("input", onDraftChanged);
      scalesSec.append(row);
      return { tankId: tank.id, tankName: tank.name, input };
    };
    for (const tank of zone.tanks) scales.push(mkScaleRow(tank));
    const help = element("p", "zone-thresholds-help");
    text(help, "每區共用；儲存後重新讀回。有效告警規則改變才重設連續計時，不會立即開關補水或告警。");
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
    panel.append(sliders, scalesSec, help, actions);
    details.append(summary, panel);
    section.insertBefore(details, grid);

    const state = {
      zoneId: zone.id,
      details, summaryLabel,
      chipRefillValue, chipAlarmValue,
      sliders: [refillMin, refillMax, alarmMin, alarmDelay],
      scales,
      scaleSec: scalesSec,
      notice, cancel, save,
      loading: false,
      saving: false,
      saved: null,
      draft: null,
    };

    for (const s of state.sliders) s.input.addEventListener("input", onDraftChanged);
    for (const row of state.scales) row.input.addEventListener("input", onDraftChanged);
    cancel.addEventListener("click", () => this.#zoneCancelDraft(state));
    save.addEventListener("click", () => void this.#saveZoneThresholds(state));
    details.addEventListener("toggle", () => {
      if (details.open && !state.saved) void this.#loadZoneThresholds(state);
      this.#renderZoneThresholdsControls(state);
    });

    // Keep the per-tank scale rows in sync with the tanks present (add/remove/rename).
    const resyncScales = (liveZone) => {
      const live = new Map((liveZone ?? zone).tanks.map((tank) => [tank.id, tank.name]));
      for (const row of [...state.scales]) {
        if (!live.has(row.tankId) || !row.input.isConnected) {
          row.input.closest(".zone-thresholds-scale-row")?.remove();
          state.scales = state.scales.filter((r) => r !== row);
        }
      }
      for (const [tankId, name] of live) {
        const existing = state.scales.find((row) => row.tankId === tankId);
        if (existing) {
          // refresh the display name and keep the input value
          const nameEl = existing.input.closest(".zone-thresholds-scale-row")?.querySelector("span");
          if (nameEl) nameEl.textContent = name;
          continue;
        }
        const row = mkScaleRow({ id: tankId, name });
        state.scales.push(row);
      }
      const order = new Map((liveZone ?? zone).tanks.map((tank, index) => [tank.id, index]));
      state.scales.sort((a, b) => (order.get(a.tankId) ?? 0) - (order.get(b.tankId) ?? 0));
    };
    // NOTE: resyncScales runs per render even without tank changes; it is cheap
    // and keeps the panel structurally correct across inventory edits.
    return { state, resyncScales };
  }

  #newPanel(tankId, role, slot) {
    const host = element("div", "action-slot");
    host.dataset.manualRole = role;
    const output = element("span");
    const details = element("section");
    details.dataset.controlDetails = role;
    const title = element("strong");
    text(title, OUTPUT[role]);
    const phase = element("div");
    const requested = element("div");
    const timing = element("div");
    let pending, fault, message;
    if (role === "refill") {
      pending = element("div", "manual-pending");
      fault = element("div", "manual-fault");
      message = element("div", "manual-message");
      message.setAttribute("role", "status");
    }
    const panel = { tankId, role, host, output, details, phase, requested, timing,
      tankHost: slot.host, readout: slot.readout };
    // Only the refill role exposes Start/Stop/Reset buttons; the alarm role is
    // display-only (its state is read through the output line and the details).
    if (role === "refill") {
      panel.buttons = Object.fromEntries(ACTIONS.map((action) => {
        const control = button(`btn-${action}`);
        control.dataset.action = action;
        control.addEventListener("click", () => {
          if (action === "start") this.#openConfirmation(panel);
          else void this.#press(panel, action);
        });
        text(control, ACTION_LABEL[role][action]);
        host.append(control);
        return [action, control];
      }));
      panel.pending = pending; panel.fault = fault; panel.message = message;
      host.append(pending, fault, message);
    }
    // Faults, feedback and Stop cannot be hidden behind the disclosure.
    details.append(title, phase, requested, timing);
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
    if (buttons) {
      const { start, stop, reset } = buttons;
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
        control.hidden = false;
      }
      if (Object.values(buttons).includes(focused) && focused.disabled) {
        // Never land on Start as a side effect of a focused Stop or Reset retiring.
        (stopping && !stop.disabled ? stop : panel.readout).focus({ preventScroll: true });
      }
      const actual = binding ? REPORT[status?.actual ?? "unknown"] : "未提供";
      const pendingList = [status?.pending_on && "開", status?.pending_off && "關"].filter(Boolean);
      text(panel.pending, pendingList.length ? `待處理：${pendingList.join("／")}` : "");
      text(panel.fault, status?.fault ? `故障：${Object.hasOwn(FAULT_TEXT, status.fault) ? FAULT_TEXT[status.fault] : "未知"}` : "");
      text(panel.message, panel.feedback ? panel.feedback.action === "stop" ? "正在送出停止請求…" : "正在送出按鈕請求…" :
        panel.rejected ? "未確認按鈕請求。" : panel.startWait ? "等待狀態更新…" : "");
    }
    const actual = binding ? REPORT[status?.actual ?? "unknown"] : "未提供";
    text(panel.output, `${OUTPUT[role]}：${actual}`);
    text(panel.phase, `狀態：${status ? PHASE_LABEL[status.phase] : reason}`);
    text(panel.requested, `要求：${REPORT[status?.requested ?? "unknown"]}`);
    text(panel.timing, status ? `運轉上限：${status.max_runtime_seconds} 秒` : "運轉上限：未知");
    if (this.#confirmation?.panel === panel) this.#refreshConfirmation(binding);
    return status;
  }

  #newTank(tank) {
    const host = element("article", "tank");
    host.dataset.tankId = tank.id;
    const header = element("header", "flex");
    const dropicon = element("span", "dropicon");
    dropicon.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#08B4EE" d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></svg>';
    const titleBlock = element("div", "tank-title");
    const title = element("h3");
    const zoneLabel = element("span", "tank-zone");
    titleBlock.append(title, zoneLabel);
    const pill = button("pill diagnostics-toggle");
    header.append(dropicon, titleBlock, pill);
    const measurement = element("div", "readout");
    const readout = button("level");
    const vessel = element("span", "vessel");
    vessel.setAttribute("role", "meter");
    vessel.setAttribute("aria-valuemin", "0");
    const water = element("span", "water");
    const marker = element("span", "vessel-marker");
    marker.setAttribute("aria-hidden", "true");
    const markerFlag = element("span", "marker-flag");
    marker.append(markerFlag);
    marker.hidden = true;
    vessel.append(water, marker);
    const reading = element("span", "reading");
    const value = element("span", "value");
    const unit = element("small");
    text(unit, " m");
    const relation = element("span", "dim relation");
    reading.append(value, unit, relation);
    readout.append(reading);
    measurement.append(vessel, readout);
    const rangeMessage = element("p", "dim range-warning");
    const info = element("div", "info");
    const commands = element("div", "commands");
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
    const previewRows = new Map([...PREVIEW_TYPES.keys()].map((kind) => {
      const node = button();
      node.addEventListener("click", () => moreInfo(node, node.dataset.entity));
      return [kind, node];
    }));
    host.append(header, measurement, rangeMessage, info, commands, diagnostics);
    diagnostics.hidden = !this.#config.show_details;
    pill.setAttribute("aria-expanded", String(!diagnostics.hidden));
    const slot = { host, title, zoneLabel, pill, dropicon, readout, vessel, water, marker, markerFlag, value, unit, relation,
      range, rangeMessage, previewRows };
    readout.addEventListener("click", () => moreInfo(readout, slot.entity));
    const roles = new Map();
    for (const role of ROLES) roles.set(role, this.#newPanel(tank.id, role, slot));
    slot.roles = roles;
    info.append(...[...roles.values()].map(({ output }) => output));
    commands.append(roles.get("refill").host);
    diagnostics.append(range, ...previewRows.values(), ...[...roles.values()].map(({ details }) => details));
    return slot;
  }

  #displayZones(states) {
    const config = this.#config;
    return zonesFrom(states).filter(zone => !config.zone_ids.length || config.zone_ids.includes(zone.id)).map(zone => ({
      ...zone, tanks: zone.tanks.filter(tank => !config.tank_ids.length || config.tank_ids.includes(tank.id)),
    })).filter(zone => zone.tanks.length);
  }

  #render() {
    if (!this.isConnected || !this.#configured) return;
    const states = this.#hass?.states;
    this.#shell.toggleAttribute("data-dark", this.#hass?.themes?.darkMode === true);
    const zones = this.#displayZones(states ?? {});
    this.#globalAlarmCount = 0;
    this.#globalRunningCount = 0;
    this.#notice.hidden = zones.length > 0;
    text(this.#notice, states ? "沒有可顯示的水桶。" : "正在載入總覽卡片…");
    this.#updateCards(zones, states ?? {});
  }

  #updateCards(zones, states) {
    const focused = this.shadowRoot.activeElement;
    const manual = manualFrom(states);
    const previews = previewsFrom(states);
    const displays = new Map(zones.flatMap((zone) => zone.tanks.map(({ id, entity }) => [id, displayFrom(entity, states[entity])])));
    const nextPanels = new Map();
    const nextZones = new Map();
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
        const zt = this.#createZoneThresholds(zone, section, grid);
        current.thresholds = zt.state;
        current.thresholds.resyncScales = zt.resyncScales;
      }
      text(current.heading, zone.name);
      text(current.count, `${zone.tanks.length} 桶`);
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
        const low = states[available?.get("low_level_alarm")]?.state;
        const byRole = manual.get(tank.id);
        const refill = this.#updatePanel(slot.roles.get("refill"), this.#binding(slot.roles.get("refill"), tank, byRole?.get("refill")));
        const refillPanel = slot.roles.get("refill");
        const commissioned = refillPanel.key !== undefined;
        const pill = refill ? refill.phase === "running" && refill.actual === "on" ? "補水中" :
          refill.phase === "idle" && refill.actual === "unknown" ? "輸出未知" :
            refill.phase === "idle" && refillPanel.startWait ? "等候回報" : PHASE_LABEL[refill.phase] :
          commissioned ? "回報未知" : "未提供";
        const running = pill === "補水中";
        text(slot.title, tank.name);
        text(slot.zoneLabel, zone.name);
        text(slot.value, depth?.shown ?? "—");
        slot.unit.hidden = !depth;
        slot.readout.setAttribute("aria-label", `${tank.name} · ${depth ? `${depth.shown} m` : UNAVAILABLE}`);
        slot.readout.title = "開啟水位詳細資訊";
        updateGauge(slot, depth, display, running);
        const relationText_ = relationText(depth, display, band, low);
        slot.relation.textContent = relationText_;
        slot.relation.dataset.tone = /告警|↓ 達|↓ 低/.test(relationText_) ? "alarm"
          : /門檻/.test(relationText_) ? "limit"
          : /不可用|無法取得|未設定/.test(relationText_) ? "unknown" : "normal";
        const alarmOn = low === "on";
        slot.host.toggleAttribute("data-low-level-active", alarmOn);
        if (alarmOn) this.#globalAlarmCount += 1;
        for (const [kind, control] of slot.previewRows) {
          const entity = available?.get(kind);
          const isRefill = kind === "refill_preview";
          const label = isRefill ? REFILL_LABEL[band] ?? (display.refill ? REFILL_LABEL.unavailable : "補水門檻未設定") :
            low === "on" ? "低液位告警中" : low === "off" ? "低液位告警未觸發" :
              low === "unavailable" || display.alarm ? "低液位告警預覽無法取得" : "低液位告警未設定";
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
        }
        const alarmBinding = this.#binding(slot.roles.get("alarm"), tank, byRole?.get("alarm"));
        const alarm = this.#updatePanel(slot.roles.get("alarm"), alarmBinding);
        reports.push(alarmBinding ? alarm?.actual ?? "unknown" : undefined);
        text(slot.pill, pill);
        if (pill === "補水中") this.#globalRunningCount += 1;
        slot.pill.setAttribute("aria-label", `${pill}：詳細狀態`);
        slot.pill.classList.toggle("good", pill === "補水中");
        slot.pill.classList.toggle("high", refill?.phase === "fault");
        slot.pill.classList.toggle("wait", !!(refillPanel.startWait || refill?.pending_on || refill?.pending_off));
      }
      text(current.pill, zoneReport(reports));
      current.pill.classList.toggle("high", reports.includes("on"));
      for (const [id, slot] of current.tiles) if (!nextTiles.has(id)) slot.host.remove();
      arrange(current.grid, [...nextTiles.values()].map((slot) => slot.host), this.shadowRoot.activeElement ?? focused);
      current.tiles = nextTiles;
      nextZones.set(zone.id, current);
    }
    for (const [id, zone] of this.#zones) if (!nextZones.has(id)) zone.section.remove();
    arrange(this.#layout, [...nextZones.values()].map((zone) => zone.section), this.shadowRoot.activeElement ?? focused);
    this.#zones = nextZones;
    this.#panels = nextPanels;
    for (const interlock of this.#startInterlocks.values()) {
      const { tankId, role } = interlock.flight;
      if (!nextPanels.get(tankId)?.has(role)) interlock.sawActivity = false;
    }
    const { count } = this.#overview;
    text(count, `${zones.length} 區 · ${displays.size} 桶 · 水位單位 m`);
    const global = this.#global;
    if (global) {
      const alarmCount = this.#globalAlarmCount ?? 0;
      const runningCount = this.#globalRunningCount ?? 0;
      if (alarmCount > 0) {
        text(global, `告警中 ${alarmCount} 桶`);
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
        current.thresholds.live = first ? { refill: first.refill, alarm: first.alarm } : undefined;
      }
      current.thresholds.resyncScales?.(zone);
      this.#renderZoneThresholdsControls(current.thresholds);
    }
    const pending = this.#confirmation?.panel;
    if (pending && nextPanels.get(pending.tankId)?.get(pending.role) !== pending) this.#closeConfirmation();
  }
}

const EDITOR_TAG = `${TAG}-editor`;
const ENTRY_ID = /^[0-9A-HJKMNP-TV-Z]{26}$/;
const SETTINGS_ID = /^[0-9a-f]{32}$/;
const REVISION = /^[0-9a-f]{64}$/;
const POLICY = {
  refill: { label: "補水門檻", fields: ["下限（m）", "上限（m）"], describe: refillText },
  alarm: { label: "低液位告警", fields: ["低位門檻（m）", "延遲（秒）"], describe: alarmText },
};
const policyKinds = Object.keys(POLICY);
const samePair = (a, b) => a === b || (a !== null && b !== null && a[0] === b[0] && a[1] === b[1]);
const matchesId = (value, pattern) => typeof value === "string" && pattern.test(value) && value.trim() === value;
const validScale = (value) => value === null || (Number.isFinite(value) && value > 0);
const settingsPairText = (kind, pair) => !pair ? "未設定" : kind === "refill" ?
  `${pair[0]}／${pair[1]} m` : `≤ ${pair[0]} m · ${pair[1]} 秒`;

const MAX_ALARM_DELAY = 2147483647;

function validPair(kind, value, allowLegacy = false) {
  return value === null || (Array.isArray(value) && value.length === 2 && value.every(Number.isFinite) &&
    (kind === "refill" ? value[0] < value[1] : Number.isInteger(value[1]) && value[1] >= 1 &&
      (allowLegacy || value[1] <= MAX_ALARM_DELAY)));
}

// Core and the browser may round an unsafe integer before they can validate it.
const writableNumber = (value) => Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
const writablePair = (kind, value) => validPair(kind, value) && (value === null || value.every(writableNumber));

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
    const policies = {};
    for (const kind of policyKinds) {
      const pair = zone?.[kind];
      if (!validPair(kind, pair)) bad();
      policies[kind] = pair;
    }
    const tanks = zone.tanks.map((tank) => {
      if (!matchesId(tank?.id, SETTINGS_ID) || tanksSeen.has(tank.id) || !label(tank.name) || !validScale(tank.scale_max_m)) bad();
      tanksSeen.add(tank.id);
      return { id: tank.id, name: tank.name, scale_max_m: tank.scale_max_m };
    });
    return { id: zone.id, name: zone.name, refill: policies.refill, alarm: policies.alarm, tanks };
  });
  return { version: 1, entry_id: entry, revision: value.revision, source_snapshot: value.source_snapshot, zones };
}

const sameJson = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function settingsConflict(before, current) {
  if (before.revision !== current.revision) return "stale_revision";
  if (before.source_snapshot !== current.source_snapshot) return "stale_source";
}

const EDITOR_CSS = `
  :host { display:block; min-width:0; width:100%; }
  .settings { container:water-editor / inline-size; color:var(--primary-text-color,#143047); font-size:14px; line-height:1.45; }
  *, *::after, *::before { box-sizing:border-box; }
  h2,h3,h4,h5,p,ul,ol { margin:0; overflow-wrap:anywhere; }
  h2 { font-size:17px; font-weight:650; letter-spacing:-.01em; }
  h3 { font-size:13px; font-weight:700; color:var(--secondary-text-color,#33546d); letter-spacing:.02em; }
  h4 { font-size:11.5px; font-weight:700; color:var(--secondary-text-color,#5b7286); letter-spacing:.06em; text-transform:uppercase; }
  .dim,.help,.note,.impact,.affected,.status-line,.info { color:var(--secondary-text-color,#5b7286); font-size:12px; line-height:1.5; }
  .help { margin-top:2px; }
  .note { margin:10px 2px 10px; }
  section.card, .ha-card-host { min-width:0; border-radius:14px; background:var(--card-background-color,#fff); border:1px solid var(--divider-color,#dce5ec); padding:8px 12px 12px; margin-bottom:12px; }
  section.card h3 { margin:6px 0 2px; }
  .row { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:11px 0; border-top:1px solid #edf2f6; }
  .row:first-of-type { border-top:none; }
  .row .lbl { font-size:13px; font-weight:650; }
  .row .hint { font-size:11.5px; color:var(--secondary-text-color,#5b7286); margin-top:2px; line-height:1.45; }
  .switch-fallback, ha-switch { flex:none; }
  .switch-fallback { width:44px; height:24px; border-radius:999px; background:#cbd5df; border:none; position:relative; cursor:pointer; padding:0; }
  .switch-fallback.on, .switch-fallback[aria-checked=true] { background:var(--primary-color,#03a9f4); }
  .switch-fallback::after { content:""; position:absolute; top:3px; left:3px; width:18px; height:18px; border-radius:50%; background:#fff; transition:transform .15s; box-shadow:0 1px 3px rgba(0,0,0,.3); }
  .switch-fallback.on::after, .switch-fallback[aria-checked=true]::after { transform:translateX(20px); }
  .segmented { display:inline-flex; background:var(--secondary-background-color,#e8edf2); border-radius:10px; padding:3px; gap:3px; }
  .segmented button[role=radio] { appearance:none; border:none; background:transparent; cursor:pointer; font:inherit; font-size:11.5px; color:var(--secondary-text-color,#5b7286); padding:6px 10px; border-radius:8px; font-weight:600; white-space:nowrap; }
  .segmented button[aria-checked=true] { background:var(--card-background-color,#fff); color:var(--primary-color,#075f92); box-shadow:0 1px 4px rgba(20,40,55,.12); }
  .accordion { border:1px solid var(--divider-color,#dce5ec); border-radius:14px; background:var(--card-background-color,#fff); margin-bottom:10px; overflow:hidden; }
  .accordion .acc-head { display:flex; align-items:center; gap:9px; width:100%; padding:11px 12px; background:transparent; border:none; cursor:pointer; font:inherit; text-align:left; color:inherit; }
  .accordion .chev { color:#4e6b7f; transition:transform .18s; font-size:16px; font-weight:700; line-height:1; }
  .accordion.open .chev { transform:rotate(90deg); }
  .accordion .title { font-weight:650; font-size:13.5px; }
  .accordion .count { margin-left:auto; font-size:11px; color:var(--secondary-text-color,#5b7286); background:var(--secondary-background-color,#f1f5f8); padding:2px 8px; border-radius:999px; white-space:nowrap; }
  .accordion .count.all { background:#e3f3e5; color:#1e7a34; }
  .accordion .acc-body { display:none; border-top:1px solid #edf2f6; padding:6px 12px 12px; }
  .accordion.open .acc-body { display:block; }
  .chk-row { display:flex; align-items:center; gap:10px; padding:7px 0; font-size:13px; }
  .chk-row + .chk-row { border-top:1px dashed #eef3f7; }
  input[type=checkbox] { width:19px; height:19px; accent-color:var(--primary-color,#075f92); cursor:pointer; flex:none; margin:0; }
  .tank-tag { font-size:10.5px; color:var(--secondary-text-color,#5b7286); background:var(--secondary-background-color,#f1f5f8); padding:1px 7px; border-radius:6px; white-space:nowrap; }
  .inv-head h3 { margin:6px 0 2px; text-transform:none; }
  .options-link { display:inline-flex; align-items:center; width:fit-content; margin:6px 0 8px; padding:4px 2px; font-weight:700; font-size:13px; color:var(--primary-color,#075f92); text-decoration:none; }
  .options-link:hover { text-decoration:underline; }
  .inv-zone { border-top:1px dashed #e8eef3; padding:10px 0 2px; }
  .inv-zone:first-of-type { border-top:none; padding-top:4px; }
  .inv-zone-head { font-size:12px; font-weight:700; color:var(--secondary-text-color,#33546d); margin-bottom:7px; letter-spacing:.02em; }
  .inv-tank { border:1px solid var(--divider-color,#dce5ec); border-radius:10px; padding:8px 10px; margin-bottom:8px; background:var(--secondary-background-color,#f8fafc); }
  .inv-tank-name { font-size:13px; font-weight:650; }
  .inv-tank .dim { font-size:11.5px; margin-top:3px; }
  .zone-check { display:flex; align-items:center; gap:9px; padding:8px 0 4px; font-size:12.5px; font-weight:600; }
  input, select { font:inherit; color:inherit; min-width:0; width:100%; border:1px solid var(--divider-color,#cddce7); border-radius:8px; background:var(--primary-background-color,#fff); padding:8px 9px; }
  input:focus-visible, select:focus-visible { outline:2px solid var(--primary-color,#03a9f4); outline-offset:1px; border-color:var(--primary-color,#03a9f4); }
  .actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  button { cursor:pointer; font:inherit; font-size:13px; font-weight:600; padding:9px 13px; border-radius:10px; background:var(--secondary-background-color,#f1f5f8); color:var(--ink,#143047); border:1px solid var(--divider-color,#cddce7); }
  button:hover:not(:disabled) { border-color:var(--primary-color,#03a9f4); }
  button:disabled { cursor:not-allowed; opacity:.55; }
  button.ghost { background:transparent; border-color:transparent; color:var(--secondary-text-color,#5b7286); padding-inline:8px; }
  button.ghost:hover:not(:disabled) { border-color:transparent; background:var(--secondary-background-color,#f1f5f8); color:var(--primary-text-color,#143047); }
  button.primary, a.primary, ha-button.primary { background:var(--primary-color,#075f92); border-color:transparent; color:var(--text-primary-color,#fff); }
  button.primary:hover:not(:disabled), ha-button.primary:hover { background:#083f5e; }
  @container water-editor (max-width:520px) {
    .segmented { width:100%; }
    .segmented button[role=radio] { flex:1; }
  }
  [hidden] { display:none !important; }
  .actions { position:static; }
`;

const SETTINGS_MESSAGES = {
  ambiguous_entry: "找到多筆補水整合，無法安全選定設定範圍。",
  entry_not_loaded: "找不到唯一且已載入的補水整合。",
  scope_changed: "補水整合範圍已變更，請重新讀取設定。",
  unauthorized: "只有整合管理員可以讀取及套用設定。",
  stale_revision: "設定已被變更；請重新讀取並核對後再修改。本次草稿未套用。",
  stale_source: "水桶來源已變更；請重新讀取並核對後再修改。本次草稿未套用。",
  readback_required: "無法確認是否已套用；請重新讀取並核對，不要重送草稿。",
  invalid_readback: "無法驗證整合回傳的設定；請重新讀取並核對。",
  settings_unavailable: "無法安全讀取整合設定；請由管理員檢查整合或備份。",
  topology_not_enrolled: "此整合尚未移轉區桶設定。請先完成原生整合設定的安全移轉。",
  topology_restart_required: "區桶移轉尚未完成。請依原生整合設定的指示保留獨立切斷並重新啟動。",
  topology_recovery_required: "區桶設定需要復原。輸出身分與實際狀態未確認；請依整合復原指引處理。",
  topology_picker_unavailable: "此 Home Assistant 編輯環境無法載入原生實體選擇器。",
  binding_conflict: "選取的感測器或開關與其他綁定衝突。本次草稿未套用。",
  protected_topology: "不能換綁或移除已啟用控制的水桶。請前往原生整合安全設定。",
  removal_confirmation_required: "移除範圍未獲確認。本次草稿未套用。",
};

function authorizedEditor([id, admin, active]) {
  // Native current_user need not expose is_active; Core rechecks the principal.
  return typeof id === "string" && !!id && admin === true && active !== false;
}

function readyTransport([connection, socketReady, connected, callWS]) {
  return !!connection && socketReady !== false && connected === true && typeof callWS === "function";
}

function displayConfig(config) {
  if (config?.type !== `custom:${TAG}`) throw new Error(`Expected custom:${TAG}`);
  for (const key of ["zone_ids", "tank_ids"]) {
    if (config[key] !== undefined && (!Array.isArray(config[key]) || !config[key].every(validInventoryId))) {
      throw new Error(`Invalid ${key}`);
    }
  }
  if (config.show_details !== undefined && typeof config.show_details !== "boolean") throw new Error("Invalid show_details");
  return { ...config, zone_ids: [...new Set(config.zone_ids ?? [])], tank_ids: [...new Set(config.tank_ids ?? [])],
    show_details: config.show_details ?? false,
    display_mode: config.display_mode === "dense" ? "dense" : "thin" };
}

class UninusWaterDashboardEditor extends HTMLElement {
  #hass;
  #config;
  #content;
  #signature;
  #openZones = new Map();

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    const css = element("style");
    css.textContent = EDITOR_CSS;
    const shell = element("div", "settings editor-content");
    shell.lang = "zh-Hant";
    const displayPane = element("div", "display-pane");
    this.#content = displayPane;
    shell.append(displayPane);
    root.append(css, shell);
  }

  setConfig(config) {
    this.#config = displayConfig(config);
    this.#signature = undefined;
    this.#openZones = new Map();
    this.#render();
  }

  set hass(value) { this.#hass = value; this.#render(); }
  connectedCallback() { this.#render(); }

  #change(key, value) {
    this.#config = { ...this.#config, [key]: value };
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: structuredClone(this.#config) }, bubbles: true, composed: true }));
  }

  #render() {
    if (!this.#config) return;
    const states = this.#hass?.states ?? {};
    const zones = zonesFrom(states);
    const manual = manualFrom(states);
    const signature = JSON.stringify([zones, manual, this.#config]);
    if (signature === this.#signature) return;
    this.#signature = signature;
    this.#renderDisplay(zones, states, manual);
  }

  #renderDisplay(zones, states, manual) {
    const displayCard = nativeCard();
    displayCard.classList.add("settings");
    const heading = element("h3");
    text(heading, "展示");
    const detailsRow = element("div", "row");
    const detailsLabel = element("p", "lbl");
    text(detailsLabel, "顯示詳細狀態");
    detailsRow.append(detailsLabel);
    const detailsSwitch = nativeSwitch(this.#config.show_details, "顯示詳細狀態");
    wireSwitch(detailsSwitch, (checked) => this.#change("show_details", checked));
    detailsRow.append(detailsSwitch);
    const modeRow = element("div", "row");
    const modeLabels = element("div");
    const modeLabel = element("p", "lbl");
    text(modeLabel, "顯示模式");
    const modeHint = element("p", "hint");
    text(modeHint, "只影響本卡片的呈現，不改整合設定或任何控制。");
    modeLabels.append(modeLabel, modeHint);
    modeRow.append(modeLabels);
    const modeControl = nativeSegmented([
      ["thin", "細型卡片（B 模式）"],
      ["dense", "濃縮運行面板（C 模式）"],
    ], this.#config.display_mode, (mode) => this.#change("display_mode", mode), "卡片顯示模式");
    modeRow.append(modeControl);
    displayCard.append(heading, detailsRow, modeRow);

    const note = element("p", "note");
    text(note, "未選區域或水桶代表顯示全部可讀項目。本卡僅改顯示；門檻與顯示量程請在卡片各區「共用門檻」分頁調整；設備與安全設定請使用整合設定。");

    const rangeCard = nativeCard();
    const rangeTitle = element("h3");
    text(rangeTitle, "顯示範圍");
    rangeCard.append(rangeTitle);
    for (const [zi, zone] of zones.entries()) {
      const zonesSelected = this.#config.zone_ids.length > 0;
      const zoneSelected = this.#config.zone_ids.includes(zone.id);
      const tankCount = zone.tanks.length;
      const badge = zoneSelected ? `${tankCount} 桶 · 已顯示` : zonesSelected ? `${tankCount} 桶 · 已隱藏` : `${tankCount} 桶 · 全部顯示`;
      const accordion = element("section", "accordion zone-accordion");
      accordion.dataset.zoneId = zone.id;
      const head = accordionHeader(zone.name, badge, zoneSelected || !zonesSelected ? "all" : "");
      const body = element("div", "acc-body");
      const zoneCheck = element("label", "zone-check");
      const zoneBox = element("input");
      zoneBox.type = "checkbox";
      zoneBox.checked = zoneSelected;
      zoneBox.addEventListener("change", () => {
        const ids = this.#config.zone_ids.filter(id => id !== zone.id);
        if (zoneBox.checked) ids.push(zone.id);
        this.#change("zone_ids", ids);
      });
      const zoneCheckLabel = element("span");
      text(zoneCheckLabel, zone.name);
      zoneCheck.append(zoneBox, zoneCheckLabel);
      body.append(zoneCheck);
      for (const tank of zone.tanks) {
        const row = element("label", "chk-row");
        const box = element("input");
        box.type = "checkbox";
        box.setAttribute("aria-label", `${zone.name} · ${tank.name}`);
        box.checked = this.#config.tank_ids.includes(tank.id);
        box.addEventListener("change", () => {
          const ids = this.#config.tank_ids.filter(id => id !== tank.id);
          if (box.checked) ids.push(tank.id);
          this.#change("tank_ids", ids);
        });
        const rowName = element("span", "tank-name");
        text(rowName, tank.name);
        const tag = element("span", "tank-tag");
        text(tag, zone.name);
        row.append(box, rowName, tag);
        body.append(row);
      }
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
    const inventoryCard = this.#renderInventory(zones, states, manual);
    this.#content.replaceChildren(displayCard, note, rangeCard, inventoryCard);
  }

  #renderInventory(zones, states, manual) {
    const card = nativeCard();
    const heading = element("h3");
    text(heading, "區域與水桶清單");
    const help = element("p", "dim");
    text(help, "此處列出可讀取的水桶與手動控制。若要新增、改名或變更綁定，在整合的「設定」選單選擇對應的區域或水桶操作。");
    const headRow = element("div", "inv-head");
    headRow.append(heading, help);
    card.append(headRow);
    const link = element("a", "options-link");
    text(link, "前往整合設定：區域與水桶");
    link.href = OPTIONS_PATH;
    link.hidden = this.#hass?.user?.is_admin !== true;
    card.append(link);
    for (const zone of zones) {
      const zoneSection = element("section", "inv-zone");
      zoneSection.dataset.zoneId = zone.id;
      const zoneHead = element("p", "inv-zone-head");
      text(zoneHead, `${zone.name} · ${zone.tanks.length} 桶`);
      zoneSection.append(zoneHead);
      for (const tank of zone.tanks) {
        const roles = manual.get(tank.id);
        const row = element("div", "inv-tank");
        const name = element("p", "inv-tank-name");
        text(name, tank.name);
        const read = element("p", "dim");
        text(read, `水位感測：${depthFrom(states[tank.entity]) ? "有讀值" : "無可用讀值"}`);
        row.append(name, read);
        for (const role of ROLES) {
          const output = element("p", "dim");
          text(output, `${OUTPUT[role]}：${roles?.get(role)?.get("status") ? "有受控按鈕狀態" : "未提供受控按鈕"}`);
          row.append(output);
        }
        zoneSection.append(row);
      }
      card.append(zoneSection);
    }
    return card;
  }
}

if (!customElements.get(EDITOR_TAG)) customElements.define(EDITOR_TAG, UninusWaterDashboardEditor);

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
