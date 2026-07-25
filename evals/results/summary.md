# Phase B 基線評測結果彙整

> 基線 v1 只量 preview 參數搜尋迴圈（Phase 1），不含 Phase 2 全片轉碼。
> fallback N > 0 的列代表該次基線混入了預設參數（CRF 23，AI 回應解析失敗時的 fallback），**該列基線作廢**，僅供除錯參考，不可作為 model swap 比較基準。

| Model | 日期 | 未達標比例 | 早退壓縮率 min/median/max | Fallback N/M | 耗時(s) | 基線狀態 |
|---|---|---|---|---|---|---|
| openrouter/anthropic/claude-sonnet-5 | 2026-07-25 16:32:19 | 0.0% | 0.0% / 28.9% / 53.2% | 0/6 | 149 | 有效 |
| lm_studio/ornith-1.0-35b | 2026-07-25 17:21:21 | 0.0% | 0.0% / 14.4% / 47.4% | 0/6 | 2902 | 有效 |
