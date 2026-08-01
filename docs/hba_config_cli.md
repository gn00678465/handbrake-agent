# `hba config` CLI Help

```text
usage: hba config [-h] {init,show,validate,check} ...

管理與診斷 LLM provider 設定（四層合併：CLI flag > --config 顯式檔 > 專案層 ./hba.yaml > home 層
~/.config/hba/config.yaml）

positional arguments:
  {init,show,validate,check}
    init                互動式建立設定檔
    show                顯示各層檔案狀態、合併後最終值與 env 資訊
    validate            靜態驗證設定檔，不呼叫 LLM
    check               實際呼叫 LLM 健檢，驗證 provider/model/api_base 可用

options:
  -h, --help            show this help message and exit
```

不帶子命令執行 `hba config` 會印出以上 help 並直接結束（exit code 0）。

## `hba config init`

```text
usage: hba config init [-h] [--project] [--force]

options:
  -h, --help  show this help message and exit
  --project   寫入專案層 ./hba.yaml（預設寫入 home 層 ~/.config/hba/config.yaml）
  --force     目標檔已存在時直接覆寫，不詢問確認
```

互動式精靈，依序詢問：

1. **provider**：從 `openrouter` / `lm_studio` / `ollama` / `openai` 編號選擇
2. **model**：必填，依 provider 提示範例（如 openrouter → `anthropic/claude-sonnet-4.5`）
3. **api_base**：`lm_studio` 必填（提示 `http://localhost:1234/v1`）；`ollama` / `openai` 選填；`openrouter` 不問
4. **API key**：僅雲端 provider（`openrouter`）詢問，寫入 home 層設定檔的 `env:` 區段；`--project` 模式一律略過（專案層 `env:` 會被忽略，見下方安全機制）

目標檔已存在且未帶 `--force` 時，會先印出現有內容並詢問 `[y/N]` 是否覆寫；輸入非 `y` 則取消，不變更檔案。

完成後印出下一步建議：`hba config validate`、`hba config check`。

## `hba config show`

```text
usage: hba config show [-h] [--config CONFIG_YAML]

options:
  -h, --help            show this help message and exit
  --config CONFIG_YAML  一併檢視 --config 顯式檔的合併結果
```

輸出三個部分：

1. 各層設定檔路徑與是否存在（home / project / `--config` 顯式檔，若有指定）
2. 合併後最終值：`provider` / `model` / `api_base`，每個 key 標註來源層（`[來源: home/project/explicit]`）；缺的 key 顯示「（未設定）」
3. env 資訊：home 層與顯式檔 `env:` 區段定義的變數名（值遮蔽，僅保留簡短前綴與末 4 碼，如 `sk-…abcd`）；以及若 provider 為雲端（如 `openrouter`），對應的 API key 環境變數目前在程序環境中是否已設定

範例輸出：

```text
[hba config show]

設定檔層級：
  home    : /Users/you/.config/hba/config.yaml（存在）
  project : hba.yaml（不存在）

合併後最終值：
  provider: openrouter  [來源: home]
  model   : anthropic/claude-sonnet-4.5  [來源: home]
  api_base: （未設定）

env 資訊：
  home 層：
    OPENROUTER_API_KEY = sk-…abcd

  雲端 provider 'openrouter' 對應環境變數 OPENROUTER_API_KEY：已設定
```

## `hba config validate`

```text
usage: hba config validate [-h] [--config CONFIG_YAML] [TASK_CONFIG]

positional arguments:
  TASK_CONFIG           順便驗證任務設定檔（flags/inputs，非 provider 設定）

options:
  -h, --help            show this help message and exit
  --config CONFIG_YAML  一併驗證 --config 顯式檔
```

靜態驗證（不呼叫 LLM），逐項印 `✓` / `✗` / `⚠` 與說明，最後印總結：

- 各層 YAML 是否可解析（解析失敗 = `✗`）
- provider 與 model 是否齊備（缺 = `✗`，附完整引導訊息）
- provider 是否在已知清單（不在 = `⚠` 警告，非錯誤——會原樣傳給 LiteLLM）
- provider 為 `lm_studio` 時 api_base 是否已設定（缺 = `✗`）
- 專案層出現 `env:` 區段（= `⚠`，會被忽略）與雲端 provider 端點導流風險（= `⚠`）：沿用 `cli/provider_config.py` 既有的合併邏輯，警告會在合併階段一併印出
- 若帶入 `TASK_CONFIG` 位置引數，一併驗證任務設定檔（flags/inputs），非白名單 key 印 `⚠`

**exit code**：任一項目標記 `✗` 時為 `1`，否則為 `0`（`⚠` 不影響 exit code）。

## `hba config check`

```text
usage: hba config check [-h] [--config CONFIG_YAML] [--model MODEL]
                        [--provider PROVIDER]

options:
  -h, --help            show this help message and exit
  --config CONFIG_YAML  使用 --config 顯式檔的設定送出健檢
  --model MODEL         覆寫設定檔中的 model
  --provider PROVIDER   覆寫設定檔中的 provider
```

線上健檢：組出模型字串與 api_base 後，實際呼叫 `litellm.completion`（極小 prompt `"ping"`、`max_tokens=8`、`timeout=30`），驗證 provider/model/api_base 真的可用——`hba config validate` 只做靜態檢查，無法發現「LM Studio 服務有跑但沒載入指定模型」這類問題，`check` 就是為此而生。

成功時印出 provider/model、api_base 與往返耗時；失敗時印出例外訊息與常見情境提示（key 無效、endpoint 不可達、LM Studio / Ollama 模型未載入等）。

**exit code**：健檢成功為 `0`，失敗（含設定不完整、呼叫例外）為 `1`。
