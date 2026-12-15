# HTFZ-046 离线复核

本分支基于 8dafc26826eb635cb87871a4e2ae8f70304249c9。信号合同 RANK046.md，主结果为 77 个信号日、4,216 个候选股日，每臂 739 笔，70 个满十日。Arm 1 与 2 均 NO_GO。T5 相对随机的 Holm p 为 0.0627 和 0.0612，原有 10 笔 T20 ≥50% 各留 8、7 笔。源时钟和历史实发同一性未认证。未部署。

需原 HTFZ 归档结构及签名 Reader、044 数学函数、038 冻结文本和 041 日历。仅用原数据目录的同级独立 Z 目录。不要对既有目录重跑。已封存信号 SHA-256 为 29773c5a95daab0beaf5c4c9d4a0335f2170649cdb66e87e7ebd7d1db6f4bb43。复核本批时直接对现有只读 Z 跑下方最后一行。评估入口绑定原封条 SHA，拒绝新造或漂移的身份，封条含本次资源计数。命令留作本次审计，不能据此重复开盲。

```sh
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
"$PANEL_PYTHON" -B rank046.py pilot
"$PANEL_PYTHON" -B rank046.py seal
"$PANEL_PYTHON" -B rank046_eval.py
"$PANEL_PYTHON" -B rank046_nav.py
"$PANEL_PYTHON" -B rank046_today.py
"$PANEL_PYTHON" -B -m unittest -v test_rank046
```

隔夜和日内各自按三臂最低暴露缩放，仅归因。normal 与 policy 为独立现金账，fixed_half 是固定正常档票据的算术分解，T5 会出现负现金，不可作为可执行净值。D 日后的状态、涨幅榜、未来收益只供事后分析。禁用本分支修改权威面板、排程或交易。研究输出保留在登记目录，成功临时件七天后按授权复核。撤回时停用本分支，原版无变化。
