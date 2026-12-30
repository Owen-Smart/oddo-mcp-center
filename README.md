# ODDO－MCP Center (Odoo 18.0 Community)

專為 **Odoo 18.0 Community**（`https://www.wasaverse.zone`）打造的原生多 AI MCP 協作中心模組。

## 專案結構

- `addons/oddo_mcp_center/` — 可直接部署至雲端 Odoo 18.0 Community 的自訂模組（零外部 Python 套件依賴）
  - 預建 **3 組 MCP Streamable HTTP 連線**：`gemini`、`claude`、`gpt`（`/mcp/v1/<slug>`）
  - 內建 `Agent Registry`、`Shared Context Tasks`、`Collaboration Steps & Handoffs`、`Human Approval Queue (ERP Write Gate)`、`Audit Logs`
- `tests/test_mcp_protocol.py` — MCP JSON-RPC 2.0 協議與 Odoo 18 模組完整性自動化測試
- `scripts/test_mcp_live.py` — 部署至 `https://www.wasaverse.zone` 後的實機連線驗收腳本
- `DEPLOYMENT_WOOWTECH.md` — 給 woowtech 團隊的安裝、Nginx 設定與 Gemini / Claude / GPT 連線指南

## 本機驗證

```bash
python -m unittest discover -s tests -v
```
