# HK-059 W16-R04 港股历史研究

运行器复用封存的 HK-056 R02 和 HK-058 R03 现金、价位及样本合同。copy 独立历史证据包中的对应源码，并分别以 --r02-runner、--r03-runner 指定。HK 历史输入仍由 --active、--archive、--owner 映射。

    "$PANEL_PYTHON" hk059_w16_r04_runner.py --active "$HK_ACTIVE" --archive "$HK_ARCHIVE" --owner "$HK_OWNER" --out reproduced --r02-runner "$HK056_RUNNER" --r03-runner "$HK058_RUNNER"
    "$PANEL_PYTHON" test_hk059_w16_r04.py reproduced

运行和测试均可在禁网络环境中执行。输入按日和来源校验，输出目录必须是脚本同级新建目录。组合使用 D-1 收盘生成信号并以其后交易价作执行代理。输出限研究观察，不接入订单或生产门禁。
