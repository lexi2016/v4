# Wave 1 隔离候选

状态为 PARTIAL / NO_GO。禁止直接投产。未改运行目录、排程和历史件。不得把隔离回放作为现役 RSS 或自然验收。不得接入选股或损益计算。

## 源码和回滚

baseline.json 列出相对根、改前与改后 SHA-256 和行数。候选补丁用五个逻辑根。core 和 launcher 分别为现役 V4 只读核心与其启动目录的共同父目录 r16_v4_core，web 为同代 apps/web，stage 为 V4 Stage app，prep 为 V4 竞价 app。stage/infrastructure/a_auction_final.py 在 Stage 和竞价 app 的基线相同，变更必须两处同时核验。PREP 所在 node_entry.py 也必须按各自基线核实调度归属，不能把不同 owner 的入口整份覆盖。

在独立空目录按上述映射放置仅限基线清单的文件。逐件核 SHA 后在该目录执行 git apply --check candidate.patch 与 git apply candidate.patch。新增文件必须原先不存在。验后逐件比 after。回滚先核 after，执行 git apply -R --check candidate.patch 与 git apply -R candidate.patch，再比对 before。本批没有生产回滚操作。禁止直接在现役树套用此补丁。

## 依赖与边界

内存控制为仅 Web Worker 进程启动时的 MallocLargeCache=0，现役未变。只有原始 Vue 产物通过既有静态校验、输入绑定与回滚验证后才能停用运行时 JS 重写。原始审计绑定目前指向冻结旧根，候选对其拒绝启动。新审计必须由 V4 数据 owner 提供并逐件验签。禁止把空 replay、测试临时根或旧数据软链带入运行环境。可选 display_alias_master 仅允许 V4 名录 path 与绑定 sha256，用于标明日期的别名。Stage 主证据部分可读不代表 PIT 认证。

测试入口与真实回放清单随验收包交付。外部看门狗运行方式为 PANEL_PYTHON -B -m stage_center.hk_stage8.watchdog SNAPSHOT_ROOT YYYYMMDD。只查已有锁、claim、清理回执与采集原件，退出 0 只表示清理回执一致。非零由原监控处理，禁止新连接代退订。当前未挂入排程。
