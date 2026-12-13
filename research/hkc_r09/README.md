# HKC W19 R09 研究复现说明

研究候选，仅限离线港股。禁止部署、交易、自动读取其他市场或用混年文件替换隔离输入。基于 V4 的 b4719b0f36fcaec237f34c88aaab56a6996a0296。R07 冻结输入为 HK069 原持有人保管的 src、dev.sb、evidence/input.sha256、stats/master.csv，账户与费用代码未经改动。研究环境为 macOS、项目 Python 3.14、pandas 3.0.5、NumPy 2.5.2、pyarrow 25.0.1。

B 指向 R07 冻结目录，W 指向新实验目录，内含验签后的 R08A 原始 pit.zip 和空 stats。PANEL_PYTHON 使用项目解释器。DEV 是 W18 R08 的三份 DEV CSV 所在目录。BARS 仅为 2018_2021/daily_bars.parquet。Y 为 HK052 南向资格项目，J 是 HK050 分年目录，PROXY 仅限截至 2017 年末的南向休市表。上述变量均显式导出绝对路径，按 R07 指纹核验。R07 声明的历史最早行政记录仅作上市年龄与资格暖机。运行需启用 macOS Seatbelt。所有数据运行使用新目录，保存原始错误和输出。

    bash run.sh canary
    bash run.sh full

两次使用同一源码集。两档均为 100 万港元、十席、T 收盘信号、T+1 开盘、H40、卖款 T+2。BM0 为月度全池分母代理。有效公告戳和可用日同时满足截止时间才参与决策。F1 仅要求净利正，F2a 对缺 OCF 返回 UNKNOWN，F2b 只取最近 FY/H1。RESTATEMENT_UNVERIFIED。输出为研究审阅材料，不能作为可执行指令。

离线卡测试仅用合成 OHLCV。HK048_RULES 指向已冻结的港股 HK048 rules.py。元数据盘点需要 R08 官方登记证据、港股日历、空卡片目录、独立港股索引四项。索引只允许聚合统计，不打开研报正文或相邻主库。运行命令如下。

    "$PANEL_PYTHON" -B test_card.py "$HK048_RULES"
    "$PANEL_PYTHON" -B registry.py "$R08_OFFICIAL" "$HK_CALENDAR" "$CARD_OUT" "$HK_INDEX"

card_rules.features 仅是盘前卡分支函数。调用者需先验签合资格前复权输入、上市以来覆盖与全部风险否决。veto=True 直接 X，未知风险不得放行。未接入生产。七类 S1 与 QGQM V3 的正式等价性未认证。不能从这些合成用例推断真实入选数量。
