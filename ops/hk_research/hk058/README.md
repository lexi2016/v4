# 本地离线复现

从解压目录使用本机已验签的旧 HK 历史输入和 PANEL_PYTHON。HK058 的 SFC 和上市日投影已随包交付。源码复用固定 HK056 R02 评估引擎。

    "$PANEL_PYTHON" hk058_w16_r03_runner.py --active "$HK_ACTIVE" --archive "$HK_ARCHIVE" --owner "$HK_OWNER" --out reproduced --r02-runner "$PWD/hk056_w16_r02_runner.py"
    "$PANEL_PYTHON" test_hk058_w16_r03.py reproduced

最终验收见 HK058_DELIVERY_ACCEPTANCE.json 和 HK058_CUSTODY_RECEIPT.json。
