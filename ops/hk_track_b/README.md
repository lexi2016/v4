# 港股 Track B 盘前独立合流

这个研究观察任务在港股交易日 08:39 HKT 触发。它只处理港股专属 Drive 目录和配置指定的港股本机出件箱。港股交易日来自港交所股票市场日历。

## 运行

配置 JSON 需要绝对路径字段 gws_executable、state_root、calendar_file，可选 local_upstream_dir。启动器使用现有项目 Python。现役进程的 SFC 与交易所公开查询通过研究证据模块完成。OpenD 只测试港股证券停牌标志，运行期仅保存该标志与观测时刻，不保存报价字段。

    "$PANEL_PYTHON" hk057_live_job.py --config "$HK057_CONFIG" --dry-run --trade-date 2026-12-11

正式 launchd 入口去掉 dry-run 和 trade-date。配置登记在港股 Track B 的 Application Support 目录。日志、证据、输入版本和结果由该目录的按日记录管理。日历覆盖至 2027 年末，到期前由港股 Track B owner 按新一年度港交所正式公告更新。日历超出覆盖即报故障退出。

## 验证

    "$PANEL_PYTHON" -m unittest -v test_hk_premarket_independent_merger

12/10 的签名基线仅作为离线回放。V5 缺件时明确记录降级。回放替代输入不会进入定时任务。

## 登记与回滚

LaunchAgent 标签 com.lexi.hk057.track-b-0839。owner 为港股 Track B，消费者是港股盘前观察流程。任务边界为 RESEARCH_ONLY、WATCH_ONLY、FIT=0、NO_GO。回退应只注销此标签并由港股 owner 按登记恢复生效版本。故障及部分上传证据与按日收据保留供恢复，所有受保护前瞻和历史资产保持原样。

## HK-059 解禁窗口

本版运行配置增加 lockup_source_config，指向同一港股受管目录的 JSON 配置。配置包含两级、SHA-256 固定的本地 IPO 日期投影。CSV 文件名必须是配置同目录下的普通 CSV 文件。上市日期来源及对应发行人须逐版复核。
6M 与 12M 窗口分别为交易日期减上市日的闭区间 [150,210] 与 [335,395] 天。已通过资格和否决的 Tier1 照常置顶，带解禁警示。量价候选命中解禁时保留在审计 CSV 末尾并从富途主名单排除。上市日缺证进入 UNKNOWN，清单回执记录缺口。
当前港股常驻入口和调度时钟沿用已登记标签。旧 v1 回执和 12/10 输入保留。回退以部署前脚本及配置的精确 SHA 为准。
