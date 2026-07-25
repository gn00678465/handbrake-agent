# 重構計畫：Copilot SDK → LiteLLM，並把工作流重構為真正的 AI Agent

- **建立日期**：2026-07-25
- **狀態**：計畫（尚未動工）
- **本文性質**：分析與規劃說明，非實作。

## 引用約定

所有引用都指向**實際檔案位置**，可直接開啟核對：

| 代號 | 實際路徑 |
|---|---|
| `WIKI` | `/Users/madao/Desktop/wikis/agents`（`SCHEMA.md` 內的 Identity 記為 `D:\Wikis\agents`，`link_style: obsidian`） |
| 綜整筆記 | `WIKI/wiki/pages/<slug>.md` |
| 原始出處 | `WIKI/raw/AI-Agents-in-Depth-en.md`（Bojie Li《AI Agents in Depth》英譯；由 `raw/AI-Agents-in-Depth-en.epub` 以 markitdown 轉換；上游 <https://github.com/bojieli/ai-agent-book>） |

`L<n>` 為 `raw/AI-Agents-in-Depth-en.md` 的行號。依 `SCHEMA.md` 的 Conventions，`raw/` 不可變，因此行號是穩定引用。凡引用綜整筆記者，footnote 同時給出該筆記所依據的 raw 行號（兩跳都寫出來），可直接驗證未經二手轉述失真。

---

## TL;DR

1. 目前這個專案在知識庫的定義上**不是 Agent，是 workflow**——而且比典型 workflow 更淺：LLM 只是被 `for` loop 包起來的「參數建議函式」，沒有 trajectory、沒有工具、終止條件全部硬編碼。
2. **你構想的新流程（mediainfo → AI → preview → VMAF → AI → loop(max 3, 達標即跳出) → 最佳結果 → encode）修掉了現行實作最嚴重的一個缺陷（選最佳而非選最後）**，並且在 Loop Engineering 這條軸上**已經達標**（由 verifier 而非模型決定何時停）。但在 Autonomous Agent 這條軸上仍是 workflow——執行路徑與門檻都是預先定義的。兩條軸不同，詳見 §4.2。
3. **比「是否 Agent 化」更該先修的是：早退門檻是單目標的。** 只看 VMAF 不看檔案大小，會系統性地選出「品質過剩、壓縮不足」的參數。純程式可修，影響每一支影片。詳見 §4.3.1。
4. **LiteLLM 只解決 provider 接入（約 1 天）；Agent 化的工作量在 harness（其餘 90%）。** 兩件事要分開排程、分開驗收。
5. **不要把整條 pipeline 變成 Agent。** 只有參數搜尋迴圈該變 agentic；轉碼與刪檔必須留在確定性的 workflow 手上。
6. **順序至關重要**：先建離線評測集（Phase B）→ 換 provider（A）→ 工具化（C）→ status bar（E）→ 最後才換 loop（D）。跳過評測集，之後每一步都只是感覺變好。
7. 換到本地小模型會讓現有三個缺陷從「例外」變成「常態路徑」，必須在 Phase A 一併修掉（§1.2）。

---

## 1. 現狀定性

### 1.1 座標定位：這是 workflow，不是 Agent

知識庫對 workflow 的定義是「透過**預先定義的程式路徑**編排 LLM 與工具，執行路徑是確定的、由開發者事先設計，LLM 只負責每個節點**內部**的理解與生成」[^1]。autonomous Agent 的核心差異是「執行路徑不是預先定義，而是由 Agent 依據**環境回饋**即時決定」[^2]。

對照本專案：

| 面向 | 目前實作 | Agent 定義要求 |
|---|---|---|
| 執行路徑 | `main.py:313` `for iteration in range(1, max_loop + 1)`；節點順序寫死在 `process_video` 的 `[1/5]`…`[5/5]` | 由環境回饋即時決定[^2] |
| LLM 角色 | 單次 text-in / JSON-out。`tools/ai_analyzer.py:55-79` 每次呼叫都 `CopilotClient()` → `create_session` → `destroy` | 在 loop 中使用工具、持續取得環境回饋[^2] |
| Trajectory | **不存在**。每輪重建 prompt，VMAF 反饋是被字串拼接回新 prompt 的（`ai_analyzer.py:175`） | context = static prefix + trajectory[^3] |
| 動作空間 | 3 個欄位：`recommended_crf` / `preset` / `resolution` | 工具集合 |
| 終止條件 | 硬編碼 `vmaf >= 85` 或 `abs(delta) < 5`（`main.py:364-373`） | 由 verifier 判定[^4] |
| static prefix | **不存在**。`_build_analysis_prompt` 把角色、規則、影片資訊、VMAF 表格全部拼進同一個 user prompt，無 system prompt | prefix 定案後不可變，是快取的架構前提[^5] |

**結論**：現在的問題不是「Agent 用得不好」，而是架構上沒有 Agent。

### 1.2 三個必須一併修掉的既有缺陷

各自對應知識庫一條核心論點，且**換到本地小模型後會顯著惡化**：

1. **`main.py:357-359` 取「最後一輪」而非「最好一輪」的參數。**
   註解自承「取最後一輪的 AI 建議」。手上已有 VMAF 這個客觀分數，卻沒用它來**選擇**結果——正是「讓模型的自我感覺、而非驗證決定結果」[^4]。第 2 輪比第 1 輪差時，系統會採用較差的那一組。
   → 你構想的流程已經修掉這點（「最佳結果」是顯式節點），很好。

2. **`tools/ai_analyzer.py:225-243` 解析失敗時靜默回退 CRF 23。**
   知識庫的可靠性定義是「不取決於會不會犯錯，而取決於**每類錯誤是否都有偵測、恢復、終止路徑**」[^6]。目前這條路徑只印一行 `[WARN]` 就繼續跑。本地模型的 JSON 格式錯誤率遠高於 gpt5-mini，這個 fallback 會讓系統**看起來永遠正常、實際永遠在跑預設參數**。

3. **Phase 1 用 preview（多段採樣）的 VMAF 決定參數，Phase 2 全片轉完只「印出」VMAF。**
   `main.py:433-435` 取得 `final_vmaf` 後僅顯示；若全片分數低於門檻沒有任何修正路徑。這是 premature termination 三態中的 **false success**——迴圈其實從未閉合[^7]。

---

## 2. 換用 LiteLLM 的四個約束

LiteLLM 只解決**一件事**：provider 抽象。知識庫對框架選擇的判準是「框架的核心價值已不在編排 LLM 呼叫（模型越來越自己決定），而在模型周圍的 harness 工程：context 管理、工具生態、安全約束、錯誤恢復；選型的問題不是框架多精巧，而是它能否讓你用**最薄的抽象層**專注業務邏輯」[^8]。

因此成本預期是：**LiteLLM 約 1 天，Agent 化是其餘的全部。**

### 約束 1：換模型前先固定 harness，否則無法歸因

**評測對象是 model + harness 組合**，分辨瓶頸的標準手段是 **model swap 實驗**——固定 harness、只換模型，看分數移動多少；換強模型分數不動，瓶頸在 harness；換弱模型分數崩掉，瓶頸在模型[^9]。

→ **硬性含意：先建立離線評測集，再換 provider。** 否則本地模型上線後品質退步，你無法分辨是「模型不如 gpt5-mini」還是「順手改的 prompt / 流程壞了」。這是 Phase B 必須排在 Phase A 之前的唯一理由。

### 約束 2：模型越弱，harness 必須越厚

> 「模型與 harness 互相權衡。模型夠強時 harness 可以薄；**模型較弱時 harness 必須做更多**——把關鍵邏輯推理下放給程式與約束求解器來保證正確性。」[^10]

> 「SOTA 模型可用 Skills + 通用執行器來減少工具數量；**較弱的模型需要結構化的 tool schema 來引導正確呼叫**。」[^11]

具體到「本地 7B～30B 級模型取代 gpt5-mini」：

- **約束層要從 prompt 移到解碼。** 不要再依賴 `ai_analyzer.py:141` 的「只回傳 JSON，不要有其他文字」。改用 LiteLLM 的 `response_format` / JSON Schema，或後端的 constrained decoding（llama.cpp GBNF、vLLM guided decoding）。
  ⚠️ **這一項在知識庫中無來源支撐**——經 §7 驗證，`raw/` 對推論期 constrained decoding 是 0 命中。這是我依工程常識給的建議，不是知識庫結論，落地前請自行驗證。
- **算術與規則要移出 prompt。** `ai_analyzer.py:169-173` 目前把「降低 CRF 每次 2-3」「改用 slower preset」寫成自然語言建議。改成程式端的候選集與範圍檢查（`crf ∈ [18,28]`、`preset` 白名單），模型只做**選擇**，不做算術。
- **現成的約束求解器已經存在。** `tools/quality.py:223` 的 `diagnose_vmaf_params` 已在做「依 ADM2 / VIF scale0 / motion2 推出調整建議」的規則推理，但目前只是 `print` 給人看（`main.py:180-182`）。重構後它應該是**模型看得到的工具回傳值**。

### 約束 3：選型要在自己的場景測；tool-calling 能力差異極大

> 「模型的 tool-calling 能力差異很大，**務必在你的具體場景測試後再決定**。」[^12]

> 「絕大多數 Agent 需要支援 reasoning 的模型……多步推理或動態決策一進來，reasoning 模型就是必要的。」[^12]

> 「output token 速度直接決定端到端延遲——20 輪的 Agent 任務每輪慢 2 秒就是多等 40 秒。」[^12]

**本專案的特殊優勢（推導，非引用）**：每輪迭代的瓶頸是 ffmpeg 轉碼（分鐘級），不是 LLM（秒級）。本地模型的速度劣勢在此幾乎不重要，token 成本更趨近於零。可以**大方地用算力換品質**：多輪 reasoning、失敗重試、同一決策點跑 3 次取多數（self-consistency），成本都可忽略。這是本地化在這個專案上真正的槓桿。

### 約束 4：本地模型也吃 prefix cache，而目前沒有 static prefix

> 「快取一致性是**架構約束**，決定 prompt 結構、sub-agent 設計與 session 恢復方式，而不只是效能優化。」「system prompt 與工具定義定案後就不要再改。」[^5]

目前 `_build_analysis_prompt` 把角色設定、規則清單、影片解析度/位元率、VMAF 表格全部拼進同一個 user prompt，且無 system prompt——每支影片、每一輪都是 0% cache 命中。

→ 把不變的部分（角色、規則、工具定義、輸出 schema）放進 system prompt；影片資訊與 VMAF 反饋放到 context **尾端**。

**附帶提醒**：換到本地推論後，chat template 由 API server（vLLM / Ollama 等）依模型的 Chat Template 自動轉換，不同模型家族（Qwen / Llama / Gemma）的「信封格式」不同[^13]。更換模型時 `system` role 的實際落點可能改變，這是 prompt 表現漂移的一個常見來源。

---

## 3. 切分線：哪些變 Agent、哪些不變

知識庫最重要的實務忠告：

> 「**從簡到繁**。先從單次 LLM 呼叫開始——如果更好的 prompt 與範例就能解決，不要建 Agent 系統。需要多步、且任務能乾淨分解成固定子任務時，用 workflow。**只有在需要動態決策與彈性執行路徑時才動用 autonomous Agent。**」[^14]

> 「實務上 workflow 與 autonomous 不是二選一——許多系統混用兩者：合規要求嚴格的關鍵流程走 workflow 以求可靠，需要彈性判斷的部分切換為自主模式。」[^14]

| 現有階段 | 重構後型態 | 依據 |
|---|---|---|
| `[1/5]` ffprobe、已是 H.265 則跳過（`main.py:89-97`） | **純程式，不變** | 確定性檢查，交給模型只會引入錯誤 |
| **參數搜尋迴圈**（`main.py:305-373`） | **→ 真 Agent（tool loop + 外部 verifier）** | 步數不可預測、需依環境回饋改變策略，正是 autonomous 的適用象限[^15] |
| Phase 2 全片轉碼（`main.py:379-413`） | **workflow 不變**，但補上「驗證後的修正路徑」 | 昂貴且不可逆的動作應由程式閘控，不由模型跳轉[^16] |
| Phase 3 清理暫存（`main.py:415-427`） | **純程式，不變** | 破壞性操作；執行路徑確定本身就是安全機制[^16] |

> 要建的是「一個 agentic 的參數搜尋核心」，外面包一層確定性的轉碼／清理 workflow——而不是把整條 pipeline 變成 agent。

---

## 4. 你構想流程的定位與補強

**構想流程**：

```
mediainfo → AI 分析參數 → handbrake/ffmpeg preview → VMAF → AI
          → loop(最多 3 輪；已取得足夠好的參數則提前跳出) → 最佳結果 → start encode
```

`loop(3)` 的語意是**上限 3 輪 + 達標即提前跳出**，與現行 `main.py:364-366`（`vmaf >= VMAF_GOOD_THRESHOLD` 即 break）一致。

### 4.1 它相對現況的三個改進

1. **「最佳結果」成為顯式節點** → 修掉 §1.2 缺陷 1（取最後一輪）。這是最重要的一項。
2. **mediainfo 取代 ffprobe** → 容器/串流層 metadata 更完整。落地建議：用 `mediainfo --Output=JSON` 取結構化輸出，不要解析人類可讀格式；這是確定性節點，不需要 LLM 參與。
3. **preview + VMAF 的閉環被明確畫出來** → 承認了「便宜的代理驗證」是流程的一部分，而不是附加的檢查。

### 4.2 定性：Loop Engineering 已達標，Autonomous Agent 未達標

這是**兩條不同的軸**，混為一談會導出錯誤的行動：

| 軸 | 判準 | 你的構想 | 依據 |
|---|---|---|---|
| **Loop Engineering** | 由 **verifier** 而非模型自己決定何時停 | ✅ **已達成**。VMAF 門檻是外部客觀驗證，不是模型自報「做完了」 | [^4] |
| **Autonomous Agent** | 執行路徑由環境回饋**即時決定**，非預先定義 | ✗ 未達成。`max 3` 與門檻值都是開發者寫死的 | [^1][^2] |

逐項拆 Autonomous 這條軸：

| 判準 | 你的構想 | 判定 |
|---|---|---|
| 誰決定要不要再跑一輪 | 程式（上限 3 + 固定門檻） | ✗ 預先定義的路徑 |
| 誰決定下一輪改哪個維度 | 模型只輸出參數，改哪個維度隱含在 prompt 的固定優先序裡（`ai_analyzer.py:169-173`） | △ 節點內的生成 |
| 節點順序 | 固定 | ✗ |
| 動作空間 | 仍是 3 個參數欄位 | ✗ 非工具集合 |

**「verifier 閘控的 workflow」在知識庫裡不是次等品。** 知識庫對 loop engineering 的定性是「**迴圈的瓶頸是 verifier，不是模型**」[^4]；而 workflow 另有兩個真實優勢：嚴格流程控制、以及安全性——執行路徑確定，prompt injection 或模型錯誤最多污染當前節點，無法跳到不該到的分支[^16]。若目標是「更可靠的轉碼工具」，這個流程配上 §5 的 B/A/F 三階段就夠了，**可以不做 Agent 化**。

#### Agent 化的收益只出現在「未達標」那條路徑上

達標時（第 1 輪即 VMAF ≥ 門檻），workflow 與 Agent 的行為**完全相同**：跳出、encode。差異只在跑滿 3 輪仍未達標時：

| 情境 | 你的 workflow | Agent 會多做什麼 |
|---|---|---|
| 3 輪都在 78–82 徘徊 | 取最佳（仍不達標）→ 照樣 encode | 依 `diagnose_vmaf_params` 區分「ADM2 正常但 VIF 低 → blocking，該降 CRF」與「各指標正常但 VMAF 就是低 → 來源素材上限，不可能達標」，並**回報無法達標**而非硬上 |
| 第 2 輪降 CRF 沒效 | 第 3 輪照 prompt 固定優先序繼續降 | 換維度攻 preset 或解析度 |
| 3 輪不夠 | 停 | 在時間預算內請求第 4 輪 |

→ **「要不要 Agent 化」因此是可以用數據回答的問題**：在 Phase B 的 golden set 上，跑滿 3 輪仍未達標的影片佔多少比例？若 90% 的片子第 1–2 輪就過，Agent 化的收益趨近於零，不該付那個複雜度代價。這是評測集排在第一位的實際用途之一。

若確認要做，要移交給模型的是**三個決策**（程式保留上限與否決權）：

1. **是否再跑一輪**——由模型看 VMAF 趨勢決定，程式持有最大輪數/時間預算的天花板[^2]。
2. **這一輪動哪個維度**——由模型依上一輪的 `diagnose_vmaf_params` 觀測選擇，而非固定優先序。
3. **是否放棄並回報無法達標**——目前 `abs(delta) < 5 → break`（`main.py:368-371`）把 **premature give-up 硬編碼**進系統[^7]；正確做法是讓模型依觀測判斷「這是素材上限」並顯式回報，而不是靠一個 magic number 靜默收手。

### 4.3 構想流程缺的四塊（無論走 workflow 或 Agent 都要補）

1. **早退門檻與「最佳結果」都是單目標的，但轉碼的目標是雙目標。** 這是本節最重要的一項，優先度我判斷**高於 Agent 化**——因為它影響**每一支**影片，而 Agent 化只影響跑滿 3 輪的少數。

   現況：早退只看 `vmaf >= VMAF_GOOD_THRESHOLD`（`main.py:361,364-366`，門檻 85 定於 `main.py:36`），**完全不看檔案大小**。`process_video` 明明算了壓縮率並印出（`main.py:192-198`），迴圈卻只讀 `quality_scores["vmaf"]`；prompt 也只要求模型「回報」`estimated_size_reduction`（`ai_analyzer.py:135`），沒有任何東西**驗證或最佳化**它。

   後果——早退越積極，偏得越厲害：

   ```
   第 1 輪  CRF 20 → VMAF 92.4，檔案只小 15%   → 達標！跳出 → encode
   （從未被探索）CRF 23 → VMAF 86.1，檔案小 42%  ← 這才是想要的工作點
   ```

   系統會**系統性地偏向「品質過剩、壓縮不足」**的參數。修法是純程式，不需要 Agent：

   - 早退條件改為雙目標，例如 `vmaf >= 85 AND size_reduction >= 目標%`；
   - 或保留早退，但允許第 1 輪達標後**再探一輪更高 CRF**（用一次 preview 成本換壓縮率）；
   - 「最佳結果」明確定義為「在 VMAF ≥ 85 的候選中選**檔案最小**者；若無候選達標，選 VMAF 最高者並**標記未達標**」，而非「VMAF 最高者」。

   多目標權衡由**程式**用明確規則決定，不要交給模型。
2. **三輪之間沒有趨勢視野。** 第 3 次呼叫 AI 時，模型只看到上一輪的 `pooled_metrics`，看不到「#1→#2 降 CRF 2 只換到 +0.8 VMAF」這件事。這正是 Phase E（status bar）要解決的問題，且是弱模型受益最大的一環[^17]。
3. **`start encode` 之後沒有驗證與修正路徑**（§1.2 缺陷 3）。preview 是多段採樣，全片分數會偏移；全片 VMAF 低於門檻時要有明確下一步。
4. **錯誤路徑未定義**：mediainfo 失敗、ffmpeg 失敗、JSON 解析失敗、VMAF 算不出來——各自的偵測、恢復、終止路徑（Phase F）[^6]。

### 4.4 預算感知

最多 3 輪 × (preview 轉碼 + VMAF) 是分鐘級成本，提前跳出的設計已經在控制這個成本。知識庫的補充是「單純加大步數預算不會自動帶來更好結果——必須有顯式的**預算感知機制**引導 Agent 合理分配算力」[^18]。兩點：

- 若走 Agent 化（§4.2），輪數上限從「固定 3」變成「時間/次數預算」，必須把「已用 X 分鐘 / 預算 Y 分鐘」明示給模型（Phase E），否則模型無法合理分配。
- 若維持 workflow，現行早退已足夠；但請注意 §4.3.1——**早退省下的時間，代價可能是壓縮率**。兩者要一起調，不要只優化其中一個。

---

## 5. 分階段執行計畫

建議順序 **B → A → C → E → D → F**，Phase G 最後或永遠不做。每階段可獨立驗收、可回退。

> 若 §4.2 的結論是「先只做更好的 workflow」，則做 **B → A → F**（再加 §4.3 的四塊）即可停手，C/E/D 之後再說。

### Phase B — 建立評測地基（**必須第一個做**）

- 5–10 支代表性影片的 golden set：動畫 / 實拍 / 高動態 / 低位元率 / 已壓過的素材。
- 對每支影片記錄「參數 → VMAF → 檔案大小 → 耗時」，用**現有 Copilot 版本**跑出基線。（已失效，見附錄 A）
- **同時記錄「跑滿 3 輪仍未達標」的影片比例**——這個數字直接決定 Agent 化值不值得做（§4.2）。若低於約 10%，Phase C/E/D 可以無限期延後。
- **同時記錄早退時的壓縮率分布**——用來量化 §4.3.1 的損失，並校準雙目標門檻。
- 指標選 **Pass^k（k 次全部成功）而非 Pass@k（至少一次成功）**——可靠性場景兩者回答完全不同的問題：Pass@1 = 0.6 時 Pass@5 ≈ 99% 但 Pass^5 ≈ 7.8%[^9]。
- **分數差小於統計噪音帶寬時不做切換決策**（n=100、p=70% 時標準誤約 4.6%）[^9]。
- 表現下滑時**先檢查評測系統本身，再怪 Agent**[^9]。

**驗收**：能用一條指令重跑基線，輸出可比較的表格。

> 這是整個計畫的關鍵路徑。沒有它，Phase A 之後的每一步都只是感覺變好。

### Phase A — Provider 抽象層（不改任何流程）

- 抽出 `LLMClient` 介面 → `litellm.completion`；`ai_analyzer.analyze_video` 的簽名與回傳**完全不變**。
- 加入 `response_format` / JSON Schema 約束（約束 2；注意該項無知識庫來源）。
- 建立 system prompt / user message 分離（約束 4）。
- **移除 `_parse_ai_response` 的靜默 fallback**，改為拋出可分類的錯誤（§1.2 缺陷 2）。
- 修掉「取最後一輪」→ 由程式依 §4.3.1 的規則選最佳（§1.2 缺陷 1）。純程式修正，不需要 Agent。
- **把早退門檻與「最佳結果」改為雙目標（§4.3.1）**，門檻值用 Phase B 的壓縮率分布校準。這是本階段期望收益最高的一項。
- 若採用 mediainfo，在此階段替換 `tools/video_info.py`（`--Output=JSON`）。

**驗收**：`tests/` 全綠；同一支影片，Copilot 與本地模型輸出的參數落在同一區間；Phase B 基線不退步（即 model swap 實驗[^9]）。

### Phase C — 把外部世界包成工具

`mediainfo` / `ffmpeg 預覽轉碼` / `calculate_vmaf` / `diagnose_vmaf_params` 各自成為帶 JSON Schema 的工具。兩條規則：

- **每個工具附 1–5 個真實呼叫範例**。JSON Schema 只能描述型別，無法表達呼叫慣例（時間戳是秒還是毫秒、篩選條件如何嵌套）；加範例可讓工具呼叫準確率從約 **72% 升到 90%**[^19]。
- **錯誤回傳必須能指導恢復**：詳細錯誤資訊使「找到替代方案」的成功率從 **60% 升到 95%**[^17]。ffmpeg 的 stderr 不要吞掉，要結構化回傳。

**明確不做**：工具只有 4–5 個，遠低於「約 100 個工具後準確率開始劣化」的閾值[^19]，因此**不需要 MCP、不需要動態工具發現**——後者還會破壞 prefix cache[^5]。

### Phase E — Status Bar（本地小模型上 ROI 最高的一步）

把隱含狀態蒸餾成結構化 key-value，以 user-role 訊息注入 trajectory **尾端**：

```
輪次: 3/5 | 目標 VMAF: 85 | 已用: 12.4 min / 預算 30 min
歷史: #1 crf=23 medium → VMAF 78.2, 412MB
      #2 crf=21 medium → VMAF 81.0, 486MB  (Δ+2.8)
      #3 crf=19 slow   → VMAF 81.8, 571MB  (Δ+0.8, 收益遞減)
最佳: #2 (達標候選: 無)
```

量化效益：**最弱模型準確率提升 40–54 個百分點**；強模型 thinking tokens 減少 **80–90%+**（無 status bar 時思考量隨 context 長度持續增長，有了之後基本恆定）[^17]。

兩條紀律**必須**遵守[^17]：

1. **由程式／regex 維護，絕不可讓 LLM 讀歷史自己統計。** 20 行 regex 達到 ground-truth 級準確；讓前沿模型批次讀整段歷史做統計則大多數條目都錯，**比沒有 status bar 更糟**。
2. 注入位置在**尾端**，理由是保住 prefix cache[^5]。

理論根據：in-context learning 更像**檢索**而非主動歸納，模型無法可靠地自己統計散落在長歷史裡的狀態[^17]。這正是 §4.3.2 那個問題的根因。

### Phase D — 把 for-loop 換成 verifier-driven loop

這是「真 Agent」的核心。知識庫定性：「讓 **verifier 而非模型自己**決定是否真的可以停止」；「**迴圈的瓶頸是 verifier，不是模型**——驗證不可靠時，更快的迴圈只是更早把爛輸出標記為完成」[^4]。

**本專案在這一點上得天獨厚（推導）**：VMAF 是廉價、客觀、可自動化的 verifier，preview 模式提供「便宜的代理驗證」。這與知識庫解釋 coding agent 為何最成熟的理由同構——不是模型特別強，而是**既有基建天然構成健全的 harness**[^6]。本領域同樣具備這個條件。

具體項目：

- **移交 §4.2 的三個決策給模型**，程式保留上限與否決權。
- **停止條件三態必須齊備**：任務完成 / 達最大迭代 / 遇不可恢復錯誤——否則 Agent 容易陷入無限迴圈或過度執行[^2]。
- **移除 `abs(delta) < 5 → break`**（`main.py:368-371`）：改由模型在看到「上一輪 CRF −2 但 VMAF 只升 0.8」這個**觀測**後，自行決定換維度或收手。
- **預算感知**：見 §4.4[^18]。
- **Phase 2 之後補修正路徑**（§4.3.3）。

### Phase F — Constrain / Verify / Correct（harness 的真正主體）

知識庫指出，Claude Code 的 harness 程式碼**絕大多數在做 Constrain / Verify / Correct，而非 Context / Tools**——防護欄才是核心[^20]。要補：

- **重複呼叫指紋**：hash「工具名 + 參數」，同指紋復現即是 no-progress loop 的明確信號[^6]。本專案的具體形態就是模型反覆建議同一組 `crf` / `preset`。
- **連續失敗斷路器**：每條恢復路徑各自計數並設上限；門檻應來自**生產數據而非猜測**（Claude Code 的「連續 3 次」來自真實 session 統計：單一 session 曾連續失敗 3000+ 次，此類徒勞重試全球每天浪費約 25 萬次 API 呼叫）[^6]。
- **避免 death spiral**：**錯誤路徑上禁止任何再呼叫 LLM 的副作用**，並用遞迴深度計數偵測殘留級聯[^6]。實務含意：JSON 解析失敗時不要無上限地再叫模型「請修正你的 JSON」。
- **全域上限**：最大輪數、時間 / 磁碟預算、連續失敗超門檻時升級給人[^6]。

### Phase G — （選配，之後再說）經驗外化

知識庫的分工判準：「純事實進知識庫；高頻、參數重的重複程序寫成**程式碼工具**；常變且需策略判斷的流程寫成 **Skill 文件**」[^21]。

「1080p 動畫用 CRF 22 + slow」這類經驗屬第三類，可存成可重用檔案；命中快取的重複任務快 **8.5–13 倍**[^22]。但**必須有驗證閘門**——沒有閘門的自我改進迴圈會衰敗，且新增 memory poisoning 攻擊面（一次性注入寫進長期記憶後變成跨 session 持久威脅）[^22]。

→ **在 Phase B 的評測集穩定之前不要做這一步。**

---

## 6. 知識庫明確反對的方向

- **不要做 multi-agent。** 判準是「協作是否引入單一 Agent 生成時拿不到的**新資訊**」[^23]。本專案的新資訊來自 VMAF 與 ffmpeg，不是來自第二個模型。純粹讓兩個模型 debate 參數，在同等 thinking-token 預算下不優於單一 Agent；Anthropic 的 multi-agent research 系統耗約 **15 倍 tokens**，且 token 用量本身解釋約 80% 的效益差[^23]。要的是 proposer-reviewer，其中 **reviewer 是 VMAF，不是另一個 LLM**。
- **不要引入 MCP。** 4–5 個自有工具，MCP 只帶來 context 開銷（5 個 server ≈ 55K tokens，約佔 200K 窗口 30%）與工具描述投毒等安全面[^19]。
- **不要用 LLM 生成或統計 status bar。** 見 Phase E 紀律 1[^17]。
- **不要把「轉碼」與「刪檔」交給模型自主決定。** workflow 的第二個核心優勢正是安全性：執行路徑確定，prompt injection 或模型錯誤最多污染當前節點內部，**無法讓 Agent 跳到不該到的分支**[^16]。影片是使用者的原始資料，`main.py:420-427` 的 `unlink` 必須留在程式手上。

---

## 7. 知識庫缺口（已驗證，非推測）

**驗證方法**：對 `WIKI/raw/AI-Agents-in-Depth-en.md` 與 `WIKI/wiki/pages/*.md`（全 17 頁）分別做關鍵詞命中計數。下表的「命中」欄是實測值，可用 §7.1 的指令複驗。缺口分兩類，**行動完全不同**：

| # | 主題 | `raw/` 命中 | 17 頁筆記命中 | 類型 | 行動 |
|---|---|---|---|---|---|
| ① | orchestration pattern：`workflow` / `autonomous` / `orchestrat` | **有完整一節** §1.2.5 L710–776（4 小節） | **0** | **真實漏記** | 用現有 raw 補一頁，**零新 source** |
| ② | Chat Template / API server（vLLM、Ollama 的信封格式轉換） | **有一段** §2.2 L1352 | **0** | **真實漏記（小）** | 併入 ① 的新頁，或補進 `context-engineering` |
| ③ | LiteLLM | **0** | 0 | 整體缺 source | 需外部 ingest |
| ④ | 本地模型服務工程細節 | **僅零星舉例**：Ollama + Qwen3 0.6B 實驗 L2250；OpenRouter / SiliconFlow 作為 API 平台 L702、L4697 | 0 | 大部分缺 source | 需外部 ingest |
| ⑤ | 推論期 constrained decoding：`constrained decoding` / `guided decoding` / `outlines` / `xgrammar` / `json mode` / `response_format` | **全部 0** | — | 整體缺 source | 需外部 ingest |
| ⑥ | 影音轉碼領域：`vmaf` / `handbrake` / `mediainfo` / `transcod` | **全部 0**（`ffmpeg` 3 處，皆為多媒體管線舉例） | 0 | 全新領域 | Phase B 數據可回填 |

**兩點必須說清楚**：

- **① 與 ② 是真實漏記，不是幻覺。** `workflow` / `autonomous` / `orchestrat` 在全部 17 頁筆記中是 **0 命中**，而 raw 有 §1.2.5 完整一節（含 workflow 定義、autonomous 定義、混合模式、框架比較 4 個小節）。本文 §1、§3、§4 的核心論證因此只能直接引 raw。**這是最值得補的一頁**（建議 slug：`workflow-vs-autonomous`）。
- **⑤ 的方向要修正一個先前的誤述。** 推論期 constrained decoding 在 raw 是 **0 命中**（完全沒有，不是「零散提及」）；反過來，筆記**有**涵蓋鄰近的另一面——`WIKI/wiki/pages/sft-vs-rl.md` 已記「form first, spirit second」與「SFT 解格式/協定」（其依據為 raw §7 L4989-4994、L5669-5734，以及 L5255「SFT 的首要目標不是最大化任務表現，而是建立輸出的格式穩定性」）。也就是說：**知識庫的答案是「用 SFT 固化格式」，而不是「用解碼器約束格式」。** 本文 §2 約束 2 採用後者，屬於超出知識庫範圍的工程建議，已在該處標記。

### 7.1 複驗指令

```bash
cd /Users/madao/Desktop/wikis/agents

# ① orchestration pattern：raw 有、筆記 0
grep -c -i "workflow" raw/AI-Agents-in-Depth-en.md
grep -rn -i "workflow\|autonomous\|orchestrat" wiki/pages/   # 預期無輸出

# ③⑤ 整體缺 source
for t in litellm "constrained decoding" "guided decoding" outlines xgrammar "response_format"; do
  printf "%-22s %s\n" "$t" "$(grep -c -i "$t" raw/AI-Agents-in-Depth-en.md)"   # 預期全為 0
done

# ⑥ 領域缺口
for t in vmaf handbrake mediainfo transcod; do
  printf "%-12s %s\n" "$t" "$(grep -c -i "$t" raw/AI-Agents-in-Depth-en.md)"   # 預期全為 0
done
```

---

## 8. 下一步

先做 **B → A → F**，然後**用 B 的數據決定要不要繼續做 C → E → D**：

```
Phase B 的兩個數字決定路線
├─ 跑滿 3 輪仍未達標的比例 < ~10%  →  停在 workflow。不做 C/E/D
└─ 比例顯著偏高                    →  Agent 化有實質收益，續做 C → E → D
```

三條硬相依：

- **評測集（B）先於一切**——否則無法歸因，也無法判斷 Agent 化值不值得[^9]。
- **雙目標門檻（A，§4.3.1）先於 Agent 化**——它影響每一支影片，Agent 化只影響少數。
- **status bar（E）先於 loop（D）**——沒有趨勢視野的弱模型跑 tool loop 會非常不穩[^17]。

**最有價值的單一起手動作**（已失效，見附錄 A）：用現有 Copilot 版本跑出 Phase B 的 golden set 基線，並記錄「未達標比例」與「早退時的壓縮率分布」兩組數字。前者決定路線，後者校準門檻；而基線本身讓本地模型上線時的 model swap 實驗能立刻回答「瓶頸在模型還是在 harness」[^9]。

---

## 引用

以下路徑皆為實際檔案位置。綜整筆記的引用同時列出該筆記所依據的 raw 行號。

[^1]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.5.1 L718 — "A **workflow** is a system that orchestrates LLMs and tools through predefined code paths. Its execution path is deterministic, designed in advance by the developer—what each step does and where it goes next is hardcoded; the LLM handles only the understanding and generation inside each node."
[^2]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.5.2 L735、L739、L741 — "the execution path is not pre-defined but is determined in real-time by the Agent based on **environmental feedback**"(L735)；"explicit **stopping conditions** must be designed in (task complete, maximum iterations reached, unrecoverable error hit), or the Agent slips easily into infinite loops or over-execution"(L739)；"an autonomous Agent is essentially an LLM using tools in a loop"(L741)
[^3]: `/Users/madao/Desktop/wikis/agents/wiki/pages/context-engineering.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §1.1 L540 — "**Agent context = static prefix + trajectory**"；§2.2 L950 — "each call is stateless; all information the model needs must be fully provided in the request's message list"
[^4]: `/Users/madao/Desktop/wikis/agents/wiki/pages/loop-engineering.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §10 L6863 — "let a verifier, not the model itself, decide whether it is truly safe to stop"、"**the bottleneck of the loop is the verifier, not the model**—with unreliable verification, a faster loop merely marks poor output as complete sooner"；§Intro L298 — proposer-reviewer:"verification—not the model's own feeling—decides when a task ends"
[^5]: `/Users/madao/Desktop/wikis/agents/wiki/pages/kv-cache.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §2.2 L1410 — "caching is not merely a performance optimization—it is an **architectural constraint**"；L1285 — "Once the system prompt and tool definitions are finalized, do not change them."；L1279 — TTFT 0.5s→3-5s、月帳單近乎翻倍的軼事；§4.8 L3350 — 動態載入工具會破壞 KV Cache，可變部分應以 user message 附加於 context 尾端
[^6]: `/Users/madao/Desktop/wikis/agents/wiki/pages/coding-agent.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §5.1 L3684 — "an Agent's reliability is not determined by whether it makes mistakes, but by whether every class of error has a corresponding detection, recovery, and termination path"；L3680 — "every recovery path must have an explicit circuit-breaking ceiling"、"one session once failed over three thousand times in a row... wasted about 250,000 API calls per day worldwide"；L3666 — 重複呼叫指紋(hash 工具名+參數)與連續失敗計數器；L3682 — death spiral 與遞迴深度計數；L3630 — "decades of software engineering infrastructure naturally constitute a robust Harness"
[^7]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §10 L6861 — premature termination 三態 "lazy fake-done"、"premature give-up"、"false success"；"until it is verified, 'done' is merely the model's claim, not a proof."
[^8]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.5.4 L773 — "a framework's core value no longer lies in 'orchestrating LLM calls'... What has grown more important is the Harness engineering around the model: context management, the tool ecosystem, security constraints, error recovery... whether it lets you focus on business logic through the thinnest possible layer of abstraction"
[^9]: `/Users/madao/Desktop/wikis/agents/wiki/pages/agent-evaluation.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §6 L4214 — "the object of evaluation should not be just the model, but the combination of the model and the Harness"、model swap 實驗完整說明；L4448-4452 — Pass@k vs Pass^k(Pass@1=0.6 → Pass@5≈99% 但 Pass^5≈7.8%)；L4715-4719 — 噪音帶寬(n=100、p=70% 時標準誤 ≈4.6%)與配對分析；L4766 — "check the evaluation system first, then the Agent"
[^10]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §5.2 L3829 — "model and harness trade off against each other... When the model is weaker, the harness must do more—offloading the key logical reasoning to code and constraint solvers to guarantee correctness."
[^11]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §4.1 L2775 — "State-of-the-art (SOTA) models can express more capabilities and reduce the number of tools using the Skills + General Executors approach; weaker models require structured tool schemas to guide correct invocation."
[^12]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.4 L702、L706、L708 — "models differ widely in tool-calling ability, so be sure to test in your specific scenario before committing"(L702)；"**The Vast Majority of Agents Need a Model that Supports Reasoning.**"(L706)；"output speed directly sets end-to-end latency—a 20-round Agent task that runs 2 seconds slower per round means an extra 40 seconds of waiting"(L708)
[^13]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §2.2 L1352 — "Different model families (Qwen, Llama, Gemma) use different 'envelope formats'... The API server (vLLM, Ollama, etc.) automatically performs this conversion based on the model's Chat Template"（**注意：此段無對應綜整筆記，見 §7 缺口 ②**）
[^14]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.5 L714、§1.2.5.3 L753 — "go from simple to complex. Start with a single LLM call—if better prompts and in-context examples solve the problem, don't build an Agent system... Reach for an autonomous Agent only when you need dynamic decisions and a flexible execution path."(L714)；"critical processes with strict compliance requirements run as workflows for reliability, while the parts that need flexible decisions switch to autonomous mode"(L753)
[^15]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.5.2 L747、L749 — "Autonomous Agents are particularly suitable for open-ended problems—those where it's difficult or impossible to predict the number of steps required."(L747)；"Autonomy also costs more and lets errors compound... demands thorough testing in a sandbox, appropriate guardrails and monitoring, and human-in-the-loop checkpoints at critical decision points."(L749)
[^16]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §1.2.5.1 L729 — "**strict process control**... business rules like 'no booking before payment' are enforced by code, not left to the LLM's judgment. Second, **security**: because the execution path is deterministic, prompt injection or a model error can at most corrupt the processing inside the current node; it cannot make the Agent jump to a branch it shouldn't reach. The attack surface is confined to a single node."
[^17]: `/Users/madao/Desktop/wikis/agents/wiki/pages/agent-status-bar.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §2.3 L1707 — "the weakest models saw accuracy gains of 40 to 54 percentage points"；L1708-1709 — 強模型 thinking tokens −80–90%+ 且不隨 context 長度增長；L1715 — "a 20-line regex function achieved 'ground truth'-level accuracy, while having a frontier model **batch-read** the entire history and output statistics got most entries wrong"；L1798 — 詳細錯誤資訊使找到替代方案成功率 60%→95%；L1796 — TODO 清單使平均迭代 21→15；L1673 — "the context window is half of a search engine"（檢索非歸納）
[^18]: `/Users/madao/Desktop/wikis/agents/raw/AI-Agents-in-Depth-en.md` §Afterword L7279 — "A larger step budget, likewise, does not buy better results by itself; an explicit budget-aware mechanism must guide the Agent in allocating its compute sensibly."
[^19]: `/Users/madao/Desktop/wikis/agents/wiki/pages/mcp.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §4.2 L2805 — 加入 1-5 個真實呼叫範例使工具呼叫準確率 "from about 72% to 90%"；L2779 — 工具數超過約 100 時準確率開始劣化；§4.3 L2847 — 5 個 MCP server ≈ 55,000 tokens(約 200K 窗口 30%)；L2860-2864 — 工具描述投毒 / tool shadowing / 憑證風險
[^20]: `/Users/madao/Desktop/wikis/agents/wiki/pages/harness-engineering.md` 與 `wiki/pages/claude-code.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §1.2 L626 — "Agent = LLM + [Context + Tools + Constrain + Verify + Correct] = Model + Harness"；L650 — "The vast majority of its Harness code does Constrain, Verify, and Correct, not Context and Tools"
[^21]: `/Users/madao/Desktop/wikis/agents/wiki/pages/agent-skills.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §8 L5777 — "purely factual information goes in the knowledge base; frequently used, parameter-heavy procedures become code (tools); frequently changing processes that involve strategic judgment become documents (Skills)"
[^22]: `/Users/madao/Desktop/wikis/agents/wiki/pages/agent-self-evolution.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §8 L5834 — 工作流錄製重放需驗證閘門(否則自我改進迴圈衰敗)、命中快取的重複任務快 8.5–13 倍；L6008 — "the attack turns from one-shot into persistent: a contaminated entry stays live across sessions, striking every time it is retrieved"
[^23]: `/Users/madao/Desktop/wikis/agents/wiki/pages/multi-agent-collaboration.md` → 依據 `raw/AI-Agents-in-Depth-en.md` §Afterword L7279 — "does the collaboration introduce new information that did not exist at generation time?"；§10 L6889 — "the single Agent performed on par with or even better than the multi-agent systems"；L6691 — "its multi-agent research system consumes about 15 times the tokens of a normal conversation, and that token usage alone explains about 80% of the performance difference"

---

## 附錄:2026-07-25 討論決議(grilling 定案)

> 本附錄記錄計畫寫成後與作者逐項討論(grilling)的定案,**以下決議取代正文中相衝突的敘述**。狀態:已定案、尚未動工。
> 術語定義見 repo 根目錄 `CONTEXT.md`;供應商設定的完整決策記錄見 `docs/adr/0001-provider-config.md`。

### A. 前提修正:Copilot 基線不存在

Copilot 訂閱已取消,§5 Phase B「用現有 Copilot 版本跑出基線」**不可執行**。順序修正為:

```
A0(純 provider swap:LiteLLM + 上錨模型,流程/prompt/簽名零變更,fallback 暫留)
 → B(用 A0 跑 golden set 基線)
 → A 其餘(雙目標、移除靜默 fallback、system prompt 分離;每項改完用 B 重測)
 → F → 用 B 的數據決定 C → E → D
```

A0 的紀律:**忠實移植,所有「順手想修」的項目(§1.2 三缺陷、§4.3.1)一律忍到 B 建好之後**,否則 model swap 歸因失效。上錨模型經 OpenRouter 接入,暫定 `anthropic/claude-sonnet-4.5`,B 開跑前可換。

紀律的唯一例外:**允許加入 fallback 觸發計數**(只計數,不改行為)。`run_baseline.py` 輸出「fallback 命中 N/M」;N > 0 時該基線作廢——混入預設參數(CRF 23)的列不是模型的基線。

A0 的範圍切分:A0 只實作**最小設定讀取**——讀 `~/.config/hba/config.yaml` 與 `--config` 顯式指定檔的 `provider`/`model` 兩 key,組成 LiteLLM 字串;API key 於 A0 期間由 shell 環境變數提供。分層合併、`env:` 注入、啟動期驗證、`--provider` flag、快速失敗引導,全部屬於「A 其餘」。A0 期間若偵測到 `./hba.yaml` 存在,印一行「A0 階段不讀專案層設定」——不靜默忽略,省掉一次除錯。

A0 的驗收:**改碼之前**先寫 `tests/test_ai_analyzer.py` 的 characterization 測試(mock LLM 呼叫層),snapshot 固定 `_build_analysis_prompt` 的輸出字串與 `_parse_ai_response` 的行為(兩者皆為純函式,不碰 SDK,可在現行程式碼上先跑通);移植後同組測試必須原樣通過,證明 prompt 與解析 **byte-level 未變**。舊行為已不可執行,這是唯一還能證明「忠實」的手段。**「byte-level 未變」的邊界**:只涵蓋 prompt 字串與解析行為;請求層語意(session-per-call、`send_and_wait(timeout=120)`、`streaming=False` ↔ 單次 `litellm.completion`)本來就無法等價,不在忠實性保證範圍內——timeout 等對應參數以最接近語意移植並記錄差異。

基線語意的永久限制:基線錨定的是「**新 harness + 上錨模型**」的行為,不是重構前的 Copilot 行為。「重構後有沒有比以前差」這一題**永久不可答**;基線只回答「之後的每一步變更,有沒有比 A0 差」。

### B. 決議清單

| # | 議題 | 決議 |
|---|---|---|
| 1 | 設定檔 | 單一 YAML;合併順序 CLI > `--config` > `./hba.yaml` > `~/.config/hba/config.yaml` > 內建預設;`env:` 區段啟動時注入 `os.environ`,**僅 home 層與 `--config` 顯式檔生效**,專案層 `./hba.yaml` 出現 `env:` 時印警告並忽略;雲端 provider 的 `api_base` 來自專案層而 key 來自 home 層時亦印明顯警告(端點導流外洩防護);key 放 home 層(慣例 + `.gitignore`) |
| 2 | Provider schema | `provider` + `model` 分離兩 key(**非** LiteLLM 原生字串,理由見 ADR-0001);程式端組合/正規化(`ollama`→`ollama_chat`)/啟動期驗證(`lm_studio` 缺 `api_base` 即報錯) |
| 3 | 無設定行為 | 快速失敗 + 印雲端/本地兩種範例設定;**無預設模型**(舊 `gpt-5-mini` 廢除) |
| 4 | CLI | 新增 `--provider`;`--model` 改為只覆寫 model 部分;`api_base`/key 不進 CLI |
| 5 | Agent 閘門 | 尊重 Phase B 數據閘門(§8);門檻類數值(VMAF 目標、未達標比例判準、迭代上限等)全部抽成設定項,不再硬編碼 |
| 6 | Golden set | 公開測試片源(下載 URL 寫入 `evals/golden_set.yaml`,可自動抓取);每片記錄 `sha256`、`duration`/`resolution`/`codec` 與 `licence`,抓取後驗 checksum,不符即中止;`evals/run_baseline.py` 一條指令重跑;`evals/videos/` 不進 git、`evals/results/` 進 git |
| 7 | 最佳結果 | **達標 = VMAF ≥ 品質目標 AND 壓縮率 ≥ 壓縮目標(皆設定項)**,早退亦以此雙目標判定——單目標定義下早退使候選集合恆 ≤ 1,「選最小」是死碼。選擇規則三層:①雙達標 → 早退採用;②迴圈耗盡,有 VMAF 達標但壓縮不足者 → 其中選檔案最小,標記「壓縮未達標」;③全部 VMAF 未達標 → 選 VMAF 最高,標記「品質未達標」。純程式規則(採 §4.3.1 建議並補全)。**成本副作用防護**:壓縮目標預設值由 Phase B 的壓縮率分布反推(決議 6 已在記錄);另加「壓縮目標疑似不可達」偵測——連續 N 支影片因壓縮不足耗盡迴圈即提示調整目標,否則目標過高時使用者只覺得變慢而不知原因 |
| 8 | mediainfo | **不採用**,維持 ffprobe(§4.1 的 mediainfo 建議擱置;現有 prompt 所需欄位 ffprobe 皆可供給,避免新增外部依賴) |
| 9 | 清理範圍 | `test_copilot.py` 刪除、改寫 `tests/test_ai_analyzer.py`(mock litellm);pyproject/requirements.txt 依賴清理(含版本衝突);`apm.yml` 的 copilot-sdk skill 移除;README/CLAUDE.md/docs 文案更新(`docs/handoffs/` 歷史檔不動) |

### C. LiteLLM 格式查證(2026-07-25,官方文件)

| Provider | 模型字串 | api_base | key |
|---|---|---|---|
| OpenRouter | `openrouter/<vendor>/<model>` | 免設(預設官方端點) | `OPENROUTER_API_KEY` 必填 |
| LM Studio | `lm_studio/<model>` | **必填、無預設**(env `LM_STUDIO_API_BASE`) | 選填 |
| Ollama | `ollama_chat/<model>`(建議)/ `ollama/<model>`(舊端點) | 預設 `http://localhost:11434` | 不需要 |
| 任意 OpenAI 相容 | `openai/<model>` | 必填參數 | 可用假 key |

LM Studio 與 Ollama 皆原生支援 `response_format` + JSON Schema——這是**後端解碼層的真約束**,§2 約束 2「約束層從 prompt 移到解碼」以此為據。兩件事不可混為一談:LiteLLM 的 `enable_json_schema_validation` 是**客戶端事後驗證**(生成完才驗,把靜默失敗變成顯式失敗,不是解碼約束);`supports_response_schema()` 是**靜態能力查表**,不保證「本地 server + 具體模型」組合的實際行為——啟動期應以一個小 schema 實測一次,不能只信查表。
