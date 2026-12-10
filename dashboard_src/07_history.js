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