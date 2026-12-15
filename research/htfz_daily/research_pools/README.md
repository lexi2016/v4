# HTFZ-040 两日离线回放

只读研究模块。原始信号和今日补算分开，未接生产、排程或交易。
仅限 2026 年 12 月 11 日和 14 日两个沪深收盘面。为重建 A 的 252 日 RS 和历史 ASTRA 中位数，业主另行授权从 2022 年开始预热。未使用盲股身份。历史版本有覆盖缺口，不具备全市场时点认证。单日对照不可当作独立样本。

## 重放

由研究操作方以绝对路径绑定环境变量。A 和 F 分别定位 033、038 的冻结方法及证据目录，P 是已签名的 research_panel_daily 根，PK 是比例复权源，ST 是共用状态库 deliver，O 是 HTFZ 交付目录，T 是 Top200 交付目录。X 只可指向本轮独占的全新证据目录，预放 LOCK.md 和 A_SCOPE_ADDENDUM.md。输出独占创建，复现时保留原件另开目录。若数据签名不同、样本差异、越界或断言失败，保留日志并停止。PANEL_PYTHON 需提供 pandas、numpy、pyarrow。单进程，限 4 GiB，暂存限 64 MB，临时工作树及重放暂存由 HTFZ 主控 7 天后复核，禁止自动清理。

```sh
set -eu
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 OMP_NUM_THREADS=1
"$PANEL_PYTHON" -B -m unittest test_replay.FilterTests test_replay.PatternTests
"$PANEL_PYTHON" -B astra.py 20261211 --sample
"$PANEL_PYTHON" -B patterns.py 20261214 --sample
for day in 20261211 20261214; do
  "$PANEL_PYTHON" -B astra.py "$day"
  "$PANEL_PYTHON" -B patterns.py "$day"
done
(cd "$X" && shasum -a 256 LOCK.md A_SCOPE_ADDENDUM.md A-*.csv BCD-*.csv A-*.json BCD-*.json > SIGNALS.sha256)
"$PANEL_PYTHON" -B coverage.py
"$PANEL_PYTHON" -B inspect_cases.py
"$PANEL_PYTHON" -B -m unittest -v test_replay
"$PANEL_PYTHON" -B evaluate.py
"$PANEL_PYTHON" -B publish_local.py report
node check_report.js "$X/report/HTFZ_040_REVIEW.html"
```

## 边界

- A 使用 033 的原始函数。只解除两层市场过滤，未叠加 B 路金额门槛。2025 年末前种子与 2026 年候选沿用原分界。历史载入按年分组并核日历。
- B 复用 038，历史代次签名替代滚动指针，按信号日截断。只有 14 日的 B 前十是已冻结原件。
- C 使用 039 的八个启动前窗口，双相关达标才记入。D 不使用未来白线。两路仅观察。价格单达标和白线未转升都不算新增信号。
- coverage 只审计可比范围。A 查断档、DNA 样本和冷却，B 和 D 查 30 日连续性，D 另查前五日白线。原始中间掩码不直接用作对照分母。
- 先冻结再看结果。各路用同一路有效样本，合计比较用共同覆盖交集，展示名单取可用并集。回看涨跌是官方次日收盘比昨收，不是成交回报。报告为本次固定两日专用，不作为未来自动选股入口。
