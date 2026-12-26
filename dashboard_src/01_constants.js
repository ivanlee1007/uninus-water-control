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
