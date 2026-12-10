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
  ["auto_cutoff_required", "請先確認設備具備獨立關斷保護。"],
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
        ["requires_cutoff", "mode_confirmed"].some((key) => Object.hasOwn(row, key) && typeof row[key] !== "boolean")) {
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

