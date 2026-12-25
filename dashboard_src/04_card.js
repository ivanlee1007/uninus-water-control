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
  #groupList;
  #groupPanels = new Map();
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
    this.#groupList = element("div", "alarm-groups");
    this.#groupList.hidden = true;
    this.#shell.append(this.#notice, this.#scaleHint, this.#groupList, this.#layout);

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
      return mode ? [mode.enabled, mode.mode_confirmed, mode.requires_cutoff] : null;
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
    const uncommissioned = saved && !saved.enabled && !unconfirmed &&
      (saved.requires_cutoff === true || projection?.requires_cutoff === true);
    const canChange = !!saved && !pending && (!error || saved.enabled || unconfirmed) &&
      (unconfirmed || saved.enabled || (!manualBusy && !uncommissioned));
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
        ? "請先結束手動操作，再啟用自動模式。" : uncommissioned
          ? "請在設備設定確認此桶的獨立關斷保護。" : ""));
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
    statusRow.append(phase);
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
    details.append(output, statusRow);
    if (role === "alarm") details.append(message);
    details.append(requested, timing);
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
    const previewRows = new Map([...PREVIEW_TYPES.keys()].map((kind) => {
      const node = button();
      node.addEventListener("click", () => moreInfo(node, node.dataset.entity));
      return [kind, node];
    }));
    host.append(header, measurement, rangeMessage, shared, commands, diagnostics);
    diagnostics.hidden = !this.#config.show_details;
    pill.setAttribute("aria-expanded", String(!diagnostics.hidden));
    const slot = { host, title, policy, pill, readout, vessel, water, markers, value, unit, relation,
      range, rangeMessage, shared, sharedTitle, sharedMember, sharedOutput, sharedSources,
      previewRows, autoMode, dip, dipLabel, autoReload, autoStatus, autoFeedback };
    dip.addEventListener("click", () => slot.toggleAuto());
    autoReload.addEventListener("click", () => slot.reloadAuto());
    readout.addEventListener("click", () => moreInfo(readout, slot.entity));
    const roles = new Map();
    for (const role of ROLES) roles.set(role, this.#newPanel(tank.id, role, slot));
    slot.roles = roles;
    commands.append(roles.get("refill").host);
    diagnostics.append(range, autoStatus, autoFeedback, autoReload, ...previewRows.values(), ...[...roles.values()].map(({ details }) => details));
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

  #updateGroupPanels(groups, labels, zoneNames = new Map()) {
    const next = new Map();
    for (const [id, group] of groups) {
      let panel = this.#groupPanels.get(id);
      if (!panel) {
        const host = element("section", "alarm-group");
        const title = element("h2");
        const status = element("p");
        const output = element("p");
        const fault = element("p");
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

      const owner = this.#autoOwner;
      const pending = this.#autoFlight;
      const confirmed = owner?.groups?.get(id);
      const error = owner?.groupErrors.get(id) ?? owner?.error;
      const canChange = !!confirmed && !!group.binding_version && groupBinding(confirmed) === groupBinding(group) && !pending && !error;
      const available = group.commissioned === true;
      const allowed = (action, tankId) => {
        if (action === "reload") return !!owner && !pending;
        if (!canChange) return false;
        if (action === "disarm") return group.armed === true;
        if (!available) return false;
        if (action === "reset") return !!group.fault && groupSettledOff(group) && group.phase === "fault";
        if (action === "arm") return group.armed === false && !group.fault && groupSettledOff(group) && group.phase === "idle";
        return !group.fault && group.off_unconfirmed === false && ["on", "off"].includes(group.actual) &&
          group.members[tankId] === "rearm_required";
      };
      panel.submit = (action, tankId) => {
        if (!allowed(action, tankId)) return;
        void this.#requestAuto(owner, undefined, undefined, action === "reload" ? undefined : { group, action, tankId });
        this.#render();
      };
      panel.actions.hidden = !owner;
      for (const [action, control] of panel.controls) {
        control.hidden = action === "arm" ? group.armed !== false : action === "disarm" ? group.armed !== true :
          action === "reset" ? !group.fault : !error && !!confirmed;
        control.disabled = !allowed(action);
      }
      const feedback = pending?.owner === owner && pending?.groupWrite?.group.id === id ? "正在更新告警群組…" : error ?? "";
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
        row.rearm.hidden = !owner || value !== "rearm_required";
        row.rearm.disabled = !allowed("rearm_member", tankId);
        rows.set(tankId, row);
      }
      for (const [tankId, row] of panel.rows) if (!rows.has(tankId)) row.host.remove();
      arrange(panel.members, [...rows.values()].map(({ host }) => host), this.shadowRoot.activeElement);
      panel.rows = rows;
    }
    for (const [id, panel] of this.#groupPanels) if (!next.has(id)) panel.host.remove();
    arrange(this.#groupList, [...next.values()].map(({ host }) => host), this.shadowRoot.activeElement);
    this.#groupList.hidden = !next.size;
    this.#groupPanels = next;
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
    // Zone/tank attribution for group member labels: a multi-zone (farm)
    // group names its members "zone/tank" so same-name tanks in different
    // zones stay distinct. Attribution reads the FULL (unscoped) state map —
    // a scoped card still needs the other zones' names for farm members.
    const zoneNames = new Map();
    for (const zone of zonesFrom(states ?? {})) {
      for (const tank of zone.tanks) {
        zoneNames.set(tank.id, zone.name);
        if (!labels.has(tank.id)) labels.set(tank.id, tank.name);
      }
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
    this.#updateGroupPanels(groups, labels, zoneNames);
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
      const zoneGroups = new Set();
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
          zoneGroups.add(shared);
          text(slot.sharedTitle, `共用告警：${shared.name}`);
          text(slot.sharedMember, `本桶${memberLabel(shared.members[tank.id])}`);
          text(slot.sharedOutput, groupOutput(shared));
          text(slot.sharedSources, groupSources(shared, labels));
        }
        const refillBinding = this.#binding(slot.roles.get("refill"), tank, byRole?.get("refill"));
        const alarmBinding = shared ? undefined : this.#binding(slot.roles.get("alarm"), tank, byRole?.get("alarm"));
        const refill = this.#updatePanel(slot.roles.get("refill"), refillBinding);
        const auto = this.#autoView(slot, tank, refillBinding, alarmBinding, shared);
        const refillPanel = slot.roles.get("refill");
        const commissioned = refillPanel.key !== undefined;
        const autoRefill = auto?.refill_status;
        const manualPill = refill ? refill.phase === "running" && refill.actual === "on" ? "補水中" :
          refill.phase === "idle" && refill.actual === "unknown" ? "輸出未知" :
            refill.phase === "idle" && refillPanel.startWait ? "等候回報" : PHASE_LABEL[refill.phase] :
          commissioned ? "回報未知" : "未提供";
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
      text(current.pill, [reports.length && zoneReport(reports), zoneGroups.size &&
        `共用告警 ${zoneGroups.size} 組`].filter(Boolean).join(" · "));
      current.pill.classList.toggle("high", reports.includes("on") ||
        [...zoneGroups].some((group) => group.actual === "on" || group.fault || groupUncertain(group)));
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
      global.toggleAttribute("data-shared", !!groups.size);
      const alarmCount = this.#globalAlarmCount ?? 0;
      const runningCount = this.#globalRunningCount ?? 0;
      const sharedFaults = [...groups.values()].filter((group) => group.fault).length;
      const sharedUnknown = [...groups.values()].filter((group) => groupUncertain(group) || this.#autoOwner?.groupErrors.has(group.id)).length;
      const sharedRunning = [...groups.values()].filter((group) => group.actual === "on").length;
      const sharedDisarmed = [...groups.values()].filter((group) => group.armed === false).length;
      const sharedRunningText = sharedRunning && `共用告警運轉中 ${sharedRunning} 組`;
      if (alarmCount > 0 || faultCount > 0 || unknownCount > 0 || sharedFaults || sharedUnknown) {
        text(global, [alarmCount && `告警中 ${alarmCount} 桶`, faultCount && `故障鎖定 ${faultCount} 桶`,
          unknownCount && `回報中斷 ${unknownCount} 桶`, sharedFaults && `共用告警故障 ${sharedFaults} 組`,
          sharedUnknown && `共用告警需確認 ${sharedUnknown} 組`, sharedRunningText].filter(Boolean).join(" · "));
        global.dataset.state = "alarm";
      } else if (runningCount > 0 || sharedRunning) {
        text(global, [runningCount && `運轉中 ${runningCount} 桶`, sharedRunningText].filter(Boolean).join(" · "));
        global.dataset.state = "running";
      } else if (sharedDisarmed) {
        text(global, `共用告警已停用 ${sharedDisarmed} 組`);
        global.dataset.state = "normal";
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

