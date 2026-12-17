# V5-W35-R03 公告排雷回归

本补丁针对 W35-R01 的独立研究入口。原文件含本机路径并位于仓库外，仓内保留可重建差异、单测和汇总结果。没有修改 V4、交易规则或调度。原件和回滚副本由 V5 本地保管。

|对象|SHA-256|
|---|---|
|原 v5_resonance_watchlist_pipeline.py|093ed1fb72a55b3689d1c775585ea379e710053f918932b21dac25e5ab533ce9|
|v5_resonance_watchlist_pipeline.patch|ae4ddc3b96ba9a82f93b4efebf0775010ab95bc406de6af89bf5ed53a65eb282|
|首版修复脚本|50c352a92b3046a04da36e9976358dae263d667cf297fdb97e8692f7f278cc18|
|test_announcement_rules.py|89825827474f993996a24c7c8ee05ca7f978fefef2efaec94fcea0332c5a43da|
|冻结规则文件|301c125b08ddab05b0e7de1caeb1da7c34fe06dbced898a7d057fb05e9a6e0c5|

|12/18 增量|SHA-256|
|---|---|
|w35_r03_taxonomy_8of8.patch|ab162865c7d619bc0792d49084ef2bc554d2c1c8baf601133d4a76cd1839d8b3|
|最终脚本|a4f7d57002414ded71e65b2294d7959b7a9ea865a2f45bd0cd99363cfe1d1a86|

## 复现

在具备 W35-R01 研究依赖的 Mac 上，使用原运行环境。在空白验证目录放入与上表摘要相同的原脚本，并复制本目录中的补丁与单测。先执行 `git apply --check v5_resonance_watchlist_pipeline.patch`，通过后在验证目录执行 `git apply v5_resonance_watchlist_pipeline.patch`，核对首版修复脚本的 SHA-256。再执行 `git apply --check w35_r03_taxonomy_8of8.patch` 和 `git apply w35_r03_taxonomy_8of8.patch`，核对最终脚本的 SHA-256。再用绑定的 Python 环境执行 `python -B test_announcement_rules.py -v`。禁止在现役目录重复应用。回滚时先验原件 .bak 与待替换版本的哈希，再由授权负责人原子恢复脚本。

脚本只读取校验过的 priority_ordered_semantic_taxonomy，验证恰好 8 条、优先级 1 到 8、动作顺序及末三类。业务正则从冻结文件读取。先匹配全部预登记规则，均未命中时再检查两条补充黄灯。根据截断前的标题在内存重新计算命中项，保留缓存原文和真实最新标题。红灯原因显示触发红灯的公告。旧 rules 键无法单独放行。无效输入在运行与就绪入口均返回 2。

## 验收边界

- 7 项单元测试通过。8 类异常在两入口共 16 项故障注入均返回 2。4 项豁免、3 股错题及含股份质押的复合红灯标题均符合预期。
- 2026-12-17 08:25 原始 50 股离线复跑，只改变预期的 3 股。两次分别得到 2 只共振、42 只常规、6 只警示。硬校验 30/30，新增 GPU 推理 0。
- 两次业务 CSV 同为 9a5dda75410249d0769ddc61cc4302608e51e10af6b00a4d6e92b92f3174e651，Markdown 同为 81ea2e44fc2d94830e34c179cc6f7af1c9b1f816e7bef84020a6159f4e3fb5f6。审计 JSON 含各自时间和路径，单独留存。
- 2026-12-18 08:25 readiness 只检查依赖与规则。自然触发、上游到齐、实时公告结果须另验。
- 同花顺金融数据 API 若后续接入公告，使用默认首屏，依原样 next_ctime 翻页，按日期检查覆盖并隔离越界记录。R02 的显式 limit=50 样本曾遗漏 37 条近期公告。本补丁不接入该数据源。
