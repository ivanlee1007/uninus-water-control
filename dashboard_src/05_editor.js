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
      text(panel.status, `${armed} · ${group.commissioned === true ? "" : "未確認獨立關斷保護 · "}${phase} · 輸出請求：${request}`);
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

