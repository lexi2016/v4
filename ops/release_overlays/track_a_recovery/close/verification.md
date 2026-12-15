# A 股面板收盘恢复复核

历史检查点补丁适用于现役 Main 的 ops/research_panel_history_checkpoint.py。日期、物理目录、原 inode、长度与 mtime 仍须一致。只有设备编号漂移时才复核最早的同标识证据。原种子必须通过同一文件和 SHA 检查，独立增量必须有完整可重建链。提交时严格检查保留。原有文件不重写。

在项目 Python 隔离模式下运行 close/checkpoint/tests/negative.py。M 指向 Main 源根，close/checkpoint/stage 需含补丁后的模块。两种正常来源与十个反例通过。全量 5,842 项历史身份只读复核通过。12 月 15 日人工恢复的两张复权面板各 5,572 只，逐股开高低收一致，原始隔离 270 只。没有计为调度自然成功。

页面补丁仅适用于 18874 的公开静态资源。将修复后的 display-terms.js 放入 close/refresh/distChecked/research-panel，在上层运行 node close/refresh/tests/refresh.mjs。验证手工刷新、可见时定时读取、后台停用、页面恢复、日期隔离、过时响应及来源展开状态。隔离服务返回了当日配对来源。完整工作台日产品、次日连续运行和模型出数各自独立验收。
