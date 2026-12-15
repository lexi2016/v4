# QGQM-171-EXEC · W27-R01 复算入口

只读历史研究。仅允许在获授权、能解析相同 V4 数据指针及其历史前缀的 Mac 上复现。Python 3.14.6，pandas 3.0.5，NumPy 2.5.2，SciPy 1.18.0，PyArrow 25.0.1。源代码不含任何市场原件、私有交易台账或凭证。三个环境变量 ROOT171、READER、INTERFACE 分别指一个新的研究输出目录、含 ops/research_panel_logical.py 的 V4 程序目录及 V4 数据接口目录。运行前在源码目录放置审计包中的 QGQM_171_exclusions.json。禁止用不同代数据冒充本次回放。

```sh
set -eu
export VECLIB_MAXIMUM_THREADS=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
mkdir -p "$ROOT171/private"
clang++ -std=c++17 -O3 -ffp-contract=off -dynamiclib QGQM_171_huber.cpp -o "$ROOT171/private/huber.dylib"
"$PANEL_PYTHON" -B QGQM_171_reader.py
"$PANEL_PYTHON" -B QGQM_171_main.py all
"$PANEL_PYTHON" -B QGQM_171_coverage_check.py
"$PANEL_PYTHON" -B QGQM_171_execution_check.py
"$PANEL_PYTHON" -B QGQM_171_check.py
```

历史原判定版本在独立输出目录使用 main.py 的 all legacy_execution 参数组合。不要覆盖原回执。上面为 B 的完整定量入口，main 单独运行会读取本地 signals.csv 断点，须先核对 checks.json 的信号 SHA。A 的索引需有 ROOT171 同级的历史目录与 168 清单、ARCH 指向观察池，INPUT171 指向冻结的归档文本目录。目录内容变化时索引不保证相同，请查 report_index 留存的 SHA。复核时也可使用随交付提供的 gold_inventory 和 report_index 两张冻结表作为 verify 输入。确认表到位后运行以下步骤。

```sh
"$PANEL_PYTHON" -B QGQM_171_gold.py
"$PANEL_PYTHON" -B QGQM_171_verify.py
"$PANEL_PYTHON" -B QGQM_171_report.py
```

verify 核对冻结结果与负结论，不可作为新数据选择条件。A 历史解释与 B 文字均特指本次结果。Reader 先校验当前及历史 selector SHA，并由原生 Reader 执行文件约束。实际运行时 preflight 以导入 probe 方式执行，当前独立脚本入口调用相同函数。旧版只检元数据的调试入口已移除，早于增量区的日期查询无增量时直接返回受限基块。未补录旧年份的 ST 信息。

本包供审计与限定复算。执行主体为 QGQM-171 主控，主执行基线 615d1ce5417ed65ca2c8b736435c5d4596b79b19，预冻结 e3d027b8de6b0d4a3806d72a4336b675246aff49。分支、工作树和输出只服务本轮独立复核。交接后 3 日复核暂存占用，失败、受保护、原始证据及仍在使用内容保留。关闭工作树或移除文件须由 owner 另行授权。无现役服务依赖，无注册或指针切换。
