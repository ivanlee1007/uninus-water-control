# 告警通知｜HA 自動化範本

本整合提供告警**狀態**實體，依設計不自行發送通知（「不發送額外通知」原則）。
正式通知由 HA 自動化完成：狀態實體觸發 → notify 服務送達 → logbook 留下送達紀錄。
**binary_sensor 預覽不等於通知已送達**——自動化執行紀錄（追蹤／logbook）才是。

以下範本直接使用 .223 測試機（v0.20.0）的真實實體 ID；其他安裝的 ID 會隨區桶命名而異，
到「設定 → 裝置與服務 → UNiNUS Water Control」查實際 ID 替換即可。

## 告警實體清單

| 實體（.223 東區範例） | 意義 | 用途 |
|---|---|---|
| `binary_sensor.dong_qu_bu_shui_gao_jing_any_tank_alarming` | 區內有桶告警（zone 聚合） | **建議起點**：一區一條，避免逐桶洗版 |
| `sensor.dong_qu_bu_shui_gao_jing_tanks_alarming` | 告警中桶數 | 通知內文 |
| `sensor.dong_qu_bu_shui_gao_jing_tanks_refilling` | 補水中桶數 | 通知內文 |
| `sensor.dong_qu_bu_shui_gao_jing_sources_unavailable` | 來源失效桶數 | 通知內文 |
| `sensor.dong_qu_bu_shui_gao_jing_tank_count` | 水桶數 | 通知內文 |
| `binary_sensor.dong_1tong_low_level_alarm_preview`／`high_level_alarm_preview` | 單桶低／高液位告警（設告警門檻後才延遲建立、解除告警即銷毀） | 單桶精準通知 |
| `binary_sensor.dong_1tong_fault` | 故障（引擎故障態或液位來源失效；未 arm 也回報） | 故障通知 |
| `sensor.dong_1tong_refill_threshold_preview` | 補水門檻預覽（between_thresholds／stop_threshold 等） | 進場參考，不作為通知觸發 |

注意：儀表板上其他整合的同名前綴實體（如 DO／EC／pH／溫度告警）不屬本整合，別接錯。

## 範本 1：zone 聚合告警＋恢復（建議）

設定 → 自動化與場景 → 新增自動化 → 右上 ⋮ →「以 YAML 編輯」，貼入後儲存。

注意（2026.12 實測）：`notification_id` 欄位已不被接受，範本未使用。單桶告警實體（`*_preview`）是延遲建立：設了告警門檻才出現、解除告警即銷毀，引用它們的自動化在實體建立後會自動開始作用。若安裝裡有名稱相近的 `*_low_level_alarm`（無 `_preview` 後綴）實體，可能屬於其他整合（例如養液槽整合的槽位告警——名稱可能撞名），引用前務必確認它反映的是本整合的告警狀態。

```yaml
alias: 補水控制—東區告警通知
description: 區內任一桶告警時通知；告警解除時通知恢復
mode: single
triggers:
  - trigger: state
    entity_id: binary_sensor.dong_qu_bu_shui_gao_jing_any_tank_alarming
    to: "on"
    id: alarm
    # for: "00:00:30"   # 可選：30 秒節流，濾除門檻邊緣的瞬間抖動
  - trigger: state
    entity_id: binary_sensor.dong_qu_bu_shui_gao_jing_any_tank_alarming
    to: "off"
    id: recovered
actions:
  - choose:
      - conditions:
          condition: template
          value_template: "{{ trigger.id == 'alarm' }}"
        sequence:
          - action: notify.persistent_notification  # 換成你的通道，見下方對照表
            data:
              title: "⚠️ 東區補水告警"
              message: >-
                告警中 {{ states('sensor.dong_qu_bu_shui_gao_jing_tanks_alarming') }}／{{ states('sensor.dong_qu_bu_shui_gao_jing_tank_count') }} 桶；
                補水中 {{ states('sensor.dong_qu_bu_shui_gao_jing_tanks_refilling') }} 桶；
                來源失效 {{ states('sensor.dong_qu_bu_shui_gao_jing_sources_unavailable') }} 桶。
      - conditions:
          condition: template
          value_template: "{{ trigger.id == 'recovered' }}"
        sequence:
          - action: notify.persistent_notification
            data:
              title: "✅ 東區補水告警解除"
              message: "區內水桶液位已回到門檻內。"
```

西區複製一份，替換兩個 `dong_qu` 區段 ID 與標題即可。

## 範本 2：單桶故障通知

```yaml
alias: 補水控制—東1桶故障通知
mode: single
triggers:
  - trigger: state
    entity_id: binary_sensor.dong_1tong_fault
    to: "on"
    id: fault
actions:
  - conditions:
      condition: template
      value_template: "{{ trigger.id == 'fault' }}"
    action:
      - action: notify.persistent_notification
        data:
          title: "🔧 東1桶故障"
          message: "引擎故障態或液位來源失效；請至整合頁面核對狀態。"
```

故障實體未 arm 時也回報——來源失效（感測器失聯）會被通知，不依賴自動模式。

## 重複抑制語意

- `mode: single`＋state trigger＝**邊緣觸發**：enters on 送一次、stay on 不重送、off 送恢復——這就是基本的重複抑制。
- 需要「告警持續時每 N 分鐘重提醒」：另加 `trigger: time_pattern`＋條件 `{{ is_state('binary_sensor.…_any_tank_alarming', 'on') }}`。
- 節流（`for:`）放在 alarm trigger 上；注意若告警在節流時間內解除，恢復通知仍會送（可接受——恢復通知多送一次無害）。

## 通知通道對照

| 通道 | action 值 | 說明 |
|---|---|---|
| 永久通知（內建） | `notify.persistent_notification` |  一律可用；HA 右上角鈴鐺——先用它驗證範本 |
| HA  Companion App 推播 | `notify.mobile_app_<你的裝置>` | 最常用；服務名在開發工具→服務可查看 |
| 其他（LINE／email／Telegram…） | 各整合的 notify 服務名 | 同一 action 介面，替換服務名與 data 欄位 |

## 送達確認

1. 先用 `notify.persistent_notification` 驗證觸發與內文。
2. 換成正式通道後，以該通道的送達紀錄（App 推播、logbook 的 automation 執行）為準。
3. 自動化「追蹤」分頁（開發工具 → 自動化 → 追蹤）可看每次觸發的完整求值——這是送達鏈路的正式證據，binary_sensor 狀態不是。