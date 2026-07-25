# 實作 Checklist — Agent 重構

配套文件：[`2026-07-25-agent-refactor-plan.md`](./2026-07-25-agent-refactor-plan.md)（決議見其附錄）、[`../adr/0001-provider-config.md`](../adr/0001-provider-config.md)、`../../CONTEXT.md`

- **最後盤點**：2026-07-25
- **圖示**：`[x]` 完成並已驗證 ・ `[~]` 進行中／部分 ・ `[ ]` 未開始 ・ `[-]` 依閘門判定跳過 ・ `[?]` 需人工確認
- **規則**：每個實作項目都必須有可執行或可觀察的驗證。驗證未過即視為未完成，不得推進下一階段。

## 全域驗收（每個 commit 前）

```bash
uv run pytest tests/ -q                              # 全綠
uv run ruff check main.py cli/ tools/ tests/         # All checks passed
uv run black --check main.py cli/ tools/ tests/      # ⚠️ black 目前未安裝，見 X-2
uv run main.py --version                             # 版本可讀（pyproject 為單一真實來源）
```

---

## 進度總覽

| 階段 | 內容 | 狀態 |
|---|---|---|
| **A0** | 純 provider swap（LiteLLM + 上錨模型，忠實移植） | `[x]` 已完工 |
| **B** | golden set 基線 | `[ ]` 下一步 |
| **A 其餘** | 雙目標、移除靜默 fallback、system prompt 分離、設定系統完整化 | `[ ]` |
| **F** | Constrain / Verify / Correct | `[ ]` |
| **閘門** | 用 B 數據決定是否 Agent 化 | `[ ]` |
| **C / E / D** | 工具化 → status bar → verifier-driven loop | `[-]` 待閘門 |
| **X** | 文件／ADR／工具鏈同步 | `[~]` |

---

## Phase A0 — 純 provider swap（已完工）

紀律：忠實移植，唯一例外是 fallback 計數。範圍界線見 `cli/provider_config.py` docstring。

- [x] **A0-1 characterization 測試先寫**（改碼之前）
  - 驗證：`git log --format="%h %s" | grep -n .` → `a10e0b2 test(analyzer)` 早於 `283d384 refactor(analyzer)!`，順序正確
  - 驗證：`tests/test_ai_analyzer.py:390-406` 為 `assert prompt == PROMPT_*` 全字串比對，非片段 `in` → byte-level 保證成立
  - 驗證：`grep -c "assert.*== PROMPT" tests/test_ai_analyzer.py` ≥ 5（basic / vmaf / extra / vmaf+extra / vmaf 缺 key）
- [x] **A0-2 傳輸層移植至 LiteLLM**（`tools/ai_analyzer.py`）
  - 驗證：`uv run pytest tests/test_ai_analyzer.py -q` 全綠且 snapshot 未修改（`git diff a10e0b2..HEAD -- tests/test_ai_analyzer.py` 不含 PROMPT_* 常數變更）
  - 驗證：`analyze_video` 不再 import copilot；`uv run python -c "import copilot"` → ModuleNotFoundError
- [x] **A0-3 fallback 觸發計數**（紀律唯一例外）
  - 驗證：`get_fallback_count()` / `reset_fallback_count()` 存在；`tests/test_ai_analyzer.py::TestFallbackCount` 全綠
- [x] **A0-4 最小設定讀取**（`cli/provider_config.py`）
  - 驗證：只讀 home 層 + `--config` 顯式檔；`_PROVIDER_NORMALIZATION` 含 `ollama`→`ollama_chat`
  - 驗證：缺 provider/model 時 `resolve_llm` 拋 ValueError → `parser.error`（快速失敗）
- [x] **A0-5 專案層設定提示**
  - 驗證：`./hba.yaml` 存在時印「A0 階段不讀專案層設定」（`provider_config.py:67-68`）
- [x] **A0-6 兩條 CLI 路徑都接上 provider 解析**
  - 驗證：`grep -n "_resolve_provider" main.py` → 475（`_run_main`）與 666（`_legacy_main`）皆有呼叫，`args.api_base` 不會未定義
- [x] **A0-7 Copilot 殘留清理**（提前執行，原屬決議 9）
  - 驗證：`test_copilot.py` 不存在；`grep -rn copilot requirements.txt pyproject.toml apm.yml` 無輸出

### A0 出場確認（進 B 之前必須全過）

- [x] `uv run pytest tests/ -q` → 94 passed
- [x] `uv run ruff check main.py cli/ tools/ tests/` → All checks passed
- [ ] **實際跑通一次 end-to-end**：上錨模型（OpenRouter `anthropic/claude-sonnet-4.5`）對一支短片 `--preview --vmaf --yes`，確認 LiteLLM 呼叫、參數解析、VMAF 全鏈路可用
  - 驗證：完成後 `get_fallback_count()` 為 0；輸出的 CRF/preset 落在合法範圍
- [ ] **記錄「byte-level 未變」的保證邊界**（見 X-1）—— 只涵蓋 prompt 字串與解析行為，不涵蓋請求層語意（timeout / streaming / session-per-call vs 單次 completion）

---

## Phase B — golden set 基線

- [ ] **B-1 `evals/golden_set.yaml`**：5–10 支公開片源（動畫／實拍／高動態／低位元率／已壓過）
  - 每片必要欄位：`url`、`sha256`、`duration`、`resolution`、`codec`、`licence`
  - 驗證：欄位齊備，無 `sha256: TODO` 之類佔位值
- [ ] **B-2 `evals/run_baseline.py`**：一條指令重跑
  - 驗證：`uv run evals/run_baseline.py` 可從零（無本地影片）完成抓取 → 跑批 → 產出結果
  - 驗證：抓取後**驗 checksum，不符即中止**（刻意改壞一個 sha256 測一次，必須中止而非續跑）
- [ ] **B-3 兩個計數進報告**
  - `fallback 命中 N/M`（`get_fallback_count()`，每支片之間 `reset_fallback_count()`）
  - `API 失敗 K/M`（`litellm.completion` 拋錯 → `main.py:107-111` 的 `return {}` 路徑）
  - 驗證：兩者分別統計，不可混為一個數字
  - 驗證：**N > 0 → 該次基線標記作廢**（報告需明確印出作廢字樣，不能只印數字）
- [ ] **B-4 每支片記錄**：參數 → VMAF → 檔案大小 → 壓縮率 → 耗時 → 迭代次數
  - 驗證：`evals/results/` 下產出可 diff 的檔案（JSON 或 CSV），且 `evals/videos/` 已被 `.gitignore`
- [ ] **B-5 兩個決策數字**（閘門與門檻校準用）
  - `跑滿上限仍未達標的比例`（決定是否 Agent 化，§8 閘門）
  - `早退時的壓縮率分布`（校準決議 7 的壓縮目標預設值，見 A-1）
  - 驗證：兩個數字出現在報告摘要，不需人工從原始資料推算
- [ ] **B-6 基線凍結**：`evals/results/baseline-A0-<date>.json` 進 git 並在 commit message 註明上錨模型字串
  - 驗證：`git log --format=%B -1` 含完整 model 字串（例：`openrouter/anthropic/claude-sonnet-4.5`）

---

## Phase A 其餘

每項改完都要用 B 重測並與凍結基線比較。

- [ ] **A-1 雙目標達標與三層選擇**（決議 7，取代 §4.3.1 的單目標）
  - 達標 = `VMAF ≥ 品質目標 AND 壓縮率 ≥ 壓縮目標`（皆設定項），**早退亦用此判定**
  - 選擇規則：①雙達標→早退採用 ②迴圈耗盡、有 VMAF 達標但壓縮不足→其中選檔案最小並標記「壓縮未達標」 ③全部 VMAF 未達標→選 VMAF 最高並標記「品質未達標」
  - 驗證（單元）：三條分支各一個測試；另加「第 1 輪雙達標」與「第 1 輪 VMAF 達標但壓縮不足→不早退」兩例
  - 驗證（回歸）：對 B 基線重跑，確認**平均壓縮率上升**且 VMAF 未跌破品質目標
  - ⚠️ **壓縮目標的預設值由 B-5 的分布反推**，設太高會導致幾乎不早退、每支片跑滿上限（時間 ×3）
- [ ] **A-2 「壓縮目標疑似不可達」偵測**
  - 連續 N 支片皆因「壓縮不足」耗盡迴圈 → 印提示建議調整目標
  - 驗證：以刻意過高的壓縮目標跑 3 支片，必須出現提示
- [ ] **A-3 移除靜默 fallback**（§1.2 缺陷 2）
  - `_parse_ai_response` 改為拋出可分類錯誤，不再回傳 CRF 23 預設值
  - 驗證：`TestFallbackCount` 改寫為「拋出對應例外」；呼叫端有明確的偵測與終止路徑
  - 驗證：`grep -n "recommended_crf.*23" tools/ai_analyzer.py` 無輸出
- [ ] **A-4 選最佳而非選最後**（§1.2 缺陷 1）
  - 移除 `main.py:357-359` 的「取最後一輪」，改由程式依 A-1 規則選
  - 驗證：構造「第 2 輪比第 1 輪差」的測試，最終採用第 1 輪
- [ ] **A-5 system prompt 分離**（§2 約束 4）
  - 不變部分（角色、規則、輸出 schema）→ system；影片資訊與 VMAF 反饋 → 尾端 user
  - 驗證：characterization snapshot **必須更新**（這是刻意的行為變更），並在 commit message 說明；更新後對 B 重測不退步
- [ ] **A-6 解碼層約束**（§2 約束 2）
  - 後端原生 `response_format` + JSON Schema
  - 驗證：**啟動期以一個小 schema 實測一次**，不可只信 `supports_response_schema()` 查表
  - 驗證：對本地 provider（LM Studio / Ollama）與 OpenRouter 各測一次；不支援時的降級路徑明確
- [ ] **A-7 設定系統完整化**（決議 1）
  - 分層合併：CLI > `--config` > `./hba.yaml` > `~/.config/hba/config.yaml` > 內建預設，逐 key 淺合併
  - `env:` 注入**僅 home 層與 `--config` 顯式檔生效**；專案層出現 `env:` → 印警告並忽略
  - 專案層 `api_base` + home 層 key → 印明顯警告
  - 驗證：合併順序的單元測試（每一層各覆蓋一次）
  - 驗證：**安全測試**——建立含 `env: {OPENROUTER_API_BASE: ...}` 的專案層 `./hba.yaml`，確認被忽略且印警告
  - 驗證：`.gitignore` 涵蓋 `hba.yaml`
- [ ] **A-8 啟動期驗證與引導**（決議 2、3）
  - `lm_studio` 缺 `api_base` 即報錯；`openrouter` 缺 key 即報錯；未知 provider 印「已跳過啟動期驗證」
  - 無任何設定 → 快速失敗 + 印雲端/本地兩種範例
  - **廢除預設模型**：清掉 `tools/ai_analyzer.py:26` 與 `main.py:53`、`main.py:250` 的 `"gpt5-mini"` / `"gpt-5-mini"`
  - 驗證：`grep -rn "gpt-\?5-mini" main.py tools/ cli/` 無輸出
  - 驗證：各報錯情境一個測試，且錯誤訊息在邊界產生（非從 LiteLLM 深處拋出）
- [ ] **A-9 `--provider` flag**（決議 4）
  - 新增 `cli/flags/provider.py`；`--model` 只覆寫 model 部分；`api_base` / key 不進 CLI
  - 驗證：`tests/test_cli_flags.py` 新增案例；`--help` 不出現 api_base / key 相關選項
  - 驗證：`--provider openrouter --model anthropic/claude-sonnet-4.5` 組出 `openrouter/anthropic/claude-sonnet-4.5`（含 vendor 前綴的 model 值必須正確處理）
- [ ] **A-10 門檻抽成設定項**（決議 5）
  - VMAF 品質目標、壓縮目標、迭代上限、未達標比例判準、`abs(delta)` 相關值全部進設定
  - 驗證：`grep -n "VMAF_GOOD_THRESHOLD\|< 5\|>= 85" main.py` 無硬編碼殘留

---

## Phase F — Constrain / Verify / Correct

- [ ] **F-1 重複呼叫指紋**：hash「工具名 + 參數」，同指紋復現視為 no-progress
  - 驗證：構造連續兩輪相同 crf/preset 的情境，必須被偵測並中止或改變策略
- [ ] **F-2 連續失敗斷路器**：每條恢復路徑各自計數並有上限
  - 驗證：注入連續失敗，確認在上限處停止而非無限重試
  - 驗證：門檻值為設定項（延續 A-10），且預設值有依據可寫在註解
- [ ] **F-3 錯誤路徑禁止 LLM 副作用**（避免 death spiral）
  - 驗證：解析失敗路徑上無任何 `litellm.completion` 呼叫（`grep` + 測試雙重確認）
  - 驗證：有遞迴深度計數
- [ ] **F-4 全域上限**：最大輪數、時間預算、磁碟預算、超門檻升級給人
  - 驗證：超時／超預算各一個測試
- [ ] **F-5 Phase 2 之後的修正路徑**（§1.2 缺陷 3 / false success）
  - 全片 VMAF 低於門檻時有明確下一步，不只 `print`
  - 驗證：構造「preview 達標、全片未達標」情境，確認走進修正路徑
- [ ] **F-6 各工具錯誤可指導恢復**
  - ffprobe / ffmpeg / VMAF 失敗時回傳結構化錯誤，ffmpeg stderr 不吞掉
  - 驗證：每個工具一個失敗案例測試，錯誤訊息含可行動資訊

---

## 閘門決策（B 數據）

- [ ] **G-1 讀 B-5 的「跑滿上限仍未達標比例」**
  - `< ~10%` → 停在 workflow，`C / E / D` 標記 `[-]`，在本檔記錄決策與數字
  - 顯著偏高 → 續做 C → E → D
  - 驗證：決策與依據的數字寫入本檔，並在 plan 附錄補一條決議

---

## Phase C / E / D（條件執行，順序不可換）

- [-] **C 工具化**：mediainfo ~~不採用~~（決議 8，維持 ffprobe）；`ffprobe` / `ffmpeg 預覽` / `calculate_vmaf` / `diagnose_vmaf_params` 各成帶 JSON Schema 的工具
  - 驗證：每個工具附 1–5 個真實呼叫範例；`diagnose_vmaf_params` 由 `print` 改為模型可見的回傳值
- [-] **E status bar**（**必須早於 D**）
  - 讀數：輪次、已用/預算時間、每輪 crf/preset/VMAF/檔案大小、趨勢差值、當前最佳
  - **操作策略與讀數成對**（只給讀數幾乎無效）：最後一輪如何收手、收益遞減時換哪個維度、判定素材上限的條件
  - 由**程式／regex 維護**，注入 trajectory **尾端**
  - 驗證：`grep` 確認 status bar 內容不經 LLM 生成
  - 驗證：讀數與策略成對出現的測試（缺策略即視為未完成）
- [-] **D verifier-driven loop**
  - 移交三個決策給模型：是否再跑一輪 / 動哪個維度 / 是否放棄並回報無法達標
  - 移除 `abs(delta) < 5` 硬編碼
  - 程式保留：最大輪數、時間預算、否決權
  - 驗證：停止條件三態（任務完成 / 達上限 / 不可恢復錯誤）各一個測試
  - 驗證：對 B 基線重測，未達標比例下降且無新增的無限迴圈

---

## X. 文件／ADR／工具鏈同步

- [ ] **X-1 A0 保證邊界寫入 plan 附錄 A**：byte-level 只涵蓋 prompt 字串與解析行為，不涵蓋請求層語意
- [ ] **X-2 `black` 未安裝**：`uv run black --check` 目前 `Failed to spawn`
  - 二選一：加入 dev 依賴，或從 `CLAUDE.md` 移除該指令
  - 驗證：`CLAUDE.md` 列出的每一條指令都能實際執行
- [ ] **X-3 `pyproject.toml` 的 `tool.uv.dev-dependencies` 已棄用** → 改 `dependency-groups.dev`
  - 驗證：`uv run pytest` 不再出現 deprecation warning
- [ ] **X-4 ADR-0001 L3 摘要段補限制**：`env:` 注入需註明「僅 home 層與 `--config` 顯式檔，見 Consequences」
  - 驗證：只讀摘要段不會得出錯誤結論
- [ ] **X-5 `CONTEXT.md` 術語與本檔一致**（provider / model / 上錨模型 / 達標 / 候選）
- [ ] **X-6 未追蹤的工作區變更**：`git status` 目前有 4 個未 staged 的刪除（`.agents/skills/handoff/SKILL.md`、`.claude/skills/handoff/SKILL.md`、`.gemini/settings.json`、`skills-lock.json`）
  - 與本計畫無關，開工前先處置，避免混入後續 commit
- [ ] **X-7 每階段結束更新本檔狀態**，並在 `docs/handoffs/` 留一份交接（`docs/handoffs/` 歷史檔不動）

---

## 已知風險登記（已決策，不重開）

| 風險 | 決策 |
|---|---|
| 專案層 `api_base` + home 層 key → 僅印警告，警告可被忽略 | 接受；若要更硬可改為拒絕執行 + 顯式 flag 放行 |
| 基線錨定「新 harness + 上錨模型」，非重構前 Copilot 行為 | 接受；「有沒有比以前差」永久不可答，基線只回答「有沒有比 A0 差」 |
| A0 已提前完成決議 9 的部分清理，最小性略被打破 | 接受；清理為 additive-safe 且 `test_copilot.py` 必然要刪 |
| mediainfo 不採用 | 維持 ffprobe，避免新增外部依賴 |
