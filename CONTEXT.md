# CONTEXT

本專案的領域詞彙表。輸出(issue 標題、測試名、重構提案)命名概念時,以此處定義為準。

## 詞彙

### 任務設定(Job Config)

「這一次轉碼要做什麼」的設定:輸入檔、VMAF 取樣、preview 秒數、迭代上限等。隨每次任務而變。

### 供應商設定(Provider Config)

「LLM 怎麼接」的設定:provider、model、api_base、API key。屬於機器/使用者層級,跨任務不變。與任務設定同屬一份 YAML 設定檔的不同區段,不是獨立檔案。

### 設定檔(Config File)

單一 YAML 格式,依序探索與合併:CLI flag > `--config` 指定檔 > `./hba.yaml`(專案層,放偏好)> `~/.config/hba/config.yaml`(機器層,放 key)> 內建預設。逐 key 淺合併。

### 上錨模型(Anchor Model)

Model swap 實驗中作為能力上界參照的雲端強模型。基線用它跑;本地模型的分數與它比較,以區分「瓶頸在模型」或「瓶頸在 harness」。

### 基線(Baseline)

在固定 harness 下,以上錨模型對 golden set 跑出的「參數 → VMAF → 檔案大小 → 耗時」紀錄。所有後續變更以「不退步於基線」為驗收條件。基線錨定的是「新 harness + 上錨模型」,與重構前的 Copilot 行為不可比——「有沒有比以前差」永久不可答。

### Golden Set

5–10 支代表性影片的固定評測集(動畫/實拍/高動態/低位元率/已壓過素材),取自公開測試片源,Phase B 建立。

### 參數搜尋迴圈(Parameter Search Loop)

以 preview 轉碼 + VMAF 量測反覆試探轉碼參數的迭代過程。每輪產出一個候選;由外部 verifier(VMAF)而非模型決定何時停止。

### 候選(Candidate)

參數搜尋迴圈中一輪的產出:(參數, VMAF 分數, 檔案大小)三元組。

### 達標(Qualified)

候選同時滿足兩個目標:VMAF 分數不低於品質門檻,**且**壓縮率不低於壓縮門檻。兩個門檻皆為設定項,不是固定常數。只滿足其一者不是達標。

### 最佳結果(Best Result)

三層選擇規則:①有達標候選 → 採用之(早退亦以達標判定,故此層至多一個);②無達標但有 VMAF 合格者 → 其中檔案最小者,標記「壓縮未達標」;③全部 VMAF 不合格 → VMAF 最高者,標記「品質未達標」。不是「最後一輪」,也不是「VMAF 最高」。
