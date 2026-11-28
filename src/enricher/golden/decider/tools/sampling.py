"""Builds the stratified sampling SQL for the Decider golden set.

Pre-registered design (EXPERIMENT.md): ~450 open prod jobs; every README
subcategory >= 10 jobs (or all prod has); every category >= 30; ~25% from jobs
with no category today; ~10% deliberately hard boundary titles.

Prod has no non-SWE subcategory labels yet, so non-SWE slugs are targeted by
title pattern + today's category. SWE slugs are targeted by prod's primary
subcategory (the 10,575 backfilled labels) plus title pattern on uncategorised
rows. Deterministic order: md5(source_id:id:SEED).

Run: python3 sampling.py > sample.sql
"""

SEED = "jvn-golden-decider-2026-11-27"

SWE_EXISTING = {
    # slug: title pattern used for the uncategorised (NULL) draw
    "ai_engineering": (r"\m(ai|llm|genai|agent|agents|agentic|applied ai)\M.*\m(engineer|developer)\M",
                       r"research|scientist|sales|solution|support|forward|deployed"),
    "backend": (r"(back.?end|server.?side).*(engineer|developer)", r"manager"),
    "data_engineering": (r"data engineer|analytics engineer|data platform engineer|\metl\M", r"manager"),
    "devops_sre": (r"\msre\M|site reliability|devops|dev ops", r"hardware|mechanical|manager"),
    "embedded_systems": (r"firmware|embedded|device driver|\mrtos\M|\mbsp\M", r"manager"),
    "forward_deployed": (r"forward deployed|\mfde\M|deployed engineer", r"strategist|manager|recruit"),
    "frontend": (r"front.?end|\mui engineer|web developer|\mreact\M", r"manager"),
    "full_stack": (r"full.?stack", r"manager"),
    "growth_engineering": (r"growth engineer|engineer.*\mgrowth\M|\mgrowth\M.*(software|full.?stack|front|back).*engineer", r"marketing|manager"),
    "infrastructure_platform": (r"infrastructure engineer|platform engineer|cloud engineer|distributed systems|storage engineer",
                                r"data center|facilit|electrical|mechanical|manager"),
    "ml_engineering": (r"machine learning engineer|\mml engineer|mlops|ml infrastructure|\mml\M.*engineer", r"research|scientist|manager"),
    "mobile": (r"\mios\M|android|mobile (engineer|developer)|react native|flutter", r"manager|marketing|sales"),
    "product_engineering": (r"product engineer", r"manager|marketing|design"),
    "qa_testing": (r"\mqa\M|quality assurance|test automation|\msdet\M|software (development )?engineer in test", r"manager|hardware"),
    "quantitative": (r"quant(itative)? (developer|engineer)|trading (systems|engineer|platform)|low.latency|market data", r"manager|research"),
    "robotics_autonomy": (r"robotic|autonomy|autonomous|perception|motion planning|\mslam\M|self.driving", r"manager|technician|sales"),
    "security": (r"security engineer|appsec|application security|cryptograph|detection engineer", r"manager|analyst"),
}

# (stratum, title pattern, exclude pattern, category for the categorised draw, n_cat, n_null)
TITLE_STRATA = [
    # new SWE slugs (README): categorised draw takes ANY non-null category
    ("ai_research", r"research (scientist|engineer)|\mresearcher\M|member of technical staff.*research",
     r"\mux\M|user|market|clinical|survey|legal|policy|econom|business|people|customer|recruit|security|design", "ANY", 7, 4),
    ("low_level_systems", r"compiler|kernel|operating system|\mgpu\M|cuda|graphics|render|performance engineer|\mhpc\M|hypervisor|virtualization|\mllvm\M|\mmlir\M",
     r"design|marketing|sales|recruit|technician|manager", "ANY", 7, 4),
    # hardware (8)
    ("manufacturing_process", r"manufacturing|process engineer|quality engineer|supplier quality|industrial engineer|controls engineer|\mfab\M|yield|lithograph|\metch\M|\mnpi\M",
     r"software|technician|operator|assembl", "hardware_engineer", 7, 3),
    ("electrical_hardware", r"electrical|\mpcb|power electronics|harness|avionics|\memc\M|board design|electronics|hardware engineer",
     r"software|technician|electrician|firmware", "hardware_engineer", 7, 3),
    ("mechanical", r"mechanical|thermal|structur|propulsion|aerodynamic|\maero\M|mechatronic",
     r"technician|software", "hardware_engineer", 7, 3),
    ("silicon_design", r"\mrtl\M|asic|physical design|\mdft\M|analog|cpu|gpu architect|\msoc\M|circuit|silicon|std.?cell|mixed.signal|chip design|logic design|fpga",
     r"verification|validation|software|test", "hardware_engineer", 7, 3),
    ("hardware_test", r"test engineer|reliability|qualification|hardware test|validation engineer|test development",
     r"software|technician|silicon|qa|automation|site reliability", "hardware_engineer", 7, 3),
    ("silicon_verification", r"verification|post.silicon|silicon validation|functional validation|pre.silicon|emulation|formal",
     r"software|identity|background|technician", "hardware_engineer", 7, 3),
    ("systems_engineering", r"systems engineer|\mgnc\M|guidance|navigation|flight systems|mission systems|integration engineer|requirements|systems integration",
     r"software|\mit\M|network|technician", "hardware_engineer", 7, 3),
    ("rf_wireless", r"\mrf\M|wireless|antenna|radio|microwave|radar|mmwave",
     r"software|technician", "hardware_engineer", 7, 3),
    # business ops (8)
    ("sales", r"account executive|\msales\M|business development|\msdr\M|\mbdr\M|account manager|account director",
     r"engineer|marketing|salesforce", "business_ops", 7, 3),
    ("customer_success_support", r"customer success|\msupport\M|implementation|customer experience|onboarding|technical support|engagement manager|customer care",
     r"engineer|developer|sales", "business_ops", 7, 3),
    ("solutions_engineering", r"solutions? engineer|sales engineer|solutions? architect|pre.?sales|customer engineer|solutions consultant|technical account manager",
     r"^$", "business_ops", 7, 3),
    ("program_project_mgmt", r"program manager|project manager|\mtpm\M|scrum master|delivery manager|\mpmo\M|program lead|program management",
     r"^$", "business_ops", 7, 3),
    ("legal_compliance", r"counsel|legal|compliance|\mrisk\M|fraud|\maml\M|\mgrc\M|policy|paralegal|attorney|privacy|regulatory",
     r"engineer|scientist", "business_ops", 7, 3),
    ("finance_accounting", r"accountant|accounting|controller|\mtax\M|fp&a|treasury|financial|finance|payroll|audit|billing",
     r"engineer|scientist|sales|growth", "business_ops", 7, 3),
    ("supply_chain_procurement", r"supply chain|procurement|sourcing|buyer|logistics|planner|commodity|purchasing|demand plan|inventory",
     r"engineer|recruit|talent|quality", "business_ops", 7, 3),
    ("recruiting", r"recruit|talent acquisition|sourcer|talent partner", r"marketing|engineer", "business_ops", 7, 3),
    # growth (4)
    ("demand_gen_field", r"demand gen|field marketing|event|\mabm\M|account.based|partner marketing|campaign",
     r"engineer|sales", "growth", 7, 3),
    ("product_marketing", r"product marketing|\mpmm\M", r"^$", "growth", 7, 3),
    ("brand_content_comms", r"\mbrand|content|communications|community|\mpr\M|public relations|social media|copywrit|editorial|creative|comms",
     r"engineer|designer|developer", "growth", 7, 3),
    ("performance_lifecycle", r"performance marketing|lifecycle|\mcrm\M|email|paid|\mseo\M|\msem\M|growth market|user acquisition|retention|marketing automation|acquisition",
     r"engineer|sales|scientist", "growth", 7, 3),
    # categories without subcategories (>= 30 each)
    ("product_manager", r"product manager|product owner|product lead|head of product|director.*product",
     r"marketing|engineer", "product_manager", 20, 8),
    ("data_scientist", r"data scien|decision scien|quantitative research|statistician|econometric|quant research",
     r"research scientist|applied scientist|engineer", "data_scientist", 20, 8),
]

# deliberately hard boundary titles (~10%): ANY category, n each
HARD_STRATA = [
    ("hard_support_engineer", r"support engineer|customer engineer|escalation engineer", r"^$", "ANY", 4),
    ("hard_security_analyst", r"security (analyst|specialist|operations)|\msoc\M|threat|incident response|vulnerability|cyber", r"^$", "ANY", 4),
    ("hard_firmware_in_hw", r"firmware|embedded software|embedded engineer|\mbsp\M", r"^$", "hardware_engineer", 4),
    ("hard_scientist_move", r"applied scientist|research scientist|ml scientist|ai scientist|machine learning scientist", r"^$", "ANY", 4),
    ("hard_analyst_vs_engineer", r"analytics engineer|data analyst|\mbi\M|business intelligence", r"^$", "ANY", 4),
    ("hard_design", r"designer|design engineer|\mux\M", r"^$", "ANY", 4),
    ("hard_fde_lookalike", r"forward deployed|deployment strategist|deployment engineer", r"^$", "ANY", 4),
    ("hard_level_wording", r"senior staff|tech lead|technical lead|team lead|\mii\M.*senior|senior/staff|staff/principal|lead engineer", r"^$", "ANY", 4),
    ("hard_sales_director", r"director|head of|\mvp\M", r"^$", "business_ops", 4),
    ("hard_mts", r"member of technical staff|\mmts\M|\msmts\M|\mlmts\M|\mpmts\M", r"^$", "ANY", 4),
    ("hard_growth_engineer", r"growth engineer|monetization|\mads\M.*engineer|advertising.*engineer", r"^$", "ANY", 4),
    ("hard_tpm", r"technical program manager|\mtpm\M", r"^$", "ANY", 4),
    ("hard_trades_facilities", r"technician|facilit|electrician|hvac|machinist|welder|maintenance|plumber|assembler|custodian|warehouse", r"^$", "ANY", 4),
]


def q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def main() -> None:
    rows = []
    for slug, (pat, excl) in SWE_EXISTING.items():
        rows.append(f"({q(slug)}, 'sub', {q(slug)}, {q('^$')}, 'software_engineering', 7, 'base')")
        rows.append(f"({q(slug + '__null')}, 'title', {q(pat)}, {q(excl)}, 'NULL', 2, 'base')")
    rows.append("('swe_none', 'subnone', '', '^$', 'software_engineering', 6, 'base')")
    for st, pat, excl, cat, n_cat, n_null in TITLE_STRATA:
        rows.append(f"({q(st)}, 'title', {q(pat)}, {q(excl)}, {q(cat)}, {n_cat}, 'base')")
        rows.append(f"({q(st + '__null')}, 'title', {q(pat)}, {q(excl)}, 'NULL', {n_null}, 'base')")
    for st, pat, excl, cat, n in HARD_STRATA:
        rows.append(f"({q(st)}, 'title', {q(pat)}, {q(excl)}, {q(cat)}, {n}, 'hard')")
    values = ",\n  ".join(rows)
    sql = f"""WITH strata(stratum, kind, pat, excl, cat, n, grp) AS (VALUES
  {values}
), open_jobs AS (
  SELECT source_id, id, title, company, enrichment_category AS cat, enrichment_level AS lvl,
         enrichment_subcategories AS subs,
         length(COALESCE(details->>'description_html', details->>'content', details->>'content_html',
                         details->>'description', NULLIF(details->>'about_the_job', ''))) AS desc_len,
         md5(source_id || ':' || id || ':{SEED}') AS h
  FROM job_listings WHERE status = 'OPEN'
), matched AS (
  SELECT s.stratum, s.grp, s.n, j.*
  FROM strata s JOIN open_jobs j ON (
    (s.kind = 'sub' AND j.cat = 'software_engineering' AND j.subs[1] = s.pat)
    OR (s.kind = 'subnone' AND j.cat = 'software_engineering' AND j.subs = '{{}}'::text[])
    OR (s.kind = 'title' AND j.title ~* s.pat AND NOT (j.title ~* s.excl)
        AND ((s.cat = 'NULL' AND j.cat IS NULL) OR (s.cat = 'ANY' AND j.cat IS NOT NULL) OR j.cat = s.cat))
  )
), ranked AS (
  SELECT *, row_number() OVER (PARTITION BY stratum ORDER BY h) AS rn FROM matched
)
SELECT stratum, grp, source_id, id, title, company, cat, lvl, subs, desc_len
FROM ranked WHERE rn <= n * 3 ORDER BY stratum, rn"""
    print(sql)


if __name__ == "__main__":
    main()
