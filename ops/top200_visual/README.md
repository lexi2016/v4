# Top200 visual observations

This isolated observer takes date-scoped, local WebKit screenshots of existing A-share views. It cannot start a producer. A separate evidence sheet uses the W7-R10 approach and clearly identifies unconfirmed data. No business pass, publication permission, or formal TXT acceptance follows from pixel quality.

## Boundaries

Run only the six new user LaunchAgents via the same local PANEL_PYTHON and user Drive CLI. They use Monday through Friday launch times in the Mac Shanghai timezone, a pinned trading calendar, second offsets, and an exclusive day/slot claim. Skip after wake outside the designated minute. Preserve errors and partial uploads for manual resolution. No automatic reupload or readback after an acknowledged upload. Closed days and duplicate claims return 0 with a NOOP receipt. Technical failure returns 2 with a local failure receipt. Natural output is never written during --dry. WebKit communicates only with the approved read-only localhost origin. The optional evidence sheet cannot attest external issuers.

## Reproduce

From this directory run PANEL_PYTHON with -B -m unittest -v test_visual, then use node test_capture.cjs with NODE_PATH set to the managed Playwright modules. Provision with provision.py NEW_DIRECTORY NODE_EXECUTABLE CALENDAR using an isolated staging root with deps/node_modules/playwright, playwright-core and matching deps/webkit-2391. Then run visual.py 0836 --dry NEW_DIRECTORY with the same Python interpreter. Provision only generates configuration and unloaded plists. For installation use separate authorization, a private managed visual-w8r05b directory under the Hub research application support root, app containing visual.py and capture.cjs, the pinned deps directory, installed-config.json as config.json, calendar.json and logs. Load only previously absent labels after review. Verify the owner PID, arguments, intervals, paths and plist hashes without kickstarting jobs.

## Lifecycle

Top200 Hub owns the generation identified by the code digest. Consumers are Gemini and the owner. No retired label is replaced. Review on calendar rollover, contract change, or withdrawal. Keep prior evidence and any affected claim on failure. Only the owner may authorize bootout of these exact labels and subsequent retirement after checking consumers, reference counts, backups and protected paths. Worktree holds the reviewed source, with no live dependency. Logs have a fixed short record per slot and slot runs are exclusive. Review log use at 1 MiB per stream and retain daily originals, failed, partial and locked records for the owner. Review transient successful rehearsal files after three days. No automatic deletion or changes to other jobs.

## Delivery

Before any upload, if the local CLI cannot supply its identity, the observer may select the existing Drive for desktop profile pinned to the same account and the two expected folder IDs. An explicit account mismatch stops the run. Exclusive creation prevents replacement. The Google Drive file ID attribute is the initial acknowledgement. A pending ID stops the run with local evidence and no second upload. Only a terminal receipt binds the uploaded screenshots. The RUN prefix separates natural evidence from DRY evidence. The 2026 pinned calendar fails closed at year rollover.

### Transport guard

The CLI runs under the current macOS account with USER and LOGNAME derived from its UID, a pinned executable, the original keyring and configuration directory, and a sandbox rule denying removal of credentials and caches. Never invoke the unguarded CLI for a minimal-environment test. Select the pre-authorized DriveFS profile only on a pre-write transport failure. A mismatched account, name collision, uncertain create or pending ID never permits a second write. The fallback queues eligible images before waiting up to 75 seconds for their initial IDs, records partial progress and queues the final receipt only after all image IDs arrive. Exit 2 on incomplete delivery. Successful preflight does not certify a future slot.

### MAC-34 · 盘后研究补件

18:05 视觉摘要可读取 Hub 的 review-w8r04/days 日期目录。只在带有 late_review 的回执、五张表、收盘补件、17:30 原件及二百只股票的代码与排名都一致时，追加一行补件说明。盘前门禁、原始收盘事件与自然交付状态保持不变。文件不存在时沿用原摘要，损坏时显示未验签。用项目 Python 执行 unittest test_visual test_late_review，另用原 Node 环境执行 test_capture.cjs。

Hub 独立研究运行目录的 hub_plan_daily.patch 仅改变共同写入路径。Hub 的四个读取任务、双核检查器与计划生成器都使用 Hub 根目录下同名的命名空间，两个文件监听器指向其 inputs。旧登记只供回滚保存。原 V2 与签名数据仍由其各自上游提供，本次不迁移。16 个 Python 回归用例通过，真实时槽仍需另验。

### W8 R05D | DriveFS 超时和五表登记

沿用受保护的 GWS 首选通道。原授权目录由沙箱保护为只读，视觉任务通过只读链接绑定原加密授权。刷新缓存位于视觉安装目录的私有 gws-cache，与安装同寿命，由 CLI 管理。停用后须由 owner 复核引用，禁止提交或上传该缓存。

08:46、11:36 和 15:25 在 GWS 预检不可用时先写入同一项目 03 暂存目录。等待 ID 使用 1、2、4、8 秒封顶退避。已取得 ID 的对象用 macOS 排他重命名移入 01，校验本地 ID。超时对象保留在 03，禁止后续自动提升。恢复 GWS 后只查询目标同名文件，复用唯一、大小与哈希一致的对象。连续两次确认缺失才允许创建，成功即止。授权、同名、超时结果不明均保留证据报错。暂存件三日后由 owner 按授权复核，无自动删除。进程退出 0 只说明取得有效文件 ID。自然运行及业务结论分开验收。

五表伴随任务原始输入位置不变。daily_registration.patch 使到期自注销核对正式安装目录的 plist。15:10、15:13 启动，沿用原日历有效期。登记指向 review-w8r04/plist，登录入口使用同一文件。回滚时由有权操作的 Hub owner 先核当前哈希、运行状态与引用，再按登记路径恢复原代码并回退本批新增登记。保留旧 plist 和回滚依据。

本批使用 PANEL_PYTHON 运行 unittest discover，23 项通过。真实上传单列在本地回执中。

### W8 R05E | 按交易日签收和排雷

hub_prescreen.py 安装在 Hub 的 prescreen 目录，与 risk_backup.py 和本地 paths.json 同级。w8_prescreen.patch 将原 w8_match.py 的 prescreen 子命令接入相同入口，其他子命令维持原样。默认使用北京当日或最近交易日。显式 --trade-date YYYYMMDD 只核对可见的原件、交易日、签名和池成员。--scheduled 仅在当日指定分钟写出。原 V5 及双核任务的沙箱保持原样。

paths.json 的 watch 和 ranking 指向 HTFZ 正式交付目录与 193 合同根目录，pools 指向 V4 原始预选池，v5 指向 V5 primary 原件，output 为本机研究输出目录。仅接受四个登记来源。不把空池、缺证、错日或 V5 不完整行当成阴性结果。08:15 先交目标，08:25 同步公告，08:32 吸收主备风险回包。跨时点名单或源摘要不一致时保留 UNKNOWN。临时登记的生命周期到三槽经 owner 授权接管，保留失败证据及每个时点的小文件，不自动清理原件。

slot_transition.py 与唯一 manifest.json 配套，只允许指定 16 签退役或还原。变更登记身份、校验哈希或业务时点时要重新审查。独立保留 3 个时槽的改绑由运维管理。脚本不处理临时签、系统全局配置、下单与策略参数。使用项目 Python 运行 unittest discover，TEST_RUN_ROOT 指向本次新建隔离目录，R05E_PACK 指向随交付包提供的 manifest 所在目录。40 项离线用例通过。
