"""Shared dated A-share workbench identities and formula source pins."""

from v4_core.contracts.workflows import SAFE

KIND = "workbench"
SLOT = "daily"
CONTEXT_SLOT = "market-context"
HK_DAILY_SLOT = "hk-daily"
HK_DAILY_ROLE = f"{KIND}/{HK_DAILY_SLOT}"
HK_HISTORY_BASIS = "YAHOO_ADJCLOSE_RATIO_ASOF"
HK_TENCENT_HISTORY_BASIS = "TENCENT_QFQ_ASOF"
HK_TENCENT_NO_ADJUSTMENT_BASIS = "TENCENT_RAW_ASOF_NO_ADJUSTMENT_EVENTS"
ROLE = f"{KIND}/{SLOT}"
CONTEXT_ROLE = f"{KIND}/{CONTEXT_SLOT}"
SAFETY_FLAGS = {"RESEARCH_ONLY": True, **SAFE}
FORMULA_LABELS = {"b23_entry": "192选股", "pb2_confirm": "回测选股"}
APPROVED_FORMULA_SHA256 = {
    "b23_entry": "7834657819023edfbe5c77628e478c0fca996e728689b7dcc609f3a8c3254581",
    "pb2_confirm": "f7b5f5a543325c2e681671ca23c4039cb9cf6749931eb7c262b36e77d38a2307",
}
