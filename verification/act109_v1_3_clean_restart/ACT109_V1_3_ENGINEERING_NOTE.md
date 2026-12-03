# ACT-109 V1.3 洁净重启工程说明

P0-108-01 在原 V1.2 的合成空库复现。2026-12-04 仍取签名日历下标 2，而前序落账数为 0，原有 gap 拒绝生效。V1.3 的独立候选 release 将批准的 T0 和被排除的前序日期纳入原始字节 SHA。使用者须另行保管批准的完整 release SHA，脚本生成候选时只回报待审批的 SHA。

## 日历和账本

- 洁净 T0 最早 2026-12-04，且必须出现在 V1 冻结清单已签名的 2026 日历。首次 release 接受精确连续后缀，跨年延用同一纪元和全局序数。
- T0=2026-12-04 时 12/02、12/03 为签名排除日，2026-12-04..2026-12-31 对应 0..19。较晚 T0 的活动 release 扩展后，首 20 日按连续全局序数补齐。已记录 HOLD 留在原序数与分母。
- v1_staging 用活动 release 统一投影日历、首日和首 20 日，并复用 V1 既有策略。两臂分别为 MODE_A_CORE 和 MODE_A_STRICT_B2，退出均为 EXIT_1_T10。
- 独立 V1.3 账本以独占创建写入初始 release 原字节与 SHA，接续逐段核验上游完整 SHA。洁净纪元拒收 V1 历史快照，基线纪元继续验证独立签名的原 V1 前缀。
- ACT086_V12_RECOVERY_CUSTODY_V1 格式延用，并核对该库 initial_release_sha256。追加恢复保留原 HOLD。账本重开重演既有护栏，申报、匹配、成交三时钟逐项缺证留空。

## 复现和证据

ACT087 基线提交为 74e637fe9d0a17c1923ef4fc92a250e1943b266e。ZIP 的 MANIFEST 列明基线、三件套和成员 SHA。测试 fixture 使用前版固定源码、V1 合同与签名清单、只为通过静态哈希验证而复制的两份 owner 接口源码、可再生合成数据。T01–T09 运行 V1 固定测试，T10–T14 运行 V1.1 固定测试，T15–T18 将 V1.2 四项原有断言接至 V1.3，T19–T22 执行洁净纪元回归。前版测试字节保持原样，T15–T18 适配仅发生在进程内。

在 macOS 用 PANEL_PYTHON 3.14.6（NumPy 2.5.2、Pandas 3.0.5、PyArrow 25.0.1）启动 sandbox-exec -f SYNTHETIC_ONLY_V1_3.sb。参数 FIXTURE_ROOT 指向仅含 SHA 核对源码和合成夹具的实验目录，PYTHON_BASE、PYTHON_VENV 指向已验证 Python 运行时，SYNTHETIC_SCRATCH 指向 FIXTURE_ROOT 内的独立可写目录。TMPDIR 指向该可写目录。进入沙盒后运行 python -B test_act109_v1_3_synthetic.py <scratch/report.json> <预建的沙盒外合成拒绝探针>。测试执行器内的独立 CLI 子进程继承 OS 沙盒，并显式硬拒绝调用行情 capture。报告含 TCP bind/connect、UDP sendto、白名单外读写拒绝及 22 条测试。

实际历史行情与 2024+ 行情均 0 B，真实账本读写均 0。adoption、deployment、真实 prepare-release、initialize、recover、handover 均为 NOT_RUN。2027 文档、行情、账本与时钟属于独立合成夹具，保留 V1 的 12/02 阻断。
