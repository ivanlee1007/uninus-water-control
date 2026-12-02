# Commissioning automatic refill

繁體中文入口：**設定 → 裝置與服務 → UNiNUS Water Control → 設定 → 確認自動補水的獨立關斷保護**。此選項只會在有符合資格的水箱時提供；不應為了讓不合格的測試開關可用而勾選。操作規則見[最終設計規格](FINAL-DESIGN.md)。

In Home Assistant, open **Settings → Devices & services → Uninus Water Control → Configure → Commission automatic refill cutoff**. Choose the tank and check the displayed refill switch before confirming. Verify that the switch controls only that tank and that the device itself stops refill independently of Home Assistant and the network. This is a record of your verification, not a hardware test. Save during a safe maintenance window: configuration reloads, and a previously selected automatic mode can resume under the existing restart rules.

Repeat for each tank that needs automatic refill. The existing valid, commissioned manual refill role is equivalent proof for its tank; the one-tank limit on native manual roles is unchanged. Automatic cutoff commissioning does not create native manual buttons, select Automatic mode, or replace the ordinary source, policy, runtime and OFF-feedback guards. The daily mode toggle does not ask for proof. The acknowledgement survives Manual/Automatic switches and restarts; it follows a rename of the same registered switch, not a replacement or changed provider provenance. Rebinding the refill switch removes commissioning even if you subsequently switch back to the original binding.

## Upgrading from per-selection confirmations

A previously selected Automatic mode with valid cutoff proof is still honored under the existing restart rules. An older confirmation recorded only with that selection is not independent commissioning: it is removed when that tank is switched to Manual. For tanks that do not already have a matching commissioned manual refill role, record the cutoff in Configure before the next planned mode change if you want to re-arm using the daily toggle. If already switched to Manual, complete commissioning before re-arming. Older clients can still explicitly submit `cutoff_confirmed: true` with `uninus_water_control/auto/set`; that remains proof for the specific automatic selection, not a native commissioning record.

Do not downgrade in place after recording this proof in an enrolled topology. Older versions may reject the newer owned topology fields. Use the matching pre-upgrade Home Assistant backup and the topology recovery procedure instead.
