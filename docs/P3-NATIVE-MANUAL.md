# P3｜受保護的手動補水與警報

尚未確認的綁定只供監測。每桶在「設定 → 水位清單管理 → 編輯水箱」或「設定 → 自動補水與保護 → 確認補水的獨立關斷保護」完成確認後，綁定有效且獨用的補水開關與液位來源即具有受保護的手動補水，不需另外勾選啟用，也無單桶或區域數量限制。開始前仍須具備 m、cm 或 mm 的有效水位及 OFF 回報。卡片的告警只顯示輸出狀態；原生手動警報則維持個別選配；它有自己的獨立關斷確認，不會開放補水。實機共用水泵的並行限制需由現場另行配置，本整合不將不同繼電器一律互鎖。

補水的 HA 運轉上限可設為 1–1800 秒（最多 30 分鐘），警報維持 1–300 秒，兩者預設均為 60 秒。計時自 HA 接受開始操作時起算，達上限時 HA 嘗試停止。這不是裝置計時器，不能涵蓋 HA 當機、網路中斷、錯誤裝置對應或實體卡死。實機使用前須獨立驗證裝置可安全關斷、實體對應正確且無其他控制器會操作這個輸出；表單勾選只表示操作者確認，不會驗證硬體。沒有這些證據請勿啟用；P3 沒有無人補水、門檻控制或遠端實機驗收。測試沒有連線至 Jingan。

自動補水若重用已啟用的同一補水控制角色，也會使用該角色的 HA 運轉上限。未重用手動角色的純自動補水仍使用 60 秒，不會因最高可設定值提高而延長。

若已儲存新版輸出身分憑證或多桶手動設定，不要直接換回舊版；舊版不認得這些欄位。若已儲存超過 300 秒的補水設定，也不要換回仍採用 300 秒上限的舊版。舊版會拒絕讀取包含該設定的已移轉拓撲，不能使用原設定啟動控制；未移轉的舊式設定也不會啟用這個超出舊上限的手動補水角色。若需降版，先安全關斷並維持獨立保護，再依[拓撲備份與復原程序](TOPOLOGY-MIGRATION-ZH-HANT.md)使用與目標版本相容的完整備份。

## 操作

- 使用整合提供的「開始／停止／清除故障」原生按鈕，不要把卡片連到原始開關。有效的 HA 使用者還需具有對該按鈕的控制權，系統來源沒有手動按鈕權限。
- HA 回報、等待中的服務呼叫、要求的狀態相互獨立。收到服務回應不代表接點位置或實際出水。停止後若尚無新的 OFF 回報，不顯示已關閉。
- 停止不等待開始呼叫完成；開始呼叫遲到完成時，HA 會再次要求 OFF。無法確認停止時，整合只會對原來的已登錄擁有者嘗試 OFF，不會切換到接手舊實體 ID 的開關。
- 有故障時先安全關閉輸出並釐清原因。確認可辨識的輸出回報 OFF、沒有待處理指令且相關來源正常後，才能清除故障。新身分的 OFF 不代表舊輸出已關閉。若整合啟動時就找不到原先驗證的輸出身分，請先在現場實體隔離原輸出並確認已無法通電，再於原生設定使用獨立的「原輸出已隔離」確認；另須核對新輸出的獨立關斷保護，且新輸出必須回報 OFF。若仍有待處理命令或自動控制持有原輸出，不能用這項確認解除。其他水箱的純改名不會重載控制器或移除原輸出的安全追蹤。
- 編輯前停止輸出並等待回報。相同綁定會保留已儲存的保護確認與上限；換綁需獨立查驗新設備，不確認的補水綁定僅供監測。要撤銷手動補水，請在安全停止後移除補水開關綁定；這也會移除該桶的補水輸出。新增確認前，新輸出須先安全關閉並回報 OFF。變更區域與水箱設定前，請把已選用實體自動輸出的水箱切回手動，避免整合重載恢復自動運轉。重新載入或啟動不會回放 ON；運轉與故障清除不是持久化的運轉指令。啟動可針對已啟用且尚未觀察為 OFF 的原身分嘗試安全停止。
- 若重新載入時仍有未確認的指令，HA 可能無法卸載整合。此時會顯示「請重新啟動 Home Assistant 以恢復控制」；停止仍可用，開始與清除故障不會解除封鎖。先確認裝置已安全關閉，再重新啟動 HA。

## Native entity contract (v1)

Discover native entities by `attributes.uninus_water_manual`, not their localized or renameable entity ID. Use `tank_id` to match the existing `uninus_water_dashboard.tank.id`. There are no control entities for uncommissioned roles.

| Field | Values |
| --- | --- |
| `version` | `1` |
| `tank_id` | Immutable inventory tank ID |
| `role` | `refill` or `alarm` |
| `action` | `start`, `stop`, `reset` on `button`; `status` on `sensor` |

Status also carries `phase` (`idle`, `starting`, `running`, `stopping`, `fault`, `unknown`), `requested` (`on`, `off`), `actual` (`on`, `off`, `unknown`; HA feedback only), `pending_on`, `pending_off`, `fault` (nullable stable code), `max_runtime_seconds`, and `can_start`. Buttons accept only native `button.press` with an entity ID. No custom service accepts a switch or arbitrary operation. A consumer should not use a press timestamp as feedback, allow start without `can_start`, or disable stop merely because ON is pending.
