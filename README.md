# Premium-Monitoring

监控中国大陆场内（A 股）QDII/ETF 的实时 IOPV/估值，并计算溢价率（premium）。

## 安装

```bash
pip install -r requirements.txt
```

## Web UI（方案A：交易终端风）

安装（在原有依赖基础上增加 Web UI 依赖）：

```bash
pip install -r requirements.txt -r requirements-web.txt
```

启动 UI（默认 `http://127.0.0.1:8000/`）：

```bash
python webapp.py --symbols 513500,513100,159655,513520,159632 --threshold 0.8 --interval 60 --window 20
```

前端资源加载规则：

- `webapp.py` 会优先加载 `frontend/dist`（React 构建产物）
- 如果 `frontend/dist` 不存在，则回退到 `web/static`

如果你修改了 React 前端，先构建：

```bash
cd frontend
npm install
npm run build
```

开发模式（前后端分离联调）：

```bash
# 终端1
python webapp.py --symbols 513500,513100,159655

# 终端2
cd frontend
npm run dev
```

然后打开 `http://127.0.0.1:5173/`（Vite 已代理 `/api` 和 `/ws` 到 `127.0.0.1:8000`）。

说明：

- 实时表格 + sparkline 趋势 + Alert Tray（溢价超过阈值置顶/提示）
- 支持在页面上调整 symbols/threshold/interval/window/source，并 `Apply` 立即生效
- 默认会读写 `.premium_state.json`（用于跨重启延续滚动窗口），可用 `--no-state` 关闭

## 使用

一次性查询：

```bash
python main.py --symbols 513500 --once
```

持续监控（每 60 秒刷新，溢价 > 0.8% 打印 `[ALERT]`）：

```bash
python main.py --symbols 513500,513100,159655,513520,159632 --threshold 0.8 --interval 60
```

默认会附带一些“辅助判断”的衍生指标（基于历史窗口计算）：

- `gap`：价格与 IOPV/估值的差值（price - nav）
- `dPrem`：溢价率相对上一轮的变化（百分点 pp）
- `dP` / `dNAV`：价格/估值相对上一轮的涨跌幅
- `mu` / `sigma` / `z`：溢价率在最近 `--window` 轮中的均值/标准差/Z-score
- `rank`：当前溢价率在最近 `--window` 轮中的大致分位（相对历史窗口）

可通过 `--window` 控制滚动窗口大小（样本数），`--window 0` 表示关闭滚动统计：

```bash
python main.py --symbols 513500 --interval 60 --window 30
```

默认会把滚动窗口和上一轮行情写入本地状态文件（用于跨重启继续计算 `mu/sigma/z/rank`）：

- 默认：`.premium_state.json`
- 关闭：`--no-state`
- 自定义路径：`--state path/to/state.json`

将采样落地到 CSV（方便你之后用 Excel/Pandas 复盘）：

```bash
python main.py --symbols 513500,513100 --interval 60 --window 30 --csv samples.csv
```

如果你希望同时看流动性/盘口相关指标（如成交额、换手、振幅、买一卖一价差），加上 `--show-liq`：

```bash
python main.py --symbols 513500 --interval 60 --show-liq
```

数据源：

- `--source em`：东方财富 ETF 实时行情（默认优先，含 `IOPV实时估值`）
- `--source jsl`：集思录 QDII 列表（自动覆盖 A/E/C 多个标签页，含 `估值/溢价率`）
- `--source auto`：优先 `em`，缺失时回退到 `jsl`
