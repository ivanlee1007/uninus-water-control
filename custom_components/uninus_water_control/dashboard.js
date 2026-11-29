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
const scaleText = (max) => `水位量程：0–${max} m`;
const NO_SCALE = "未設定水位量程";
const UNAVAILABLE = "液位讀值不可用";

// Layout and palette from the approved proposal's product area (not its demo host).
const STYLE = `
  :host { display:block; min-width:0; }
  .shell {
    container: water-console / inline-size; padding:14px; border-radius:16px;
    --bg:#F4F6FA; --card:#FFFFFF; --tint:#F6F9FC; --ink:#202735; --muted:#8591A6; --muted-line:#6b7a8d;
    --line:#DCE3EF; --panel:#EDF1F7; --panel-line:#E6EBF3;
    --accent:#00AEEF; --accent-deep:#0097d8; --cyan-bg:#DDF6FD; --good:#086352; --good-bg:#D9F4ED;
    --high:#FF3038; --high-bg:#F4DCDD; --high-border:#FF7078; --low:#175a92; --low-bg:#e3f0fa;
    --neutral:#5F6E82; --neutral-bg:#EDF1F7; --wait:#b45309; --wait-bg:#fbeed9;
    background:var(--bg); color:var(--ink); font:14px/1.45 system-ui,'Microsoft JhengHei',sans-serif;
  }
  .shell[data-dark] {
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
  .flex,.policy,.readout { display:flex; align-items:center; gap:8px; justify-content:space-between; flex-wrap:wrap; }
  .pagehead { margin-bottom:6px; letter-spacing:-.005em; }
  .pagehead h1 { font-size:25px; }
  .dim { color:var(--muted); font-size:12px; letter-spacing:0; }
  .policy { display:flex; align-items:center; gap:8px; padding:2px 2px 12px; }
  .policy b { color:var(--muted-line); font-weight:600; overflow-wrap:anywhere; }
  .policy span { color:var(--line); }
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
  .water { width:100%; background:linear-gradient(180deg,#08B4EE,#0988D8); transition:height .6s cubic-bezier(.2,.7,.3,1); }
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
  .thresholds { display:grid; gap:6px; padding:9px 11px; border-radius:9px; margin-bottom:9px;
    background:var(--panel); font-size:11.5px; line-height:1.35; color:var(--muted-line); }
  .thresholds .line { display:flex; justify-content:space-between; gap:10px; }
  .thresholds .key { color:#6b7a8d; letter-spacing:.02em; font-size:1em; font-weight:650; flex:none; }
  .thresholds .value { font-variant-numeric:tabular-nums; color:#3c4a5c; font-weight:700; overflow-wrap:anywhere; text-align:right; }
  .thresholds .line[hidden] { display:none; }
  .global-pill { font-size:.82rem; font-weight:750; padding:5px 12px; border-radius:999px; white-space:nowrap;
    background:var(--good-bg); color:var(--good); margin-left:auto; }
  .global-pill[data-state="alarm"] { background:var(--high-bg); color:var(--high); }
  .global-pill[data-state="running"] { background:var(--cyan-bg); color:#0097d8; }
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
  .shell[data-mode="dense"] .thresholds { display:none; }
  .shell[data-mode="dense"] .action-slot { gap:5px; }
  .shell[data-mode="dense"] .commands button { min-height:32px; font-size:.72rem; }
  .shell[data-mode="dense"] .dropicon { display:none; }
  .shell[data-mode="dense"] .pill { font-size:.68rem; padding:2px 9px; }
  .shell[data-mode="dense"] .global-pill { font-size:.68rem; padding:2px 9px; }
  .shell[data-mode="dense"] .policy { padding-bottom:8px; }
  .shell[data-mode="dense"] .zone-head { margin:1px 2px 7px; }
  .shell[data-mode="dense"] .zone-head h2 { font-size:14px; }
  .shell[data-mode="dense"] .zone-head .dim { font-size:11px; }
  .shell[data-mode="dense"] .readout { align-items:center; }
  .shell[data-mode="dense"] .diagnostics { margin-top:5px; padding-top:5px; }

  @container water-console (max-width:480px) {
    button { font-size:13px; }
    .vessel { width:32px; height:66px; }
    .reading { font-size:22px; }
    .thresholds { font-size:10.5px; padding:7px 9px; }
    .policy { gap:6px 12px; padding-inline:2px; }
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

function uniformPair(displays, kind) {
  const first = displays[0]?.[kind];
  return first && displays.every((display) => display[kind]?.[0] === first[0] && display[kind][1] === first[1]) ? first : undefined;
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

function updateGauge(slot, depth, max) {
  const measurable = max !== undefined && !!depth;
  slot.vessel.hidden = !measurable;
  text(slot.range, max === undefined ? NO_SCALE : scaleText(max));
  const outside = measurable && (depth.value < 0 || depth.value > max);
  slot.rangeMessage.hidden = !outside;
  text(slot.rangeMessage, outside ? "超出顯示量程" : "");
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
const nativeTabs = (items, activeKey, onChange) => {
  if (customElements.get("ha-tab-group")) {
    const group = element("ha-tab-group", "tabbar-native");
    group.addEventListener("wa-tab-show", (event) => onChange(event.detail?.name ?? event.detail));
    for (const item of items) {
      const tab = element("ha-tab-group-tab");
      tab.slot = "nav";
      tab.panel = item.key;
      tab.active = item.key === activeKey;
      tab.setAttribute("aria-label", item.label);
      text(tab, item.label);
      group.append(tab);
    }
    return { group, tabs: [...group.children], sync: (key) => {
      for (const tab of group.children) tab.active = tab.panel === key;
    } };
  }
  const group = element("div", "tabbar");
  group.setAttribute("role", "tablist");
  for (const item of items) {
    const tab = element("button");
    tab.type = "button";
    tab.setAttribute("role", "tab");
    tab.dataset.tab = item.key;
    tab.setAttribute("aria-selected", String(item.key === activeKey));
    text(tab, item.label);
    tab.addEventListener("click", () => onChange(item.key));
    group.append(tab);
  }
  return { group, tabs: [...group.children], sync: (key) => {
    for (const tab of group.children) tab.setAttribute("aria-selected", String(tab.dataset.tab === key));
  } };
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
    const head = element("header", "pagehead flex");
    const heading = element("div");
    const title = element("h1");
    const count = element("p", "dim");
    text(title, "補水控制");
    heading.append(title, count);
    const globalPill = element("span", "global-pill");
    globalPill.dataset.state = "normal";
    globalPill.hidden = true;
    head.append(heading, globalPill);
    this.#shell.append(head);
    this.#layout = element("div", "zones");
    this.#notice = element("div", "notice");
    this.#notice.setAttribute("role", "status");
    const summary = element("div", "policy");
    const refill = element("b");
    const separator = element("span", "dim");
    text(separator, "·");
    const alarm = element("b");
    summary.append(refill, separator, alarm);
    this.#shell.append(summary, this.#notice, this.#layout);
    this.#overview = { count, summary, refill, alarm };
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
    vessel.append(water);
    const reading = element("span", "reading");
    const value = element("span", "value");
    const unit = element("small");
    text(unit, " m");
    const relation = element("span", "dim relation");
    reading.append(value, unit, relation);
    readout.append(reading);
    measurement.append(vessel, readout);
    const rangeMessage = element("p", "dim range-warning");
    const thresholds = element("div", "thresholds");
    const thresholdRefill = element("div", "line");
    const thresholdAlarm = element("div", "line");
    function lineOf(node, keyText) {
      const key = element("span", "key");
      text(key, keyText);
      const value = element("span", "value");
      node.append(key, value);
      thresholds.append(node);
      return value;
    }
    const thresholdsValues = {
      refill: lineOf(thresholdRefill, "補水門檻"),
      alarm: lineOf(thresholdAlarm, "低告警"),
    };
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
    host.append(header, measurement, rangeMessage, thresholds, info, commands, diagnostics);
    diagnostics.hidden = !this.#config.show_details;
    pill.setAttribute("aria-expanded", String(!diagnostics.hidden));
    const slot = { host, title, zoneLabel, pill, dropicon, readout, vessel, water, value, unit, relation,
      range, rangeMessage, thresholdsValues, previewRows };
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
        text(slot.title, tank.name);
        text(slot.zoneLabel, zone.name);
        text(slot.value, depth?.shown ?? "—");
        slot.unit.hidden = !depth;
        slot.readout.setAttribute("aria-label", `${tank.name} · ${depth ? `${depth.shown} m` : UNAVAILABLE}`);
        slot.readout.title = "開啟水位詳細資訊";
        updateGauge(slot, depth, display.scale);
        const relationText_ = relationText(depth, display, band, low);
        slot.relation.textContent = relationText_;
        slot.relation.dataset.tone = /告警|↓ 達|↓ 低/.test(relationText_) ? "alarm"
          : /門檻/.test(relationText_) ? "limit"
          : /不可用|無法取得|未設定/.test(relationText_) ? "unknown" : "normal";
        text(slot.thresholdsValues.refill, display.refill ? `${display.refill[0]}／${display.refill[1]} m` : "補水門檻未設定");
        text(slot.thresholdsValues.alarm, display.alarm ? `≤ ${display.alarm[0]} m · ${display.alarm[1]} 秒` : "低液位告警未設定");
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
        const byRole = manual.get(tank.id);
        const refill = this.#updatePanel(slot.roles.get("refill"), this.#binding(slot.roles.get("refill"), tank, byRole?.get("refill")));
        const alarmBinding = this.#binding(slot.roles.get("alarm"), tank, byRole?.get("alarm"));
        const alarm = this.#updatePanel(slot.roles.get("alarm"), alarmBinding);
        reports.push(alarmBinding ? alarm?.actual ?? "unknown" : undefined);
        const refillPanel = slot.roles.get("refill");
        const commissioned = refillPanel.key !== undefined;
        const pill = refill ? refill.phase === "running" && refill.actual === "on" ? "補水中" :
          refill.phase === "idle" && refill.actual === "unknown" ? "輸出未知" :
            refill.phase === "idle" && refillPanel.startWait ? "等候回報" : PHASE_LABEL[refill.phase] :
          commissioned ? "回報未知" : "未提供";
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
    const { count, summary, refill, alarm } = this.#overview;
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
    const all = [...displays.values()];
    const waterPolicy = uniformPair(all, "refill");
    const alarmPolicy = uniformPair(all, "alarm");
    text(refill, waterPolicy ? refillText(waterPolicy) : all.some((d) => d.refill) ? "各桶補水門檻不同" : "補水門檻未設定");
    text(alarm, alarmPolicy ? alarmText(alarmPolicy) : all.some((d) => d.alarm) ? "各桶低液位告警設定不同" : "低液位告警未設定");
    summary.hidden = !zones.length;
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
const APPLIED = "已儲存並重新讀回確認。";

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
  .tabbar { display:flex; gap:2px; border-bottom:1px solid var(--divider-color,#dce5ec); margin-bottom:12px; position:sticky; top:0; z-index:2; background:var(--card-background-color,#fff); padding-top:2px; overflow-x:auto; }
  .tabbar [role=tab] { appearance:none; background:transparent; border:none; cursor:pointer; font:inherit; font-size:14px; font-weight:600; color:var(--secondary-text-color,#5b7286); padding:10px 14px; border-bottom:3px solid transparent; margin-bottom:-1px; white-space:nowrap; }
  .tabbar [role=tab][aria-selected=true] { color:var(--primary-color,#075f92); font-weight:700; border-bottom-color:var(--primary-color,#03a9f4); }
  .panel-head { margin:0 0 10px; }
  .tab-pane { display:none; }
  .tab-pane.active { display:block; }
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
  fieldset.pair-frame { border:1px solid var(--divider-color,#dce5ec); border-radius:10px; padding:9px 10px 10px; margin:9px 0 0; min-width:0; }
  fieldset.pair-frame legend { font-size:11px; color:var(--secondary-text-color,#5b7286); text-transform:uppercase; letter-spacing:.05em; padding:0 4px; }
  .pair-grid { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:8px; }
  .pair-grid label { display:grid; gap:3px; font-size:11.5px; color:var(--secondary-text-color,#5b7286); }
  .pair-grid input { text-align:right; }
  .draft-hint { font-size:11.5px; color:var(--secondary-text-color,#5b7286); margin-top:7px; line-height:1.4; }
  .tanks-head { display:flex; align-items:center; justify-content:space-between; gap:10px; margin:12px 0 3px; padding-top:12px; border-top:1px solid #edf2f6; }
  .tanks-head h4 { text-transform:none; letter-spacing:0; font-size:11.5px; }
  .tank-row { display:flex; align-items:center; gap:10px; padding:7px 0; }
  .tank-row + .tank-row { border-top:1px solid #eef3f7; }
  .tank-row > span:first-child { flex:1 1 auto; min-width:0; overflow-wrap:anywhere; font-size:13px; }
  .tank-row input { width:86px; flex:none; text-align:right; }
  .tank-row .unit { flex:none; font-size:12px; color:var(--secondary-text-color,#5b7286); }
  .apply-strip { position:sticky; bottom:0; z-index:3; display:grid; gap:8px; padding:11px 12px; border-top:1px solid var(--divider-color,#dce5ec); background:var(--card-background-color,#fff); }
  .apply-strip .info, .apply-strip .impact { margin:0; }
  .apply-strip .affected { margin:0; padding-inline-start:1.25em; max-height:4.5em; overflow:auto; }
  .apply-strip .result { font-size:12px; color:var(--secondary-text-color,#5b7286); }
  .actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  button { cursor:pointer; font:inherit; font-size:13px; font-weight:600; padding:9px 13px; border-radius:10px; background:var(--secondary-background-color,#f1f5f8); color:var(--ink,#143047); border:1px solid var(--divider-color,#cddce7); }
  button:hover:not(:disabled) { border-color:var(--primary-color,#03a9f4); }
  button:disabled { cursor:not-allowed; opacity:.55; }
  button.ghost { background:transparent; border-color:transparent; color:var(--secondary-text-color,#5b7286); padding-inline:8px; }
  button.ghost:hover:not(:disabled) { border-color:transparent; background:var(--secondary-background-color,#f1f5f8); color:var(--primary-text-color,#143047); }
  button.primary, a.primary, ha-button.primary { background:var(--primary-color,#075f92); border-color:transparent; color:var(--text-primary-color,#fff); }
  button.primary:hover:not(:disabled), ha-button.primary:hover { background:#083f5e; }
  .current-values { border-top:1px solid var(--divider-color,#dce5ec); padding:12px; display:grid; gap:7px; background:var(--secondary-background-color,#f1f5f8); }
  .current-values h2 { font-size:13.5px; }
  .current-values h3 { margin-top:8px; }
  .current-values h4 { margin-top:6px; }
  .current-values p { font-size:12.5px; line-height:1.5; }
  .current-values .tank-summary { font-size:12.5px; background:var(--card-background-color,#fff); border:1px solid var(--divider-color,#dce5ec); border-radius:8px; padding:8px 10px; }
  .status-line { min-height:0; }
  @container water-editor (max-width:520px) {
    .segmented { width:100%; }
    .segmented button[role=radio] { flex:1; }
    .pair-grid { grid-template-columns:minmax(0,1fr); }
  }
  [hidden] { display:none !important; }
  .actions { position:static; }
`;

function settingsNumber(value, options = {}) {
  const input = element("input");
  input.type = "number";
  input.step = options.integer ? "1" : "any";
  if (options.integer) {
    input.min = "1";
    input.max = String(MAX_ALARM_DELAY);
  }
  input.value = value ?? "";
  return input;
}

function readNumber(input) {
  return input.validity.badInput ? NaN : input.value === "" ? null : input.valueAsNumber;
}

function zonePairFields(kind, baseline) {
  const { label, fields, describe } = POLICY[kind];
  const frame = element("fieldset", "pair-frame");
  const legend = element("legend");
  text(legend, label);
  frame.append(legend);
  const saved = element("p", "hint-line");
  text(saved, `目前套用：${baseline ? describe(baseline) : "未設定"}`);
  frame.append(saved);
  const pair = element("div", "pair-grid");
  const inputs = fields.map((name, index) => {
    const input = settingsNumber(baseline?.[index], { integer: kind === "alarm" && index === 1 });
    const wrap = element("label");
    const caption = element("span");
    text(caption, name);
    wrap.append(caption, input);
    pair.append(wrap);
    return input;
  });
  frame.append(pair);
  const draft = element("p", "draft-hint");
  frame.append(draft);
  return { frame, pair, inputs, draft };
}

function draftPair(kind, { inputs, legacyText }, baseline) {
  // An unchanged binary64 value from an existing source is not a new write.
  if (legacyText?.every((value, index) => value === inputs[index].value && !inputs[index].validity.badInput)) {
    return { pair: baseline, valid: true };
  }
  const values = inputs.map(readNumber);
  const pair = values.every((value) => value === null) ? null : values;
  return { pair, valid: writablePair(kind, pair) };
}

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

function editorPrincipal(hass) {
  return [hass?.user?.id, hass?.user?.is_admin, hass?.user?.is_active];
}

function editorTransport(hass) {
  return [hass?.connection, hass?.connection?.connected, hass?.connected, hass?.callWS];
}

const sameContext = (a, b) => a.every((part, index) => part === b[index]);

function authorizedEditor([id, admin, active]) {
  // Native current_user need not expose is_active; Core rechecks the principal.
  return typeof id === "string" && !!id && admin === true && active !== false;
}

function readyTransport([connection, socketReady, connected, callWS]) {
  return !!connection && socketReady !== false && connected === true && typeof callWS === "function";
}

class UninusWaterParametersPanel extends HTMLElement {
  #hass;
  #principal = [];
  #transport = [];
  #configured = false;
  #epoch = 0;
  #flight;
  #needsRead = true;
  #problem;
  #snapshot;
  #fields;
  #content;
  #status;
  #impact;
  #impactList;
  #reload;
  #review;
  #conflict;
  #currentValues;
  #apply;

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    const css = element("style");
    css.textContent = EDITOR_CSS;
    const shell = element("div", "settings editor-content");
    shell.lang = "zh-Hant";
    const currentValues = element("section", "current-values");
    currentValues.setAttribute("aria-label", "整合目前設定（唯讀）");
    currentValues.hidden = true;
    this.#currentValues = currentValues;
    this.#content = element("div", "editor-content");
    const onDraft = () => {
      if (this.#status.textContent === APPLIED) text(this.#status, "");
      this.#updateDraft();
    };
    this.#content.addEventListener("input", onDraft);
    this.#content.addEventListener("change", onDraft);
    // Keep the focused field in view while tabbing through the panel.
    this.#content.addEventListener("focusin", (event) => {
      if (event.target instanceof HTMLElement) event.target.scrollIntoView({ block: "nearest" });
    });
    // Sticky action strip sits at the bottom of the panel and never covers the fields.
    const applyStrip = element("div", "apply-strip");
    const info = element("p", "info");
    text(info, "門檻於區域層級共用，顯示量程可每桶調整。儲存會影響所有顯示這些區域的卡片，不會操作設備或啟用自動補水。");
    this.#impact = element("p", "impact");
    this.#impactList = element("ul", "affected dim");
    this.#impactList.setAttribute("aria-label", "受影響區域與設定差異");
    this.#impactList.hidden = true;
    this.#status = element("p", "status-line");
    this.#status.setAttribute("role", "status");
    const actions = element("div", "actions");
    this.#apply = nativeButton("儲存共用參數", "primary");
    this.#apply.disabled = true;
    this.#apply.addEventListener("click", (event) => { if (event.isTrusted) void this.#save(); });
    this.#reload = nativeButton("重新讀取（捨棄草稿）", "plain");
    this.#reload.hidden = true;
    this.#reload.addEventListener("click", (event) => { if (event.isTrusted) void this.#load(true); });
    this.#review = nativeButton("讀取目前設定（保留草稿）", "plain");
    this.#review.hidden = true;
    this.#review.addEventListener("click", (event) => { if (event.isTrusted) void this.#load(false, true); });
    actions.append(this.#apply, this.#review, this.#reload);
    applyStrip.append(info, this.#impact, this.#impactList, actions, this.#status);
    const head = element("div", "panel-head");
    const title = element("h2");
    text(title, "補水參數");
    const help = element("p", "help");
    text(help, "門檻於區域層級共用；顯示量程可每桶調整。設備與安全設定請使用原生整合設定。");
    head.append(title, help);
    shell.append(this.#currentValues, head, this.#content, applyStrip);
    root.append(css, shell);
  }

  setConfig(config) {
    if (config?.type !== `custom:${TAG}`) throw new Error(`Expected custom:${TAG}`);
    if (this.#configured) return;
    this.#configured = true;
    ++this.#epoch;
    this.#needsRead = true;
    this.#purge();
    this.#start();
  }

  set hass(value) {
    this.#hass = value;
    const principal = editorPrincipal(value);
    const transport = editorTransport(value);
    const changedPrincipal = !sameContext(principal, this.#principal);
    if (!changedPrincipal && sameContext(transport, this.#transport)) return;
    this.#principal = principal;
    this.#transport = transport;
    ++this.#epoch;
    this.#needsRead = true;
    this.#clearCurrentValues();
    if (changedPrincipal) this.#purge();
    else if (this.#flight?.sent && this.#snapshot === this.#flight.baseline) {
      this.#problem = SETTINGS_MESSAGES.readback_required;
    }
    this.#updateDraft();
    this.#start();
  }

  connectedCallback() { this.#start(); }

  disconnectedCallback() {
    ++this.#epoch;
    this.#needsRead = true;
    this.#hass = undefined;
    this.#principal = [];
    this.#transport = [];
    this.#purge();
    text(this.#status, "");
  }

  #start() {
    if (!this.isConnected || !this.#configured) return;
    const authorized = authorizedEditor(this.#principal);
    this.#reload.hidden = !authorized || !readyTransport(this.#transport);
    if (this.#reload.hidden) {
      text(this.#status, !this.#hass?.user ? "正在等待 Home Assistant 連線…" : !authorized ? SETTINGS_MESSAGES.unauthorized :
        "連線中斷，無法讀取設定。");
      return;
    }
    if (this.#needsRead && !this.#flight) void this.#load();
  }

  #purge() {
    this.#problem = undefined;
    this.#conflict = undefined;
    this.#snapshot = undefined;
    this.#fields = undefined;
    this.#clearCurrentValues();
    this.#content.replaceChildren();
    this.#updateDraft();
  }

  #current(epoch) {
    return epoch === this.#epoch && this.isConnected && this.#configured &&
      authorizedEditor(this.#principal) && readyTransport(this.#transport) &&
      sameContext(editorPrincipal(this.#hass), this.#principal) && sameContext(editorTransport(this.#hass), this.#transport);
  }

  async #discover(callWS, epoch, requireLoaded = true) {
    const rows = await callWS({ type: "config_entries/get", domain: DOMAIN });
    if (!this.#current(epoch)) throw settingsError("scope_changed");
    if (!Array.isArray(rows) || rows.some((row) => row?.domain !== DOMAIN || !matchesId(row.entry_id, ENTRY_ID))) {
      throw settingsError("entry_not_loaded");
    }
    if (rows.length > 1) throw settingsError("ambiguous_entry");
    if (!rows.length || (requireLoaded && rows[0].state !== "loaded")) throw settingsError("entry_not_loaded");
    return rows[0].entry_id;
  }

  async #read(callWS, epoch, entry) {
    if (!this.#current(epoch)) throw settingsError("scope_changed");
    const value = await callWS({ type: `${DOMAIN}/config_get`, version: 1, entry_id: entry });
    if (!this.#current(epoch) || await this.#discover(callWS, epoch) !== entry) throw settingsError("scope_changed");
    return readSettingsDto(value, entry);
  }

  #issue(error, epoch, write) {
    if (!this.#current(epoch)) return;
    const code = error?.code;
    if (["unauthorized", "entry_not_loaded", "ambiguous_entry", "scope_changed"].includes(code)) this.#purge();
    if (code === "unauthorized") this.#reload.hidden = true;
    const definitive = ["stale_revision", "stale_source", "unauthorized", "entry_not_loaded", "settings_unavailable",
      "protected_topology", "binding_conflict", "removal_confirmation_required", "topology_not_enrolled",
      "topology_restart_required", "topology_recovery_required"].includes(code);
    const message = write?.sent && !definitive ? SETTINGS_MESSAGES.readback_required :
      Object.hasOwn(SETTINGS_MESSAGES, code) ? SETTINGS_MESSAGES[code] : "無法讀取或套用整合設定，請重新讀取後核對。";
    const stale = code === "stale_revision" || code === "stale_source";
    if ((write || stale) && this.#snapshot) this.#problem = message;
    if (stale && this.#snapshot) this.#conflict = {};
    text(this.#status, message);
  }

  #finish(flight, epoch) {
    if (this.#flight !== flight) return;
    this.#flight = undefined;
    this.#updateDraft();
    if (epoch !== this.#epoch) this.#start();
  }

  async #load(discard = false, review = false) {
    const epoch = this.#epoch;
    if (!this.#current(epoch) || this.#flight || this.#reload.hidden || review && !this.#conflict) return;
    const flight = this.#flight = {};
    const callWS = this.#transport[3].bind(this.#hass);
    if (!review) this.#needsRead = true;
    const draft = this.#draft();
    if (discard || (!this.#problem && draft?.valid && !draft.dirty)) this.#purge();
    this.#clearCurrentValues();
    this.#updateDraft();
    text(this.#status, "正在讀取整合設定…");
    try {
      const entry = await this.#discover(callWS, epoch);
      if (!this.#current(epoch)) return;
      if (this.#snapshot && this.#snapshot.entry_id !== entry) {
        if (review) throw settingsError("scope_changed");
        this.#purge();
      }
      const snapshot = await this.#read(callWS, epoch, entry);
      if (!this.#current(epoch)) return;
      const baseline = this.#snapshot;
      this.#needsRead = false;
      if (!baseline) {
        this.#mountSettings(snapshot);
      } else {
        const code = settingsConflict(baseline, snapshot);
        if (!this.#problem && code) {
          this.#conflict = {};
          this.#problem = SETTINGS_MESSAGES[code];
        }
        if (this.#conflict) this.#showCurrentValues(snapshot);
      }
      text(this.#status, this.#problem ?? "");
    } catch (error) {
      this.#issue(error, epoch);
      if (this.#current(epoch) && this.#conflict && this.#status.textContent !== this.#problem) {
        text(this.#status, `${this.#problem} ${this.#status.textContent}`);
      }
    } finally {
      this.#finish(flight, epoch);
    }
  }

  #clearCurrentValues() {
    this.#currentValues.hidden = true;
    this.#currentValues.replaceChildren();
  }

  #showCurrentValues(settings) {
    const line = (copy, tag = "p") => {
      const node = element(tag);
      text(node, copy);
      return node;
    };
    const current = this.#currentValues;
    current.replaceChildren(line("整合目前設定（唯讀）", "h2"),
      line("原草稿保留在下方，不能直接重送。核對後請捨棄草稿，再重新輸入參數。"));
    const original = this.#snapshot;
    if (original.revision !== settings.revision && original.source_snapshot !== settings.source_snapshot) {
      current.append(line("設定版本與水桶來源都已變更。"));
    }
    for (const [zi, zone] of settings.zones.entries()) {
      current.append(line(`第 ${zi + 1} 區 · ${zone.name}（共 ${zone.tanks.length} 桶）`, "h3"));
      current.append(line(`補水門檻（共用）：${settingsPairText("refill", zone.refill)}`));
      current.append(line(`低液位告警（共用）：${settingsPairText("alarm", zone.alarm)}`));
      for (const [ti, tank] of zone.tanks.entries()) {
        const summary = element("div", "tank-summary");
        summary.append(line(`第 ${ti + 1} 桶 · ${tank.name}`, "h4"),
          line(`水位顯示量程：${tank.scale_max_m === null ? "未設定" : `${tank.scale_max_m} m`}`));
        current.append(summary);
      }
    }
    current.hidden = false;
  }

  #mountSettings(snapshot) {
    const zones = element("div", "zones");
    const zonesMap = new Map();
    const tanksMap = new Map();
    for (const [zoneIndex, zone] of snapshot.zones.entries()) {
      const hasShared = Boolean(zone.refill || zone.alarm);
      const accordion = element("section", "accordion zone-settings");
      accordion.dataset.zoneId = zone.id;
      const head = accordionHeader(zone.name, `${zone.tanks.length} 桶 · ${hasShared ? "共用門檻" : "未設定"}`, hasShared ? "all" : "");
      const body = element("div", "acc-body");
      const zoneHint = element("p", "hint-line");
      text(zoneHint, "各區共用：補水門檻與低液位告警規則。");
      body.append(zoneHint);
      const inputs = {};
      for (const kind of policyKinds) {
        const input = zonePairFields(kind, zone[kind]);
        inputs[kind] = input;
        body.append(input.frame);
      }
      const zonesHead = element("div", "tanks-head");
      const zonesHeadTitle = element("h4");
      text(zonesHeadTitle, "顯示量程（每桶）");
      zonesHead.append(zonesHeadTitle);
      body.append(zonesHead);
      for (const [index, tank] of zone.tanks.entries()) {
        const row = element("div", "tank-row");
        row.dataset.tankId = tank.id;
        const tankName = element("span", "tank-name");
        const label = zone.tanks.filter(({ name }) => name === tank.name).length > 1 ? `${tank.name}（第 ${index + 1} 桶）` : tank.name;
        text(tankName, label);
        const scaleWrap = element("label", "tank-scale");
        const scale = settingsNumber(tank.scale_max_m);
        scale.setAttribute("aria-label", "水位顯示量程上限（m）");
        const unit = element("span", "unit");
        text(unit, "m");
        scaleWrap.append(scale, unit);
        row.append(tankName, scaleWrap);
        body.append(row);
        tanksMap.set(tank.id, { scale, savedScaleText: scale.value, label, zoneName: zone.name, zoneIndex });
      }
      accordion.append(head, body);
      setPanelState(accordion, zoneIndex === 0);
      wireAccordion(accordion);
      zones.append(accordion);
      zonesMap.set(zone.id, { inputs, zoneName: zone.name, tankCount: zone.tanks.length, zoneIndex });
    }
    this.#snapshot = snapshot;
    this.#fields = { zones: zonesMap, tanks: tanksMap };
    this.#content.replaceChildren(zones);
    this.#updateDraft();
  }

  #draft() {
    const snapshot = this.#snapshot;
    const fields = this.#fields;
    if (!snapshot || !fields) return;
    const expected = structuredClone(snapshot);
    let valid = true;
    const uses = { refill: 0, alarm: 0 };
    const affected = [];
    const rows = [];
    const zoneChanges = [];
    snapshot.zones.forEach((zone, zi) => {
      const field = fields.zones.get(zone.id);
      if (!field) return;
      const next = expected.zones[zi];
      const zoneRow = { id: zone.id };
      const differences = [];
      for (const kind of policyKinds) {
        const input = field.inputs[kind];
        if (!input) continue;
        const { pair, valid: pairValid } = draftPair(kind, input, zone[kind]);
        valid &&= pairValid;
        const effective = pair;
        const hint = !pairValid ? "請輸入完整且有效的門檻。" : effective ? POLICY[kind].describe(effective) : "未設定";
        text(input.draft, `草稿預覽：${hint}`);
        if (pairValid && !samePair(pair, zone[kind])) {
          zoneRow[kind] = pair;
          differences.push(`${POLICY[kind].label}：${settingsPairText(kind, zone[kind])} → ${settingsPairText(kind, pair)}`);
        }
        next[kind] = pair;
        if (effective) uses[kind] += zone.tanks.length;
      }
      if (Object.keys(zoneRow).length > 1) zoneChanges.push(zoneRow);
      zone.tanks.forEach((tank, ti) => {
        const tfield = fields.tanks.get(tank.id);
        if (!tfield) return;
        const tnext = expected.zones[zi].tanks[ti];
        const row = { id: tank.id };
        const unchangedScale = tfield.scale.value === tfield.savedScaleText && !tfield.scale.validity.badInput;
        const max = unchangedScale ? tank.scale_max_m : readNumber(tfield.scale);
        const scaleValid = unchangedScale || (validScale(max) && (max === null || writableNumber(max)));
        valid &&= scaleValid;
        if (scaleValid && max !== tank.scale_max_m) {
          row.scale_max_m = max;
          const depth = (value) => value === null ? "未設定" : `${value} m`;
          differences.push(`${tank.name} 量程：${depth(tank.scale_max_m)} → ${depth(max)}`);
        }
        tnext.scale_max_m = scaleValid ? max : tank.scale_max_m;
        if (Object.keys(row).length > 1) rows.push(row);
      });
      if (differences.length) affected.push(`${zone.name}：${differences.join("；")}`);
    });
    const changes = {};
    if (zoneChanges.length) changes.zones = zoneChanges;
    if (rows.length) changes.tanks = rows;
    return { valid, changes, expected, uses, affected, dirty: Object.keys(changes).length !== 0 };
  }

  #updateDraft() {
    const draft = this.#draft();
    const waiting = !!this.#flight || this.#needsRead;
    this.#content.hidden = this.#needsRead;
    this.#apply.disabled = waiting || !!this.#problem || !draft?.valid || !draft.dirty;
    this.#reload.disabled = !!this.#flight;
    this.#review.hidden = !this.#conflict || this.#reload.hidden || !this.#current(this.#epoch);
    this.#review.disabled = !!this.#flight;
    for (const control of this.#content.querySelectorAll("input,select")) {
      const disabled = waiting || !!this.#conflict;
      if (control.disabled !== disabled) control.disabled = disabled;
    }
    text(this.#impact, draft && !this.#needsRead ? `參數影響 ${draft.uses.refill} 桶（共 ${draft.uses.refill + draft.uses.alarm} 桶門檻設定）· 共 ${draft.affected.length} 個區域${draft.valid ? "" : " · 請填寫有效欄位"}` : "");
    const affected = this.#needsRead ? [] : draft?.affected ?? [];
    this.#impactList.hidden = !affected.length;
    const items = [...this.#impactList.children];
    if (items.length !== affected.length || items.some((item, index) => item.textContent !== affected[index])) {
      this.#impactList.replaceChildren(...affected.map((description) => {
        const item = element("li");
        text(item, description);
        return item;
      }));
    }
  }

  async #save() {
    const epoch = this.#epoch;
    if (!this.#current(epoch) || this.#flight || this.#needsRead || this.#problem) return;
    const baseline = this.#snapshot;
    const draft = this.#draft();
    if (!draft?.valid || !draft.dirty) return;
    const flight = this.#flight = { baseline, sent: false };
    const callWS = this.#transport[3].bind(this.#hass);
    this.#updateDraft();
    text(this.#status, "正在套用並讀回整合設定…");
    try {
      const entry = await this.#discover(callWS, epoch);
      if (!this.#current(epoch)) return;
      if (entry !== baseline.entry_id) throw settingsError("scope_changed");
      flight.sent = true;
      const result = await callWS({ type: `${DOMAIN}/config_save`, version: 1, entry_id: entry,
        if_revision: baseline.revision, if_source_snapshot: baseline.source_snapshot, changes: draft.changes });
      if (!this.#current(epoch)) return;
      const saved = readSettingsDto(result, entry);
      const readback = await this.#read(callWS, epoch, entry);
      if (!this.#current(epoch)) return;
      draft.expected.revision = saved.revision;
      if (saved.revision === baseline.revision || !sameJson(saved, draft.expected) || !sameJson(readback, saved)) {
        throw settingsError("readback_required");
      }
      this.#mountSettings(readback);
      text(this.#status, APPLIED);
    } catch (error) {
      this.#issue(error, epoch, flight);
    } finally {
      this.#finish(flight, epoch);
    }
  }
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
  #paneParams;
  #params;
  #paramsConfigured = false;
  #signature;
  #activeTab = "display";
  #tabs;
  #openZones = new Map();

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    const css = element("style");
    css.textContent = EDITOR_CSS;
    const shell = element("div", "settings editor-content");
    shell.lang = "zh-Hant";
    this.#tabs = nativeTabs([
      { key: "display", label: "顯示與配置" },
      { key: "params", label: "補水參數" },
    ], "display", (key) => this.#showTab(key));
    const displayPane = element("div", "tab-pane active");
    displayPane.dataset.tabKey = "display";
    this.#content = displayPane;
    const paramsPane = element("div", "tab-pane");
    paramsPane.dataset.tabKey = "params";
    this.#paneParams = paramsPane;
    this.#params = element(`${TAG}-parameters`);
    paramsPane.append(this.#params);
    shell.append(this.#tabs.group, displayPane, paramsPane);
    root.append(css, shell);
  }

  setConfig(config) {
    this.#config = displayConfig(config);
    this.#signature = undefined;
    this.#openZones = new Map();
    if (!this.#paramsConfigured) { this.#params.setConfig({ type: `custom:${TAG}` }); this.#paramsConfigured = true; }
    this.#render();
  }

  set hass(value) { this.#hass = value; this.#params.hass = value; this.#render(); }
  connectedCallback() { this.#render(); }

  #change(key, value) {
    this.#config = { ...this.#config, [key]: value };
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: structuredClone(this.#config) }, bubbles: true, composed: true }));
  }

  #showTab(key) {
    if (key === this.#activeTab) return;
    this.#activeTab = key;
    this.#tabs.sync(key);
    for (const pane of [this.#content, this.#paneParams]) pane.classList.toggle("active", pane.dataset.tabKey === key);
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
    text(note, "未選區域或水桶代表顯示全部可讀項目。本卡僅改顯示；門檻與顯示量程請使用「補水參數」分頁；設備與安全設定請使用整合設定。");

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
if (!customElements.get(`${TAG}-parameters`)) customElements.define(`${TAG}-parameters`, UninusWaterParametersPanel);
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
