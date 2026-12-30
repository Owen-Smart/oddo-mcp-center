# ODDO－MCP Center 部署與連線手冊（Odoo 18.0 Community / woowtech 交接版）

本文件提供給 **woowtech 維運團隊** 與 **內部管理員**，將 `oddo_mcp_center` 模組部署至公司的雲端 Odoo 18.0 Community 主機（`wassa-odoo.woowtech.io` / `https://www.wasaverse.zone`），並完成 **Gemini、Claude、GPT** 三組 MCP 連線。

---

## 一、交給 woowtech 的部署需求（零外部 Python 套件依賴）

`oddo_mcp_center` 專為 **Odoo 18.0 Community (`18.0-20260926`)** 設計：
- **僅依賴 Odoo Community 原生模組**：`base`、`mail`（不依賴任何 Enterprise / Studio 模組）。
- **零外部 pip 套件依賴**：完全使用 Python 標準函式庫與 Odoo 內建 `http.Controller`，不需修改 `requirements.txt` 或重編 Docker Image。

### 1. 放置模組與安裝（版本 18.0.1.1.0）

> 正式站有 POS 營運中。**請先在測試資料庫完成安裝與驗收，再於打烊時段安裝正式站。** 重啟 Odoo 會造成短暫中斷。

**A. 測試站**
1. 將正式資料庫與 filestore 複製成測試資料庫，並停用測試站的寄信、LINE、金流與排程，避免對外送出訊息。
2. 解壓 `oddo_mcp_center_v18.0.1.1.0.zip`，將 `oddo_mcp_center` 放到測試站的自訂 addons 路徑。
3. 安裝並確認 log 沒有 ERROR（指令路徑請依實際主機調整）：
   ```bash
   odoo -c <測試站設定檔> -d <測試資料庫> -i oddo_mcp_center --stop-after-init
   ```
4. 完成下方「驗收清單」。

**B. 正式站**
1. 備份正式資料庫、filestore 與自訂 addons 目錄，並確認備份可還原。
2. 將同一份模組放入 addons 路徑，**不要覆蓋任何既有的 `wassa_*` / `woow_*` 模組**。
3. 重啟 Odoo → 更新應用程式清單 → 安裝 **ODDO MCP Center**。只安裝這個模組，不要使用 `-u all`。
4. 確認 POS、網站、LINE 與電子發票正常。

**C. 驗收清單**
- [ ] 沒有 token 或 token 錯誤時回傳 401。
- [ ] 未列入白名單的模型無法查詢。
- [ ] AI 提出寫入後，ERP 資料不變；Manager 核准後才寫入。
- [ ] 只有 User 權限的人看不到核准按鈕，也不能透過 RPC 核准。
- [ ] 核准一筆會失敗的提案，狀態顯示 Execution Failed，且 ERP 沒有殘留變更。
- [ ] 一般使用者（沒有 MCP 權限）看不到 MCP Center 選單。

**D. 復原**
- 暫停單一 AI：將該連線設為停用（Active 關閉），立即生效。
- 整個移除：在「應用程式」解除安裝本模組（會刪除 MCP Center 自己的任務、提案與稽核資料）。AI 已核准寫入的 ERP 資料不會自動復原。

### 2. Nginx / 反向代理確認（給 woowtech）
確認 `https://www.wasaverse.zone` 的反向代理規則會將 `/mcp/v1/` 正常轉發至 Odoo，且**保留以下 HTTP Header**：
- `Authorization`（非常重要！部分反向代理預設會過濾或覆寫）
- `X-API-Key`
- `MCP-Protocol-Version`
- `X-Forwarded-For`

建議 Nginx 參考片段：
```nginx
location /mcp/v1/ {
    proxy_pass http://odoo_upstream;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Authorization $http_authorization;
    proxy_read_timeout 120s;
}
```
> 若 Odoo 伺服器託管多個資料庫，請確認 `dbfilter` 已將 `www.wasaverse.zone` 正確對應至目標資料庫（`auth='public'` 路由會自動依域名綁定資料庫）。

---

## 二、安裝後安全初始化（在 Odoo 後台設定）

安裝完成後，主選單會出現 **`MCP Center`**，並已預先建立 **3 組獨立 MCP 連線**：

| 連線名稱 | Endpoint URL | 預設協作角色 |
| :--- | :--- | :--- |
| **Gemini MCP Connection** | `https://www.wasaverse.zone/mcp/v1/gemini` | 簡報架構、視覺內容規劃、跨文件資料彙整 |
| **Claude MCP Connection** | `https://www.wasaverse.zone/mcp/v1/claude` | 技術可行性評估、系統架構設計、邏輯與文件嚴格審查 |
| **GPT MCP Connection** | `https://www.wasaverse.zone/mcp/v1/gpt` | 商業策略規劃、客戶需求分析、商業模式與執行計畫 |

### 強烈建議的最小權限設定步驟
1. **建立專用技術帳號**：在 Odoo「設定 → 使用者」建立一個非管理員帳號（例如 `mcp.bot@wasaverse.zone`），只給予必要業務模組的權限。模組會拒絕具有「存取權限」或「設定」管理權限的帳號。
   - 只查詢：給唯讀權限即可。
   - 需要核准後寫入：該帳號必須對目標模型有寫入權限，因為核准後是以它的權限執行。
2. **設定 3 組連線權限**：進入 `MCP Center → MCP Connections (Gemini / Claude / GPT)`，逐一點開 3 筆連線：
   - 在 **Permissions & Governance** 分頁指派 `Execution Odoo User` = 剛建立的技術帳號。
   - 在 **Allowed ERP Models (Whitelist)** 只勾選允許 AI 查詢的模型（例如 `res.partner`、`crm.lead`、`sale.order`、`project.project`、`project.task`）。
   - 保持 `Allow Write Proposals (HITL)` 開啟：AI **永遠無法直接寫入**正式 ERP 資料，只能送出變更提案至 **`Human Approval Queue`**，由人工點選「Approve & Execute in Odoo」後才會執行。
3. **指定核准人**：在 **Permissions & Governance** 設定 `Human Approver`（必須具備 MCP Center Manager 權限）。未設定時由主要管理員接收待辦。
4. **複製各組 Bearer Token / 設定檔**：切換至 **Client Config (Copy to Gemini / Claude / GPT)** 分頁，即可直接一鍵複製該連線專屬的 `Authorization: Bearer omcp_...` 與 JSON 設定。

---

## 三、3 組 AI 用戶端連線方式

三組連線皆採用標準 **MCP Streamable HTTP**（支援 `2025-06-18` / `2025-03-26` / `2024-11-05`），直接從 Odoo 的「Client Config」分頁複製對應 JSON 即可：

### 1. Gemini（Gemini CLI / Antigravity MCP 設定）
```json
{
  "mcpServers": {
    "oddo-mcp-gemini": {
      "type": "http",
      "url": "https://www.wasaverse.zone/mcp/v1/gemini",
      "headers": {
        "Authorization": "Bearer <從 Odoo Gemini 連線複製>"
      }
    }
  }
}
```

### 2. Claude（Claude Code / Claude Desktop Remote MCP）
```json
{
  "mcpServers": {
    "oddo-mcp-claude": {
      "type": "http",
      "url": "https://www.wasaverse.zone/mcp/v1/claude",
      "headers": {
        "Authorization": "Bearer <從 Odoo Claude 連線複製>"
      }
    }
  }
}
```

### 3. GPT（ChatGPT MCP Connector / OpenAI Responses API Remote MCP）
- **Server URL**：`https://www.wasaverse.zone/mcp/v1/gpt`
- **Authentication**：Custom Header `Authorization: Bearer <從 Odoo GPT 連線複製>`（或 `X-API-Key: <token>`）
- 注意：ChatGPT 網頁版的連接器可能只接受 OAuth 或無驗證，未必能填自訂 Header，請先實測。可自訂 Header 的 API 用戶端不受此限。

---

## 四、上線後一鍵驗收測試

部署完成後，在本機執行附帶的驗收腳本（不需額外安裝套件）：

```bash
python scripts/test_mcp_live.py \
  --base-url https://www.wasaverse.zone \
  --slug gemini \
  --token omcp_gemini_你的金鑰 \
  --create-demo-task
```

接著分別讓 **GPT**、**Claude**、**Gemini** 連線到各自的端點，即可實測完整多 AI 協作流程：
1. **GPT** 呼叫 `mcp_get_task_context` 讀取任務與 `odoo_search_read` 查詢客戶／專案資料 → 呼叫 `mcp_submit_step(..., handoff_to="claude")` 提交商業策略草稿並交棒給 Claude。
2. **Claude** 呼叫 `mcp_list_tasks(assigned_to_me=True)` 接手審查 → 呼叫 `mcp_submit_step(step_type="review", ..., handoff_to="gemini")` 提出技術可行性審查意見並交棒給 Gemini（若有分歧可標記 `step_type="dispute"`）。
3. **Gemini** 彙整簡報架構與成果 → 呼叫 `mcp_request_approval` 送出人工核准 → 您在 Odoo 的 **`Collaboration Tasks`** 與 **`Human Approval Queue`** 介面直接審閱並核准！
