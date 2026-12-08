"""Native plan product identities shared by the scheduler and the read-only ledger view."""

from datetime import datetime

from v4_core.contracts.workbench import CONTEXT_ROLE, HK_DAILY_ROLE, ROLE as WORKBENCH_ROLE
from v4_core.contracts.workflows import HK_CLOSE_ROLES, HOURLY_RESEARCH_SLOTS
from v4_core.runner.schedule import MAIN_STAGES


MANAGER_WORKBENCH = "manager/workbench-research"
OVERNIGHT_SLOTS = {"overnight_materials": "0100", "overnight_industry_mapping": "0200", "preopen_cross_check": "0630"}
MEMBERSHIP = "announcements/connect-membership"
LATE_MEMBERSHIP = "announcements/connect-membership-late"
DOMAIN_PRODUCTS = {
    ("preopen_market_inputs", "0800"): (HK_DAILY_ROLE, MEMBERSHIP),
    ("preopen_market_context", "0830"): (CONTEXT_ROLE,),
    ("native_workflow", "1130"): ("review/1130",),
    ("native_workflow", "1630"): ("manager/1630",),
    ("a_daily_primary", "1540"): (WORKBENCH_ROLE, "stocks/exact", "announcements/exact", LATE_MEMBERSHIP),
    ("a_daily_retry", "1610"): (WORKBENCH_ROLE,),
    ("manager_workbench", "1610"): (MANAGER_WORKBENCH,),
}


def product_run(attempt: str, role: str) -> str:
    return f"{attempt}-{role.replace('/', '-')}"


def plan_product_role(task: str, start: datetime) -> str | None:
    slot = start.strftime("%H%M")
    if task in HK_CLOSE_ROLES:
        role = HK_CLOSE_ROLES[task]
        return role if role == f"hk/{slot}" else None
    if task == "hourly_research" and slot in HOURLY_RESEARCH_SLOTS:
        return f"research/{slot}"
    if task == "preopen_materials" and slot == "0700":
        return "preopen/0700"
    point = (start.hour, start.minute)
    phase = {(9, 25): "main_preopen", (15, 0): "main_stage7"}.get(point, "main_stage")
    if task == phase and point in MAIN_STAGES:
        return f"stage/{MAIN_STAGES[point].stage_id}"
    if task == "opening_visibility" and slot == "0937":
        return "stage/STAGE_0930_0935"
    return None
