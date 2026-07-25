# Phase B 評測基建

對應 `docs/plans/2026-07-25-agent-refactor-plan.md`（附錄 A/B、§5 Phase B）與
`CONTEXT.md` 的詞彙定義（基線、上錨模型、候選、達標、最佳結果、Golden Set）。

## 1. Golden Set 是什麼

`golden_set.yaml` 是一份固定的公開測試影片清單（6 支），涵蓋五類代表性素材，每類至少一支：

| 類別 | 影片 | 時長 | 說明 |
|---|---|---|---|
| 動畫 | `animation-caminandes-llama-drama` | 90s | Blender Foundation 開放動畫短片 |
| 實拍 | `live-action-greenland-aerial` | 64s | 真實空拍實景素材 |
| 高動態 | `high-motion-drone-reel-2018` | 103s | 真實空拍剪輯，快速運鏡/切換 |
| 高動態 | `high-motion-jellyfish-1080p-10s` | 10s | 業界慣用合成高動態測試片 |
| 低位元率 | `low-bitrate-bbb-1080p-10s` | 10s | 1080p 但限制在 1MB/10s 的極低位元率切片 |
| 已壓過（重編碼） | `recompressed-sintel-trailer-480p` | 52s | 官方釋出的低位元率重編碼版本 |

6 支中 3 支時長 ≥ 60 秒，滿足「preview 多段採樣需要 ≥60 秒較有意義」的取樣要求。
下載總量約 212 MB（1GB 預算內）。

**每一筆的 `sha256`/`size_bytes` 都是實際下載檔案後以 `shasum -a 256` 與 `stat` 實算，
`duration_s`/`resolution`/`codec`/`bit_rate_kbps` 都是以 `ffprobe -show_format -show_streams`
對下載檔案實測**，不是憑記憶或文件填寫的。逐筆授權資訊見 `golden_set.yaml` 的 `licence` 欄位
（皆為 CC-BY / CC BY-SA 授權的公開素材，或業界慣用且免費散布的測試片，來源頁已附在欄位內）。

## 2. 怎麼跑

```bash
# 1. 下載 golden set 中缺少的影片，並驗證 checksum（不符即刪檔並中止）
uv run evals/run_baseline.py --fetch

# 2. 設定 provider（同 main.py 的機制，見 ~/.config/hba/config.yaml 或 --config）
#    以及 API key（放環境變數，不進設定檔）
export OPENROUTER_API_KEY=sk-or-v1-...

# 3. 跑基線（對全部 6 支影片執行 Phase 1 式參數搜尋迴圈）
uv run evals/run_baseline.py

# 常用參數：
uv run evals/run_baseline.py --limit 1                    # 煙霧測試：只跑第一支
uv run evals/run_baseline.py --videos id1,id2              # 只跑指定影片
uv run evals/run_baseline.py --auto-loop 3                 # 每支影片最多跑 3 輪（預設 2）
uv run evals/run_baseline.py --model openrouter/anthropic/claude-sonnet-4.5   # 覆寫設定檔的 model
uv run evals/run_baseline.py --config path/to/custom.yaml  # 使用自訂設定檔
uv run evals/run_baseline.py --repeat 5                     # 整批重複跑 5 次，計算 Pass^k/Pass@k
```

沒有設定 `provider`/`model`（`~/.config/hba/config.yaml` 或 `--config` 皆缺）時，會在**任何
影片處理之前**（resolve 階段）就快速失敗，印出：

```
請在 ~/.config/hba/config.yaml 設定 provider 與 model
```

而不是跑到一半才在 LiteLLM 呼叫時炸開。`--fetch` 本身不需要 provider 設定，可以獨立執行。

執行前若有影片尚未下載或 checksum 不符，會直接報錯並提示先執行 `--fetch`，不會在主流程中
順手觸發下載。

## 3. 結果檔怎麼讀

### 範圍聲明：基線 v1 只量 preview 迴圈

`run_baseline.py` 重用 `VideoTranscoder.process_video`（`preview_mode=True`），只執行
main.py `_run_workflow` 的 **Phase 1**（preview 轉碼 + VMAF 迭代），**不執行 Phase 2 全片轉碼**。
每份結果 JSON 的 `scope_note` 欄位都會標明這件事；解讀數字時不要把它當成全片轉碼的表現。

### 輸出檔案

- `evals/results/<YYYY-MM-DD>-<model>.json`：單次跑批的完整原始紀錄（每支影片、每一輪的
  params/VMAF/preview 檔案大小/壓縮率/耗時），供追溯個別候選。
- `evals/results/summary.md`：每次執行後自動重新產生，彙整**所有** `evals/results/*.json`
  成一張比較表（model、日期、未達標比例、早退壓縮率分布、fallback N/M、耗時）。

### 兩個決策數字

- **未達標比例**：跑滿 `--auto-loop` 上限仍 VMAF 低於門檻（預設 85，同 `main.py` 的
  `VMAF_GOOD_THRESHOLD`）的影片，佔已評估影片（排除失敗影片）的比例。這個數字直接決定
  Agent 化值不值得做（見計畫 §4.2、§8）：低於約 10% 時可以停在 workflow，不必做 Phase C/E/D。
- **早退時的壓縮率分布（min/median/max）**：早退（第一次達標）那一輪的壓縮率，用位元率正規化
  計算（preview 短片段的位元率相對原始檔案的下降幅度，不是直接拿 preview 檔案大小除以原始
  檔案大小——後者會被「片段變短」這件事主導而失真）。這組數字用來校準未來雙目標門檻
  （計畫 §4.3.1）。

### --repeat N 與 Pass^k vs Pass@k

單次跑批只能回答「這一次雙達標了嗎」，回答不了「這個 model + harness 組合**穩定**雙達標嗎」——
同一支影片、同樣的參數，AI 分析與轉碼路徑仍可能因為模型輸出的隨機性而在不同次執行中一次
達標、一次不達標。`--repeat N` 把同一組已選定的影片整批重複跑 N 次（每次獨立：各自重置
fallback 計數、各自記錄一組 `video_results`），彙整出兩個可靠性指標，取代單次執行的
`dual_qualified_ratio`：

- **Pass^k**（k 次全部雙達標才算 pass）：可靠性視角，衡量「每次都能重現」的比例。這是計畫
  §5 Phase B 建議採用的主指標——可靠性場景要問的是「每次都做對嗎」，不是「至少做對過一次」。
- **Pass@k**（k 次至少一次雙達標即算 pass）：樂觀視角，容易高估穩定度。

兩者差距可以很大。計畫附錄引用的例子：單次成功率 Pass@1 = 0.6 時，`Pass@5 ≈ 99%`
（跑 5 次幾乎必中一次），但 `Pass^5 ≈ 7.8%`（5 次連續全部成功的機率很低，`0.6^5 ≈ 0.078`）。
只看 Pass@k 會嚴重高估系統的實際可靠度。

`N=1`（預設，即不加 `--repeat`）時 Pass^k 與 Pass@k 都會退化為原本的 `dual_qualified_ratio`，
欄位仍會輸出，但單次執行本來就無法回答穩定性問題，數字上兩者必然相等。

結果 JSON 新增 `aggregate.pass_hat_k_ratio` / `aggregate.pass_at_k_ratio` / `aggregate.k` 三個欄位，
以及 `repeats`（每次重複各一組完整 `video_results`，`N=1` 時是只含一組的清單）；`summary.md`
的表格新增一欄「Pass^k(k=N)」。

### Fallback 紀律：N > 0 時基線作廢

每支影片開始前會重置 fallback 計數器，結束後讀取 `tools.ai_analyzer.get_fallback_count()`。
**只要有任一支影片觸發過 fallback（AI 回應解析失敗、退回預設 CRF 23），這份基線就作廢**——
它混入了模型沒有真正產生的參數，不能代表模型的表現，也不能拿來做 model swap 比較。

- 結果 JSON 的 `aggregate.baseline_invalidated` 為 `true`。
- CLI 輸出與 `summary.md` 都會用醒目文字（`⚠️` / **作廢**）標示，不會被靜默忽略。
- 遇到這種情況時，先檢查是不是 prompt/模型格式相容性問題，修正後重跑，而不是把作廢的基線
  拿去比較。

### 錯誤處理

單支影片失敗（ffmpeg/VMAF 出錯等）會記錄在該影片的 `error` 欄位並繼續跑下一支，不會讓一支
壞片毀掉整批；`aggregate.failed` 列出所有失敗的影片 id，失敗影片不計入「未達標比例」的分母。
