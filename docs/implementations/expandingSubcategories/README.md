# Expanding subcategories

The subcategory list for each job category, and how we get there. The work is ordered in [subcategories-todo.html](subcategories-todo.html).

Counts are open jobs in prod on 2026-11-27, checked by an Opus review of prod titles. Category totals and software engineering label counts are exact. Every other slug size is an estimate from searching titles. 23,514 open jobs have no category yet, so all counts are lower bounds.

The goal is the simplest list that still makes sense: a short list that labels reliably, with more slugs added later if needed.

## Decisions (2026-11-27)

- **Every role gets subcategories.** STRATEGY.md now says the product is built for software engineers first, and other roles are labelled and searchable too.
- **The labelling work is done once, in Decider.** No rubric changes go into qwen, since we're switching away from it. See [../decisionModelEnricher/README.md](../decisionModelEnricher/README.md).
- **Accuracy is checked with a review app.** Claude and Decider both label jobs, and you judge the ones they disagree on. Your picks become the eval set.
- **Evals are JSONL files.**
- **Only unlabelled jobs get labelled.** Jobs that already have labels keep them.
- **The wrong-category and level fixes below are part of the Decider work.**
- **The enricher only classifies, so tags are removed.** On 2026-11-27 prod held 331,304 enricher tags in `job_tags`, and keyword search matched on them along with title, location and company. The feature was removed for good on 2026-12-25: see "Keyword tags" in `src/backend/AGENTS.md`.
- **Start with one Decider call per job, and settle the call design in the review loop.** If the results stay bad, try two calls: the category (and level) first, then a subcategory from only that category's list.
  - The one call can't put all ~50 subcategories in one question: the local Decider (through Ollama) caps a question at 26 options. I haven't checked whether the Perplexity API has the same cap. So the one call asks a subcategory question per category and keeps only the answer for the category it picked.
  - Two calls send the job text twice, which comes to about $2 a month instead of $1.

## Software engineering (19)

Keep the current 17 (see `src/enricher/.claude/skills/taxonomy/SUBCATEGORIES.md`), with these changes:

- **New `ai_research` (~350):** AI and ML research scientists. 119 come from software engineering titles and ~230 move in from data science.
- **New `low_level_systems` (~330):** compilers (44), operating systems and kernels (~106), GPU and CUDA (~105), graphics and rendering (48), and performance work (68).
- **`embedded_systems` narrows to code that runs on hardware:** firmware, drivers, RTOS, bare metal, and flight and mission software. Firmware jobs now sitting in hardware engineering move here. Its filter label changes from "Embedded & Low-Level Systems" to "Embedded Systems".
  - **Tie-breaker with `low_level_systems`:** drivers and anything flashed onto a device are embedded. Kernels, operating systems, compilers and GPU work are low-level. The line is blurry today: 335 of the 436 embedded labels have no firmware, embedded or driver word in the title.
- **`robotics_autonomy` keeps its name and adds simulation** for robots and self-driving. Of 301 open robotics jobs, 82 titles say autonomy, self-driving, perception or planning, and 7 say simulation. Simulation outside robotics (defense modelling, satellite sim) gets no subcategory.
- **`growth_engineering` narrows to roles with an explicit growth title or mandate.** Ads jobs go by what they build: ranking goes to `ml_engineering`, the rest to `backend` or `infrastructure_platform`. 248 open software engineering titles mention ads or monetization, and 61 say growth.

Dropped from the first draft: `ads_adtech`, `graphics_simulation` and `compilers_performance`.

## Hardware engineering (3,581): 8 slugs

- `manufacturing_process` (~540): factory and process work (chip fabs included), quality, suppliers, factory automation and controls.
- `electrical_hardware` (~490): boards, PCB, power, harnesses, avionics and EMC.
- `mechanical` (~440): mechanical, thermal, structures, propulsion and aero.
- `silicon_design` (~410): RTL, physical design, DFT, analog, and CPU and GPU architecture.
- `hardware_test` (~300): test, reliability and qualification. About half ask for an EE degree, but the job is proving the product works, not designing it.
- `silicon_verification` (~190): proving a chip works, before or after tapeout.
- `systems_engineering` (~155): requirements and integration, GNC, and flight and mission systems.
- `rf_wireless` (~115).

Changes from the first draft:
- **`design_verification` and `silicon_validation` merged into `silicon_verification`.** A title can't tell before tapeout from after: only 29 say post-silicon, and Intel calls pre-silicon work "Functional Validation".
- **`firmware` dropped.** About 230 hardware jobs are firmware, embedded or software work. That's production code, so they move to software engineering's `embedded_systems`.
- **Optics (~36) gets no slug.**

The list covers about 74% of hardware jobs, and about 88% once the trades and firmware jobs move out.

## Business ops (9,853): 9 slugs

Kept small on purpose: get a short list working first, then add to it. A business ops job that fits none of these gets no subcategory.

**2026-11-30:** `finance_accounting` was split into `finance` and `accounting` (rubric r4, [../financeSplitManagerLevel/](../financeSplitManagerLevel/EXPERIMENT.md)). The list below is the current one.

- `sales` (~2,090): account executives, account managers, sales reps and leaders, SDRs, BDRs and business development.
- `customer_success_support` (~870): customer success managers, support agents, implementation and clinical consultants, engagement managers, and technical support that troubleshoots customer issues. A role that writes production code is software engineering, even if the code is support tooling or a support feedback loop. That includes "Customer Support Engineer" titles that build software.
- `solutions_engineering` (~740).
- `program_project_mgmt` (~690).
- `legal_compliance` (~675): legal, compliance, risk, fraud and AML, GRC, and policy.
- `finance` and `accounting` (~510 together; one slug, `finance_accounting`, until 2026-11-30):
  - `finance`: FP&A, strategic and corporate finance, treasury, financial analysts, corporate development and investor relations. A finance leader over both is `finance`, with `accounting` second.
  - `accounting`: accountants, the close and general ledger, controllership, revenue and technical accounting, tax, audit, payroll, AP/AR and billing.
- `supply_chain_procurement` (~480).
- `recruiting` (~250).

Removed to keep it simple:
- **`account_executive` and `sales_development` merged into `sales`.** About 710 sales titles don't say "Account Executive", and SDRs are only 187 jobs.
- **`data_analytics` dropped.** It's only 58 to 100 jobs (under 1%), and it sits close to data engineering and data science.
- **`deployment_implementation` folded into `customer_success_support`.** These are implementation and onboarding specialists who roll the product out for a customer without writing code. It sat too close to `forward_deployed` and `solutions_engineering`.
- **`partnerships_bd` dropped.** Business development goes to `sales`.
- **`bizops_strategy` and `people_hr` dropped.**

The list covers about 64% of business ops, and about 73% once ~1,250 wrong-category jobs move out. The biggest group left without a slug is plain "operations" titles, about 430.

## Growth (556): 4 slugs

- `demand_gen_field` (~110).
- `product_marketing` (~95).
- `brand_content_comms` (~90): brand, content, communications and community.
- `performance_lifecycle` (~75).

Changes from the first draft:
- **`brand_creative` and `content_comms_community` merged.** 33 of brand_creative's ~57 jobs are designers.
- **`marketing_generalist` dropped (~115).** It's a catch-all of heads of marketing, regional marketing and bare "Growth" titles, so it doesn't narrow a search.

The list covers about 66% of growth.

## Design (decided 2026-12-02): 2 slugs

A 7th category, `design`, for people who design the product without shipping production code. About 220 designer jobs were spread over 5 categories before. See [../designCategory/EXPERIMENT.md](../designCategory/EXPERIMENT.md).

- `product_design`: product, UI, UX, interaction and visual product designers. "UI Designer" and "Product Designer" are the same slug.
- `ux_research`: user and UX researchers, qualitative or quantitative. Quantitative UX researchers move here from data scientist.

Boundaries:
- **Design engineers stay software engineering** (`frontend`): they ship production UI code, and the code rule wins.
- **Brand, marketing and creative designers stay growth** (`brand_content_comms`).
- **Hardware "design engineers"** (chip, mechanical) stay hardware engineering.

## Product manager (627)

No subcategories.

## Data scientist (708)

Research and applied scientists who train models move to software engineering:
- Research scientists go to `ai_research`.
- Applied scientists go to `ml_engineering`.

About 276 jobs move, which leaves about 430. Those stay a `data_scientist` category with no subcategories: product analytics, quant and domain scientists.

## Not decided

- **Existing tags:** delete them, or stop writing new ones and keep the old ones for keyword search. Deleting them changes which jobs a keyword finds.
- **Trades, technicians and facilities fit no category:** about 370 in hardware and about 580 in business ops.
- **ML-titled data scientists:** 132 of the remaining data scientist jobs have titles like "ML Scientist" or "AI Scientist". They could move to software engineering too.
- **Merge `growth_engineering` into `product_engineering`?** The Opus review suggests it. They have 33 and 28 labels (about 0.5% of software engineering jobs each), and both describe engineers who own a user-facing outcome. You chose to keep `growth_engineering` with a tighter definition, so I left it.
- **Bring back `bizops_strategy`?** It's about 297 jobs (3% of business ops), bigger than several slugs we kept. You removed it, so I left it out.
- **HR:** the review suggested `people_recruiting` (~445), which brings HR back inside the recruiting slug. You removed HR, so the slug stays `recruiting`.
- **Growth with no subcategories at all:** growth is about the size of product manager, which has none.
- **`infrastructure_platform` is a third of labelled software engineering jobs** (1,703 of 5,229), so as a filter it barely narrows anything. Splitting it would add slugs, not remove them, so it's for later.
- **Old labels:** 74 open jobs labelled `embedded_systems` look low-level (compilers, GPU, OS). They won't move to `low_level_systems` unless we re-label them.
- **The review app's shape** (a skill, a local app, or both) **and which Claude labels against Decider** (Opus or Sonnet).

## Fixes in the Decider work

- **No subcategories in prod:** prod stopped writing subcategories around 2026-09-17. On 2026-11-27, 7,595 of 12,824 open software engineering jobs had none. The server laptop session is fixing the write path, and Decider can't switch on until it lands.
- **Wrong category:**
  - About 130 engineers are in business ops, including 69 security engineers and 52 Forward Deployed Engineers.
  - About 230 firmware and software jobs are in hardware engineering. They belong in software engineering.
  - About 370 trades and technician jobs are in hardware engineering, and about 580 facilities, trades and EHS jobs are in business ops.
  - About 170 marketing and comms jobs and about 150 designers are in business ops.
  - 3 Growth Engineers are in growth.
- **`growth_engineering` precision:** 20 of 28 labels are right. Most misses are ads and billing jobs, which the narrower definition sends elsewhere.
- **Levels:** 15 of the 116 Member of Technical Staff jobs labelled senior or above show no seniority signal. "Tech Lead" titles come back as manager, and "Senior Staff" comes back as senior instead of senior_plus.

## Adding a slug touches 6 places

A subcategory slug has to match exactly in the backend seed migration, `enrichment_writer.SUBCATEGORY_SLUGS`, the frontend `FALLBACK_SUBCATEGORIES`, the enricher's taxonomy, the enricher's output schema and the taxonomy SKILL.md. `src/backend/taxonomy.json` is generated from them. If a slug is missing, the prod writer drops it and only logs a warning. The writer also drops every subcategory on a job that isn't software engineering (`SUBCATEGORY_PARENT`), so the other roles' lists need that opened up too.
