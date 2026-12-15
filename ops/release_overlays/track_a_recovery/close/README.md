# A 股收盘增量与工作台交接

针对两个现役源根的受控差异，应用前分别按 ops 和 addon 路径核对原件。测试仅使用隔离样例，不访问行情、调度或交易。原备份、服务配置、原始行情与受管发布材料不进入代码仓库。

1. 在 Main 增量引擎中保留选股和回测两个角色。没有历史行时，子进程收到对应角色的空映射，继续走原有的新增证券判断和公式验证。传输缺失角色或混入额外角色即拒收。
2. 工作台沿用日期、时段、摘要、正式产物和安全校验，加入主调度已有的 16:30 时段。其他时段和排程不变。
3. A 股交付程序在现有发布锁内核对当前代次、成对指针、READY 和候选回执，只把原回执按摘要交给面板。收件失败时保留已提交的数据代次，面板仍须通过原有验签。不会自动授予阶段或交易资格。

## 隔离回归复现

从本目录的上一级运行。设置 M 指向获准的 Main 源根，A 指向对应的 Native v4_core 源根。将修复前后 research_panel_delta.py 放到 close/backup 与 close/stage 下，在 close/stage 放入修复后的 a_workbench_original_owner.py 和 native_capture.py。close/intake/stage 放入修复后的 research_a_daily_physical.py。使用项目 Python 的隔离模式运行下列测试。

- close/tests/cases.py 验证四种旧行组合与原单进程一致，损坏载荷拒收。
- close/tests/slots.py 验证四个允许时段、未到时、非法时段和截止后拒收。
- close/intake/tests/bridge.py 验证交付、重复、错日、错误摘要、污染文件、软链接及其他异常。

已在隔离环境通过以上三组回归。真实业务、自然时点、界面及次日连续运行需按独立证据验收。
