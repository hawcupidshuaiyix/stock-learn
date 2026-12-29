# stock-learn · 云端每日学习

给「成器AI工作台 / 股票分析软件」用的云端学习：**不开电脑、不开软件**，每天 15:40（北京时间）自动跑。

- `cloud_learn.py`：全市场主板（3053 只，`universe.json`）取日线（腾讯前复权，失败用新浪/东财）→ 当天**涨停 / 跌停** + 前一日特征（涨幅、量比、250日位置、60日涨幅、成交额、五线之上、多头排列、连板数）→ **涨停观察池**（涨幅≥5% + 量比≥2 + 五线之上或位置≥75%，只观察不买）。
- `.github/workflows/daily-learn.yml`：定时 `15:40 北京时间 周一到周五`（`workflow_dispatch` 也可手动点 Run）。
- 输出：
  - `data/limit.jsonl`：每天一行（和本地软件 `app/data/plan1w/limit.jsonl` **同格式**）
  - `data/last.md`：当天日报
  - `data/market.json`：每天市场涨跌家数概况
- 幂等：当天已记过就跳过。

## 本机怎么拿到结果

本机软件目录里双击 **`同步云端学习.bat`**（= `python 同步云端学习.py`）→ 把这里 `data/limit.jsonl`
的新日期并进本机 `app/data/plan1w/limit.jsonl` → 打开软件「1万策略」→「涨停 / 跌停 学习」区块显示。
