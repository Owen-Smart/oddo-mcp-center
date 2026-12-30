# ODDO MCP Center 架構

- 對應版本：18.0.1.1.0
- 更新日期：2026-12-30
- 狀態：程式已完成，**尚未在 Odoo 上安裝或實測**

MCP Center 是安裝在 Odoo 18 Community 裡的模組。各家 AI 透過它查詢 Odoo 資料、共享任務；要修改 ERP 資料時，只能提出提案，由人核准後才執行。

## 1. 整體架構

```mermaid
flowchart LR
    subgraph clients["AI 用戶端"]
        gemini["Gemini"]
        claude["Claude"]
        gpt["GPT"]
    end

    proxy["反向代理<br/>HTTPS"]

    subgraph odoo["Odoo 18 Community"]
        subgraph center["MCP Center 模組"]
            endpoint["MCP 端點<br/>/mcp/v1/名稱"]
            guard["檢查<br/>金鑰、頻率、功能開關"]
            read["ERP 查詢工具<br/>模型白名單"]
            collab["協作任務<br/>共享脈絡與交接"]
            queue["寫入提案<br/>待人工核准"]
            audit["稽核紀錄"]
        end
        erp[("ERP 資料")]
    end

    manager["MCP Manager<br/>真人"]

    gemini --> proxy
    claude --> proxy
    gpt --> proxy
    proxy --> endpoint --> guard
    guard --> read
    guard --> collab
    guard --> queue
    guard --> audit
    read -->|"以執行帳號的權限讀取"| erp
    manager -->|"核准或拒絕"| queue
    queue -->|"核准後，以執行帳號的權限寫入"| erp
```

## 2. 查詢資料的流程

```mermaid
sequenceDiagram
    participant AI
    participant MCP as MCP Center
    participant ERP as Odoo 資料

    AI->>MCP: 查詢請求與 Bearer Token
    MCP->>MCP: 驗證金鑰與呼叫頻率
    MCP->>MCP: 檢查模型與欄位路徑是否在白名單
    alt 檢查未通過
        MCP-->>AI: 拒絕並說明原因
    else 檢查通過
        MCP->>ERP: 以執行帳號的權限查詢
        ERP-->>MCP: 該帳號看得到的資料
        MCP-->>AI: 回傳結果（有筆數上限）
    end
    MCP->>MCP: 寫入稽核紀錄
```

## 3. 修改資料的流程

```mermaid
sequenceDiagram
    participant AI
    participant MCP as MCP Center
    participant M as MCP Manager
    participant ERP as Odoo 資料

    AI->>MCP: 提出新增或修改提案
    MCP->>MCP: 儲存為待核准，ERP 資料不變
    MCP->>M: 建立待辦通知
    alt 拒絕
        M->>MCP: 拒絕
        MCP->>MCP: 狀態改為已拒絕
    else 核准
        M->>MCP: 核准
        MCP->>ERP: 以執行帳號的權限寫入
        alt 寫入成功
            MCP->>MCP: 狀態改為已執行
        else 寫入失敗
            MCP->>MCP: 復原未完成的變更，狀態改為失敗
        end
    end
```

AI 不提供刪除資料的工具，提案也只支援新增與修改。

## 4. 角色與權限

| 角色 | 可以做 | 不可以做 |
|---|---|---|
| AI 連線 | 查詢白名單模型、建立與交接任務、提出寫入提案 | 直接寫入 ERP、刪除 ERP 資料、核准提案 |
| 執行帳號（技術帳號） | 決定 AI 查詢與核准後寫入的權限範圍 | 具備管理員權限 |
| MCP User | 查看連線、管理協作任務、查看提案 | 核准提案、查看金鑰與稽核紀錄 |
| MCP Manager | 管理連線與金鑰、核准或拒絕提案、查看稽核紀錄 | 修改提案內容、刪除稽核紀錄 |

一般 Odoo 使用者沒有上述權限，看不到 MCP Center 選單。

## 5. 主要資料

```mermaid
erDiagram
    AGENT ||--o{ STEP : "提交"
    AGENT ||--o{ PROPOSAL : "提出"
    AGENT ||--o{ AUDIT_LOG : "產生"
    AGENT }o--o{ TASK : "參與"
    TASK ||--o{ STEP : "包含"
    TASK |o--o{ PROPOSAL : "關聯"
```

| 名稱 | Odoo 模型 | 用途 |
|---|---|---|
| AGENT | `oddo.mcp.agent` | 每個 AI 的連線、金鑰與權限設定 |
| TASK | `oddo.mcp.task` | 多個 AI 共用的協作任務 |
| STEP | `oddo.mcp.step` | 每一輪的分析、審查或交接 |
| PROPOSAL | `oddo.mcp.proposal` | 等待人工核准的 ERP 寫入 |
| AUDIT_LOG | `oddo.mcp.audit.log` | 每次呼叫的紀錄，預設保留 180 天 |

## 6. 已知限制

- **管不到既有的外部 MCP Server。** 它直接以管理員身分連進 Odoo，不經過本模組的白名單、核准與稽核。處理方式見[後續規劃](roadmap.md)。
- **金鑰以明文存在 Odoo 資料庫**，MCP Manager 與能存取資料庫或備份的人都看得到。
- **每月預算僅供參考**，費用由 AI 自行回報，超過時不會自動停用。
- **部分 AI 用戶端可能無法使用自訂 Header 驗證**，需要逐一實測。
