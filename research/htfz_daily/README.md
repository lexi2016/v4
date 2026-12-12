# HTFZ 日线离线研究内核

本目录从属 HTFZ 独立研究区。源代码不依赖本机用户名和当前发布指针。运行需由数据负责人签发输入清单、审核止损条件，并提供 macOS Seatbelt 域。只在新的已授权研究目录初始化。不得复用已揭盲目录再次运行。

## 运行合同

- 从包含 `htfz_daily` 的目录运行，环境变量 `PANEL_PYTHON` 指定带 NumPy、pandas 和 PyArrow 的解释器，`HTFZ_RUN` 指向本轮隔离目录。设置 `PYTHONDONTWRITEBYTECODE=1`，数值库和 Arrow 使用单线程。挂载的本机数据路径不得提交到版本库。
- `inputs.json` 固定原始输入。`old` 是 V4 原字节区间投影、原生事件、代码适配器、退市补充源、引擎和历史回执。`slices` 仅含逐年风险、交易、流通市值、行业以及有来源的修复分区。`refs` 是有签名日期的评估输入。`originals` 是只读原件。每项均含 path、bytes 与 sha256。混合年度 V4 价格文件只可由 projection 的精确区间读取器使用。
- `pit_is` 由 slice_pit 将只读来源裁到窗口。输入目录与输出目录分离，研究进程只能读已验签的四层、引擎、交易底稿与进程间管道。四层是同源受控投影，禁止将其注册为另一个面板。交易与账户分离，事件从收盘单向进入下一开盘。
- `checks` 保存测试、基线与阶段锁。`archive` 只增不改，保存新事件、账本、条件位图、标签与评价。`payload` 只保留正式交付。初始化者配置各域的独立 .sb 文件。测试域放置一个零字节越界文件名哨兵，拒绝探测只读元数据。研究数据域禁止网络和原共享库直接读取。

## 模块入口

先校验输入绑定和切片源文件，创建空的受控输出目录。以下为独立阶段命令，`PY` 代表 `"$PANEL_PYTHON" -B -m`，启动程序必须以实际 argv 传参。

1. `sandbox-exec -f preslice.sb PY htfz_daily.slice_pit`。单次提取，复查最大日期和 SHA 后将切片锁为只读。
2. `sandbox-exec -f baseline.sb PY htfz_daily.gate`。旧基准、执行计数、全日历和账务误差均受检，失败停止。测试域及研究域执行 `PY htfz_daily.tests`。
3. `sandbox-exec -f projection.sb PY htfz_daily.projection | sandbox-exec -f research.sb PY htfz_daily.runner`。通过管道传递 IS 投影，不建价格副本。父进程须启用 pipefail。runner 在新阶段核对只读源文件、切片清单和过门回执后，独占创建启动凭证。未签发的阶段只等待，不计算。
4. 独立签发的 `accounts.lock.json` 与 `evaluation.lock.json` 记录 files 源码摘要字典、manifest 切片清单摘要和 gate 原基准回执摘要。账户在八本账封存后才允许后验评价。先封存再读取，评价端不能回写决策或交易。导出阶段从 `delivery_names.json` 按顺序取相对文件名。
5. 审计域依次运行 `PY htfz_daily.statistics` 与 `PY htfz_daily.export`。独立保全域运行 `PY htfz_daily.assurance` 对账原件、掩码与交付物。仅恢复失败的汇总或交付步骤，禁止抹掉账户启动凭证。

## 数据口径

主钟用前收盘剩余名额，副钟用实际开盘卖清后的剩余名额。两个时钟共用一个 Book。观察与持仓分离，单股每次仅一个活动锚。无槽位的单笔评价、独立 H60、被阻塞的新锚都在封存后生成。拒绝表将每股每日新锚首因与旧事件状态分栏，known=0 表示未知或不适用。候选没有可调参入口。

以交易日、证券索引连接 `index.json`。交易明细键为时钟、臂、费率、证券和确认日。全量位图、分布、子桶、交易与标签存本地，外发只传聚合及获批明细。研究状态为 PARTIAL_PIT。任何一项数据不完整都不能改写成严格认证。

本目录不注册服务或定时任务。源版本、只读切片、失败记录、启动凭证、阶段锁及冻结产物由 HTFZ 负责人保留用于复核，退役需再次授权。没有共享缓存或自动清理。
