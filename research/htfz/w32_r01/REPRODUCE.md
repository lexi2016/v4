# HTFZ-TOP200-R02 离线复算

原锁定设计见 FREEZE.md 和 plan.sha。复算在全新研究目录进行。使用 macOS sandbox-exec 与项目 PANEL_PYTHON，环境变量 A 指向已验签的 R01 根目录。依赖 R01 的 paths.json、market.py、discover.py、out/05_daily.csv、out/HTFZ_TOP200_R01_RECEIPT.json、evidence/B_seal.parquet 及其白名单内的 359 个日包和五项辅助输入。R01 的读取器仅写新目录中调用进程的相对 evidence 子目录。禁止将本研究挂入现役路径。

```zsh
set -eu
export PYTHONDONTWRITEBYTECODE=1
mkdir private evidence
shasum -a 256 -c plan.sha
"$PANEL_PYTHON" -B guard.py
zsh run check.py
zsh run tests.py
zsh run pipeline.py seal
zsh run pipeline.py eval
zsh run tables.py
zsh run validate.py
zsh run report.py
```

guard 只登记 R01 的指定输入并生成本地沙箱配置。校验失败按非零退出，隔离后保留失败证据。seal 在任何收益标签前产生事件并绑定 SHA。eval 在独立进程重读同源并只读取已锁定事件。05_daily_benchmark 的行号 i 从预热首日的 0 起数，最后一日没有次日，不产生基准标签。06_events 的 i 与 k 为信号与波首的交易日序号，exit_d、half_d、armed_d 均自信号日算起。g 为毛收益，r 列后缀为往返 bp。MFE/MAE 使用完整路径。原始开盘价需叠加昨收比例链才可重算跨除权收益。

独立复核的边界和局限见 AUDIT.json。输入校验、运行统计、冻结绑定和各阶段产物位于包内 evidence。重跑时请把 evidence 留作对照，使用空的 evidence 子目录。只上传 01_triggers 两片，未分片的 01_raw_triggers 是本地核对中间件。归档在 HTFZ owner 负责的隔离研究目录，临时文件 1 GiB 上限，2026-12-25 复核，保留原件及失败证据，清理需另外授权。
