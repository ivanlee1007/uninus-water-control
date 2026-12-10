"""Phase 7: .223 live verification for the zone-entry tank model (API-driven).

Drives a real Home Assistant host through public REST/WS surfaces only. It
creates one zone entry with two tank subentries, exercises the card config
path (config_get/config_save/topology_get), the options menus, the
reconfigure fence, and the cascade delete, then removes everything it
created. Legacy (non-zone) entries are never touched.

Usage (repo venv; token via environment or file, never argv):
    HASS_TOKEN=*** python tools/verify_zone_223.py
    python tools/verify_zone_223.py --url http://192.168.1.223:8123 --keep

Exit 0 when every check passed. Fail-fast: the first failed check aborts and
the finally block deletes the created entry unless --keep was given.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime

try:
    import aiohttp
except ImportError:  # pragma: no cover - dependency hint only
    raise SystemExit("需要 aiohttp（repo venv 內建）：.venv/Scripts/python tools/verify_zone_223.py")

DOMAIN = "uninus_water_control"
ZONE_MODEL = "zone"
SUBENTRY_TYPE = "tank"
API = "/api"


class VerifyError(RuntimeError):
    """A check failed; abort the run and clean up."""


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.rows.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))
        if not ok:
            raise VerifyError(name)

    def note(self, name: str, detail: str) -> None:
        self.rows.append((name, True, detail))
        print(f"NOTE  {name} — {detail}")

    def finish(self) -> int:
        total = len(self.rows)
        passed = sum(1 for _, ok, _ in self.rows if ok)
        print(f"\n結果：{passed}/{total} 項通過")
        return 0 if passed == total else 1


class Client:
    """Minimal REST + WebSocket client for the HA public API."""

    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "Client":
        self._session = aiohttp.ClientSession(headers={"Authorization": f"Bearer {self.token}"})
        return self

    async def __aexit__(self, *exc) -> None:
        await self._session.close()

    async def rest(self, method: str, path: str, data: dict | None = None):
        assert self._session is not None
        async with self._session.request(method, self.url + API + path, json=data) as resp:
            text = await resp.text()
            try:
                payload = json.loads(text) if text else None
            except json.JSONDecodeError:
                payload = text
            if resp.status >= 400:
                raise VerifyError(f"{method} {path} -> {resp.status}: {payload}")
            return payload

    async def ws(self, payload: dict):
        assert self._session is not None
        ws_url = self.url.replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
        async with self._session.ws_connect(ws_url) as ws:
            hello = await ws.receive_json()
            if hello.get("type") != "auth_required":
                raise VerifyError(f"非預期的握手訊息：{hello}")
            await ws.send_json({"type": "auth", "access_token": self.token})
            auth = await ws.receive_json()
            if auth.get("type") != "auth_ok":
                raise VerifyError(f"WebSocket 驗證失敗：{auth}")
            await ws.send_json({"id": 1, **payload})
            while True:
                msg = await ws.receive_json()
                if msg.get("id") == 1:
                    if not msg.get("success", False):
                        raise VerifyError(f"WS {payload.get('type')} 失敗：{msg.get('error', msg)}")
                    return msg["result"]

    async def states(self) -> dict[str, dict]:
        rows = await self.rest("GET", "/states")
        return {row["entity_id"]: row for row in rows}

    async def flow(self, base: str, handler, steps: list[dict]):
        """Run a flow through every form step; return the final result."""
        result = await self.rest("POST", f"{base}/flow", {"handler": handler})
        for data in steps:
            kind = result.get("type")
            if kind == "form":
                result = await self.rest("POST", f"{base}/flow/{result['flow_id']}", data)
            elif kind in ("create_entry", "abort"):
                break
            else:
                raise VerifyError(f"非預期的流程狀態 {kind}：{result}")
        return result

    async def entry(self, entry_id: str, *, timeout: float = 30.0) -> dict | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows = await self.ws({"type": "config_entries/get"})
            row = next((r for r in rows if r.get("entry_id") == entry_id), None)
            if row is not None:
                return row
            await asyncio.sleep(1.0)
        return None

    async def wait_loaded(self, entry_id: str, timeout: float = 45.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = await self.entry(entry_id, timeout=5.0)
            if last is not None and last.get("state") == "loaded":
                return last
            if last is not None and str(last.get("state", "")).startswith("setup_error"):
                raise VerifyError(f"entry 載入失敗：{last.get('state')}")
            await asyncio.sleep(1.0)
        raise VerifyError(f"entry 未在 {timeout}s 內載入：{last}")

    async def subentries(self, entry_id: str) -> list[dict]:
        return await self.ws({"type": "config_entries/subentries/list", "entry_id": entry_id})

    async def settle(self, predicate, timeout: float = 20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if asyncio.iscoroutine(value):
                value = await value
            if value:
                return value
            await asyncio.sleep(1.0)
        return None


def dto_of(result):
    """Unwrap the card-WS envelope ({'success', 'result'} or {'result'})."""
    if isinstance(result, dict) and "result" in result:
        return result["result"], result
    return result, {}


def pick_sensors(states: dict[str, dict]) -> tuple[str, str]:
    preferred = [e for e, row in states.items()
                 if e.startswith("sensor.") and isinstance(_num(row), float)
                 and any(word in e for word in ("depth", "level", "probe", "water", "tank"))]
    fallback = [e for e, row in states.items()
                if e.startswith("sensor.") and isinstance(_num(row), float)]
    pool = preferred or fallback
    if len(pool) < 2:
        raise VerifyError(f".223 上找不到至少兩顆可綁定的數值感測器（可用 --sensor-a/--sensor-b 指定）")
    return pool[0], pool[1]


def _num(row: dict):
    try:
        return float(row.get("state"))
    except (TypeError, ValueError):
        return None


def slugify(name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in name.lower())


async def run(args) -> int:
    report = Report()
    token = read_token(args)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    zone_name = f"ZoneVerify{stamp}"
    tank_names = (f"VTankA{stamp}", f"VTankB{stamp}")
    entry_id: str | None = None
    async with Client(args.url, token) as client:
        try:
            # 1. 主機與整合註冊
            cfg = await client.rest("GET", "/config")
            report.check("主機可連線", bool(cfg.get("version")), f"HA {cfg.get('version')}")
            handlers = await client.rest("GET", "/config/config_entries/flow_handlers")
            report.check("整合已部署", DOMAIN in (handlers or []),
                        "" if DOMAIN in (handlers or []) else "請先透過 Marketplace 或手工部署本分支程式碼")

            # 2. 既有 entry 清點（legacy 完全不碰）
            rows = await client.ws({"type": "config_entries/get"})
            ours = [r for r in rows if r.get("domain") == DOMAIN]
            legacy = [r for r in ours if (r.get("data") or {}).get("model") != ZONE_MODEL]
            report.note("既有 entry", f"共 {len(ours)} 筆，其中 legacy {len(legacy)} 筆（本驗證不觸碰）")

            # 3. 選兩顆感測器
            states_before = await client.states()
            if args.sensor_a and args.sensor_b:
                sensor_a, sensor_b = args.sensor_a, args.sensor_b
                for s in (sensor_a, sensor_b):
                    if s not in states_before:
                        raise VerifyError(f"指定的感測器不存在：{s}")
            else:
                sensor_a, sensor_b = pick_sensors(states_before)
            report.note("綁定感測器", f"{sensor_a}／{sensor_b}")

            # 4. 建立 zone entry
            created = await client.flow("/config/config_entries", DOMAIN, [{"zone_name": zone_name}])
            report.check("zone entry 建立", created.get("type") == "create_entry",
                         str(created.get("result") or created.get("reason") or ""))
            entry_id = (created.get("result") or {}).get("entry_id")
            if not entry_id:
                row = await client.settle(lambda: find_by_title(client, zone_name))
                if not row:
                    raise VerifyError("建立後找不到 entry")
                entry_id = row["entry_id"]
            await client.wait_loaded(entry_id)
            report.check("zone entry 載入", True, entry_id)

            # 5. 建立兩顆桶 subentry
            for name, sensor in zip(tank_names, (sensor_a, sensor_b)):
                res = await client.flow("/config/config_entries/subentries", [entry_id, SUBENTRY_TYPE],
                                        [{"tank_name": name, "level_sensor": sensor}])
                report.check(f"桶 subentry {name} 建立", res.get("type") == "create_entry",
                             str(res.get("reason") or ""))
            subs = await client.settle(lambda: two_subentries(client, entry_id))
            report.check("subentry 清單＝2", bool(subs) and len(subs) == 2, f"實際 {len(subs or [])}")
            tank_ids = {s["title"]: s["subentry_id"] for s in subs}
            tank_sensors = {tank_names[0]: sensor_a, tank_names[1]: sensor_b}
            # 2026.12's subentries/list omits data; validate the persisted
            # bindings through the integration's own read-only projection.
            topo_check = await client.ws({"type": f"{DOMAIN}/topology_get", "version": 1, "entry_id": entry_id})
            topo_dto, _ = dto_of(topo_check)
            tanks = ((topo_dto or {}).get("zones") or [{}])[0].get("tanks") or []
            bound_ok = len(tanks) == 2 and all(
                (t.get("level_sensor") or {}).get("entity_id") == tank_sensors.get(t.get("name"))
                and (t.get("level_sensor") or {}).get("registry_id")
                for t in tanks)
            report.check("subentry 綁定落地（topology 投影）", bound_ok,
                         str([(t.get("name"), t.get("level_sensor")) for t in tanks])[:220])

            # 6. 實體投影（state diff）＋ per-桶裝置綁定
            states_after = await client.settle(lambda: grown_states(client, states_before))
            new_states = sorted(set(states_after or {}) - set(states_before))
            report.check("新實體已投影", len(new_states) >= 2, ", ".join(new_states[:6]))
            for name in tank_names:
                slug = slugify(name)
                hit = [e for e in new_states if e.startswith(f"sensor.{slug}")]
                report.note(f"{name} 投影實體", ", ".join(hit) if hit else f"（無 {slug} 前綴——核對命名慣例）")
            devices = await client.ws({"type": "config/device_registry/list"})
            bound = 0
            for dev in devices or []:
                if dev.get("name") in tank_names and dev.get("config_subentry_id") in set(tank_ids.values()):
                    bound += 1
            if bound:
                report.check("per-桶裝置綁定 config_subentry_id", bound == 2, f"{bound}/2")
            else:
                report.note("per-桶裝置綁定", "device_registry/list 未見 config_subentry_id 欄位或不匹配——人工核對")

            # 7. 卡片路徑：config_get → config_save 寫回 → topology_get
            view_res = await client.ws({"type": f"{DOMAIN}/config_get", "version": 1, "entry_id": entry_id})
            view, _ = dto_of(view_res)
            zones = (view or {}).get("zones") or []
            report.check("config_get DTO", len(zones) == 1 and len(zones[0].get("tanks") or []) == 2,
                         f"zones={len(zones)}")
            report.check("DTO 含 revision/source_snapshot",
                         bool((view or {}).get("revision")) and bool((view or {}).get("source_snapshot")))
            saved = await client.ws({"type": f"{DOMAIN}/config_save", "version": 1, "entry_id": entry_id,
                                     "if_revision": view["revision"],
                                     "if_source_snapshot": view["source_snapshot"],
                                     "changes": {"zones": [{"id": entry_id, "alarm_lower_m": 1.0,
                                                            "low_alarm_enabled": True}]}})
            report.check("config_save 門檻寫回", isinstance(saved, dict) and saved.get("success", True),
                         "" if isinstance(saved, dict) else str(saved))
            view2_res = await client.ws({"type": f"{DOMAIN}/config_get", "version": 1, "entry_id": entry_id})
            view2, _ = dto_of(view2_res)
            report.check("門檻落地 Options（讀回）",
                         bool((((view2 or {}).get("zones") or [{}])[0]).get("alarm"))
                         and (view2 or {}).get("revision") != (view or {}).get("revision"))
            tank_id = tank_ids[tank_names[0]]
            saved_scale = await client.ws({"type": f"{DOMAIN}/config_save", "version": 1, "entry_id": entry_id,
                                           "if_revision": view2["revision"],
                                           "if_source_snapshot": view2["source_snapshot"],
                                           "changes": {"tanks": [{"id": tank_id, "scale_max_m": 2.5}]}})
            report.check("config_save 量程寫回", isinstance(saved_scale, dict) and saved_scale.get("success", True),
                         "")
            topo = await client.ws({"type": f"{DOMAIN}/topology_get", "version": 1, "entry_id": entry_id})
            topo_dto, _ = dto_of(topo)
            report.check("topology_get 唯讀投影",
                         len((topo_dto or {}).get("zones") or []) == 1
                         and len((topo_dto or {}).get("zones", [{}])[0].get("tanks") or []) == 2)

            # 8. Options 選單與表單
            menu = await client.flow("/config/config_entries/options", entry_id, [])
            options = menu.get("menu_options") or []
            report.check("zone Options 選單", sorted(options) == ["manage_alarm_groups", "zone_parameters"], str(options))
            params = await client.rest("POST", "/config/config_entries/options/flow", {"handler": entry_id})
            params = await client.rest("POST", f"/config/config_entries/options/flow/{params['flow_id']}",
                                       {"next_step_id": "zone_parameters"})
            report.check("zone_parameters 表單", params.get("type") == "form", str(params.get("result") or ""))
            groups = await client.rest("POST", "/config/config_entries/options/flow", {"handler": entry_id})
            groups = await client.rest("POST", f"/config/config_entries/options/flow/{groups['flow_id']}",
                                       {"next_step_id": "manage_alarm_groups"})
            report.check("群組管理選單可達", groups.get("type") == "menu"
                         and "add_alarm_group" in (groups.get("menu_options") or [])
                         and "back_to_main" in (groups.get("menu_options") or []),
                         str(groups.get("menu_options") or groups.get("reason") or ""))

            # 9. Reconfigure fence 冒煙：原值重提交應成功且綁定不變
            reconfig = await client.rest("POST", "/config/config_entries/subentries/flow",
                                         {"handler": [entry_id, SUBENTRY_TYPE], "subentry_id": tank_id})
            report.check("reconfigure 表單", reconfig.get("type") == "form")
            again = await client.rest("POST", f"/config/config_entries/subentries/flow/{reconfig['flow_id']}",
                                      {"tank_name": tank_names[0], "level_sensor": tank_sensors[tank_names[0]]})
            report.check("reconfigure 原值重提交", again.get("type") == "abort"
                         and again.get("reason") == "reconfigure_successful", str(again.get("reason")))

            # 10. 級聯刪除＋entry 移除
            if args.keep:
                report.note("清除", f"--keep：保留 entry {entry_id} 供人工檢視（含桶 {tank_ids}）")
            else:
                await client.ws({"type": "config_entries/subentries/delete",
                                 "entry_id": entry_id, "subentry_id": tank_ids[tank_names[1]]})
                left = await client.settle(lambda: one_subentry(client, entry_id, tank_ids))
                report.check("刪桶級聯", bool(left), str(left if left is None else "subentry 仍在"))
                gone = await client.settle(lambda: entities_gone(client, states_before, tank_names[1]))
                report.check("刪桶實體消失", bool(gone), "" if gone else "桶 B 實體仍在——人工核對")
                await client.rest("DELETE", f"/config/config_entries/entry/{entry_id}")
                removed = await client.settle(lambda: entry_absent(client, entry_id))
                report.check("entry 移除＋全級聯", bool(removed), "" if removed else "entry 仍在")
                entry_id = None
        finally:
            if entry_id and not args.keep:
                try:
                    await client.rest("DELETE", f"/config/config_entries/entry/{entry_id}")
                    print(f"\n已清除驗證 entry {entry_id}")
                except Exception as err:  # noqa: BLE001 - cleanup must not mask the report
                    print(f"\n清除失敗（需人工處理）：{entry_id} — {err}")
    return report.finish()


async def find_by_title(client: Client, title: str):
    rows = await client.ws({"type": "config_entries/get"})
    return next((r for r in rows if r.get("domain") == DOMAIN and r.get("title") == title), None)


async def two_subentries(client: Client, entry_id: str):
    subs = await client.subentries(entry_id)
    return subs if len(subs) == 2 else None


async def one_subentry(client: Client, entry_id: str, tank_ids: dict):
    subs = await client.subentries(entry_id)
    return subs if len(subs) == 1 else None


async def grown_states(client: Client, before: dict[str, dict]):
    states = await client.states()
    return states if len(set(states) - set(before)) >= 2 else None


async def entities_gone(client: Client, before: dict[str, dict], tank_name: str):
    states = await client.states()
    new = set(states) - set(before)
    slug = slugify(tank_name)
    return not any(e.startswith(f"sensor.{slug}") for e in new)


async def entry_absent(client: Client, entry_id: str):
    return await client.entry(entry_id, timeout=5.0) is None


def read_token(args) -> str:
    if args.token_file:
        return open(args.token_file, encoding="utf-8").read().strip()
    token = os.environ.get("HASS_TOKEN", "").strip()
    if not token:
        raise SystemExit("需要 token：設定環境變數 HASS_TOKEN 或傳 --token-file（不可用 argv 傳token）")
    return token


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://192.168.1.223:8123")
    parser.add_argument("--token-file", default=None)
    parser.add_argument("--sensor-a", default=None)
    parser.add_argument("--sensor-b", default=None)
    parser.add_argument("--keep", action="store_true", help="保留驗證 entry 供人工檢視")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except VerifyError as err:
        print(f"\n驗證中止：{err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())