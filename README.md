# ETF网格罗盘

开源、可自托管的 **ETF 网格参数研究看板**。用来在历史行情上比较不同网格参数的超额表现，并生成可复制到券商条件单的配置说明。

> 作者公众号：**95后小韩**  
> 仓库：[`laofudev/95han-grid`](https://github.com/laofudev/95han-grid)  
> 定位：研究 / 学习工具，**不构成投资建议**，也不承诺收益。

English (short): self-hosted ETF grid research dashboard — ranking, backtests, copyable config sheets. For study only, not investment advice.

---

## 这是什么

面对「网格条件单该怎么设」这类问题，看板会在固定回测窗口内，对一组常见指数 / 行业 / 跨境 / 商品 ETF 做参数搜索与回测，并给出：

- **超额收益榜**：相对满仓持有的超额（Alpha）排序
- **日线 / 分时**两种模式
- **标的详情**：收益曲线、网格参数、配置单、交割单
- **每日交易信号回顾**
- **首日开盘锚点对照**（对照口径，不是主口径）

当前默认可编辑清单 **86 只** ETF（国债 511010、货币 511880 波动过小，已移出默认扫描池，自定义搜索仍可查）（见 `backend/app/config/scan_universe.json`），可自行增删。

## 能做什么

| 能力 | 说明 |
|---|---|
| 超额收益榜 | 按窗口内超额 Alpha 排序；整体收益为正的在前，整体收益为负的标「减少亏损」 |
| 日线稳健版 | 扶摇日线回测，适合对照券商日线网格条件单 |
| 分时高频版 | 新浪分钟线回测，观察日内网格成交节奏 |
| 标的详情 | 单只 ETF 的曲线、参数、分仓与收益模拟 |
| 配置单 | 可复制文本，开头为「【ETF网格罗盘配置单】」 |
| 交割单 | 回测窗内买卖明细 |
| 每日交易信号回顾 | 按日汇总买卖 / 观望 |
| 首日开盘锚点对照 | 与主口径「中枢锚点」并列展示的对照结果 |

措辞约定：参数是「当前约束下的候选组合」，**不用**「最优」「稳赚」「保本」等承诺收益的说法。

## 算法口径（简述）

- **主口径**：以价格中枢作网格锚点，在窗口内搜索买卖步长等参数，按超额 Alpha 选取展示用组合。
- **对照口径**：首日开盘锚点，用于对照，不替代主口径。
- **榜单分段**：
  1. 整体账户收益为正
  2. 整体收益 ≤ 0（标签「减少亏损」：超额只表示比满仓持有少亏，网格本身仍可能亏损）
  3. 回测失败
- 历史回测 **不代表** 未来表现；下破不自动补仓；允许输出「不建议开网」。

## 本地自托管

### 环境

- Python 3.10+
- Node.js 18+（仅在需要重新构建前端时）
- 扶摇行情 API Key（真实日线数据）；也可用内置示例数据跑通流程

### 配置

```bash
cp .env.example .env
# 编辑 .env，填写：
# FUYAO_API_KEY=你的扶摇 Key
# 可选：FUYAO_BASE_URL=https://fuyao.aicubes.cn
# 可选：PORT=8765
```

**不要**把真实 Key 提交到 Git，也不要写进结果目录或前端产物。仓库只保留空值的 `.env.example`。

### 安装与启动

```bash
cd etf-grid-dashboard   # 或克隆后的 95han-grid 目录
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 前端（首次或前端有改动时）
cd frontend && npm install && npm run build && cd ..

./scripts/run.sh
# 默认 http://127.0.0.1:8765
```

无 Key 时，在界面勾选「使用内置示例数据」即可本地演示；界面会明确标注示例数据。

### 测试与安全扫描

```bash
source .venv/bin/activate
export PYTHONPATH=.
pytest backend/tests -v
python scripts/security_scan.py
```

## 技术栈

- 后端：Python、FastAPI、pandas、Parquet
- 前端：React、Vite、TypeScript、Tailwind CSS、ECharts
- 交付：`frontend/dist` 由 FastAPI 同端口托管

## 目录提示

| 路径 | 说明 |
|---|---|
| `backend/app/product/` | 首页榜单、详情、配置单、交割单、信号等产品逻辑 |
| `backend/app/config/scan_universe.json` | 默认可编辑的 86 只 ETF 清单 |
| `frontend/` | 看板 UI |
| `scripts/run.sh` | 本地启动 |
| `scripts/security_scan.py` | 发布前密钥扫描 |
| `.cache/`、`results/` | 本地缓存与导出（已 gitignore） |

## 合规声明

本项目用于技术研究与投资者教育。使用前请独立核验交易规则、数据口径与费用，并根据自身情况作出判断。  
**不构成证券推荐、投资顾问服务或任何收益承诺。**

© 公众号「95后小韩」
