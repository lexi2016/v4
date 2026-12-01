"""Shared dated A-share workbench identities and formula source pins."""

from v4_core.contracts.workflows import SAFE

KIND = "workbench"
SLOT = "daily"
CONTEXT_SLOT = "market-context"
ROLE = f"{KIND}/{SLOT}"
SAFETY_FLAGS = {"RESEARCH_ONLY": True, **SAFE}
FORMULA_LABELS = {"b23_entry": "192选股", "pb2_confirm": "回测选股"}
APPROVED_FORMULA_SHA256 = {
    "b23_entry": "7834657819023edfbe5c77628e478c0fca996e728689b7dcc609f3a8c3254581",
    "pb2_confirm": "f7b5f5a543325c2e681671ca23c4039cb9cf6749931eb7c262b36e77d38a2307",
}
