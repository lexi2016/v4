# HK-069 W19-R07/10　隔离复核

本目录只含港股通研究候选，禁接生产或交易。BM0 为已知南向资格全分母、有报价且付得起 100 股的执行代理。对照与结论见主报告。项目源码树只同步账户、读取、信号、复核入口和汇总。Drive 包另含本机只读盘点脚本与派生账本，不含源行情、混年数据库或任何账号配置。

## 离线复核

解包后在副本中执行下列命令。PANEL_PYTHON 指向项目解释器。第二个参数传原持有人 W19-R06 P1FINAL 的 DEV stats/comparison.csv，SHA-256 为 5fc32db28650e4d16a09bdb8df427252ec94064fe65cf0d08bef2654ca655dc7。重算会在副本中生成 stats/master.csv。

```sh
shasum -a 256 -c MANIFEST.sha256
"$PANEL_PYTHON" -B src/reconcile069.py stats "$R06_DEV_COMPARISON"
```

## 仅限原持有人复现账户

使用新的空目录，复制 src、dev.sb、run.sh 并建空 stats。输入必须是原冻结的 HK-only DEV 文件。不得改用混年路径。macOS sandbox-exec 限读，禁网络，仅 stats 可写。单进程。非零退出即暂停，保留失败日志。

- DEV 为 W18-R08 dev 目录，仅 intents.csv、donors.csv 和 coverage.csv。BARS 指向 hk002a 的 2018_2021/daily_bars.parquet。三份 CSV 与日线哈希见 src/pins.json。
- J 为 HK050 分年目录，仅读 2015 至 2021 的四列上市年龄投影，指纹见 src/ipo.json。Y 为 HK052 资格项目，仅读 evidence/raw 下的种子和 188 件指定资格通知。PROXY 为 2017 年末止的早期闭市日历，见 src/admin.json。所有路径均须是已核验的绝对真路径。R06_DEV_COMPARISON 只在复核时提供。
- src/market.py 保留冻结原貌，账户仅调用 gross、charges、holding_fee、slide 和 UNIT。资格、S1 与双钟按 R06 复用，账户只使用裸 P0。未导入旧交易账户或标签。

```sh
bash run.sh canary
bash run.sh full
"$PANEL_PYTHON" -B src/reconcile069.py stats "$R06_DEV_COMPARISON"
```

运行环境及各模块指纹见 stats/canary.json、stats/full.json，复核失败日志在原实验区。canary 对 15 个截点重建；full 须使用同一代码与信号指纹。主表 DD 为正的比例，累计按收盘市值含应收。每个新账户用 bm 和 ticks 关联，t 为从零开始的南向日序，日期看 daily.csv，code/entry 可回接 positions.csv。targets 记录调仓目标，requests 记录买单与拒绝，fills 按成交列费，marks 记录估值和离场指令，S1 仅含时点信号，无事后标签。inventory 的字段清单可能包含隔离字段名称，不读取其数据。盘点发现脚本与账户运行分离，库存随本机变化，复核以冻结表为准。
