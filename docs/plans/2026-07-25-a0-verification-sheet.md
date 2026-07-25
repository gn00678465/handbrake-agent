# A0 驗證執行單

> **給執行人員**：本單用來驗證 A0（Copilot SDK → LiteLLM 的純傳輸層移植）是否確實完成。
>
> **你的工作是「驗證並記錄」，不是「修復」。** 任何一項 FAIL 都照實記錄、不要動手改程式碼或改測試期望值，然後依 §5 回報。改動會破壞後續 Phase B 基線的歸因能力。
>
> - 預計耗時：靜態驗證約 5 分鐘（Part 1–2）＋端到端約 10–20 分鐘（Part 3）
> - 背景文件（不必先讀）：[`2026-07-25-a0-signoff.md`](./2026-07-25-a0-signoff.md)

---

## 0. 前置準備

| 項目 | 內容 |
|---|---|
| 工作目錄 | `/Users/madao/Desktop/projects/handbrake-agent` |
| 驗證範圍 | commit `a10e0b2` … `4b4cd38` |
| Part 1–2 需要 | 只需本機環境（`uv` 已安裝），**不需**網路與 API key |
| Part 3 額外需要 | OpenRouter API key、一支 **2 分鐘以內**的測試影片（非 H.265 編碼）、ffmpeg / ffprobe |

**兩個預期出現、不算失敗的雜訊**，看到請忽略：

1. `warning: The 'tool.uv.dev-dependencies' field ... is deprecated` —— 已知待辦，非 A0 問題。
2. `uv run black --check ...` 會回 `Failed to spawn: black` —— `black` 未安裝，已知待辦，**不列入本單判定**。

---

## 1. Part 1：靜態驗證（不需 API key）

先跑這一段。**P0-1 或 P0-2 FAIL 就停止，不要繼續。**

### 快速執行（一次跑完，自動印 PASS/FAIL）

```bash
cd /Users/madao/Desktop/projects/handbrake-agent

chk(){ if eval "$2"; then echo "PASS  $1"; else echo "FAIL  $1"; fi; }

chk "P1-1 測試全綠（94 passed）"      'uv run pytest tests/ -q 2>/dev/null | grep -q "94 passed"'
chk "P1-2 ruff 無問題"               'uv run ruff check main.py cli/ tools/ tests/ 2>/dev/null | grep -q "All checks passed"'
chk "P1-3 copilot 套件已卸除"         '! uv run python -c "import copilot" 2>/dev/null'
chk "P1-4 依賴無 copilot 殘留"        '! grep -rqn copilot requirements.txt pyproject.toml apm.yml'
chk "P1-5 test_copilot.py 已刪除"     '! test -e test_copilot.py'
chk "P1-6 ai_analyzer 改用 litellm"   'grep -q "^import litellm" tools/ai_analyzer.py'
chk "P1-7 fallback 計數 API 存在"     'grep -q "def get_fallback_count" tools/ai_analyzer.py && grep -q "def reset_fallback_count" tools/ai_analyzer.py'
chk "P1-8 provider 解析模組存在"      'test -f cli/provider_config.py && test -f tests/test_provider_config.py'
chk "P1-9 ollama 正規化存在"          'grep -q "ollama_chat" cli/provider_config.py'
chk "P1-10 litellm 版本已鎖定"        'grep -q "^litellm==" requirements.lock'
```

### 逐項說明（若上面有 FAIL，對照此表確認）

| # | 指令 | 期望輸出 | 結果 |
|---|---|---|---|
| P1-1 | `uv run pytest tests/ -q` | 結尾為 `94 passed`（數字須恰為 94；更多或更少都記 FAIL 並記下實際數字） | ☐ PASS ☐ FAIL |
| P1-2 | `uv run ruff check main.py cli/ tools/ tests/` | `All checks passed!` | ☐ PASS ☐ FAIL |
| P1-3 | `uv run python -c "import copilot"` | 拋 `ModuleNotFoundError: No module named 'copilot'` | ☐ PASS ☐ FAIL |
| P1-4 | `grep -rn copilot requirements.txt pyproject.toml apm.yml` | **無輸出** | ☐ PASS ☐ FAIL |
| P1-5 | `ls test_copilot.py` | `No such file or directory` | ☐ PASS ☐ FAIL |
| P1-6 | `head -6 tools/ai_analyzer.py` | 含 `import litellm`，且**不含** `from copilot import` | ☐ PASS ☐ FAIL |
| P1-7 | `grep -n "def get_fallback_count\|def reset_fallback_count" tools/ai_analyzer.py` | 兩行（約 11 與 16 行） | ☐ PASS ☐ FAIL |
| P1-8 | `ls cli/provider_config.py tests/test_provider_config.py` | 兩個檔案都存在 | ☐ PASS ☐ FAIL |
| P1-9 | `grep -n ollama_chat cli/provider_config.py` | 至少一行（`ollama` → `ollama_chat` 的正規化表） | ☐ PASS ☐ FAIL |
| P1-10 | `grep -n "^litellm==" requirements.lock` | `litellm==1.93.0`（版本號不同請記下實際值） | ☐ PASS ☐ FAIL |

---

## 2. Part 2：移植完整性（git 證據）

這一段驗證「忠實移植」。**三項必須全部 PASS**，任一 FAIL 表示 prompt 或解析行為可能已被改動，A0 不成立。

```bash
cd /Users/madao/Desktop/projects/handbrake-agent

echo "--- P2-1 測試是否先於實作 ---"
git log --format="%h %s" a10e0b2~1..HEAD | tail -1

echo "--- P2-2 snapshot 常數是否被刪改 ---"
git diff a10e0b2..HEAD --stat -- tests/test_ai_analyzer.py

echo "--- P2-3 snapshot 是否為全字串比對 ---"
grep -c "assert prompt == PROMPT_" tests/test_ai_analyzer.py

echo "--- P2-4 provider 解析的呼叫點 ---"
grep -n "_resolve_provider" main.py
```

| # | 期望輸出 | 判定要點 | 結果 |
|---|---|---|---|
| P2-1 | `a10e0b2 test(analyzer): 新增 prompt 組裝與回應解析的 characterization 測試` | 這一行必須是**範圍內最早**的 commit。若最早是 `refactor` 或 `build`，表示測試是事後補的，A0 的「忠實」無從證明 → FAIL | ☐ PASS ☐ FAIL |
| P2-2 | `1 file changed, 54 insertions(+)` | **必須只有 `insertions(+)`，不得出現任何 `deletions(-)`**。有 deletion 就代表既有 snapshot 被動過 → FAIL（記下實際數字） | ☐ PASS ☐ FAIL |
| P2-3 | `5` | 須 ≥ 5。若為 0 表示改用片段比對（`in`）而非全字串（`==`）→ FAIL | ☐ PASS ☐ FAIL |
| P2-4 | 三行：`475`、`508`、`666` | `508` 是函式定義，`475`（run 子命令）與 `666`（legacy 模式）是兩個呼叫點。**只出現 508 + 一個呼叫點 → FAIL**（表示有一條 CLI 路徑沒接上 provider 解析） | ☐ PASS ☐ FAIL |

---

## 3. Part 3：端到端實跑（需 API key）

**這是本單最重要的一項。** Part 1–2 全部 PASS 也不代表真實端點能通——傳輸層換掉後的連線行為只有實跑會現形。

### 3.1 準備設定檔

建立 `~/.config/hba/config.yaml`：

```yaml
provider: openrouter
model: anthropic/claude-sonnet-4.5
```

設定 API key（A0 階段 key 一律由環境變數提供，**不要**寫進設定檔）：

```bash
export OPENROUTER_API_KEY='<你的 key>'
```

### 3.2 執行

```bash
cd /Users/madao/Desktop/projects/handbrake-agent
uv run main.py <你的短片>.mp4 --preview --vmaf --yes 2>&1 | tee /tmp/a0-e2e.log
```

測試影片要求：**時長 2 分鐘以內**、**編碼非 H.265/HEVC**（若已是 H.265，程式會在 `[1/5]` 直接跳過，測不到任何東西）。

### 3.3 判定

| # | 檢查 | 期望 | 結果 |
|---|---|---|---|
| P3-1 | `[2/5]` 那行印出的模型名稱 | 是**組合後的完整字串** `openrouter/anthropic/claude-sonnet-4.5`，不是 `anthropic/claude-sonnet-4.5`、也不是 `gpt5-mini` | ☐ PASS ☐ FAIL |
| P3-2 | `grep -c "WARN" /tmp/a0-e2e.log` | **`0`**。出現 `[WARN] 無法解析 AI 回應` 或 `[WARN] 解析錯誤` 表示觸發了 fallback，回傳的是預設參數而非模型建議 → FAIL | ☐ PASS ☐ FAIL |
| P3-3 | 輸出的 `CRF:` 值 | 介於 **18–28** | ☐ PASS ☐ FAIL |
| P3-4 | 輸出的 `Preset:` 值 | 在 `ultrafast / superfast / veryfast / faster / fast / medium / slow / slower / veryslow` 之中 | ☐ PASS ☐ FAIL |
| P3-5 | `[3/5]` 轉碼 | 進度條跑到 100%，無 ffmpeg / HandBrake 錯誤 | ☐ PASS ☐ FAIL |
| P3-6 | `[4/5]` 品質驗證 | 印出 VMAF 分數（數值高低不判定，**有分數**即 PASS） | ☐ PASS ☐ FAIL |
| P3-7 | `[5/5]` 結果 | 印出原始／新檔大小與壓縮率 | ☐ PASS ☐ FAIL |

### 3.4 追加：錯誤路徑抽驗（可選但建議）

確認 API 失敗時**不會**靜默吃掉：

```bash
OPENROUTER_API_KEY='invalid-key-for-test' uv run main.py <你的短片>.mp4 --preview --vmaf --yes 2>&1 | tail -20
```

| # | 期望 | 結果 |
|---|---|---|
| P3-8 | 印出 `AI 分析失敗:` 並中止（**不可**印 `使用預設參數` 後繼續轉碼） | ☐ PASS ☐ FAIL |

---

## 4. 不列入本單的已知待辦

以下**不是** A0 的問題，看到請勿記為 FAIL，也勿順手修：

- `black` 未安裝（`uv run black --check` 無法執行）
- `pyproject.toml` 的 `tool.uv.dev-dependencies` 已棄用（每次 `uv run` 的 warning）
- `tools/ai_analyzer.py` 與 `main.py` 仍有 `"gpt5-mini"` / `"gpt-5-mini"` 預設值 → 屬「A 其餘」
- 靜默 fallback 仍存在（回傳 CRF 23）→ 屬「A 其餘」，A0 刻意保留
- `git status` 有 4 個未 staged 的刪除（`.agents/skills/handoff/SKILL.md`、`.claude/skills/handoff/SKILL.md`、`.gemini/settings.json`、`skills-lock.json`）→ 與 A0 無關

---

## 5. 回報

複製以下表格填寫後回報。**FAIL 項目請附上實際輸出的原文**（不要摘要、不要翻譯）。

```
A0 驗證回報
執行人員：
執行日期：
git HEAD：            （執行 `git rev-parse --short HEAD`）

Part 1 靜態驗證      PASS ___ / 10    FAIL 項目編號：
Part 2 移植完整性    PASS ___ / 4     FAIL 項目編號：
Part 3 端到端        PASS ___ / 7     FAIL 項目編號：
Part 3.4 錯誤路徑    ☐ PASS ☐ FAIL ☐ 未執行

測試影片：檔名／時長／原始編碼＝
P1-1 實際測試數：
P1-10 實際 litellm 版本：
P2-2 實際 diff 統計：
P3-1 實際印出的模型字串：

FAIL 詳情（每項附完整原文輸出）：


整體結論：☐ A0 通過  ☐ A0 未通過
```

### 判定規則

| 情況 | 結論 |
|---|---|
| Part 1、2、3 全部 PASS | **A0 通過**，可開始 Phase B |
| Part 2 任一 FAIL | **A0 未通過**。移植完整性不成立，須退回重做，不得進 Phase B |
| Part 3 任一 FAIL | **A0 未通過**。回報後由負責人判斷是設定問題或移植問題 |
| 僅 Part 1 的 P1-1 測試數不符（其餘皆 PASS） | 記為 FAIL 並回報實際數字；可能是有人新增測試，由負責人確認 |
