# W13-R01 双核影子与结构检验

隔离研究源码归档。运行位置必须是已授权的独立研究目录，父目录包含已绑定的 A 股研究输入。仅用于 Mac 本地核验，不能从生产代码导入或在生产路径下运行。代码仓不分发原始行情、票据、个人配置或账户。常规入口为 `zsh run.zsh shadow.py`，使用 PANEL_PYTHON 和系统 sandbox-exec。入口只认 V4 08:00 的已验签 NATURAL 冻结文件。输出 daily/YYYY-MM-DD 下的 shadow.json、comparison.md、race.csv 与最后写入的 SEALED.sha256，消费者只接受全量核签成功的日期。重复同一输入明确 NOOP，缺签报错退出 2。RECOVERY 演练与当日自然源分开，不能入自然账。结算适配器 matched.py 只按原版逐笔成交台账的 signal、leg、code 匹配 H20 / 75bp 的单位净贡献，未成熟不计零。没有实时成交回传时保持待结算。

在含完整签名输入的新隔离目录可复现 `zsh run.zsh replay.py --baseline`、`zsh run.zsh replay.py`、`zsh run.zsh residual.py`、`zsh run.zsh matched.py`、`zsh run.zsh verify_pairs.py`。演练日由原业主校验器锁定，原始演练以只读签名保留。该日完成演练后执行 `zsh run.zsh test_shadow.py`。历史数据 PARTIAL_PIT，重复使用过两个窗口。metrics.csv 的 Base、B_only、A、B、U 分别为原版、B 腿 R09G、①、②、并集。收益、年化、回撤、日 P5、日均单边换手均为小数。三候选均未过预注册标准。无生产发布、无下单、无模型拟合。
