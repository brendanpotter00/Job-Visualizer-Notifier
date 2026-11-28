"""The decided 2026-11-27 lists (docs/implementations/expandingSubcategories/README.md)."""

CATEGORIES = ["software_engineering", "hardware_engineer", "product_manager",
              "data_scientist", "growth", "business_ops"]
LEVELS = ["intern", "new_grad", "entry", "mid", "senior", "senior_plus", "manager"]
SUBCATS = {
    "software_engineering": [
        "ai_engineering", "ai_research", "backend", "data_engineering", "devops_sre",
        "embedded_systems", "forward_deployed", "frontend", "full_stack",
        "growth_engineering", "infrastructure_platform", "low_level_systems",
        "ml_engineering", "mobile", "product_engineering", "qa_testing", "quantitative",
        "robotics_autonomy", "security"],
    "hardware_engineer": [
        "manufacturing_process", "electrical_hardware", "mechanical", "silicon_design",
        "hardware_test", "silicon_verification", "systems_engineering", "rf_wireless"],
    "business_ops": [
        "sales", "customer_success_support", "solutions_engineering",
        "program_project_mgmt", "legal_compliance", "finance_accounting",
        "supply_chain_procurement", "recruiting"],
    "growth": ["demand_gen_field", "product_marketing", "brand_content_comms",
               "performance_lifecycle"],
    "product_manager": [],
    "data_scientist": [],
}
SLUG_PARENT = {s: c for c, ss in SUBCATS.items() for s in ss}
OLD_SWE_17 = [s for s in SUBCATS["software_engineering"] if s not in ("ai_research", "low_level_systems")]
