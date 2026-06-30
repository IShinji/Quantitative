# 终极打板策略决策系统（ULTIMATE-FUSION V12）

> 面向 A 股短线打板交易的全流程决策辅助系统 · Quant-Driven Limit-Up Strategy Cockpit

## 一、项目定位

**面向 A 股短线打板交易的全流程决策辅助系统**。以 Tushare Pro 实时行情数据为底座，结合量化概率模型、游资席位追踪、六维因子打分与历史回测，自动化生成「次日连板潜力评估 + S 级情景化操盘预案 + PDF 深度研报」，服务于打板选手的盘中决策与盘后复盘。

---

## 二、技术架构

| 层级 | 技术栈 |
|------|--------|
| 前端 | 原生 HTML / CSS / JavaScript，引入 Chart.js 图表、marked.js Markdown 渲染 |
| 后端 | Python 3 + Flask（单文件 `backend/app.py`，1826 行），Flask-CORS 跨域 |
| 数据源 | **可切换**：Tushare Pro（默认）或 AKShare（免费，无需 token）。统一经 `backend/datasource.py` 适配层，列名/单位对齐，业务层无感知。接口：stock_basic / daily / daily_basic / limit_list_d / top_list / moneyflow / limit_cpt_list / hm_list / trade_cal |
| 计算 | Pandas / NumPy，六维加权评分 + Sigmoid 概率映射 |
| 调度 | APScheduler（BackgroundScheduler，守护进程模式） + ThreadPoolExecutor |
| 报告 | ReportLab 生成 PDF，注册宋体（simsun.ttf）保障中文显示 |
| 缓存 | JSON 列表缓存（cache.json） + 单股日线 CSV 缓存（backend/daily_cache/） + 进程内内存缓存 |

后端入口：`app.run(host='0.0.0.0', port=8008)`，可通过 `python app.py test` 进入接口连通性自检。

---

## 三、核心功能模块

### 1. 智能候选池（Today's Candidates）

- **数据源**：`pro.limit_list_d`（每日涨跌停），叠加最强板块 `pro.limit_cpt_list`。
- **概率模型 V6**：六维加权评分 —— 上涨动能 / 封单强度 / 市场人气 / 形态溢价 / 资金结构 / 题材驱动，首板与连板采用**动态权重**（首板偏题材与资金，连板偏动能与封单），Sigmoid 函数映射为 0–100 的次日连板概率。
- **后台任务**：`fetch_and_calculate_data()` 异步执行，实时更新 `JOB_STATE`（`is_running / progress / total / message`），前端轮询 `GET /api/job_status` 拉取进度条。
- **手动添加**：`POST /api/add_stock` 支持任意个股（不限是否涨停）进入候选池。

### 2. 个股深度诊断（Stock Analysis）

- 输入支持：**6 位代码 / 带后缀 ts_code / 中文名称** 三种方式，通过启动时载入的 `ALL_STOCKS_DF` 完成映射。
- 一次请求汇聚六大子分析：
  - **封板质量**（`analyze_sealing_quality`）—— 封单/流通市值 + 振幅反向指标，S/A/B/C 分级。
  - **攻击波能量熵**（`analyze_attack_entropy_daily_v2`）—— 振幅 + 换手 + 开板次数三维评分。
  - **量价匹配度**（`analyze_pv_correlation_daily_v2`）—— 量比与换手率组合判定。
  - **形态学智能归类 V3**（`analyze_morphology_daily_v3`）—— 60 日新高、阳线反包、一字板、T 字板、长上影烂板等历史情景溢价分级。
  - **资金博弈**（`analyze_capital_game`）—— 龙虎榜（`pro.top_list`）识别知名游资席位（知识库 `GLOBAL_FAMOUS_TRADERS_KB` 由 `pro.hm_list` 构建）与机构专用席位；叠加资金流向（`pro.moneyflow`）主力/散户净流入判定。
  - **题材周期**（`analyze_theme_lifecycle`）—— 统计同行业当日涨停家数，自动判定个股龙头/跟风地位与板块所处「萌芽期 / 发酵期 / 高潮期」。

### 3. S 级情景化操盘预案（Super Op Plan）

- 基于概率分档给出仓位建议：>85 分 → 30% 仓位，**积极出击**；70–85 分 → 15% 仓位；否则 0% 仓位，**谨慎观察**。
- 区分**连板接力**与**首板挖掘**两种模式，输出买入点研判、止盈策略（参考历史平均溢价）、硬性止损 -7% 规则。
- 配套 V2 核心诊断报告（含 SVG 六边形雷达图 `generate_hexagon_svg`）与「创世纪」补充模块。

### 4. 历史回测引擎（Backtest V3）

- 基于近一年日线数据，统计所有涨停次日表现：
  - 胜率（`win_rate`）、平均溢价（`avg_premium`）、最大回撤（`max_drawdown`）、盈亏比（`profit_loss_ratio`）、平均振幅。
- 以「涨停日 → 次日实际表现 → 次日振幅」流水表呈现，直接驱动前端 Chart.js 曲线绘制。

### 5. PDF 研报导出

- `GET /api/download_pdf/<code>` 调用 ReportLab 生成中文研报，涵盖核心诊断、操盘预案、历史股性统计、回测流水表格，文件名格式 `{ts_code}_{name}_analysis_{trade_date}.pdf`。

### 6. 游资知识库（GLOBAL_FAMOUS_TRADERS_KB）

- 启动时调用 `pro.hm_list` 加载游资名录，解析 `orgs` 字段，将「营业部 → (游资昵称, 风格)」映射入内存字典，在资金博弈模块中实时匹配买入席位。

---

## 四、健壮性设计

| 设计 | 说明 |
|------|------|
| **API 超时保护** | `run_with_timeout()` 封装所有 Tushare 调用，默认 15 秒，避免单点卡死整条链路 |
| **交易日智能判定** | `get_latest_trade_date()` 结合交易日历 `pro.trade_cal` 与当前时间（09:15 前后切换）自动选择目标日 |
| **当日缓存** | 单股日线按「文件修改日期 = 今天」判断，避免重复拉取；列表结果按交易日校验 |
| **NaN/None 兜底** | 关键字段（`turnover_ratio / volume_ratio / amp` 等）在中游模块内统一默认值，防止 API 缺数据时崩溃 |
| **字段向后兼容** | `stock_info['circ_mv'] = stock_info.get('float_mv', 1)` 等别名映射，适配新旧 Tushare 接口 |
| **API 自检** | `python app.py test` 终端独立测试 `limit_list_d` / `hm_list` / `trade_cal` 连通性 |

---

## 五、对外 API 一览

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/` | 主页（`index.html`） |
| GET | `/api/search_stocks?q=` | 股票代码/名称模糊搜索 |
| GET | `/api/todays_candidates` | 读取候选池缓存（命中当日交易日或任务进行中） |
| POST | `/api/start_data_job` | 异步启动全量数据刷新任务 |
| GET | `/api/job_status` | 轮询任务进度 |
| POST | `/api/add_stock` | 手动添加个股到候选池 |
| GET | `/api/stock_analysis/<code>` | 个股深度诊断（返回 HTML 报告 + PDF 数据） |
| GET | `/api/download_pdf/<code>` | 导出 PDF 研报 |

---

## 六、典型业务流程

```
[用户] 启动前端 → 触发「更新数据」按钮
   ↓
[后端] /api/start_data_job → ThreadPoolExecutor 提交 fetch_and_calculate_data()
   ↓
[数据] 拉取当日涨停列表 + 最强板块 → 逐只 V6 模型打分 → 写入 cache.json
   ↓
[前端] 轮询 /api/job_status 直至完成，渲染候选池卡片
   ↓
[用户] 点击个股 → /api/stock_analysis 返回 HTML + 数据
   ↓
[前端] Tab 切换：S级操盘决策 / 深度回测与曲线
   ↓
[用户] 点击「下载 PDF 报告」→ /api/download_pdf 流式返回 PDF
```

---

## 七、应用价值

1. **盘前 / 盘中**：一眼识别高概率连板标的，完成快速筛选。
2. **盘中决策**：情景化预案输出明确仓位与买卖点，降低情绪化操作。
3. **盘后复盘**：回测引擎与历史股性统计，验证选股逻辑的统计显著性。
4. **研究归档**：PDF 研报一键导出，便于团队分享与长期归档。

---

## 八、本地运行

### 数据源可切换：Tushare ↔ AKShare

后端通过环境变量 `DATA_SOURCE` 选择数据后端，**无需改代码、不必把 token 写进源码**：

| `DATA_SOURCE` | 说明 | Token | 门槛 |
|---------------|------|-------|------|
| `tushare`（默认） | Tushare Pro | 需要 `TUSHARE_TOKEN` | 核心接口需账号 **≥5000 积分** |
| `akshare` | AKShare（数据来自东方财富/新浪） | **不需要** | **免费、开箱即用** |

```bash
# 1. 安装依赖（已兼容 Python 3.12/3.13/3.14）
pip install -r requirements.txt

# 2a. 免费模式（推荐快速体验，无需任何 token）
cd backend
DATA_SOURCE=akshare python app.py            # 监听 0.0.0.0:8008
DATA_SOURCE=akshare python app.py test       # 当前数据源接口连通性自检

# 2b. Tushare 模式（功能最完整，需 token + 5000 积分）
cd backend
DATA_SOURCE=tushare TUSHARE_TOKEN=你的token python app.py

# 3. （可选）放入宋体字体到 fonts/simsun.ttf，确保 PDF 中文不乱码
```

> Windows PowerShell 设置环境变量：`$env:DATA_SOURCE="akshare"; python app.py`

浏览器访问 `http://localhost:8008`，先点击「更新数据」按钮触发首日全量拉取。

#### AKShare 模式保真度说明

AKShare 为免费公开数据，部分 Tushare 专属维度做了**等价映射或优雅降级**（不影响核心打板诊断）：

| 维度 | AKShare 实现 | 保真度 |
|------|--------------|--------|
| 涨停池 / 日线 / 资金流 / 龙虎榜席位 | 东财对应接口直接映射 | ✅ 高 |
| 最强板块（`limit_cpt_list`） | 由当日涨停池**按所属行业聚合**估算热度 | ⚠️ 近似 |
| 游资名录（`hm_list`） | 由**近月活跃营业部**构建席位库（无权威「游资昵称/风格」标签） | ⚠️ 近似 |
| 全市场行业映射 | 默认惰性关闭；设 `AKSHARE_LOAD_INDUSTRY=1` 可启用（启动较慢） | ⚙️ 可选 |

> 任一接口取数失败都会**降级为空数据**而非崩溃，对应评分维度回退到中性默认值。

---

## 九、目录结构

```
daban/
├── index.html                 # 前端入口（单页）
├── static/                    # CSS / JS / 图表
├── backend/
│   ├── app.py                 # Flask 后端主程序（1826 行）
│   └── daily_cache/           # 单股日线 CSV 缓存
├── cache.json                 # 当日候选池 + 概率评分缓存
└── fonts/
    └── simsun.ttf             # PDF 中文字体（宋体）
```

---

## 十、免责声明

> ⚠️ 本系统定位为**决策辅助工具**，所有评分与建议均基于历史统计与量化模型，**不构成任何投资建议**。
> 股票市场存在高风险，实盘操作请结合个人风险承受能力、当前市场环境与最新政策面综合判断，盈亏自负。

---

## 十一、版本演进

| 版本 | 关键里程碑 |
|------|-----------|
| V4 | 三因子概率评分雏形（动能 / 资金 / 稳定性） |
| V5 | 融入板块强度映射 |
| V6 | 六维动态权重模型，支持首板与连板的差异化权重 |
| V9 | 引入「分时攻击基因测序」与 SVG 六边形雷达图 |
| V12 | 后台任务化、PDF 研报导出、个股手动添加 |

---
喜欢研究的可以加群

## 以及加我微信，由于二维码有时效可以加我微信拉你进群，注意备注来意：AI16947
