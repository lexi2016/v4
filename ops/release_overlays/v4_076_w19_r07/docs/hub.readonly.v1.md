# hub.readonly.v1 只读研究卡

本期只有协议测试。没有网络入口、写接口、项目目录发现或后台订阅。未来须经各项目另行授权，将已批准的原字节交给独立市场读进程。不得把本文作为接入授权。

## 注册与隔离

注册表离线钉住 (project_id, market, kind, trade_date, source_sha256, receipt_sha256)。日期按目标市场交易日 YYYY-MM-DD。A 和 HK 分目录、进程、套接字和页面，各进程只获本市场单个项目授权。在市场根内以 project_id/kind/trade_date/source_sha256 隔离。只按完整键读，不接受请求路径、相对路径、链接、跨市场别名或近邻日期。每个槽无写回，无交易权限。坏件只隔离本槽，旧值不得冒充当日结果。

TOP200/A/card 用已钉住的 364 行历史卡验证兼容。HKC/HK/placement 预留公告解禁与配售，QGQM/A/mistakes 预留张哥六技能错题提醒，QGQM/A/summary、HTFZ/A/summary 预留研究摘要。四个空槽一律无结果。未来注册前独立核查项目字段、日期可见性、市场逐行归属、文本脱敏和访问范围。通用校验不能授权上架。

## 传输约定

ops/semantic/readonly_slot.py 的 validate 接收独立提供的槽三元组、交易日、原件摘要、回执摘要、信封和原始 UTF-8 JSON 字节。信封严格包含 schema_version=hub.readonly.v1，注册表前五项，receipt 与以下标志。
NO_CUTOVER_POLICY=ACTIVE，NO_PARAMETER_TUNING=true，RESEARCH_ONLY=true，NO_GO=true，FIT=0，orders_sent=false，production_allowed=false，buy_gate_updated=false。严禁将相关性用于选股、风控排序或买点判断。

回执四字段约定为 run_id（安全标识）、generated_at（带时区的生成时间）、bytes（原件字节数，最多 9000000）、sha256（原件 64 位小写十六进制）。回执摘要对键排序后以 Python json.dumps 默认 ASCII 转义、紧凑分隔符编码，UTF-8 后 SHA-256。摘要须来自可信登记，单独的自报摘要无效。外部信封须先拒绝重复键。缺件、冲突、跨槽、错误标签、摘要不符均返回 None，显示“资料不全，暂无法核实”。成功只返回身份键，禁止执行正文或嵌入脚本。

原卡当日 count 为 null，原样保留。仅 65e017651464a49fca273984f5deba431850a4b5695478a87080f0dc3fc35b07 原字节按 364 条唯一 rows 核验，全部 selected=false。仅该摘要旧卡缺 NO_GO、NO_PARAMETER_TUNING、NO_CUTOVER_POLICY 由强制信封补足，测试回执为合成夹具，绝非签发凭证。新增项目必须在原文内声明项目与类型并具备全部标志。
