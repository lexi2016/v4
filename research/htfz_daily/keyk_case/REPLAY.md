# 研究复现与解释

本模块属于 htfz_daily 的离线研究产物，不修改日常面板。用与 HTFZ 同环境的 PANEL_PYTHON 加 -B，从 research 目录执行。设 PYTHONDONTWRITEBYTECODE=1、HTFZ_RUN 为新隔离运行目录。输出均首次创建，不复用已揭晓的目录。执行侧保留原始记录及冻结签名，研究 owner 未同意前不注销。只接受原监察条件允许的输入。没有服务入口、网络请求、交易和训练。

* inputs.json 按父级 io.verified 绑定 scope、is、index、history、calendar、closures、candidate、current、receipt 的原始绝对路径、bytes、sha256。文件和机内路径只存在于本地证据。scope 是早段单股回执，is 为其中指明的物理切片。index 是固定上证成员证据，history 为 V4 归档绑定，calendar 为日期序列，closures 为年度休市日。后段用同代候选和 current 接收回执。来源不一致或归档首成员、格式、日历改变立即失败。
* 使用独立 Seatbelt profile，第一段不得挂后段股票文件，后段不得挂第一段和其他股票。真实参数与权限在本机 evidence 目录。为 study、later、evidence、delivery 分别建独立目录。第一段依赖 calendar、scope、is，指数只在评价读取。daily 不消费指数、评估结果和旧 REF。运行前检查路径和代次摘要。与旧 V4 日线回放共用 OHLCV、市场编码及红阳绿阴图例，后段按已验 V4 归档优先和本地补尾的 32 字节单证券记录投影。
* 执行 htfz_daily.keyk_case.tests。执行 htfz_daily.keyk_case.run study daily 后，把源码签名、inputs.json 与 study/seal.json 摘要保存为 evidence/frozen.json。只有授权且冻结完成后挂载后段，evidence/after.json 的 freeze 为该冻结文件摘要。执行 htfz_daily.keyk_case.run later daily。每日快照逐段保持独立，keys.csv 为已完成跟踪后的汇总，不能按生成日回填。两段匿名包须与 lookup.json 分开，先独立盲读再揭示。
* 分别执行 htfz_daily.keyk_case.run study evaluate 和 htfz_daily.keyk_case.run later evaluate，核对签名。以各自只读域分别将 htfz_daily.keyk_case.render study 和 later 的标准输出按顺序直管传入 htfz_daily.keyk_case.render make。只在授权的单股离线回放文件内嵌数据。执行 htfz_daily.keyk_case.verify_case 和 htfz_daily.keyk_case.describe 生成对账、参照冲突和事后描述，node test_chart.cjs 传入 HTML 文件路径验证交互逻辑。各 Python 入口都经 -B -m 启动。无定时任务和重复运行跳过分支，重复写入应报错。
* 生成 daily.csv 为当时判断，all_pairs.csv 保留每根候选的首次回调，pullbacks.csv 每日仅留最近参照，independent 表示是否入选相隔 60 日主比较。low 和 minlow 均包括锚点当日，不能当作回调当日最低。H60 映射是几何观察。prior20_complete 只代表原始价格窗口，不代表候选均量预热完成。严格前窗另检查前 30 日逐日均量均已知。KEY 与 HOLD 同日匹配分别计算。无报价、换尺度、未满窗口均不可推定阴性。K 后首次收跌守低也可能再次破位。S 是结构记录，无交易含义。

## 本版简要结果

两个时间段合计 16 个收盘涨幅 50% 主段，其中 12 段在确认前记录过缩量且守低。初次缩量守低并没有显示稳定的 60 日峰值优势。存在同日多个参照产生相反结论、窗口内重复、右侧删失和公司重组等限制。后段总体 REBUILD_REQUIRED。只用于单股开发，严格 PIT 未认证。已知案例和后验归纳不能用来证明跨股票效果。
