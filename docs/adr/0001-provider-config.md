# LLM 供應商設定:單一 YAML 分層合併,provider 與 model 分離

Copilot SDK 停用後改接 LiteLLM(支援 OpenRouter 雲端與 LM Studio / Ollama 本地端)。供應商設定(provider、model、api_base、API key)併入既有 YAML 設定系統,不另立第二份檔案或第二種格式;合併順序為 CLI flag > `--config` 指定檔 > `./hba.yaml`(專案層,放偏好)> `~/.config/hba/config.yaml`(機器層,放 key)> 內建預設,逐 key 淺合併,`env:` 區段於啟動時注入 `os.environ`(僅 home 層與 `--config` 顯式檔生效,見 Consequences)。

設定檔以 `provider` 與 `model` 兩個獨立 key 表達,**不採用** LiteLLM 原生的單一前綴字串(`openrouter/anthropic/claude-sonnet-4.5`)。無任何設定時快速失敗並印出雲端/本地兩種範例設定,**沒有預設模型**。

## Considered Options

**LiteLLM 原生單一字串**(`model: openrouter/anthropic/claude-sonnet-4.5`)——與 LiteLLM 文件零翻譯對應,但被否決,理由:

1. **Ollama 陷阱**:LiteLLM 的 `ollama/` 前綴走品質較差的 `/api/generate`,官方建議的是 `ollama_chat/`;使用者直覺會寫錯且無任何警告。分離式設計讓程式把 `provider: ollama` 靜默正規化為 `ollama_chat/`。
2. **啟動期驗證**:各 provider 連線需求不一(`lm_studio` 的 `api_base` 必填無預設、`openrouter` 必須有 `OPENROUTER_API_KEY`、`ollama` 皆免)。要在啟動時擋下設定缺漏而非在 pipeline 中途從 LiteLLM 深處炸出 connection error,程式必須知道 provider 是誰——收單一字串的第一步就是把前綴切回來,等於內部重新發明 provider 欄位。
3. **錯誤訊息品質**:前綴拼錯時原生字串的錯誤來自 LiteLLM 內部,難以理解;分離式可在邊界回報「未知 provider,支援清單如下」。

一句話:LiteLLM 字串是 provider + model 壓扁後的**線格式**,設定檔存**源格式**,壓扁是程式的事。

## Consequences

- 組合邏輯為 `f"{provider}/{model}"` 直通,僅已知特例(如 `ollama`)做正規化;未列舉的 provider 名稱原樣傳給 LiteLLM,**並印警告「未知 provider,已跳過啟動期驗證」**——LiteLLM 的全部 provider 皆可用,抽象層不構成鎖死,同時拼字錯誤不會靜默直通。
- `--model` flag 語意變更:只覆寫 model 部分,provider 沿用設定檔;另新增 `--provider` flag。`api_base` 與 key 不進 CLI。
- `env:` 注入**僅於 home 層與 `--config` 顯式指定檔生效**;專案層 `./hba.yaml` 出現 `env:` 時印警告並忽略。此為機制強制,理由:專案層若能設定環境變數(或搭配 `api_base` 導流端點),惡意專案檔即可把 home 層的 API key 送往攻擊者端點。同理,雲端 provider 的 `api_base` 來自專案層而 key 來自 home 層時,印明顯警告。殘留風險(已知並接受):警告可被忽略,key 仍會送往該端點;更硬的做法(拒絕執行 + 顯式 flag 放行)已考慮,暫維持警告,若實際出現誤用再升級。
- API key 落在 home 層設定檔屬慣例約束,`.gitignore` 需涵蓋 `hba.yaml`。
