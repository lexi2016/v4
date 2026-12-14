# 本地 PDF 证据检索

仅共享 local_search.py 和本地只读权重。四个项目分别配置 HKC/HK、V4/A、HTFZ/A、QGQM/A。每个项目单独挂载自己的原文目录及输出根，文件不建链接，进程不得挂载其他项目数据。禁止汇总跨项目文档、缓存、错题、查询和结果。只在 HKC 实测。市场与时间审核由对应项目适配器完成，命名空间不能替代操作系统访问控制。

1. 在断网进程提供本机 CPU 模型和固定 revision。适配器先核项目、市场、发行人、发布日期、来源 SHA 和文件实际路径，用 pages(path, limit) 读取页码及文字。用 window 和 fields 传入本项目正则模板。保留原页及原始单位，扫描图片须人工核对。
2. 各行包含 project、market、code、topic、text、page、url、sha、date 和 facts。查询词按主题配置。新批次使用新 slot，不覆盖旧索引。index 保存单位向量、页证据、排序和文件 SHA。预设检索按主体与主题分组，自由查询限制在单一主体内，得分为 0.75 倍余弦加 0.25 倍字符二元组 Jaccard。得分不衡量事实真伪。
3. 接入例见 notice/dual.py、notice/attach.py、checks/offline_smoke.py。无匹配记 UNKNOWN。归母、合同是否生效、公告时钟、解禁条件、日期和百分点必须回查 PDF，不能推断持有人出售。示例仅在项目独立环境执行。

```python
from common.local_search import namespace, index, search
out = namespace(root, project, market, slot)
pins = index(out, approved_rows, model, revision, templates)
hits = search(root, project, market, slot, model, revision, question, issuer)
```
