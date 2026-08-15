# `hba config` CLI Help

```text
usage: hba config [-h] {init,show,validate,check} ...

管理與診斷 LLM provider 設定（四層合併：TARGET 最上層 > 專案層 ./hba.yaml > home 層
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

## TARGET 位置引數（四個子命令共用）

`init` / `show` / `validate` / `check` 都接受一個可選的位置引數 `TARGET`，用來指定設定檔位置，取代舊版的 `--project` / `--config` flag：

| TARGET 形式 | 判斷規則 | 語意 |
|---|---|---|
| 省略 | — | `init` 寫入 home 層 `~/.config/hba/config.yaml`；`show`/`validate`/`check` 走現行四層合併，不疊加最上層 |
| 目錄（如 `.`、`/some/dir`） | 現存目錄；或不存在但字串本身不像檔案 | 指向 `<目錄>/hba.yaml`，**專案層語意**：`env:` 區段不注入（比照 `./hba.yaml` 專案層的安全規則），出現時印警告 |
| `.yaml` / `.yml` 路徑 | 現存檔案；或不存在但副檔名符合 | **顯式檔語意**：`env:` 區段會注入，同舊版 `--config` 顯式檔規則 |

判斷順序：現存目錄 → 目錄語意；現存檔案（不論副檔名）→ 顯式檔語意；都不存在時依副檔名（`.yaml`/`.yml` → 顯式檔語意，否則 → 目錄語意）。

TARGET 指向的檔不存在時：`init` 正常建立（目錄不存在會 `mkdir -p`）；`show` 標示「不存在」；`validate`/`check` 視同該層省略，但會在輸出中標明。

無論哪種語意，TARGET 都疊加在**最上層**（home < project < TARGET），逐 key 覆寫前面的層。

## `hba config init`

```text
usage: hba config init [-h] [--force] [TARGET]

positional arguments:
  TARGET      設定檔位置（選填，省略＝寫入 home 層 ~/.config/hba/config.yaml）：目錄（如 . 或
              /path）＝該目錄下 hba.yaml，專案層語意（env: 不注入）；.yaml/.yml 路徑＝顯式檔語意（env:
              會注入）

options:
  -h, --help  show this help message and exit
  --force     目標檔已存在時直接覆寫，不詢問確認
```

互動式精靈，依序詢問：

1. **provider**：從 OpenRouter / LM Studio / Ollama / OpenAI 編號選擇（選單顯示人類可讀名稱；寫入設定檔的值一律是小寫字面值，如 `openrouter`）
2. **model**：必填，依 provider 提示範例（如 OpenRouter → `anthropic/claude-sonnet-4.5`）
3. **api_base**：`lm_studio` 必填（提示 `http://localhost:1234/v1`）；`ollama` / `openai` 選填；`openrouter` 不問
4. **API key**：僅雲端 provider（`openrouter`）且**非專案層語意**時詢問，寫入目標檔的 `env:` 區段；TARGET 為目錄語意時一律略過（該檔的 `env:` 會被忽略，見上方 TARGET 說明）

目標檔已存在且未帶 `--force` 時，會先印出現有內容並詢問 `[y/N]` 是否覆寫；輸入非 `y` 則取消，不變更檔案。

完成後印出下一步建議：`hba config validate`、`hba config check`。

範例：

```bash
# 互動式建立 home 層設定檔（機器層，適合放 API key）
hba config init

# 在目前目錄建立專案層設定檔 ./hba.yaml（不會問 API key）
hba config init .

# 建立一份可攜帶的顯式設定檔（可寫 API key，供 --config 或其他 TARGET 使用）
hba config init ./configs/staging.yaml
```

## `hba config show`

```text
usage: hba config show [-h] [TARGET]

positional arguments:
  TARGET      設定檔位置（選填，省略＝四層合併預設，不疊加最上層）：目錄（如 . 或 /path）＝該目錄下
              hba.yaml，專案層語意（env: 不注入）；.yaml/.yml 路徑＝顯式檔語意（env: 會注入）

options:
  -h, --help  show this help message and exit
```

輸出三個部分：

1. 各層設定檔路徑與是否存在（home / project / TARGET，若有指定；TARGET 那行同時標明目錄／顯式檔語意）
2. 合併後最終值：`provider` / `model` / `api_base`，每個 key 標註來源層（`[來源: home/project/target]`）；`provider` 額外附註顯示名稱（如 `openrouter（OpenRouter）`），未知 provider 只顯示字面值；缺的 key 顯示「（未設定）」
3. env 資訊：home 層與 TARGET（若為顯式檔語意）定義的變數名（值遮蔽，僅保留簡短前綴與末 4 碼，如 `sk-…abcd`）；TARGET 為目錄語意時，`env:` 區段的內容仍會列出但註明「不會注入」；以及若 provider 為雲端（如 `openrouter`），對應的 API key 環境變數目前在程序環境中是否已設定

範例輸出（省略 TARGET）：

```text
[hba config show]

設定檔層級：
  home    : /Users/you/.config/hba/config.yaml（存在）
  project : hba.yaml（不存在）

合併後最終值：
  provider: openrouter（OpenRouter）  [來源: home]
  model   : anthropic/claude-sonnet-4.5  [來源: home]
  api_base: （未設定）

env 資訊：
  home 層：
    OPENROUTER_API_KEY = sk-…abcd

  雲端 provider 'openrouter（OpenRouter）' 對應環境變數 OPENROUTER_API_KEY：已設定
```

## `hba config validate`

```text
usage: hba config validate [-h] [--task TASK_CONFIG] [TARGET]

positional arguments:
  TARGET              設定檔位置（選填，省略＝四層合併預設，不疊加最上層）：目錄（如 . 或 /path）＝該目錄下
                      hba.yaml，專案層語意（env: 不注入）；.yaml/.yml 路徑＝顯式檔語意（env: 會注入）

options:
  -h, --help          show this help message and exit
  --task TASK_CONFIG  順便驗證任務設定檔（flags/inputs，非 provider 設定）
```

靜態驗證（不呼叫 LLM），逐項印 `✓` / `✗` / `⚠` 與說明，最後印總結：

- 各層（home / project / TARGET）YAML 是否可解析（解析失敗 = `✗`；TARGET 指向的檔不存在視同省略，不算失敗）
- provider 與 model 是否齊備（缺 = `✗`，附完整引導訊息）
- provider 是否在已知清單（不在 = `⚠` 警告，非錯誤——會原樣傳給 LiteLLM）
- provider 為 `lm_studio` 時 api_base 是否已設定（缺 = `✗`）
- 專案層（`./hba.yaml` 或目錄語意的 TARGET）出現 `env:` 區段（= `⚠`，會被忽略）與雲端 provider 端點導流風險（= `⚠`）：沿用 `cli/provider_config.py` 既有的合併邏輯，警告會在合併階段一併印出
- 若帶入 `--task TASK_CONFIG`，一併驗證任務設定檔（flags/inputs），非白名單 key 印 `⚠`

**exit code**：任一項目標記 `✗` 時為 `1`，否則為 `0`（`⚠` 不影響 exit code）。

## `hba config check`

```text
usage: hba config check [-h] [--model MODEL] [--provider PROVIDER] [TARGET]

positional arguments:
  TARGET               設定檔位置（選填，省略＝四層合併預設，不疊加最上層）：目錄（如 . 或 /path）＝該目錄下
                       hba.yaml，專案層語意（env: 不注入）；.yaml/.yml 路徑＝顯式檔語意（env: 會注入）

options:
  -h, --help           show this help message and exit
  --model MODEL        覆寫設定檔中的 model
  --provider PROVIDER  覆寫設定檔中的 provider
```

線上健檢：組出模型字串與 api_base 後，實際呼叫 `litellm.completion`（極小 prompt `"ping"`、`max_tokens=8`、`timeout=30`），驗證 provider/model/api_base 真的可用——`hba config validate` 只做靜態檢查，無法發現「LM Studio 服務有跑但沒載入指定模型」這類問題，`check` 就是為此而生。

成功時印出 provider（附顯示名稱，如 `openrouter（OpenRouter）`）、model、api_base 與往返耗時；失敗時印出例外訊息與常見情境提示（key 無效、endpoint 不可達、LM Studio / Ollama 模型未載入等）。

**exit code**：健檢成功為 `0`，失敗（含設定不完整、呼叫例外）為 `1`。
